"""第一次著地直走 0.15 倒下（2026-12-05 晚上）：實機 50 Hz IMU 紀錄的姿態還原，以及模擬對照。

驗證層級：實機紀錄的離線分析＋**模擬**。紀錄檔是 A 線的 `docs/validation/data/imu-*-2026-12-05.jsonl`（PR #163）。

三件事：
1. `log`：把實機紀錄用互補濾波（和 tilt_replay 同一個算法，τ 0.5 s）還原成前後傾（pitch，低頭為正）、
   左右傾（roll，右邊往下為正）與陀螺儀 z 積分的偏航（左轉為正）。全部相對第一筆。
2. `lean`：模擬直走時機身往前傾多少，掃舵機強度（kp 倍率）、頭的加重、速度。拿來對照實機的前傾。
3. `stop`：模擬「走 2 秒後指令歸零」的停穩過程，比較減速快慢，以及 12° 保護觸發後凍結（暫停）或讓策略繼續跑。
4. `weak_joint`：只有一顆腿部舵機弱（kp 與力量上限 × 0.5／0.3）時，vx 0.12 的前傾與偏航往哪邊。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from .measure import HZ, ramp
from .sim import PHASE_PERIOD_STEPS, SimOptions, WalkSim
from .tilt_replay import TiltEstimators
from .weigh_check import opts_for

G = 9.81
TAU = 0.5
GATE = 0.25


def attitude_from_log(path: Path | str) -> list[dict]:
    """實機紀錄 → 每筆的 pitch／roll／yaw（度，相對第一筆）。跳過暫停前的空讀值。"""
    rows = [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]
    rows = [r for r in rows if any(r["a"])]
    run = [r for r in rows if not r.get("paused")]
    if not run:
        return []
    t0 = run[0]["t"]
    g = np.array(run[0]["a"], float)
    g /= np.linalg.norm(g)
    p0, r0 = math.degrees(math.asin(-g[0])), math.degrees(math.atan2(g[1], g[2]))
    prev, yaw, out = t0, 0.0, []
    for r in rows[rows.index(run[0]):]:
        a, w = np.array(r["a"], float), np.array(r["w"], float)
        dt = r["t"] - prev
        prev = r["t"]
        g = g - np.cross(w, g) * dt
        n = np.linalg.norm(a)
        if abs(n - G) < GATE * G:
            k = dt / (TAU + dt)
            g = (1 - k) * g + k * a / n
        g /= np.linalg.norm(g)
        yaw += w[2] * dt
        out.append({"t": round(r["t"] - t0, 3), "pitch": round(math.degrees(math.asin(max(-1.0, min(1.0, -g[0])))) - p0, 1),
                    "roll": round(math.degrees(math.atan2(g[1], g[2])) - r0, 1), "yaw": round(math.degrees(yaw), 1),
                    "gyro_y": round(float(w[1]), 2), "a": r["a"], "feet": r["feet"], "rel": r.get("rel"), "paused": bool(r.get("paused"))})
    return out


def summarize_log(att: list[dict], walk_until: float) -> dict:
    """走路段（0.5 s～指令結束）與停穩段的前傾、偏航。"""
    walk = [x for x in att if 0.5 <= x["t"] <= walk_until]
    after = [x for x in att if x["t"] > walk_until]
    first_pause = next((x["t"] for x in att if x["paused"]), None)
    return {
        "walk_pitch_mean": round(float(np.mean([x["pitch"] for x in walk])), 1) if walk else None,
        "walk_pitch_max": max((x["pitch"] for x in walk), default=None),
        "walk_roll_mean": round(float(np.mean([x["roll"] for x in walk])), 1) if walk else None,
        "yaw_at_walk_end": walk[-1]["yaw"] if walk else None,
        "after_pitch_max": max((x["pitch"] for x in after), default=None),
        "after_pitch_min": min((x["pitch"] for x in after), default=None),
        "yaw_end": att[-1]["yaw"] if att else None,
        "first_paused_t": first_pause,
        "gyro_y_min": min((x["gyro_y"] for x in att), default=None),
    }


def _pitch(sim: WalkSim) -> float:
    R = sim.d.xmat[sim._base].reshape(3, 3)
    return math.degrees(math.asin(max(-1.0, min(1.0, -R[2, 0]))))


def lean_one(args) -> dict:
    head_g, battery, kp, phase0, vx = args
    sim = WalkSim(SimOptions(model=opts_for(head_g, 0.0, kp, battery)))
    sim.hold(HZ)
    p_stand = _pitch(sim)
    sim.imitation_i = float(phase0 - 1)
    x0 = sim.info().x
    cur, pw, fallen, yawmax = np.zeros(3), [], False, 0.0
    for i in range(5 * HZ):
        cur = ramp(cur, np.array([vx, 0, 0]) if i < 2 * HZ else np.zeros(3))
        info = sim.step(list(cur))
        if 0.5 * HZ <= i < 2 * HZ:
            pw.append(_pitch(sim) - p_stand)
        fallen |= info.fallen
        yawmax = max(yawmax, abs(math.degrees(info.yaw)))
    return {"head_g": head_g, "kp": kp, "vx": vx, "phase0": phase0, "fallen": fallen,
            "pitch_mean": float(np.mean(pw)), "pitch_max": float(max(pw)), "dist_m": float(info.x - x0), "yaw_abs_max": yawmax}


def stop_one(args) -> dict:
    head_g, battery, kp, phase0, dv_stop, mode = args
    sim = WalkSim(SimOptions(model=opts_for(head_g, 0.0, kp, battery)))
    sim.hold(HZ)
    p_stand = _pitch(sim)
    sim.imitation_i = float(phase0 - 1)
    _, acc = sim.imu()
    est = TiltEstimators(acc)
    cur, since, frozen, fallen, pmin, t_stop = np.zeros(3), None, False, False, 99.0, None
    for i in range(5 * HZ):
        walking = i < 2 * HZ
        cur = ramp(cur, np.array([0.15, 0, 0]) if walking else np.zeros(3), dv=0.01 if walking else dv_stop)
        info = sim.hold(1) if frozen else sim.step(list(cur))
        gyro, acc = sim.imu()
        rel = est.update(acc, gyro)["comp_0.5"]
        if not walking:
            pmin = min(pmin, _pitch(sim) - p_stand)
        if mode == "freeze" and not frozen:
            if rel > 12.0:
                since = i if since is None else since
                if (i - since) / HZ >= 0.2:
                    frozen, t_stop = True, i / HZ
            else:
                since = None
        fallen |= info.fallen
    return {"head_g": head_g, "kp": kp, "phase0": phase0, "dv_stop": dv_stop, "mode": mode, "fallen": fallen,
            "pitch_min_after": pmin, "t_stop": t_stop}


WEAK_JOINTS = ("right_knee", "left_knee", "right_hip_pitch", "left_hip_pitch", "right_ankle", "left_ankle", "right_hip_roll", "left_hip_roll")


def weak_joint_one(args) -> dict:
    """只有一顆舵機弱（kp 與力量上限乘 scale），其餘照 kp_all：vx 0.12 走 2 秒，量前傾與 1.4 s 時的偏航。"""
    joint, scale, kp_all, phase0 = args
    sim = WalkSim(SimOptions(model=opts_for(36.0, 0.0, kp_all, True)))
    if joint is not None:
        i = sim.m.actuator(joint).id
        sim.m.actuator_gainprm[i, 0] *= scale
        sim.m.actuator_biasprm[i, 1] *= scale
        sim.m.actuator_forcerange[i] *= scale
    sim.hold(HZ)
    p_stand = _pitch(sim)
    sim.imitation_i = float(phase0 - 1)
    cur, pw, fallen, yaw14 = np.zeros(3), [], False, None
    for i in range(3 * HZ):
        cur = ramp(cur, np.array([0.12, 0, 0]) if i < 2 * HZ else np.zeros(3))
        info = sim.step(list(cur))
        if 0.5 * HZ <= i < 2 * HZ:
            pw.append(_pitch(sim) - p_stand)
        if i == int(1.4 * HZ):
            yaw14 = math.degrees(info.yaw)
        fallen |= info.fallen
    return {"joint": joint or "none", "scale": scale, "kp_all": kp_all, "phase0": phase0, "fallen": fallen,
            "pitch_mean": float(np.mean(pw)), "pitch_max": float(max(pw)), "yaw_at_1_4s": yaw14}


def _agg(rows, keys, fields):
    out = defaultdict(list)
    for r in rows:
        out[tuple(r[k] for k in keys)].append(r)
    res = []
    for k, v in sorted(out.items()):
        d = dict(zip(keys, k))
        d["n"], d["falls"] = len(v), sum(r["fallen"] for r in v)
        for f, how in fields:
            vals = [r[f] for r in v if r[f] is not None]
            d[f"{f}_{how}"] = round(float({"mean": np.mean, "max": np.max, "min": np.min}[how](vals)), 2) if vals else None
        res.append(d)
    return res


def run_sim(workers: int | None = None, quick: bool = False) -> dict:
    phases = list(range(0, PHASE_PERIOD_STEPS, 9 if quick else 4))
    heads = ((36.0, True), (105.0, False))  # weigh_check 的兩種 2560 g 分配（weigh-2560g-feet）
    lean_jobs = [(h, b, kp, p, vx) for h, b in heads for kp in (1.0, 0.8, 0.7, 0.6) for p in phases for vx in (0.10, 0.12, 0.15)]
    stop_jobs = [(h, b, kp, p, dv, mode) for h, b in heads for kp in (1.0, 0.7, 0.6) for p in phases
                 for dv in (0.01, 0.003) for mode in ("run", "freeze")]
    weak_jobs = [(None, 1.0, kp, p) for kp in (1.0, 0.8) for p in phases] + [
        (j, sc, kp, p) for j in WEAK_JOINTS for sc in (0.5, 0.3) for kp in (1.0, 0.8) for p in phases]
    with ProcessPoolExecutor(max_workers=workers or os.cpu_count()) as ex:
        lean = list(ex.map(lean_one, lean_jobs, chunksize=2))
        stop = list(ex.map(stop_one, stop_jobs, chunksize=2))
        weak = list(ex.map(weak_joint_one, weak_jobs, chunksize=2))
    return {
        "weak_joint": _agg(weak, ("joint", "scale", "kp_all"), [("pitch_mean", "mean"), ("pitch_max", "max"), ("yaw_at_1_4s", "mean"), ("yaw_at_1_4s", "min"), ("yaw_at_1_4s", "max")]),
        "lean": _agg(lean, ("head_g", "kp", "vx"), [("pitch_mean", "mean"), ("pitch_max", "max"), ("dist_m", "mean"), ("yaw_abs_max", "max")]),
        "stop": _agg(stop, ("head_g", "kp", "dv_stop", "mode"), [("pitch_min_after", "min"), ("t_stop", "min")]),
        "phases": phases,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--log", type=Path, action="append", default=[], help="實機 50 Hz 紀錄（jsonl），可給多個")
    ap.add_argument("--walk-until", type=float, default=1.9, help="走路段結束的時間（秒，從策略開始跑算）")
    ap.add_argument("--sim", action="store_true", help="跑模擬（約 1 分鐘）")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    res: dict = {"level": "實機紀錄的離線分析＋模擬", "tau_s": TAU, "gate": GATE, "logs": {}}
    for p in a.log:
        att = attitude_from_log(p)
        s = summarize_log(att, a.walk_until)
        res["logs"][p.name] = {"summary": s, "attitude": att}
        print(p.name, s)
    if a.sim:
        res["sim"] = run_sim(quick=a.quick)
        for row in res["sim"]["lean"]:
            print("lean", row)
        for row in res["sim"]["stop"]:
            print("stop", row)
        for row in res["sim"]["weak_joint"]:
            print("weak", row)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
