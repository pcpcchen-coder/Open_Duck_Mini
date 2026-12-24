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
        b = _Free(synthetic_home(), FREE, slip=SlipConfig(yaw_eff=ye, yaw_eff_sigma=0.0, yaw_jitter=0.0, lr_mismatch_sigma=0.0, rate_loop=False))
        _run(b, 0.0, 0.8, 3.0)
        w = b.gyro_z - b.slip.gyro_bias
        assert w == pytest.approx(ye * min(0.8, p.max_pivot_yaw_cmd), abs=0.05)
        # 機身原點到旋轉中心的距離不變（繞質心 x 畫圓）
        cx = b.pose.x + p.icr_x * math.cos(b.pose.yaw)
        cy = b.pose.y + p.icr_x * math.sin(b.pose.yaw)
        assert math.hypot(cx - (FREE.x + p.icr_x), cy - FREE.y) < 1e-3


def _yaw_rate_over(b, vx, w, s):
    """跑 s 秒，回傳這段時間的平均真實轉速（由姿態算，不含陀螺儀雜訊）。"""
    y0, n = b.pose.yaw, int(round(s / 0.02))
    acc = 0.0
    for _ in range(n):
        prev = b.pose.yaw
        b.apply(NavOutput(vx=vx, yaw_rate=w, active=True))
        acc += math.remainder(b.pose.yaw - prev, 2 * math.pi)
    return acc / s


@pytest.mark.parametrize("ye", [1.0, 0.65, 0.61, 0.5])
def test_rate_loop_tracks_body_command_up_to_achievable(ye):
    """內迴路（ADR-0027 §2.4）：實際轉速追到車身指令，夾在做得到的上限；有效比例比 0.61 低時追不到上限。"""
    p = load_params()
    cap = 0.61 * p.max_pivot_yaw_cmd
    for cmd in (0.3, 0.572, 0.8):
        b = _Free(synthetic_home(), FREE, slip=SlipConfig(yaw_eff=ye, yaw_eff_sigma=0.0, yaw_jitter=0.0, lr_mismatch_sigma=0.0))
        _run(b, 0.0, cmd, 5.0)  # 先追上（有效比例 0.61、指令 0.572 時 J 線的 PI 約 4 s 才收斂到 1 % 內）
        w = _yaw_rate_over(b, 0.0, cmd, 2.0)
        want = min(cmd, cap, ye * p.max_pivot_yaw_cmd)
        assert w == pytest.approx(want, abs=0.015), (ye, cmd)
        # applied_cmd 是車身指令（夾限後），不是鏈輪換回的運動學轉速
        assert b.cmd[2] == pytest.approx(min(cmd, cap), abs=1e-6)


def test_rate_loop_yields_vx_and_reports_it():
    """邊走邊轉：轉速優先、vx 讓路；回報讓路後的 vx。"""
    p = load_params()
    b = _Free(synthetic_home(), FREE, slip=SlipConfig(yaw_eff=0.61, yaw_eff_sigma=0.0, yaw_jitter=0.0, lr_mismatch_sigma=0.0, long_slip=0.0, long_slip_sigma=0.0))
    _run(b, 0.10, 0.3, 3.0)
    w = _yaw_rate_over(b, 0.10, 0.3, 1.0)
    assert w == pytest.approx(0.3, abs=0.015)
    kin = b.rate_out.kin_rate
    assert b.cmd[0] == pytest.approx(p.v_max - abs(kin) * p.track_width_m / 2, abs=2e-3)
    assert b.cmd[0] < 0.10 and b.vx_yielded_s > 0
    # 小修正不讓路
    b2 = _Free(synthetic_home(), FREE, slip=SlipConfig(yaw_eff=0.61, yaw_eff_sigma=0.0, yaw_jitter=0.0, lr_mismatch_sigma=0.0))
    _run(b2, 0.10, 0.05, 3.0)
    assert b2.cmd[0] == pytest.approx(0.10, abs=1e-6) and b2.vx_yielded_s == 0.0


def test_track_gait_model_rate_loop_clamps_and_yields():
    p = load_params()
    g = track_gait_model(p)
    cap = 0.61 * p.max_pivot_yaw_cmd
    assert g.response(0.0, 0.4)[2] == pytest.approx(0.4, abs=1e-6)  # 指令＝實際（打滑在本機補）
    assert g.response(0.0, 1.0)[2] == pytest.approx(cap, abs=1e-4)
    vx, _, w = g.response(0.10, 0.3)
    assert w == pytest.approx(0.3, abs=1e-6)
    assert vx == pytest.approx(p.v_max - 0.3 / 0.61 * p.track_width_m / 2, abs=1e-4)
    assert g.response(0.10, 0.05)[0] == pytest.approx(0.10, abs=1e-6)


def test_track_gait_model_shape_and_commands():
    p = load_params()
    g = track_gait_model(p, yaw_eff=0.7, rate_loop=False)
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
    assert "docked" in names and "charging_started" not in names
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


def test_chassis_tracks_is_tracks_dock_plus_nav_commands_and_require_gyro():
    """設定檔 = tracks_dock 的設定，只差 2026-12-19 的導航指令（以 0.11 為頂）、require_gyro，
    與 2026-12-20 的 go_to 終點轉向（FINAL_YAW_NAV，ADR-0028 §2.10；只用在 go_to，return_home 的終點轉向照舊行為，不影響這裡的回充模擬）。
    （2026-12-19 以前這裡逐步比對整趟閉迴路；指令改了之後兩者本來就不同。）"""
    from dataclasses import asdict

    import numpy as np
    from tracks_sim.profile import FINAL_YAW_NAV, nav_commands

    cfg_p, g_p = nav_setup("chassis_tracks")
    cfg_d, g_d = nav_setup("tracks_dock")
    a, b = asdict(cfg_p), asdict(cfg_d)
    assert a.pop("require_gyro") is True and b.pop("require_gyro") is False
    for k, v in FINAL_YAW_NAV.items():
        assert a.pop(k) == v
        b.pop(k)
    assert a == b
    for k in ("cmd_vx", "cmd_w", "vx", "vy", "w"):
        assert np.allclose(getattr(g_p, k), getattr(g_d, k), atol=1e-6), k
    p = load_params()
    c = nav_commands(p)
    assert (g_p.FWD_CMD, g_p.BACK_CMD, g_p.TURN_CMD, g_p.TURN_CMD_FINE) == (c["fwd"], c["back"], c["turn"], c["turn_fine"])
    turn_cap = 0.61 * 2 * 0.11 / p.track_width_m
    assert g_p.TURN_CMD <= turn_cap < g_p.TURN_CMD + 0.001 and g_p.TURN_CMD_FINE == pytest.approx(turn_cap / 2, abs=5e-4)
    assert g_p.FWD_CMD <= 0.11
    # 前進留的轉向餘量：0.10 rad/s 以內的修正不讓路
    assert g_p.response(g_p.FWD_CMD, 0.10)[0] == pytest.approx(g_p.FWD_CMD, abs=2e-4)


@pytest.mark.parametrize("seed", [300, 301, 305])
def test_chassis_tracks_round_trip_with_rate_loop(seed):
    """內迴路模型＋新指令下，往返一趟能回座（單趟閉迴路，不是統計結論）。"""
    t = _trip("chassis_tracks", seed=seed)
    assert t["ok"] and t["return_home"]["ok"]


def test_chassis_tracks_without_gyro_fails_as_imu_unavailable():
    """require_gyro：導航收不到陀螺儀時不退回反應表推偏航，停車後任務失敗。"""
    t = _trip("chassis_tracks", use_gyro=False)
    assert not t["ok"] and not t["go_to"]["ok"] and t["go_to"]["reason"] == "lost"
    assert t["go_to"]["t_s"] < 4.0 and t["go_to"]["path_m"] < 0.05  # 0.3 s 就停、3 s 失敗，沒走出去


def test_no_arms_map_drops_only_the_arms():
    with_arms, without = synthetic_home(True), synthetic_home(False)
    ids = {s.id for s in with_arms.structures} - {s.id for s in without.structures}
    assert ids == {"dock_arm_left", "dock_arm_right"}
    t = _trip("chassis_tracks", dock_arms=False)
    assert t["ok"] and t["return_home"]["arm_entries"] == []


# ---------------------------------------------------------------- 標籤定位（ADR-0037；mock 標籤）
def test_three_tags_make_the_room_round_trip_possible_and_low_tags_do_not():
    from tracks_sim.tag_study import ARRIVED_M, round_trip

    r = round_trip({"layout": "end2_door1", "goal": "room", "seed": 1000})
    assert r["out"]["ok"] and r["back"]["ok"]
    assert max(r["out"]["err_m"], r["back"]["err_m"]) < ARRIVED_M and r["out"]["hits"] + r["back"]["hits"] == 0
    assert r["moved_head_up_s"] == 0 and r["tags_seen_moving"] == 0
    low = round_trip({"layout": "end2_door1", "goal": "room", "seed": 1000, "z": 0.35})
    assert low["out"]["stops"] == 0 and low["back"]["cause"] == "dead_reckoning_limit"


def test_errand_trip_from_dock_and_back():
    """叫人起床的來回（ADR-0035 批 5）：近的地點走得完，結果代碼與真實位置一致；關著的門停在門外、不碰。平面模擬＋mock。"""
    from tracks_sim import errand_study as S

    r = S.trip({"layout": "none", "goal": "near", "seed": 0})
    assert r["go"]["code"] == "arrived" and r["go"]["real"] and r["back"]["code"] == "docked" and r["back"]["real"]
    assert S.why_not_docked(r["back"]) is None and S.summary([r])["whole_ok"] == 1
    lp = S.ErrandLoop("none", 0, door_closed=True)
    g = lp.leg("go", S.GOALS["room"])
    assert (g["code"], g["call"], g["hits"]) == ("door_closed", "at_door", 0) and g["true_xy"][1] < 3.7


# ---- 倒退前的座前對位（`dockalign`，預設關）：從座前 1.3 m 開始回充，平面模擬＋mock 標籤
def _watch_phases() -> list[str]:
    """記下導航走過的階段（由呼叫的測試先用 `phase_log` 裝好）。"""
    PHASES.clear()
    return PHASES


PHASES: list[str] = []


@pytest.fixture
def phase_log(monkeypatch):
    from duck_nav.navigator import Navigator
    orig = Navigator._set_phase
    monkeypatch.setattr(Navigator, "_set_phase", lambda self, p: (PHASES.append(p), orig(self, p))[1])
    return PHASES


def _return_from_front(seed=325, blind=False, stuck=False, **nav):
    from duck_nav import tapgo as T
    from duck_nav.dockalign import AlignConfig
    from tracks_sim.errand_study import ErrandLoop
    lp = ErrandLoop("dock2", seed, nav={"odom_turn_shift": True, "align": AlignConfig(**nav)})
    lp.body.pose, at = Pose2D(1.6, 1.55, 3.1), Pose2D(1.6, 1.5, math.pi)
    lp.start = T.PoseState(at, 0.05, 0.05, "mission_end")
    if blind:
        lp.tagcam.observe = lambda *a: []
    sent, apply = [], lp.body.apply

    def send(out):
        sent.append(out.vx)
        if stuck and phases[-1:] == ["dock_turn_out"]:
            out.yaw_rate *= 0.3  # 轉得太慢，30 秒轉不完（mock）；完全不動由既有的 gait_did_not_start 停車
        apply(out)
    lp.body.apply = send
    phases = _watch_phases()
    return lp.leg("return", None), sent


def test_dock_align_then_back_in():
    r, sent = _return_from_front()
    assert r["code"] == "docked" and r["real"] and r["attempts"] == 1
    assert [q["at"] for q in r["looks"]][:2] == ["far", "near"] and r["looks"][-1]["result"] == "ok"
    assert min(sent) < 0 and r["look_s"] < 120


def test_dock_align_never_backs_up_without_seeing_the_tags():
    """看不到標籤：不退回只靠里程倒退，也不倒車離開；停在座前回報。"""
    r, sent = _return_from_front(blind=True)
    assert r["code"] == "return_failed" and r["cause"] == "dock_align" and r["attempts"] == 0
    assert min(sent) >= 0.0


def test_dock_align_gives_up_when_the_look_time_runs_out():
    r, sent = _return_from_front(look_budget_s=10.0)
    assert r["code"] == "return_failed" and r["cause"] == "dock_align" and r["attempts"] == 0
    assert r["look_s"] <= 10.0 and min(sent) >= 0.0


def test_dock_align_retries_at_most_twice_then_stops(phase_log):
    """近點永遠嫌偏：轉身開出去重來 2 次，第 3 次還是不行就停，從頭到尾沒有倒退。"""
    r, sent = _return_from_front(max_lateral_m=0.0)
    near = [q["result"] for q in r["looks"] if q["at"] == "near"]
    assert near == ["lateral"] * 3 and phase_log.count("dock_turn_out") == 2
    assert r["code"] == "return_failed" and r["cause"] == "dock_align" and r["attempts"] == 0 and min(sent) >= 0.0


def test_dock_align_turn_out_timeout_fails_without_backing_up(phase_log):
    """轉身轉不出來：直接失敗、停在原地，不換到會倒車離開的階段。"""
    r, sent = _return_from_front(stuck=True, max_lateral_m=0.0)
    assert phase_log[-1] == "dock_turn_out" and "dock_retreat" not in phase_log
    assert r["code"] == "return_failed" and (r["cause"], r["detail"]) == ("dock_align", "turn_out_timeout") and min(sent) >= 0.0


@pytest.mark.parametrize("layout,seed,want", [  # 數值是 v2（817fa533，加座前對位之前）跑出來的：時間、真實位置、前進指令與轉向指令的總和
    ("tags3", 325, (393.56, 0.25493, 1.49091, 143.58, 868.6457, 41)),
    ("tags3_dock", 326, (420.68, 0.26997, 1.47502, 142.08, 963.1388, 41)),
])
def test_docking_with_both_switches_off_is_the_same_as_before(phase_log, layout, seed, want):
    """兩個開關都關：充電座上有沒有標籤，回充的階段與指令都和 v2 相同。"""
    from duck_nav import tapgo as T
    from tracks_sim.errand_study import ErrandLoop
    phase_log.clear()
    lp = ErrandLoop(layout, seed)
    lp.body.pose, at = Pose2D(1.6, 1.55, 3.1), Pose2D(1.6, 1.5, math.pi)
    lp.start = T.PoseState(at, 0.05, 0.05, "mission_end")
    sent, apply = [], lp.body.apply
    lp.body.apply = lambda out: (sent.append((out.vx, out.yaw_rate)), apply(out))
    r, p = lp.leg("return", None), lp.body.true_pose
    got = (r["time_s"], p.x, p.y, sum(v for v, _ in sent), sum(abs(w) for _, w in sent), len(phase_log))
    assert r["attempts"] == 3 and got == pytest.approx(want, abs=1e-3)
    assert not {"dock_look_far", "dock_look_near", "dock_turn_out"} & set(phase_log)


def test_touching_the_arm_counts_before_giving_up():
    """倒退時碰到、之後才放棄：算碰到（頂到扶手前端時 `arms` 是空的）；接上但途中碰到的另外算。"""
    from tracks_sim import errand_study as S
    leg = {"code": "return_failed", "cause": "dock_align", "real": False, "attempts": 1, "hits": 200, "arms": []}
    assert S.why_not_docked(leg) == "arms" and S.why_not_docked({**leg, "attempts": 0, "hits": 0}) == "gave_up"
    assert S.touched_dock({**leg, "code": "docked", "real": True}) and S.why_not_docked({**leg, "code": "docked", "real": True}) is None


def test_odometry_counts_the_sideways_shift_of_turning():
    """讀鏈輪里程時，轉 180° 造成的位移（旋轉中心不在機身原點）要算進去；預設關時差約 6 cm。"""
    from duck_nav.runner import stage1_navigator
    from duck_nav.types import SensorFrame
    out = {}
    for on in (False, True):
        nav = stage1_navigator(synthetic_home(), odom_turn_shift=on)
        nav.loc.set_pose(Pose2D(1.0, 1.5, 0.0))
        for i in range(100):
            nav.step(SensorFrame(t=i * 0.02, dt=0.02, gyro_z=math.pi / 2, applied_cmd=(0.0, 0.0, math.pi / 2), track_speed=0.0))
        out[on] = nav.loc.pose.x - 1.0
    assert abs(out[False]) < 0.001 and out[True] == pytest.approx(-0.0624, abs=0.004)


def test_errand_record_numbers_come_from_the_data_file():
    """驗證紀錄 §3、§4 的數字都能從資料檔的逐趟資料重算。"""
    from tracks_sim import errand_study as S
    docs = Path(__file__).resolve().parents[2] / "docs" / "validation"
    d = json.loads((docs / "data" / "errand-round-trip-sim-2026-12-24.json").read_text(encoding="utf-8"))
    text, r = (docs / "errand-round-trip-sim-2026-12-24.md").read_text(encoding="utf-8"), S.report(d)
    assert (r["n"], r["go_touched"], r["back_touched"], r["docked"], r["far_back_denied"], r["distance_limit"]) == (240, 0, 137, 20, 180, 86)
    for want, got in zip(d["groups"], r["groups"]):
        assert {k: got[k] for k in want} == want
    for name, lay in (("不貼", "none"), ("3 張", "tags3"), ("4 張", "tags3_dock")):
        e = r["entry_errors"][lay]
        (a, b), (c, f) = e["lat_mm_p50_p95"], e["yaw_deg_p50_p95"]
        assert f"| {name} | {e['n']} | {a}／{b} mm | {c}／{f}° |" in text


def test_dock_align_record_table_comes_from_the_data_file():
    from tracks_sim import errand_study as S
    docs = Path(__file__).resolve().parents[2] / "docs" / "validation"
    d = json.loads((docs / "data" / "dock-align-sim-2026-12-24.json").read_text(encoding="utf-8"))
    text = (docs / "dock-align-sim-2026-12-24.md").read_text(encoding="utf-8")
    table = S.report(d)["table"]
    assert len(table) == 18 and all(line in text for line in table)
    for i, g in enumerate(d["groups"]):
        assert g["why_not_docked"] == S.summary([r for r in d["rows"] if r["g"] == i])["why_not_docked"], g["name"]


def test_head_angle_error_is_fixed_within_one_stop():
    """每次抬頭的誤差（mock）：同一次停車每張影像一樣，換位置停車才重抽；不設時和原本的模擬相同。"""
    from duck_nav.mock_sensors import HeadTagCamera, HeadTagCameraConfig
    from duck_nav.tagview import HEAD_UP_DEG
    from tracks_sim.errand_study import ErrandLoop
    m = ErrandLoop("dock1", 0).map
    quiet = dict(px_sigma=0.0, dropout=0.0, focal_sigma=0.0, cam_yaw_sigma=0.0, pitch_sigma_deg=0.0)

    def seen(cam, x):
        return next(o for o in cam.observe(Pose2D(x, 1.5, math.pi), HEAD_UP_DEG) if o.tag_id == 100)
    off, on = HeadTagCamera(m, 1, HeadTagCameraConfig(**quiet)), HeadTagCamera(m, 1, HeadTagCameraConfig(**quiet, stop_yaw_sigma=0.017, stop_range_sigma=0.009))
    a, b, c = seen(on, 0.8), seen(on, 0.8), seen(on, 1.2)
    assert (a.x, a.y) == (b.x, b.y) and abs(seen(off, 0.8).y) < 1e-9 < abs(a.y)
    assert math.atan2(c.y, c.x - 0.11) != pytest.approx(math.atan2(a.y, a.x - 0.11), abs=1e-6)
