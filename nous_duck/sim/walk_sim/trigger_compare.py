"""傾角保護的觸發規則：提早觸發能救回多少、正常走路會不會誤停。模擬比較＋實機紀錄重算。

驗證層級：**模擬**（MuJoCo＋上游策略，實測 2560 g 的質量案例）與**實機紀錄的離線重算**（直接用 50 Hz 紀錄裡
`fall.py` 算的 `rel` 套各規則；只有 `rebased` 對照才用紀錄的 accel／gyro 重跑同一個濾波；沒有動實機）。**沒有改 duckd 的 `fall.py`。**
紀錄：docs/validation/trigger-compare-sim-2026-12-11.md。

背景：停法比較（stop-compare-sim-2026-12-11）顯示，真傾角 10° 再撐 0.2 s 才觸發，四種停法都有約九成會倒；
早一點觸發、傾得慢的時候才救得回來。這裡比較「什麼時候觸發」。

傾角估計：和 duckd `fall.py` 一樣的互補濾波（`TiltEstimators` 的 `comp_0.5`：時間常數 0.5 s，
|a| 和 g 差 25% 以上的那一筆不修正），相對起步時的基準。變化率＝估計值 2 拍（0.04 s）的差分。
模擬裡另外在加速度計、陀螺儀加均勻雜訊（`ACC_NOISE`、`GYRO_NOISE`），讓變化率不會乾淨得不真實。

觸發之後一律用 duckd 現行的停法（零速收步：指令照 ADR-0009 斜坡降到 0，策略繼續跑，兩腳同時著地 0.3 s 才暫停）。

兩種評估：
1. **誤觸發**：沒有外力的正常走路（右轉／左轉 0.6、直走 0.12／0.15，含起步與停下，舵機強度 100%／80%，
   9 個起步相位 × 2 組雜訊），規則離線套在估計值上，觸發一次就算誤觸發。
2. **救回**：側推，三種外力，每條規則各跑一次，到固定的結束時間為止，真傾角 > 45° 算倒。
   - `short`：短推 0.1 s。
   - `ramp_fixed`：側力 0 → 上限，升完再維持 0.5 s 後撤掉；停不停都一樣（外來的推力）。
   - `ramp_gait`：同樣升上去，但**一停下就撤掉**；不停就一直維持到結束。模仿「走路本身造成的側翻，停下來原因就消失」
     （實機右腳單撐側翻比較像這種，但這是假設）。
   另跑一次「不停」（`none`）當基準：不停也不會倒的情境，看規則有沒有反而讓它倒；不停會倒的情境，看規則救回幾個。

用法：
    cd nous_duck/sim
    .venv/bin/python -m walk_sim.trigger_compare --out ../docs/validation/data/trigger-compare-sim-2026-12-11.json \\
        --logs <實機 jsonl 資料夾>
    .venv/bin/python -m walk_sim.trigger_compare --quick
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from .measure import HZ, ramp
from .model import CONTROL_DT
from .sim import SimOptions, WalkSim
from .tilt_replay import TiltEstimators, mass_cases
from .weigh_check import opts_for

FALL_DEG = 45.0
BOTH_FEET_N = int(round(0.3 * HZ))
RATE_LAG = 2  # 變化率用幾拍前的估計值
GAP_S = 0.1  # 實機紀錄的取樣間隔超過這個值，就當作中斷（暫停、漏取樣多筆）
REBASE_S = 0.3  # 實機紀錄的對照：送指令前多久取基準
ACC_NOISE = 0.3  # m/s²，均勻 ±
GYRO_NOISE = 0.05  # rad/s，均勻 ±
CASE = mass_cases()[0]


@dataclass(frozen=True)
class Rule:
    """估計傾角 θ（°）與變化率 θ̇（°/s）的觸發規則。

    主條件：m = θ + pred_s·θ̇ 超過 `deg`，持續 `hold_s`。
    副條件（`rate_dps` 有值時）：θ > `rate_tilt_deg` 而且 θ̇ > `rate_dps`，持續 `rate_hold_s`。兩者任一成立就觸發。
    """

    name: str
    deg: float
    hold_s: float = 0.2
    pred_s: float = 0.0
    rate_tilt_deg: float | None = None
    rate_dps: float | None = None
    rate_hold_s: float = 0.06


RULES = (
    Rule("now_10", 10.0),  # 現行：walk-start --tilt-stop-deg 10
    Rule("thr_8", 8.0),
    Rule("thr_6", 6.0),
    Rule("thr_8_h0.1", 8.0, hold_s=0.1),
    Rule("rate_6_30", 10.0, rate_tilt_deg=6.0, rate_dps=30.0),
    Rule("rate_5_20", 10.0, rate_tilt_deg=5.0, rate_dps=20.0),
    Rule("pred_0.2", 10.0, hold_s=0.1, pred_s=0.2),
    Rule("pred_0.3", 10.0, hold_s=0.1, pred_s=0.3),
)
RULE_BY_NAME = {r.name: r for r in RULES}


class RuleState:
    """照 `fall.py` 用時間判斷「持續」：條件第一次成立的時間 t0，之後一直成立且 t − t0 ≥ hold 就觸發（漏掉的取樣不影響）。"""

    def __init__(self, rule: Rule):
        self.r = rule
        self.since_main: float | None = None
        self.since_rate: float | None = None
        self.last_t: float | None = None

    def metric(self, theta: float, rate: float) -> float:
        return theta + self.r.pred_s * rate

    def step(self, theta: float, rate: float, t: float) -> bool:
        eps = 1e-6
        # 取樣中斷（例如紀錄裡濾掉的暫停段）超過 hold 時間：計時歸零，不把空檔前後接成「持續」。
        if self.last_t is not None and t - self.last_t > self.r.hold_s + eps:
            self.since_main = None
            self.since_rate = None
        self.last_t = t
        if self.metric(theta, rate) > self.r.deg:
            self.since_main = t if self.since_main is None else self.since_main
        else:
            self.since_main = None
        fire = self.since_main is not None and t - self.since_main >= self.r.hold_s - eps
        if self.r.rate_dps is not None:
            if theta > self.r.rate_tilt_deg and rate > self.r.rate_dps:
                self.since_rate = t if self.since_rate is None else self.since_rate
            else:
                self.since_rate = None
            fire = fire or (self.since_rate is not None and t - self.since_rate >= self.r.rate_hold_s - eps)
        return fire


def first_trigger(rule: Rule, thetas, rates, ts=None) -> int | None:
    st = RuleState(rule)
    for i, (th, rt) in enumerate(zip(thetas, rates)):
        if st.step(th, rt, ts[i] if ts is not None else i * CONTROL_DT):
            return i
    return None


def rates_from(thetas, ts=None, gap_s: float = GAP_S) -> list[float]:
    """變化率：和 RATE_LAG 筆之前的差分，用實際時間差。取樣中斷超過 gap_s 時從中斷後重新起算（不跨空檔差分）。"""
    out = []
    seg = 0
    for i, th in enumerate(thetas):
        if ts is not None and i > 0 and ts[i] - ts[i - 1] > gap_s:
            seg = i
        j = max(seg, i - RATE_LAG)
        dt = (ts[i] - ts[j]) if ts is not None else (i - j) * CONTROL_DT
        out.append((th - thetas[j]) / dt if dt > 0 else 0.0)
    return out


class Estimator:
    """互補濾波（comp_0.5）＋變化率，可加雜訊。"""

    def __init__(self, acc0, rng: np.random.Generator | None):
        self.rng = rng
        self.est = TiltEstimators(np.asarray(acc0, float))
        self.hist: list[float] = []

    def update(self, acc, gyro) -> tuple[float, float]:
        acc = np.asarray(acc, float)
        gyro = np.asarray(gyro, float)
        if self.rng is not None:
            acc = acc + self.rng.uniform(-ACC_NOISE, ACC_NOISE, 3)
            gyro = gyro + self.rng.uniform(-GYRO_NOISE, GYRO_NOISE, 3)
        th = self.est.update(acc, gyro)["comp_0.5"]
        self.hist.append(th)
        j = max(0, len(self.hist) - 1 - RATE_LAG)
        rate = (th - self.hist[j]) / (max(1, len(self.hist) - 1 - j) * CONTROL_DT)
        return th, rate


def _true_tilt(sim: WalkSim, g0: np.ndarray) -> float:
    R = sim.d.xmat[sim._base].reshape(3, 3)
    g = R.T @ np.array([0.0, 0.0, 1.0])
    return math.degrees(math.acos(max(-1.0, min(1.0, float(g @ g0)))))


def _new_sim(kp_scale: float, phase0: int) -> tuple[WalkSim, np.ndarray]:
    sim = WalkSim(SimOptions(model=opts_for(CASE["head_g"], 0.0, kp_scale, CASE["battery"])))
    sim.hold(HZ)  # 暫停站好
    sim.imitation_i = float(phase0 - 1)
    R = sim.d.xmat[sim._base].reshape(3, 3)
    return sim, R.T @ np.array([0.0, 0.0, 1.0])


# --------------------------------------------------------------------------- 1. 正常走路的誤觸發
NORMAL_CMDS = {"turnR_0.6": (0.0, 0.0, -0.6), "turnL_0.6": (0.0, 0.0, 0.6), "fwd_0.12": (0.12, 0.0, 0.0), "fwd_0.15": (0.15, 0.0, 0.0)}
NORMAL_KP = (1.0, 0.8)
NORMAL_PHASES = tuple(range(0, 27, 3))
NORMAL_SEEDS = (1, 2)


def normal_walk(args) -> dict:
    """零速 1 s → 斜坡到指令 → 走 4 s → 斜坡到 0 → 1.5 s。回傳估計值序列與每條規則有沒有觸發。"""
    cmd_name, kp, phase0, seed = args
    sim, g0 = _new_sim(kp, phase0)
    rng = np.random.default_rng(seed)
    _, acc = sim.imu()
    est = Estimator(acc, rng)
    target = np.array(NORMAL_CMDS[cmd_name])
    cur = np.zeros(3)
    thetas, rates, true = [], [], []
    fell = False
    n = int(7.0 * HZ)
    for i in range(n):
        goal = target if HZ <= i < int(5.5 * HZ) else np.zeros(3)
        cur = ramp(cur, goal)
        info = sim.step(list(cur))
        gyro, acc = sim.imu()
        th, rt = est.update(acc, gyro)
        thetas.append(th)
        rates.append(rt)
        true.append(_true_tilt(sim, g0))
        fell = fell or info.fallen
    trig = {r.name: first_trigger(r, thetas, rates) for r in RULES}
    return {"cmd": cmd_name, "kp_scale": kp, "phase0": phase0, "seed": seed, "fell": fell,
            "peak_est_deg": round(max(thetas), 2), "peak_true_deg": round(max(true), 2),
            "peak_rate_dps": round(max(rates), 1),
            "trigger_s": {k: (None if v is None else round((v + 1) * CONTROL_DT, 2)) for k, v in trig.items()}}


def normal_jobs(quick: bool) -> list[tuple]:
    cmds = list(NORMAL_CMDS)[:2] if quick else list(NORMAL_CMDS)
    kps = NORMAL_KP[:1] if quick else NORMAL_KP
    ph = NORMAL_PHASES[:2] if quick else NORMAL_PHASES
    seeds = NORMAL_SEEDS[:1] if quick else NORMAL_SEEDS
    return [(c, k, p, s) for c in cmds for k in kps for p in ph for s in seeds]


# --------------------------------------------------------------------------- 2. 側推的救回
PUSH_CMDS = {"turnR": (0.0, 0.0, -0.6), "fwd": (0.12, 0.0, 0.0)}
SHORT_FORCES_N = (6, 8, 10, 12, 16, 20)
SHORT_OFFSETS = tuple(range(0, 27, 3))
RAMP_FMAX_N = (4, 6, 8, 10)
RAMP_S = (0.5, 1.0, 2.0)
RAMP_OFFSETS = (0, 9, 18)
RAMP_HOLD_S = 0.5  # 升完之後再維持多久才撤掉
PUSH_START_S = 1.5
END_S = 7.0


def push_force(push: str, force: float, ramp_s: float | None, i: int, start: int, stopped: bool = False) -> float:
    if i < start:
        return 0.0
    if push == "short":
        return force if i < start + int(round(0.1 * HZ)) else 0.0
    if push == "ramp_gait" and stopped:
        return 0.0
    k = (i - start) / (ramp_s * HZ)
    if k <= 1.0:
        return force * k
    if push == "ramp_gait":
        return force
    return force if i < start + int(round((ramp_s + RAMP_HOLD_S) * HZ)) else 0.0


def push_run(args) -> dict:
    """rule＝None 代表不停（基準）。"""
    rule_name, cmd, push, force, direction, offset, ramp_s = args
    rule = RULE_BY_NAME.get(rule_name)
    sim, g0 = _new_sim(1.0, 0)
    rng = np.random.default_rng(1000 + offset)
    _, acc = sim.imu()
    est = Estimator(acc, rng)
    st = RuleState(rule) if rule else None
    target = np.array(PUSH_CMDS[cmd])
    cur = np.zeros(3)
    start = int(PUSH_START_S * HZ) + offset
    triggered_at, paused, both = None, False, 0
    hold = None
    fell_at, peak = None, 0.0
    for i in range(int(END_S * HZ)):
        f = push_force(push, force, ramp_s, i, start, stopped=triggered_at is not None)
        sim.d.xfrc_applied[sim._base, :3] = (0.0, direction * f, 0.0)
        if triggered_at is None:
            cur = ramp(cur, target)
            sim.step(list(cur))
        elif not paused:
            cur = ramp(cur, np.zeros(3))
            sim.step(list(cur))
            cl, cr = sim.feet_contacts()
            both = both + 1 if (cl and cr) else 0
            if both >= BOTH_FEET_N:
                paused = True
                hold = sim.motor_targets.copy()
        else:
            sim.hold(1)  # 暫停：保持最後目標
        gyro, acc = sim.imu()
        th, rt = est.update(acc, gyro)
        if st is not None and triggered_at is None and st.step(th, rt, i * CONTROL_DT):
            triggered_at = i
        tl = _true_tilt(sim, g0)
        peak = max(peak, tl)
        if tl > FALL_DEG:
            fell_at = i
            break
    sim.d.xfrc_applied[:] = 0
    return {"rule": rule_name, "cmd": cmd, "push": push, "force": force, "dir": direction, "offset": offset,
            "ramp_s": ramp_s, "fell": fell_at is not None,
            "trigger_s": None if triggered_at is None else round((triggered_at - start + 1) * CONTROL_DT, 2),
            "fall_s": None if fell_at is None else round((fell_at - start + 1) * CONTROL_DT, 2),
            "peak_true_deg": round(peak, 1)}


def push_jobs(quick: bool) -> list[tuple]:
    names = ["none"] + [r.name for r in RULES]
    out = []
    forces = SHORT_FORCES_N[2:4] if quick else SHORT_FORCES_N
    offs = SHORT_OFFSETS[:2] if quick else SHORT_OFFSETS
    for c in PUSH_CMDS:
        for f in forces:
            for d in (-1, 1):
                for o in offs:
                    out += [(n, c, "short", f, d, o, None) for n in names]
    fm = RAMP_FMAX_N[1:3] if quick else RAMP_FMAX_N
    rs = RAMP_S[1:2] if quick else RAMP_S
    ro = RAMP_OFFSETS[:1] if quick else RAMP_OFFSETS
    for kind in ("ramp_fixed", "ramp_gait"):
        for c in PUSH_CMDS:
            for f in fm:
                for d in (-1, 1):
                    for o in ro:
                        for r in rs:
                            out += [(n, c, kind, f, d, o, r) for n in names]
    return out


# --------------------------------------------------------------------------- 3. 實機紀錄重算
def replay_log(path: Path) -> dict:
    """實機 50 Hz 紀錄：直接用紀錄裡 duckd `fall.py` 算的 `rel`（互補濾波，就是實機觸發用的值），
    變化率用同樣的 2 拍差分，套每條規則，看什麼時候會觸發。時間從第一筆非零指令算起（負值＝還在零速時）。
    """
    rows = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
    rows = [r for r in rows if not r.get("paused") and r.get("rel") is not None]
    t_cmd = next((r["t"] for r in rows if r.get("cmd") and any(abs(x) > 1e-6 for x in r["cmd"])), None)
    t0 = t_cmd if t_cmd is not None else (rows[0]["t"] if rows else 0.0)
    thetas = [float(r["rel"]) for r in rows]
    ts = [r["t"] - t0 for r in rows]
    rates = rates_from(thetas, ts)
    pre = [th for th, t in zip(thetas, ts) if t < 0]
    out = {"file": path.name, "n": len(rows), "has_cmd": t_cmd is not None,
           "peak_rel_deg": round(max(thetas), 1) if thetas else None,
           "zero_speed_rel_max_deg": round(max(pre), 1) if pre else None,
           "peak_rate_dps": round(max(rates), 1) if rates else None,
           "trigger_s": {}}
    for r in RULES:
        i = first_trigger(r, thetas, rates, ts)
        out["trigger_s"][r.name] = None if i is None else round(ts[i], 2)
    # 對照：送指令前 REBASE_S 秒才取基準（那段加速度的平均），用同樣的互補濾波從那裡重算
    if t_cmd is not None:
        seg = [r for r in rows if r["t"] >= t_cmd - REBASE_S and r.get("a") and r.get("w")]
        pre_a = [r["a"] for r in seg if r["t"] < t_cmd]
        if len(pre_a) >= 3:
            est = Estimator(np.mean(np.array(pre_a, float), axis=0), None)
            th2, ts2 = [], []
            for r in seg:
                th2.append(est.update(r["a"], r["w"])[0])
                ts2.append(r["t"] - t_cmd)
            rt2 = rates_from(th2, ts2)
            out["rebased"] = {"peak_deg": round(max(th2), 1),
                              "trigger_s": {}}
            for r in RULES:
                i = first_trigger(r, th2, rt2, ts2)
                out["rebased"]["trigger_s"][r.name] = None if i is None else round(ts2[i], 2)
    return out


# --------------------------------------------------------------------------- 統計
def summarize(normal: list[dict], pushes: list[dict]) -> dict:
    names = [r.name for r in RULES]
    s_normal = {n: sum(1 for r in normal if r["trigger_s"][n] is not None) for n in names}
    by_cmd = {}
    for c in sorted({r["cmd"] for r in normal}):
        rs = [r for r in normal if r["cmd"] == c]
        by_cmd[c] = {"n": len(rs), "peak_est_deg_max": max(r["peak_est_deg"] for r in rs),
                     "peak_rate_dps_max": max(r["peak_rate_dps"] for r in rs),
                     "false": {n: sum(1 for r in rs if r["trigger_s"][n] is not None) for n in names}}
    key = lambda r: (r["cmd"], r["push"], r["force"], r["dir"], r["offset"], r["ramp_s"])
    base = {key(r): r for r in pushes if r["rule"] == "none"}
    fatal = {k for k, r in base.items() if r["fell"]}
    safe = {k for k, r in base.items() if not r["fell"]}
    s_push = {}
    for kind in sorted({r["push"] for r in pushes}):
        kf = {k for k in fatal if k[1] == kind}
        ks = {k for k in safe if k[1] == kind}
        s_push[kind] = {}
        for n in names:
            rs = {key(r): r for r in pushes if r["rule"] == n}
            lead = [base[k]["fall_s"] - rs[k]["trigger_s"] for k in kf
                    if rs[k]["trigger_s"] is not None and rs[k]["trigger_s"] <= base[k]["fall_s"]]
            s_push[kind][n] = {"saved": sum(1 for k in kf if not rs[k]["fell"]), "of_fatal": len(kf),
                               "caused_fall": sum(1 for k in ks if rs[k]["fell"]),
                               "stopped_when_safe": sum(1 for k in ks if rs[k]["trigger_s"] is not None), "of_safe": len(ks),
                               "lead_s_median": None if not lead else round(float(np.median(lead)), 2)}
    return {"normal_false_triggers": s_normal, "normal_runs": len(normal), "normal_by_cmd": by_cmd, "push": s_push}


def run_all(workers: int | None = None, quick: bool = False, logs: list[Path] | None = None) -> dict:
    with ProcessPoolExecutor(max_workers=workers or os.cpu_count()) as ex:
        normal = list(ex.map(normal_walk, normal_jobs(quick), chunksize=2))
        pushes = list(ex.map(push_run, push_jobs(quick), chunksize=4))
    return {
        "simulated": True,
        "level": "模擬（MuJoCo＋上游策略 BEST_WALK_ONNX_2）；real_logs 一節是實機紀錄的離線重算",
        "mass_case": CASE["name"],
        "estimator": {"type": "complementary", "tau_s": 0.5, "gate": 0.25, "rate_lag_steps": RATE_LAG,
                      "sim_noise": {"acc_uniform_mps2": ACC_NOISE, "gyro_uniform_rps": GYRO_NOISE}},
        "stop": "zero_step（duckd 現行）",
        "rules": [asdict(r) for r in RULES],
        "quick": quick,
        "summary": summarize(normal, pushes),
        "real_logs": [replay_log(p) for p in (logs or [])],
        "normal": normal,
        "push_columns": ["rule", "cmd", "push", "force", "dir", "offset", "ramp_s", "fell", "trigger_s", "fall_s", "peak_true_deg"],
        "push": pushes,
    }


def to_json_text(res: dict) -> str:
    """normal、push 每一筆一行。"""
    head = {k: v for k, v in res.items() if k not in ("normal", "push")}
    text = json.dumps(head, ensure_ascii=False, indent=1)[:-2]
    normal = ",\n  ".join(json.dumps(r, ensure_ascii=False) for r in res["normal"])
    push = ",\n  ".join(json.dumps([r[c] for c in res["push_columns"]], ensure_ascii=False) for r in res["push"])
    return text + ',\n "normal": [\n  ' + normal + '\n ],\n "push": [\n  ' + push + "\n ]\n}\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--workers", type=int)
    ap.add_argument("--logs", type=Path, nargs="*", default=[], help="實機 50 Hz jsonl（檔案或資料夾）")
    a = ap.parse_args(argv)
    logs = []
    for p in a.logs:
        logs += sorted(p.glob("imu-*.jsonl")) if p.is_dir() else [p]
    res = run_all(a.workers, a.quick, logs)
    s = res["summary"]
    print(f"正常走路 {s['normal_runs']} 次的誤觸發：" + "  ".join(f"{k} {v}" for k, v in s["normal_false_triggers"].items()))
    for c, row in s["normal_by_cmd"].items():
        print(f"  {c:10s} n={row['n']} 估計峰值 {row['peak_est_deg_max']}° 變化率峰值 {row['peak_rate_dps_max']}°/s  " +
              "  ".join(f"{k} {v}" for k, v in row["false"].items()))
    for kind, rows in s["push"].items():
        for k, v in rows.items():
            print(f"推 {kind:10s} {k:11s} 救回 {v['saved']}/{v['of_fatal']}  反而倒 {v['caused_fall']}/{v['of_safe']}  不必要的停 {v['stopped_when_safe']}/{v['of_safe']}  觸發比倒早 {v['lead_s_median']} s")
    for r in res["real_logs"]:
        print(f"實機 {r['file']}: rel 峰值 {r['peak_rel_deg']}° 零速時最大 {r['zero_speed_rel_max_deg']}° 變化率峰值 {r['peak_rate_dps']}°/s  " +
              "  ".join(f"{k} {v}" for k, v in r["trigger_s"].items()))
        if "rebased" in r:
            print(f"    重取基準：峰值 {r['rebased']['peak_deg']}°  " + "  ".join(f"{k} {v}" for k, v in r["rebased"]["trigger_s"].items()))
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(to_json_text(res))
        print(f"寫入 {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
