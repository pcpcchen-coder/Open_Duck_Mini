"""表情音效的提示（ADR-0024 §2.3）：duckd 什麼時候叫 duck-voice 播。

驗證層級：單元測試（假的 duck-link 對端、虛擬眼睛、假的 duck-voice 端點；沒有喇叭）。
播不播的其他規則（總開關、靜音、對話中、夜間、節流）在 duck-voice，測試在 robot/audio/tests/test_expression_sound.py。
"""
import json
import socket

from conftest import make_harness

from duckd.eyes_out import EyesOutput
from duckd.voice_out import PresenceRelay


class FakeRelay:
    def __init__(self):
        self.cues = []
        self.states = []

    def presence(self, state, now):
        self.states.append(state)
        return True

    def expression_sound(self, sound, expression, cause):
        self.cues.append((sound, expression, cause))
        return True


def harness():
    relay = FakeRelay()
    return make_harness(eyes=EyesOutput(None), voice=relay), relay


def test_nous_express_with_a_sound_is_cued():
    h, relay = harness()
    assert h.cmd("express", {"expression": "happy"})["status"] == "accepted"
    assert h.cmd("express", {"expression": "love", "duration_s": 5})["status"] == "accepted"
    assert relay.cues == [("quack_happy", "happy", "nous_express"), ("coo_love", "love", "nous_express")]


def test_speech_emotion_is_never_cued():
    """ADR-0023 的說話情緒：每句都換表情，每句都響會蓋住說話。"""
    h, relay = harness()
    h.cmd("presence", {"state": "speaking", "speech_level": 0.4})
    for name in ("happy", "sad", "surprised"):
        assert h.cmd("express", {"expression": name, "until": "speech_end"})["status"] == "accepted"
    assert relay.cues == []


def test_expressions_without_sound_and_presence_changes_are_not_cued():
    h, relay = harness()
    h.cmd("express", {"expression": "thinking"})  # 沒有音效
    h.cmd("express", {"expression": "neutral"})
    for state in ("wake", "listening", "thinking", "speaking", "error", "idle"):  # presence 換的表情不播
        h.cmd("presence", {"state": state})
        h.tick()
    assert relay.cues == []
    h.cmd("express", {"expression": "worried"})  # Nous 叫不出代表真實狀態的表情，當然也不會有聲音
    assert relay.cues == []


def test_rejected_express_is_not_cued_and_no_relay_is_fine():
    h, relay = harness()
    assert h.cmd("express", {"expression": "no_such"})["status"] == "rejected"
    assert relay.cues == []
    h2 = make_harness(eyes=EyesOutput(None))  # 沒有 duck-voice：只換表情
    assert h2.cmd("express", {"expression": "happy"})["status"] == "accepted"


def test_sound_action_stays_unsupported_and_hello_lists_no_sounds():
    h, _ = harness()
    ack = h.cmd("sound", {"name": "quack_hello"})
    assert (ack["status"], ack["reason"]) == ("rejected", "unsupported") and "ADR-0024" in ack["detail"]
    assert h.sent[0]["sounds"] == []  # Nous 還不能點播（ADR-0024 §2.6）


def test_relay_sends_only_codes_over_loopback():
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(2)
    relay = PresenceRelay(rx.getsockname())
    assert relay.expression_sound("quack_happy", "happy", "nous_express")
    msg = json.loads(rx.recv(1024))
    assert msg == {"v": 1, "kind": "expression_sound", "sound": "quack_happy", "expression": "happy", "cause": "nous_express"}
    assert relay.stats()["sound_cues"] == 1
    relay.close()
    rx.close()
