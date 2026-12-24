"""眼睛平時／休息時的幀率（eyes.fps／eyes.fps_rest，2026-12-24 使用者要求）。

- 休息中＝休息時段，而且沒有對話（含本機喚醒對話的尾巴）、沒有任務（用說的出發、履帶、走路、看路）。
- 快沒電警示與指定表情（失敗表情、預覽、這段話的情緒）播放時照平時的幀率，播完回到休息的。
- 沒有眼睛渲染時不回報已生效。

眼睛是真的渲染程式但沒接螢幕（虛擬面板），喚醒詞是合成的 UDP 資料（mock），身體是 MockBody。只到單元測試層級，
沒有量耗電，也沒有在 Pi 上看過實際幀率。
"""
import math

import pytest
from conftest import make_harness
from test_awake import wall_at
from test_wake import wake

from duckd.awake import AwakeSchedule
from duckd.body import MockBody
from duckd.core import LOCAL_CONV_TAIL_S
from duckd.eyes_out import FPS_REST_DEFAULT, EyesOutput
from duckd.eyes_proc import EyesProcess
from duckd.percept import PerceptInput


class Clock:
    """把 EyesOutput 的時間換成測試控制的（插播到期用）。"""

    def __init__(self, eyes):
        self.now = 0.0
        eyes._t = lambda: self.now


# ------------------------------------------------------------ EyesOutput 這一層
def test_defaults_and_clamp():
    e = EyesOutput(None, fps=15)
    assert e.fps_rest == FPS_REST_DEFAULT == 5.0
    e.set_fps_rest(1)
    assert e.fps_rest == 2.0  # 下限 2（感知要眼睛心跳 ≤ 1 秒，見 FPS_RANGE 的說明）
    e.set_fps_rest(99)
    assert e.fps_rest == 20.0
    e.set_fps(1)
    assert e.fps == 2.0


def test_effective_fps_follows_resting():
    e = EyesOutput(None, fps=15)
    e.set_fps_rest(4)
    assert e.effective_fps() == 15 and e.stats()["fps_mode"] == "normal"
    e.set_resting(True)
    assert e.effective_fps() == 4
    st = e.stats()
    assert (st["fps_mode"], st["fps_target"], st["fps_normal"], st["fps_rest"]) == ("rest", 4, 15, 4)
    e.set_resting(False)
    assert e.effective_fps() == 15


def test_alert_plays_at_normal_fps_then_back_to_rest():
    e = EyesOutput(None, fps=15)
    c = Clock(e)
    e.set_fps_rest(3)
    e.set_resting(True)
    e.show_alert("low_battery", 5.0)
    assert e.effective_fps() == 15 and not e.rest_fps_active()
    c.now = 5.1
    assert e.effective_fps() == 3


@pytest.mark.parametrize("kind", ["timed", "speech", "forever"])
def test_expression_override_plays_at_normal_fps(kind):
    e = EyesOutput(None, fps=12)
    c = Clock(e)
    e.set_resting(True)
    if kind == "timed":
        e.express("confused", 2.0, source="local")  # 失敗表情、預覽都是有時限的指定表情
    elif kind == "speech":
        e.express("happy", None, until="speech_end", speaking=True)
    else:
        e.express("happy", None)
    assert e.effective_fps() == 12
    if kind == "timed":
        c.now = 2.1
        assert e.effective_fps() == FPS_REST_DEFAULT
    e.clear_express()
    assert e.effective_fps() == FPS_REST_DEFAULT


def test_child_snapshot_carries_rest_decision():
    """眼睛子行程：父行程把「要不要用休息幀率」（已經算進插播）跟著快照送過去，子行程照用。"""
    parent = EyesProcess(None, fps=15)
    Clock(parent)
    parent.set_fps_rest(6)
    parent.set_resting(True)
    snap = parent.snapshot()
    assert (snap["fps"], snap["fps_rest"], snap["resting"]) == (15, 6, True)
    child = EyesOutput(None, fps=15)
    child.apply_snapshot(snap)
    assert child.effective_fps() == 6
    parent.show_alert("low_battery", 5.0)  # 插播中：父行程送 resting False，子行程用平時的
    child.apply_snapshot(parent.snapshot())
    assert parent.snapshot()["resting"] is False and child.effective_fps() == 15


# ------------------------------------------------------------ duckd：套用設定與休息判斷
class Rig:
    def __init__(self, hour=2, eyes=True):
        self.t = [100.0]
        self.p = PerceptInput(lambda: self.t[0])
        body = MockBody(start={"neck_pitch": math.radians(-58), "head_pitch": math.radians(-33)})
        self.eyes = EyesOutput(None, fps=15) if eyes else None
        self.h = make_harness(body=body, percept=self.p, engage=False, eyes=self.eyes)
        self.h.core.awake = AwakeSchedule(wall=wall_at(hour), synced=lambda: True)
        self.core = self.h.core

    def feed(self, data):
        self.t[0] = self.h.t
        self.p.feed(data)

    def run(self, s):
        self.h.run(s)
        self.t[0] = self.h.t


def test_settings_apply_live_and_report_applied():
    r = Rig()
    applied = r.core.apply_settings({"eyes.fps": 10, "eyes.fps_rest": 3})
    assert (applied["eyes.fps"], applied["eyes.fps_rest"]) == (10, 3)
    assert (r.eyes.fps, r.eyes.fps_rest) == (10, 3)
    applied = r.core.apply_settings({"eyes.fps_rest": 1})  # 夾到下限，回報的是實際在用的
    assert applied["eyes.fps_rest"] == 2
    r.core.apply_settings({"eyes.fps_rest": True})  # 型別不對不套用
    assert r.eyes.fps_rest == 2


def test_no_eyes_does_not_report_applied():
    r = Rig(eyes=False)
    applied = r.core.apply_settings({"eyes.fps": 10, "eyes.fps_rest": 3})
    assert "eyes.fps" not in applied and "eyes.fps_rest" not in applied


def test_rest_period_idle_uses_rest_fps_daytime_does_not():
    r = Rig(hour=2)
    r.core.apply_settings({"eyes.fps": 15, "eyes.fps_rest": 4})
    r.run(0.5)
    assert r.eyes.effective_fps() == 4
    d = Rig(hour=12)
    d.core.apply_settings({"eyes.fps": 15, "eyes.fps_rest": 4})
    d.run(0.5)
    assert d.eyes.effective_fps() == 15


def test_period_switch_is_live():
    r = Rig(hour=2)
    r.run(0.5)
    assert r.eyes.effective_fps() == FPS_REST_DEFAULT
    r.core.awake = AwakeSchedule(wall=wall_at(12), synced=lambda: True)  # 時間到了醒著時段
    r.run(0.2)
    assert r.eyes.effective_fps() == 15
    r.core.awake = AwakeSchedule(wall=wall_at(23, 30), synced=lambda: True)
    r.run(0.2)
    assert r.eyes.effective_fps() == FPS_REST_DEFAULT


def test_unsynced_clock_counts_as_rest():
    r = Rig(hour=12)
    r.core.awake = AwakeSchedule(wall=wall_at(12), synced=lambda: False)  # 不知道幾點＝休息時段（和頭部一致）
    r.run(0.5)
    assert r.eyes.effective_fps() == FPS_REST_DEFAULT


def test_local_wake_at_night_uses_normal_fps_then_returns_after_tail():
    r = Rig(hour=2)
    r.run(0.5)
    assert r.eyes.effective_fps() == FPS_REST_DEFAULT
    r.feed(wake())
    r.run(0.5)
    assert r.eyes.effective_fps() == 15  # 半夜被叫醒：平時的幀率
    r.h.cmd("presence", {"state": "listening"})
    r.run(2.0)
    assert r.eyes.effective_fps() == 15
    r.h.cmd("presence", {"state": "idle"})  # 對話結束
    r.run(LOCAL_CONV_TAIL_S - 5)
    assert r.eyes.effective_fps() == 15  # 尾巴內還算同一段對話
    r.run(10.0)
    assert r.eyes.effective_fps() == FPS_REST_DEFAULT


def test_nous_conversation_at_night_uses_normal_fps_while_active():
    r = Rig(hour=2)
    r.h.cmd("presence", {"state": "speaking"})
    r.run(0.5)
    assert r.eyes.effective_fps() == 15
    r.h.cmd("presence", {"state": "idle"})
    r.run(0.5)
    assert r.eyes.effective_fps() == FPS_REST_DEFAULT


@pytest.mark.parametrize("task", ["mission", "tracks", "walk", "nav_look"])
def test_tasks_at_night_use_normal_fps(task, monkeypatch):
    r = Rig(hour=2)
    if task == "mission":
        monkeypatch.setattr(r.core.missions, "active", lambda: True)
    elif task == "tracks":
        monkeypatch.setattr(type(r.core), "tracks_active", lambda self: True)
    elif task == "walk":
        r.core.walk = type("W", (), {"state": "walking", "step": lambda self, now: None, "forward_estop": lambda *a: None})()
    else:
        monkeypatch.setattr(type(r.core), "_nav_requested", lambda self, now: True)
    r.run(0.3)
    assert r.eyes.effective_fps() == 15


def test_low_battery_alert_at_night_plays_at_normal_fps():
    """快沒電插播（duckd 的 _battery_step 照電壓觸發，和 test_low_battery 同一條路）：插播的 5 秒用平時的幀率。"""
    r = Rig(hour=2)
    r.core.engage(r.h.t)  # 讀得到舵機電壓才會觸發
    r.h.body.voltage_v = 7.0
    seen = set()
    for _ in range(int(130 / 0.5)):
        r.run(0.5)
        seen.add((r.eyes.alert, r.eyes.effective_fps()))
    assert ("low_battery", 15) in seen  # 插播中：平時的
    assert (None, FPS_REST_DEFAULT) in seen  # 插播之間：休息的
    assert ("low_battery", FPS_REST_DEFAULT) not in seen
