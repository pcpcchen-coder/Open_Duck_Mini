"""履帶身體＋mock 感測器＋導航器的閉迴路，以及四種「導航設定」。全部是模擬。

導航設定（`VARIANTS`）：

- `biped_nav`：導航**完全不改**（雙足的步態反應表、指令 0.15／−0.15／±1.0、回充校正量 −29 mm、規劃半徑 0.18 m）。
- `tracks_table`：只把步態反應表換成履帶運動學（`track_gait_model`），指令改成前進 0.12、後退 −0.06、原地轉 0.79／0.39；
  回充校正量歸零（履帶直退沒有固定側滑）。規劃半徑不變。
- `tracks_footprint`：再加上外形：規劃半徑 0.23 m（機身原點到車尾角 0.226 m）、正前方停止區半寬 0.18 m（車寬一半 0.155 m）。
- `tracks_dock`：再收緊回充（`TRACKS_DOCK_OVERRIDES`）：轉身前的橫向容許量 20 → 6 mm；倒退時離觸點平面 0.25 m（雙足 0.10 m）
  以內就只維持航向、不再用斜退修橫向（扶手前緣在 0.136 m，車尾進扶手時要已經擺正）；斜退的航向上限 4° → 2.3°。

底盤設定檔（2026-12-12，`duck_nav/chassis.py`）：

- `chassis_biped`：`load_chassis("biped")`＋模擬的回充校正量，應該和 `biped_nav` 完全一樣。
- `chassis_tracks`：`load_chassis("tracks_legless")`，也就是 `tracks_dock` 再加上可設定的轉身後偏航容許量。

`make_track_loop(..., dock_arms=False)` 把地圖上的充電座扶手拿掉（只剩靠背與 V 形座），模擬「拆掉扶手」；`use_gyro=False` 模擬導航收不到陀螺儀（`gyro_z = None`）。2026-12-19 起履帶設定檔打開 `require_gyro`，`chassis_tracks` 在這個情況下會停車、任務失敗（使用者決定 IMU 讀不到要停車）；其他變體仍退回反應表推偏航，只留作對照。
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from duck_nav.chassis import load_chassis
from duck_nav.geometry import Pose2D
from duck_nav.mapfile import DuckMap, load_map
from duck_nav.mock_sensors import MockDockContact, MockTagCamera
from duck_nav.navigator import BASE_TO_CONTACT_M, NavConfig, Navigator
from duck_nav.planner import PlannerConfig
from duck_nav.testing import ClosedLoop

from .body import SlipConfig, TrackedBody, track_gait_model
from .params import NOUS, load_params

SYNTHETIC_HOME = NOUS / "robot/navigation/maps/synthetic_home.duckmap.json"
DOCK_TRIM_SIM = NOUS / "robot/navigation/duck_nav/data/dock_trim.sim.json"
#: `tracks_dock` 額外收緊的回充參數（當初車寬 309 mm、扶手每邊只剩 10.3 mm，雙足的容許量太鬆；2026-12-12 縮窄後每邊約 30 mm）。轉身後的偏航容許量 0.09 rad 寫死在
#: navigator.py 的 dock_settle2，不能從設定改，這裡沒有動它。
TRACKS_DOCK_OVERRIDES = {"dock_align_tol_m": 0.006, "dock_max_align_retries": 8, "dock_back_hold_m": 0.25, "dock_back_heading": 0.04}
VARIANTS = ("biped_nav", "tracks_table", "tracks_footprint", "tracks_dock")
CHASSIS_VARIANTS = ("chassis_biped", "chassis_tracks")
ARM_IDS = ("dock_arm_left", "dock_arm_right")


def synthetic_home(dock_arms: bool = True) -> DuckMap:
    m = load_map(SYNTHETIC_HOME)
    if not dock_arms:
        m = replace(m, structures=[s for s in m.structures if s.id not in ARM_IDS])
    return m


def nav_setup(variant: str, nav_yaw_eff: float = 1.0, nav_overrides: dict | None = None):
    """回傳 (NavConfig, GaitModel 或 None)。None 表示用導航預設的雙足反應表。"""
    p = load_params()
    if variant == "chassis_biped":
        trim = float(json.loads(Path(DOCK_TRIM_SIM).read_text(encoding="utf-8"))["dock_lateral_trim_m"])
        prof = load_chassis("biped")
        return prof.nav_config(dock_lateral_trim_m=trim), prof.gait()
    if variant == "chassis_tracks":
        prof = load_chassis("tracks_legless")
        g = prof.gait()
        if nav_yaw_eff != 1.0:  # 導航以為的 yaw_eff 不是設定檔的假設：重算反應表，指令照設定檔
            g2 = track_gait_model(p, yaw_eff=nav_yaw_eff, fwd=g.FWD_CMD, back=g.BACK_CMD, turn=g.TURN_CMD, turn_fine=g.TURN_CMD_FINE)
            g2.tau_s = g.tau_s
            g = g2
        return prof.nav_config(**(nav_overrides or {})), g
    if variant == "biped_nav":
        trim = float(json.loads(Path(DOCK_TRIM_SIM).read_text(encoding="utf-8"))["dock_lateral_trim_m"])
        return NavConfig(dock_lateral_trim_m=trim), None
    g = track_gait_model(p, yaw_eff=nav_yaw_eff)
    cfg = NavConfig(dock_lateral_trim_m=0.0)
    if variant == "tracks_table":
        return cfg, g
    if variant == "tracks_footprint":
        r = round(p.corner_radius_from_origin + 0.005, 2)
        cfg = replace(cfg, planner=PlannerConfig(robot_radius_m=r), stop_zone_half_w=round(p.half_width + 0.025, 2))
        return cfg, g
    if variant == "tracks_dock":
        r = round(p.corner_radius_from_origin + 0.005, 2)
        cfg = replace(cfg, planner=PlannerConfig(robot_radius_m=r), stop_zone_half_w=round(p.half_width + 0.025, 2), **TRACKS_DOCK_OVERRIDES)
        return cfg, g
    raise ValueError(f"沒有這種設定：{variant}")


def make_track_loop(variant: str = "tracks_footprint", seed: int = 0, slip: SlipConfig | None = None, duck_map: DuckMap | None = None, start: Pose2D | None = None, docked: bool = True, extra_boxes=(), nav_yaw_eff: float = 1.0, dock_arms: bool = True, nav_overrides: dict | None = None, use_gyro: bool = True) -> ClosedLoop:
    duck_map = duck_map or synthetic_home(dock_arms)
    cfg, gait = nav_setup(variant, nav_yaw_eff, nav_overrides)
    body = TrackedBody(duck_map, start, seed=seed, slip=slip)
    body.extra_boxes = [rect for _, rect, _ in extra_boxes]
    nav = Navigator(duck_map, config=cfg, gait=gait, mock=True, clock_ms=lambda: int(1_795_600_000_000 + body.t * 1000))
    cam = MockTagCamera(duck_map, seed=seed + 1)
    cam.extra_boxes = [(rect, h) for _, rect, h in extra_boxes]
    dock = MockDockContact(duck_map, BASE_TO_CONTACT_M) if duck_map.dock else None
    loop = ClosedLoop(nav, body, cam, dock, use_gyro=use_gyro)
    if docked:
        nav.set_docked()
    return loop
