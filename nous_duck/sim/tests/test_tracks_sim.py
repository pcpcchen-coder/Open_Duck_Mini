"""tracks_sim：拆腿版履帶的運動模型與導航閉迴路（模擬）。不需要 MuJoCo。"""

import json
import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import tracks_sim  # noqa: E402,F401  （把 robot/navigation、robot/tracks 加進 sys.path）
from duck_nav.geometry import Pose2D  # noqa: E402
from duck_nav.types import NavOutput  # noqa: E402
from duck_tracks.drive import DriveConfig  # noqa: E402

from tracks_sim.body import SlipConfig, TrackedBody, track_gait_model  # noqa: E402
from tracks_sim.loop import make_track_loop, nav_setup, synthetic_home  # noqa: E402
from tracks_sim.params import PARTS_JSON, load_params  # noqa: E402
from tracks_sim.study import arm_clear, dock_arm_tolerance  # noqa: E402

FREE = Pose2D(2.0, 1.5, 0.0)


class _Free(TrackedBody):
    def _blocked(self, pose):
        return False, False


def _run(b, vx, w, s):
    for _ in range(int(round(s / 0.02))):
        b.apply(NavOutput(vx=vx, yaw_rate=w, active=True))


def test_params_come_from_parts_json_and_duck_tracks():
    p = load_params()
    pj = json.loads(PARTS_JSON.read_text(encoding="utf-8"))
    assert p.track_width_m == pytest.approx(pj["layout"]["track_gauge_B_mm"] / 1000)
    assert p.track_width_m == pytest.approx(DriveConfig().track_width_m)
    assert p.sprocket_radius_m == pytest.approx(pj["layout"]["pitch_radius_mm"] / 1000, abs=1e-4)
    assert p.v_max == pytest.approx(DriveConfig().max_track_speed)
    assert 0.11 < p.v_max < 0.13
    assert p.total_kg == pj["legless"]["stability_estimate"]["total_kg"]
    # 觸點面和導航用的機身原點→觸點距離一致（履帶車照雙足的觸點位置設計）
    from duck_nav.navigator import BASE_TO_CONTACT_M

    assert -p.contact_face_x == pytest.approx(BASE_TO_CONTACT_M, abs=1e-3)


def test_params_mismatch_raises(tmp_path):
    pj = json.loads(PARTS_JSON.read_text(encoding="utf-8"))
    pj["layout"]["track_gauge_B_mm"] = 300.0
    f = tmp_path / "parts.json"
    f.write_text(json.dumps(pj), encoding="utf-8")
    with pytest.raises(ValueError):
        load_params(f)


def test_speed_cap_ramps_and_no_vy():
    b = _Free(synthetic_home(), FREE, slip=SlipConfig(long_slip=0.0, long_slip_sigma=0.0, lr_mismatch_sigma=0.0))
    for _ in range(100):
        b.apply(NavOutput(vx=0.30, vy=0.2, yaw_rate=0.0, active=True))
    p = load_params()
    assert b.cmd[0] == pytest.approx(p.v_max, rel=1e-3)
    assert b.cmd[1] == 0.0
    assert abs(b.pose.y - FREE.y) < 1e-6  # vy 被丟掉
    v0 = b.cmd[0]
    b.apply(NavOutput(active=True))
    assert v0 - b.cmd[0] == pytest.approx(p.decel * 0.02, rel=1e-3)  # 減速斜坡 1.0 m/s²


def test_pivot_rotates_about_com_and_yaw_eff_scales_rate():
    p = load_params()
    for ye in (1.0, 0.5):
        b = _Free(synthetic_home(), FREE, slip=SlipConfig(yaw_eff=ye, yaw_eff_sigma=0.0, yaw_jitter=0.0, lr_mismatch_sigma=0.0))
        _run(b, 0.0, 0.8, 3.0)
        w = b.gyro_z - b.slip.gyro_bias
        assert w == pytest.approx(ye * min(0.8, p.max_pivot_yaw_cmd), abs=0.05)
        # 機身原點到旋轉中心的距離不變（繞質心 x 畫圓）
        cx = b.pose.x + p.icr_x * math.cos(b.pose.yaw)
        cy = b.pose.y + p.icr_x * math.sin(b.pose.yaw)
        assert math.hypot(cx - (FREE.x + p.icr_x), cy - FREE.y) < 1e-3


def test_track_gait_model_shape_and_commands():
    p = load_params()
    g = track_gait_model(p, yaw_eff=0.7)
    vx, vy, w = g.response(g.FWD_CMD, 0.0)
    assert vx == pytest.approx(p.v_max, rel=1e-3) and vy == 0.0 and w == 0.0
    vx, vy, w = g.response(0.0, g.TURN_CMD)
    assert vx == pytest.approx(0.0, abs=1e-9)
    assert w == pytest.approx(0.7 * g.TURN_CMD, rel=0.02)
    assert vy == pytest.approx(-w * p.icr_x, rel=0.02)
    assert g.TURN_CMD <= p.max_pivot_yaw_cmd
    assert g.will_start(0.03, 0.0)  # 履帶沒有起步門檻


def test_dock_arm_tolerance_matches_parts_json_gap():
    t = dock_arm_tolerance()
    assert t["rows"][0]["yaw_deg"] == 0.0
    assert t["rows"][0]["max_lateral_mm_both_signs"] == pytest.approx(t["side_gap_mm_parts_json"], abs=0.15)
    lat = [r["max_lateral_mm_both_signs"] for r in t["rows"]]
    assert lat == sorted(lat, reverse=True)
    assert arm_clear(10.0, 0.0, 10.3) and not arm_clear(11.0, 0.0, 10.3)
    assert arm_clear(30.0, 0.0, 34.0)


def test_footprint_blocks_on_walls():
    m = synthetic_home()
    b = TrackedBody(m, Pose2D(1.0, 0.6, -math.pi / 2), seed=0)
    _run(b, 0.12, 0.0, 10.0)
    p = load_params()
    assert b.collisions > 0
    assert b.pose.y >= p.front_x - 0.01  # 車頭停在牆（y = 0）前


def test_biped_nav_uses_default_gait_table():
    cfg, g = nav_setup("biped_nav")
    assert g is None and cfg.dock_lateral_trim_m != 0.0
    cfg, g = nav_setup("tracks_dock")
    assert cfg.planner.robot_radius_m >= load_params().corner_radius_from_origin
    assert cfg.dock_back_hold_m > 0.136  # 車尾進扶手前就要擺正


def test_round_trip_tracks_dock_living_room():
    loop = make_track_loop("tracks_dock", seed=3, slip=SlipConfig(yaw_eff=0.8))
    loop.nav.go_to("living_room")
    loop.run_until_idle(300)
    assert loop.result.last("mission_done") is not None
    loop.dock.reset()
    loop.nav.return_home()
    n0 = len(loop.result.events)
    loop.run_until_idle(400)
    names = [e["event"] for e in loop.result.events[n0:]]
    assert "charging_started" in names
    assert loop.body.collisions - loop.body.dock_hits == 0
    assert loop.body.max_body_decel <= load_params().decel + 1e-6
    # 整趟沒有送出 vy
    assert loop.body.cmd[1] == 0.0


# ---------------------------------------------------------------- 底盤設定檔（2026-12-12）

def test_committed_tracks_profile_matches_generator():
    from tracks_sim.profile import PROFILE_PATH, TABLE_PATH, build_profile, build_table, dump

    assert PROFILE_PATH.read_text(encoding="utf-8") == dump(build_profile()), "重跑 python -m tracks_sim.profile"
    assert TABLE_PATH.read_text(encoding="utf-8") == dump(build_table()), "重跑 python -m tracks_sim.profile"


def _trip(variant, seed=301, place="living_room", **kw):
    from tracks_sim.study import run_trip

    return run_trip((variant, 0.8, seed, place, kw))


def _strip(t):
    return {k: v for k, v in t.items() if k != "variant"}


def test_chassis_biped_reproduces_biped_nav():
    assert _strip(_trip("chassis_biped")) == _strip(_trip("biped_nav"))


@pytest.mark.parametrize("seed", [300, 301, 305])
def test_chassis_tracks_reproduces_tracks_dock(seed):
    """設定檔 = tracks_dock 的設定（反應表四捨五入到 1e-6，閉迴路仍逐步一致）。"""
    a = _trip("chassis_tracks", seed=seed)
    assert _strip(a) == _strip(_trip("tracks_dock", seed=seed))


def test_no_arms_map_drops_only_the_arms():
    with_arms, without = synthetic_home(True), synthetic_home(False)
    ids = {s.id for s in with_arms.structures} - {s.id for s in without.structures}
    assert ids == {"dock_arm_left", "dock_arm_right"}
    t = _trip("chassis_tracks", dock_arms=False)
    assert t["ok"] and t["return_home"]["arm_entries"] == []
