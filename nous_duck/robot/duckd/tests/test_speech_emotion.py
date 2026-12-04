"""說話時的情緒表情（ADR-0023）：express 的 until=speech_end 撐過「開始說話」、說完回到對話狀態的表情。

驗證層級：單元測試（假的 duck-link 對端、虛擬眼睛；沒有實體螢幕、沒有真的 Nous）。
"""
import time

import numpy as np
from conftest import make_harness

from duckd.eyes_out import SPEECH_CAP_S, EyesOutput


def _speech(h, expression, **extra):
    return h.cmd("express", {"expression": expression, "until": "speech_end", **extra})


def test_hello_lists_speech_emotions_only_with_eyes():
    h = make_harness(eyes=EyesOutput(None))
    hello = h.sent[0]
    assert hello["speech_emotions"][:5] == ["happy", "joy", "love", "sad", "sorry"]
    assert set(hello["speech_emotions"]) <= set(hello["expressions"])
    assert "speech_emotions" not in make_harness().sent[0]  # 沒有眼睛就不宣稱


def test_emotion_sent_while_thinking_survives_the_start_of_speech_and_ends_with_it():
    """模型在「想」的時候決定情緒、聲音接著才開始播：以前 presence 一變就清掉，現在撐到說完。"""
    eyes = EyesOutput(None)
    h = make_harness(eyes=eyes)
    h.cmd("presence", {"state": "thinking"})
    ack = _speech(h, "sorry")
    assert ack["status"] == "accepted" and ack["applied"] == {"expression": "sorry", "until": "speech_end"}
    assert eyes.expression == "sorry"
    h.cmd("presence", {"state": "working"})  # 中間去做事（工具）還是等著說
    assert eyes.expression == "sorry"
    h.cmd("presence", {"state": "speaking", "speech_level": 0.5})
    h.tick()
    assert eyes.expression == "sorry"
    assert h.cmd("status")["data"]["expression"] == "sorry"  # Nous 的回讀看得到
    h.cmd("presence", {"state": "listening"})  # 說完
    h.tick()
    assert eyes.expression == "listening"
    assert h.core.speech_emotions_received == 1


def test_each_sentence_replaces_the_previous_emotion_and_short_hold_returns_to_speaking_face():
    eyes = EyesOutput(None)
    h = make_harness(eyes=eyes)
    h.cmd("presence", {"state": "speaking", "speech_level": 0.4})
    _speech(h, "happy")
    assert eyes.expression == "happy"
    _speech(h, "surprised", duration_s=0.15)  # 下一句；Nous 估計這句說多久
    assert eyes.expression == "surprised"
    time.sleep(0.2)
    assert eyes.expression == "speaking"  # 這句說完、下一句沒有情緒：回到「說話」表情（虹膜跟著音量亮）
    h.cmd("presence", {"state": "listening"})
    assert eyes.expression == "listening"


def test_emotion_already_speaking_ends_when_speech_ends():
    eyes = EyesOutput(None)
    h = make_harness(eyes=eyes)
    h.cmd("presence", {"state": "speaking"})
    _speech(h, "love")
    h.cmd("presence", {"state": "thinking"})  # 說完一段、模型又在想：這段話的情緒結束
    assert eyes.expression == "thinking"


def test_emotion_without_speech_is_dropped_when_the_turn_goes_elsewhere():
    """模型決定了情緒、但回話被取消（沒開口就回到聽）：不留著。"""
    eyes = EyesOutput(None)
    h = make_harness(eyes=eyes)
    h.cmd("presence", {"state": "thinking"})
    _speech(h, "happy")
    h.cmd("presence", {"state": "listening"})
    assert eyes.expression == "listening"
    h.cmd("presence", {"state": "thinking"})
    _speech(h, "sad")
    h.cmd("presence", {"state": "idle"})
    assert eyes.expression == "neutral"


def test_link_lost_clears_the_speech_emotion():
    eyes = EyesOutput(None)
    h = make_harness(eyes=eyes)
    h.cmd("presence", {"state": "speaking"})
    _speech(h, "proud")
    h.heartbeats = False
    h.run(2.0)
    assert eyes.expression == "neutral"


def test_speech_emotion_rules():
    eyes = EyesOutput(None)
    h = make_harness(eyes=eyes)
    # 不是說話情緒的社交表情（例如 thinking、wink）不能用 until；本機狀態表情本來就叫不出來
    for name in ("thinking", "wink", "neutral"):
        ack = _speech(h, name)
        assert ack["status"] == "rejected" and ack["reason"] == "unsupported", name
    assert _speech(h, "low_battery")["reason"] == "unsupported"
    assert _speech(h, "no_such_face")["reason"] == "unknown_name"
    # 沒有 duration_s：鴨子自己封頂
    _speech(h, "happy")
    assert eyes._override[1] - eyes._t() <= SPEECH_CAP_S + 0.01
    _speech(h, "happy", duration_s=60)
    assert eyes._override[1] - eyes._t() <= SPEECH_CAP_S + 0.01
    # 沒有眼睛：照舊回 unsupported
    assert make_harness().cmd("express", {"expression": "happy", "until": "speech_end"})["reason"] == "unsupported"


def test_timed_express_survives_the_reply_that_announces_it():
    """「眼睛給我愛心」：模型叫 express（5 秒）、接著說「好」。以前 speaking 一開始就把愛心清掉。"""
    eyes = EyesOutput(None)
    h = make_harness(eyes=eyes)
    h.cmd("presence", {"state": "thinking"})
    h.cmd("express", {"expression": "love", "duration_s": 5})
    for state in ("speaking", "listening", "thinking"):
        h.cmd("presence", {"state": state})
        assert eyes.expression == "love", state
    h.cmd("presence", {"state": "idle"})  # 對話結束就清掉
    assert eyes.expression == "neutral"
    # 沒有時限的照舊：對話狀態一變就清掉
    h.cmd("presence", {"state": "listening"})
    h.cmd("express", {"expression": "curious"})
    h.cmd("presence", {"state": "thinking"})
    assert eyes.expression == "thinking"


def test_frames_follow_the_emotions_through_a_reply():
    """畫面也跟著換：每一步渲染出的眼睛和上一步不同，最後回到「聽」的那張。"""
    eyes = EyesOutput(None)
    h = make_harness(eyes=eyes)
    h.cmd("presence", {"state": "listening"})
    listening = eyes.render_once()[0]
    shots = []
    h.cmd("presence", {"state": "thinking"})
    _speech(h, "happy")
    h.cmd("presence", {"state": "speaking", "speech_level": 0.6})
    for name in ("happy", "sorry", "surprised"):
        if name != "happy":
            _speech(h, name)
        eyes._anim._t_set = -10.0  # 跳過 0.22 秒的過場，直接比穩定的表情
        shots.append(eyes.render_once()[0])
        assert eyes.expression == name
    h.cmd("presence", {"state": "listening"})
    eyes._anim._t_set = -10.0
    back = eyes.render_once()[0]
    for a, b in zip(shots, shots[1:]):
        assert not np.array_equal(a, b)
    assert not np.array_equal(shots[-1], back)
    assert eyes.expression == "listening" and back.shape == listening.shape
