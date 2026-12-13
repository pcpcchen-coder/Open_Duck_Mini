"""產生導航的履帶底盤設定檔（`robot/navigation/duck_nav/data/chassis/tracks_legless.json`）與它的反應表。

數字全部從 `params.load_params()`（parts.json＋duck_tracks.DriveConfig）與 `body.track_gait_model()` 算，不手抄。
硬體參數改了就重跑：

    cd nous_duck/sim && .venv/bin/python -m tracks_sim.profile

`tests/test_tracks_sim.py` 會檢查 repo 裡的檔案和這裡產生的一致。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import tracks_sim  # noqa: F401  （設定 sys.path）
from duck_nav.chassis import CHASSIS_DIR
from duck_nav.gait import DATA

from .body import track_gait_model
from .params import load_params

PROFILE_PATH = CHASSIS_DIR / "tracks_legless.json"
TABLE_NAME = "gait_response.tracks_legless.sim.json"
TABLE_PATH = DATA / TABLE_NAME

#: 回充收緊：原本是為了車寬 309 mm 時扶手每邊只剩 10.3 mm（雙足的容許量太鬆）。2026-12-12 縮窄成 269 mm 後每邊約 30 mm，
#: 2026-12-13 用新寬度重跑回座模擬，收緊下 160／160，看不到代價，先維持（要不要放鬆等使用者決定）。
#: 來源：docs/validation/tracks-nav-sim-2026-12-11.md §5、§7.1；tracks-narrow-dock-sim-2026-12-13.md §7。
DOCK_NAV = {
    "dock_align_tol_m": 0.006,
    "dock_max_align_retries": 8,
    "dock_back_hold_m": 0.25,
    "dock_back_heading": 0.04,
}
#: 轉身後的偏航容許量（rad）。原本以為要從雙足的 0.09 收緊（對扶手的容許量偏 1° 時只剩 ±7.9 mm），
#: 但模擬裡收緊到 0.035／0.02 回座反而變差（多轉幾次反而累積誤差），所以維持 0.09。
#: 比較見 docs/validation/tracks-chassis-profile-sim-2026-12-12.md §3。
DOCK_TURN_YAW_TOL = 0.09
#: 倒退進座的速度（m/s）：比上限慢，留時間修航向。
BACK_CMD = -0.06
#: 原地轉的指令占運動學上限的比例（大轉、細修）。
TURN_FRAC, TURN_FINE_FRAC = 0.9, 0.45
#: 外形外接半徑、車寬一半再留的邊（m）。
RADIUS_MARGIN_M, STOP_ZONE_MARGIN_M = 0.005, 0.025


def _r(x: float, n: int = 6) -> float:
    return round(float(x), n)


def build_table() -> dict:
    p = load_params()
    g = track_gait_model(p, yaw_eff=1.0)
    cells = [
        [{"vx": _r(g.vx[i, j]), "vy": _r(g.vy[i, j]), "yaw_rate": _r(g.w[i, j]), "started": _r(g.started[i, j])} for j in range(len(g.cmd_w))]
        for i in range(len(g.cmd_vx))
    ]
    return {
        "simulated": True,
        "source": "nous_duck/sim/tracks_sim/profile.py：差速履帶運動學（parts.json＋duck_tracks.DriveConfig），yaw_eff = 1.0（假設，未量）、縱向打滑 0；不是實機量測",
        "cmd_vx": [_r(v) for v in g.cmd_vx],
        "cmd_yaw_rate": [_r(v) for v in g.cmd_w],
        "cells": cells,
        "notes": "格式同 gait_response.sim.json：cells[i][j] 對應 cmd_vx[i]、cmd_yaw_rate[j]。履帶任何指令都會動，started 全 1；vy 是原地轉時軀幹原點的側向速度（−yaw_rate × 旋轉中心 x），不是側移",
    }


def build_profile() -> dict:
    p = load_params()
    pivot = p.max_pivot_yaw_cmd
    return {
        "name": "tracks_legless",
        "kind": "tracks",
        "simulated": True,
        "gait_table": TABLE_NAME,
        "commands": {"fwd": _r(p.v_max), "back": BACK_CMD, "turn": round(TURN_FRAC * pivot, 3), "turn_fine": round(TURN_FINE_FRAC * pivot, 3)},
        "tau_s": _r(max(0.05, p.v_max / p.accel / 2)),
        "nav": {
            "dock_lateral_trim_m": 0.0,
            "stop_zone_half_w": round(p.half_width + STOP_ZONE_MARGIN_M, 2),
            **DOCK_NAV,
            "dock_turn_yaw_tol": DOCK_TURN_YAW_TOL,
        },
        "planner": {"robot_radius_m": round(p.corner_radius_from_origin + RADIUS_MARGIN_M, 2)},
        "localizer": {},
        "assumptions": {
            "yaw_eff": 1.0,
            "yaw_eff_measured": False,
            "yaw_eff_note": "滑移轉向的轉角效率（實際轉速 ÷ 運動學轉速）。模擬掃 0.5～1.0；要在台架用陀螺儀量（A 線／J 線）。量到後重產反應表",
            "gyro_z_from_duckd": False,
            "gyro_note": "duckd 還沒把 IMU 陀螺儀送給導航（使用者同意做，排在台架測試之後，A 線）。在那之前 SensorFrame.gyro_z 是 None，里程的轉角只能用編碼器推，滑移轉向下不可靠；定位要靠標籤",
            "odom_yaw_reliable": False,
            "stepping_meaning": "履帶在轉（編碼器）。空轉卡住時編碼器還在轉，卡住偵測要另外定（A 線）",
            "icr_x_m": _r(p.icr_x, 4),
            "icr_note": "原地轉的旋轉中心假設在質心 x（parts.json legless.stability_estimate，估計）；配重或拆腿後實際質心改變時，原地轉 180° 的位移（約 2 × |icr_x|）跟著變",
            "total_kg_estimate": p.total_kg,
            "dock_arms_side_gap_m": _r(p.arm_side_gap_m, 4),
        },
        "source": f"nous_duck/sim/tracks_sim/profile.py 由 hardware/tracks/stl/parts.json 與 robot/tracks DriveConfig 產生：B = {p.track_width_m:.4f} m、v_max = {p.v_max:.4f} m/s、外形 {p.rear_x:.4f}～{p.front_x:.4f} m × 半寬 {p.half_width:.4f} m、質心 x {p.com_x:.4f} m（{p.total_kg:.2f} kg，估計）",
        "notes": [
            "模擬值，不是實機量測；不要手改，用 tracks_sim.profile 重新產生",
            "指令：前進 = 履帶速度上限；後退放慢；原地轉 = 運動學上限 v_max ÷ (B/2) 的 0.9 倍與 0.45 倍",
            f"回充收緊原本是為了充電座扶手（車寬 309 mm 時每邊 10.3 mm）；現在每邊 {p.arm_side_gap_m * 1000:.1f} mm。2026-12-13 用 269.4 mm 寬重跑過，收緊下有扶手與拆扶手結果相同，先維持（見 tracks-narrow-dock-sim-2026-12-13.md）。拆掉扶手時同一組參數也能用（見 tracks-chassis-profile-sim-2026-12-12.md）",
            "定位的過程雜訊（localizer）沿用雙足的值，還沒為履帶調",
        ],
    }


def dump(d: dict) -> str:
    return json.dumps(d, ensure_ascii=False, indent=1) + "\n"


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="只比對，不寫檔；不一致時結束碼 1")
    a = ap.parse_args(argv)
    targets = [(TABLE_PATH, dump(build_table())), (PROFILE_PATH, dump(build_profile()))]
    bad = []
    for path, text in targets:
        if a.check:
            if not Path(path).exists() or Path(path).read_text(encoding="utf-8") != text:
                bad.append(path)
        else:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(text, encoding="utf-8")
            print(f"寫入 {path}")
    if bad:
        raise SystemExit(f"和產生結果不一致：{[str(b) for b in bad]}")


if __name__ == "__main__":
    main()
