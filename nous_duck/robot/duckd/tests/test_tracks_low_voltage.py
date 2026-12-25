"""行駛中低電壓停車（使用者 2026-12-20 同意做進 duckd）：連續兩筆 < 門檻才停、不看來源、停後保留期、設定值。

驗證層級：單元測試（SpyBus 模擬匯流排＋假陀螺儀，mock）。沒有實機。
"""

import pytest
from test_tracks_heading import DT, run, started

from duckd.tracks import LOW_V_HOLD_S, LOW_V_RANGE_V
from duckd.tracks import DRIVE_IDS


def feed_voltages(bus, seq):
    """接下來每次讀狀態（溫度、電壓…，每 0.25 s 一次）依序回 seq 裡的電壓；用完回到 bus.voltage。"""
    seq = list(seq)
    orig = bus.read_status

    def read_status(ids):
        st = orig(ids)
        if seq:
            v = seq.pop(0)
            st["voltage"] = [v if i in DRIVE_IDS else x for i, x in zip(ids, st["voltage"])]
        return st

    bus.read_status = read_status
    return seq


def driving(tmp_path, source="mission"):
    t, bus, g, now = started(tmp_path)
    assert t.command(0.06, 0.0, 0.0, 3.0, now, source=source)["ok"]
    now = run(t, now, 0.5, each=lambda n: t.command(0.06, 0.0, 0.0, 3.0, n, source=source))
    return t, bus, now


def keep(t, source="mission"):
    return lambda n: t.command(0.06, 0.0, 0.0, 3.0, n, source=source)


def test_single_low_reading_does_not_stop(tmp_path):
    t, bus, now = driving(tmp_path)
    feed_voltages(bus, [7.0, 8.0, 7.0, 8.0, 7.0, 8.0])  # 低、正常交錯：永遠不會連續兩筆
    now = run(t, now, 2.0, each=keep(t))
    assert t.state == "ready" and t.low_v_trip is None


def test_two_consecutive_low_readings_stop_with_cause(tmp_path):
    t, bus, now = driving(tmp_path, source="mission")
    feed_voltages(bus, [7.2, 7.1])
    now = run(t, now, 0.6, each=keep(t))
    assert t.state in ("stopping", "off")
    snap = t.snapshot(now)
    assert snap["last_stop"]["cause"] == "low_voltage" and snap["last_stop"]["source"] is None
    trip = snap["low_voltage"]["last_trip"]
    assert trip["threshold_v"] == 7.3 and trip["consecutive"] == 2
    assert any(r["voltage"] < 7.3 for r in trip["readings"])
    assert snap["owner"] is None  # 不是被人接手：導航看 last_stop.cause／回覆的 reason
    assert any(f.startswith("low_voltage") for f in snap["fault"])
    now = run(t, now, 1.0)
    assert t.state == "off"  # 照斜坡停穩後關扭力
    assert not any(bus.torque[i] for i in DRIVE_IDS)


@pytest.mark.parametrize("source", ["operator", "mission"])
def test_hold_blocks_every_source_then_allows(tmp_path, source):
    t, bus, now = driving(tmp_path, source=source)
    feed_voltages(bus, [7.0, 7.0])
    now = run(t, now, 0.6, each=keep(t, source))
    tripped = t.low_v_trip["t"]
    for s in ("operator", "mission"):
        for r in (t.start(now, source=s), t.command(0.05, 0.0, 0.0, 1.0, now, source=s),
                  t.turn(30, "x" + s, 0.5, None, now, source=s)):
            assert not r["ok"] and r["reason"] == "low_voltage" and r["retry_after_s"] > 0
    now = run(t, now, tripped + LOW_V_HOLD_S - now + DT)
    assert t.start(now)["ok"]  # 保留期過了照常出發（電壓正常）
    assert t.snapshot(now)["low_voltage"]["hold_remaining_s"] is None


def test_turn_ends_with_low_voltage_result(tmp_path):
    t, bus, g, now = started(tmp_path)
    assert t.turn(90, "a", 0.5, None, now, source="mission")["ok"]
    now = run(t, now, 0.3, each=lambda n: t.turn(90, "a", 0.5, None, n, source="mission"))
    feed_voltages(bus, [7.0, 7.0])
    now = run(t, now, 0.6, each=lambda n: t.turn(90, "a", 0.5, None, n, source="mission"))
    assert t.core.turn.result == "low_voltage"
    assert t.turn(90, "a", 0.5, None, now, source="mission")["turn"]["result"] == "low_voltage"


def test_not_counted_while_off(tmp_path):
    t, bus, g, now = started(tmp_path)
    t.stop(now)
    now = run(t, now, 1.0)
    assert t.state == "off"
    feed_voltages(bus, [7.0] * 10)
    now = run(t, now, 3.0)
    assert t.low_v_trip is None and t.start(now)["ok"]


def test_threshold_setting_clamped_and_used(tmp_path):
    t, bus, now = driving(tmp_path)
    assert t.set_low_voltage_stop_v(5.0) == LOW_V_RANGE_V[0]
    assert t.set_low_voltage_stop_v(9.0) == LOW_V_RANGE_V[1]
    t.set_low_voltage_stop_v(7.0)
    feed_voltages(bus, [7.2, 7.2, 7.2])  # 低於預設 7.3、但高於 7.0：不停
    now = run(t, now, 1.0, each=keep(t))
    assert t.state == "ready"
    feed_voltages(bus, [6.9, 6.9])
    run(t, now, 0.6, each=keep(t))
    assert t.low_v_trip["threshold_v"] == 7.0


def test_constructor_threshold():
    from test_tracks_heading import T3_CAL

    from duckd.tracks import LOW_V_STOP_DEFAULT_V, TrackDrive

    assert TrackDrive(lambda: None, calibration=T3_CAL, low_voltage_stop_v=7.6).low_v_stop_v == 7.6
    assert TrackDrive(lambda: None, calibration=T3_CAL, low_voltage_stop_v=3.0).low_v_stop_v == LOW_V_RANGE_V[0]
    assert TrackDrive(lambda: None, calibration=T3_CAL).low_v_stop_v == LOW_V_STOP_DEFAULT_V == 7.3


def test_low_voltage_still_stops_after_standing_still_for_five_minutes(tmp_path):
    """導航停在原地等人講完話（最多 5 分鐘）：0 速度指令讓扭力一直開著，低電壓保護要照樣有效。"""
    t, bus, now = driving(tmp_path)

    def still(n):
        return t.command(0.0, 0.0, 0.0, 3.0, n, source="mission")

    now = run(t, now, 300.0, each=still)
    assert t.state == "ready" and all(bus.torque[i] for i in DRIVE_IDS)
    feed_voltages(bus, [7.2, 7.1])
    now = run(t, now, 1.6, each=still)
    assert t.state == "off" and not any(bus.torque[i] for i in DRIVE_IDS)
    assert t.last_stop["cause"] == "low_voltage"
