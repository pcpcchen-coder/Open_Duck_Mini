"""履帶傾角停車：門檻與持續時間、所有來源、自動解除、讀不到時的規則。重力、陀螺儀、匯流排都是假的（mock），沒有上實機。"""
import math

import pytest
from test_tracks import DRIVE_IDS
from test_tracks_heading import FakeBno055, make_imu, rig, run
from test_voice_move import Rig

from duckd.imu import tilt_from_gravity
from duckd.tracks import TILT_HOLD_S, TILT_STOP_RANGE_DEG, TrackDrive


class FakeTilt:
    """每 0.09 s 一筆新讀值（約 11 Hz）；`deg=None` 是讀不到。"""

    def __init__(self, deg=2.0):
        self.deg, self.now, self._got = deg, 0.0, None

    def __call__(self):
        if self.deg is None:
            return None
        t = math.floor(self.now / 0.09) * 0.09
        if self._got is None or self._got[1] != t:
            self._got = (self.deg, t)
        return self._got


class Cart:
    def __init__(self, tmp_path, source="mission"):
        self.t, self.bus, self.g = rig(tmp_path)
        self.tilt = self.t.tilt_source = FakeTilt()
        self.source, self.now = source, 0.0
        self.go(1.2)

    def go(self, s, drive=False):
        def each(n):
            self.tilt.now = n
            if drive:
                self.t.command(0.06, 0.0, 0.0, 3.0, n, source=self.source)
        self.now = run(self.t, self.now, s, each=each)
        return self

    def driving(self):
        assert self.t.start(self.now, source=self.source)["ok"]
        return self.go(0.5, drive=True)

    def all_refused(self, source, reason):
        for r in (self.t.start(self.now, source=source), self.t.command(0.05, 0.0, 0.0, 1.0, self.now, source=source),
                  self.t.turn(30, "x" + source, 0.5, None, self.now, source=source)):
            assert not r["ok"] and r["reason"] == reason


def test_angle_from_gravity_is_direction_independent_and_rejects_nonsense():
    for d in (0, 15, 90, 180):
        a = math.radians(d)
        for x, y in ((1, 0), (0, 1), (-1, 0), (0, -1)):
            assert tilt_from_gravity((9.8 * math.sin(a) * x, 9.8 * math.sin(a) * y, 9.8 * math.cos(a))) == pytest.approx(d, abs=1e-3)
    for bad in (None, (0.0, 0.0, 0.0), (None, 0, 9.8), (0, 0, float("nan")), (0, 0, 30.0), (0, 9.8)):
        assert tilt_from_gravity(bad) is None


def test_imu_tilt_comes_from_the_reader_thread_and_goes_stale(tmp_path):
    imu, dev, clock = make_imu(tmp_path)
    assert imu.tilt() is None
    for _ in range(4):
        clock.t += 0.02
        imu.gyro.sample_once()
    n = len(dev.reads)
    assert imu.tilt()[0] == pytest.approx(0.0) and imu.status(clock.t)["tilt_deg"] == 0.0
    assert len(dev.reads) == n  # 問傾角不碰 I2C
    clock.t += 0.6
    assert imu.tilt() is None and imu.status(clock.t)["tilt_deg"] is None


def test_a_reset_chip_that_reads_all_zero_is_unknown_not_level(tmp_path):
    class Reset(FakeBno055):
        gravity = (0.0, 0.0, 0.0)

    imu, _, clock = make_imu(tmp_path, dev=Reset())
    for _ in range(16):
        clock.t += 0.02
        imu.gyro.sample_once()
    assert imu.tilt() is None and imu.gyro.read(clock.t) is not None  # 陀螺儀看起來照樣「讀得到」


@pytest.mark.parametrize("source", ["operator", "mission"])
def test_tilting_stops_every_source_and_releases_the_drive_servos(tmp_path, source):
    c = Cart(tmp_path, source).driving()
    c.tilt.deg = 18.0
    c.go(0.5, drive=True)
    s = c.t.snapshot(c.now)
    assert s["state"] in ("stopping", "off") and s["owner"] is None
    assert s["last_stop"]["cause"] == "tilt" and s["last_stop"]["source"] is None
    assert s["tilt"]["latched"] and s["tilt"]["last_trip"]["tilt_deg"] == 18.0
    assert any(f.startswith("tilt：") for f in s["fault"])
    c.go(1.0)
    assert c.t.state == "off" and not any(c.bus.torque[i] for i in DRIVE_IDS)
    for src in ("operator", "mission"):
        c.all_refused(src, "tilt")


def test_a_short_bump_or_a_tilt_under_the_limit_does_not_stop(tmp_path):
    c = Cart(tmp_path).driving()
    for _ in range(5):
        c.tilt.deg = 25.0
        c.go(0.1, drive=True)
        c.tilt.deg = 3.0
        c.go(0.2, drive=True)
    c.tilt.deg = 25.0
    c.go(0.1)
    assert c.t.command(0.06, 0.0, 0.0, 1.0, c.now, source="mission")["ok"]  # 顛一下不會擋掉下一筆指令
    c.tilt.deg = 14.0
    c.go(2.0, drive=True)
    assert c.t.state == "ready" and c.t.tilt_trip is None


def test_released_only_after_the_hold_and_two_level_seconds(tmp_path):
    c = Cart(tmp_path).driving()
    c.tilt.deg = 20.0
    c.go(0.5, drive=True)
    c.tilt.deg = 12.0  # 低於停車門檻、但還沒到解除的 10°
    c.go(TILT_HOLD_S + 3)
    c.all_refused("operator", "tilt")
    c.tilt.deg = 4.0
    c.go(1.5)
    c.all_refused("operator", "tilt")
    c.go(1.0)
    assert not c.t.tilt_latched and c.t.state == "off"  # 不會自己繼續走
    assert c.t.start(c.now, source="mission")["ok"]


def test_putting_it_level_at_once_still_waits_for_the_hold(tmp_path):
    c = Cart(tmp_path).driving()
    c.tilt.deg = 20.0
    c.go(0.5, drive=True)
    c.tilt.deg = 1.0
    c.go(TILT_HOLD_S - 2)
    c.all_refused("mission", "tilt")
    c.go(3.0)
    assert c.t.start(c.now)["ok"]


def test_starting_while_tilted_is_refused_and_a_turn_reports_tilt(tmp_path):
    c = Cart(tmp_path)
    c.tilt.deg = 17.0
    c.go(0.2)
    for src in ("operator", "mission"):
        c.all_refused(src, "tilt")
    c.tilt.deg = 2.0
    c.go(0.2)
    assert not c.t.tilt_latched and c.t.start(c.now, source="mission")["ok"]
    assert c.t.turn(180, "t1", 0.5, None, c.now, source="mission")["ok"]
    c.tilt.deg = 17.0

    def each(n):
        c.tilt.now = n
        c.t.turn(180, "t1", 0.5, None, n, source="mission")
    c.now = run(c.t, c.now, 0.5, each=each)
    assert c.t.core.turn.result == "tilt"


def test_unknown_tilt_blocks_missions_but_not_the_operator(tmp_path):
    c = Cart(tmp_path)
    c.tilt.deg = None
    c.go(0.2)
    c.all_refused("mission", "tilt_unknown")
    c.source = "operator"
    c.driving().go(2.0, drive=True)
    s = c.t.snapshot(c.now)
    assert s["state"] == "ready" and s["tilt"]["monitored"] is False
    assert s["tilt"]["unmonitored_s"] == pytest.approx(2.5, abs=0.2)


def test_losing_tilt_stops_a_mission_after_a_moment(tmp_path):
    c = Cart(tmp_path).driving()
    c.tilt.deg = None
    c.go(0.3, drive=True)
    assert c.t.state == "ready"
    c.go(0.5, drive=True)
    s = c.t.snapshot(c.now)
    assert s["last_stop"]["cause"] == "tilt_unknown" and s["tilt"]["latched"] is False
    c.tilt.deg = 2.0
    c.go(1.5)
    assert c.t.start(c.now, source="mission")["ok"]  # 又讀得到就能再出發


def test_another_stop_keeps_its_own_reason(tmp_path):
    c = Cart(tmp_path, "operator").driving()
    c.t.stop(c.now, "drive-stop")
    c.tilt.deg = 30.0
    c.go(1.0)
    assert c.t.last_stop["why"] == "drive-stop"
    c.all_refused("operator", "tilt")


@pytest.mark.parametrize("given,used", [(15, 15), (3, TILT_STOP_RANGE_DEG[0]), (45, TILT_STOP_RANGE_DEG[1])])
def test_the_limit_is_clamped(tmp_path, given, used):
    base, _, _ = rig(tmp_path)
    assert TrackDrive(base.io, calibration=base.calibration, tilt_stop_deg=given).tilt_stop_deg == used


def test_duckd_always_wires_the_tilt_source_even_when_the_imu_cannot_open(tmp_path, monkeypatch):
    """真的命令列參數 → build：IMU 打不開時來源照樣接上（不知道），不是「沒有保護」。"""
    import sys

    from duckd import __main__ as M
    from duckd import imu as imu_mod

    def broken():
        raise imu_mod.ImuOpenError("fixture")

    class Got(Exception):
        pass

    def grab(args):
        raise Got(args)

    monkeypatch.setitem(imu_mod.DuckdImu.__init__.__kwdefaults__, "opener", broken)
    real_build = M.build
    monkeypatch.setattr(M, "build", grab)
    monkeypatch.setattr(sys, "argv", ["duckd", "--body", "head", "--body-profile", "legless", "--tracks", "--no-eyes", "--no-percept",
                                      "--serial", "/nonexistent", "--tracks-calibration", str(tmp_path / "none.json"),
                                      "--imu-calibration", str(tmp_path / "none.json"), "--duck-config", str(tmp_path / "none.json")])
    with pytest.raises(Got) as e:
        M.main()
    core, _ = real_build(e.value.args[0])
    t = core.tracks
    assert t.tilt_source is not None and t.tilt_stop_deg == 15.0
    assert t.tilt_problem(0.0, "mission")[0] == "tilt_unknown"
    assert t.core.heading is core.imu.gyro is not None  # 之後連上了，履帶拿得到航向
    core.imu.close()


# ---------------------------------------------------------------- 用說的移動
@pytest.fixture
def r(tmp_path):
    r = Rig(tmp_path)
    r.deg = 2.0
    r.tracks.tilt_source = lambda: None if r.deg is None else (r.deg, r.h.t)
    return r


@pytest.mark.parametrize("params", [{"distance_m": 0.5}, {"turn_deg": 180}])
@pytest.mark.parametrize("deg,why", [(20.0, "tilt"), (None, "tilt_unknown")])
def test_voice_move_stops_and_says_why(r, params, deg, why):
    r.converse().go(params)
    r.run(0.4)
    r.deg = deg
    r.run(2.5)
    e = r.done()
    assert e["reason"] == why and e["data"]["result"] == "failed"
    assert r.tracks.state == "off" and r.core.engaged  # 頭照舊出力


@pytest.mark.parametrize("deg,why,reason", [(20.0, "tilt", "fallen"), (None, "tilt_unknown", "hardware_fault")])
def test_voice_move_is_refused_before_it_starts(r, deg, why, reason):
    r.converse()
    r.deg = deg
    r.run(0.1)
    r.send({"distance_m": 0.1})
    r.run(0.3)
    a = r.ack()
    assert (a["status"], a["reason"], a["cause"]) == ("rejected", reason, why) and r.done() is None
    assert r.core.missions._body_code(r.h.t) == why  # go_to、return_home 走同一個檢查
