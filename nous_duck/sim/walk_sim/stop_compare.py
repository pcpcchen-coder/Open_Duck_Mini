"""傾角保護觸發之後，四種停法哪一種比較不會倒：模擬比較。

驗證層級：**模擬**（MuJoCo＋上游策略，實測 2560 g 的質量案例，舵機照模型強度）。不是實機結論，
也**沒有改 duckd 的停止邏輯**。紀錄：docs/validation/stop-compare-sim-2026-12-11.md。

背景：2026-12-11 實機右轉時 10° 傾角保護觸發，之後還繼續倒。duckd 現行的停法（A 線查證）是
`arbiter.stop()` → 指令照 ADR-0009 斜坡降到 0（yaw 約 0.25 s）→ 策略繼續零速踏步 →
兩腳同時著地 0.3 s 才暫停（保持最後目標）。上游另有「傾角 > 45° 持續 0.2 s」的跌倒暫停。

四種停法：
- `zero_step`：照 duckd 現行。
- `pause`：觸發就停策略，保持最後一筆馬達目標。
- `home`：觸發就停策略，目標以舵機最高速度（`MAX_MOTOR_VELOCITY`）移回起始站姿。
- `crouch`：觸發就停策略，目標以同樣速度移到 duckd 的蹲低姿勢（`posture_sim.poses.CROUCH`，
  ADR-0020；duckd 平常是 3 秒慢慢蹲，這裡是緊急情況用最快速度）。

情境：走右轉 −0.6 或直走 0.12，走一段之後側推機身。
- `short`：短推 0.1 s，力量與步態相位都掃。
- `ramp`：側力從 0 線性升到上限（升 0.5／1／2 s 後維持），觸發停止時立刻撤掉，模仿「慢慢歪過去」。

觸發：**真傾角**（模擬裡機身重力方向相對起步時轉了多少）超過門檻持續 0.2 s。實機用的是互補濾波估計的
rel，加速度會讓估計值偏高（見 tilt-replay-sim-2026-12-05），所以這裡的門檻**不能直接對應實機的 10°**。
觸發之後 3 s 內真傾角超過 45° 算倒。

用法：
    cd nous_duck/sim
    .venv/bin/python -m walk_sim.stop_compare --out ../docs/validation/data/stop-compare-sim-2026-12-11.json
    .venv/bin/python -m walk_sim.stop_compare --quick      # 少量情境，確認能跑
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

from posture_sim.poses import CROUCH

from .measure import HZ, ramp
from .model import CONTROL_DT, DECIMATION
from .sim import MAX_MOTOR_VELOCITY, POLICY_JOINTS, SimOptions, WalkSim
from .tilt_replay import HOLD_S, mass_cases
from .weigh_check import opts_for

STRATS = ("zero_step", "pause", "home", "crouch")
CMDS = {"turnR": (0.0, 0.0, -0.6), "fwd": (0.12, 0.0, 0.0)}
FALL_DEG = 45.0
HOLD_N = int(round(HOLD_S * HZ))
BOTH_FEET_N = int(round(0.3 * HZ))
AFTER_S = 3.0
SHORT_PUSH_S = 0.1

#: 完整掃描的參數。
SHORT_FORCES_N = (8, 12, 16, 20, 25, 30, 40)
SHORT_OFFSETS = tuple(range(0, 27, 3))  # 步態相位（一個週期 27 拍）
RAMP_FMAX_N = (4, 6, 8, 10, 12)
RAMP_S = (0.5, 1.0, 2.0)
RAMP_OFFSETS = (0, 9, 18)
TRIG_DEGS = {"short": (10.0,), "ramp": (10.0, 8.0, 6.0)}

CASE = mass_cases()[0]  # 實測 2560 g、21700、其餘放頭


def crouch_target() -> np.ndarray:
    return np.array([CROUCH[n] for n in POLICY_JOINTS])


def model_options():
    return opts_for(CASE["head_g"], 0.0, 1.0, CASE["battery"])


def _gravity_dir(sim: WalkSim) -> np.ndarray:
    R = sim.d.xmat[sim._base].reshape(3, 3)
    return R.T @ np.array([0.0, 0.0, -1.0])


def _tilt_deg(sim: WalkSim, g0: np.ndarray) -> float:
    return math.degrees(math.acos(max(-1.0, min(1.0, float(_gravity_dir(sim) @ g0)))))


def _phys_step(sim: WalkSim, ctrl: np.ndarray) -> None:
    """策略不跑，只把目標送給舵機走一個控制週期。"""
    sim.d.ctrl[sim._act] = ctrl
    for _ in range(DECIMATION):
        mujoco.mj_step(sim.m, sim.d)
    sim.steps += 1


def _force_at(case: dict, i: int, start: int) -> float:
    if i < start:
        return 0.0
    if case["push"] == "short":
        return case["force"] if i < start + int(round(SHORT_PUSH_S * HZ)) else 0.0
    return case["force"] * min(1.0, (i - start) / (case["ramp_s"] * HZ))


def run_case(case: dict) -> dict:
    """跑一組情境＋停法。case 鍵：strat、cmd、push（short／ramp）、force、dir（±1，+＝往左推）、offset、ramp_s、trig_deg。"""
    sim = WalkSim(SimOptions(model=model_options()))
    sim.hold(HZ)  # 暫停站好
    g0 = _gravity_dir(sim)
    target = np.array(CMDS[case["cmd"]])
    cur = np.zeros(3)
    start = int((1.5 if case["push"] == "short" else 1.0) * HZ) + case["offset"]
    out = {k: case[k] for k in ("strat", "cmd", "push", "force", "dir", "offset", "ramp_s", "trig_deg")}
    above, hist, trig_i = 0, [], None
    for i in range(int(6.0 * HZ)):
        sim.d.xfrc_applied[sim._base, :3] = (0.0, case["dir"] * _force_at(case, i, start), 0.0)
        cur = ramp(cur, target)
        sim.step(list(cur))
        tl = _tilt_deg(sim, g0)
        hist.append(tl)
        if tl > FALL_DEG:
            sim.d.xfrc_applied[:] = 0
            return {**out, "triggered": False, "fell_before_trigger": True}
        above = above + 1 if tl > case["trig_deg"] else 0
        if above >= HOLD_N:
            trig_i = i
            break
    if trig_i is None:
        sim.d.xfrc_applied[:] = 0
        return {**out, "triggered": False, "fell_before_trigger": False}
    # 觸發瞬間的傾角變化率（最近 5 拍）
    rate = (hist[-1] - hist[-6]) / (5 * CONTROL_DT) if len(hist) > 5 else float("nan")
    trig_tilt = hist[-1]
    lim = MAX_MOTOR_VELOCITY * CONTROL_DT
    hold = sim.motor_targets.copy()
    goal = {"home": sim._default.copy(), "crouch": crouch_target()}.get(case["strat"])
    paused = case["strat"] != "zero_step"
    both, fell, t_fall, peak = 0, False, None, trig_tilt
    for k in range(int(AFTER_S * HZ)):
        i = trig_i + 1 + k
        # 短推可能還沒推完；慢推在觸發時撤掉
        f = _force_at(case, i, start) if case["push"] == "short" else 0.0
        sim.d.xfrc_applied[sim._base, :3] = (0.0, case["dir"] * f, 0.0)
        if not paused:
            cur = ramp(cur, np.zeros(3))
            sim.step(list(cur))
            hold = sim.motor_targets.copy()
            cl, cr = sim.feet_contacts()
            both = both + 1 if (cl and cr) else 0
            if both >= BOTH_FEET_N:
                paused = True
        else:
            if goal is not None:
                hold = hold + np.clip(goal - hold, -lim, lim)
            _phys_step(sim, hold)
        tl = _tilt_deg(sim, g0)
        peak = max(peak, tl)
        if tl > FALL_DEG:
            fell, t_fall = True, round((k + 1) * CONTROL_DT, 2)
            break
    sim.d.xfrc_applied[:] = 0
    return {**out, "triggered": True, "trig_tilt": round(trig_tilt, 1), "trig_rate_dps": round(rate, 1),
            "fell": fell, "t_fall_s": t_fall, "peak_deg": round(peak, 1)}


def cases(quick: bool = False) -> list[dict]:
    out = []
    forces = SHORT_FORCES_N[2:5:2] if quick else SHORT_FORCES_N
    offs = SHORT_OFFSETS[:2] if quick else SHORT_OFFSETS
    for trig in TRIG_DEGS["short"]:
        for c in CMDS:
            for f in forces:
                for d in (-1, 1):
                    for o in offs:
                        out += [dict(strat=s, cmd=c, push="short", force=f, dir=d, offset=o, ramp_s=None, trig_deg=trig) for s in STRATS]
    fmax = RAMP_FMAX_N[1:3] if quick else RAMP_FMAX_N
    ramps = RAMP_S[1:2] if quick else RAMP_S
    roffs = RAMP_OFFSETS[:1] if quick else RAMP_OFFSETS
    for trig in TRIG_DEGS["ramp"][-1:] if quick else TRIG_DEGS["ramp"]:
        for c in CMDS:
            for f in fmax:
                for d in (-1, 1):
                    for o in roffs:
                        for r in ramps:
                            out += [dict(strat=s, cmd=c, push="ramp", force=f, dir=d, offset=o, ramp_s=r, trig_deg=trig) for s in STRATS]
    return out


def _scene(r: dict) -> tuple:
    return (r["cmd"], r["push"], r["force"], r["dir"], r["offset"], r["ramp_s"], r["trig_deg"])


def summarize(results: list[dict]) -> dict:
    """觸發前的過程四種停法完全一樣，所以只比較「有觸發」的同一組情境。"""
    by_group: dict = {}
    trig_scenes = {_scene(r) for r in results if r["strat"] == STRATS[0] and r["triggered"]}
    fell_before = {_scene(r) for r in results if r["strat"] == STRATS[0] and r.get("fell_before_trigger")}
    groups = sorted({(r["push"], r["trig_deg"]) for r in results}, key=lambda g: (g[0] != "short", -g[1]))
    for push, trig in groups:
        scenes = {s for s in trig_scenes if s[1] == push and s[6] == trig}
        row = {"push": push, "trig_deg": trig, "n_triggered": len(scenes),
               "n_scenes": len({_scene(r) for r in results if r["push"] == push and r["trig_deg"] == trig}),
               "n_fell_before_trigger": len({s for s in fell_before if s[1] == push and s[6] == trig}),
               "fell": {}, "by_rate": []}
        for s in STRATS:
            rs = [r for r in results if r["strat"] == s and _scene(r) in scenes]
            row["fell"][s] = sum(r["fell"] for r in rs)
        zs = [r for r in results if r["strat"] == STRATS[0] and _scene(r) in scenes]
        for lo, hi in ((None, 15), (15, 30), (30, 60), (60, None)):
            band = {_scene(r) for r in zs
                    if (lo is None or r["trig_rate_dps"] >= lo) and (hi is None or r["trig_rate_dps"] < hi)}
            if band:
                row["by_rate"].append({"rate_dps": [lo, hi], "n": len(band),
                                       "fell": {s: sum(r["fell"] for r in results if r["strat"] == s and _scene(r) in band) for s in STRATS}})
        by_group[f"{push}_{trig:g}"] = row
    return by_group


def run_all(workers: int | None = None, quick: bool = False) -> dict:
    jobs = cases(quick)
    with ProcessPoolExecutor(max_workers=workers or os.cpu_count()) as ex:
        results = list(ex.map(run_case, jobs, chunksize=4))
    return {
        "simulated": True,
        "level": "模擬（MuJoCo＋上游策略 BEST_WALK_ONNX_2），不是實機",
        "mass_case": CASE["name"],
        "strategies": list(STRATS),
        "commands": {k: list(v) for k, v in CMDS.items()},
        "trigger": {"metric": "真傾角（相對起步時的重力方向）", "hold_s": HOLD_S, "fall_deg": FALL_DEG, "after_s": AFTER_S},
        "crouch_target": {n: CROUCH[n] for n in POLICY_JOINTS},
        "quick": quick,
        "summary": summarize(results),
        "results": results,
    }


RESULT_COLUMNS = ("strat", "cmd", "push", "force", "dir", "offset", "ramp_s", "trig_deg", "triggered",
                  "fell_before_trigger", "trig_tilt", "trig_rate_dps", "fell", "t_fall_s", "peak_deg")


def to_json_text(res: dict) -> str:
    """每一筆結果寫成一行陣列（欄位見 result_columns），檔案小、diff 也好讀。"""
    head = {k: v for k, v in res.items() if k != "results"}
    head["result_columns"] = list(RESULT_COLUMNS)
    rows = [json.dumps([r.get(c) for c in RESULT_COLUMNS], ensure_ascii=False) for r in res["results"]]
    text = json.dumps(head, ensure_ascii=False, indent=1)
    return text[:-2] + ',\n "results": [\n  ' + ",\n  ".join(rows) + "\n ]\n}\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--workers", type=int)
    a = ap.parse_args(argv)
    res = run_all(a.workers, a.quick)
    for key, row in res["summary"].items():
        cells = "  ".join(f"{s} {row['fell'][s]}" for s in STRATS)
        print(f"{key:9s} 觸發 {row['n_triggered']}/{row['n_scenes']}（觸發前就倒 {row['n_fell_before_trigger']}）  倒：{cells}")
        for b in row["by_rate"]:
            lo = "" if b["rate_dps"][0] is None else b["rate_dps"][0]
            hi = "" if b["rate_dps"][1] is None else b["rate_dps"][1]
            print(f"    速率 {lo}～{hi}°/s n={b['n']}  " + "  ".join(f"{s} {b['fell'][s]}" for s in STRATS))
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(to_json_text(res))
        print(f"寫入 {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
