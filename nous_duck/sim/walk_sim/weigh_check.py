"""新頭殼（2026-12-04 已裝在鴨子上）的秤重前後檢查。全部是**模擬值**。

兩種用法：

    cd nous_duck/sim
    # 1. 秤重前：在估計重量之外再加重，找出「多重多少開始出問題」（約 10 分鐘，12 核）
    .venv/bin/python -m walk_sim.weigh_check sweep --out ../docs/validation/data/new-head-margin-2026-12-04.json

    # 2. 秤重後：輸入實測重量（g），約 20～30 秒給出結論
    .venv/bin/python -m walk_sim.weigh_check measured --total-g 2560 --head-g 720
    #    電池已換成兩顆 21700（2026-12-05 起）：加 --battery21700，先扣掉這部分已知的機身變更
    .venv/bin/python -m walk_sim.weigh_check measured --total-g 2600 --battery21700 --seeds 40

    # 3. 秤的解析度不夠時：把可能的總重都跑一次（約 2 分鐘）
    .venv/bin/python -m walk_sim.weigh_check range --totals-g 2550 2600 2650 --out /tmp/weigh.json

秤重怎麼換算：

- `--total-g`：整隻鴨子（含電池）。估計值是 `p3_new_head_shell` 估計值的總質量（約 2455 g）。
- `--head-g`（選填）：拆下來的頭組。量法要跟模型的 `head_assembly` 一樣：**從 head_roll 舵機的舵盤以上**，
  也就是頭殼、裡面的元件、頭殼底板、側擺舵機與它的座（模型估計約 665 g）。拆不下來就不要填。
- 多出來（或少掉）的重量怎麼放：有填頭的重量，頭的差額放在頭組質心、其餘放在機身；
  只填整隻時，**全部當成頭變重**（最保守：頭變重比機身變重危險得多）。

檢查項目（都用週末試走的指令範圍：前進 0.15、原地轉 ±0.6、不側移、頭回正）：
站立、直走 0.15 與起步（9 個起步相位）、原地轉 ±0.6、直走的偏航、啟動時腿軟 1 秒、
隨機指令跌倒率（20 個種子 × 60 秒），各在舵機照模型與舵機弱 20% 兩種情況。
"""

from __future__ import annotations

import argparse
import math
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from .mass import MassItem, budget_items, load_budget, model_summary
from .mass_compare import KP_NOMINAL
from .measure import HZ, fall_rate, run_segment, stepping_fraction
from .model import CONTROL_DT, ModelOptions, build_model
from .sim import PHASE_PERIOD_STEPS, SimOptions, WalkSim

BUDGET = "p3_new_head_shell.json"
#: 新頭殼質心（頭殼座標 mm，hardware/head_shell §4）；多出來的頭重量放這裡。
HEAD_COM_MM = (28.0, 0.7, 165.4)
#: 機身多出來的重量：放在機身質心附近（base 座標）。
TRUNK_EXTRA_POS = (-0.05, 0.0, 0.05)
PHASES = list(range(0, PHASE_PERIOD_STEPS, 3))
WEEKEND_LIMITS = (0.15, 0.0, 0.6)


def base_items() -> list[MassItem]:
    return budget_items(load_budget(BUDGET), "nominal")


def nominal_masses() -> dict:
    s = model_summary(build_model(ModelOptions(mass_items=tuple(base_items()))))
    return {"total_g": round(s["total_mass_kg"] * 1000, 1), "head_assembly_g": round(s["head_assembly_mass_kg"] * 1000, 1)}


def extra_items(head_g: float, trunk_g: float) -> list[MassItem]:
    from mass_budget.make_p3_budgets import head_mm_to_base

    out = []
    if abs(head_g) > 1e-9:
        out.append(MassItem("weigh_head_delta", "head_assembly", head_g / 1000.0, tuple(head_mm_to_base(HEAD_COM_MM)), (0.15, 0.15, 0.06)))
    if abs(trunk_g) > 1e-9:
        out.append(MassItem("weigh_trunk_delta", "trunk_assembly", trunk_g / 1000.0, TRUNK_EXTRA_POS, (0.12, 0.08, 0.06)))
    return out


#: 2026-12-05 使用者把電池換成兩顆 21700（裝在新電池盒，hardware/battery_box）。**全部是名目或估計，沒有秤過**。
#: 上游模型的 2S 18650（每顆約 47 g）在 base (−0.130, ±0.0105, 0.0325)（robot.xml 的 cell 網格）；
#: 21700（每顆約 70 g，battery_box README）直立在 Pi 後面：電池盒列印座標 x ≈ −126.7、z ≈ −14.5 mm、y ±14.5，
#: 換成 base 約 (−0.146, 0, 0.050)。
BATTERY_21700 = [
    ("cells_18650_x2", -94.0, (-0.1296, 0.0, 0.0325), (0.02, 0.04, 0.065), "上游 2S 18650（名目 47 g × 2，拿掉）"),
    ("cells_21700_x2", 140.0, (-0.1457, 0.0, 0.0504), (0.021, 0.05, 0.07), "21700 × 2（名目 70 g × 2）"),
    ("holders_21700_x2", 15.0, (-0.1457, 0.0, 0.0504), (0.028, 0.06, 0.086), "兩個 21700 電池座比上游 18650 電池座多的重量（猜）"),
    ("battery_box_delta", 8.0, (-0.129, 0.0, 0.038), (0.04, 0.12, 0.12), "新電池盒（約 138 g，切片估算）比上游 body_back 多的料（猜：兩者實體體積 111.7 對 105.5 cm³）"),
]


def battery_items() -> list[MassItem]:
    return [MassItem(i, "trunk_assembly", g / 1000.0, pos, size) for i, g, pos, size, _ in BATTERY_21700]


def battery_delta_g() -> float:
    return float(sum(g for _, g, _, _, _ in BATTERY_21700))


def opts_for(head_g: float, trunk_g: float, kp_scale: float, battery: bool = False) -> ModelOptions:
    items = base_items() + (battery_items() if battery else []) + extra_items(head_g, trunk_g)
    return ModelOptions(mass_items=tuple(items), kp=KP_NOMINAL * kp_scale)


# --------------------------------------------------------------------------- 量測
def walk_checks(opts: ModelOptions) -> dict:
    """直走 0.15、起步 0.15 與 0.12、原地轉 ±0.6；9 個起步相位。"""
    out = {}
    for label, cmd in (("vx_0.15", [0.15, 0, 0]), ("vx_0.12", [0.12, 0, 0]), ("turn_+0.6", [0, 0, 0.6]), ("turn_-0.6", [0, 0, -0.6]), ("vx_-0.15", [-0.15, 0, 0])):
        started, fallen, speed, yaw_per_m, tilt = 0, 0, [], [], []
        for k in PHASES:
            sim = WalkSim(SimOptions(model=opts))
            run_segment(sim, [0, 0, 0], (50 + k) / HZ)
            _, a, _ = run_segment(sim, cmd, 3.0)
            tr, infos, _ = run_segment(sim, cmd, 5.0)
            tilt.append(max(i.tilt_deg for i in a + infos))
            if infos[-1].fallen or a[-1].fallen:
                fallen += 1
                continue
            if stepping_fraction(infos) > 0.2:
                started += 1
            T = len(infos) * CONTROL_DT
            speed.append(tr.yaw / T if "turn" in label else tr.fwd / T)
            if "vx" in label and abs(tr.fwd) > 0.05:
                yaw_per_m.append(math.degrees(tr.yaw) / tr.fwd)
        out[label] = {
            "started": started,
            "fallen": fallen,
            "n": len(PHASES),
            "speed_mean": round(float(np.mean(speed)), 4) if speed else None,
            "yaw_deg_per_m_mean": round(float(np.mean(yaw_per_m)), 1) if yaw_per_m else None,
            "tilt_max_deg": round(float(np.max(tilt)), 1),
        }
    return out


def soft_start_check(opts: ModelOptions, kp_soft: float = 2.0, secs: float = 1.0) -> dict:
    """上游 RLWalk 啟動時腿軟（模型 kp 2.0、1 秒，站姿目標）→ 接回策略站 3 秒。模型沒有齒輪靜摩擦，比實機悲觀。"""
    sim = WalkSim(SimOptions(model=opts))
    run_segment(sim, [0, 0, 0], 0.5)
    z0 = sim.info().z
    kp0 = sim.m.actuator_gainprm[:, 0].copy()
    sim.m.actuator_gainprm[:, 0] = kp_soft
    sim.m.actuator_biasprm[:, 1] = -kp_soft
    tilt, zs = [], []
    for _ in range(int(secs * HZ)):
        sim.hold(1)
        inf = sim.info()
        tilt.append(inf.tilt_deg)
        zs.append(inf.z)
    sim.m.actuator_gainprm[:, 0] = kp0
    sim.m.actuator_biasprm[:, 1] = -kp0
    _, infos, _ = run_segment(sim, [0, 0, 0], 3.0)
    return {"kp_soft_model": kp_soft, "sag_mm": round((z0 - min(zs)) * 1000, 1), "tilt_max_soft_deg": round(max(tilt), 1), "fallen_after": bool(infos[-1].fallen)}


def check_one(args) -> dict:
    head_g, trunk_g, kp_scale, seeds = args[:4]
    battery = bool(args[4]) if len(args) > 4 else False
    opts = opts_for(head_g, trunk_g, kp_scale, battery)
    s = model_summary(build_model(opts))
    st = WalkSim(SimOptions(model=opts))
    tr, infos, _ = run_segment(st, [0, 0, 0], 10.0)
    fr = fall_rate(seeds, 60.0, label="weekend", limited=True, limits=WEEKEND_LIMITS, model_kw={"mass_items": opts.mass_items, "kp": opts.kp})
    return {
        "extra_head_g": head_g,
        "extra_trunk_g": trunk_g,
        "battery_21700": battery,
        "kp_scale": kp_scale,
        "total_g": round(s["total_mass_kg"] * 1000, 1),
        "head_assembly_g": round(s["head_assembly_mass_kg"] * 1000, 1),
        "com_z_mm": round(s["com_base_m"][2] * 1000, 1),
        "stand": {"fallen": bool(infos[-1].fallen), "tilt_max_deg": round(max(i.tilt_deg for i in infos), 1), "stepping": round(stepping_fraction(infos), 3)},
        "walk": walk_checks(opts),
        "soft_start": soft_start_check(opts),
        "fall_rate_weekend": {k: fr[k] for k in ("seeds", "falls", "fall_rate", "tilt_max_deg_p50", "tilt_max_deg_worst")},
    }


def verdict(row: dict) -> dict:
    """依模擬結果給「能不能著地試走」的判斷。門檻寫在這裡，驗證紀錄引用。"""
    w = row["walk"]
    problems = []
    if row["stand"]["fallen"]:
        problems.append("站著就跌倒")
    if w["vx_0.15"]["fallen"] or w["vx_0.15"]["started"] < 9:
        problems.append(f"vx 0.15 起步 {w['vx_0.15']['started']}/9、跌倒 {w['vx_0.15']['fallen']}")
    for t in ("turn_+0.6", "turn_-0.6"):
        if w[t]["fallen"] or w[t]["started"] < 9:
            problems.append(f"{t} 起步 {w[t]['started']}/9、跌倒 {w[t]['fallen']}")
    if row["fall_rate_weekend"]["falls"] > 0:
        problems.append(f"週末指令範圍的隨機指令跌倒 {row['fall_rate_weekend']['falls']}/{row['fall_rate_weekend']['seeds']}")
    warnings = []
    if w["vx_0.15"]["tilt_max_deg"] > 10:
        warnings.append(f"直走傾角最大 {w['vx_0.15']['tilt_max_deg']}°（估計值約 6°）")
    if w["vx_-0.15"]["started"] < 9:
        warnings.append(f"後退 −0.15 起步只有 {w['vx_-0.15']['started']}/9")
    if row["soft_start"]["fallen_after"]:
        warnings.append("啟動腿軟 1 秒後跌倒（模擬比實機悲觀；啟動時一定要托住）")
    return {"ok_to_ground_test": not problems, "problems": problems, "warnings": warnings}


# --------------------------------------------------------------------------- 偏航修正
def yaw_trim(args) -> dict:
    """直走 0.15 時加一點反方向的轉向，抵銷新頭殼往左偏。"""
    w, kp_scale = args
    opts = opts_for(0.0, 0.0, kp_scale)
    yaw_m, lat_m, speed, started = [], [], [], 0
    for k in PHASES:
        sim = WalkSim(SimOptions(model=opts))
        run_segment(sim, [0, 0, 0], (50 + k) / HZ)
        run_segment(sim, [0.15, 0, w], 3.0)
        tr, infos, _ = run_segment(sim, [0.15, 0, w], 6.0)
        if stepping_fraction(infos) > 0.2:
            started += 1
        if tr.fwd > 0.05:
            yaw_m.append(math.degrees(tr.yaw) / tr.fwd)
            lat_m.append(tr.left / tr.fwd)
        speed.append(tr.fwd / (len(infos) * CONTROL_DT))
    return {
        "cmd_yaw_rate": w,
        "kp_scale": kp_scale,
        "started": started,
        "speed_mean": round(float(np.mean(speed)), 4),
        "yaw_deg_per_m": {"mean": round(float(np.mean(yaw_m)), 1), "min": round(float(np.min(yaw_m)), 1), "max": round(float(np.max(yaw_m)), 1)},
        "lateral_m_per_m": {"mean": round(float(np.mean(lat_m)), 3), "min": round(float(np.min(lat_m)), 3), "max": round(float(np.max(lat_m)), 3)},
    }


def path_width(yaw_deg_per_m: float, lateral_per_m: float, dist_m: float = 2.0) -> float:
    """固定偏航率走 dist_m 時，偏離直線多遠（m）：圓弧的橫向位移＋固定的側滑。"""
    k = math.radians(yaw_deg_per_m)  # 每 m 轉多少 rad＝曲率
    arc = (1 - math.cos(k * dist_m)) / k if abs(k) > 1e-9 else 0.0
    return abs(arc) + abs(lateral_per_m) * dist_m


# --------------------------------------------------------------------------- 主流程
def run_sweep(workers: int | None) -> dict:
    jobs = [(h, 0.0, kp, 20) for kp in (1.0, 0.8) for h in (0.0, 50.0, 100.0, 150.0, 200.0, 300.0)]
    jobs += [(0.0, t, kp, 20) for kp in (1.0, 0.8) for t in (200.0, 400.0)]
    jobs += [(0.0, 0.0, kp, 20) for kp in (0.9, 0.7)]
    trims = [(w, kp) for kp in (1.0, 0.8) for w in (0.0, -0.1, -0.2, -0.3, -0.4)]
    with ProcessPoolExecutor(max_workers=workers or os.cpu_count()) as ex:
        rows = list(ex.map(check_one, jobs))
        tr = list(ex.map(yaw_trim, trims))
    for r in rows:
        r["verdict"] = verdict(r)
    for t in tr:
        t["deviation_after_2m_m"] = round(path_width(t["yaw_deg_per_m"]["mean"], t["lateral_m_per_m"]["mean"]), 3)
    return {
        "simulated": True,
        "note": "MuJoCo 模擬；新頭殼質量預算 p3_new_head_shell 的估計值，再加上 extra_head_g（放在頭組質心）或 extra_trunk_g（機身）。不是實機量測",
        "nominal": nominal_masses(),
        "weekend_command_limits_vx_vy_yaw": list(WEEKEND_LIMITS),
        "rows": rows,
        "yaw_trim": tr,
    }


def run_measured(total_g: float, head_g: float | None, workers: int | None, battery: bool = False, seeds: int = 20) -> dict:
    nom = nominal_masses()
    known = battery_delta_g() if battery else 0.0
    if head_g is not None:
        dh = head_g - nom["head_assembly_g"]
        dt = (total_g - nom["total_g"] - known) - dh
    else:
        dh, dt = total_g - nom["total_g"] - known, 0.0
    jobs = [(dh, dt, kp, seeds, battery) for kp in (1.0, 0.8)]
    with ProcessPoolExecutor(max_workers=workers or 2) as ex:
        rows = list(ex.map(check_one, jobs))
    for r in rows:
        r["verdict"] = verdict(r)
    return {
        "simulated": True,
        "input": {"total_g": total_g, "head_g": head_g, "battery_21700": battery},
        "nominal": nom,
        "applied": {
            "battery_21700_known_delta_g": known,
            "extra_head_g": round(dh, 1),
            "extra_trunk_g": round(dt, 1),
            "note": "只給整隻時，扣掉已知的機身變更（21700）之後，差額全部當成頭變重（保守）",
        },
        "rows": rows,
    }


def run_range(totals: list[float], workers: int | None, seeds: int = 40) -> dict:
    """秤重解析度不夠時（例如只知道 2.6 kg ≈ 2.55～2.65）：每個可能的總重 × 兩種歸屬 × 舵機強度。

    歸屬：`battery`＝扣掉 21700 的已知變更、剩下的算頭；`all_head`＝全部差額都算頭（最保守，等於當作 21700 沒有比 18650 重）。
    """
    nom = nominal_masses()
    known = battery_delta_g()
    jobs, keys = [], []
    for t in totals:
        for attr in ("battery", "all_head"):
            dh = t - nom["total_g"] - (known if attr == "battery" else 0.0)
            for kp in (1.0, 0.9, 0.8):
                jobs.append((dh, 0.0, kp, seeds, attr == "battery"))
                keys.append((t, attr))
    with ProcessPoolExecutor(max_workers=workers or os.cpu_count()) as ex:
        rows = list(ex.map(check_one, jobs))
    for r, (t, attr) in zip(rows, keys):
        r["verdict"] = verdict(r)
        r["measured_total_g"] = t
        r["attribution"] = attr
    return {
        "simulated": True,
        "note": "MuJoCo 模擬；新頭殼質量預算 p3_new_head_shell 的估計值＋實測總重的差額。21700 與新電池盒的變更是名目或估計，沒有秤過。不是實機量測",
        "nominal": nom,
        "battery_21700_items": [{"id": i, "delta_g": g, "pos_base_m": list(pos), "note": n} for i, g, pos, _, n in BATTERY_21700],
        "weekend_command_limits_vx_vy_yaw": list(WEEKEND_LIMITS),
        "rows": rows,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m walk_sim.weigh_check")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s1 = sub.add_parser("sweep")
    s1.add_argument("--out", type=Path, required=True)
    s1.add_argument("--workers", type=int, default=None)
    s2 = sub.add_parser("measured")
    s2.add_argument("--total-g", type=float, required=True)
    s2.add_argument("--head-g", type=float, default=None)
    s2.add_argument("--battery21700", action="store_true", help="電池已換成兩顆 21700（新電池盒）：先扣掉這部分已知的機身變更")
    s2.add_argument("--seeds", type=int, default=20)
    s2.add_argument("--out", type=Path, default=None)
    s2.add_argument("--workers", type=int, default=None)
    s3 = sub.add_parser("range")
    s3.add_argument("--totals-g", type=float, nargs="+", required=True)
    s3.add_argument("--out", type=Path, required=True)
    s3.add_argument("--seeds", type=int, default=40)
    s3.add_argument("--workers", type=int, default=None)
    a = ap.parse_args(argv)
    from .weekend import dumps

    if a.cmd == "range":
        out = run_range(a.totals_g, a.workers, a.seeds)
        a.out.write_text(dumps(out), encoding="utf-8")
        print(f"寫入 {a.out}")
        return 0

    if a.cmd == "sweep":
        out = run_sweep(a.workers)
        a.out.write_text(dumps(out), encoding="utf-8")
        print(f"寫入 {a.out}")
        return 0
    out = run_measured(a.total_g, a.head_g, a.workers, a.battery21700, a.seeds)
    if a.out:
        a.out.write_text(dumps(out), encoding="utf-8")
    n = out["nominal"]
    print(f"模擬（不是實機）：估計 總重 {n['total_g']} g、頭組 {n['head_assembly_g']} g；輸入 總重 {a.total_g} g" + (f"、頭組 {a.head_g} g" if a.head_g else "（沒有頭的重量：差額全部算在頭上）"))
    if a.battery21700:
        print(f"已知的機身變更：21700 電池與新電池盒 {out['applied']['battery_21700_known_delta_g']:+} g（名目／估計）")
    print(f"套用：頭 {out['applied']['extra_head_g']:+} g、機身 {out['applied']['extra_trunk_g']:+} g")
    for r in out["rows"]:
        v = r["verdict"]
        tag = "舵機照模型" if r["kp_scale"] == 1.0 else f"舵機 kp ×{r['kp_scale']}"
        print(f"[{tag}] {'可以著地試走' if v['ok_to_ground_test'] else '先不要著地試走'}")
        for p in v["problems"]:
            print(f"  問題：{p}")
        for w in v["warnings"]:
            print(f"  注意：{w}")
        w = r["walk"]["vx_0.15"]
        print(f"  直走 0.15：{w['speed_mean']} m/s、每 1 m 偏航 {w['yaw_deg_per_m_mean']}°、傾角最大 {w['tilt_max_deg']}°；隨機指令跌倒 {r['fall_rate_weekend']['falls']}/{r['fall_rate_weekend']['seeds']}")
    # 舵機強度沒校正過，結論用「舵機 kp −20%」那一組（驗證紀錄 walk-weekend-sim §10.4）。
    decide = next(r for r in out["rows"] if r["kp_scale"] == 0.8)["verdict"]["ok_to_ground_test"]
    print(f"結論（依舵機弱 20% 判斷，模擬）：{'可以著地試走' if decide else '先不要著地試走：先架高確認舵機強度，再用實測重量重跑'}")
    return 0 if decide else 1


if __name__ == "__main__":
    sys.exit(main())
