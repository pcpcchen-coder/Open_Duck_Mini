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
from duck_tracks.heading import MEASURED_YAW_EFF, achievable_yaw_rate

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
#: go_to 終點轉向（ADR-0028 §2.10）：容差 final_yaw_fix_tol 0.0087 rad（0.5°；舊流程用的 final_yaw_tol 不動，回充與等門站位照舊 0.20），停下 1 s 再量，最多細轉補 3 次。
#: 2026-12-20 使用者決定「不要有度差（0度）才算到位，補三次」；完全 0° 做不到（會一直來回補），
#: 用 A 線建議的硬體做得到的最小值 0.5°（duckd drive-turn 實機停在差 0.53°、陀螺儀解析度約 0.06°）。待實機驗證。
FINAL_YAW_NAV = {"final_yaw_fix_tol": 0.0087, "final_yaw_fixes": 3, "final_yaw_settle_s": 1.0}
#: 倒退進座的速度（m/s）：比上限慢，留時間修航向。
BACK_CMD = -0.06
#: 導航下的指令以這個速度為頂（m/s）。2026-12-19 使用者決定最高速「維持 0.11」（不降到 A 線建議的 0.09）；
#: 「導航以 0.11 為頂、本機硬上限維持 3400 steps/s（0.1195 m/s）」是整合線的判斷，不是使用者另外的決定。
NAV_V_CAP = 0.11
#: 前進時留給轉向、不必讓路的車身轉速（rad/s）：fwd ＝ 本機速度上限 − 這個轉速 ÷ 有效比例 × B/2，再不超過 NAV_V_CAP。
#: 0.10 rad/s 約 5.7°/s，夠行進中的小修正；大修正時 vx 照「轉速優先、vx 讓路」自動縮（ADR-0027 §2.4 C）。
STEER_RESERVE_YAW = 0.10
#: 外形外接半徑、車寬一半再留的邊（m）。
RADIUS_MARGIN_M, STOP_ZONE_MARGIN_M = 0.005, 0.025


def _r(x: float, n: int = 6) -> float:
    return round(float(x), n)


def build_table() -> dict:
    p = load_params()
    g = track_gait_model(p, yaw_eff=1.0, rate_loop=True)
    cells = [
        [{"vx": _r(g.vx[i, j]), "vy": _r(g.vy[i, j]), "yaw_rate": _r(g.w[i, j]), "started": _r(g.started[i, j])} for j in range(len(g.cmd_w))]
        for i in range(len(g.cmd_vx))
    ]
    return {
        "simulated": True,
        "source": f"nous_duck/sim/tracks_sim/profile.py：差速履帶運動學（parts.json＋duck_tracks.DriveConfig）加鴨子本機的轉速內迴路（ADR-0027 §2.4）：實際轉速＝指令夾到 {_r(_yaw_cap(p), 4)} rad/s（有效比例 {MEASURED_YAW_EFF} × 速度上限 {p.v_max:.4f} m/s 的運動學上限），vx 照「轉速優先、vx 讓路」；導航這邊 yaw_eff = 1.0（打滑在本機補掉，不再乘）、縱向打滑 0。是推算，不是實機量測的反應表",
        "cmd_vx": [_r(v) for v in g.cmd_vx],
        "cmd_yaw_rate": [_r(v) for v in g.cmd_w],
        "cells": cells,
        "notes": "格式同 gait_response.sim.json：cells[i][j] 對應 cmd_vx[i]、cmd_yaw_rate[j]。履帶任何指令都會動，started 全 1；vy 是原地轉時軀幹原點的側向速度（−yaw_rate × 旋轉中心 x），不是側移。表內的夾限用本機硬上限 0.1195 m/s（車真的在那裡被夾）；導航會下的指令另外以 0.11 m/s 為頂（設定檔的 commands）。讓路時 vx 用有效比例 0.61 推運動學轉速；實際有效比例不同時（地面、轉速），讓路量跟著不同",
    }


def _yaw_cap(p) -> float:
    """鴨子本機做得到的最大車身轉速（本機硬上限 v_max 時；`track_core.yaw_max_body` 同一個算法）。"""
    return min(achievable_yaw_rate(p.v_max, p.track_width_m), p.max_pivot_yaw_cmd)


def nav_commands(p) -> dict:
    """導航下的指令：以 NAV_V_CAP 為頂。原地轉＝有效比例 × 2 × NAV_V_CAP ÷ B（約 0.57）與它的一半；
    前進留 STEER_RESERVE_YAW 的轉向餘量。"""
    turn_cap = achievable_yaw_rate(NAV_V_CAP, p.track_width_m)
    fwd = min(NAV_V_CAP, p.v_max - STEER_RESERVE_YAW / MEASURED_YAW_EFF * p.track_width_m / 2)
    return {"fwd": round(fwd, 3), "back": BACK_CMD, "turn": round(turn_cap - 0.0005, 3), "turn_fine": round(turn_cap / 2, 3)}


def build_profile() -> dict:
    p = load_params()
    cmds = nav_commands(p)
    return {
        "name": "tracks_legless",
        "kind": "tracks",
        "simulated": True,
        "gait_table": TABLE_NAME,
        "commands": cmds,
        "tau_s": _r(max(0.05, p.v_max / p.accel / 2)),
        "nav": {
            "dock_lateral_trim_m": 0.0,
            "stop_zone_half_w": round(p.half_width + STOP_ZONE_MARGIN_M, 2),
            **DOCK_NAV,
            "dock_turn_yaw_tol": DOCK_TURN_YAW_TOL,
            **FINAL_YAW_NAV,
            "require_gyro": True,
        },
        "planner": {"robot_radius_m": round(p.corner_radius_from_origin + RADIUS_MARGIN_M, 2)},
        "localizer": {},
        "assumptions": {
            "yaw_eff": 1.0,
            "yaw_eff_note": "導航反應表的轉角效率維持 1.0：鴨子本機的轉速內迴路用陀螺儀把實際轉速追到指令，打滑只在本機補一次（ADR-0027 §2.4 B），導航不要再乘 0.61",
            "rate_loop_eff": MEASURED_YAW_EFF,
            "rate_loop_eff_note": "實機 2026-12-19 木地板、0.5 rad/s 原地轉量的有效比例（開迴路一次、閉迴路左右各一次，約 0.61；duck_tracks.heading.MEASURED_YAW_EFF）。只用來算做得到的最大轉速與讓路，不拿來補償。其他地面、轉速、弧線沒量",
            "yaw_cap_body": _r(_yaw_cap(p), 4),
            "yaw_cap_note": f"本機做得到的最大車身轉速＝{MEASURED_YAW_EFF} × 2 × {p.v_max:.4f} ÷ B（本機硬上限 3400 steps/s；duckd 的 drive-status 回報 yaw_max_body，A 線實機回報 0.622）。反應表夾在這裡",
            "nav_v_cap": NAV_V_CAP,
            "nav_v_cap_note": "導航指令的速度頂：2026-12-19 使用者決定最高速維持 0.11 m/s；導航以 0.11 為頂、本機硬上限維持 0.1195 是整合線的判斷。turn＝0.61 × 2 × 0.11 ÷ B，turn_fine 是一半；fwd 從本機硬上限扣掉 0.10 rad/s 的轉向餘量",
            "gyro_z_from_duckd": False,
            "gyro_note": "duckd 已常駐持有 BNO055（A2a，#245），但給導航的 gyro_z 還沒進 duck-link（要改 schema 升版，C 線與 A 線一起定）。導航設 require_gyro：讀不到陀螺儀超過 0.3 s 就停、超過 3 s 任務失敗（reason lost、data.cause imu_unavailable），是本機 0.3 s 停車之外的第二層",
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
            "指令（2026-12-19 起）：以 0.11 m/s 為頂。原地轉 = 0.61 × 2 × 0.11 ÷ B ≈ 0.57 rad/s 與一半；前進從本機上限扣轉向餘量（約 0.10 m/s）；後退放慢。之前是原地轉 0.918／0.459、前進 0.1195（沒有內迴路的模型）",
            "反應表的夾限用本機硬上限 0.1195 m/s（車真的在那裡被夾，轉速上限約 0.62 rad/s）；導航下的指令另外以 0.11 為頂。兩個數字的來源見 assumptions",
            "2026-12-19 改成內迴路模型後，回座與往返的模擬還沒重跑（要先報量、經使用者同意）；之前的模擬結論是用沒有內迴路的模型跑的",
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
