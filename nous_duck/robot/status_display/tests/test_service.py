"""服務一圈接一圈（假匯流排、假資料，mock）：走路開始只送一筆關顯示、走路期間一筆都不送、結束後重畫；
畫面最多每 2 秒一張；螢幕沒接時設定頁看得到原因。"""
import copy
import time

from duck_status_display import fixtures
from duck_status_display.__main__ import Service
from duck_status_display.output import Oled
from duck_status_display.scheduler import DEFAULTS, Scheduler

from conftest import FakeClock, FakeSMBus

SNAPS = fixtures.snapshots()


def _day(_wall):
    """白天（fixture 的時間在台灣是半夜，會被夜間熄屏）。"""
    return time.struct_time((2026, 12, 4, 14, 0, 0, 4, 338, 0))


class FakeSources:
    def __init__(self, snap):
        self.snap = snap

    def poll(self):
        return self.snap


class FakeSettings:
    def __init__(self, values=None):
        self.values = dict(values or DEFAULTS)
        self.reports = []

    def poll(self):
        return False

    def report(self, inactive=None, alerts=None):
        self.reports.append((inactive, alerts))


def _service(snap, absent=False, values=None):
    c = FakeClock()
    bus = FakeSMBus(absent=absent, clock=c)
    oled = Oled(3, open_bus=lambda n: bus, clock=c, sleep=c.sleep)
    settings = FakeSettings(values)
    svc = Service(settings, FakeSources(copy.deepcopy(snap)), Scheduler(clock=c, localtime=_day), oled, clock=c)
    return svc, c, bus, settings


def _run(svc, c, seconds):
    for _ in range(seconds):
        svc.step()
        c.t += 1.0


def test_walking_sends_one_off_then_silence_then_redraws():
    svc, c, bus, _ = _service(SNAPS["normal"])
    _run(svc, c, 5)
    n = len(bus.log)
    assert n > 0
    svc.sources.snap.walk = {"ok": True, "state": "preparing"}
    _run(svc, c, 1)
    assert [e[4] for e in bus.log[n:]] == [[0xAE]]
    n = len(bus.log)
    for st in ("launching", "walking", "walking", "finishing", "reclaiming"):
        svc.sources.snap.walk = {"ok": True, "state": st}
        _run(svc, c, 10)
    assert len(bus.log) == n  # 走路期間 50 秒，一筆都沒有
    svc.sources.snap.walk = {"ok": True, "state": "idle"}
    _run(svc, c, 1)
    assert len(bus.log) > n and bus.log[-1][4] == [0xAF]  # 畫面＋開顯示


def test_service_started_during_walk_never_initialises_display():
    svc, c, bus, _ = _service(SNAPS["walking"])
    _run(svc, c, 30)
    assert bus.log == []


def test_at_most_one_frame_per_two_seconds():
    svc, c, bus, _ = _service(SNAPS["normal"], values={**DEFAULTS, "status_display.dwell_s": 3})
    _run(svc, c, 60)
    starts = [e[0] for e in bus.log if e[3] == 0x00 and e[4][:1] == [0xB0]]  # 每張畫面的第一頁
    # 第一次初始化時 luma 會先送一張全黑（clear），緊接著才是第一張畫面：只有開機或螢幕重新接上時這樣
    assert starts[1] - starts[0] < 1.0
    starts = starts[1:]
    assert len(starts) >= 10
    assert all(b - a >= 2.0 for a, b in zip(starts, starts[1:]))


def test_absent_display_is_reported_to_settings_page():
    svc, c, bus, settings = _service(SNAPS["normal"], absent=True)
    _run(svc, c, 3)
    inactive, alerts = settings.reports[-1]
    assert alerts and "沒有回應" in alerts[0] and set(inactive) == set(DEFAULTS)


def test_finish_turns_off_unless_walking():
    svc, c, bus, _ = _service(SNAPS["normal"])
    _run(svc, c, 2)
    svc.finish()
    assert bus.log[-1][4] == [0xAE] and bus.closed
    svc, c, bus, _ = _service(SNAPS["normal"])
    _run(svc, c, 2)
    svc.sources.snap.walk = {"ok": True, "state": "walking"}
    _run(svc, c, 1)
    n = len(bus.log)
    svc.finish()
    assert len(bus.log) == n
