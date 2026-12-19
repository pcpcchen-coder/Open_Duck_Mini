"""底盤設定檔（`duck_nav/chassis.py` 的 `tracks_legless`）的來回任務模擬：有扶手／拆掉扶手分開跑。全部是模擬。

    cd nous_duck/sim
    .venv/bin/python -m tracks_sim.chassis_study --out ../docs/validation/data/tracks-chassis-profile-sim-2026-12-12.json

情境和 tracks-nav-sim-2026-12-11 §5 相同（合成的家、5 個地點輪流），但種子加倍（300～339，每格 40 趟；20 趟時第一次就進的次數雜訊太大）、`yaw_eff` 掃 1.0／0.8／0.65／0.5），
另外比較轉身後偏航容許量 `dock_turn_yaw_tol`（設定檔的 0.09 rad 與更緊的值），以及 duckd 還沒送陀螺儀（`*_nogyro`）的情況。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from pathlib import Path

import numpy as np

from duck_nav.chassis import load_chassis

from .body import SlipConfig
from .params import load_params
from .profile import DOCK_TURN_YAW_TOL
from .study import GAP_WHATIF_MM, PLACES, YAW_EFFS, arm_clear, run_trip, summarize_trips

#: 標籤 → 選項。`tol` 是轉身後偏航容許量（rad）；沒寫就用設定檔的值。
CASES = {
    "arms": {"dock_arms": True},
    "arms_tol0.035": {"dock_arms": True, "nav_overrides": {"dock_turn_yaw_tol": 0.035}},
    "arms_tol0.02": {"dock_arms": True, "nav_overrides": {"dock_turn_yaw_tol": 0.02}},
    "arms_yawcal": {"dock_arms": True, "nav_cal": True},
    "noarms": {"dock_arms": False},
    "noarms_tol0.035": {"dock_arms": False, "nav_overrides": {"dock_turn_yaw_tol": 0.035}},
    "noarms_yawcal": {"dock_arms": False, "nav_cal": True},
    "arms_nogyro": {"dock_arms": True, "use_gyro": False},
    "noarms_nogyro": {"dock_arms": False, "use_gyro": False},
}


def v_summary(trips: list[dict]) -> dict:
    """V 形座（沒有扶手時唯一的導引）第一次進入時的偏差與捕捉。"""
    first = [t["return_home"]["v_entries"][0] for t in trips if t["return_home"] and t["return_home"]["v_entries"]]
    if not first:
        return {"n": 0}
    lat = np.array([e["lateral_mm"] for e in first])
    yw = np.array([e["yaw_deg"] for e in first])
    return {
        "n": len(first),
        "captured_first": sum(e["captured"] for e in first),
        "lateral_mm_mean": round(float(lat.mean()), 1), "lateral_mm_std": round(float(lat.std()), 1), "lateral_mm_max_abs": round(float(np.abs(lat).max()), 1),
        "yaw_deg_max_abs": round(float(np.abs(yw).max()), 2),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tracks_sim.chassis_study", description=__doc__.split("\n")[0])
    ap.add_argument("--seeds", type=int, default=40)
    ap.add_argument("--seed0", type=int, default=300)
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--cases", default=",".join(CASES))
    ap.add_argument("--yaw-effs", default=",".join(str(y) for y in YAW_EFFS), help="要掃的 yaw_eff，逗號分隔（預設全部）")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    t0 = time.time()
    seeds = range(a.seed0, a.seed0 + a.seeds)
    cases = a.cases.split(",")
    yaw_effs = [float(y) for y in a.yaw_effs.split(",")]
    jobs = [(f"chassis_tracks+{c}", ye, s, PLACES[i % len(PLACES)], CASES[c]) for c in cases for ye in yaw_effs for i, s in enumerate(seeds)]
    with ProcessPoolExecutor(a.workers) as ex:
        trips = list(ex.map(run_trip, jobs, chunksize=2))
    summ = summarize_trips(trips)
    for r in summ:
        ts = [t for t in trips if t["variant"] == r["variant"] and t["yaw_eff"] == r["yaw_eff"]]
        r["first_v_entry"] = v_summary(ts)
        r["dock_arms"] = CASES[r["variant"].split("+")[1]]["dock_arms"]
        if not r["dock_arms"]:
            r.pop("first_arm_entry", None)  # 沒有扶手，這欄沒有意義
    prof = load_chassis("tracks_legless")
    out = {
        "simulated": True,
        "note": "平面運動學模擬（duck_tracks 的斜坡＋假設的滑移）＋合成的家＋mock 標籤觀測＋mock 充電訊號；導航用底盤設定檔 tracks_legless。不是實機結果",
        "generated_by": "nous_duck/sim/tracks_sim/chassis_study.py",
        "params": load_params().to_dict(),
        "slip_defaults": asdict(SlipConfig()),
        "profile": {"commands": prof.commands, "tau_s": prof.tau_s, "nav": prof.nav, "planner": prof.planner, "assumptions": prof.assumptions},
        "profile_dock_turn_yaw_tol": DOCK_TURN_YAW_TOL,
        "cases": CASES,
        "yaw_effs": yaw_effs,
        "seeds": [a.seed0, a.seed0 + a.seeds - 1],
        "gap_whatif_mm": GAP_WHATIF_MM,
        "trip_summary": summ,
        "trips": trips,
        "wall_time_s": round(time.time() - t0, 1),
    }
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, ensure_ascii=False, indent=None, separators=(",", ":")) + "\n", encoding="utf-8")
    keep = ("variant", "yaw_eff", "go_to_ok", "return_home_ok", "docked_first_attempt", "fail_reasons", "first_v_entry", "wall_collision_trips", "max_localization_error_m", "min_zone_distance_m")
    for r in summ:
        print(json.dumps({k: r.get(k) for k in keep} | ({"no_arm_contact": r["first_arm_entry"]["no_arm_contact"]} if "first_arm_entry" in r else {}), ensure_ascii=False))
    print("wall", out["wall_time_s"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
