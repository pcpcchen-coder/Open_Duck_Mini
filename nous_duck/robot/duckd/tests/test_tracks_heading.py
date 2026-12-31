"""duckd 的履帶航向回饋與 BNO055 持有（ADR-0027 §2.5，A 線 A2）。

模擬匯流排（servo_console MockBus 的輪模式，mock）＋假陀螺儀（`FakeGyro`，mock：照輪子速度暫存器算車身轉速，
乘有效比例 0.61、加零點偏差）＋假 BNO055（`FakeBno055`，mock）。**不代表真實 BNO055 或真實打滑。**

測的是 duckd 這一層：
- 單一路徑：IMU 打不開、零偏沒估過、IMU 校正檔壞了 → drive-start 拒絕，錯誤碼 imu_*。
- 履帶 off 時每圈 idle：開機後靜止 1 s 估好零偏才能出發。
- drive-turn：心跳轉到 90°（照陀螺儀）、心跳斷了停、drive-cmd／drive-stop 取消、緊急停止時拒絕。
- 開車中 IMU 斷了：照斜坡停、記停車原因、關扭力。
- drive-status 有 heading、applied、turn；里程轉角用陀螺儀。
- imu-status：同一條讀取執行緒輪流讀 euler／accel／校正／溫度；打不開照實回報。
"""
import datetime
import json

from conftest import make_harness
from test_head_real import Clock, SpyBus
from test_tracks import DT, DRIVE_IDS, T3_CAL, steps_written

from duckd.head_real import HEAD_IDS, HeadBody
from duckd.imu import EXTRA_FIELDS, DuckdImu, ImuOpenError
from duckd.limits import Limits
from duckd.localctl import handle
from duckd.tracks import TrackDrive

from duck_tracks.heading import HeadingReading
from duck_tracks.imu_calibration import ImuCalibrationStatus
from servo_console.body_profile import LEGLESS_REMOVED_IDS, LEGLESS_TORQUE_LOCKED_IDS, load_body_profile

EFF = 0.61
TRUE_BIAS = 0.004


class FakeGyro:
    """mock 航向來源：照兩顆輪子的速度暫存器算車身轉速（× 有效比例），加零點偏差；`dead=True` 讀不到。"""

    def __init__(self, bus, cfg):
        self.bus, self.cfg = bus, cfg
        self.bias = 0.0
        self.scale = 1.0
        self.dead = False
        self.yaw = 0.0
        self._t = None
        self.errors = 0

    def describe(self):
        return "假陀螺儀（mock）"

    def body_rate(self):
        def steps(i):
            raw = self.bus.speed_reg[i]
            return -(raw & 0x7FFF) if raw & 0x8000 else raw
        if not all(self.bus.torque[i] for i in DRIVE_IDS):
            return 0.0
        spm = self.cfg.steps_per_meter
        vl = steps(40) * self.cfg.left_sign / spm
        vr = steps(41) * self.cfg.right_sign / spm
        return EFF * (vr - vl) / self.cfg.track_width_m

    def raw_rate(self):
        return None if self.dead else TRUE_BIAS + self.body_rate()

    def set_bias(self, b):
        self.bias = b

    def read(self, now):
        raw = self.raw_rate()
        if raw is None:
            self._t = now
            return None
        rate = self.scale * (raw - self.bias)
        if self._t is not None and now > self._t:
            self.yaw += rate * (now - self._t)
        self._t = now
        return HeadingReading(now, self.yaw, rate)


def rig(tmp_path, *, gyro=True, imu_calibration=None):
    ids = sorted(HEAD_IDS | LEGLESS_TORQUE_LOCKED_IDS | DRIVE_IDS)
    bus = SpyBus(ids)
    bus._wheel_init()
    bus.drive_dt = DT
    for i in DRIVE_IDS:
        bus.mode[i] = 1
    cfg = tmp_path / "duck_config.json"
    cfg.write_text(json.dumps({"joints_offsets": {}}))
    body = HeadBody(Limits(), lambda: bus, cfg, clock=Clock(), mock=True,
                    torque_locked_ids=LEGLESS_TORQUE_LOCKED_IDS, drive_ids=DRIVE_IDS, absent_ids=LEGLESS_REMOVED_IDS)
    body.engage()
    t = TrackDrive(body.drive_io, calibration=T3_CAL)  # 先建，才拿得到 cfg 給假陀螺儀
    g = FakeGyro(bus, t.cfg) if gyro else None
    t.core.set_heading(g, calibration=imu_calibration, required=True)
    return t, bus, g


def run(t, now, seconds, each=None):
    for _ in range(int(round(seconds / DT))):
        now += DT
        if each:
            each(now)
        t.step(now)
    return now


def started(tmp_path):
    t, bus, g = rig(tmp_path)
    now = run(t, 0.0, 1.2)  # off 時 step 也要讀航向、估零偏
    assert t.start(now)["ok"]
    return t, bus, g, now


def test_no_imu_refuses_start_with_code(tmp_path):
    t, bus, _ = rig(tmp_path, gyro=False)
    now = run(t, 0.0, 1.2)
    res = t.start(now)
    assert not res["ok"] and res["reason"] == "imu_unavailable"
    assert t.state == "off" and not any(bus.torque[i] for i in DRIVE_IDS)
    assert t.command(0.05, 0.0, 0.0, 1.0, now)["reason"] == "not_ready"
    st = t.snapshot(now)
    assert st["heading"]["ok"] is False and st["heading"]["required"] is True
    assert st["heading"]["reason"] == "imu_unavailable"


def test_bias_estimated_while_off_before_first_start(tmp_path):
    t, bus, g = rig(tmp_path)
    t.step(0.05)
    res = t.start(0.05)
    assert not res["ok"] and res["reason"] == "imu_bias_not_ready"
    now = run(t, 0.05, 1.2)
    assert t.snapshot(now)["heading"]["bias_ready"]
    assert abs(g.bias - TRUE_BIAS) < 1e-6  # 寫回來源
    assert t.start(now)["ok"]


def test_invalid_imu_calibration_refuses(tmp_path):
    bad = ImuCalibrationStatus("/x/imu_calibration.json", error="壞掉了（fixture）")
    t, _, _ = rig(tmp_path, imu_calibration=bad)
    now = run(t, 0.0, 1.2)
    res = t.start(now)
    assert not res["ok"] and res["reason"] == "imu_calibration_invalid"


def test_turn_to_90_with_heartbeat_uses_gyro(tmp_path):
    t, bus, g, now = started(tmp_path)
    res = t.turn(90, "a", 0.5, None, now)
    assert res["ok"] and res["turn"]["active"]
    k = 0
    while t.core.turn.active and k < 400:
        now = run(t, now, 0.15)
        t.turn(90, "a", 0.5, None, now)  # 心跳
        k += 1
    turn = t.snapshot(now)["turn"]
    assert turn["result"] == "reached"
    assert abs(g.yaw * 57.29578 - 90) < 3  # 陀螺儀量到的角度（不是鏈輪）
    assert t.state == "ready"
    od = t.snapshot(now)["odometry"]
    assert od["yaw_source"] == "gyro"
    # 打滑：鏈輪轉的比陀螺儀多（有效比例 0.61），里程轉角照陀螺儀
    assert abs(od["theta_rad"] - g.yaw) < 0.1


def test_turn_stops_when_heartbeat_lost(tmp_path):
    t, bus, g, now = started(tmp_path)
    assert t.turn(180, "b", 0.5, None, now)["ok"]
    now = run(t, now, 2.0)  # 不送心跳
    turn = t.snapshot(now)["turn"]
    assert turn["result"] == "heartbeat_lost"
    assert t.drive.stopped
    # 同一個 turn_id 再送只回結果、不重新開始
    again = t.turn(180, "b", 0.5, None, now)
    assert again["ok"] and again["turn"]["result"] == "heartbeat_lost"


def test_drive_cmd_and_stop_cancel_turn(tmp_path):
    t, bus, g, now = started(tmp_path)
    assert t.turn(90, "c", 0.5, None, now)["ok"]
    now = run(t, now, 0.2)
    assert t.command(0.05, 0.0, 0.0, 1.0, now)["ok"]
    assert t.snapshot(now)["turn"]["result"] == "cancelled"
    assert t.turn(-90, "d", 0.5, None, now)["ok"]
    now = run(t, now, 0.2)
    t.stop(now, "test")
    assert t.snapshot(now)["turn"]["result"] == "cancelled"
    now = run(t, now, 1.0)
    assert t.state == "off" and not any(bus.torque[i] for i in DRIVE_IDS)


def test_turn_needs_ready_and_valid_args(tmp_path):
    t, _, _ = rig(tmp_path)
    now = run(t, 0.0, 1.2)
    assert t.turn(90, "e", 0.5, None, now)["reason"] == "not_ready"
    assert t.start(now)["ok"]
    assert t.turn(90, "", 0.5, None, now)["reason"] == "invalid"
    assert t.turn("x", "f", 0.5, None, now)["reason"] == "invalid"
    assert t.turn(800, "g", 0.5, None, now)["reason"] == "invalid"  # |deg| ≤ 720
    zero = t.turn(0, "h", 0.5, None, now)
    assert zero["ok"]
    now = run(t, now, 0.1)
    assert t.snapshot(now)["turn"]["result"] == "reached"


def test_imu_lost_while_driving_stops_and_cuts_torque(tmp_path):
    t, bus, g, now = started(tmp_path)
    for _ in range(10):
        t.command(0.08, 0.0, 0.0, 1.0, now)
        now = run(t, now, 0.1)
    assert max(steps_written(bus, 41)) > 0
    g.dead = True
    for _ in range(10):
        t.command(0.08, 0.0, 0.0, 1.0, now)
        now = run(t, now, 0.1)
    assert any("IMU" in f for f in t.fault)
    now = run(t, now, 1.5)
    assert t.state == "off" and not any(bus.torque[i] for i in DRIVE_IDS)


def test_yaw_is_body_rate_and_applied_reported(tmp_path):
    t, bus, g, now = started(tmp_path)
    res = t.command(0.0, 0.0, 0.3, 3.0, now)
    assert res["ok"] and "yaw_max_body" in res and res["clamped"] is False
    now = run(t, now, 3.0)
    st = t.snapshot(now)
    assert st["applied"] is not None
    # 內迴路追的是車身真的轉速：陀螺儀量到的平均轉速接近 0.3（不是運動學轉速）
    assert abs(st["heading"]["rate_avg"] - 0.3) < 0.05
    assert abs(st["applied"]["yaw"] - 0.3) < 0.05


def test_local_control_drive_turn_and_estop(tmp_path):
    t, bus, g = rig(tmp_path)
    h = make_harness(body=None, engage=False)
    h.core.body_profile = load_body_profile(override="legless")
    h.core.tracks = t
    now = run(t, 0.0, 1.2)
    assert handle(h.core, None, {"cmd": "drive-start"}, now=now)["ok"]
    r = handle(h.core, None, {"cmd": "drive-turn", "deg": 45, "turn_id": "x1"}, now=now)
    assert r["ok"] and r["turn"]["target_deg"] == 45
    st = handle(h.core, None, {"cmd": "drive-status"}, now=now)
    assert st["turn"]["turn_id"] == "x1" and "heading" in st and "applied" in st
    # 給導航（ADR-0028 §5 第 2、4 項）：航向讀值時間、量到的有在動
    assert st["heading"]["t"] is not None and st["heading"]["t"] <= now
    assert set(st["measured"]) >= {"moving", "left_mps", "right_mps", "t", "age_s"}
    h.core.arbiter.estop("test", now)
    r = handle(h.core, None, {"cmd": "drive-turn", "deg": 45, "turn_id": "x2"}, now=now)
    assert not r["ok"] and r["reason"] == "estop"


# ------------------------------------------------------------ BNO055 持有（imu.py）
class FakeBno055:
    """mock：adafruit_bno055 的屬性；每讀一次記下來（驗證只有一條執行緒輪流讀）。"""

    def __init__(self):
        self.reads = []
        self.fail = set()

    def _r(self, name, val):
        self.reads.append(name)
        if name in self.fail:
            raise OSError(f"{name} 讀不到（fixture）")
        return val

    @property
    def gyro(self):
        return self._r("gyro", (0.01, -0.02, 0.5))

    @property
    def gravity(self):
        return self._r("gravity", (0.0, 0.0, 9.81))

    @property
    def euler(self):
        return self._r("euler", (12.34, 1.0, -2.0))

    @property
    def acceleration(self):
        return self._r("acceleration", (0.1, 0.2, 9.81))

    @property
    def calibration_status(self):
        return self._r("calibration_status", (0, 3, 1, 0))

    @property
    def temperature(self):
        return self._r("temperature", 31)


class FakeClock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def make_imu(tmp_path, dev=None, cal=None):
    dev = dev or FakeBno055()
    clock = FakeClock()
    path = tmp_path / "imu_calibration.json"
    if cal is not None:
        path.write_text(cal)
    imu = DuckdImu(opener=lambda: (dev, lambda: None, "BNO055（fixture）"), calibration_path=path,
                   clock=clock, start_thread=False)
    return imu, dev, clock


def test_imu_round_robin_on_one_thread(tmp_path):
    imu, dev, clock = make_imu(tmp_path)
    for _ in range(16):
        clock.t += 0.02
        imu.gyro.sample_once()
    st = imu.status(clock.t)
    assert st["ok"] and st["owner"] == "duckd"
    assert st["gyro"] == [0.01, -0.02, 0.5]
    assert st["euler_deg"] == [12.3, 1.0, -2.0]
    assert st["accel"] == [0.1, 0.2, 9.81]
    assert st["calibration"] == [0, 3, 1, 0]
    assert st["temperature_c"] == 31
    assert st["scale"] == 1.0 and st["scale_source"] == "default"
    # 每 2 次 gyro 讀一項畫面用的值：16 次 gyro、8 次額外
    assert dev.reads.count("gyro") == 16
    assert sum(dev.reads.count(n) for n in set(EXTRA_FIELDS)) == 8
    # 航向：z 軸積分（沒有偏差、係數 1.0）
    assert abs(imu.gyro.read(clock.t).yaw - 0.5 * 0.02 * 15) < 1e-9


def test_imu_extra_failure_does_not_break_heading(tmp_path):
    dev = FakeBno055()
    dev.fail = {"euler"}
    imu, dev, clock = make_imu(tmp_path, dev)
    for _ in range(32):
        clock.t += 0.02
        imu.gyro.sample_once()
    st = imu.status(clock.t)
    assert st["ok"] and st["euler_deg"] is None and st["extra_errors"] == 2
    assert imu.gyro.read(clock.t) is not None


def test_imu_uses_calibration_scale_and_reports_stale(tmp_path):
    imu, dev, clock = make_imu(tmp_path, cal=json.dumps({"gyro_z_scale": 0.972, "source": "fixture"}))
    assert imu.gyro.scale == 0.972 and imu.scale_source == "file"
    st = imu.status(clock.t)
    assert not st["ok"] and "還沒有讀到" in st["error"]
    clock.t += 0.02
    imu.gyro.sample_once()
    clock.t += 5.0
    st = imu.status(clock.t)
    assert not st["ok"] and "過期" in st["error"]


def test_imu_responding_with_empty_values_is_not_ok(tmp_path):
    """2026-12-24 實機：晶片像是斷電重置過，I2C 讀得到、值全是 None；`ok` 還是 true，控制台會顯示成正常。"""
    class ResetBno(FakeBno055):
        dead = False
        mode = 0x0C  # 模式沒變、只是值全空：不算重置，不重新初始化

        def _read_register(self, reg):
            return 0

        def _r(self, name, val):
            v = super()._r(name, val)
            if not self.dead:
                return v
            return 0 if name == "temperature" else (0, 0, 0, 0) if name == "calibration_status" else (None, None, None)

    imu, dev, clock = make_imu(tmp_path, ResetBno())

    def run_for(seconds):
        for _ in range(round(seconds / 0.02)):
            clock.t += 0.02
            imu.gyro.sample_once()

    run_for(1.0)
    assert imu.status(clock.t)["ok"]
    dev.dead = True
    run_for(2.0)  # 一直有回應，但沒有有效值
    st = imu.status(clock.t)
    assert st["ok"] is False and "沒有有效的值" in st["error"]
    assert st["age_s"] > 1.0 and st["gyro"] == [None, None, None] and st["tilt_deg"] is None
    dev.dead = False
    run_for(0.1)
    st = imu.status(clock.t)
    assert st["ok"] and "error" not in st
    dev.fail = {"gyro"}  # I2C 一直失敗：照舊是「過期」
    run_for(2.0)
    st = imu.status(clock.t)
    assert not st["ok"] and "過期" in st["error"]


class ResettableBno(FakeBno055):
    """mock：可以「斷電重置」（停在設定模式、值全空）與「斷線」（I2C 丟例外）。重置後暫存器的實際值沒有在實機確認。"""

    def __init__(self):
        super().__init__()
        self._mode, self.unplugged = 0x0C, False

    @property
    def mode(self):
        if self.unplugged:
            raise OSError(6, "No such device or address（fixture）")
        return self._mode

    def _read_register(self, reg):
        return {0x39: 0x00, 0x3A: 0x00}[reg]

    def _r(self, name, val):
        if self.unplugged:
            raise OSError(6, "No such device or address（fixture）")
        val = super()._r(name, val)
        if self._mode == 0x0C:
            return val
        return 0 if name == "temperature" else (0, 0, 0, 0) if name == "calibration_status" else (None, None, None)


def resettable(tmp_path, fail=False):
    calls = []

    def reinit(dev):
        calls.append(dev)
        if fail:
            raise OSError("fixture")
        dev._mode = 0x0C
    dev, clock = ResettableBno(), FakeClock()
    imu = DuckdImu(opener=lambda: (dev, lambda: None, "BNO055（fixture）"), reinit=reinit,
                   calibration_path=tmp_path / "none.json", clock=clock, start_thread=False)

    def run_for(seconds):
        for _ in range(round(seconds / 0.02)):
            clock.t += 0.02
            imu.gyro.sample_once()
    run_for(1.0)
    return imu, dev, clock, calls, run_for


def test_imu_reset_is_reinitialised_and_waits_until_stable(tmp_path, caplog):
    imu, dev, clock, calls, run_for = resettable(tmp_path)
    yaw = imu.gyro.read(clock.t).yaw
    dev._mode = 0x00
    run_for(0.4)
    assert not calls  # 還沒滿 RESET_CONFIRM_S
    run_for(0.2)
    assert len(calls) == 1 and imu.gyro.epoch == 1
    assert "操作模式 0x00、系統狀態 0x00、系統錯誤 0x00" in caplog.text
    run_for(4.0)
    st = imu.status(clock.t)
    assert not st["ok"] and "重新初始化後等" in st["error"] and imu.gyro.read(clock.t) is None
    assert st["reinit"]["settling"] and st["reinit"]["count"] == 1 and st["reinit"]["state"] == "settling"
    errors = st["read_errors"]
    run_for(1.2)
    st = imu.status(clock.t)
    assert st["ok"] and not st["reinit"]["settling"] and st["read_errors"] == errors  # 等穩定不算讀取錯誤
    # 數字接著舊的（不歸零、也不補斷掉那一段）：拿兩次讀值相減的人看不到假的大轉動
    assert 0 <= imu.gyro.read(clock.t).yaw - yaw < 0.2


def test_imu_disconnect_alone_never_reinitialises(tmp_path):
    imu, dev, clock, calls, run_for = resettable(tmp_path)
    dev.unplugged = True
    run_for(5.0)
    assert not calls and "過期" in imu.status(clock.t)["error"]
    dev.unplugged = False  # 接回來、晶片沒重置過：照舊直接恢復
    run_for(0.1)
    assert imu.status(clock.t)["ok"] and not calls and imu.gyro.epoch == 0


def test_imu_dropout_while_settling_restarts_the_wait(tmp_path):
    imu, dev, clock, calls, run_for = resettable(tmp_path)
    dev._mode = 0x00
    run_for(4.0)
    dev.unplugged = True
    run_for(0.1)
    dev.unplugged = False
    run_for(4.0)
    assert imu.gyro.read(clock.t) is None
    run_for(1.2)
    assert imu.gyro.read(clock.t) is not None and len(calls) == 1


def test_imu_cools_down_then_retries_by_itself(tmp_path, caplog):
    """2026-12-28：以前 10 分鐘內 3 次後就停止重試，要重啟 duckd。現在隔滿 30 秒自動再試；沒恢復前照樣沒有航向與傾角。"""
    imu, dev, clock, calls, run_for = resettable(tmp_path)
    assert imu.reinit_view(clock.t)["state"] == "normal"
    for _ in range(3):
        dev._mode = 0x00
        run_for(6.0)
    assert len(calls) == 3 and imu.summary(clock.t)["ok"]  # 前三次立刻救
    dev._mode = 0x00
    run_for(1.0)
    st = imu.status(clock.t)
    assert len(calls) == 3 and st["reinit"]["state"] == "cooldown" and 20 < st["reinit"]["retry_in_s"] < 30
    assert not st["ok"] and "冷卻中" in st["error"] and not imu.summary(clock.t)["ok"]
    assert imu.gyro.read(clock.t) is None and imu.tilt() is None
    epoch = imu.gyro.epoch
    run_for(st["reinit"]["retry_in_s"] - 0.1)
    assert len(calls) == 3 and imu.gyro.read(clock.t) is None  # 冷卻完之前不碰晶片
    run_for(1.0)
    assert len(calls) == 4 and imu.gyro.read(clock.t) is None  # 救回來也要先等連續有效 5 秒
    assert imu.reinit_view(clock.t)["state"] == "settling" and imu.gyro.epoch > epoch
    run_for(5.2)
    st = imu.status(clock.t)
    assert st["ok"] and imu.gyro.read(clock.t) is not None and imu.tilt() is not None
    assert st["reinit"]["state"] == "normal" and st["reinit"]["retry_in_s"] is None
    assert st["reinit"]["resets"] == st["reinit"]["resets_today"] == 4 and st["reinit"]["count"] == 4
    assert sum("後再試" in m for m in caplog.messages) == 1


def test_imu_quick_retries_come_back_after_the_window(tmp_path):
    imu, dev, clock, calls, run_for = resettable(tmp_path)
    for _ in range(3):
        dev._mode = 0x00
        run_for(6.0)
    run_for(600.0)
    dev._mode = 0x00
    run_for(0.7)
    assert len(calls) == 4 and imu.reinit_view(clock.t)["state"] == "settling"


def test_imu_coming_back_during_cooldown_still_has_to_settle(tmp_path):
    imu, dev, clock, calls, run_for = resettable(tmp_path)
    for _ in range(4):
        dev._mode = 0x00
        run_for(6.0)
    assert imu.reinit_view(clock.t)["state"] == "cooldown"
    dev._mode = 0x0C  # 晶片自己回來，沒有經過重新初始化
    run_for(4.0)
    assert imu.gyro.read(clock.t) is None and not imu.summary(clock.t)["ok"]
    run_for(1.2)
    assert imu.gyro.read(clock.t) is not None and imu.reinit_view(clock.t)["state"] == "normal" and len(calls) == 3


def test_imu_never_stops_retrying_and_does_not_flood_the_log(tmp_path, caplog):
    imu, dev, clock, calls, run_for = resettable(tmp_path, fail=True)
    dev._mode = 0x00
    run_for(1800.0)
    r = imu.reinit_view(clock.t)
    assert 55 <= len(calls) <= 62 and r["failed"] == r["count"] == len(calls)  # 每 30 秒左右一次，不放棄
    assert r["resets"] == 1 and imu.gyro.read(clock.t) is None and imu.tilt() is None  # 同一次重置，沒恢復過
    assert sum(m.levelno >= 30 for m in caplog.records) < 20


def test_imu_resets_today_starts_over_at_midnight(tmp_path):
    imu, dev, clock, calls, run_for = resettable(tmp_path)
    day = [datetime.date(2026, 12, 28)]
    imu._today = lambda: day[0]
    dev._mode = 0x00
    run_for(6.0)
    assert imu.reinit_view(clock.t)["resets_today"] == 1
    day[0] = datetime.date(2026, 12, 29)
    assert imu.reinit_view(clock.t)["resets_today"] == 0
    dev._mode = 0x00
    run_for(6.0)
    assert imu.reinit_view(clock.t)["resets_today"] == 1 and imu.reinit_view(clock.t)["resets"] == 2


def test_new_heading_epoch_voids_bias_and_running_turn(tmp_path):
    """重新初始化後不沿用舊的零點偏差與轉向起點；停掉的轉向不自己續走，要重新出力。"""
    t, bus, g, now = started(tmp_path)
    assert t.turn(90, "a", 1.0, None, now)["ok"]
    now = run(t, now, 0.1)
    core = t.core
    assert core.turn.active and core.bias.ready
    g.epoch = 1
    now = run(t, now, DT)
    assert not core.turn.active and core.turn.result == "imu_lost"
    assert core.heading_problem(now)[0] == "imu_bias_not_ready"
    assert core.heading_snapshot(now)["epoch"] == 1
    now = run(t, now, 3.0)
    assert core.bias.ready and not core.turn.active


def test_imu_bad_calibration_file_is_invalid(tmp_path):
    imu, _, _ = make_imu(tmp_path, cal="{not json")
    assert imu.scale_source == "invalid" and imu.calibration.error
    assert imu.gyro is not None  # 照樣讀（畫面看得到），但 track_core 會拒絕開車


def test_imu_open_failure_reported(tmp_path):
    def opener():
        raise ImuOpenError("BNO055 打不開（fixture）")
    imu = DuckdImu(opener=opener, calibration_path=tmp_path / "none.json", start_thread=False)
    st = imu.status(0.0)
    assert not st["ok"] and "打不開" in st["error"]
    t, bus, _ = rig(tmp_path, gyro=False)
    t.core.set_heading(imu.gyro, required=True)  # 和 __main__ 一樣：來源照接，還沒有讀值
    now = run(t, 0.0, 1.2)
    assert t.start(now)["reason"] == "imu_unavailable"


def test_local_imu_status(tmp_path):
    h = make_harness()
    r = handle(h.core, None, {"cmd": "imu-status"}, now=h.t)
    assert not r["ok"] and r["code"] == "imu_unavailable"
    imu, dev, clock = make_imu(tmp_path)
    clock.t += 0.02
    imu.gyro.sample_once()
    h.core.imu = imu
    r = handle(h.core, None, {"cmd": "imu-status"}, now=clock.t)
    assert r["ok"] and r["gyro"][2] == 0.5 and r["bias_ready"] is None
    st = handle(h.core, None, {"cmd": "status"}, now=h.t)["imu"]  # duckd-ctl status 看得出重置處理到哪裡
    assert st["ok"] and st["reinit"]["state"] == "normal" and st["reinit"]["resets_today"] == 0
    h.core.imu = None
    assert handle(h.core, None, {"cmd": "status"}, now=h.t)["imu"] is None


def test_odometry_read_time_and_age(tmp_path):
    """odometry.t／age_s（C 線 2026-12-20 提案）：最後一次更新里程的時間；讀位置失敗那幾圈 t 不動、age_s 變大。"""
    t, bus, g, now = started(tmp_path)
    od = t.snapshot(now)["odometry"]
    assert od["t"] is None and od["age_s"] is None  # off 時只讀陀螺儀，還沒更新過里程
    assert t.command(0.05, 0.0, 0.0, 1.0, now)["ok"]
    now = run(t, now, 0.5)
    od = t.snapshot(now)["odometry"]
    assert od["t"] == round(now, 4) and od["age_s"] == 0.0
    t_ok = od["t"]
    t.core.fast_positions = lambda: None  # 模擬讀不到鏈輪位置：里程不更新
    later = run(t, now, 0.3)
    od = t.snapshot(later)["odometry"]
    assert od["t"] == t_ok
    assert abs(od["age_s"] - (later - now)) < 1e-3
    # 和 heading.t 同一個時鐘（duckd 的 monotonic；這裡是測試時鐘）
    h = t.snapshot(later)["heading"]
    assert h["t"] is not None and abs(h["t"] - od["t"]) < 1.0
