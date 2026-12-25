"""看路請求 `head-look`（ADR-0029 §2.1、ADR-0030 改版；A 線 PR 5）。MockBody，單元測試，沒有實機。

使用者 2026-12-21：移動時「低頭看路」，到點後「抬頭進入對話模式」。
"""
import math
import sys
from dataclasses import replace

import pytest
from conftest import make_harness
from test_tracks import T3_CAL

from duckd import ctl, localctl
from duckd.body import MockBody
from duckd.core import LOOK_UP_MAX_S, NAV_LOOK_TTL_MAX_S
from duckd.limits import Limits
from duckd.tracks import TrackDrive

NAV = -38.0


def _harness(neck=5.0, head=17.0, engage=True):
    body = MockBody(start={"neck_pitch": math.radians(neck), "head_pitch": math.radians(head)})
    h = make_harness(body=body, engage=engage, limits=Limits(head_window=math.radians(15)))
    h.core.apply_settings({"head.talk_neck_pitch_deg": 5, "head.talk_pitch_deg": 20})
    return h, body


def look_for(h, seconds, every=0.5):
    """導航每 0.5 s 送一次看路請求，持續 seconds 秒。"""
    end = h.t + seconds
    while h.t < end - 1e-9:
        r = h.core.local_head_look(h.t)
        assert r["ok"]
        h.run(every)
    return r


def pitch(body):
    return math.degrees(body.head["head_pitch"])


def test_look_down_past_takeover_window_and_hold():
    h, body = _harness()
    look_for(h, 8.0)
    assert pitch(body) == pytest.approx(NAV, abs=3)  # 接手視窗 ±15° 擋不住（和 rise 同一條路）
    assert math.degrees(body.head["neck_pitch"]) == pytest.approx(0, abs=3)
    v = h.core.head_view(h.t)
    assert v["owner"] == "nav_look" and v["actual_t"] is not None
    lk = v["look"]
    assert lk["requested"] and lk["active"] and lk["at_pose"] and lk["blocked"] is None
    assert lk["target_deg"]["head_pitch"] == NAV and lk["tol_deg"] == 5.0
    assert 0 < lk["expires_in_s"] <= NAV_LOOK_TTL_MAX_S
    look_for(h, 10.0)  # 一直續送：一直低著
    assert pitch(body) == pytest.approx(NAV, abs=3)


def test_release_rises_to_talk_pose_and_holds():
    h, body = _harness()
    look_for(h, 8.0)
    r = h.core.local_head_look(h.t, release=True)
    assert r["released"] and not r["look"]["requested"]
    h.run(10.0)
    hi = math.degrees(h.core.arbiter.limits.head_range["head_pitch"][1])
    assert pitch(body) == pytest.approx(min(20.0, hi), abs=3)  # 到點後抬頭進入對話模式
    assert h.core.head_hold["kind"] == "rise" and h.core.nav_look_last["rise"] is True
    assert h.core.head_view(h.t)["owner"] == "local"


def test_expiry_is_a_deadman_and_rises():
    h, body = _harness()
    look_for(h, 8.0)
    h.run(1.5)  # 導航不再送（當掉）：1 s 後過期
    assert h.core.nav_look_last["why"] == "expired" and h.core.nav_look_last["rise"]
    h.run(10.0)
    assert pitch(body) > 10


def test_release_without_rise_hands_to_presence():
    h, body = _harness()
    look_for(h, 8.0)
    h.core.local_head_look(h.t, release=True, rise=False)
    assert h.core.nav_look_last["rise"] is False and h.core.presence_motion
    assert h.core.head_hold is None


def test_conversation_takes_head_up_then_back_down():
    h, body = _harness()
    look_for(h, 8.0)
    h.cmd("presence", {"state": "listening"})
    r = look_for(h, 8.0)
    assert r["look"]["blocked"] == "conversation" and not r["look"]["active"]
    assert pitch(body) > 10  # 對話姿勢（對話動作照常）
    assert h.core.head_view(h.t)["owner"] == "conversation"
    h.cmd("presence", {"state": "idle"})
    look_for(h, 8.0)
    assert pitch(body) == pytest.approx(NAV, abs=3)  # 請求還在：再低頭


def test_relaxed_head_is_reported_not_engaged():
    h, body = _harness(neck=-58, head=-33, engage=False)
    r = h.core.local_head_look(h.t)
    assert r["ok"] and r["look"]["blocked"] == "relaxed" and not r["look"]["active"]
    look_for(h, 3.0)
    assert not h.core.arbiter.head_enabled  # 看路請求不會讓頭出力


def test_rise_and_face_tracking_yield_while_looking():
    h, _ = _harness()
    look_for(h, 3.0)
    assert h.core.local_rise(h.t, hold_s=20)["reason"] == "superseded"
    assert h.core.local_rise(h.t)["reason"] == "superseded"
    d = h.core._do_track({"target": "face"}, 1000, h.t, "r1")
    assert not d.accepted and "nav_look" in d.detail


def test_rise_hold_is_replaced_by_look():
    h, body = _harness(neck=-58, head=-33)
    h.core.local_rise(h.t, hold_s=60)
    h.run(10.0)
    assert h.core.head_hold["kind"] == "rise"
    look_for(h, 8.0)
    assert h.core.head_hold is None and pitch(body) == pytest.approx(NAV, abs=3)


def test_not_idle_while_looking():
    h, _ = _harness(neck=-58, head=-33, engage=False)
    h.core.apply_settings({"features.head_auto_engage": True})
    assert h.core.local_rise(h.t, auto=True, hold_s=5)["ok"]
    h.core.auto_release_idle_s = 3.0
    h.run(8.0)
    look_for(h, 20.0)
    assert h.core.arbiter.head_enabled and h.core._releasing_until is None


def test_validation_and_localctl():
    h, _ = _harness()
    assert h.core.local_head_look(h.t, source="operator")["reason"] == "invalid"
    for bad in (0, -1, True, "1", float("nan")):
        assert h.core.local_head_look(h.t, ttl_s=bad)["reason"] == "invalid"
    r = h.core.local_head_look(h.t, ttl_s=5.0)
    assert r["look"]["expires_in_s"] == pytest.approx(NAV_LOOK_TTL_MAX_S)
    r = localctl.handle(h.core, None, {"cmd": "head-look", "source": "mission", "ttl_s": 1.0}, h.t)
    assert r["ok"] and r["look"]["requested"]
    r = localctl.handle(h.core, None, {"cmd": "head-look", "release": True, "rise": False}, h.t)
    assert r["released"]


def test_pitch_setting_clamped():
    h, _ = _harness()
    assert h.core.set_nav_look_head_pitch(-60) == -45.0
    assert h.core.set_nav_look_head_pitch(10) == 0.0


def _stub_tracks(h, held=False, fault=()):
    class T:
        def __init__(self):
            self.fault = list(fault)
            self.state = "off"
            self.last_motion_t = None

        def owner_view(self, now):
            return None

        def _low_v_held(self, now, source):
            return {"reason": "low_voltage"} if held else None

        def step(self, now):
            pass

        def stop(self, now, why=""):
            pass

        def halt_now(self, why):
            pass
    h.core.tracks = T()


@pytest.mark.parametrize("kind,expect", [("low_voltage", "low_voltage"), ("fault", "drive_fault"),
                                         ("battery", "battery_warn")])
def test_expiry_does_not_rise_under_safety_conditions(kind, expect):
    h, body = _harness()
    look_for(h, 8.0)
    if kind == "low_voltage":
        _stub_tracks(h, held=True)
    elif kind == "fault":
        _stub_tracks(h, fault=["IMU 讀不到"])
    else:
        h.core.battery._warn.on = True
    h.run(1.5)  # runner 當掉：過期（視同 rise:true），但 duckd 自己擋
    last = h.core.nav_look_last
    assert last["why"] == "expired" and last["rise"] is False and last["rise_veto"] == expect
    assert h.core.head_hold is None and h.core.presence_motion


def test_release_rise_true_also_vetoed():
    h, _ = _harness()
    look_for(h, 8.0)
    _stub_tracks(h, held=True)
    h.core.local_head_look(h.t, release=True, rise=True)
    assert h.core.nav_look_last["rise"] is False and h.core.nav_look_last["rise_veto"] == "low_voltage"


@pytest.mark.parametrize("how", ["expired", "release"])
@pytest.mark.parametrize("hold", [None, "_low_v_hold_until", "_pi_v_hold_until"])
def test_end_with_real_track_drive(how, hold):
    """用真的 `TrackDrive`（不是替身）：2026-12-24 實機上看路過期時呼叫少一個參數，丟 TypeError，頭停在低的位置。"""
    h, body = _harness()
    h.core.tracks = TrackDrive(lambda: None, calibration=T3_CAL)
    look_for(h, 8.0)
    if hold is not None:
        setattr(h.core.tracks, hold, h.t + 60)  # 舵機低電壓、Pi 欠壓的保留期都不抬頭
    if how == "release":
        h.core.local_head_look(h.t, release=True)
    h.run(8.0)
    last = h.core.nav_look_last
    assert last["why"] == how
    if hold is None:
        assert last["rise"] is True and last["rise_veto"] is None
        assert pitch(body) > 10
    else:
        assert last["rise"] is False and last["rise_veto"] == "low_voltage"


def test_superseded_says_owner():
    h, _ = _harness()
    look_for(h, 3.0)
    assert h.core.local_rise(h.t, hold_s=20)["owner"] == "nav_look"


# ------------------------------------------------------------------ 任務中停車抬頭看（pose=look_up，2026-12-25）
def _low_talk(**kw):
    """使用者把對話姿勢調低：脖子 -16、頭 0（也是設定的預設值）。"""
    h, body = _harness(**kw)
    h.core.apply_settings({"head.talk_neck_pitch_deg": -16, "head.talk_pitch_deg": 0})
    return h, body


def neck(body):
    return math.degrees(body.head["neck_pitch"])


def keep_looking(h, seconds, every=0.5):
    """導航看的時候每 0.5 s 重送同一則（C 線 #413）。"""
    end = h.t + seconds
    while h.t < end - 1e-9:
        r = h.core.local_head_look(h.t, release=True, pose="look_up")
        h.run(every)
    return r["look"]["last"]


def look_up(h):
    look_for(h, 8.0)
    r = h.core.local_head_look(h.t, release=True, pose="look_up")
    assert r["released"]
    return r["look"]["last"]


def test_look_up_uses_the_fixed_pose_not_the_talk_pose():
    h, body = _low_talk()
    last = look_up(h)
    assert last["rise"] and last["pose"] == "look_up" and last["goal_deg"] == {"neck_pitch": 5.0, "head_pitch": 17.0, "head_yaw": 0.0, "head_roll": 0.0}
    keep_looking(h, 8.0)
    assert neck(body) == pytest.approx(5, abs=2) and pitch(body) == pytest.approx(17, abs=2)
    last = h.core.nav_look_last
    assert last["reached"] is True and last["actual_deg"]["head_pitch"] == pytest.approx(17, abs=2)
    assert (math.degrees(h.core.talk_neck), math.degrees(h.core.talk_pitch)) == pytest.approx((-16, 0))  # 設定沒有被改
    keep_looking(h, 20.0)  # 停著看的時候不會自己掉下去
    assert neck(body) + pitch(body) > 20


@pytest.mark.parametrize("pose", ["look_up", "dock_look"])
@pytest.mark.parametrize("yaw,roll", [(3.4, 0.0), (-30.0, 0.0), (20.0, 10.0)])  # 東張西望的小偏差、轉向說話的人
def test_task_poses_turn_the_head_back_to_the_middle(pose, yaw, roll):
    """2026-12-25 實機：沒有先低頭看路、直接要 `dock_look` 時，左右留在東張西望的角度，標籤檢查因此中止兩次。"""
    h, body = _harness()
    for n, deg in (("head_yaw", yaw), ("head_roll", roll)):
        body.head[n] = h.core.arbiter.head_cmd[n] = h.core.arbiter.head_goal[n] = math.radians(deg)
    for _ in range(12):
        h.core.local_head_look(h.t, release=True, pose=pose)
        h.run(0.5)
    last = h.core.nav_look_last
    assert last["pose"] == pose and last["reached"] is True and abs(last["actual_deg"]["head_yaw"]) <= 6
    assert math.degrees(body.head["head_yaw"]) == pytest.approx(0, abs=0.5)
    assert math.degrees(body.head["head_roll"]) == pytest.approx(0, abs=0.5)


def test_dock_look_after_a_conversation_faces_forward_again():
    """座前看到一半有人說話、頭轉過去：說完靠重送回來時，左右也要回正。"""
    h, body = _harness()
    h.core.local_head_look(h.t, release=True, pose="dock_look")
    h.run(4.0)
    h.cmd("presence", {"state": "listening"})
    h.run(1.0)
    h.core.arbiter.head_cmd["head_yaw"] = h.core.arbiter.head_goal["head_yaw"] = body.head["head_yaw"] = math.radians(25)  # 轉向說話的人
    h.cmd("presence", {"state": "idle"})
    for _ in range(12):
        h.core.local_head_look(h.t, release=True, pose="dock_look")
        h.run(0.5)
    assert h.core.nav_look_last["pose"] == "dock_look" and pitch(body) == pytest.approx(-10, abs=2)
    assert math.degrees(body.head["head_yaw"]) == pytest.approx(0, abs=0.5)


@pytest.mark.parametrize("kw", [{}, {"pose": None}, {"pose": "something_new"}, {"pose": 3}])
def test_without_look_up_the_talk_pose_is_used_as_before(kw):
    h, body = _low_talk()
    look_for(h, 8.0)
    r = h.core.local_head_look(h.t, release=True, **kw)
    assert r["look"]["last"]["pose"] == "talk" and r["look"]["last"]["goal_deg"]["neck_pitch"] == -16.0
    h.run(8.0)
    assert neck(body) == pytest.approx(-16, abs=2) and pitch(body) == pytest.approx(0, abs=2)


def test_look_up_is_clamped_to_the_head_range():
    h, body = _low_talk()
    rng = h.core.arbiter.limits.head_range
    rng["head_pitch"] = (rng["head_pitch"][0], math.radians(10))
    assert look_up(h)["goal_deg"]["head_pitch"] == 10.0 and h.core.up_pitch_deg("look_up") == pytest.approx(15)
    assert h.core.up_pitch_deg() == pytest.approx(-16)


@pytest.mark.parametrize("after", [0.5, 8.0])  # 還在抬、已經抬到
def test_conversation_while_looking_up_goes_to_the_talk_pose_and_stays(after):
    h, body = _low_talk()
    look_up(h)
    keep_looking(h, after)
    h.cmd("presence", {"state": "listening"})
    h.run(0.1)
    assert h.core._rise["kind"] == "talk"  # 馬上回頭，不先抬完
    h.run(6.0)
    assert neck(body) == pytest.approx(-16, abs=3) and pitch(body) < 8
    h.cmd("presence", {"state": "idle"})
    h.run(6.0)
    assert neck(body) < 0  # 不會自己再抬上去；由導航決定
    last = keep_looking(h, 6.0)  # 不用先低頭
    assert neck(body) + pitch(body) > 20 and last["why"] == "again" and last["pose"] == "look_up" and last["rise"] is True


def test_driving_on_lowers_the_head_again_and_arrival_uses_the_talk_pose():
    h, body = _low_talk()
    look_up(h)
    keep_looking(h, 6.0)
    look_for(h, 8.0)
    assert pitch(body) == pytest.approx(NAV, abs=3)
    h.core.local_head_look(h.t, release=True)
    h.run(8.0)
    assert neck(body) == pytest.approx(-16, abs=2)


def test_driving_on_during_the_raise_turns_the_head_down_at_once():
    h, _ = _low_talk()
    look_up(h)
    h.run(1.0)
    assert h.core._rise["kind"] == "look_up"
    h.core.local_head_look(h.t)
    h.run(0.1)
    assert h.core._rise["kind"] == "nav" and not h.core._look_up_held


def test_failing_while_driving_after_a_look_up_does_not_raise_the_head():
    h, _ = _low_talk()
    look_up(h)
    keep_looking(h, 6.0)
    look_for(h, 8.0)
    h.core.local_head_look(h.t, release=True, rise=False)
    h.run(0.5)
    assert h.core._rise is None and not h.core._look_up_held


@pytest.mark.parametrize("rise", [True, False])
def test_mission_ending_while_looking_up(rise):
    h, body = _low_talk()
    look_up(h)
    keep_looking(h, 6.0)
    h.core.local_head_look(h.t, release=True, rise=rise)
    assert not h.core._look_up_held
    assert (h.core.head_hold is not None) is rise and h.core.presence_motion is not rise
    h.run(6.0)
    if rise:
        assert neck(body) == pytest.approx(-16, abs=2)


def test_hold_expiry_returns_to_the_talk_pose_when_navigation_is_gone():
    h, body = _low_talk()
    look_up(h)
    keep_looking(h, 20.0)
    assert neck(body) == pytest.approx(5, abs=2)
    h.run(4.0)
    assert neck(body) == pytest.approx(5, abs=2)
    h.run(6.0)
    assert neck(body) == pytest.approx(-16, abs=3) and not h.core._look_up_held


def test_resends_do_not_restart_the_move_or_rewrite_the_record():
    h, body = _low_talk()
    first = look_up(h)
    h.run(0.5)
    rise = h.core._rise
    keep_looking(h, 1.0)
    assert h.core._rise is rise
    keep_looking(h, 8.0)
    last = h.core.nav_look_last
    assert (last["at"], last["why"], last["seconds"]) == (first["at"], "release", first["seconds"]) and last["reached"] is True


def test_resends_during_a_conversation_wait_for_it_to_end():
    h, body = _low_talk()
    look_up(h)
    keep_looking(h, 6.0)
    h.cmd("presence", {"state": "listening"})
    keep_looking(h, 5.0)
    assert neck(body) < -10 and h.core.head_hold is None and not h.core._look_up_held
    h.cmd("presence", {"state": "idle"})
    keep_looking(h, 1.0)
    assert h.core._rise["kind"] == "look_up"


def test_first_request_during_a_conversation_is_raised_afterwards():
    h, body = _low_talk()
    look_for(h, 2.0)
    h.cmd("presence", {"state": "listening"})
    look_for(h, 6.0)
    assert h.core.local_head_look(h.t, release=True, pose="look_up")["look"]["last"]["pose"] is None
    h.run(0.5)
    h.cmd("presence", {"state": "idle"})
    keep_looking(h, 6.0)
    assert neck(body) + pitch(body) > 20


def _overheat(h):
    r = h.core.reading
    h.core.reading = replace(r, block=("over_temp", "測試"))


@pytest.mark.parametrize("busy,blocked,safety", [
    (lambda h: h.core.local_look({"head_yaw": 0.1}, 20.0, h.t), "local", False),
    (lambda h: setattr(h.core, "tracking", "face"), "tracking", False),
    (lambda h: h.cmd("gesture", {"name": "nod"}), "gesture", False),
    (lambda h: h.cmd("presence", {"state": "speaking"}), "conversation", False),
    (lambda h: _stub_tracks(h, held=True), "low_voltage", True), (lambda h: _stub_tracks(h, fault=["x"]), "drive_fault", True),
    (_overheat, "head_block:over_temp", True), (lambda h: h.core.local_estop("test", h.t), "estop", False),
    (lambda h: h.core.rest(h.t, "test"), "rest", False),
])
def test_resend_does_not_take_the_head_from_others_or_pass_safety(busy, blocked, safety):
    h, _ = _low_talk()
    h.run(0.1)
    busy(h)
    hold, goal = h.core.head_hold, dict(h.core.arbiter.head_goal)
    last = h.core.local_head_look(h.t, release=True, pose="look_up")["look"]["last"]
    assert h.core._rise is None and not h.core._look_up_held and h.core.head_hold == hold and h.core.arbiter.head_goal == goal
    assert (last["rise"], last["pose"], last["blocked"]) == (False, None, blocked)
    assert last["rise_veto"] == (blocked if safety else None)  # 控制台把 rise_veto 當安全原因顯示


def test_block_while_looking_up_is_reported_once_and_the_head_stops_holding():
    h, _ = _low_talk()
    look_up(h)
    keep_looking(h, 6.0)
    _stub_tracks(h, held=True)
    first = keep_looking(h, 0.5)
    assert (first["rise"], first["blocked"], first["why"]) == (False, "low_voltage", "again")
    assert keep_looking(h, 6.0) is first  # 原因沒變就不改寫
    assert h.core.head_hold is None and h.core._rise is None


@pytest.mark.parametrize("delay", [0.0, 0.02, 0.1, 0.2, 0.5])
def test_resend_right_after_the_head_starts_leaving_turns_it_back(delay):
    """#416 審查：剛開始往對話姿勢走時離抬頭看的姿勢還很近，以前會被當成已經到位，頭卻繼續走開。"""
    h, body = _low_talk()
    look_up(h)
    keep_looking(h, 6.0)
    h.core.local_rise(h.t, hold_s=60)
    if delay:
        h.run(delay)
    last = keep_looking(h, 6.0)
    assert neck(body) == pytest.approx(5, abs=2) and last["pose"] == "look_up" and last["reached"] is True


@pytest.mark.parametrize("gap", [5.0, 5.04, 5.1, 5.2, 5.5])
def test_resend_after_navigation_stalled_looks_up_again(gap):
    h, body = _low_talk()
    look_up(h)
    keep_looking(h, 6.0)
    h.run(gap - 0.5)
    keep_looking(h, 6.0)
    assert neck(body) == pytest.approx(5, abs=2)


@pytest.mark.parametrize("leave", ["conversation", "release", "rise"])
def test_leaving_right_after_the_look_up_started_really_leaves(leave):
    """反過來的同一種情況：剛開始往上抬時離對話姿勢還很近。"""
    h, body = _low_talk(neck=-16, head=0)
    h.run(0.1)
    h.core.local_head_look(h.t, release=True, pose="look_up")
    h.run(0.06)
    if leave == "conversation":
        h.cmd("presence", {"state": "listening"})
    elif leave == "release":
        h.core.local_head_look(h.t, release=True)
    else:
        h.core.local_rise(h.t, hold_s=30)
    h.run(5.0)
    assert neck(body) == pytest.approx(-16, abs=3) and not h.core._look_up_held


@pytest.mark.parametrize("rise", [True, False])
@pytest.mark.parametrize("off", [lambda h: h.core.rest(h.t, "test"), lambda h: h.core.local_estop("test", h.t)])
def test_release_in_the_same_tick_as_rest_does_not_raise_the_head(off, rise):
    """#415 審查：頭正要放下時，任務結束的 release 不能把它改成抬頭。"""
    h, body = _low_talk()
    h.core.rest_pose = {"neck_pitch": math.radians(-58), "head_pitch": math.radians(-33), "head_yaw": 0.0, "head_roll": 0.0}
    look_up(h)
    keep_looking(h, 6.0)
    off(h)
    goal, motion, hold = dict(h.core.arbiter.head_goal), h.core.presence_motion, h.core.head_hold  # 急停下一圈才清停留
    h.core._look_up_held = True  # 就算旗標還沒清掉
    h.core.local_head_look(h.t, release=True, rise=rise)
    assert h.core._rise is None and h.core.head_hold is hold and h.core.arbiter.head_goal == goal and h.core.presence_motion is motion
    h.core.local_head_look(h.t, release=True, pose="look_up")
    assert h.core.arbiter.head_goal == goal


def test_rest_while_looking_up_goes_all_the_way_down_and_relaxes():
    h, body = _low_talk()
    h.core.rest_pose = {"neck_pitch": math.radians(-58), "head_pitch": math.radians(-33), "head_yaw": 0.0, "head_roll": 0.0}
    look_up(h)
    keep_looking(h, 6.0)
    h.core.rest(h.t, "test")
    assert not h.core._look_up_held
    h.core.local_head_look(h.t, release=True)
    keep_looking(h, 9.0)
    assert not h.core.engaged and neck(body) < -50


def test_resending_forever_is_limited():
    h, body = _low_talk()
    look_up(h)
    assert LOOK_UP_MAX_S == 60.0
    keep_looking(h, LOOK_UP_MAX_S - 3)
    assert neck(body) == pytest.approx(5, abs=2)
    keep_looking(h, 4.0)
    assert h.core._rise["kind"] == "talk"  # 時間一到就回，不再多停 5 秒
    last = keep_looking(h, 8.0)
    assert neck(body) == pytest.approx(-16, abs=3) and last["blocked"] == "time_limit" and last["rise_veto"] is None
    keep_looking(h, 120.0)
    assert neck(body) == pytest.approx(-16, abs=3)
    look_for(h, 2.0)  # 導航低過頭（比 5 秒短）：重新算
    keep_looking(h, 6.0)
    assert neck(body) == pytest.approx(5, abs=2)


@pytest.mark.parametrize("reset", [lambda h: h.run(5.5), lambda h: h.core.local_head_look(h.t, release=True)])
def test_time_limit_starts_again_after_a_pause_or_the_end_of_the_mission(reset):
    h, body = _low_talk()
    look_up(h)
    keep_looking(h, LOOK_UP_MAX_S + 10)
    reset(h)
    keep_looking(h, 6.0)
    assert neck(body) == pytest.approx(5, abs=2)


def test_look_up_that_never_arrives_lets_the_head_go():
    """頭抬不上去（太重、卡住）：到時限放回休息姿勢、關扭力，照實回報；重送不會又讓它出力。"""
    h, body = _low_talk(neck=-16, head=0)
    h.run(0.1)
    step = body.step
    body.step = lambda head, *a, **kw: step(head and {**head, "neck_pitch": math.radians(-16)}, *a, **kw)
    keep_looking(h, 8.0)
    assert h.core.auto_engage["failures"] == 1 and h.core._rise is None and not h.core._look_up_held
    keep_looking(h, 12.0)
    last = h.core.nav_look_last
    assert not h.core.engaged and last["rise"] is False and last["blocked"] in ("rest", "relaxed")


def test_blocked_or_refused_first_request_is_reported_as_not_raised(monkeypatch):
    h, _ = _low_talk(neck=-16, head=0)
    h.core.local_head_look(h.t)  # 還沒開始低頭
    monkeypatch.setattr(h.core.arbiter, "rise_goal", lambda goal, speed: False)
    last = h.core.local_head_look(h.t, release=True, pose="look_up")["look"]["last"]
    assert (last["rise"], last["pose"], last["rise_veto"]) == (False, None, None) and not h.core._look_up_held
    assert last["blocked"] == "refused"
    h.core.local_head_look(h.t)
    _stub_tracks(h, held=True)
    last = h.core.local_head_look(h.t, release=True, pose="look_up")["look"]["last"]
    assert (last["rise"], last["rise_veto"]) == (False, "low_voltage")


def test_resend_never_engages_a_relaxed_head():
    h, _ = _harness(neck=-58, head=-33, engage=False)
    keep_looking(h, 3.0)
    assert not h.core.arbiter.head_enabled and h.core.nav_look_last["blocked"] == "relaxed"


@pytest.mark.parametrize("kw", [{}, {"pose": "look_up", "rise": False}])
def test_other_releases_without_a_request_still_do_nothing(kw):
    h, _ = _low_talk()
    h.run(0.1)
    h.core.local_head_look(h.t, release=True, **kw)
    assert h.core._rise is None and h.core.head_hold is None


def test_looking_up_from_an_almost_equal_talk_pose_still_holds():
    h, body = _harness()  # 對話姿勢 5、20（夾在範圍上限）：離固定角度不到 3 度
    h.run(0.1)
    keep_looking(h, 6.0)
    assert h.core._look_up_held and h.core.head_hold is not None and neck(body) + pitch(body) > 19


def test_local_rise_after_looking_up_goes_to_the_talk_pose():
    h, body = _low_talk()
    look_up(h)
    h.run(0.5)
    assert h.core.local_rise(h.t, hold_s=60)["goal_deg"]["neck_pitch"] == -16.0  # 叫人時每段時間續一次的那個
    h.run(6.0)
    assert neck(body) == pytest.approx(-16, abs=2) and not h.core._look_up_held


@pytest.mark.parametrize("when", ["before", "during"])
def test_safety_blocks_extra_head_moves(when):
    h, body = _low_talk()
    if when == "before":
        look_for(h, 8.0)
        _stub_tracks(h, held=True)
        last = h.core.local_head_look(h.t, release=True, pose="look_up")["look"]["last"]
        assert (last["rise"], last["rise_veto"], last["pose"], last["goal_deg"]) == (False, "low_voltage", None, None)
        return
    look_up(h)
    keep_looking(h, 6.0)
    _stub_tracks(h, held=True)
    h.core.local_head_look(h.t, release=True)
    assert h.core._rise is None and h.core.head_hold is None


def test_estop_or_rest_forgets_the_look_up_pose():
    for end in (lambda h: h.core.local_estop("test", h.t), lambda h: h.core.rest(h.t, "test")):
        h, _ = _low_talk()
        look_up(h)
        keep_looking(h, 6.0)
        end(h)
        h.run(0.1)
        assert not h.core._look_up_held and h.core._rise is None


def test_look_up_through_localctl():
    h, _ = _low_talk()
    look_for(h, 8.0)
    r = localctl.handle(h.core, None, {"cmd": "head-look", "release": True, "rise": True, "pose": "look_up"}, h.t)
    assert r["look"]["last"]["pose"] == "look_up"


@pytest.mark.parametrize("argv,sent", [
    (["head-look", "--release", "--look-up"], {"release": True, "rise": True, "pose": "look_up"}),
    (["head-look", "--release", "--dock-look"], {"release": True, "rise": True, "pose": "dock_look"}),
    (["head-look", "--release"], {"release": True, "rise": True}), (["head-look", "--look-up"], {}),
])
def test_ctl_look_up_flag(monkeypatch, argv, sent):
    got = {}
    monkeypatch.setattr(ctl, "request", lambda cmd, sock=None, **kw: got.update(cmd=cmd, **kw) or {"ok": True})
    monkeypatch.setattr(sys, "argv", ["duckd-ctl", *argv])
    ctl.main()
    fields = {k: v for k, v in got.items() if k in ("release", "rise", "pose")}
    assert got["cmd"] == "head-look" and fields == sent


# ---------------------------------------------------------------- 座前對位的姿勢（看矮標籤）
def dock_look(h):
    return h.core.local_head_look(h.t, release=True, pose="dock_look")["look"]["last"]


def keep_docking(h, seconds):
    end = h.t + seconds
    while h.t < end - 1e-9:
        dock_look(h)
        h.run(0.5)


def test_dock_look_goes_to_its_own_fixed_pose_and_back():
    h, body = _low_talk()
    look_for(h, 8.0)
    last = dock_look(h)
    assert last["rise"] and last["pose"] == "dock_look" and last["goal_deg"] == {"neck_pitch": 0.0, "head_pitch": -10.0, "head_yaw": 0.0, "head_roll": 0.0}
    keep_docking(h, 8.0)
    assert neck(body) == pytest.approx(0, abs=2) and pitch(body) == pytest.approx(-10, abs=2)
    assert h.core.nav_look_last["reached"] is True and h.core.nav_look_last["why"] == "release"  # 重送不改寫
    look_for(h, 8.0)  # 導航接著開車：低頭看路
    assert pitch(body) == pytest.approx(NAV, abs=3) and h.core._look_up_held is None
    dock_look(h)
    h.run(20.0)  # 導航當掉：回對話姿勢
    assert neck(body) == pytest.approx(-16, abs=3) and h.core._look_up_held is None


def test_switching_between_the_two_task_poses_moves_the_head():
    h, body = _low_talk()
    look_up(h)
    keep_looking(h, 8.0)
    last = dock_look(h)
    assert (last["pose"], last["why"], last["rise"]) == ("dock_look", "again", True)
    keep_docking(h, 6.0)
    assert pitch(body) == pytest.approx(-10, abs=2) and h.core.nav_look_last["reached"] is True
    keep_looking(h, 6.0)
    assert pitch(body) == pytest.approx(17, abs=2) and h.core.nav_look_last["pose"] == "look_up"


def test_switching_poses_does_not_restart_the_time_limit():
    h, body = _low_talk()
    look_up(h)
    keep_looking(h, LOOK_UP_MAX_S / 2)
    keep_docking(h, LOOK_UP_MAX_S / 2 + 1)
    assert dock_look(h)["blocked"] == "time_limit"
    h.run(8.0)
    assert neck(body) == pytest.approx(-16, abs=3)


@pytest.mark.parametrize("stop,why", [
    (lambda h: h.core.local_estop("t", h.t), "estop"), (lambda h: h.core.begin_release(h.t, relax=False), None),
    (lambda h: h.core.begin_release(h.t, relax=True), None), (lambda h: h.cmd("presence", {"state": "listening"}), "conversation")])
def test_dock_look_obeys_the_same_blocks(stop, why):
    h, body = _low_talk()
    look_for(h, 8.0)
    stop(h)
    last = dock_look(h)
    assert last["pose"] is None and last["rise"] is False and last["blocked"] == (why or "rest")
    assert h.core._look_up_held is None and (h.core._rise is None or h.core._rise["kind"] != "look_up")


def test_dock_look_is_clamped_to_the_head_range():
    h, _ = _low_talk()
    assert h.core.pose_off_deg("dock_look") == pytest.approx(0) and h.core.pose_off_deg("talk") is None
    lim = h.core.arbiter.limits.head_range
    lim["head_pitch"] = (math.radians(-4), lim["head_pitch"][1])
    assert h.core.pose_off_deg("dock_look") == pytest.approx(6)
    look_for(h, 4.0)
    assert dock_look(h)["goal_deg"]["head_pitch"] == -4.0


@pytest.mark.parametrize("pose", ["talk", "dock", ["dock_look"], {"a": 1}, 3])
def test_unknown_pose_names_go_to_the_talk_pose(pose):
    h, _ = _low_talk()
    look_for(h, 8.0)
    last = h.core.local_head_look(h.t, release=True, pose=pose)["look"]["last"]
    assert last["pose"] == "talk" and h.core._look_up_held is None


def test_ctl_refuses_two_poses_at_once(monkeypatch, capsys):
    sent = []
    monkeypatch.setattr(ctl, "request", lambda *a, **kw: sent.append(a) or {"ok": True})
    monkeypatch.setattr(sys, "argv", ["duckd-ctl", "head-look", "--release", "--look-up", "--dock-look"])
    with pytest.raises(SystemExit) as exc:
        ctl.main()
    assert exc.value.code == 2 and not sent and "not allowed with" in capsys.readouterr().err
