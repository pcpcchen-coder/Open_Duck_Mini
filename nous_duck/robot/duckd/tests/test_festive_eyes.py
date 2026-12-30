"""節慶圖示（設定頁 eyes.festive，2026-12-30 使用者要求）：duckd 什麼時候顯示、什麼時候讓開。

眼睛是真的渲染程式但沒接螢幕，日期與時間是測試給的，身體是 MockBody。只到單元測試層級，沒有上鴨子。
"""
import random
import time

import pytest
from conftest import make_harness

from duckd.awake import AwakeSchedule
from duckd.eyes_out import EyesOutput
from duckd.eyes_proc import EyesProcess
from duckd.festive_eyes import GAP_S, SHOW_S, FestiveEyes


def at(y, mo, d, hh=12, mm=0):
    return time.mktime((y, mo, d, hh, mm, 0, 0, 0, -1))


# ------------------------------------------------------------ 時機
def play(f, seconds, festival="christmas", idle=True, t0=0.0, dt=0.1):
    """回傳每一次顯示的（開始, 結束）。"""
    out, on = [], None
    for k in range(int(seconds / dt)):
        t = t0 + k * dt
        shown = f.step(t, festival, idle) is not None
        if shown and on is None:
            on = t
        elif not shown and on is not None:
            out.append((on, t))
            on = None
    return out


def test_random_gaps_and_fixed_length():
    spans = play(FestiveEyes(random.Random(3)), 7200)
    assert len(spans) > 30
    assert all(SHOW_S - 0.01 <= b - a <= SHOW_S + 0.21 for a, b in spans)
    gaps = [spans[0][0]] + [b[0] - a[1] for a, b in zip(spans, spans[1:])]
    assert all(GAP_S[0] - 0.01 <= g <= GAP_S[1] + 0.21 for g in gaps)
    assert max(gaps) - min(gaps) > 60 and len({round(g) for g in gaps}) > 10  # 真的不定時


def test_no_festival_disabled_or_busy_shows_nothing():
    assert not play(FestiveEyes(random.Random(1)), 3600, festival=None)
    assert not play(FestiveEyes(random.Random(1)), 3600, idle=False)
    f = FestiveEyes(random.Random(1))
    f.enabled = False
    assert not play(f, 3600)


def until_shown(f, t=0.0):
    while f.step(t, "christmas", True) is None:
        t += 0.1
    return t


@pytest.mark.parametrize("why", ["busy", "disabled", "other_festival", "midnight"])
def test_gives_way_at_once_and_waits_a_full_gap_again(why):
    f = FestiveEyes(random.Random(2))
    t = until_shown(f) + 1.0
    if why == "disabled":
        f.enabled = False
    assert f.step(t, {"other_festival": "new_year", "midnight": None}.get(why, "christmas"), why != "busy") is None
    f.enabled = True
    assert until_shown(f, t + 0.1) - t >= GAP_S[0]


# ------------------------------------------------------------ duckd：待機條件
class Rig:
    def __init__(self, when=at(2026, 12, 30), synced=True):
        self.eyes = EyesOutput(None)
        self.when = when
        self.h = make_harness(eyes=self.eyes)
        self.core = self.h.core
        self.core.awake = AwakeSchedule(wall=lambda: self.when, synced=lambda: synced)
        self.core.festive = FestiveEyes(random.Random(1))
        self.eyes._t = lambda: self.h.t

    def soon(self):
        """讓下一次馬上到期，跑一小段，回傳現在畫的圖示。"""
        self.h.run(0.1)
        if self.core.festive._next is not None:
            self.core.festive._next = self.h.t
        self.h.run(0.1)
        return self.icon

    @property
    def icon(self):
        return self.eyes.stats()["festive_icon"]


def test_new_year_shows_from_dec_30_and_nous_still_sees_neutral():
    r = Rig()
    assert r.soon() == "festive_new_year"
    assert r.eyes.expression == "neutral" and r.core.state_fields()["expression"] == "neutral"  # 協定不變
    r.eyes.render_once()
    assert r.eyes._anim.expression == "festive_new_year"
    r.h.run(SHOW_S + 0.2)
    assert r.icon is None
    r.eyes.render_once()
    assert r.eyes._anim.expression == "neutral"


@pytest.mark.parametrize("when,want", [
    (at(2026, 12, 29), None), (at(2027, 1, 1), "festive_new_year"), (at(2027, 1, 2), None),
    (at(2026, 12, 25), "festive_christmas"), (at(2027, 2, 6), "festive_spring"),
    (at(2026, 12, 30, 23, 30), None), (at(2026, 12, 31, 5, 59), None), (at(2026, 12, 31, 6, 0), "festive_new_year"),  # 休息時段
])
def test_dates_and_rest_period(when, want):
    assert Rig(when).soon() == want


def test_unsynced_clock_never_shows():
    assert Rig(synced=False).soon() is None


def busy_presence(state):
    def f(r):
        r.h.cmd("presence", {"state": state})
    return f


def set_express(r):
    r.h.cmd("express", {"expression": "happy", "duration_s": 3})
    assert r.eyes.expression == "happy"


def battery_low(r):
    """預警中、但這一刻沒有在插播電池圖（插播是隔一陣子才一次）。"""
    r.core._battery_step = lambda *a: None
    r.core.battery = type("B", (), {"level": "warn", "__getattr__": lambda self, n, real=r.core.battery: getattr(real, n)})()


def walking(r):
    real, r.core.walk = r.core.walk, type("W", (), {"state": "walking"})()
    try:
        assert r.core._on_task(r.h.t)
    finally:
        r.core.walk = real
    r.core._on_task = lambda now: True


BUSY = {
    **{s: busy_presence(s) for s in ("wake", "listening", "thinking", "speaking", "working", "error", "sleeping")},
    "express": set_express,
    "local_preview": lambda r: r.eyes.express("joy", 5.0, source="local"),
    "battery_alert": lambda r: r.eyes.show_alert("worried", 5.0),
    "battery_low": battery_low,
    "fallen": lambda r: setattr(r.core.arbiter, "fallen", True),
    "mission": lambda r: setattr(r.core.missions, "active", lambda: True),
    "tracks": lambda r: setattr(r.core, "tracks_active", lambda: True),
    "walking": walking,
    "nav_look": lambda r: setattr(r.core, "_nav_requested", lambda now: True),
    "conversation_tail": lambda r: setattr(r.core, "local_conversation", lambda now: True),
    "switched_off": lambda r: r.core.apply_settings({"eyes.festive": False}),
}


@pytest.mark.parametrize("why", sorted(BUSY))
def test_real_states_take_the_eyes_back_at_once_and_block_new_ones(why):
    r = Rig()
    assert r.soon() == "festive_new_year"
    BUSY[why](r)
    r.h.run(0.04)
    assert r.icon is None
    r.eyes.render_once()
    assert not r.eyes._anim.expression.startswith("festive_")
    assert r.soon() is None  # 還在忙：到期也不顯示


def test_shows_while_charging_too():
    """充電中照樣顯示（整合線 2026-12-30 裁定）。"""
    for state in (None, False, True):
        r = Rig()
        r.core._dock_step = lambda now: None
        r.core.docked_charging = state
        assert r.soon() == "festive_new_year"


def test_offline_duck_still_shows():
    r = Rig()
    r.h.heartbeats = False
    r.core.on_close(r.h.t) if hasattr(r.core, "on_close") else None
    assert r.soon() == "festive_new_year"


def test_setting_applies_live_and_wrong_types_are_ignored():
    r = Rig()
    assert r.core.settings_applied()["eyes.festive"] is True
    assert r.core.apply_settings({"eyes.festive": False})["eyes.festive"] is False
    for values in ({}, {"eyes.festive": None}, {"eyes.festive": 1}, {"eyes.festive": "on"}):
        assert r.core.apply_settings(values)["eyes.festive"] is False
    assert r.core.apply_settings({"eyes.festive": True})["eyes.festive"] is True
    assert "eyes.festive" not in make_harness().core.settings_applied()


def test_festive_sends_nothing_and_moves_nothing():
    r = Rig()
    r.h.run(0.5)
    before = dict(r.core.arbiter.head_cmd)
    n = len(r.h.events())
    assert r.soon() is not None
    r.h.run(SHOW_S)
    assert len(r.h.events()) == n and r.core.arbiter.head_cmd == pytest.approx(before, abs=1e-6)


def test_snapshot_reaches_the_child():
    parent, child = EyesProcess(None), EyesOutput(None)
    parent.set_festive("christmas")
    child.apply_snapshot(parent.snapshot())
    assert child.stats()["festive_icon"] == "festive_christmas"
    parent.show_alert("low_battery", 5.0)
    snap = parent.snapshot()
    assert (snap["expression"], snap["festive"]) == ("low_battery", None)
    del snap["festive"]  # 舊的快照沒有這一項
    child.apply_snapshot(snap)
    assert child.stats()["festive_icon"] is None


def test_real_child_process_draws_the_icon(tmp_path):
    p = EyesProcess(tmp_path / "eyes.png", fps=10)
    p.start()
    try:
        p.set_festive("christmas")
        end = time.monotonic() + 20
        while time.monotonic() < end and p.stats().get("festive_icon") != "festive_christmas":
            time.sleep(0.05)
        assert p.stats()["festive_icon"] == "festive_christmas" and p.restarts == 0
    finally:
        p.stop()
