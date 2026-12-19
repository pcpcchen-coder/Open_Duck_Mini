"""底盤設定檔（duck_nav/chassis.py）。驗證層級：單元測試。"""

import json
from dataclasses import asdict

import numpy as np
import pytest

from duck_nav.chassis import CHASSIS_DIR, CHASSIS_NAMES, ChassisProfile, load_chassis, make_navigator
from duck_nav.gait import GaitModel
from duck_nav.navigator import NavConfig


def test_biped_profile_is_exactly_the_old_defaults():
    prof = load_chassis("biped")
    assert prof.kind == "biped" and prof.simulated
    assert asdict(prof.nav_config()) == asdict(NavConfig())
    g, g0 = prof.gait(), GaitModel.load()
    for a in ("cmd_vx", "cmd_w", "vx", "vy", "w", "started"):
        assert np.array_equal(getattr(g, a), getattr(g0, a))
    assert (g.FWD_CMD, g.BACK_CMD, g.TURN_CMD, g.TURN_CMD_FINE, g.tau_s) == (GaitModel.FWD_CMD, GaitModel.BACK_CMD, GaitModel.TURN_CMD, GaitModel.TURN_CMD_FINE, g0.tau_s)


def test_turn_yaw_tol_default_keeps_old_hardcoded_value():
    assert NavConfig().dock_turn_yaw_tol == 0.09


def test_tracks_profile_loads_and_is_marked_simulated_with_assumptions():
    prof = load_chassis("tracks_legless")
    assert prof.kind == "tracks" and prof.simulated
    g = prof.gait()
    assert g.simulated and np.all(g.started == 1.0)
    # 任何指令都會動（沒有起步門檻）；不用側移
    assert g.response(0.05, 0.0)[0] == pytest.approx(0.05, rel=1e-3)
    assert g.response(g.FWD_CMD, 0.0)[1] == pytest.approx(0.0, abs=1e-9)
    # 原地轉的指令不超過運動學上限：反應表在這個指令下沒有被夾限（實際轉速＝指令）
    assert g.response(0.0, g.TURN_CMD)[2] == pytest.approx(g.TURN_CMD, rel=1e-3)
    assert 0 < g.TURN_CMD_FINE < g.TURN_CMD
    assert g.BACK_CMD < 0 < g.FWD_CMD <= 0.11
    cfg = prof.nav_config()
    assert cfg.planner.robot_radius_m > NavConfig().planner.robot_radius_m
    assert cfg.dock_lateral_trim_m == 0.0 and cfg.dock_align_tol_m < NavConfig().dock_align_tol_m
    # 還沒量的東西要寫在 assumptions，不能裝成已知
    a = prof.assumptions
    assert a["gyro_z_from_duckd"] is False and a["odom_yaw_reliable"] is False
    # 2026-12-19：反應表維持 yaw_eff 1.0（本機內迴路補打滑）；0.61 只用來算上限，寫明來源
    assert a["yaw_eff"] == 1.0 and a["rate_loop_eff"] == 0.61 and "2026-12-19" in a["rate_loop_eff_note"]
    # 導航下的指令以 0.11 為頂；反應表夾在本機做得到的上限（約 0.62）
    assert g.FWD_CMD <= a["nav_v_cap"] == 0.11
    assert g.TURN_CMD <= 0.61 * 2 * 0.11 / 0.2344 + 1e-9
    assert g.response(0.0, 1.0)[2] == pytest.approx(a["yaw_cap_body"], abs=1e-4) and 0.6 < a["yaw_cap_body"] < 0.63
    assert cfg.require_gyro and not NavConfig().require_gyro


def test_nav_config_overrides_win_over_profile():
    prof = load_chassis("tracks_legless")
    assert prof.nav_config(dock_turn_yaw_tol=0.05).dock_turn_yaw_tol == 0.05


def test_all_profile_files_are_listed_and_load():
    files = sorted(p.stem for p in CHASSIS_DIR.glob("*.json"))
    assert files == sorted(CHASSIS_NAMES)
    for n in CHASSIS_NAMES:
        assert load_chassis(n).name == n


def test_unknown_name_and_bad_fields_are_rejected(tmp_path):
    with pytest.raises(ValueError):
        load_chassis("hovercraft")
    d = json.loads((CHASSIS_DIR / "biped.json").read_text(encoding="utf-8"))
    for bad in ({"nav": {"no_such_field": 1}}, {"planner": {"x": 1}}, {"commands": {"sideways": 0.1}}, {"nav": {"planner": {}}}, {"surprise": 1}):
        p = tmp_path / "bad.json"
        p.write_text(json.dumps({**d, **bad}), encoding="utf-8")
        with pytest.raises(ValueError):
            ChassisProfile.from_file(p)


def test_make_navigator_uses_profile(home):
    nav = make_navigator(home, "tracks_legless", mock=True)
    assert nav.gait.FWD_CMD == load_chassis("tracks_legless").commands["fwd"]
    assert nav.cfg.planner.robot_radius_m == load_chassis("tracks_legless").planner["robot_radius_m"]
