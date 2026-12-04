"""2026-12-05 週末第一次實機試走的模擬預演：用目前的機身質量重跑上游步態策略。全部是**模擬值**。

    cd nous_duck/sim
    .venv/bin/python -m walk_sim.weekend --out ../docs/validation/data/walk-weekend-2026-12-04.json
    .venv/bin/python -m walk_sim.weekend --quick     # 縮小樣本，給測試用

情境（質量預算見 `sim/mass_budget/p3_*.json`，全部是估計）：

- `upstream`：上游模型，對照 2026-11-25 的量測。
- `current_*`：現在的頭（上游原版頭殼外面貼著麥克風、眼睛、喇叭）。
- `new_*`：使用者週末要換的新頭殼＋頸部加肋件。
- `*_kp80`：舵機 kp −20%，當作「實際舵機比模型弱」的代理（沒有校正過）。

量測分三塊：

1. `mass_compare.measure_profile` 同一套（站立、走路、起步門檻、站著轉頭、跌倒率、頸部力矩）。
2. 週末三個階段的預演：架高（機身固定在空中、腳離地）、著地後的站立與「原地踏步」、慢走；
   每一段都記傾角、腿部關節角範圍、足底接觸時序、步頻、舵機出力，給 A 線寫通過與停止條件。
3. 頭不回正時走路（ADR-0016 §3.1）：走路中把頭轉到固定角度。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import mujoco
import numpy as np

from .mass import MassItem, budget_items, load_budget, model_summary
from .mass_compare import KP_NOMINAL, _opts, measure_profile
from .measure import HZ, Track, run_segment, stepping_fraction
from .model import CONTROL_DT, HEAD_SLICE, HOME_POSE, POLICY_JOINTS, ModelOptions, build_model
from .sim import PHASE_PERIOD_STEPS, SimOptions, WalkSim

LEG_JOINTS = [n for n in POLICY_JOINTS if "hip" in n or "knee" in n or "ankle" in n]
LEG_IDX = [POLICY_JOINTS.index(n) for n in LEG_JOINTS]
FORCE_LIMIT = 3.23
#: 架高時機身離地面多高：起始姿勢的機身高 0.15 m，再抬 0.08 m，腳底離地約 8 cm。
LIFT_M = 0.08


def dumps(data) -> str:
    """縮排的 JSON，但沒有巢狀內容的小物件與清單寫在同一行（資料檔小一半、還能讀）。"""

    def enc(v, ind):
        pad = " " * ind
        if isinstance(v, dict):
            if not v:
                return "{}"
            if all(not isinstance(x, (dict, list)) for x in v.values()):
                return json.dumps(v, ensure_ascii=False)
            items = [f'{pad} {json.dumps(k, ensure_ascii=False)}: {enc(x, ind + 1)}' for k, x in v.items()]
            return "{\n" + ",\n".join(items) + "\n" + pad + "}"
        if isinstance(v, list):
            if all(not isinstance(x, (dict, list)) for x in v) or all(isinstance(x, dict) and all(not isinstance(y, (dict, list)) for y in x.values()) for x in v):
                if len(json.dumps(v, ensure_ascii=False)) <= 160 or not v:
                    return json.dumps(v, ensure_ascii=False)
            items = [f"{pad} {enc(x, ind + 1)}" for x in v]
            return "[\n" + ",\n".join(items) + "\n" + pad + "]"
        return json.dumps(v, ensure_ascii=False)

    return enc(data, 0) + "\n"


# --------------------------------------------------------------------------- 情境
def camera_item() -> MassItem:
    """AR0144 裝在新頭殼前面（head_shell mocks：頭殼座標 (115.6, 0, 170)）。"""
    from mass_budget.make_p3_budgets import head_mm_to_base

    return MassItem("ar0144_camera", "head_assembly", 0.015, tuple(head_mm_to_base([115.6, 0.0, 170.0])), (0.018, 0.066, 0.03))


def profiles() -> list[dict]:
    cur = load_budget("p3_current_head.json")
    new = load_budget("p3_new_head_shell.json")
    kp80 = {"kp": KP_NOMINAL * 0.8}
    return [
        {"name": "upstream", "label": "上游模型（對照 11-25）", "items": [], "model": {}},
        {"name": "current_nominal", "label": "現在的頭（估計值）", "items": budget_items(cur, "nominal"), "model": {}},
        {"name": "current_high", "label": "現在的頭（各元件取上限）", "items": budget_items(cur, "high"), "model": {}},
        {"name": "new_low", "label": "新頭殼（各元件取下限）", "items": budget_items(new, "low"), "model": {}},
        {"name": "new_nominal", "label": "新頭殼（估計值）", "items": budget_items(new, "nominal"), "model": {}},
        {"name": "new_high", "label": "新頭殼（各元件取上限）", "items": budget_items(new, "high"), "model": {}},
        {"name": "new_nominal_camera", "label": "新頭殼（估計值）＋鏡頭", "items": budget_items(new, "nominal") + [camera_item()], "model": {}},
        {"name": "current_nominal_kp80", "label": "現在的頭（估計值），舵機 kp −20%", "items": budget_items(cur, "nominal"), "model": kp80},
        {"name": "new_nominal_kp80", "label": "新頭殼（估計值），舵機 kp −20%", "items": budget_items(new, "nominal"), "model": kp80},
        {"name": "new_high_kp80", "label": "新頭殼（上限），舵機 kp −20%", "items": budget_items(new, "high"), "model": kp80},
    ]


# --------------------------------------------------------------------------- 共用統計
class Recorder:
    """每個控制週期記一筆：傾角、關節角、足底接觸、舵機出力。"""

    def __init__(self, sim: WalkSim):
        self.sim = sim
        self.roll, self.pitch, self.tilt, self.z = [], [], [], []
        self.q, self.cl, self.cr, self.force, self.err = [], [], [], [], []

    def add(self, info) -> None:
        s = self.sim
        self.roll.append(math.degrees(info.roll))
        self.pitch.append(math.degrees(info.pitch))
        self.tilt.append(info.tilt_deg)
        self.z.append(info.z)
        q = s.joint_positions()
        self.q.append(q)
        self.cl.append(info.contact_left)
        self.cr.append(info.contact_right)
        f = s.d.actuator_force[s._act]
        self.force.append(np.abs(f))
        self.err.append(np.abs(s.motor_targets - q))

    def summary(self) -> dict:
        q = np.array(self.q)
        home = np.array([HOME_POSE[n] for n in POLICY_JOINTS])
        force = np.array(self.force)
        err = np.array(self.err)
        joints = {}
        for i in LEG_IDX + list(range(5, 9)):
            n = POLICY_JOINTS[i]
            joints[n] = {
                "min_deg": round(math.degrees(q[:, i].min()), 1),
                "max_deg": round(math.degrees(q[:, i].max()), 1),
                "span_deg": round(math.degrees(q[:, i].max() - q[:, i].min()), 1),
                "max_dev_from_home_deg": round(math.degrees(np.abs(q[:, i] - home[i]).max()), 1),
            }
        return {
            "roll_deg": {"mean": round(float(np.mean(self.roll)), 2), "min": round(float(np.min(self.roll)), 2), "max": round(float(np.max(self.roll)), 2)},
            "pitch_deg": {"mean": round(float(np.mean(self.pitch)), 2), "min": round(float(np.min(self.pitch)), 2), "max": round(float(np.max(self.pitch)), 2)},
            "tilt_deg": {"mean": round(float(np.mean(self.tilt)), 2), "p95": round(float(np.percentile(self.tilt, 95)), 2), "max": round(float(np.max(self.tilt)), 2)},
            "base_z_m": {"mean": round(float(np.mean(self.z)), 4), "min": round(float(np.min(self.z)), 4)},
            "joints": joints,
            "leg_force_Nm": {
                "max": round(float(force[:, LEG_IDX].max()), 3),
                "p95": round(float(np.percentile(force[:, LEG_IDX], 95)), 3),
                "saturated_fraction": round(float((force[:, LEG_IDX] >= FORCE_LIMIT - 1e-3).mean()), 4),
                "by_joint_max": {POLICY_JOINTS[i]: round(float(force[:, i].max()), 3) for i in LEG_IDX},
            },
            "head_force_Nm_max": {POLICY_JOINTS[i]: round(float(force[:, i].max()), 3) for i in range(5, 9)},
            "tracking_err_deg_max": round(math.degrees(float(err[:, LEG_IDX].max())), 1),
            "contacts": contact_stats(self.cl, self.cr),
        }


#: 足底接觸的去彈跳：狀態要連續維持這麼多個控制週期（40 ms）才算改變。模擬裡腳落地會彈幾下，
#: 實機的足底開關也會；A 線讀開關時要用同樣（或更長）的去彈跳，數字才對得上。
DEBOUNCE_STEPS = 2


def debounce(c: np.ndarray, n: int = DEBOUNCE_STEPS) -> np.ndarray:
    out = np.empty_like(c)
    state, run, last = bool(c[0]), 0, bool(c[0])
    for i, v in enumerate(c):
        v = bool(v)
        run = run + 1 if v == last else 1
        last = v
        if v != state and run >= n:
            state = v
        out[i] = state
    return out


def contact_stats(cl: list[bool], cr: list[bool]) -> dict:
    """足底接觸的時序（先去彈跳）：落地次數、步頻、單腳支撐與雙腳離地的比例、每次離地多久。"""
    raw_l, raw_r = np.array(cl, dtype=bool), np.array(cr, dtype=bool)
    raw_td = int(np.sum(raw_l[1:] & ~raw_l[:-1]) + np.sum(raw_r[1:] & ~raw_r[:-1]))
    cl, cr = debounce(raw_l), debounce(raw_r)
    n = len(cl)
    T = n * CONTROL_DT
    out = {"seconds": round(T, 2), "debounce_ms": DEBOUNCE_STEPS * 20, "raw_touchdowns_both_feet": raw_td}
    for name, c in (("left", cl), ("right", cr)):
        td = np.nonzero(c[1:] & ~c[:-1])[0]
        lo = np.nonzero(~c[1:] & c[:-1])[0]
        swings = []
        for s in lo:
            nxt = td[td > s]
            if len(nxt):
                swings.append((nxt[0] - s) * CONTROL_DT)
        out[name] = {
            "touchdowns": int(len(td)),
            "touchdowns_per_s": round(len(td) / T, 3) if T > 0 else 0.0,
            "contact_fraction": round(float(c.mean()), 3),
            "swing_s_mean": round(float(np.mean(swings)), 3) if swings else None,
            "swing_s_max": round(float(np.max(swings)), 3) if swings else None,
        }
    out["double_support_fraction"] = round(float((cl & cr).mean()), 3)
    out["single_support_fraction"] = round(float((cl ^ cr).mean()), 3)
    out["flight_fraction"] = round(float((~cl & ~cr).mean()), 3)
    # 左右交替：左腳落地與右腳落地的間隔（理想是半個週期）。
    tdl = np.nonzero(cl[1:] & ~cl[:-1])[0]
    tdr = np.nonzero(cr[1:] & ~cr[:-1])[0]
    lag = []
    for t in tdl:
        nx = tdr[tdr > t]
        if len(nx):
            lag.append((nx[0] - t) * CONTROL_DT)
    out["left_to_right_touchdown_s_mean"] = round(float(np.mean(lag)), 3) if lag else None
    return out


def dominant_freq_hz(x: np.ndarray) -> float | None:
    """訊號的主頻（去掉平均後做 FFT）。"""
    x = np.asarray(x, dtype=float)
    if len(x) < 32 or np.ptp(x) < 1e-4:
        return None
    x = x - x.mean()
    f = np.fft.rfftfreq(len(x), CONTROL_DT)
    p = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    p[0] = 0
    return round(float(f[int(np.argmax(p))]), 3)


# --------------------------------------------------------------------------- 第 1 段：架高
def suspended_model(opts: ModelOptions) -> mujoco.MjModel:
    """機身用 weld 固定在空中（腳底離地約 LIFT_M）。模擬「架高、腳不著地」。"""
    from .model import build_spec

    spec = build_spec(opts)
    base = spec.body("base")
    base.pos = [0.0, 0.0, 0.15 + LIFT_M]
    eq = spec.add_equality(type=mujoco.mjtEq.mjEQ_WELD, objtype=mujoco.mjtObj.mjOBJ_BODY, name1="base")
    # weld 的資料（12 個）：anchor(3)、relpose 位置(3)、relpose 四元數(4)、torquescale、保留。relpose 全 0 表示由 qpos0（上面設的高度）自動算。
    eq.data = np.array([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0], dtype=float)
    return spec.compile()


def stage_suspended(opts: ModelOptions, seconds: float = 8.0) -> dict:
    """架高：腳離地，足底開關一直是「沒接觸」。指令 0、0.10、0.15 各跑一次。

    上游策略訓練時腳一直在地上，所以架高時的輸出是「訓練範圍外」的行為；這裡只描述它在模擬裡長什麼樣。
    """
    out = {}
    for label, cmd in (("cmd_zero", [0, 0, 0]), ("vx_0.10", [0.10, 0, 0]), ("vx_0.15", [0.15, 0, 0]), ("yaw_1.0", [0, 0, 1.0])):
        m = suspended_model(opts)
        sim = WalkSim(SimOptions(model=opts), model=m)
        q0 = m.jnt_qposadr[m.joint("floating_base").id]
        sim.d.qpos[q0 + 2] = 0.15 + LIFT_M
        mujoco.mj_forward(m, sim.d)
        rec = Recorder(sim)
        acts = []
        for _ in range(int(seconds * HZ)):
            info = sim.step(cmd)
            rec.add(info)
            acts.append(np.abs(sim.last_action[LEG_IDX]).max())
        s = rec.summary()
        q = np.array(rec.q)
        half = len(q) // 2
        s["any_foot_contact"] = bool(any(rec.cl) or any(rec.cr))
        s["hip_pitch_freq_hz"] = dominant_freq_hz(q[half:, POLICY_JOINTS.index("left_hip_pitch")])
        s["knee_freq_hz"] = dominant_freq_hz(q[half:, POLICY_JOINTS.index("left_knee")])
        s["action_abs_max"] = round(float(np.max(acts)), 3)
        s["left_right_hip_pitch_corr"] = round(
            float(np.corrcoef(q[half:, POLICY_JOINTS.index("left_hip_pitch")], q[half:, POLICY_JOINTS.index("right_hip_pitch")])[0, 1]), 3
        )
        for k in ("roll_deg", "pitch_deg", "tilt_deg", "base_z_m", "contacts"):
            s.pop(k)
        out[label] = s
    return out


# --------------------------------------------------------------------------- 第 2 段：著地站立／原地踏步
def stage_ground(opts: ModelOptions, phases: list[int], seconds: float = 10.0) -> dict:
    """放回地上：指令 0 站立，以及可以「原地踏步」的候選指令（原地轉）。每個指令跑幾個起步相位。"""
    out = {}
    for label, cmd in (("stand_zero", [0, 0, 0]), ("turn_+0.6", [0, 0, 0.6]), ("turn_-0.6", [0, 0, -0.6]), ("turn_+1.0", [0, 0, 1.0]), ("turn_+0.3", [0, 0, 0.3])):
        runs = []
        for k in phases:
            sim = WalkSim(SimOptions(model=opts))
            run_segment(sim, [0, 0, 0], (50 + k) / HZ)
            rec = Recorder(sim)
            tr = Track(sim)
            fell = False
            for _ in range(int(seconds * HZ)):
                info = sim.step(cmd)
                tr.update()
                rec.add(info)
                if info.fallen:
                    fell = True
                    break
            s = rec.summary()
            s["fallen"] = fell
            s["stepping_fraction"] = round(1.0 - s["contacts"]["double_support_fraction"], 3)
            s["drift_m"] = round(math.hypot(tr.fwd, tr.left), 3)
            s["yaw_rate_mean"] = round(tr.yaw / (len(rec.tilt) * CONTROL_DT), 3)
            runs.append(s)
        out[label] = aggregate(runs)
    return out


# --------------------------------------------------------------------------- 第 3 段：慢走、起步、停下
def stage_walk(opts: ModelOptions, phases: list[int]) -> dict:
    """慢走：0.10、0.12、0.15 直走 10 秒（取後 6 秒算穩態），以及起步到 90% 速度、指令歸零後停下的時間。"""
    out = {}
    for v in (0.10, 0.12, 0.15):
        runs = []
        for k in phases:
            sim = WalkSim(SimOptions(model=opts))
            run_segment(sim, [0, 0, 0], (50 + k) / HZ)
            run_segment(sim, [v, 0, 0], 4.0)
            rec = Recorder(sim)
            tr = Track(sim)
            fell = False
            n = int(6.0 * HZ)
            vxb = []
            for _ in range(n):
                info = sim.step([v, 0, 0])
                tr.update()
                rec.add(info)
                vxb.append(info.vx_body)
                if info.fallen:
                    fell = True
                    break
            s = rec.summary()
            T = len(rec.tilt) * CONTROL_DT
            s["fallen"] = fell
            s["speed_m_s"] = round(tr.fwd / T, 4)
            s["lateral_drift_m_per_m"] = round(tr.left / tr.fwd, 3) if abs(tr.fwd) > 1e-3 else None
            s["yaw_drift_deg_per_m"] = round(math.degrees(tr.yaw) / tr.fwd, 2) if abs(tr.fwd) > 1e-3 else None
            s["stepping_fraction"] = round(1.0 - s["contacts"]["double_support_fraction"], 3)
            runs.append(s)
        out[f"vx_{v:.2f}"] = aggregate(runs)
    out["start_stop"] = start_stop(opts, phases)
    return out


def start_stop(opts: ModelOptions, phases: list[int], v: float = 0.15) -> dict:
    """起步：第一次有腳離地、1 秒平均速度到穩態 90%。停下：指令歸零（照 ADR-0009 的加速度限制往下降）到兩腳著地持續 0.3 s。"""
    from .measure import ramp

    rows = {"t_first_step_s": [], "t_90pct_s": [], "t_stop_s": [], "stop_slide_m": [], "stop_reached": 0}
    for k in phases:
        sim = WalkSim(SimOptions(model=opts))
        run_segment(sim, [0, 0, 0], (50 + k) / HZ)
        cur = np.zeros(7)
        xs, first = [], None
        for i in range(int(8 * HZ)):
            cur = ramp(cur, np.array([v, 0, 0, 0, 0, 0, 0]))
            info = sim.step(cur)
            xs.append((info.x, info.y))
            if first is None and not (info.contact_left and info.contact_right):
                first = i
        xs = np.array(xs)
        dist = np.concatenate([[0], np.cumsum(np.hypot(*np.diff(xs, axis=0).T))])
        v_ss = (dist[-1] - dist[-150]) / (150 * CONTROL_DT)
        w = 50
        vv = (dist[w:] - dist[:-w]) / (w * CONTROL_DT)
        idx = int(np.argmax(vv >= 0.9 * v_ss))
        rows["t_first_step_s"].append((first or 0) * CONTROL_DT)
        rows["t_90pct_s"].append((idx + w) * CONTROL_DT)
        p0 = np.array(sim.base_pose()[:2])
        run = 0
        for i in range(int(5 * HZ)):
            cur = ramp(cur, np.zeros(7))
            info = sim.step(cur)
            run = run + 1 if (info.contact_left and info.contact_right) else 0
            if run >= int(0.3 * HZ):
                rows["t_stop_s"].append((i + 1) * CONTROL_DT)
                rows["stop_slide_m"].append(float(np.hypot(*(np.array(sim.base_pose()[:2]) - p0))))
                rows["stop_reached"] += 1
                break
    st = lambda a: {"mean": round(float(np.mean(a)), 3), "max": round(float(np.max(a)), 3)} if a else None  # noqa: E731
    return {
        "cmd_vx": v,
        "limited": True,
        "n": len(phases),
        "t_first_step_s": st(rows["t_first_step_s"]),
        "t_to_90pct_s": st(rows["t_90pct_s"]),
        "t_stop_both_feet_0p3s_s": st(rows["t_stop_s"]),
        "stop_slide_m": st(rows["stop_slide_m"]),
        "stop_reached": rows["stop_reached"],
    }


def aggregate(runs: list[dict]) -> dict:
    """把多個起步相位的結果合成一筆：取最壞的範圍（最小的 min、最大的 max）與平均。"""
    out = {"n": len(runs), "fallen": int(sum(r.get("fallen", False) for r in runs))}
    for key in ("stepping_fraction", "drift_m", "yaw_rate_mean", "speed_m_s", "lateral_drift_m_per_m", "yaw_drift_deg_per_m"):
        vals = [r[key] for r in runs if r.get(key) is not None]
        if vals:
            out[key] = {"mean": round(float(np.mean(vals)), 4), "min": round(float(np.min(vals)), 4), "max": round(float(np.max(vals)), 4)}
    for key in ("roll_deg", "pitch_deg"):
        out[key] = {
            "mean": round(float(np.mean([r[key]["mean"] for r in runs])), 2),
            "min": round(float(np.min([r[key]["min"] for r in runs])), 2),
            "max": round(float(np.max([r[key]["max"] for r in runs])), 2),
        }
    out["tilt_deg"] = {"mean": round(float(np.mean([r["tilt_deg"]["mean"] for r in runs])), 2), "p95_max": round(float(np.max([r["tilt_deg"]["p95"] for r in runs])), 2), "max": round(float(np.max([r["tilt_deg"]["max"] for r in runs])), 2)}
    out["base_z_m"] = {"mean": round(float(np.mean([r["base_z_m"]["mean"] for r in runs])), 4), "min": round(float(np.min([r["base_z_m"]["min"] for r in runs])), 4)}
    out["joints"] = {
        j: {
            "min_deg": round(float(np.min([r["joints"][j]["min_deg"] for r in runs])), 1),
            "max_deg": round(float(np.max([r["joints"][j]["max_deg"] for r in runs])), 1),
            "span_deg_max": round(float(np.max([r["joints"][j]["span_deg"] for r in runs])), 1),
        }
        for j in runs[0]["joints"]
    }
    out["leg_force_Nm_max"] = round(float(np.max([r["leg_force_Nm"]["max"] for r in runs])), 3)
    out["leg_force_Nm_p95_max"] = round(float(np.max([r["leg_force_Nm"]["p95"] for r in runs])), 3)
    out["leg_force_saturated_fraction_max"] = round(float(np.max([r["leg_force_Nm"]["saturated_fraction"] for r in runs])), 4)
    out["leg_force_by_joint_max"] = {j: round(float(np.max([r["leg_force_Nm"]["by_joint_max"][j] for r in runs])), 3) for j in runs[0]["leg_force_Nm"]["by_joint_max"]}
    out["tracking_err_deg_max"] = round(float(np.max([r["tracking_err_deg_max"] for r in runs])), 1)
    c = [r["contacts"] for r in runs]
    out["contacts"] = {
        "touchdowns_per_s_per_foot": {
            "mean": round(float(np.mean([(x["left"]["touchdowns_per_s"] + x["right"]["touchdowns_per_s"]) / 2 for x in c])), 3),
            "min": round(float(np.min([min(x["left"]["touchdowns_per_s"], x["right"]["touchdowns_per_s"]) for x in c])), 3),
            "max": round(float(np.max([max(x["left"]["touchdowns_per_s"], x["right"]["touchdowns_per_s"]) for x in c])), 3),
        },
        "double_support_fraction": {"mean": round(float(np.mean([x["double_support_fraction"] for x in c])), 3), "min": round(float(np.min([x["double_support_fraction"] for x in c])), 3), "max": round(float(np.max([x["double_support_fraction"] for x in c])), 3)},
        "single_support_fraction_mean": round(float(np.mean([x["single_support_fraction"] for x in c])), 3),
        "flight_fraction_max": round(float(np.max([x["flight_fraction"] for x in c])), 3),
        "swing_s_mean": _mean_nonnull([x["left"]["swing_s_mean"] for x in c] + [x["right"]["swing_s_mean"] for x in c]),
        "swing_s_max": _max_nonnull([x["left"]["swing_s_max"] for x in c] + [x["right"]["swing_s_max"] for x in c]),
        "left_to_right_touchdown_s_mean": _mean_nonnull([x["left_to_right_touchdown_s_mean"] for x in c]),
    }
    return out


def _mean_nonnull(v):
    v = [x for x in v if x is not None]
    return round(float(np.mean(v)), 3) if v else None


def _max_nonnull(v):
    v = [x for x in v if x is not None]
    return round(float(np.max(v)), 3) if v else None


# --------------------------------------------------------------------------- 頭不回正時走路
HEAD_WALK_CASES = [
    ("head_yaw", 5, v) for v in (0.1, 0.2, 0.3, 0.5, -0.1, -0.2, -0.3, -0.5)
] + [("neck_pitch", 3, v) for v in (0.1, 0.2, 0.3, -0.1, -0.2)] + [("head_pitch", 4, v) for v in (0.1, 0.2, 0.3, -0.1, -0.2, -0.3)] + [("head_roll", 6, v) for v in (0.2, -0.2)]


def head_walking(opts: ModelOptions, phases: list[int]) -> list[dict]:
    """先以 vx 0.15 走 3 秒，再把頭以 1 rad/s 轉到目標、繼續走 6 秒。看速度、還有沒有在踏步、會不會跌倒。"""
    rows = []
    for name, idx, val in HEAD_WALK_CASES:
        speeds, steps, fell, tilt = [], [], 0, []
        for k in phases:
            sim = WalkSim(SimOptions(model=opts))
            run_segment(sim, [0, 0, 0], (50 + k) / HZ)
            run_segment(sim, [0.15, 0, 0], 3.0)
            cmd = np.zeros(7)
            cmd[0] = 0.15
            n_ramp = max(1, int(math.ceil(abs(val) / CONTROL_DT)))
            worst = 0.0
            for s in range(n_ramp):
                cmd[idx] = val * (s + 1) / n_ramp
                info = sim.step(cmd)
                worst = max(worst, info.tilt_deg)
            tr, infos, _ = run_segment(sim, cmd, 6.0)
            worst = max(worst, max(i.tilt_deg for i in infos))
            tilt.append(worst)
            if infos[-1].fallen:
                fell += 1
                continue
            speeds.append(tr.fwd / (len(infos) * CONTROL_DT))
            steps.append(stepping_fraction(infos))
        rows.append(
            {
                "joint": name,
                "cmd_rad": val,
                "n": len(phases),
                "fallen": fell,
                "speed_m_s_mean": round(float(np.mean(speeds)), 4) if speeds else None,
                "speed_m_s_min": round(float(np.min(speeds)), 4) if speeds else None,
                "still_walking": int(sum(1 for s, sp in zip(steps, speeds) if s > 0.2 and sp > 0.05)),
                "tilt_max_deg": round(float(np.max(tilt)), 1),
            }
        )
    return rows


# --------------------------------------------------------------------------- 主流程
def weekend_profile(args) -> dict:
    profile, phases, quick = args
    opts = _opts(profile)
    return {
        "name": profile["name"],
        "stage1_suspended": stage_suspended(opts, 4.0 if quick else 8.0),
        "stage2_ground": stage_ground(opts, phases, 5.0 if quick else 10.0),
        "stage3_walk": stage_walk(opts, phases),
        "head_walking": head_walking(opts, phases[:3] if not quick else phases[:1]),
    }


def run_all(quick: bool = False, workers: int | None = None) -> dict:
    phases = [0, 9, 18] if quick else list(range(0, PHASE_PERIOD_STEPS, 3))
    seeds = 3 if quick else 40
    secs = 10.0 if quick else 60.0
    stand_secs = 5.0 if quick else 20.0
    profs = profiles()
    if quick:
        profs = [p for p in profs if p["name"] in ("upstream", "new_nominal")]
    workers = workers or min(2 * len(profs), os.cpu_count() or 1)
    with ProcessPoolExecutor(max_workers=workers) as ex:
        base_f = [ex.submit(measure_profile, (p, phases, seeds, secs, stand_secs)) for p in profs]
        wk_f = [ex.submit(weekend_profile, (p, phases, quick)) for p in profs]
        base = [f.result() for f in base_f]
        wk = {r["name"]: r for r in (f.result() for f in wk_f)}
    for b in base:
        b.update({k: v for k, v in wk[b["name"]].items() if k != "name"})
        b["label"] = next(p["label"] for p in profs if p["name"] == b["name"])
    cur = load_budget("p3_current_head.json")
    new = load_budget("p3_new_head_shell.json")
    return {
        "simulated": True,
        "note": "MuJoCo 模擬值（上游策略 BEST_WALK_ONNX_2.onnx、walk_sim 模型）；加裝件的重量與位置都是估計，沒有秤過，不是實機量測",
        "budgets": {
            "current": {"file": "sim/mass_budget/p3_current_head.json", "version": cur["version"], "date": cur["date"]},
            "new": {"file": "sim/mass_budget/p3_new_head_shell.json", "version": new["version"], "date": new["date"]},
        },
        "onset_phases": phases,
        "fall_rate_seeds": seeds,
        "fall_rate_seconds": secs,
        "suspend_lift_m": LIFT_M,
        "profiles": base,
    }



# --------------------------------------------------------------------------- runtime 的差異
def runtime_like_check(profile: dict, phases: list[int]) -> dict:
    """上游 runtime（376de65）把「馬達目標每圈最多變 5.24 rad/s × 0.02 s」那段註解掉了，模擬預設照 Playground 有開。

    這裡把它關掉（`motor_speed_limit=False`）重跑站立、慢走、原地轉，看實機那種接法會不會不一樣。
    """
    opts = _opts(profile)
    out = {}
    for limit in (True, False):
        rows = {}
        for label, cmd in (("stand_zero", [0, 0, 0]), ("vx_0.10", [0.10, 0, 0]), ("vx_0.15", [0.15, 0, 0]), ("turn_+0.6", [0, 0, 0.6]), ("vx_-0.15", [-0.15, 0, 0])):
            sp, st, fell, tilt = [], [], 0, []
            for k in phases:
                sim = WalkSim(SimOptions(model=opts, motor_speed_limit=limit))
                run_segment(sim, [0, 0, 0], (50 + k) / HZ)
                run_segment(sim, cmd, 3.0)
                tr, infos, _ = run_segment(sim, cmd, 5.0)
                tilt.append(max(i.tilt_deg for i in infos))
                if infos[-1].fallen:
                    fell += 1
                    continue
                T = len(infos) * CONTROL_DT
                sp.append(tr.fwd / T if label != "turn_+0.6" else tr.yaw / T)
                st.append(stepping_fraction(infos))
            rows[label] = {
                "fallen": fell,
                "speed_mean": round(float(np.mean(sp)), 4) if sp else None,
                "stepping_runs": int(sum(1 for s in st if s > 0.2)),
                "tilt_max_deg": round(float(np.max(tilt)), 1),
            }
        out["speed_limit_on" if limit else "speed_limit_off_runtime"] = rows
    return {"name": profile["name"], "n": len(phases), **out}


def add_runtime_check(path: Path, names=("upstream", "current_nominal", "new_nominal", "new_high", "new_nominal_kp80")) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    profs = [p for p in profiles() if p["name"] in names]
    with ProcessPoolExecutor(max_workers=len(profs)) as ex:
        res = list(ex.map(runtime_like_check, profs, [data["onset_phases"]] * len(profs)))
    data["runtime_like"] = {
        "note": "上游 runtime 沒有開馬達目標的速度限制；這裡比較開／關兩種接法（模擬）",
        "profiles": res,
    }
    path.write_text(dumps(data), encoding="utf-8")


# --------------------------------------------------------------------------- 對策試驗
def _counter_job(args) -> dict:
    from .measure import fall_rate

    name, label, limits, kp = args
    p = next(x for x in profiles() if x["name"] == name)
    mk = {"mass_items": tuple(p["items"]), **p["model"]}
    if kp is not None:
        mk["kp"] = kp
    r = fall_rate(40, 60.0, label=label, limited=True, limits=limits, model_kw=mk)
    return {"profile": name, "label": label, "limits_vx_vy_yaw": list(limits), "kp": round(mk.get("kp", KP_NOMINAL), 3), **{k: r[k] for k in ("falls", "fall_rate", "tilt_max_deg_p50", "tilt_max_deg_worst")}}


COUNTER_JOBS = [
    ("new_high_kp80", "上游範圍（對照）", (0.15, 0.2, 1.0), None),
    ("new_high_kp80", "室內上限 vx 0.10、vy 0.10、yaw 0.6", (0.10, 0.10, 0.6), None),
    ("new_high_kp80", "不側移：vx 0.15、vy 0、yaw 1.0", (0.15, 0.0, 1.0), None),
    ("new_high_kp80", "不側移、yaw 0.6", (0.15, 0.0, 0.6), None),
    ("new_high", "舵機 kp −10%", (0.15, 0.2, 1.0), KP_NOMINAL * 0.9),
    ("new_nominal", "舵機 kp −30%", (0.15, 0.2, 1.0), KP_NOMINAL * 0.7),
    ("current_nominal", "舵機 kp −30%", (0.15, 0.2, 1.0), KP_NOMINAL * 0.7),
    ("upstream", "舵機 kp −30%", (0.15, 0.2, 1.0), KP_NOMINAL * 0.7),
]


def add_countermeasures(path: Path, workers: int | None = None) -> None:
    """隨機指令跌倒率（40 個種子 × 60 秒）的對策試驗：限制指令範圍、舵機強弱。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    with ProcessPoolExecutor(max_workers=workers or min(len(COUNTER_JOBS), os.cpu_count() or 1)) as ex:
        res = list(ex.map(_counter_job, COUNTER_JOBS))
    data["countermeasures"] = {"note": "measure.fall_rate：40 個種子 × 60 秒、隨機指令、ADR-0009 加速度限制、訓練等級的感測雜訊（模擬）", "rows": res}
    path.write_text(dumps(data), encoding="utf-8")



def _stage1_job(name: str) -> tuple[str, dict]:
    p = next(x for x in profiles() if x["name"] == name)
    return name, stage_suspended(_opts(p))


def refresh_stage1(path: Path, workers: int | None = None) -> None:
    """只重跑第 1 段（架高），更新既有的資料檔。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    names = [p["name"] for p in data["profiles"]]
    with ProcessPoolExecutor(max_workers=workers or min(len(names), os.cpu_count() or 1)) as ex:
        res = dict(ex.map(_stage1_job, names))
    for p in data["profiles"]:
        p["stage1_suspended"] = res[p["name"]]
    path.write_text(dumps(data), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--workers", type=int, default=None)
    ap.add_argument("--extras-only", action="store_true", help="只在既有的 --out 檔案補上 runtime 對照與對策試驗")
    a = ap.parse_args(argv)
    if a.extras_only:
        add_runtime_check(a.out)
        add_countermeasures(a.out, a.workers)
        print(f"補上 runtime 對照與對策試驗：{a.out}")
        return 0
    out = run_all(quick=a.quick, workers=a.workers)
    text = dumps(out).rstrip("\n")
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(text + "\n", encoding="utf-8")
        add_runtime_check(a.out)
        add_countermeasures(a.out, a.workers)
        print(f"寫入 {a.out}")
    else:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
