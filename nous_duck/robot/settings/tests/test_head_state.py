"""頭部狀態（出力／停放／正在放下／休息／沒出力）：照 duckd 回報的 hold_watch 顯示，不用猜。"""
import pytest

from duck_settings.status import head_state


@pytest.mark.parametrize("hw, state, label", [
    ({"state": "active"}, "active", "出力中"),
    ({"state": "parked"}, "parked", "停放"),
    ({"state": "resting", "reason": "idle 600 s"}, "resting", "正在放到休息姿勢"),
    ({"state": "relaxed", "last_relax_reason": "low voltage 6.4 V"}, "relaxed", "休息"),
    ({"state": "off"}, "off", "沒出力"),
])
def test_states(hw, state, label):
    r = head_state({"hold_watch": hw, "engaged": state == "active"})
    assert (r["state"], r["label"]) == (state, label)


def test_parked_says_it_holds_torque_and_when_it_rests():
    d = head_state({"hold_watch": {"state": "parked"}})["detail"]
    assert "扭力保持" in d and "監看電壓與溫度" in d and "10 分鐘" in d and "不接受動作" in d


def test_reasons_are_readable():
    assert "原因：閒置 600 秒" in head_state({"hold_watch": {"state": "resting", "reason": "idle 600 s"}})["detail"]
    assert "原因：緊急停止" in head_state({"hold_watch": {"state": "relaxed", "last_relax_reason": "estop"}})["detail"]
    assert "原因" not in head_state({"hold_watch": {"state": "relaxed", "last_relax_reason": None}})["detail"]


def test_rest_pose_passed_through():
    r = head_state({"hold_watch": {"state": "relaxed"}, "rest_pose_deg": {"neck_pitch": -66.2, "head_pitch": -33.0}})
    assert r["rest_pose_deg"] == {"neck_pitch": -66.2, "head_pitch": -33.0}


def test_old_duckd_without_hold_watch_is_not_guessed():
    assert head_state({"engaged": False})["state"] == "unknown"
    assert head_state({"engaged": True})["state"] == "active"
    assert head_state({"hold_watch": {"state": "weird"}, "engaged": False})["label"] == "不知道"
