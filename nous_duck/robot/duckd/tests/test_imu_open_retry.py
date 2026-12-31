"""duckd 啟動時 BNO055 開不起來：自動重試到連上，不用重啟 duckd（使用者 2026-12-31「讓 A 線做」）。

起因是 2026-12-31 16:07 實機：重新啟動 duckd 時開啟失敗（OSError errno 5），之後一直 `tilt_unknown`，履帶不能走。
假 BNO055、假時鐘、模擬匯流排，都是 mock；**沒有上鴨子**。
"""
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from conftest import make_harness
from test_tracks import DRIVE_IDS
from test_tracks_heading import FakeClock, ResettableBno
from test_voice_move import Rig

from duckd.imu import REINIT_COOLDOWN_S, SETTLE_S, DuckdImu, ImuOpenError, open_bno055
from duckd.localctl import handle

ERRNO5 = "OSError:5"


class Opener:
    """第 `ok_at` 次才開得起來（None＝一直失敗）。"""

    def __init__(self, ok_at=None, exc=None):
        self.ok_at, self.exc, self.calls, self.closed = ok_at, exc, 0, 0
        self.dev = ResettableBno()

    def __call__(self):
        self.calls += 1
        if self.ok_at is None or self.calls < self.ok_at:
            raise self.exc or ImuOpenError("BNO055 打不開（fixture）", ERRNO5)
        return self.dev, self.close, "BNO055（fixture）"

    def close(self):
        self.closed += 1


class StillBno(ResettableBno):
    """靜止：只有零點偏差（ResettableBno 固定 0.5 rad/s，估不了偏差）。"""
    gyro = property(lambda self: self._r("gyro", (0.0, 0.0, 0.004)))


def reinit(dev):
    dev._mode = 0x0C


def make(tmp_path, opener, clock=None):
    clock = clock or FakeClock()
    imu = DuckdImu(opener=opener, reinit=reinit, calibration_path=tmp_path / "none.json", clock=clock, start_thread=False)

    def run_for(seconds):
        for _ in range(round(seconds / 0.02)):
            clock.t += 0.02
            imu.gyro.sample_once()
    return imu, clock, run_for


def test_opens_on_a_later_try_and_then_has_to_settle(tmp_path):
    op = Opener(ok_at=3)
    imu, clock, run_for = make(tmp_path, op)
    st = imu.status(clock.t)
    assert op.calls == 1 and not st["ok"] and "打不開" in st["error"] and ERRNO5 in st["error"]
    assert st["open"] == {"opened": False, "retries": 0, "failed": 1, "last_error": ERRNO5, "retry_in_s": 0.5}
    run_for(1.2)
    assert op.calls == 3  # 前 3 次很快做完，不等 30 秒
    st = imu.status(clock.t)
    assert st["open"] == {"opened": True, "retries": 2, "failed": 2, "last_error": ERRNO5, "retry_in_s": None}
    assert not st["ok"] and imu.gyro.read(clock.t) is None and "剛連上" in st["error"]
    run_for(SETTLE_S - 1.0)
    assert imu.gyro.read(clock.t) is None and not imu.summary(clock.t)["ok"]
    run_for(1.2)
    st = imu.status(clock.t)
    assert st["ok"] and st["read_errors"] == 0 and "error" not in st and imu.gyro.read(clock.t) is not None
    assert "fixture" in st["source"] and imu.summary(clock.t)["error"] is None
    assert op.calls == 3 and st["reinit"]["resets"] == 0


def test_keeps_failing_retries_at_the_shared_pace_without_flooding_the_log(tmp_path, caplog):
    caplog.set_level("DEBUG")
    op = Opener()
    imu, clock, run_for = make(tmp_path, op)
    run_for(2.0)
    s = imu.summary(clock.t)
    assert op.calls == 3 and not s["ok"] and 25 < s["open"]["retry_in_s"] <= REINIT_COOLDOWN_S
    run_for(s["open"]["retry_in_s"] - 0.1)
    assert op.calls == 3
    run_for(0.2)
    assert op.calls == 4
    run_for(1800.0)
    s = imu.summary(clock.t)
    # 滿 10 分鐘的舊紀錄過期後也不會變快：間隔 30 秒時視窗裡一直都滿 3 次
    assert 62 <= op.calls <= 65 and s["open"]["failed"] == op.calls and s["open"]["retries"] == op.calls - 1
    assert not s["open"]["opened"] and imu.gyro.read(clock.t) is None and imu.tilt() is None
    assert sum(r.levelno >= 30 for r in caplog.records) < 10
    assert not any("接線" in m or "fixture" in m for m in caplog.messages)  # log 只有代碼與數字


def test_unexpected_exceptions_do_not_stop_the_retries(tmp_path):
    op = Opener(ok_at=3, exc=NotImplementedError("fixture"))
    imu, clock, run_for = make(tmp_path, op)
    assert imu.summary(clock.t)["open"]["last_error"] == "NotImplementedError"
    run_for(1.2)
    assert imu.summary(clock.t)["open"]["opened"]


def test_drops_out_again_after_a_late_open_and_comes_back(tmp_path):
    op = Opener(ok_at=2)
    imu, clock, run_for = make(tmp_path, op)
    run_for(6.0)
    assert imu.summary(clock.t)["ok"]
    op.dev.unplugged = True
    run_for(2.0)
    assert not imu.summary(clock.t)["ok"] and imu.gyro.read(clock.t) is None and imu.tilt() is None
    op.dev.unplugged, op.dev._mode = False, 0x00  # 斷過電：晶片重置
    run_for(1.0)
    r = imu.reinit_view(clock.t)
    assert r["state"] == "settling" and r["count"] == 1 and op.calls == 2  # 走重新初始化，不重開 I2C
    run_for(SETTLE_S)
    assert imu.summary(clock.t)["ok"]
    # 兩條路共用次數：開 2 次＋重新初始化 1 次已經滿 3 次，再重置就要冷卻
    op.dev._mode = 0x00
    run_for(1.0)
    assert imu.reinit_view(clock.t)["state"] == "cooldown" and imu.reinit_view(clock.t)["count"] == 1


def test_move_stays_refused_until_connected_settled_and_biased(tmp_path):
    r = Rig(tmp_path)
    op = Opener(ok_at=4)
    op.dev = StillBno()

    class HarnessClock:
        t = property(lambda self: r.h.t)

        def __call__(self):
            return r.h.t
    imu = DuckdImu(opener=op, reinit=reinit, calibration_path=tmp_path / "none.json", clock=HarnessClock(), start_thread=False)
    r.core.imu = imu
    r.tracks.core.set_heading(imu.gyro, calibration=imu.calibration, required=True)
    r.tracks.tilt_source = imu.tilt
    seen = []

    def go(seconds):
        for _ in range(round(seconds / 0.02)):
            imu.gyro.sample_once()
            r.run(0.02)
            v = r.core.drive_moves.ready_view(r.h.t)
            if not seen or seen[-1] != v:
                seen.append(v)
            if not v["ready"]:
                assert not any(r.bus.torque[i] for i in DRIVE_IDS)
    go(20.0)
    assert op.calls == 3 and seen == [{"ready": False, "reason": "tilt_unknown"}]
    assert r.tracks.start(r.h.t)["reason"] == "imu_unavailable"
    r.converse().send({"distance_m": 0.1})
    r.run(0.2)
    assert r.ack()["status"] == "rejected" and r.ack()["cause"] == "tilt_unknown"
    go(20.0)
    assert op.calls == 4 and [v.get("reason") for v in seen] == ["tilt_unknown", "imu_unavailable", "imu_bias_not_ready", None]
    assert seen[-1] == {"ready": True} and r.tracks.start(r.h.t)["ok"]


def test_control_loop_and_status_run_while_an_open_attempt_hangs(tmp_path):
    """真的讀取執行緒卡在開啟裡：控制迴圈、狀態、關閉都不等它。"""
    trying, let_go = threading.Event(), threading.Event()
    op = Opener()

    def opener():
        if op.calls:
            trying.set()
            let_go.wait(10)
            op.ok_at = 1
        return op()
    imu = DuckdImu(opener=opener, reinit=reinit, calibration_path=tmp_path / "none.json")
    try:
        assert trying.wait(5)
        h = make_harness()
        h.core.imu = imu
        t0 = time.monotonic()
        h.run(1.0)
        s = handle(h.core, None, {"cmd": "status"}, now=h.t)["imu"]
        assert not s["ok"] and not s["open"]["opened"] and s["open"]["failed"] == 1
        assert not handle(h.core, None, {"cmd": "imu-status"}, now=h.t)["ok"]
        assert time.monotonic() - t0 < 4 and not let_go.is_set()
        th = imu.gyro._thread
        imu.close()
        let_go.set()
        th.join(5)
        assert not th.is_alive() and op.closed == 1  # 關閉之後才開成功：自己收掉，不留著 I2C
    finally:
        let_go.set()
        imu.close()


@pytest.mark.parametrize("exc,code", [(OSError(5, "x"), "OSError:5"), (RuntimeError("bad chip id"), "RuntimeError")])
def test_failed_open_releases_the_bus_and_gives_a_code(monkeypatch, exc, code):
    made = []

    class I2C:
        def __init__(self, scl, sda):
            self.closed = False
            made.append(self)

        def deinit(self):
            self.closed = True

    def broken(i2c):
        raise exc
    monkeypatch.setitem(sys.modules, "board", SimpleNamespace(SCL=1, SDA=2))
    monkeypatch.setitem(sys.modules, "busio", SimpleNamespace(I2C=I2C))
    monkeypatch.setitem(sys.modules, "adafruit_bno055", SimpleNamespace(BNO055_I2C=broken))
    with pytest.raises(ImuOpenError) as e:
        open_bno055()
    assert e.value.code == code and made[0].closed
