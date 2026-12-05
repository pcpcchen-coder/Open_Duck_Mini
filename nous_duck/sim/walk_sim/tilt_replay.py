"""第一次著地（2026-12-05）左轉被 10° 傾角保護停下：在模擬裡重現，分出「真的傾斜」和「加速度造成的假傾角」。

驗證層級：**模擬**。實機數據在 docs/validation/walk-first-2026-12-05.md（A 線，PR #159）。

做法：
1. 用實測 2560 g（含 21700）的質量模型（weigh_check 的兩種分配：多出來的重量照名目放、全部放頭），
   舵機強度照模型與弱 20%。
2. 照實機的順序：站好暫停（策略不跑）→ 第一筆 IMU 當傾角基準 → yaw 指令照 ADR-0009 §2.5 的斜坡升到 0.6 →
   走 3 秒 → 指令 0 再 2 秒。相位起點掃 0～26（實機暫停時相位停在哪裡不知道）。
3. 每個控制週期（50 Hz，和實機 `sense()` 同頻）算幾種「相對站好時」的傾角：
   - `true`：模擬裡真正的機身姿態（重力方向在機身座標裡轉了多少）。這是答案。
   - `accel_raw`：和 duckd `fall.py` 一樣，直接拿加速度計的向量跟基準比（沒有濾波）。
   - `accel_lpf_*`：加速度先過一階低通（時間常數 0.1／0.2／0.5 s）再比。
   - `comp_*`：互補濾波（陀螺儀積分＋加速度慢慢修正，時間常數 0.5／1 s）。近似 BNO055 融合模式的 `gravity` 向量
     （BNO055 實際的融合演算法沒公開，這裡只是同一類方法）。
4. 每一種都用 fall.py 的判斷：超過門檻持續 0.2 s 就停。統計各門檻會不會停。
5. 推倒測試：站著時從側面／前面推機身，推到真的倒，量每一種方法比「真傾角到 45°」提早多少觸發。
   改算法不能讓真的要倒時太晚停。

模型的加速度計是理想的（沒有雜訊、沒有 BNO055 內部濾波、腳底沒有橡膠彈性以外的衝擊細節），
所以落地衝擊的尖峰和實機不會一樣，只能看趨勢。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from .measure import HZ, ramp
from .model import CONTROL_DT
from .sim import PHASE_PERIOD_STEPS, SimOptions, WalkSim
from .weigh_check import nominal_masses, battery_delta_g, opts_for

G = 9.81
HOLD_S = 0.2  # fall.py REL_HOLD_S
THRESHOLDS = (10.0, 15.0, 20.0, 25.0)
LPF_TAUS = (0.1, 0.2, 0.5)
COMP_TAUS = (0.5, 1.0)
#: 互補濾波：|a| 和 g 差太多（落地衝擊、甩動）時這一筆不拿來修正，只靠陀螺儀。
COMP_GATE = 0.25
MEASURED_TOTAL_G = 2560.0


def _angle(a: np.ndarray, b: np.ndarray) -> float:
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    if na < 1e-9 or nb < 1e-9:
        return float("nan")
    return math.degrees(math.acos(max(-1.0, min(1.0, float(a @ b) / (na * nb)))))


class TiltEstimators:
    """同一串 IMU 讀值，算各種「相對基準」的傾角。輸入是機身座標的加速度計（含重力，靜止時 +g 朝上）與陀螺儀。"""

    def __init__(self, acc0: np.ndarray, dt: float = CONTROL_DT):
        self.dt = dt
        self.base = acc0 / np.linalg.norm(acc0)
        self.lpf = {tau: acc0.copy() for tau in LPF_TAUS}
        self.comp = {tau: self.base.copy() for tau in COMP_TAUS}

    def update(self, acc: np.ndarray, gyro: np.ndarray) -> dict:
        out = {"accel_raw": _angle(acc, self.base)}
        for tau, v in self.lpf.items():
            k = self.dt / (tau + self.dt)
            v += k * (acc - v)
            out[f"accel_lpf_{tau:g}"] = _angle(v, self.base)
        n = np.linalg.norm(acc)
        trust = abs(n - G) < COMP_GATE * G
        for tau, g in self.comp.items():
            # 世界固定的向量在機身座標裡的變化：dg/dt = −ω × g
            g = g - np.cross(gyro, g) * self.dt
            if trust:
                k = self.dt / (tau + self.dt)
                g = (1 - k) * g + k * (acc / n)
            g /= np.linalg.norm(g)
            self.comp[tau] = g
            out[f"comp_{tau:g}"] = _angle(g, self.base)
        return out


METHODS = ["true", "accel_raw"] + [f"accel_lpf_{t:g}" for t in LPF_TAUS] + [f"comp_{t:g}" for t in COMP_TAUS]


def _gravity_body(sim: WalkSim) -> np.ndarray:
    R = sim.d.xmat[sim._base].reshape(3, 3)
    return R.T @ np.array([0.0, 0.0, 1.0])


def _first_trigger(ts: list[float], vals: list[float], thr: float) -> float | None:
    """fall.py 的判斷：超過門檻開始計時，持續 HOLD_S 就觸發。回傳觸發時間。"""
    since = None
    for t, v in zip(ts, vals):
        if v == v and v > thr:
            if since is None:
                since = t
            elif t - since >= HOLD_S - 1e-9:
                return t
        else:
            since = None
    return None


def mass_cases() -> list[dict]:
    nom = nominal_masses()["total_g"]
    bat = battery_delta_g()
    return [
        {"name": "21700_head_rest", "label": "扣掉 21700，剩下的放頭", "head_g": round(MEASURED_TOTAL_G - nom - bat, 1), "battery": True},
        {"name": "all_in_head", "label": "21700 不比 18650 重，差額全放頭（最保守）", "head_g": round(MEASURED_TOTAL_G - nom, 1), "battery": False},
    ]


def replay_one(args) -> dict:
    """一次著地起步：暫停站好 → 基準 → 指令斜坡 → 走 → 停。回傳每種方法的峰值與觸發。"""
    case, kp_scale, cmd, phase0, walk_s, stop_s, keep_trace = args
    opts = opts_for(case["head_g"], 0.0, kp_scale, case["battery"])
    sim = WalkSim(SimOptions(model=opts))
    sim.hold(int(1.0 * HZ))  # 暫停：策略不跑，舵機維持站姿
    sim.imitation_i = float(phase0 - 1)  # step() 會先加 1
    gyro, acc = sim.imu()
    est = TiltEstimators(acc)
    g0 = _gravity_body(sim)
    ts, series = [], {k: [] for k in METHODS}
    rate, feet, tilt_abs = [], [], []
    cur = np.zeros(3)
    target = np.array(cmd, dtype=float)
    n_walk, n_stop = int(walk_s * HZ), int(stop_s * HZ)
    fallen = False
    for i in range(n_walk + n_stop):
        cur = ramp(cur, target if i < n_walk else np.zeros(3))
        info = sim.step(list(cur))
        gyro, acc = sim.imu()
        e = est.update(acc, gyro)
        e["true"] = _angle(_gravity_body(sim), g0)
        ts.append(round((i + 1) * CONTROL_DT, 3))
        for k in METHODS:
            series[k].append(e[k])
        rate.append(float(np.linalg.norm(gyro)))
        feet.append((info.contact_left, info.contact_right))
        tilt_abs.append(info.tilt_deg)
        fallen = fallen or info.fallen
    first = slice(0, int(2.0 * HZ))  # 前 2 秒：對應實機第一步
    row = {
        "case": case["name"], "kp_scale": kp_scale, "cmd": list(cmd), "phase0": phase0, "fallen": fallen,
        "gyro_rate_max_first2s": round(max(rate[first]), 2),
        "peak_first2s": {k: round(float(np.nanmax(series[k][first])), 1) for k in METHODS},
        "peak_all": {k: round(float(np.nanmax(series[k])), 1) for k in METHODS},
        "trigger": {k: {f"{thr:g}": _first_trigger(ts, series[k], thr) for thr in THRESHOLDS} for k in METHODS},
    }
    if keep_trace:
        row["trace"] = {"t": ts, "gyro_rate": [round(v, 3) for v in rate], "feet": feet,
                        **{k: [round(v, 2) for v in series[k]] for k in METHODS}}
    return row


def push_one(args) -> dict:
    """站著（策略跑、指令 0）時推機身，推到倒：每種方法什麼時候觸發，比真傾角 45° 早多少。"""
    case, kp_scale, direction, force_n, phase0 = args
    opts = opts_for(case["head_g"], 0.0, kp_scale, case["battery"])
    sim = WalkSim(SimOptions(model=opts))
    sim.hold(int(1.0 * HZ))
    sim.imitation_i = float(phase0 - 1)
    gyro, acc = sim.imu()
    est = TiltEstimators(acc)
    g0 = _gravity_body(sim)
    vec = {"left": (0, 1, 0), "right": (0, -1, 0), "forward": (1, 0, 0), "back": (-1, 0, 0)}[direction]
    ts, series = [], {k: [] for k in METHODS}
    t_fall = None
    push_from, push_len = int(0.5 * HZ), int(0.1 * HZ)
    for i in range(int(4.0 * HZ)):
        sim.d.xfrc_applied[sim._base, :3] = np.array(vec, float) * force_n if push_from <= i < push_from + push_len else 0.0
        sim.step([0, 0, 0])
        gyro, acc = sim.imu()
        e = est.update(acc, gyro)
        e["true"] = _angle(_gravity_body(sim), g0)
        t = (i + 1) * CONTROL_DT
        ts.append(t)
        for k in METHODS:
            series[k].append(e[k])
        if t_fall is None and sim.info().tilt_deg > 45.0:
            t_fall = t
    sim.d.xfrc_applied[:] = 0
    t_push = push_from * CONTROL_DT
    trig = {k: {f"{thr:g}": _first_trigger(ts, series[k], thr) for thr in THRESHOLDS} for k in METHODS}
    lead = {k: {thr: (None if (t_fall is None or v is None) else round(t_fall - v, 2)) for thr, v in d.items()} for k, d in trig.items()}
    return {"case": case["name"], "kp_scale": kp_scale, "direction": direction, "force_n": force_n, "phase0": phase0,
            "t_push": t_push, "t_fall_45": t_fall, "fell": t_fall is not None,
            "peak": {k: round(float(np.nanmax(series[k])), 1) for k in METHODS}, "trigger": trig, "lead_s": lead}


SCENARIOS = {
    "left_0.6": (0.0, 0.0, 0.6),
    "right_0.6": (0.0, 0.0, -0.6),
    "fwd_0.15": (0.15, 0.0, 0.0),
}


def summarize_replays(rows: list[dict]) -> list[dict]:
    out = []
    keys = sorted({(r["scenario"], r["case"], r["kp_scale"]) for r in rows})
    for sc, case, kp in keys:
        rs = [r for r in rows if (r["scenario"], r["case"], r["kp_scale"]) == (sc, case, kp)]
        s = {"scenario": sc, "case": case, "kp_scale": kp, "n": len(rs), "fallen": sum(r["fallen"] for r in rs),
             "gyro_rate_max_first2s": [round(float(np.median([r["gyro_rate_max_first2s"] for r in rs])), 2), round(max(r["gyro_rate_max_first2s"] for r in rs), 2)]}
        for k in METHODS:
            pk = [r["peak_first2s"][k] for r in rs]
            pa = [r["peak_all"][k] for r in rs]
            s[k] = {"peak_first2s_median": round(float(np.median(pk)), 1), "peak_first2s_max": round(max(pk), 1),
                    "peak_all_max": round(max(pa), 1),
                    "stops": {f"{thr:g}": sum(r["trigger"][k][f"{thr:g}"] is not None for r in rs) for thr in THRESHOLDS}}
        out.append(s)
    return out


def summarize_pushes(rows: list[dict]) -> list[dict]:
    out = []
    for case in sorted({r["case"] for r in rows}):
        for kp in sorted({r["kp_scale"] for r in rows}):
            fell = [r for r in rows if r["case"] == case and r["kp_scale"] == kp and r["fell"]]
            held = [r for r in rows if r["case"] == case and r["kp_scale"] == kp and not r["fell"]]
            s = {"case": case, "kp_scale": kp, "fell": len(fell), "held": len(held)}
            for k in METHODS:
                d = {}
                for thr in THRESHOLDS:
                    leads = [r["lead_s"][k][f"{thr:g}"] for r in fell]
                    miss = sum(v is None for v in leads)
                    got = [v for v in leads if v is not None]
                    # 沒倒的推：觸發了就是「推一下就停」（這種停是對的，但記下來）
                    # 比「用真傾角判斷」晚多少秒觸發（正＝晚）
                    dl = [r["trigger"][k][f"{thr:g}"] - r["trigger"]["true"][f"{thr:g}"] for r in fell
                          if r["trigger"][k][f"{thr:g}"] is not None and r["trigger"]["true"][f"{thr:g}"] is not None]
                    d[f"{thr:g}"] = {"lead_s_min": min(got) if got else None, "lead_s_median": round(float(np.median(got)), 2) if got else None,
                                     "delay_vs_true_s_median": round(float(np.median(dl)), 2) if dl else None,
                                     "delay_vs_true_s_max": round(max(dl), 2) if dl else None,
                                     "missed": miss, "stopped_on_held": sum(r["trigger"][k][f"{thr:g}"] is not None for r in held)}
                s[k] = d
            out.append(s)
    return out


def run_all(workers: int | None = None, quick: bool = False, full: bool = False) -> dict:
    cases = mass_cases()
    kps = (1.0, 0.8)
    phases = list(range(0, PHASE_PERIOD_STEPS, 6 if quick else 2))
    jobs, tags = [], []
    for sc, cmd in SCENARIOS.items():
        for case in cases:
            for kp in kps:
                for p in phases:
                    keep = sc == "left_0.6" and case["name"] == "21700_head_rest" and kp == 1.0 and p in (0, 8, 16)
                    jobs.append((case, kp, cmd, p, 3.0, 2.0, keep))
                    tags.append(sc)
    forces = (6, 9, 12, 15, 20) if quick else (5, 7, 9, 11, 13, 15, 18, 22, 27)
    pjobs = [(case, kp, d, f, p) for case in cases for kp in kps for d in ("left", "right", "forward", "back")
             for f in forces for p in ((0,) if quick else (0, 13))]
    with ProcessPoolExecutor(max_workers=workers or os.cpu_count()) as ex:
        reps = list(ex.map(replay_one, jobs, chunksize=2))
        pushes = list(ex.map(push_one, pjobs, chunksize=2))
    for r, sc in zip(reps, tags):
        r["scenario"] = sc
    traces = [r.pop("trace") | {"phase0": r["phase0"]} for r in reps if "trace" in r]
    return assemble(cases, kps, phases, reps, pushes, traces, full)


def assemble(cases, kps, phases, reps, pushes, traces, full: bool = False) -> dict:
    res = {
        "level": "simulation",
        "note": "模擬值。加速度計是理想的（沒有雜訊與 BNO055 內部濾波），落地衝擊和實機不同，只看趨勢。",
        "measured_total_g": MEASURED_TOTAL_G, "mass_cases": cases, "kp_scales": list(kps), "phases": phases,
        "hold_s": HOLD_S, "thresholds": list(THRESHOLDS), "comp_gate": COMP_GATE,
        "real_reference": {"source": "walk-first-2026-12-05.md §4.3（A 線）", "rel_tilt_peak_deg": 28.5, "abs_tilt_peak_deg": 30.0,
                           "gyro_rate_peak": 1.41, "logged_trigger_deg": [23.5, 16.4], "sample_period_s": 0.4},
        "replay_summary": summarize_replays(reps),
        "push_summary": summarize_pushes(pushes),
        "traces_left_0.6": traces,
    }
    if full:
        res["replays"], res["pushes"] = reps, pushes
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--workers", type=int)
    ap.add_argument("--full", action="store_true", help="輸出每一次的結果（檔案約 0.8 MB）")
    a = ap.parse_args(argv)
    res = run_all(a.workers, a.quick, a.full)
    for s in res["replay_summary"]:
        cells = "  ".join(f"{k}={s[k]['peak_first2s_max']}/{s[k]['stops']['10']}" for k in METHODS)
        print(f"{s['scenario']:10s} {s['case']:16s} kp{s['kp_scale']}: |w|max {s['gyro_rate_max_first2s']}  {cells}  (峰值°/10°停幾次 of {s['n']})")
    for s in res["push_summary"]:
        cells = "  ".join(f"{k}:{s[k]['10']['lead_s_min']}/{s[k]['15']['lead_s_min']}/miss{s[k]['15']['missed']}" for k in METHODS)
        print(f"push {s['case']:16s} kp{s['kp_scale']}: fell {s['fell']} held {s['held']}  {cells}")
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(res, ensure_ascii=False, indent=1))
        print(f"寫入 {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
