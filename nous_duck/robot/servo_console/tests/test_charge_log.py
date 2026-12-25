"""充電紀錄（charge_log.py）：假時鐘、暫存資料夾、假的 duckd 回覆（mock），不需要硬體、插座或中控。"""
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from servo_console.bus import MockBus  # noqa: E402
from servo_console.charge_log import JOIN_S, ChargeLog, charge_now, plug_from_duckd, write_mock_charges  # noqa: E402
from servo_console.controller import CommandError, Controller  # noqa: E402
from servo_console.joints import load_joints  # noqa: E402
from servo_console.minute_log import RANGES  # noqa: E402
from servo_console.server import ConsoleApp  # noqa: E402
from servo_console.system import Sensors, SoundPlayer  # noqa: E402
from servo_console.voltage_log import VoltageLog  # noqa: E402
from test_controller import config_file, joints_file  # noqa: E402,F401

T0 = int(datetime(2026, 12, 20, 12, 0).timestamp())


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


def status(w=12.0, state=None, charging=None, age=5.0, got=1.0, valid=90, volts=None):
    state = state or ("drawing" if w is not None and w >= 2 else "idle")
    return {"ok": True, "battery_alert": {"filtered_v": volts, "reading_age_s": 0.4},
            "state": {"battery": {"charging": charging, "charging_why": None, "charging_source": "dock_plug", "charging_age_s": age,
                                  "dock_power": {"state": state, "watts": w, "valid_s": valid, "received_age_s": got}}}}


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def clog(tmp_path, clock):
    return ChargeLog(tmp_path / "c", clock, mono=clock)


def run(clog, clock, minutes, st, volts=None, step=1.0):
    for _ in range(round(minutes * 60 / step)):
        clog.add(st, volts)
        clock.t += step


def only(clog, name="24h"):
    (s,) = clog.view(name)["sessions"]
    return s


# ---------------------------------------------------------------- 讀值能不能用
@pytest.mark.parametrize("st", [
    None, {}, {"state": {"battery": {"charging": None, "dock_power": None}}},  # 舊版 duckd、沒收過報告
    status(state="unknown"), status(got=31), status(age=91), status(age=None), status(w=None, state="drawing"), status(w=float("nan"), state="drawing"),
])
def test_unusable_reading_is_none_not_zero(st):
    assert plug_from_duckd(st) is None
    assert charge_now(st)["watts"] is None and charge_now(st)["usable"] is False


def test_usable_readings():
    assert plug_from_duckd(status(12.0)) == {"w": 12.0, "on": True}
    assert plug_from_duckd(status(0.0)) == {"w": 0.0, "on": False}
    assert plug_from_duckd(status(None, "plug_off")) == {"w": 0.0, "on": False}
    assert plug_from_duckd(status(60.0, "foreign_load"))["on"] is False  # 別的東西插在上面：不算充電


# ---------------------------------------------------------------- 充了多少
def test_one_charge_energy_and_voltage(clog, clock):
    run(clog, clock, 5, status(0.0), 7.40)
    run(clog, clock, 60, status(12.0), 7.90)
    run(clog, clock, 5, status(0.0), 7.95)
    s = only(clog)
    assert s["wh"] == pytest.approx(12.0, abs=0.05)
    assert (s["start"], s["end"]) == (T0 + 300, T0 + 65 * 60)
    assert (s["v_start"], s["v_end"]) == (7.4, 7.9)
    assert (s["ongoing"], s["start_seen"], s["end_seen"], s["gap_s"] <= 1) == (False, True, True, True)


def test_energy_does_not_depend_on_the_sampling_rate(clog, clock):
    """監控迴圈實際比一秒慢一點；照筆數算會少算。"""
    run(clog, clock, 60, status(10.0), step=1.25)
    assert only(clog)["wh"] == pytest.approx(10.0, abs=0.05)


def test_ongoing_charge_is_visible_before_the_minute_is_written(clog, clock):
    run(clog, clock, 2.5, status(12.0), 7.6)
    s = only(clog)
    assert s["ongoing"] is True and s["wh"] == pytest.approx(0.5, abs=0.01) and s["end"] <= clock.t
    assert s["start_seen"] is False  # 一開始記就已經在充：真正的開始時間不知道


def test_lost_readings_are_reported_not_filled(clog, clock):
    run(clog, clock, 1, status(0.0))
    run(clog, clock, 10, status(12.0))
    run(clog, clock, 5, None)  # Nous 斷線
    run(clog, clock, 10, status(12.0))
    s = only(clog)
    assert s["wh"] == pytest.approx(4.0, abs=0.05) and s["gap_s"] == pytest.approx(300, abs=10)


def test_losing_the_plug_does_not_look_like_the_end(clog, clock):
    run(clog, clock, 1, status(0.0))
    run(clog, clock, 10, status(12.0))
    run(clog, clock, 5, None)
    s = only(clog)
    assert s["ongoing"] is False and s["end_seen"] is False


def test_a_stall_is_not_counted_as_charging(clog, clock):
    clog.add(status(12.0))
    clock.t += 3600
    clog.add(status(12.0))
    assert sum(s["wh"] for s in clog.view("24h")["sessions"]) <= 0.02  # 最多算 5 秒


def test_short_pause_joins_long_pause_splits(clog, clock):
    run(clog, clock, 10, status(12.0))
    run(clog, clock, JOIN_S / 60 - 2, status(0.0))
    run(clog, clock, 10, status(12.0))
    assert len(clog.view("24h")["sessions"]) == 1
    run(clog, clock, JOIN_S / 60 + 2, status(0.0))
    run(clog, clock, 10, status(12.0))
    first, second = clog.view("24h")["sessions"]
    assert first["start"] > second["end"]  # 新的在前


def test_charge_across_midnight_is_one_charge(clog, clock):
    clock.t = int(datetime(2026, 12, 20, 23, 0).timestamp())
    run(clog, clock, 1, status(0.0), 7.3)
    run(clog, clock, 120, status(12.0))  # 頭放鬆：沒有電壓
    run(clog, clock, 1, status(0.0), 8.2)
    v = clog.view("24h")
    (s,) = v["sessions"]
    assert s["wh"] == pytest.approx(24.0, abs=0.1) and (s["v_start"], s["v_end"]) == (7.3, 8.2)
    assert [d["day"] for d in v["days"]] == ["2026-12-20", "2026-12-21"] and sum(d["wh"] for d in v["days"]) == pytest.approx(24.0, abs=0.1)


def test_far_away_voltage_is_not_borrowed(clog, clock):
    run(clog, clock, 1, status(0.0), 7.3)
    run(clog, clock, 20, status(0.0))
    run(clog, clock, 60, status(12.0))
    s = only(clog)
    assert s["v_start"] is None and s["v_end"] is None


def test_restart_continues_the_same_charge(clog, clock):
    run(clog, clock, 10.5, status(12.0))
    clog.flush()
    again = ChargeLog(clog.dir, clock, mono=clock)
    run(again, clock, 10, status(12.0))
    assert only(again)["wh"] == pytest.approx(4.1, abs=0.05)


def test_same_sessions_in_every_range(tmp_path):
    now = T0
    d = tmp_path / "c"
    d.mkdir()
    write_mock_charges(d, days=95, now=now)
    clog = ChargeLog(d, Clock(now), mock=True)
    latest = [clog.view(name)["sessions"][0] for name in RANGES]
    assert all(s == latest[0] for s in latest) and latest[0]["start"] == int(datetime(2026, 12, 19, 21, 0).timestamp())
    for name in RANGES:
        v = clog.view(name)
        assert v["mock"] is True and 100 < len(v["rows"]) <= 505, name


def test_broken_lines_are_skipped(clog, clock):
    clog.dir.mkdir()
    good = {"t": T0 - 60, "w": 12.0, "hi": 12.0, "s": 60.0, "on": 60.0, "wh": 0.2, "v": None, "chg": True}
    (clog.dir / "2026-12-20.jsonl").write_text(json.dumps(good) + '\n{"t":17\n' + json.dumps({**good, "s": 0}) + "\n[]\n" + json.dumps({**good, "wh": "x"}) + "\n")
    assert only(clog)["wh"] == 0.2


# ---------------------------------------------------------------- 接到控制台
class FakeTracks:
    via = "duckd"

    def __init__(self, st):
        self.st = st

    def duckd_status(self):
        return self.st

    def snapshot(self):
        return {}

    def imu_owned(self):
        return False


@pytest.fixture
def app(joints_file, config_file, tmp_path, clog, clock):  # noqa: F811
    joints = load_joints(joints_file)
    c = Controller(joints, lambda: MockBus([j.servo_id for j in joints]), config_file, tmp_path / "poses.json", mock=True)
    return ConsoleApp(c, Sensors(mock=True), SoundPlayer(None, mock=True), None, b"", voltage_log=VoltageLog(tmp_path / "v", clock), charge_log=clog)


def test_console_logs_power_with_voltage(app, clock):
    app.tracks = FakeTracks(status(12.0, charging=True, volts=7.8))
    for _ in range(3):
        app.sample()
        clock.t += 1
    v = app.command("charge_history", {"range": "24h"})
    assert v["rows"][0]["w"] == 12.0 and v["rows"][0]["v"] == 7.8 and v["rows"][0]["chg"] is True
    assert app.state()["charge"] == {"duckd": True, "charging": True, "why": None, "usable": True, "plug": "drawing", "watts": 12.0, "age_s": 5.0}
    app.stop()
    assert len(list(app.charge_log.dir.glob("*.jsonl"))) == 1


def test_duckd_gone_is_unknown_and_not_logged(app, clock):
    app.tracks = FakeTracks(None)
    app.sample()
    clock.t += 1
    app.sample()
    assert app.command("charge_history", {})["rows"] == []
    assert app.state()["charge"]["charging"] is None and app.state()["charge"]["duckd"] is False


def test_bad_range_and_disabled(app):
    with pytest.raises(CommandError):
        app.command("charge_history", {"range": "../../etc"})
    app.charge_log = None
    with pytest.raises(CommandError):
        app.command("charge_history", {})
