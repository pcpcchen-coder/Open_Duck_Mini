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
from servo_console.handoff import NOT_RUNNING, duckd_status_now  # noqa: E402
from servo_console.rest_voltage import RestVoltage, blocked_by_duckd  # noqa: E402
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
def test_one_row_per_three_minutes(vlog, clock):
    feed(vlog, clock, [8.0, 8.1, 7.9] * 60 + [8.0])
    (r,) = rows_on_disk(vlog)
    assert r == {"t": T0, "v": 8.0, "lo": 7.9, "hi": 8.1, "n": 180, "src": "duckd", "chg": None, "uv": 0}


def test_no_reading_leaves_a_gap(vlog, clock):
    feed(vlog, clock, [8.0] * 180 + [None] * 360 + [7.9] * 180 + [None])
    assert [r["t"] - T0 for r in rows_on_disk(vlog)] == [0, 540]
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
    feed(vlog, clock, [8.0] * 181)
    assert "寫不進去" in vlog.view("24h")["error"]
    blocker.unlink()
    feed(vlog, clock, [8.0] * 180)
    assert vlog.error is None and len(rows_on_disk(vlog)) == 1


def test_prune_only_own_old_files(vlog, clock):
    vlog.dir.mkdir()
    for name in ("2026-09-20.jsonl", "2026-09-21.jsonl", "2020-01-01.jsonl", "2020-01-01.txt", "2099-01-01.jsonl"):
        (vlog.dir / name).write_text("")
    feed(vlog, clock, [8.0] * 181)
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
    feed(vlog, clock, [7.6] * 181)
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
    feed(vlog, clock, [6.5] * 181)  # 今天的檔案變了：快取要跟著更新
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


# ---------------------------------------------------------------- 頭放鬆時自己讀
class Bus(MockBus):
    """記下開關與讀寫；`voltage` 是 None 時像舵機沒電。"""

    def __init__(self):
        super().__init__([30, 31, 32, 33])
        self.log = []

    def open(self):
        self.log.append("open")
        super().open()

    def close(self):
        self.log.append("close")
        super().close()

    def read_voltage(self, ids):
        self.log.append("read")
        return super().read_voltage(ids)

    def _forbidden(self, *a, **k):
        raise AssertionError("頭放鬆時的讀取不能寫任何東西")

    write_goals = set_torque = set_kp = write_speeds = _forbidden


RELAXED = {"ok": True, "engaged": False, "parked": False, "bus_lent": None,
           "awake": {"window": ["06:00", "23:00"], "all_day": {"break_remaining_s": 0.0}}, "battery_alert": {"filtered_v": 7.9, "reading_age_s": 900},
           "state": {"presence": "idle", "battery": {"charging": True}}}


@pytest.fixture
def rest(app, clock, monkeypatch):
    """接好 RestVoltage 的控制台：duckd 說頭已放鬆，電壓是 15 分鐘前的。"""
    monkeypatch.setattr("servo_console.server.pi_status", dict)  # 不跑 vcgencmd，測試才快
    bus, users = Bus(), []
    app.rest_voltage = RestVoltage(lambda: bus, [30, 31, 32, 33], lambda: app.tracks.st, lambda: list(users), clock, clock)
    app.tracks = FakeTracks(json.loads(json.dumps(RELAXED)))
    app.bus, app.users = bus, users
    return app


def run(app, clock, seconds):
    for _ in range(seconds):
        app.sample()
        clock.t += 1


def test_relaxed_head_all_night_has_no_gap(rest, vlog, clock):
    run(rest, clock, 2 * 3600 + 1)
    rows = rows_on_disk(vlog)
    assert [r["t"] for r in rows] == [T0 + 180 * i for i in range(40)]
    assert {(r["v"], r["n"], r["src"], r["chg"]) for r in rows} == {(8.1, 1, "rest", True)}
    assert rest.bus.log.count("open") == 40 and not rest.bus.is_open  # 每格只開一次、都有關
    assert vlog.view("24h")["why"] is None


def test_rest_read_waits_for_duckd_first(rest, clock):
    rest.tracks.st = status(7.8)
    run(rest, clock, 400)
    assert rest.bus.log == []


@pytest.mark.parametrize("held", [{"engaged": True}, {"parked": True}, {"parked": None}, {"state": {"presence": "wake"}}, {"bus_lent": {"holder": "步態 host", "kind": "gait"}}])
def test_rest_read_never_touches_a_bus_duckd_holds(rest, vlog, clock, held):
    rest.tracks.st.update(held)
    run(rest, clock, 400)
    assert rest.bus.log == [] and vlog.view("24h")["why"]


def test_rest_read_leaves_when_someone_has_the_port(rest, vlog, clock):
    rest.users.append((1, "duckd"))
    run(rest, clock, 60)
    assert rest.bus.log == [] and "其他程式" in vlog.view("24h")["why"]


def test_rest_reading_is_also_handed_to_duckd_once_per_slot(rest, vlog, clock):
    told = []
    rest.rest_voltage.tell_duckd = told.append
    run(rest, clock, 541)
    assert told == [8.1] * 3 and len(rows_on_disk(vlog)) == 3


def test_rest_read_is_dropped_if_duckd_opened_meanwhile(rest, clock):
    seen = iter([[], [(1, "duckd")]])  # 開之前沒人，關掉後掃到 duckd
    rest.rest_voltage.port_users = lambda: next(seen)
    run(rest, clock, 60)
    assert rest.bus.log == ["open", "read", "close"] and rest.voltage_log.view("24h")["latest"] is None


def test_servo_power_off_is_a_gap_with_a_reason_then_recovers(rest, vlog, clock):
    rest.bus.missing = {30}
    run(rest, clock, 360)
    v = vlog.view("24h")
    assert v["rows"] == [] and "沒有回應" in v["why"] and not rest.bus.is_open
    assert rest.bus.log.count("open") == rest.bus.log.count("close") == 2  # 一格只試一次
    rest.bus.missing = set()
    run(rest, clock, 180)
    v = vlog.view("24h")
    assert v["latest"]["src"] == "rest" and v["why"] is None


def test_rest_read_stays_away_from_the_full_minute(rest, clock):
    at, read = [], rest.rest_voltage.read
    rest.rest_voltage.read = lambda: at.append(clock.t % 60) or read()
    run(rest, clock, 3600)
    assert len(at) == 20 and all(25 <= s <= 45 for s in at)


def test_undervoltage_counts_every_second_at_rest(rest, vlog, clock, monkeypatch):
    monkeypatch.setattr("servo_console.server.pi_status", lambda: {"throttled_value": 0x1})
    run(rest, clock, 181)
    (r,) = rows_on_disk(vlog)
    assert (r["n"], r["uv"], r["src"], r["v"]) == (1, 180, "rest", 8.1)


def test_undervoltage_without_any_voltage_writes_nothing(vlog, clock):
    feed(vlog, clock, [None] * 181, throttled=0x1)
    assert rows_on_disk(vlog) == [] and vlog.view("24h")["latest"] is None


def test_rest_read_when_duckd_is_not_running(rest, vlog, clock):
    rest.tracks.st = None
    rest.rest_voltage.ask_duckd = lambda: dict(NOT_RUNNING)
    run(rest, clock, 60)
    assert (vlog.view("24h")["latest"]["src"], vlog.view("24h")["latest"]["chg"]) == ("rest", None)
    rest.users.append((1, "duckd"))  # 沒在回應、但序列埠有人開著
    run(rest, clock, 180)
    assert rest.bus.log.count("open") == 1


def test_not_running_is_not_confused_with_no_answer(tmp_path):
    import socket
    import tempfile
    with tempfile.TemporaryDirectory(dir="/tmp") as d:  # macOS 的 socket 路徑不能太長
        path = Path(d) / "s"
        assert duckd_status_now(path, 0.1) == NOT_RUNNING  # 不存在
        with socket.socket(socket.AF_UNIX) as srv:
            srv.bind(str(path))
            srv.listen(5)
            assert duckd_status_now(path, 0.1) is None  # 連得上但不回：逾時
        assert duckd_status_now(path, 0.1) == NOT_RUNNING  # 檔案還在、沒人聽：被拒


def test_no_rest_read_when_duckd_does_not_answer(rest, vlog, clock):
    rest.tracks.st = None
    run(rest, clock, 60)
    assert rest.bus.log == [] and "問不到" in vlog.view("24h")["why"]


def test_status_is_asked_fresh_not_cached(rest, clock):
    """輪詢到的舊狀態說頭放鬆了，當場問才知道 duckd 剛接手。"""
    rest.rest_voltage.ask_duckd = lambda: {**RELAXED, "engaged": True}
    run(rest, clock, 60)
    assert rest.bus.log == []


@pytest.mark.parametrize("hms, ok", [((5, 58, 30), True), ((5, 59, 30), False), ((6, 0, 30), False), ((6, 1, 30), True)])
def test_keeps_away_from_wake_up_time(hms, ok):
    assert (blocked_by_duckd(RELAXED, datetime(2026, 12, 20, *hms).timestamp()) is None) is ok


def test_keeps_away_from_the_end_of_a_break():
    noon = datetime(2026, 12, 20, 12).timestamp()
    st = {**RELAXED, "awake": {"window": ["00:00", "23:00"], "all_day": {"break_remaining_s": 10}}}
    assert blocked_by_duckd(st, noon) and blocked_by_duckd({**st, "awake": {}}, noon) is None


def test_no_rest_read_in_service_mode(rest, clock):
    rest.controller.connect()
    rest.controller.fail_count = 1  # 控制台自己握著、正在讀失敗：不能再開一次
    run(rest, clock, 60)
    assert rest.bus.log == []


def test_old_one_minute_files_still_read(vlog, clock):
    vlog.dir.mkdir()
    old = [{"t": T0 - 600 + 60 * i, "v": 8.0, "lo": 7.9, "hi": 8.1, "n": 60, "src": "duckd", "chg": None, "uv": 0} for i in range(6)]
    (vlog.dir / "2026-12-20.jsonl").write_text("\n".join(map(json.dumps, old)) + "\n")
    assert sum(r["n"] for r in vlog.view("24h")["rows"]) == 360
