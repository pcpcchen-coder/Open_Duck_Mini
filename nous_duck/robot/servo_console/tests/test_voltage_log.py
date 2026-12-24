"""電池電壓歷史（voltage_log.py）：假時鐘、暫存資料夾、假的 duckd 回覆，不需要硬體。"""
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from servo_console.bus import MockBus  # noqa: E402
from servo_console.controller import CommandError, Controller  # noqa: E402
from servo_console.joints import load_joints  # noqa: E402
from servo_console.server import ConsoleApp  # noqa: E402
from servo_console.system import Sensors, SoundPlayer  # noqa: E402
from servo_console.voltage_log import KEEP_DAYS, RANGES, VoltageLog, reading_from_duckd, write_mock_history  # noqa: E402
from test_controller import config_file, joints_file  # noqa: E402,F401

T0 = int(datetime(2026, 12, 20, 12, 0).timestamp())  # 本機時間中午（整分）


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


def status(v=8.1, age=0.4, charging=None):
    return {"ok": True, "battery_alert": {"filtered_v": v, "reading_age_s": age}, "state": {"battery": {"charging": charging}}}


def feed(vlog, clock, volts, chg=None, src="duckd", throttled=0):
    for v in volts:
        vlog.add(None if v is None else {"v": v, "src": src, "chg": chg}, throttled)
        clock.t += 1


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def vlog(tmp_path, clock):
    return VoltageLog(tmp_path / "v", clock)


def rows_on_disk(vlog):
    return [json.loads(line) for p in sorted(vlog.dir.glob("*.jsonl")) for line in p.read_text().splitlines()]


# ---------------------------------------------------------------- 讀值從哪裡來
def test_duckd_reading():
    assert reading_from_duckd(status(8.12, 0.4, True)) == {"v": 8.12, "src": "duckd", "chg": True}


@pytest.mark.parametrize("st", [
    None, {}, {"battery_alert": None}, status(None), status(8.1, None), status(8.1, 6.0),  # 6 秒沒更新＝舊值
    status(0), status(True), status(float("nan")),
])
def test_no_current_voltage_is_none(st):
    assert reading_from_duckd(st) is None


def test_unknown_charging_stays_unknown():
    assert reading_from_duckd(status(charging=None))["chg"] is None
    assert reading_from_duckd({"battery_alert": {"filtered_v": 8.0, "reading_age_s": 1}})["chg"] is None  # 舊版 duckd
    assert reading_from_duckd(status(charging=False))["chg"] is False


# ---------------------------------------------------------------- 記
def test_one_row_per_minute(vlog, clock):
    feed(vlog, clock, [8.0, 8.1, 7.9] * 20 + [8.0])
    (r,) = rows_on_disk(vlog)
    assert r == {"t": T0, "v": 8.0, "lo": 7.9, "hi": 8.1, "n": 60, "src": "duckd", "chg": None, "uv": 0}


def test_no_reading_leaves_a_gap(vlog, clock):
    feed(vlog, clock, [8.0] * 60 + [None] * 120 + [7.9] * 60 + [None])
    assert [r["t"] - T0 for r in rows_on_disk(vlog)] == [0, 180]
    assert [r["v"] for r in vlog.view("24h")["rows"]] == [8.0, 7.9]


def test_undervoltage_seconds(vlog, clock):
    feed(vlog, clock, [8.0] * 5, throttled=0x50001)
    feed(vlog, clock, [8.0] * 5, throttled=0x50000)  # 開機以來發生過，現在沒有
    feed(vlog, clock, [8.0] * 5, throttled=None)
    vlog.flush()
    assert rows_on_disk(vlog)[0]["uv"] == 5


def test_restart_same_minute_and_half_written_line(vlog, clock):
    feed(vlog, clock, [8.0] * 10)
    vlog.flush()
    path = next(vlog.dir.glob("*.jsonl"))
    with path.open("a") as f:
        f.write('{"t":17')  # 斷電：只寫了一半
    again = VoltageLog(vlog.dir, clock)
    feed(again, clock, [7.0] * 10)
    again.flush()
    assert path.read_text().splitlines()[1] == '{"t":17'
    (r,) = again.view("24h")["rows"]
    assert (r["n"], r["v"], r["lo"], r["hi"]) == (20, 7.5, 7.0, 8.0)


def test_write_failure_is_reported_and_recovers(tmp_path, clock):
    blocker = tmp_path / "v"
    blocker.write_text("不是資料夾")
    vlog = VoltageLog(blocker, clock)
    feed(vlog, clock, [8.0] * 61)
    assert "寫不進去" in vlog.view("24h")["error"]
    blocker.unlink()
    feed(vlog, clock, [8.0] * 60)
    assert vlog.error is None and len(rows_on_disk(vlog)) == 1


def test_prune_only_own_old_files(vlog, clock):
    vlog.dir.mkdir()
    for name in ("2026-09-20.jsonl", "2026-09-21.jsonl", "2020-01-01.jsonl", "2020-01-01.txt", "2099-01-01.jsonl"):
        (vlog.dir / name).write_text("")
    feed(vlog, clock, [8.0] * 61)
    assert KEEP_DAYS == 90  # 2026-12-20 往前 90 天是 2026-09-21
    assert sorted(p.name for p in vlog.dir.iterdir()) == [
        "2020-01-01.txt", "2026-09-21.jsonl", "2026-12-20.jsonl", "2099-01-01.jsonl"]


# ---------------------------------------------------------------- 看
def test_current_minute_is_visible_before_it_is_written(vlog, clock):
    feed(vlog, clock, [8.0] * 5)
    v = vlog.view("24h")
    assert not vlog.dir.exists()
    assert v["latest"]["v"] == 8.0 and len(v["rows"]) == 1 and v["error"] is None


def test_latest_is_kept_when_outside_the_range(vlog, clock):
    feed(vlog, clock, [7.6] * 61)
    clock.t = T0 + 2 * 3600 + 86_400  # 超過 24 小時，但前一天的檔案還讀得到
    v = vlog.view("24h")
    assert v["rows"] == [] and v["latest"]["v"] == 7.6


def test_bins_keep_the_lowest_voltage(vlog, clock):
    feed(vlog, clock, [8.0] * 60 + [6.9] + [8.0] * 59 + [None])
    for name in RANGES:
        assert min(r["lo"] for r in vlog.view(name)["rows"]) == 6.9, name


def test_charging_in_a_bin(vlog, clock):
    feed(vlog, clock, [8.0] * 60, chg=False)
    feed(vlog, clock, [8.0] * 60, chg=None)
    clock.t = T0 + 180
    feed(vlog, clock, [8.0] * 60, chg=False)
    feed(vlog, clock, [8.0] * 60, chg=True)
    clock.t = T0 + 360
    feed(vlog, clock, [8.0] * 61, chg=False)
    assert [r["chg"] for r in vlog.view("24h")["rows"]] == [None, True, False]


def test_long_ranges_stay_small_and_notice_new_data(tmp_path):
    clock = Clock(T0)
    d = tmp_path / "v"
    d.mkdir()
    write_mock_history(d, days=95, now=T0)
    vlog = VoltageLog(d, clock, mock=True)
    for name in RANGES:
        v = vlog.view(name)
        assert 100 < len(v["rows"]) <= 505, name
        assert v["mock"] is True and [r["t"] for r in v["rows"]] == sorted(r["t"] for r in v["rows"])
    feed(vlog, clock, [6.5] * 61)  # 今天的檔案變了：快取要跟著更新
    assert min(r["lo"] for r in vlog.view("30d")["rows"]) == 6.5


def test_days_are_the_same_in_every_range(vlog, clock):
    """90 天的一格有 4.5 小時、會跨過半夜；每日的數字不能跟著算到別天。"""
    clock.t = int(datetime(2026, 12, 19, 23, 50).timestamp())
    feed(vlog, clock, [7.0] * 60, chg=False)
    clock.t = int(datetime(2026, 12, 20, 0, 10).timestamp())
    feed(vlog, clock, [8.0] * 61, chg=True)
    for name in RANGES:
        assert vlog.view(name)["days"] == [{"day": "2026-12-19", "lo": 7.0, "hi": 7.0, "charged": False},
                                           {"day": "2026-12-20", "lo": 8.0, "hi": 8.0, "charged": True}], name


# ---------------------------------------------------------------- 接到控制台
class FakeTracks:
    via = "duckd"

    def __init__(self, st):
        self.st = st

    def duckd_status(self):
        return self.st


@pytest.fixture
def app(joints_file, config_file, tmp_path, vlog):  # noqa: F811
    joints = load_joints(joints_file)
    bus = MockBus([j.servo_id for j in joints])
    c = Controller(joints, lambda: bus, config_file, tmp_path / "poses.json", mock=True)
    return ConsoleApp(c, Sensors(mock=True), SoundPlayer(None, mock=True), None, b"", voltage_log=vlog)


def test_logs_from_duckd_without_borrowing_the_bus(app, vlog):
    app.tracks = FakeTracks(status(7.8, charging=True))
    app.sample()
    assert not app.controller.connected
    latest = app.command("voltage_history", {"range": "24h"})["latest"]
    assert (latest["v"], latest["src"], latest["chg"]) == (7.8, "duckd", True)


def test_duckd_gone_is_not_logged(app):
    app.tracks = FakeTracks(None)
    app.sample()
    assert app.command("voltage_history", {})["latest"] is None


def test_service_mode_uses_own_bus_and_skips_failed_reads(app):
    app.controller.connect()
    for _ in range(100):
        app.controller.tick()
    app.tracks = FakeTracks(status(7.0, age=60, charging=True))  # duckd 借出匯流排：電壓是舊的，充電狀態照樣知道
    app.sample()
    latest = app.command("voltage_history", {})["latest"]
    assert (latest["src"], latest["chg"]) == ("bus", True) and latest["v"] != 7.0
    n = app.command("voltage_history", {})["latest"]["n"]
    app.controller.fail_count = 1  # 讀取正在失敗：彙總裡是舊值
    app.sample()
    assert app.command("voltage_history", {})["latest"]["n"] == n


def test_bad_range_and_disabled(app):
    with pytest.raises(CommandError):
        app.command("voltage_history", {"range": "../../etc"})
    with pytest.raises(CommandError):
        app.command("voltage_history", {"range": ["24h"]})
    app.voltage_log = None
    with pytest.raises(CommandError):
        app.command("voltage_history", {})


def test_stop_writes_the_unfinished_minute(app, vlog):
    app.tracks = FakeTracks(status(8.0))
    app.sample()
    app.stop()
    assert len(rows_on_disk(vlog)) == 1
