"""Pi 供電旗標：背景讀取的快取、任務行駛中欠壓停車。讀取函式、履帶匯流排、陀螺儀都是假的（mock），沒有上 Pi。"""
import threading
import time

import pytest
from test_tracks import DRIVE_IDS
from test_voice_move import Rig

from duckd.pi_power import STALE_S, PiPowerWatch


def test_value_is_cached_goes_stale_and_survives_errors():
    now, vals = [0.0], [0x50005, None, RuntimeError("x")]

    def read():
        v = vals.pop(0)
        if isinstance(v, Exception):
            raise v
        return v

    w = PiPowerWatch(read, clock=lambda: now[0])
    assert w.value() is None and w.view()["under_voltage"] is None
    w.poll()
    assert w.value() == 0x50005 and w.view()["under_voltage"] is True
    now[0] = 1.0
    w.poll()
    w.poll()
    assert w.value() == 0x50005 and w.failures == 2  # 讀不到不蓋掉，也不更新時間
    now[0] = STALE_S + 0.1
    assert w.value() is None


def test_a_slow_read_never_blocks_the_caller():
    gate = threading.Event()
    w = PiPowerWatch(lambda: gate.wait(5) and 0, period_s=0.01)
    w.start()
    t0 = time.monotonic()
    assert w.value() is None
    assert time.monotonic() - t0 < 0.2
    gate.set()
    end = time.monotonic() + 3
    while w.value() is None and time.monotonic() < end:
        time.sleep(0.01)
    assert w.value() == 0
    w.stop()
    assert not w._thread.is_alive()


@pytest.fixture
def r(tmp_path):
    return Rig(tmp_path)


@pytest.mark.parametrize("params", [{"distance_m": 0.5}, {"turn_deg": 180}])
def test_under_voltage_while_moving_stops_and_says_why(r, params):
    r.converse().go(params)
    r.run(0.4)
    r.core.read_throttled = lambda: 0x50005
    r.run(1.0)
    e = r.done()
    assert e["reason"] == "low_voltage" and e["data"]["result"] == "failed" and e["data"]["cause"] == "pi_under_voltage"
    assert r.tracks.state == "off" and not any(r.bus.torque[i] for i in DRIVE_IDS)
    assert r.tracks.last_stop["cause"] == "low_voltage"  # 導航看這個欄位與 fault 結束任務
    assert any(f.startswith("low_voltage") for f in r.tracks.fault)
    held = r.tracks.start(r.h.t, source="mission")
    assert held["reason"] == "low_voltage" and held["retry_after_s"] > 0
    assert r.tracks.start(r.h.t, source="operator")["ok"]  # 人還是可以把車開走


@pytest.mark.parametrize("flags", [None, 0x50000, 0x4])
def test_unknown_past_or_other_flags_do_not_stop_a_running_move(r, flags):
    r.converse().go({"distance_m": 0.1})
    r.core.read_throttled = lambda: flags
    r.run(4)
    assert r.done()["data"]["result"] == "done"


def test_unknown_flags_refuse_to_start(r):
    r.converse()
    r.core.read_throttled = lambda: None
    r.send({"distance_m": 0.1})
    assert r.ack()["reason"] == "hardware_fault" and r.ack()["cause"] == "throttled"


def test_a_person_driving_is_not_stopped(r):
    r.converse()
    r.core.read_throttled = lambda: 0x1
    assert r.tracks.start(r.h.t)["ok"]
    for _ in range(10):
        assert r.tracks.command(0.05, 0, 0, 0.5, r.h.t)["ok"]
        r.run(0.1)
    assert r.tracks.state == "ready" and r.tracks.low_v_trip is None


def test_a_navigation_mission_is_stopped_too(r):
    r.converse()
    assert r.tracks.start(r.h.t, source="mission")["ok"]
    assert r.tracks.command(0.05, 0, 0, 1.0, r.h.t, source="mission")["ok"]
    r.run(0.2)
    r.core.read_throttled = lambda: 0x1
    r.run(0.1)
    assert r.tracks.command(0.05, 0, 0, 1.0, r.h.t, source="mission")["reason"] == "low_voltage"
    r.run(0.5)
    assert r.tracks.state == "off"
