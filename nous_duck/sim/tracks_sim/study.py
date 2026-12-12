"""履帶導航的模擬研究：運動特性、里程、回充幾何、來回任務、低電量門檻重算。全部是模擬與估計。

    cd nous_duck/sim
    .venv/bin/python -m tracks_sim.study --out ../docs/validation/data/tracks-nav-sim-2026-12-11.json

`yaw_eff`（滑移轉向的轉角效率）沒有量過，掃 1.0／0.8／0.65／0.5。其他滑移參數用 `SlipConfig` 的預設（也是假設）。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from pathlib import Path

import numpy as np

from duck_nav.gait import CONTROL_DT
from duck_nav.geometry import Pose2D, to_body, wrap
from duck_nav.types import NavOutput

from .body import SlipConfig, TrackedBody, _corners, _overlap
from .loop import VARIANTS, make_track_loop, synthetic_home
from .params import NOUS, load_params

YAW_EFFS = (1.0, 0.8, 0.65, 0.5)
PLACES = ["brother_room", "study_room", "brother_bedside", "living_room", "hallway"]
OPEN_FLOOR = Pose2D(2.0, 1.5, 0.0)  # 客廳中間（開環量測用；量測期間關掉碰撞）


# ---------------------------------------------------------------- 1. 開環運動特性

class _FreeBody(TrackedBody):
    """開環量測用：不檢查碰撞、不管充電座。"""

    def _blocked(self, pose):
        return False, False


def _drive(body: TrackedBody, vx: float, w: float, seconds: float, until=None) -> None:
    for _ in range(int(round(seconds / CONTROL_DT))):
        body.apply(NavOutput(vx=vx, yaw_rate=w, active=True))
        if until is not None and until(body):
            return


def motion_profile(yaw_eff: float, seed: int) -> dict:
    p = load_params()
    m = synthetic_home()
    slip = SlipConfig(yaw_eff=yaw_eff)
    # 直行：到 90% 的時間、穩態速度、停止距離與時間
    b = _FreeBody(m, OPEN_FLOOR, seed=seed, slip=slip)
    xs = []
    for _ in range(int(3.0 / CONTROL_DT)):
        x0 = b.pose.x
        b.apply(NavOutput(vx=0.12, active=True))
        xs.append((b.pose.x - x0) / CONTROL_DT)
    v_ss = float(np.mean(xs[-50:]))
    t90 = (next(i for i, v in enumerate(xs) if v >= 0.9 * v_ss) + 1) * CONTROL_DT
    lat_2m = None
    y0, x_start = b.pose.y, b.pose.x
    _drive(b, 0.12, 0.0, 30.0, until=lambda bb: bb.pose.x - x_start >= 2.0)
    lat_2m = b.pose.y - y0
    x_stop0, t_stop0 = b.pose.x, b.t
    _drive(b, 0.0, 0.0, 1.0, until=lambda bb: not bb.stepping)
    stop_d, stop_t = b.pose.x - x_stop0, b.t - t_stop0
    # 後退
    b = _FreeBody(m, OPEN_FLOOR, seed=seed, slip=slip)
    _drive(b, -0.06, 0.0, 2.0)
    x0, y0, t0 = b.pose.x, b.pose.y, b.t
    _drive(b, -0.06, 0.0, 30.0, until=lambda bb: x0 - bb.pose.x >= 1.0)
    back_v = (x0 - b.pose.x) / (b.t - t0)
    back_lat_per_m = (b.pose.y - y0) / max(x0 - b.pose.x, 1e-6)
    # 原地轉 90°、180°（以真實角度停指令，量時間、機身原點位移、停下後多轉多少）
    out = {}
    for deg in (90, 180):
        b = _FreeBody(m, OPEN_FLOOR, seed=seed, slip=slip)
        cmd = round(0.9 * p.max_pivot_yaw_cmd, 3)
        target = math.radians(deg)
        turned = [0.0]
        last = [b.pose.yaw]

        def reached(bb):
            turned[0] += abs(wrap(bb.pose.yaw - last[0]))
            last[0] = bb.pose.yaw
            return turned[0] >= target

        _drive(b, 0.0, cmd, 60.0, until=reached)
        t_turn = b.t
        _drive(b, 0.0, 0.0, 1.0, until=lambda bb: not bb.stepping)
        turned[0] += abs(wrap(b.pose.yaw - last[0]))
        out[deg] = {"t_s": round(t_turn, 2), "origin_shift_m": round(math.hypot(b.pose.x - OPEN_FLOOR.x, b.pose.y - OPEN_FLOOR.y), 4), "coast_deg": round(math.degrees(turned[0] - target), 2)}
    w_actual = yaw_eff  # 名目
    return {
        "yaw_eff": yaw_eff, "seed": seed,
        "fwd_cmd": 0.12, "fwd_speed_mps": round(v_ss, 4), "t90_s": round(t90, 2),
        "lateral_after_2m_m": round(lat_2m, 4),
        "stop_distance_m": round(stop_d, 4), "stop_time_s": round(stop_t, 2),
        "back_cmd": -0.06, "back_speed_mps": round(back_v, 4), "back_lateral_per_m": round(back_lat_per_m, 4),
        "pivot_cmd": round(0.9 * p.max_pivot_yaw_cmd, 3), "pivot_yaw_rate_nominal": round(w_actual * 0.9 * p.max_pivot_yaw_cmd, 3),
        "turn90": out[90], "turn180": out[180],
        "max_body_decel_mps2": round(b.max_body_decel, 3),
    }


# ---------------------------------------------------------------- 2. 里程（不看標籤）

def dead_reckoning(yaw_eff: float, seed: int) -> dict:
    """走 2 m → 原地左轉 90°（用陀螺儀判斷角度）→ 再走 2 m。比較兩種里程的終點誤差：

    - `encoder_gyro`：距離用編碼器（送給舵機的左右速度），轉角用陀螺儀（導航現在的作法）；
    - `encoder_only`：轉角也用左右差（duck_tracks.odom 沒有陀螺儀時的作法）。
    """
    p = load_params()
    m = synthetic_home()
    b = _FreeBody(m, OPEN_FLOOR, seed=seed, slip=SlipConfig(yaw_eff=yaw_eff))
    est = {"encoder_gyro": [OPEN_FLOOR.x, OPEN_FLOOR.y, OPEN_FLOOR.yaw], "encoder_only": [OPEN_FLOOR.x, OPEN_FLOOR.y, OPEN_FLOOR.yaw]}
    gyro_yaw = [0.0]

    def step(vx, w):
        b.apply(NavOutput(vx=vx, yaw_rate=w, active=True))
        v, _, wk = b.cmd
        gyro_yaw[0] += b.gyro_z * CONTROL_DT
        for k, e in est.items():
            dth = b.gyro_z * CONTROL_DT if k == "encoder_gyro" else wk * CONTROL_DT
            ym = e[2] + dth / 2
            # 編碼器的轉動是繞旋轉中心：原點側向速度 −w × icr_x（和反應表一樣）
            vy = -(dth / CONTROL_DT) * p.icr_x
            e[0] += (math.cos(ym) * v - math.sin(ym) * vy) * CONTROL_DT
            e[1] += (math.sin(ym) * v + math.cos(ym) * vy) * CONTROL_DT
            e[2] += dth

    x0 = b.pose.x
    while b.pose.x - x0 < 2.0 and b.t < 60:
        step(0.12, 0.0)
    for _ in range(25):
        step(0.0, 0.0)
    start = gyro_yaw[0]
    while gyro_yaw[0] - start < math.radians(90) - 0.02 and b.t < 120:
        step(0.0, 0.79)
    for _ in range(25):
        step(0.0, 0.0)
    y0 = b.pose.y
    t0 = b.t
    while b.t - t0 < 2.0 / 0.12 * 1.2 and math.hypot(b.pose.x - x0 - 2.0, b.pose.y - y0) < 2.0:
        step(0.12, 0.0)
    for _ in range(25):
        step(0.0, 0.0)
    tp = b.pose
    res = {"yaw_eff": yaw_eff, "seed": seed, "path_m": round(b.distance_m, 3)}
    for k, e in est.items():
        res[k] = {"end_error_m": round(math.hypot(e[0] - tp.x, e[1] - tp.y), 4), "yaw_error_deg": round(math.degrees(wrap(e[2] - tp.yaw)), 2)}
    return res


# ---------------------------------------------------------------- 3. 回充幾何（扶手）

def dock_arm_tolerance() -> dict:
    """完全倒進充電座時（觸點面貼停止面），車身外形不碰扶手所允許的最大橫向偏差（對每個偏航角）。

    只看幾何（parts.json 的外形、地圖的扶手位置）；扶手前端 R11 的圓角導引、履帶刮扶手時的行為都沒有算。
    """
    m = synthetic_home()
    p = load_params()
    d = m.dock.pose
    arms = [s.rect for s in m.structures if s.kind == "dock" and s.rect[3] - s.rect[1] < 0.05]
    rows = []
    for yaw_deg in (0.0, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0):
        e = math.radians(yaw_deg)
        best = None
        # 搜尋上限從側隙算、多留 10 mm，保證一定先搜到碰撞（2026-12-12 縮窄時改，寫法由 C 線提供）
        upper_mm = p.arm_side_gap_m * 1000 + 10.0
        for lat_mm in np.arange(0.0, upper_mm + 0.01, 0.1):
            ok_both = True
            for sgn in (1, -1):
                # 觸點面中心在充電座座標 (0, lat)；機身原點在觸點面前 0.162 m
                cy = sgn * lat_mm / 1000
                bx = 0.0 + BASE_TO_CONTACT * math.cos(e)
                by = cy + BASE_TO_CONTACT * math.sin(e)
                c, s_ = math.cos(d.yaw), math.sin(d.yaw)
                pose = Pose2D(d.x + c * bx - s_ * by, d.y + s_ * bx + c * by, wrap(d.yaw + e))
                if any(_overlap(_corners(pose, p), r) for r in arms):
                    ok_both = False
            if not ok_both:
                break
            best = round(float(lat_mm), 1)
        rows.append({"yaw_deg": yaw_deg, "max_lateral_mm_both_signs": best})
    return {
        "arm_inner_half_width_m": round(min(abs(to_body(d, 0, r[1])[1]) for r in arms), 4),
        "cart_half_width_m": p.half_width,
        "side_gap_mm_parts_json": round(p.arm_side_gap_m * 1000, 1),
        "v_cradle_capture_mm": 34.0,
        "rows": rows,
        "note": "偏航正負兩邊都要不碰；同一個偏航，橫向偏差往扶手那側時最先碰。只有幾何，沒有圓角導引、刮擦",
    }


BASE_TO_CONTACT = 0.162
#: 「扶手每邊間隙如果是多少」的假設推算值（mm）。10.3 是車寬 309 mm 時的現況（2026-12-11、12-12 的紀錄用這組）；
#: 2026-12-12 縮窄成 269 mm 後現況是 parts.json 的 dock.side_gap_to_arms_mm（30.3 mm），落在 20～34 之間。
GAP_WHATIF_MM = (10.3, 15.0, 20.0, 34.0)


def arm_clear(lat_mm: float, yaw_deg: float, side_gap_mm: float) -> bool:
    """以「車尾進扶手時」的橫向、偏航偏差直接倒到底（航向不變）時，扶手每邊間隙若是 `side_gap_mm` 會不會碰到。

    用來回答「扶手加寬（或做導角）到多少才夠」；現況看 parts.json 的 dock.side_gap_to_arms_mm（縮窄前 10.3 mm、2026-12-12 縮窄後 30.3 mm）。只有幾何。
    """
    p = load_params()
    e = math.radians(yaw_deg)
    cy = lat_mm / 1000
    # 充電座座標：觸點面中心 (0, cy)，機身原點在前方 0.162 m
    pose = Pose2D(BASE_TO_CONTACT * math.cos(e), cy + BASE_TO_CONTACT * math.sin(e), e)
    inner = p.half_width + side_gap_mm / 1000
    arms = [(0.0, inner, 0.136, inner + 0.016), (0.0, -inner - 0.016, 0.136, -inner)]
    return not any(_overlap(_corners(pose, p), r) for r in arms)


# ---------------------------------------------------------------- 4. 來回任務

#: 額外的組合：在 `tracks_dock` 上再假設「陀螺儀零偏靜止時校正過」（殘差 0.0002 rad/s，預設 0.002）或「導航知道真的 yaw_eff」。
EXTRA = {
    "tracks_dock+gyrocal": {"gyro_bias": 0.0002},
    "tracks_dock+yawcal": {"nav_cal": True},
}


def run_trip(args) -> dict:
    label, yaw_eff, seed, place, *rest = args
    variant, opts = label.split("+")[0], (rest[0] if rest else EXTRA.get(label, {}))
    slip = SlipConfig(yaw_eff=yaw_eff, **({"gyro_bias": opts["gyro_bias"]} if "gyro_bias" in opts else {}))
    loop = make_track_loop(variant, seed=seed, slip=slip, nav_yaw_eff=(yaw_eff if opts.get("nav_cal") else 1.0), dock_arms=opts.get("dock_arms", True), nav_overrides=opts.get("nav_overrides"), use_gyro=opts.get("use_gyro", True))
    b = loop.body
    res = {"variant": label, "yaw_eff": yaw_eff, "seed": seed, "place": place}
    loop.nav.go_to(place)
    n0 = len(loop.result.events)
    d0 = b.distance_m
    loop.run_until_idle(600)
    ev = loop.result.events[n0:]
    last = ev[-1] if ev else {"event": "timeout"}
    tp = b.true_pose
    pl = loop.nav.map.places[place]
    res["go_to"] = {"ok": last["event"] == "mission_done", "reason": last.get("reason"), "t_s": round(b.t, 1), "path_m": round(b.distance_m - d0, 3), "arrival_error_m": round(math.hypot(tp.x - pl.x, tp.y - pl.y), 3)}
    coll_go = (b.collisions - b.dock_hits, b.dock_hits)
    t1 = b.t
    loop.dock.reset()
    n_arm0 = len(b.arm_entries)
    res["return_home"] = None
    if res["go_to"]["ok"]:
        loop.nav.return_home()
        n0 = len(loop.result.events)
        n_tr0 = len(loop.result.trace)
        d1 = b.distance_m
        loop.run_until_idle(600)
        ev = loop.result.events[n0:]
        last = ev[-1] if ev else {"event": "timeout"}
        tr = loop.result.trace[n_tr0:]
        dock_t = sum(1 for r in tr if str(r["phase"]).startswith("dock")) * loop.record_every * CONTROL_DT
        travel_t = sum(1 for r in tr if not str(r["phase"]).startswith("dock")) * loop.record_every * CONTROL_DT
        gap, lat, yaw = loop.dock.gap_and_offsets(b.true_pose)
        data = last.get("data") or {}
        res["return_home"] = {
            "ok": last["event"] == "mission_done",
            "reason": last.get("reason"),
            "detail": data.get("detail"),
            "attempts": data.get("attempts"),
            "t_s": round(b.t - t1, 1),
            "travel_t_s": round(travel_t, 1),
            "dock_phase_t_s": round(dock_t, 1),
            "path_m": round(b.distance_m - d1, 3),
            "arm_entries": [{"lateral_mm": round(e["lateral_m"] * 1000, 1), "yaw_deg": round(math.degrees(e["yaw_rad"]), 2), "min_clear_mm": round(e["min_clear_m"] * 1000, 1), "arm_contact_steps": e["hits"]} for e in b.arm_entries[n_arm0:]],
            "v_entries": [{"lateral_mm": round(e["lateral_m"] * 1000, 1), "yaw_deg": round(math.degrees(e["yaw_rad"]), 2), "captured": bool(e["captured"])} for e in loop.dock.entries],
            "final_gap_mm": round(gap * 1000, 1),
            "charging_signal": "mock",
        }
    res["ok"] = bool(res["go_to"]["ok"] and res["return_home"] and res["return_home"]["ok"])
    res["collisions_go"] = {"walls": coll_go[0], "dock": coll_go[1]}
    res["collisions_total"] = {"walls": b.collisions - b.dock_hits, "dock": b.dock_hits}
    res["min_zone_distance_m"] = round(loop.result.min_zone_dist_m, 3)
    res["max_localization_error_m"] = round(loop.result.max_est_err_m, 3)
    res["pivot_fraction_of_moving_time"] = round(b.pivot_s / max(b.move_s, 1e-6), 3)
    res["max_body_decel_mps2"] = round(b.max_body_decel, 3)
    res["moving_s"] = round(b.move_s, 1)
    res["sim_time_s"] = round(b.t, 1)
    return res


def summarize_trips(trips: list[dict]) -> list[dict]:
    rows = []
    keys = sorted({(t["variant"], t["yaw_eff"]) for t in trips}, key=lambda k: (k[0], -k[1]))
    for v, ye in keys:
        ts = [t for t in trips if t["variant"] == v and t["yaw_eff"] == ye]
        rh = [t["return_home"] for t in ts if t["return_home"]]
        first_arm = [r["arm_entries"][0] for r in rh if r["arm_entries"]]
        lat = np.array([a["lateral_mm"] for a in first_arm]) if first_arm else np.array([np.nan])
        yw = np.array([a["yaw_deg"] for a in first_arm]) if first_arm else np.array([np.nan])
        go = [t["go_to"] for t in ts if t["go_to"]["ok"]]
        rows.append({
            "variant": v, "yaw_eff": ye, "trips": len(ts),
            "go_to_ok": sum(t["go_to"]["ok"] for t in ts),
            "return_home_ok": sum(bool(r["ok"]) for r in rh),
            "docked_first_attempt": sum(1 for r in rh if r["ok"] and r["attempts"] == 1),
            "fail_reasons": sorted({f"{t['go_to']['reason']}" if not t["go_to"]["ok"] else f"{t['return_home']['reason']}/{t['return_home']['detail']}" for t in ts if not t["ok"]}),
            "first_arm_entry": {
                "n": len(first_arm),
                "lateral_mm_mean": round(float(np.nanmean(lat)), 1), "lateral_mm_std": round(float(np.nanstd(lat)), 1), "lateral_mm_max_abs": round(float(np.nanmax(np.abs(lat))), 1),
                "yaw_deg_mean": round(float(np.nanmean(yw)), 2), "yaw_deg_max_abs": round(float(np.nanmax(np.abs(yw))), 2),
                "no_arm_contact": sum(1 for a in first_arm if a["arm_contact_steps"] == 0),
                "would_clear_if_side_gap_mm": {str(g): sum(1 for a in first_arm if arm_clear(a["lateral_mm"], a["yaw_deg"], g)) for g in GAP_WHATIF_MM},
            },
            "wall_collision_trips": sum(1 for t in ts if t["collisions_total"]["walls"] > 0),
            "dock_collision_trips": sum(1 for t in ts if t["collisions_total"]["dock"] > 0),
            "max_localization_error_m": max(t["max_localization_error_m"] for t in ts),
            "min_zone_distance_m": min(t["min_zone_distance_m"] for t in ts),
            "go_to_eff_speed_mps": round(sum(g["path_m"] for g in go) / max(sum(g["t_s"] for g in go), 1e-6), 4) if go else None,
            "return_travel_eff_speed_mps": round(sum(r["path_m"] for r in rh if r["ok"]) / max(sum(r["t_s"] for r in rh if r["ok"]), 1e-6), 4) if any(r["ok"] for r in rh) else None,
            "dock_phase_s_per_attempt_mean": round(float(np.mean([r["dock_phase_t_s"] / max(r["attempts"] or 1, 1) for r in rh if r["ok"]])), 1) if any(r["ok"] for r in rh) else None,
            "go_to_t_s_by_place": {pl: round(float(np.mean([t["go_to"]["t_s"] for t in ts if t["place"] == pl and t["go_to"]["ok"]])), 1) for pl in PLACES if any(t["place"] == pl and t["go_to"]["ok"] for t in ts)},
            "return_t_s_by_place": {pl: round(float(np.mean([t["return_home"]["t_s"] for t in ts if t["place"] == pl and t["return_home"] and t["return_home"]["ok"]])), 1) for pl in PLACES if any(t["place"] == pl and t["return_home"] and t["return_home"]["ok"] for t in ts)},
            "pivot_fraction_mean": round(float(np.mean([t["pivot_fraction_of_moving_time"] for t in ts])), 3),
            "max_body_decel_mps2": max(t["max_body_decel_mps2"] for t in ts),
        })
    return rows


# ---------------------------------------------------------------- 5. ADR-0012 的數字

def battery_recompute(eff_speed_mps: float, dock_try_s: float) -> dict:
    """用 tools/battery_budget.py 的同一套算式，把雙足的假設換成履帶的估計再算一次。耗電都沒量過。"""
    spec = importlib.util.spec_from_file_location("battery_budget", NOUS / "tools/battery_budget.py")
    bb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bb)
    base = {"P_WALK_W": bb.P_WALK_W, "P_STAND_W": bb.P_STAND_W, "V_EFF_MPS": bb.V_EFF_MPS, "DOCK_TRY_S": bb.DOCK_TRY_S, "USABLE_WH": bb.USABLE_WH}
    cases = {
        "biped_adr0012（現行假設）": {},
        "tracks_est（履帶估計，電池照舊 18.9 Wh）": {"P_WALK_W": 9.0, "P_STAND_W": 6.0, "V_EFF_MPS": eff_speed_mps, "DOCK_TRY_S": dock_try_s},
        "tracks_est_hi（履帶耗電取 J 線評估的 10.3 W）": {"P_WALK_W": 10.3, "P_STAND_W": 6.0, "V_EFF_MPS": eff_speed_mps, "DOCK_TRY_S": dock_try_s},
        "tracks_est_21700（再換成 21700 P50B 的 30.6 Wh）": {"P_WALK_W": 9.0, "P_STAND_W": 6.0, "V_EFF_MPS": eff_speed_mps, "DOCK_TRY_S": dock_try_s, "USABLE_WH": 30.6},
    }
    out = {}
    for name, ov in cases.items():
        for k, v in base.items():
            setattr(bb, k, v)
        for k, v in ov.items():
            setattr(bb, k, v)
        row = {"inputs": {k: round(getattr(bb, k), 3) for k in base}, "by_distance": []}
        for d in bb.DISTANCES_M:
            e_need = bb.e_need_wh(d)
            row["by_distance"].append({
                "d_m": d, "e_home_wh": round(bb.e_home_wh(d), 2), "e_need_wh": round(e_need, 2),
                "l2_remaining_pct_voltage_only": round(100 * bb.estimate_wh_at(d, 2.0, 0.20) / bb.USABLE_WH),
            })
        row["voltage_thresholds_v_unc20_20m"] = bb.voltage_mode_thresholds(0.20, 20.0)
        row["voltage_thresholds_v_unc10_20m"] = bb.voltage_mode_thresholds(0.10, 20.0)
        wh_l1 = bb.estimate_wh_at(20.0, 3.0, 0.20) - 0.20 * bb.USABLE_WH
        row["stand_minutes_l1_to_l2_20m"] = round(bb.stand_minutes(bb.threshold_wh(20.0, 3.0) - bb.threshold_wh(20.0, 2.0)), 1)
        row["stand_minutes_l2_to_l3_20m"] = round(bb.stand_minutes(bb.threshold_wh(20.0, 2.0) - bb.threshold_wh(20.0, 1.5)), 1)
        row["stand_minutes_l3_to_l4_20m"] = round(bb.stand_minutes(bb.threshold_wh(20.0, 1.5) - bb.threshold_wh(20.0, 1.2)), 1)
        del wh_l1
        out[name] = row
    for k, v in base.items():
        setattr(bb, k, v)
    return {
        "estimate": True,
        "note": "P_WALK（移動）9 W = 停著 6 W（J 線評估：Pi、感測器、頭）＋履帶約 3 W（滾動＋原地轉的估計）；都沒量過。V_EFF、DOCK_TRY_S 取自本模擬",
        "cases": out,
    }


# ---------------------------------------------------------------- main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tracks_sim.study", description=__doc__.split("\n")[0])
    ap.add_argument("--seeds", type=int, default=20)
    ap.add_argument("--seed0", type=int, default=300)
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    t0 = time.time()
    seeds = range(a.seed0, a.seed0 + a.seeds)
    with ProcessPoolExecutor(a.workers) as ex:
        prof = list(ex.map(_prof, [(ye, s) for ye in YAW_EFFS for s in seeds]))
        dr = list(ex.map(_dr, [(ye, s) for ye in YAW_EFFS for s in seeds]))
        jobs = [(v, ye, s, PLACES[i % len(PLACES)]) for v in (*VARIANTS, *EXTRA) for ye in YAW_EFFS for i, s in enumerate(seeds)]
        trips = list(ex.map(run_trip, jobs, chunksize=2))
    summ = summarize_trips(trips)
    ref = next(r for r in summ if r["variant"] == "tracks_dock" and r["yaw_eff"] == 0.65)
    batt = battery_recompute(ref["go_to_eff_speed_mps"], ref["dock_phase_s_per_attempt_mean"])
    batt["from_sim"] = {"variant": "tracks_dock", "yaw_eff": 0.65, "V_EFF_MPS": ref["go_to_eff_speed_mps"], "DOCK_TRY_S": ref["dock_phase_s_per_attempt_mean"]}
    out = {
        "simulated": True,
        "note": "平面運動學模擬（duck_tracks 的斜坡＋假設的滑移）＋合成的家＋mock 標籤觀測＋mock 充電訊號；不是實機結果。耗電是估計",
        "generated_by": "nous_duck/sim/tracks_sim/study.py",
        "params": load_params().to_dict(),
        "slip_defaults": asdict(SlipConfig()),
        "yaw_effs": YAW_EFFS,
        "seeds": [a.seed0, a.seed0 + a.seeds - 1],
        "motion_profile": prof,
        "dead_reckoning": dr,
        "dock_arm_tolerance": dock_arm_tolerance(),
        "trip_summary": summ,
        "battery_adr0012": batt,
        "trips": trips,
        "wall_time_s": round(time.time() - t0, 1),
    }
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, ensure_ascii=False, indent=None, separators=(",", ":")) + "\n", encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("trip_summary", "dock_arm_tolerance", "wall_time_s")}, ensure_ascii=False, indent=1))
    return 0


def _prof(a):
    return motion_profile(*a)


def _dr(a):
    return dead_reckoning(*a)


if __name__ == "__main__":
    sys.exit(main())
