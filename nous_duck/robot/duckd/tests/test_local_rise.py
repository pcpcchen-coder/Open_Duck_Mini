"""本機 `rise`（duckd-ctl rise）：頭抬到對話姿勢（使用者 2026-12-20：移動測試時頭要抬起來）。MockBody，單元測試。"""
import math

import pytest
from conftest import make_harness

from duckd import localctl
from duckd.body import MockBody
from duckd.limits import Limits


def _harness(neck=-58.0, head=-33.0, engage=True):
    body = MockBody(start={"neck_pitch": math.radians(neck), "head_pitch": math.radians(head)})
    h = make_harness(body=body, engage=engage, limits=Limits(head_window=math.radians(35)))
    h.core.apply_settings({"head.talk_neck_pitch_deg": 5, "head.talk_pitch_deg": 20})
    return h, body


def test_rise_from_rest_reaches_talk_pose_past_the_takeover_window():
    h, body = _harness()
    # 對照：一般的 look 被「接手位置 ± 視窗」夾住，抬不到對話姿勢（2026-12-20 實機：停在脖子 −18°、頭 −10°）
    look = h.core.local_look({"neck_pitch": math.radians(5), "head_pitch": math.radians(20)}, 1.0, h.t)
    assert look["ok"] and look["clamped"]
    h.run(3.0)
    r = h.core.local_rise(h.t)
    assert r["ok"] and r["rising"] and not r["already"]
    # 對話姿勢照一般的頭部範圍夾：head_pitch 上限 0.3 rad（17.2°），設定的 20° 會被夾到 17.2°
    hi = round(math.degrees(h.core.arbiter.limits.head_range["head_pitch"][1]), 1)
    assert r["goal_deg"] == {"neck_pitch": 5.0, "head_pitch": min(20.0, hi)}
    assert h.core.head_hold["kind"] == "rise"  # look 的停留被 rise 的停留取代
    h.run(10.0)
    assert h.core._rise is None and h.core.rise_last["reached"] is True
    assert math.degrees(body.head["neck_pitch"]) == pytest.approx(5, abs=3)
    assert math.degrees(body.head["head_pitch"]) == pytest.approx(min(20.0, hi), abs=3)
    assert h.core.engaged
    # 抬完停在那裡：閒置 presence 不把頭拉回平視；owner 是 local
    h.run(20.0)
    assert math.degrees(body.head["head_pitch"]) == pytest.approx(min(20.0, hi), abs=3)
    assert h.core.head_view(h.t)["owner"] == "local"


def test_rest_after_rise_goes_back_to_rest_pose():
    h, body = _harness()
    h.core.local_rise(h.t)
    h.run(10.0)
    assert h.core.rest(h.t, "test")
    h.run(15.0)
    # rest 清掉 rise 的停留、關扭力（放到哪個姿勢看 rest_pose 設定；這個 harness 沒設，不檢查角度）
    assert h.core.head_hold is None and not h.core.engaged and body.relaxed


def test_rise_is_slow_15_deg_per_s():
    h, _ = _harness()
    h.core.local_rise(h.t)
    h.run(0.02)
    a = h.core.arbiter
    assert math.degrees(max(a.head_speed["neck_pitch"], a.head_speed["head_pitch"])) == pytest.approx(15, abs=0.01)


def test_rise_needs_engaged_head_and_does_not_engage_itself():
    h, body = _harness(engage=False)
    r = h.core.local_rise(h.t)
    assert r["ok"] is False and "engage" in r["error"]
    h.run(1.0)
    assert not h.core.engaged and h.core._rise is None


def test_rise_already_near_talk_pose_does_nothing():
    h, _ = _harness(neck=4.0, head=19.0)
    r = h.core.local_rise(h.t)
    assert r["ok"] and r["already"] and not r["rising"]
    assert h.core._rise is None


def test_rise_refused_during_estop():
    h, _ = _harness()
    h.core.local_estop("test", h.t)
    r = h.core.local_rise(h.t)
    assert r["ok"] is False and r["error"].startswith("estop")


def test_rise_twice_reports_rising():
    h, _ = _harness()
    assert h.core.local_rise(h.t)["rising"]
    h.run(0.5)
    r = h.core.local_rise(h.t)
    assert r["ok"] and r["rising"] and r["already"]


def test_localctl_rise_error_passthrough_without_waiting():
    h, _ = _harness(engage=False)
    r = localctl.handle(h.core, None, {"cmd": "rise"})
    assert r["ok"] is False and "engage" in r["error"]


def test_conversation_takes_the_head_back_after_rise():
    """rise 的停留只擋閒置小動作：對話一開始就交給 presence，對話動作照常（使用者：「不要再切開！」）。"""
    h, body = _harness()
    h.core.local_rise(h.t)
    h.run(10.0)
    hi = math.degrees(h.core.arbiter.limits.head_range["head_pitch"][1])
    pitch_before = math.degrees(body.head["head_pitch"])
    h.cmd("presence", {"state": "listening"})
    h.run(0.1)
    assert h.core.head_hold is None and h.core.presence_motion  # 交給 presence
    assert h.core.head_view(h.t)["owner"] == "conversation"
    h.run(2.0)
    # 對話姿勢和 rise 是同一個：交接不跳（聽的時候頭仍在對話姿勢附近）
    assert abs(math.degrees(body.head["head_pitch"]) - pitch_before) < 6
    assert math.degrees(body.head["head_pitch"]) == pytest.approx(min(20.0, hi), abs=6)
    # 對話結束：回閒置姿勢（head_pitch 目標 0）；要再抬就再 rise
    h.cmd("presence", {"state": "idle"})
    h.run(5.0)
    assert abs(math.degrees(body.head["head_pitch"])) < 6
    assert h.core.local_rise(h.t)["rising"]


# ---- ADR-0030：auto（自動接手）、hold_s（停留期限、續約）、superseded、conversation、回覆欄位 ----

def test_auto_engages_like_conversation_and_hold_expires_to_presence():
    h, body = _harness(engage=False)
    assert h.core.local_rise(h.t)["reason"] == "not_engaged"  # 手動：照舊要先 engage
    h.core.apply_settings({"features.head_auto_engage": False})
    assert h.core.local_rise(h.t, auto=True)["reason"] == "auto_engage_off"
    h.core.apply_settings({"features.head_auto_engage": True})
    r = h.core.local_rise(h.t, auto=True, hold_s=30)
    assert r["ok"] and r["rising"] and r["reason"] == ""
    assert h.core._auto_engaged  # 自動接手：之後照既有規則閒置放開
    h.run(10.0)
    assert h.core.rise_last["reached"]
    assert h.core.head_hold["kind"] == "rise" and h.core.head_hold["until"] < math.inf
    h.run(25.0)  # 停留到期 → 交給 presence（閒置：head_pitch 目標 0）
    assert h.core.head_hold is None and h.core.presence_motion
    assert abs(math.degrees(body.head["head_pitch"])) < 6


def test_renew_extends_without_moving():
    h, body = _harness()
    h.core.local_rise(h.t, hold_s=20)
    h.run(10.0)
    before = dict(h.core.arbiter.head_cmd)
    r = h.core.local_rise(h.t, hold_s=20)
    assert r["ok"] and r["reason"] == "renewed" and not r["rising"]
    assert h.core.head_hold["until"] == pytest.approx(h.t + 20)
    h.run(15.0)  # 續約過：原本 10+20 會在 t≈30 到期，續約後還在
    assert h.core.head_hold is not None and h.core.head_hold["kind"] == "rise"
    assert h.core.arbiter.head_cmd["head_pitch"] == pytest.approx(before["head_pitch"], abs=math.radians(1))


def test_hold_s_does_not_take_head_back_from_look():
    h, _ = _harness()
    h.core.local_rise(h.t, hold_s=20)
    h.run(10.0)
    assert h.core.local_look({"head_yaw": math.radians(10)}, 5.0, h.t)["ok"]  # 人在操控頁動頭
    r = h.core.local_rise(h.t, hold_s=20)
    assert r["ok"] and r["reason"] == "superseded"
    assert h.core.head_hold["kind"] == "look"


def test_conversation_reported_and_not_moved():
    h, _ = _harness()
    h.cmd("presence", {"state": "listening"})
    h.run(0.1)
    r = h.core.local_rise(h.t, hold_s=20)
    assert r["ok"] and r["reason"] == "conversation" and not r["rising"]


def test_hold_s_validated():
    h, _ = _harness()
    for bad in (0, -1, 61, True, "5"):
        assert h.core.local_rise(h.t, hold_s=bad)["reason"] == "invalid"


def test_localctl_reply_fields():
    h, _ = _harness(neck=5.0, head=17.0)  # 已經在對話姿勢：不用等抬（localctl 等的是真時間）
    h.core.read_throttled = lambda: 0
    r = localctl.handle(h.core, None, {"cmd": "rise", "hold_s": 20}, h.t)
    assert r["ok"] and r["reason"] == "already" and r["reached"] is None
    for k in ("ok", "reached", "reason", "rising", "already", "hold_until_s", "goal_deg", "actual_deg",
              "filtered_v", "filtered_v_age_s", "throttled"):
        assert k in r, k
    assert r["throttled"] == 0
