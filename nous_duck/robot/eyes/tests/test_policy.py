"""表情使用規則。"""

import itertools

from duck_eyes import EXPRESSIONS, DeviceState
from duck_eyes.policy import LOCAL_ONLY, NOUS_ALLOWED, nous_can_request, resting_expression


def test_sets_cover_all_and_disjoint():
    assert NOUS_ALLOWED | LOCAL_ONLY == set(EXPRESSIONS)
    assert not (NOUS_ALLOWED & LOCAL_ONLY)


def test_state_expressions_are_local_only():
    for eid in ("worried", "low_battery", "charging", "listening", "speaking", "dizzy", "focused", "sleeping", "waking", "scared"):
        assert not nous_can_request(eid), eid


def test_never_closed_eyes_while_camera_streaming():
    for night, charging in itertools.product((False, True), repeat=2):
        e = resting_expression(DeviceState(camera_streaming=True, night=night), charging)
        assert EXPRESSIONS[e].left.shape not in ("arc_down", "arc_up"), (night, charging, e)


def test_sleeping_only_when_camera_off_at_night():
    assert resting_expression(DeviceState(camera_streaming=False, night=True), True) == "sleeping"
    assert resting_expression(DeviceState(camera_streaming=True, night=True), True) == "sleepy"


def test_speech_emotions_are_social_and_hold_still():
    """說話時的情緒表情（ADR-0023）：只能是 Nous 叫得出來的社交表情；不能是動作型（播完就結束）、
    不能閉眼（鏡頭開著時閉眼會讓人以為沒在看）、不能和對話狀態的表情混在一起。"""
    from duck_eyes.policy import SPEECH_EMOTIONS, speech_emotion_ok

    assert len(set(SPEECH_EMOTIONS)) == len(SPEECH_EMOTIONS)
    assert set(SPEECH_EMOTIONS) <= NOUS_ALLOWED
    assert not set(SPEECH_EMOTIONS) & {"neutral", "thinking", "sleepy", "wink", "listening", "speaking"}
    for name in SPEECH_EMOTIONS:
        exp = EXPRESSIONS[name]
        assert exp.action_s is None, name
        assert exp.left.shape != "arc_down" and exp.right.shape != "arc_down", name  # 睡著的閉眼弧
        assert max(exp.left.upper, exp.right.upper) < EXPRESSIONS["sleepy"].left.upper, name  # 比想睡的半閉眼更開
        assert speech_emotion_ok(name)
    assert not speech_emotion_ok("low_battery") and not speech_emotion_ok("speaking")
