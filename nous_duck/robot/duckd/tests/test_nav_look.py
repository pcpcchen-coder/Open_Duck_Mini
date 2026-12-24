"""看路請求 `head-look`（ADR-0029 §2.1、ADR-0030 改版；A 線 PR 5）。MockBody，單元測試，沒有實機。

使用者 2026-12-21：移動時「低頭看路」，到點後「抬頭進入對話模式」。
"""
import math

import pytest
from conftest import make_harness
from test_tracks import T3_CAL

from duckd import localctl
from duckd.body import MockBody
from duckd.core import NAV_LOOK_TTL_MAX_S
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
