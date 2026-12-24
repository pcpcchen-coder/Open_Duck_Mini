"""用說的叫鴨子轉頭（使用者 2026-12-24，整合線轉述）：

- 「停 10 秒，期間不跟著說話的人轉」：look 停留到位後 `head.look_hold_s`（預設 10 s），之後才交還。
- 「可以，最多到左右 45°」：對話中的 look 不受接手視窗（±15°）限制，只受各軸上下限；對話外視窗照舊。

身體是 MockBody、聲音方位是合成的（mock），**不是實機驗證**。
"""
import json
import math

import pytest
from conftest import make_harness

from duckd.core import LOOK_HOLD_DEFAULT_S
from duckd.limits import Limits
from duckd.percept import PerceptInput

D = math.radians
WIN15 = Limits(head_window=D(15))


def sound(deg):
    return json.dumps({"v": 1, "kind": "sound", "frame": "body", "bearing_yaw_rad": D(deg), "bearing_pitch_rad": 0.0,
                       "distance_m": None, "confidence": 0.8, "t_ms": 0, "mock": True}).encode()


STATUS = json.dumps({"v": 1, "kind": "status", "source": "sound", "ok": True, "mock": True, "detail": ""}).encode()


class Rig:
    def __init__(self, limits=WIN15):
        self.t = [100.0]
        self.p = PerceptInput(lambda: self.t[0])
        self.h = make_harness(percept=self.p, limits=limits)
        self.p.feed(STATUS)

    def presence(self, state, **kw):
        assert self.h.cmd("presence", {"state": state, **kw})["status"] == "accepted"

    def run(self, seconds, voice_deg=None):
        for i in range(round(seconds / 0.02)):
            self.t[0] = self.h.t
            if i % 25 == 0:
                self.p.feed(STATUS)
            if voice_deg is not None and i % 5 == 0:
                self.p.feed(sound(voice_deg))
            self.h.run(0.02)

    def look(self, params, duration=1.0):
        # 照 nous_adapter 的做法：ttl＝到位時間＋1 秒
        return self.h.cmd("look", {**params, "duration_s": duration}, ttl_ms=round(duration * 1000) + 1000)

    def yaw(self):
        return self.h.body.head["head_yaw"]


def test_default_hold_is_ten_seconds():
    assert LOOK_HOLD_DEFAULT_S == 10.0
    assert make_harness().core.settings_applied()["head.look_hold_s"] == 10.0


def test_look_to_the_right_in_conversation_reaches_40_degrees_past_the_window():
    r = Rig()
    r.presence("listening")
    r.run(1.0)
    ack = r.look({"head_yaw": D(-40)}, duration=1.5)
    assert ack["status"] == "accepted", ack
    assert ack["applied"]["head_yaw"] == pytest.approx(D(-40), abs=1e-4)
    assert not ack.get("clamped")
    assert ack["applied"]["hold_s"] == pytest.approx(LOOK_HOLD_DEFAULT_S)  # 到位後停幾秒
    r.run(2.0)
    assert r.yaw() == pytest.approx(D(-40), abs=0.01)


def test_conversation_look_is_still_clamped_to_the_45_degree_limit():
    r = Rig()
    r.presence("listening")
    r.run(1.0)
    ack = r.look({"head_yaw": D(-80)}, duration=2.0)
    assert ack["status"] == "accepted"
    assert ack["clamped"] is True
    assert ack["applied"]["head_yaw"] == pytest.approx(D(-45), abs=1e-4)


def test_look_outside_conversation_keeps_the_window():
    r = Rig()
    r.presence("idle")
    r.run(1.0)
    ack = r.look({"head_yaw": D(-40)}, duration=1.5)
    assert ack["status"] == "accepted"
    assert ack["clamped"] is True
    assert ack["applied"]["head_yaw"] == pytest.approx(D(-15), abs=1e-3)


def test_head_stays_for_the_hold_and_ignores_the_speaker_then_hands_back():
    """叫它看右邊 30°，人在左邊 +30° 繼續講話：停留 10 秒內頭不轉向人，之後才轉回去。"""
    r = Rig()
    r.presence("listening")
    r.run(1.0)
    assert r.look({"head_yaw": D(-30)}, duration=1.0)["status"] == "accepted"
    r.run(1.0 + LOOK_HOLD_DEFAULT_S - 0.5, voice_deg=30)
    assert r.yaw() == pytest.approx(D(-30), abs=0.01)
    assert r.h.core.head_hold["kind"] == "look"
    r.run(6.0, voice_deg=30)
    assert r.h.core.head_hold is None
    assert r.yaw() > D(-15)  # 交還給對話：回到接手視窗裡、往說話的人轉


def test_hold_length_follows_the_setting():
    r = Rig()
    r.h.core.apply_settings({"head.look_hold_s": 4})
    assert r.h.core.settings_applied()["head.look_hold_s"] == 4.0
    r.presence("listening")
    r.run(1.0)
    ack = r.look({"head_yaw": D(-30)}, duration=1.0)
    assert ack["status"] == "accepted"
    assert ack["applied"]["hold_s"] == pytest.approx(4.0)
    r.run(1.0 + 4.0 + 0.3)
    assert r.h.core.head_hold is None


@pytest.mark.parametrize("value,expected", [(1, 3.0), (999, 60.0), (True, 10.0), (float("nan"), 10.0)])
def test_hold_setting_is_bounded(value, expected):
    h = make_harness()
    h.core.apply_settings({"head.look_hold_s": value})
    assert h.core.look_hold_s == expected


def test_newer_look_replaces_the_hold():
    """最後指令優先：停留中再叫它看左邊，就轉過去，停留從新的那筆重算。"""
    r = Rig()
    r.presence("listening")
    r.run(1.0)
    assert r.look({"head_yaw": D(-30)})["status"] == "accepted"
    r.run(3.0)
    assert r.look({"head_yaw": D(30)}, duration=2.0)["status"] == "accepted"
    r.run(3.0)
    assert r.yaw() == pytest.approx(D(30), abs=0.01)
    r.run(LOOK_HOLD_DEFAULT_S - 2.0)
    assert r.h.core.head_hold["kind"] == "look"


def test_gesture_replaces_the_look_hold():
    r = Rig(limits=Limits())
    r.presence("listening")
    r.run(1.0)
    assert r.look({"head_yaw": D(-20)})["status"] == "accepted"
    r.run(2.0)
    ack = r.h.cmd("gesture", {"name": "nod"}, ttl_ms=3000)
    assert ack["status"] == "accepted", ack
    assert r.h.core.head_hold["kind"] == "gesture"
