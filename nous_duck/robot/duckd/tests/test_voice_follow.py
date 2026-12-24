"""對話中轉向說話的人（ADR-0014 補充 §E）：Nous 不必送 `track`，duckd 在「在聽」時自己跟著聲音轉頭。

聲音方位全部是測試合成的（mock），身體是 MockBody，**不是實機驗證**。
"""
import json
import math

import pytest
from conftest import make_harness

from duckd.percept import PerceptInput

D = math.radians


def datagram(deg, frame="body"):
    return json.dumps({"v": 1, "kind": "sound", "frame": frame, "bearing_yaw_rad": D(deg), "bearing_pitch_rad": 0.0,
                       "distance_m": None, "confidence": 0.8, "t_ms": 0, "mock": True}).encode()


STATUS = json.dumps({"v": 1, "kind": "status", "source": "sound", "ok": True, "mock": True, "detail": ""}).encode()


class Rig:
    def __init__(self, **settings):
        self.t = [100.0]
        self.p = PerceptInput(lambda: self.t[0])
        self.h = make_harness(percept=self.p)
        if settings:
            self.h.core.apply_settings(settings)
        self.p.feed(STATUS)

    def presence(self, state):
        assert self.h.cmd("presence", {"state": state})["status"] == "accepted"

    def run(self, seconds, voice_deg=None, frame="body"):
        for i in range(round(seconds / 0.02)):
            self.t[0] = self.h.t
            if i % 25 == 0:
                self.p.feed(STATUS)
            if voice_deg is not None and i % 5 == 0:
                deg = voice_deg(self) if callable(voice_deg) else voice_deg
                self.p.feed(datagram(deg, frame))
            self.h.run(0.02)

    @property
    def yaw(self):
        return self.h.body.head["head_yaw"]


def test_turns_to_the_voice_while_listening_without_a_track_command():
    r = Rig()
    r.presence("listening")
    r.run(3.0, voice_deg=20)
    assert r.h.core.tracking == "none"  # 沒有 Nous 的 track
    assert r.yaw == pytest.approx(D(20), abs=0.02)
    assert r.h.body.head["head_roll"] == pytest.approx(0.12, abs=0.02)  # 「在聽」的歪頭照樣在
    vf = r.h.core.voice_follow
    assert vf["active"] and vf["turns"] == 1 and vf["last_bearing_deg"] == pytest.approx(20, abs=0.5)


def test_holds_direction_while_duck_thinks_or_speaks():
    """鴨子自己講話時麥克風聽到的是喇叭：不跟著轉。"""
    r = Rig()
    r.presence("listening")
    r.run(3.0, voice_deg=20)
    r.presence("speaking")
    r.run(4.0, voice_deg=-40)
    assert r.yaw == pytest.approx(D(20), abs=0.02)
    assert r.h.core.voice_follow["turns"] == 1


def test_follows_a_new_speaker_on_the_next_listening_turn():
    r = Rig()
    r.presence("listening")
    r.run(3.0, voice_deg=20)
    r.presence("speaking")
    r.run(2.0)
    r.presence("listening")
    r.run(4.0, voice_deg=-25)
    assert r.yaw == pytest.approx(D(-25), abs=0.02)
    assert r.h.core.voice_follow["turns"] == 2


def test_quiet_does_not_recenter_during_conversation():
    r = Rig()
    r.presence("listening")
    r.run(3.0, voice_deg=25)
    r.run(12.0)  # 比 recenter_s（8 s）久的安靜
    assert r.yaw == pytest.approx(D(25), abs=0.02)


def test_conversation_end_recenters_and_ignores_voices():
    r = Rig()
    r.presence("listening")
    r.run(3.0, voice_deg=25)
    r.presence("idle")
    r.run(3.0, voice_deg=-30)  # 例如電視
    assert abs(r.yaw) < 0.02
    assert not r.h.core.voice_follow["active"]


@pytest.mark.parametrize("key", ["features.track_sound", "features.presence_head_motion"])
def test_switched_off_in_settings_does_not_turn(key):
    r = Rig(**{key: False})
    r.presence("listening")
    r.run(3.0, voice_deg=25)
    assert abs(r.yaw) < 0.02
    assert r.h.core.voice_follow["turns"] == 0


def test_no_source_no_turn():
    r = Rig()
    r.presence("listening")
    for _ in range(int(7.0 / 0.02)):  # 來源（duck-doa）不再回報存活：5 s 後視為不在
        r.t[0] = r.h.t
        r.h.run(0.02)
    r.p.feed(datagram(25))
    r.p.feed(datagram(25))
    r.h.run(2.0)
    assert abs(r.yaw) < 0.02


def test_head_mounted_mic_converges_without_overshoot():
    """麥克風在頭上：人固定在身體左前方 30°，麥克風看到的是「人 − 頭的 yaw」。"""
    r = Rig()
    r.presence("listening")
    person = D(30)
    r.run(6.0, voice_deg=lambda rig: math.degrees(person - rig.yaw), frame="head")
    assert r.yaw == pytest.approx(person, abs=0.03)
    yaws = [s["head_yaw"] for s in r.h.body.setpoints[-100:]]
    assert max(yaws) - min(yaws) < 1e-6  # 轉到之後不再抖


def test_turn_basis_is_logged_without_changing_the_decision(caplog):
    """查「聽聲轉頭左右來回」（2026-12-24 實機）用的紀錄：每次轉頭憑什麼。"""
    caplog.set_level("INFO", logger="duckd.core")
    r = Rig()
    assert r.h.core.voice_follow["last_basis"] is None
    assert r.h.cmd("presence", {"state": "speaking", "speech_level": 0.5})["status"] == "accepted"
    r.run(1.0)
    r.presence("listening")
    r.run(4.0, voice_deg=20, frame="head")
    vf = r.h.core.voice_follow
    assert vf["turns"] >= 1
    line = [m for m in caplog.messages if m.startswith("轉頭依據：")][0]
    b = json.loads(line.split("：", 1)[1])
    assert b["heard_deg"] == pytest.approx(20, abs=0.1) and b["frame"] == "head"
    assert b["head_yaw_deg"] is not None and b["n"] >= 2 and b["confidence"] == 0.8
    assert 0 <= b["listening_s"] < 4.0
    assert b["speech_level_ago_s"] == pytest.approx(b["listening_s"] + 1.0, abs=0.1)
    assert b["head_still_s"] is None or b["head_still_s"] >= r.h.core.sound.cfg.settle_s - 1e-6
    assert sum(m.startswith("轉頭依據：") for m in caplog.messages) == vf["turns"]


# ---- 在家充電時忽略背後的聲音（使用者 2026-12-24）。充電狀態直接設（mock），插座報告的判斷在 test_dock_plug.py
def docked(charging, **settings):
    r = Rig(**settings)
    r.h.core._dock_step = lambda now: None  # 不讓插座判斷蓋掉下面設的值
    r.h.core.docked_charging = charging
    r.presence("listening")
    return r


@pytest.mark.parametrize("frame", ["body", "head"])
def test_charging_ignores_the_tv_behind(frame):
    r = docked(True)
    r.run(4.0, voice_deg=170, frame=frame)
    r.run(4.0, voice_deg=-170, frame=frame)
    vf = r.h.core.voice_follow
    assert abs(r.yaw) < 0.02 and vf["turns"] == 0 and vf["ignored_behind"] > 0


def test_charging_still_turns_to_someone_in_front():
    r = docked(True)
    r.run(3.0, voice_deg=170)
    r.run(3.0, voice_deg=20)
    assert r.yaw == pytest.approx(D(20), abs=0.02)


@pytest.mark.parametrize("charging,settings", [(False, {}), (None, {}), (True, {"features.ignore_behind_docked": False})])
def test_not_charging_unknown_or_switched_off_follows_as_before(charging, settings):
    r = docked(charging, **settings)
    r.run(4.0, voice_deg=170)
    assert r.yaw > D(10) and r.h.core.voice_follow["turns"] == 1


def test_setting_says_it_has_no_effect_while_charging_is_unknown():
    core = docked(None).h.core
    assert "不知道有沒有在充電" in core.settings_inactive()["features.ignore_behind_docked"]
    core.docked_charging = False
    assert "features.ignore_behind_docked" not in core.settings_inactive()
