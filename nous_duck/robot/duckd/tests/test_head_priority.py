"""頭部的優先順序：look 與具名動作在停留時間結束前，不被對話小動作、轉向說話的人、說話點頭蓋掉。

重現 2026-11-29 的實機診斷（docs/validation/duck-voice-command-diagnosis-2026-11-29.md）：
Nous 送 `look`（ttl＝到位時間＋1 秒）之後馬上開始說話（presence thinking → speaking），
舊版 duckd 在 presence 一變就把對話小動作打開，頭被拉回正面，Nous 回讀是 unconfirmed。

身體是 MockBody、聲音方位是合成的（mock），**不是實機驗證**。
"""
import json
import math

import pytest
from conftest import make_harness

from duckd.core import LOOK_HOLD_DEFAULT_S as LOOK_HOLD_S
from duckd.percept import PerceptInput

D = math.radians


def sound(deg):
    return json.dumps({"v": 1, "kind": "sound", "frame": "body", "bearing_yaw_rad": D(deg), "bearing_pitch_rad": 0.0,
                       "distance_m": None, "confidence": 0.8, "t_ms": 0, "mock": True}).encode()


STATUS = json.dumps({"v": 1, "kind": "status", "source": "sound", "ok": True, "mock": True, "detail": ""}).encode()


class Rig:
    def __init__(self):
        self.t = [100.0]
        self.p = PerceptInput(lambda: self.t[0])
        self.h = make_harness(percept=self.p)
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

    def head(self, name):
        return self.h.body.head[name]


def nous_look(r, params, duration=0.8):
    """照 nous_adapter 的做法送 look：ttl＝到位時間＋1 秒。"""
    ack = r.h.cmd("look", {**params, "duration_s": duration}, ttl_ms=round(duration * 1000) + 1000)
    assert ack["status"] == "accepted", ack
    return ack


def test_look_survives_presence_change_to_speaking():
    """診斷的情況：look 抬頭之後 Nous 開始說話 → 頭要留在抬頭，直到停留時間結束。"""
    r = Rig()
    r.presence("thinking")
    r.run(1.0)
    nous_look(r, {"head_pitch": 0.25})
    r.run(0.3)
    r.presence("speaking", speech_level=0.6)  # Nous 回話：「好，我抬頭」
    for _ in range(20):  # 說話點頭要有 speech_level 才會動：持續送
        r.presence("speaking", speech_level=0.6)
        r.run(0.1)
    assert r.head("head_pitch") == pytest.approx(0.25, abs=0.01)  # 1.8 s 後（Nous 回讀的時間點）還在抬頭
    assert r.h.core.head_hold["kind"] == "look"


def test_look_hands_back_to_presence_after_hold():
    r = Rig()
    r.presence("listening")
    r.run(1.0)
    nous_look(r, {"head_pitch": 0.25})
    r.presence("speaking")
    r.run(0.8 + LOOK_HOLD_S + 1.5)  # 停留結束後再給回正的時間
    assert r.h.core.head_hold is None
    assert r.head("head_pitch") < 0.15  # 交還給對話小動作（說話的姿勢不是抬頭 0.25）


def test_voice_follow_does_not_take_head_during_look():
    """在聽時聲音在右邊 −30°，但使用者剛叫鴨子看左邊：停留期間頭留在左邊。"""
    r = Rig()
    r.presence("listening")
    r.run(1.0)
    nous_look(r, {"head_yaw": D(35)}, duration=1.2)
    r.run(1.2 + LOOK_HOLD_S - 0.3, voice_deg=-30)
    assert r.head("head_yaw") == pytest.approx(D(35), abs=0.01)
    r.run(5.0, voice_deg=-30)  # 停留結束後才轉向說話的人（先回對話姿勢、停穩 1 秒丟掉舵機聲，再轉）
    assert r.head("head_yaw") == pytest.approx(D(-30), abs=0.03)


def test_wake_word_during_look_does_not_take_head():
    r = Rig()
    r.presence("idle")
    r.run(0.5)
    nous_look(r, {"head_pitch": 0.2})
    r.h.core._set_presence("wake", None, r.h.t)  # 本機喚醒也只改狀態，不搶頭
    r.run(1.5)
    assert r.head("head_pitch") == pytest.approx(0.2, abs=0.01)


def test_gesture_survives_presence_change_and_then_hands_back():
    r = Rig()
    r.presence("thinking")
    r.run(0.5)
    ack = r.h.cmd("gesture", {"name": "nod"})
    assert ack["status"] == "accepted", ack
    r.presence("speaking", speech_level=0.6)
    r.run(0.3)
    assert r.h.core.player.active  # presence 變了，動作照樣播
    r.run(6.0)
    done = r.h.events("gesture_done")
    assert done and done[-1]["data"]["completed"] is True
    assert r.h.core.head_hold is None


def test_stop_always_wins_over_look_hold():
    r = Rig()
    r.presence("listening")
    nous_look(r, {"head_pitch": 0.25}, duration=2.0)
    r.run(0.5)
    assert r.h.cmd("stop")["status"] == "accepted"
    assert r.h.core.head_hold is None
    p = r.head("head_pitch")
    r.run(1.0)
    assert r.head("head_pitch") == pytest.approx(p, abs=0.02)  # 停在原地，沒有繼續往上


def test_newer_look_replaces_older_hold():
    r = Rig()
    r.presence("listening")
    nous_look(r, {"head_yaw": D(30)})
    r.run(0.5)
    nous_look(r, {"head_yaw": D(-30)}, duration=2.5)
    r.presence("speaking")
    r.run(3.0)
    assert r.head("head_yaw") == pytest.approx(D(-30), abs=0.01)


def test_track_command_replaces_look_hold():
    r = Rig()
    r.presence("listening")
    nous_look(r, {"head_pitch": 0.2})
    assert r.h.cmd("track", {"target": "sound"})["status"] == "accepted"
    assert r.h.core.head_hold is None


def test_link_lost_clears_hold():
    r = Rig()
    r.presence("listening")
    nous_look(r, {"head_pitch": 0.2})
    r.h.heartbeats = False
    r.run(2.5)
    assert r.h.core.head_hold is None


# ------------------------------------------------------------ 本機 look（duckd-ctl look，量測與試播用）
from duckd.localctl import handle  # noqa: E402


def local(r, **fields):
    return handle(r.h.core, None, {"cmd": "look", **fields}, now=r.h.t)


def test_local_look_moves_and_holds_against_presence():
    r = Rig()
    r.presence("listening")
    rep = local(r, targets_deg={"head_pitch": 10}, hold_s=2.0)
    assert rep["ok"] and rep["goal_deg"] == {"head_pitch": 10.0} and not rep["clamped"]
    r.presence("speaking")
    r.run(0.2 + rep["reach_s"] + 1.5)
    assert r.head("head_pitch") == pytest.approx(D(10), abs=0.01)
    r.run(2.5)
    assert r.h.core.head_hold is None  # 停留結束交還


def test_local_look_clamps_and_reports_bounds():
    r = Rig()
    rep = local(r, targets_deg={"head_pitch": 40}, hold_s=1.0)
    assert rep["ok"] and rep["clamped"]
    assert rep["goal_deg"]["head_pitch"] == pytest.approx(math.degrees(0.3), abs=0.2)  # ADR-0009 §2.5 上限
    assert rep["bounds_deg"]["head_pitch"][1] == pytest.approx(math.degrees(0.3), abs=0.2)


def test_local_look_needs_engaged_head_and_refuses_on_estop():
    r = Rig()
    r.h.core.local_estop("test", r.h.t)
    rep = local(r, targets_deg={"head_pitch": 5})
    assert not rep["ok"] and rep["error"].startswith("estop_latched")
    h2 = make_harness(engage=False)
    rep = handle(h2.core, None, {"cmd": "look", "targets_deg": {"head_pitch": 5}}, now=h2.t)
    assert not rep["ok"] and "not engaged" in rep["error"]


def test_local_look_rejects_leg_joints_and_bad_input():
    r = Rig()
    assert not local(r, targets_deg={"left_knee": 5})["ok"]
    assert not local(r, targets_deg={})["ok"]
    assert not local(r, targets_deg={"head_pitch": "up"})["ok"]


def test_local_look_works_without_nous_lease():
    r = Rig()
    r.h.heartbeats = False
    r.run(2.5)  # 租約斷了
    rep = local(r, targets_deg={"head_pitch": 8}, hold_s=1.0)
    assert rep["ok"], rep
    r.run(1.5)
    assert r.head("head_pitch") == pytest.approx(D(8), abs=0.01)
