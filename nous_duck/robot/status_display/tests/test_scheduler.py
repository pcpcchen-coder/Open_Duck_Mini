"""排程：走路時熄屏、插播優先、夜間、閒置、輪播、亮度、防烙印位移。"""
import copy
import time

from duck_status_display import fixtures, render
from duck_status_display.scheduler import DEFAULTS, DIM_CONTRAST, Scheduler, contrast_of, in_night

from conftest import FakeClock

SNAPS = fixtures.snapshots()


def _lt(hour, minute=0):
    def f(_wall):
        return time.struct_time((2026, 12, 4, hour, minute, 0, 4, 338, 0))
    return f


def _sched(clock, hour=14):
    return Scheduler(clock=clock, localtime=_lt(hour))


def test_rotates_four_pages_by_dwell():
    c = FakeClock()
    s = _sched(c)
    seen = []
    for _ in range(9):
        d = s.decide(SNAPS["normal"], DEFAULTS)
        seen.append(d.screen.title)
        c.t += 4
    assert seen == ["電源", "電源", "溫度", "溫度", "連線", "連線", "狀態", "狀態", "電源"]
    assert d.contrast == contrast_of(40) == 102


def test_walking_turns_screen_off_by_default_and_notice_is_optional():
    c = FakeClock()
    d = _sched(c).decide(SNAPS["walking"], DEFAULTS)
    assert d.screen is None and d.why == "moving"
    d = _sched(c).decide(SNAPS["walking"], {**DEFAULTS, "status_display.while_moving": "notice"})
    assert d.screen.title == "走路中" and d.why == "moving"


def test_walking_beats_alerts_and_alerts_beat_rotation():
    s = copy.deepcopy(SNAPS["low_voltage"])
    d = _sched(FakeClock()).decide(s, DEFAULTS)
    assert d.why == "alert" and d.screen.inverted and d.screen.title == "注意"
    s.walk = {"ok": True, "state": "preparing"}
    assert _sched(FakeClock()).decide(s, DEFAULTS).screen is None
    assert _sched(FakeClock()).decide(SNAPS["estop"], DEFAULTS).screen.title == "危險"


def test_disabled_is_off_even_with_alerts():
    d = _sched(FakeClock()).decide(SNAPS["estop"], {**DEFAULTS, "status_display.enabled": False})
    assert d.screen is None and d.why == "disabled"


def test_night_off_dim_and_alerts_still_show_dim():
    c = FakeClock()
    d = _sched(c, hour=2).decide(SNAPS["normal"], DEFAULTS)
    assert d.screen is None and d.why == "night"
    d = _sched(c, hour=2).decide(SNAPS["normal"], {**DEFAULTS, "status_display.night_mode": "dim"})
    assert d.screen is not None and d.contrast == DIM_CONTRAST
    d = _sched(c, hour=2).decide(SNAPS["normal"], {**DEFAULTS, "status_display.night_mode": "same"})
    assert d.contrast == contrast_of(40)
    d = _sched(c, hour=2).decide(SNAPS["estop"], DEFAULTS)
    assert d.why == "alert" and d.contrast == DIM_CONTRAST


def test_night_window_wraps_midnight():
    for h, expect in ((22, False), (23, True), (0, True), (6, True), (7, False), (12, False)):
        assert in_night(0, "23:00", "07:00", _lt(h)) is expect, h
    assert in_night(0, "01:00", "05:00", _lt(3)) and not in_night(0, "01:00", "05:00", _lt(6))
    assert not in_night(0, "07:00", "07:00", _lt(7))


def test_idle_off_after_minutes_and_wakes_on_conversation():
    c = FakeClock()
    s = _sched(c)
    idle = copy.deepcopy(SNAPS["head_relaxed"])  # presence idle
    assert s.decide(idle, DEFAULTS).screen is not None
    c.t += 15 * 60 - 1
    assert s.decide(idle, DEFAULTS).screen is not None
    c.t += 2
    assert s.decide(idle, DEFAULTS).why == "idle"
    talk = copy.deepcopy(idle)
    talk.duckd["state"]["presence"] = "listening"
    assert s.decide(talk, DEFAULTS).why == "rotate"
    assert _sched(c).decide(idle, {**DEFAULTS, "status_display.idle_off_min": 0}).why == "rotate"


def test_idle_never_hides_alerts():
    c = FakeClock()
    s = _sched(c)
    s.decide(SNAPS["head_relaxed"], DEFAULTS)
    c.t += 3600
    assert s.decide(SNAPS["estop"], DEFAULTS).why == "alert"


def test_contrast_range():
    assert contrast_of(5) == 13 and contrast_of(100) == 255 and contrast_of(0) == 1


def test_pixel_shift_stays_inside_margins_and_keeps_text():
    assert set(render.SHIFT_SEQ) <= set(range(-2, 3))
    assert render.MARGIN >= max(abs(x) for x in render.SHIFT_SEQ) + 2
    screen = render.Screen("電源", ("舵機 12.6V 正常", "WiFi -100dBm", "255.255.255.255"), right="1/4")
    base = render.render(screen, 0)
    lit = sum(base.getdata())
    for sh in render.SHIFT_SEQ:
        img = render.render(screen, sh)
        assert sum(img.getdata()) == lit, sh  # 沒有字被切掉
    assert render.shift_at(0) == 0 and render.shift_at(60) == 1 and render.shift_at(120) == 2
    inv = render.Screen("注意", ("x",), inverted=True)
    for sh in render.SHIFT_SEQ:
        render.render(inv, sh)  # 反白列不會超出畫面
