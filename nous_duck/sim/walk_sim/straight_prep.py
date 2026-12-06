"""直走調整的模擬準備（2026-12-05 晚上，給 12-06 實機用）。

驗證層級：**模擬**。前提來自實機紀錄（docs/validation/straight-fall-2026-12-05.md）：直走時前傾平均 7.1～7.6°、往右偏，
模擬指向「全身偏弱」或「右腿（尤其右膝）偏弱」。原因還沒確定，所以每一種調整都放在幾種「故障模型」下試。

子命令：
- `standing`：站著（策略暫停、舵機維持站姿）時每顆腿部舵機的力矩與「目標－實際」誤差。給明天站著讀控制台時當對照：
  某一顆比對側大很多，就可疑。
- `tracking`：直走 vx 0.12、原地左轉／右轉 0.6 時每顆腿部舵機的追蹤誤差（目標－實際）RMS。給明天 50 Hz 關節紀錄當對照。
- `levers`：在每個故障模型下，一次改一個可調的東西（kp 倍率＝舵機 P 增益、步頻倍率、脖子角度、速度），
  看前傾、偏航、跌倒。
- `hang`：步態 host 卡住後（舵機停在最後目標）不同處理方式的跌倒率。

故障模型（kp 與力量上限的倍率）：
- `nominal`：模型強度。
- `all_0.7`：全身 × 0.7（實機前傾平均 7°，§2 對得上的程度）。
- `rknee_0.3`：右膝 × 0.3、其餘 × 0.8。
- `rleg_0.6`：右腿 5 顆 × 0.6、其餘 × 0.8。
質量都用實測 2560 g 的「21700＋頭 +36 g」分配（weigh_check）。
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
from .model import POLICY_JOINTS
from .sim import PHASE_PERIOD_STEPS, SimOptions, WalkSim
from .mass import MassItem
from .model import ModelOptions
from .weigh_check import base_items, battery_items, extra_items
from .mass_compare import KP_NOMINAL

LEG_JOINTS = [j for j in POLICY_JOINTS if not j.startswith(("neck", "head"))]
RIGHT_LEG = [j for j in LEG_JOINTS if j.startswith("right")]

FAULTS = {
    "nominal": (1.0, {}),
    "all_0.7": (0.7, {}),
    "rknee_0.3": (0.8, {"right_knee": 0.3 / 0.8}),
    "rleg_0.6": (0.8, {j: 0.6 / 0.8 for j in RIGHT_LEG}),
    "com_right": (1.0, {}),  # 質心往右 2.6 mm（左右腳秤重差 82 g）
}
#: 左右腳差 82 g（右 1321、左 1239）→ 質心往右 (1321−1239)/2 / 2560 × 162.6 mm ≈ 2.6 mm（腳距 ±81.3 mm）。
#: 用機身裡一對 ±55 g、y ±0.06 m 的點質量做出 2.6 mm 的位移（總重不變）：55 × 0.12 / 2560 ≈ 2.6 mm。
COM_RIGHT_ITEMS = (MassItem("com_shift_right", "trunk_assembly", 0.055, (-0.05, -0.06, 0.05), (0.02, 0.02, 0.02)),
                   MassItem("com_shift_left", "trunk_assembly", -0.055, (-0.05, 0.06, 0.05), (0.02, 0.02, 0.02)))

#: 一次只改一個：名稱 → (kp 再乘、步頻倍率、脖子指令 rad、vx)
BASE_LEVER = {"kp_gain": 1.0, "phase_freq": 1.0, "neck": 0.0, "vx": 0.12}
LEVERS = [
    ("base", {}),
    ("kp_x1.07", {"kp_gain": 32 / 30}),  # 上游 P 30 → 舵機出廠值 32
    ("kp_x1.2", {"kp_gain": 1.2}),  # P 36
    ("kp_x1.4", {"kp_gain": 1.4}),  # P 42
    ("phase_1.1", {"phase_freq": 1.1}),
    ("phase_1.2", {"phase_freq": 1.2}),
    ("neck_+0.1", {"neck": 0.1}),
    ("neck_-0.1", {"neck": -0.1}),
    ("vx_0.10", {"vx": 0.10}),
    ("vx_0.15", {"vx": 0.15}),
]


def make_sim(fault: str, kp_gain: float = 1.0, phase_freq: float = 1.0) -> WalkSim:
    kp_all, per = FAULTS[fault]
    items = base_items() + battery_items() + extra_items(36.0, 0.0) + (list(COM_RIGHT_ITEMS) if fault == "com_right" else [])
    opts = ModelOptions(mass_items=tuple(items), kp=KP_NOMINAL * kp_all * kp_gain)
    sim = WalkSim(SimOptions(model=opts, phase_frequency_factor=phase_freq))
    for j, s in per.items():
        i = sim.m.actuator(j).id
        sim.m.actuator_gainprm[i, 0] *= s
        sim.m.actuator_biasprm[i, 1] *= s
        sim.m.actuator_forcerange[i] *= s
    return sim


def _pitch(sim: WalkSim) -> float:
    R = sim.d.xmat[sim._base].reshape(3, 3)
    return math.degrees(math.asin(max(-1.0, min(1.0, -R[2, 0]))))


def _leg_err(sim: WalkSim) -> dict:
    q = sim.joint_positions()
    tgt = sim.d.ctrl[sim._act]
    return {j: float(tgt[k] - q[k]) for k, j in enumerate(POLICY_JOINTS) if j in LEG_JOINTS}


def _leg_force(sim: WalkSim) -> dict:
    return {j: float(sim.d.actuator_force[sim._act[k]]) for k, j in enumerate(POLICY_JOINTS) if j in LEG_JOINTS}


# ---------------------------------------------------------------- standing
def standing(fault: str) -> dict:
    sim = make_sim(fault)
    sim.hold(2 * HZ)
    err, force = _leg_err(sim), _leg_force(sim)
    return {"fault": fault, "err_deg": {j: round(math.degrees(v), 2) for j, v in err.items()},
            "torque_nm": {j: round(v, 3) for j, v in force.items()}, "pitch_deg": round(_pitch(sim), 2)}


# ---------------------------------------------------------------- tracking
def tracking_one(args) -> dict:
    fault, phase0, cmd = args
    sim = make_sim(fault)
    sim.hold(HZ)
    sim.imitation_i = float(phase0 - 1)
    cur, errs = np.zeros(3), defaultdict(list)
    for i in range(2 * HZ):
        cur = ramp(cur, np.array(cmd, float))
        sim.step(list(cur))
        if i >= HZ // 2:
            for j, v in _leg_err(sim).items():
                errs[j].append(v)
    return {"fault": fault, "phase0": phase0, "cmd": list(cmd),
            "rms_deg": {j: math.degrees(math.sqrt(float(np.mean(np.square(v))))) for j, v in errs.items()},
            "mean_deg": {j: math.degrees(float(np.mean(v))) for j, v in errs.items()}}


# ---------------------------------------------------------------- levers
def lever_one(args) -> dict:
    fault, name, change, phase0 = args
    lv = {**BASE_LEVER, **change}
    sim = make_sim(fault, lv["kp_gain"], lv["phase_freq"])
    sim.hold(HZ)
    p0 = _pitch(sim)
    sim.imitation_i = float(phase0 - 1)
    x0 = sim.info().x
    cur, pw, fallen, yaw2 = np.zeros(3), [], False, None
    for i in range(4 * HZ):
        cur = ramp(cur, np.array([lv["vx"], 0, 0]) if i < 2 * HZ else np.zeros(3))
        info = sim.step(list(cur) + [lv["neck"], 0.0, 0.0, 0.0])
        if HZ // 2 <= i < 2 * HZ:
            pw.append(_pitch(sim) - p0)
        if i == 2 * HZ - 1:
            yaw2 = math.degrees(info.yaw)
            dist = info.x - x0
        fallen |= info.fallen
    return {"fault": fault, "lever": name, "phase0": phase0, "fallen": fallen, "pitch_mean": float(np.mean(pw)),
            "pitch_max": float(max(pw)), "yaw_2s": yaw2, "dist_2s": float(dist)}


# ---------------------------------------------------------------- hang
HANG_ACTIONS = ("hold", "stand_0.5s", "limp", "soft_hold")


def hang_one(args) -> dict:
    """走 vx 0.12，在 t_hang 卡住：策略停、舵機停在最後目標。detect 秒後 duckd 接手做 action，再看 2 秒。

    - hold：繼續停在最後目標（現在的情況：duckd 結束步態 host 後重新接手，照當時姿勢出力）
    - stand_0.5s：0.5 秒內內插回站姿
    - limp：扭力關掉（kp 0）
    - soft_hold：kp 降到 2（上游 low_torque_kps），停在當時姿勢
    """
    fault, action, t_hang, detect = args
    sim = make_sim(fault)
    sim.hold(HZ)
    cur, fallen_before, fallen = np.zeros(3), False, False
    n_hang = int(t_hang * HZ)
    for i in range(n_hang):
        cur = ramp(cur, np.array([0.12, 0, 0]))
        fallen_before |= sim.step(list(cur)).fallen
    for _ in range(int(detect * HZ)):
        fallen |= sim.hold(1).fallen
    start = sim.d.ctrl[sim._act].copy()
    home = sim._default.copy()
    kp0 = sim.m.actuator_gainprm[sim._act, 0].copy()
    if action == "limp":
        sim.m.actuator_gainprm[sim._act, 0] = 0.0
        sim.m.actuator_biasprm[sim._act, 1] = 0.0
    elif action == "soft_hold":
        sim.d.ctrl[sim._act] = sim.joint_positions()
        sim.m.actuator_gainprm[sim._act, 0] = 2.0
        sim.m.actuator_biasprm[sim._act, 1] = -2.0
    for k in range(2 * HZ):
        if action == "stand_0.5s":
            a = min(1.0, (k + 1) / (0.5 * HZ))
            sim.d.ctrl[sim._act] = start + a * (home - start)
        fallen |= sim.hold(1).fallen
    sim.m.actuator_gainprm[sim._act, 0] = kp0
    return {"fault": fault, "action": action, "t_hang": t_hang, "detect_s": detect, "fallen_before": fallen_before, "fallen": fallen}


# ---------------------------------------------------------------- 實機關節紀錄
#: A 線 50 Hz 紀錄的關節欄位（rad）。PR #167（76e26d1）起是 `q_tgt`／`q`：14 顆，上游 HWI.joints 順序
#: （左腿 5、頭 4、右腿 5）；PR #163（b1da263）的舊格式 `tgt`／`pos` 只有腿 10 顆。兩種都讀。
HWI14_LEG_INDEX = (0, 1, 2, 3, 4, 9, 10, 11, 12, 13)
LOG_LEG_ORDER = ("left_hip_yaw", "left_hip_roll", "left_hip_pitch", "left_knee", "left_ankle",
                 "right_hip_yaw", "right_hip_roll", "right_hip_pitch", "right_knee", "right_ankle")
#: §2 步驟 2 的門檻（模擬推的，見驗證紀錄 straight-prep-2026-12-05.md）
KNEE_RATIO_LEG = 1.2
KNEE_RATIO_KNEE = 1.5
KNEE_WEAK_DEG = -3.0
#: 有 `cmd` 欄位時，只算指令大小 ≥ 最大值這個比例的筆（轉向或前進進行中），不算前後站著的段落。
CMD_ACTIVE_FRAC = 0.5
#: 進行中的筆少於這個數（50 Hz 約 2 秒），判斷只當參考。
MIN_ACTIVE_ROWS = 100


def joint_errors_from_log(path: Path | str, t_from: float = 0.5) -> dict:
    """一份 50 Hz 紀錄 → 每顆腿部舵機「目標 − 實際」的平均與 RMS（度）。只用策略在跑、tgt／pos 都有的筆。

    紀錄有 `cmd`（A 線 #167 起）時，只算指令進行中的筆（|cmd| ≥ 最大值 × `CMD_ACTIVE_FRAC`），
    時間從第一筆進行中的紀錄算起。站著不動的段落每趟重心都不一樣（12-06 實機兩趟右轉，站著時右膝差 0.85°），
    混進來會蓋過要分辨的差距。沒有 `cmd` 時，從第一筆策略在跑的紀錄算起。兩種都略過前 `t_from` 秒（起步）。"""
    rows = [json.loads(x) for x in Path(path).read_text().splitlines() if x.strip()]

    def legs(r):
        if r.get("q_tgt") and r.get("q"):
            return [r["q_tgt"][i] for i in HWI14_LEG_INDEX], [r["q"][i] for i in HWI14_LEG_INDEX]
        if r.get("tgt") and r.get("pos"):
            return r["tgt"], r["pos"]
        return None

    run = [(r, legs(r)) for r in rows if not r.get("paused")]
    run = [(r, lg) for r, lg in run if lg is not None]
    if not run:
        return {"n": 0}
    cmd_mag = [float(np.linalg.norm(r["cmd"])) if r.get("cmd") else None for r, _ in run]
    by_cmd = any(c is not None for c in cmd_mag) and max(c or 0.0 for c in cmd_mag) > 0.0
    if by_cmd:
        top = max(c or 0.0 for c in cmd_mag)
        run = [(r, lg) for (r, lg), c in zip(run, cmd_mag) if c is not None and c >= top * CMD_ACTIVE_FRAC]
    t0 = run[0][0]["t"]
    use = [lg for r, lg in run if r["t"] - t0 >= t_from]
    if not use:
        return {"n": 0}
    err = np.degrees(np.array([u[0] for u in use], float) - np.array([u[1] for u in use], float))
    return {"n": len(use), "duration_s": round(run[-1][0]["t"] - t0, 2), "by_cmd": by_cmd,
            "short": len(use) < MIN_ACTIVE_ROWS,
            "mean_deg": {j: round(float(err[:, k].mean()), 2) for k, j in enumerate(LOG_LEG_ORDER)},
            "rms_deg": {j: round(float(np.sqrt((err[:, k] ** 2).mean())), 2) for k, j in enumerate(LOG_LEG_ORDER)}}


def knee_verdict(reports: list[dict]) -> dict:
    """左轉、右轉兩份（或更多）的膝平均誤差取平均，照 §2 步驟 2 的表給路線。"""
    ok = [r for r in reports if r.get("n")]
    if not ok:
        return {"route": None, "why": "沒有可用的關節紀錄"}
    rk = float(np.mean([r["mean_deg"]["right_knee"] for r in ok]))
    lk = float(np.mean([r["mean_deg"]["left_knee"] for r in ok]))
    ratio = rk / lk if abs(lk) > 1e-6 else float("inf")
    if ratio >= KNEE_RATIO_KNEE:
        route, why = "B", "右膝明顯偏弱：先查 ID 13 的接頭、溫度、舵機本身，不用 P 補"
    elif ratio >= KNEE_RATIO_LEG:
        route, why = "A", "右腿偏弱：P 32（先架高），同時查右腿硬體"
    elif rk <= KNEE_WEAK_DEG and lk <= KNEE_WEAK_DEG:
        route, why = "A", "全身偏弱：P 32（先架高）"
    else:
        route, why = "C", "舵機看起來正常：P 30 直走一次收完整資料"
    out = {"right_knee_mean_deg": round(rk, 2), "left_knee_mean_deg": round(lk, 2), "ratio": round(ratio, 2),
           "route": route, "why": why, "logs": len(ok),
           "note": "門檻是模擬值；兩趟要一左一右，轉向本身會讓兩膝負擔不同"}
    short = [i for i, r in enumerate(ok) if r.get("short")]
    if short:
        out["warning"] = (f"第 {', '.join(str(i + 1) for i in short)} 份進行中的筆少於 {MIN_ACTIVE_ROWS}（約 2 秒），"
                          "比值的雜訊可能比要分辨的差距還大，路線只當參考")
    return out


def _agg(rows, keys, fields):
    groups = defaultdict(list)
    for r in rows:
        groups[tuple(r[k] for k in keys)].append(r)
    out = []
    for k, v in sorted(groups.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
        d = dict(zip(keys, k))
        d["n"] = len(v)
        if "fallen" in v[0]:
            d["falls"] = sum(r["fallen"] for r in v)
        for f, how in fields:
            vals = [r[f] for r in v if r.get(f) is not None]
            fn = {"mean": np.mean, "max": np.max, "min": np.min}[how]
            d[f"{f}_{how}"] = round(float(fn(vals)), 2) if vals else None
        out.append(d)
    return out


def run_all(quick: bool = False, workers: int | None = None) -> dict:
    phases = list(range(0, PHASE_PERIOD_STEPS, 9 if quick else 4))
    res: dict = {"level": "模擬", "faults": {k: {"kp_all": v[0], "per_joint": v[1]} for k, v in FAULTS.items()},
                 "levers": dict(LEVERS), "base_lever": BASE_LEVER, "phases": phases}
    res["standing"] = [standing(f) for f in FAULTS]
    t_cmds = {"straight_0.12": (0.12, 0.0, 0.0), "turn_left_0.6": (0.0, 0.0, 0.6), "turn_right_0.6": (0.0, 0.0, -0.6)}
    t_jobs = [(f, p, c) for f in FAULTS for p in phases for c in t_cmds.values()]
    l_jobs = [(f, n, c, p) for f in FAULTS for n, c in LEVERS for p in phases]
    hangs = tuple(round(0.5 + 0.1 * k, 1) for k in range(15)) if not quick else (0.9, 1.5)
    h_jobs = [(f, a, t, d) for f in ("nominal", "all_0.7", "rknee_0.3", "rleg_0.6") for a in HANG_ACTIONS for t in hangs
              for d in (0.2, 0.5)]
    with ProcessPoolExecutor(max_workers=workers or os.cpu_count()) as ex:
        tr = list(ex.map(tracking_one, t_jobs, chunksize=2))
        lv = list(ex.map(lever_one, l_jobs, chunksize=2))
        hg = list(ex.map(hang_one, h_jobs, chunksize=2))
    tr_out = []
    for (f, (cn, c)) in [(f, kv) for f in FAULTS for kv in t_cmds.items()]:
        rs = [r for r in tr if r["fault"] == f and r["cmd"] == list(c)]
        tr_out.append({"fault": f, "cmd": cn, "rms_deg": {j: round(float(np.mean([r["rms_deg"][j] for r in rs])), 2) for j in LEG_JOINTS},
                       "mean_deg": {j: round(float(np.mean([r["mean_deg"][j] for r in rs])), 2) for j in LEG_JOINTS}})
    res["tracking"] = tr_out
    res["levers_result"] = _agg(lv, ("fault", "lever"), [("pitch_mean", "mean"), ("pitch_max", "max"), ("yaw_2s", "mean"),
                                                         ("yaw_2s", "min"), ("yaw_2s", "max"), ("dist_2s", "mean")])
    res["hang"] = _agg([r for r in hg if not r["fallen_before"]], ("fault", "action", "detect_s"), [])
    res["hang_fallen_before"] = sum(r["fallen_before"] for r in hg)
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--workers", type=int)
    ap.add_argument("--joints-log", type=Path, action="append", default=[],
                    help="只分析實機 50 Hz 關節紀錄（原地左轉、右轉各一份），給 §2 步驟 2 的路線；不跑模擬")
    a = ap.parse_args(argv)
    if a.joints_log:
        reps = [joint_errors_from_log(p) | {"log": p.name} for p in a.joints_log]
        for r in reps:
            print(r["log"], "n", r.get("n"), "mean", r.get("mean_deg"))
        v = knee_verdict(reps)
        print("判斷", v)
        if a.out:
            a.out.write_text(json.dumps({"level": "實機紀錄分析", "logs": reps, "verdict": v}, ensure_ascii=False, indent=1))
        return 0
    res = run_all(a.quick, a.workers)
    for s in res["standing"]:
        print("standing", s["fault"], "err", s["err_deg"])
    for t in res["tracking"]:
        print("tracking", t["fault"], t["cmd"], "rms", t["rms_deg"])
    for r in res["levers_result"]:
        print("lever", r)
    for r in res["hang"]:
        print("hang", r)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
