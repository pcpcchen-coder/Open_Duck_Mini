"""track_core 的航向回饋（ADR-0027，J1）：模擬匯流排＋假陀螺儀，不需要硬體。

假陀螺儀（`FakeGyro`，mock）：照兩顆輪子的速度暫存器算運動學轉速，乘「有效比例」0.61 當成車身真的轉速
（模擬原地轉打滑，2026-12-19 木地板量的數字），再加一個固定的零點偏差。**不代表真實 BNO055。**

測的是：
- 單一路徑（`required=True`）：沒有來源、讀不到、零點偏差沒估過、IMU 校正檔壞了 → 不出力，錯誤碼 imu_*。
- 靜止時順便估零點偏差；開機後第一次出發才要等。
- 內迴路：車身指令 0.4 rad/s，有效比例 0.61 時實際轉速追到 0.4；applied 回報車身轉速；轉速優先、vx 讓路。
- 轉到角度：到 90°、心跳斷了停、被車身指令取消、IMU 斷了停（imu_lost）、超過 720° 拒絕、0° 立刻到。
- IMU 讀不到 0.3 s、陀螺儀卡住（和鏈輪對不上 1 s）→ 照斜坡停車並鎖住。
- 指令期限：呼叫端不再送就停，之後零點偏差繼續更新。
"""
import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from servo_console.bus import MockBus  # noqa: E402
from servo_console.track_core import (  # noqa: E402
    IMU_BIAS_NOT_READY,
    IMU_CALIBRATION_INVALID,
    IMU_UNAVAILABLE,
    TrackCore,
    TrackCoreError,
)

from duck_tracks.calibration import TrackCalibration, calibrated  # noqa: E402
from duck_tracks.heading import DEG, HeadingReading, turn_timeout_s  # noqa: E402
from duck_tracks.imu_calibration import ImuCalibration, ImuCalibrationStatus  # noqa: E402

#: fixture：數值同 2026-12-19 實機 T3 的校正結果（左 40 −1、右 41 +1），這裡只是測試資料
T3_CAL = calibrated(TrackCalibration(40, 41, -1, 1, "fixture（數值同 2026-12-19 實機 T3）"))
TRUE_BIAS = 0.004  # rad/s，假陀螺儀的零點偏差（mock）
EFF = 0.61
DT = 0.05


class Clock:
    def __init__(self):
        self.t = 1000.0


class FakeGyro:
    """mock 航向來源：照輪子速度暫存器算車身轉速（× 有效比例），加零點偏差；`dead=True` 讀不到。"""

    def __init__(self, core: TrackCore, bus: MockBus, eff: float = EFF, true_bias: float = TRUE_BIAS):
        self.core, self.bus, self.eff, self.true_bias = core, bus, eff, true_bias
        self.bias = 0.0
        self.scale = 1.0
        self.dead = False
        self.stuck = False  # 讀值一直是零點偏差（陀螺儀卡住）
        self.true_yaw = 0.0
        self.yaw = 0.0
        self._t = None
        self.errors = 0

    def describe(self):
        return "假陀螺儀（mock）"

    def body_rate(self) -> float:
        cfg = self.core.drive.cfg
        def steps(i):
            raw = self.bus.speed_reg[i]
            return -(raw & 0x7FFF) if raw & 0x8000 else raw
        if not all(self.bus.torque[i] for i in self.core.ids):
            return 0.0
        spm = cfg.steps_per_meter
        vl = steps(self.core.left_id) * cfg.left_sign / spm
        vr = steps(self.core.right_id) * cfg.right_sign / spm
        return self.eff * (vr - vl) / cfg.track_width_m

    def raw_rate(self):
        if self.dead:
            return None
        return self.true_bias + (0.0 if self.stuck else self.body_rate())

    def set_bias(self, b):
        self.bias = b

    def read(self, now):
        true = self.body_rate()
        if self._t is not None and now > self._t:
            self.true_yaw += true * (now - self._t)
        raw = self.raw_rate()
        if raw is None:
            self._t = now
            return None
        rate = self.scale * (raw - self.bias)
        if self._t is not None and now > self._t:
            self.yaw += rate * (now - self._t)
        self._t = now
        return HeadingReading(now, self.yaw, rate)


def make(required=True, calibration=None, attach=True, bias_known=False):
    bus = MockBus([40, 41])
    bus.open()
    bus._wheel_init()
    bus.mode.update({40: 1, 41: 1})
    bus.drive_dt = DT
    core = TrackCore(T3_CAL, removed_ids=())
    gyro = FakeGyro(core, bus)
    if attach:
        core.set_heading(gyro, calibration=calibration, required=required, bias_known=bias_known)
    return core, bus, gyro, Clock()


def idle(core, clock, seconds):
    for _ in range(int(round(seconds / DT))):
        clock.t += DT
        core.idle(clock.t)


def run(core, bus, clock, seconds, each=None):
    res = []
    for _ in range(int(round(seconds / DT))):
        clock.t += DT
        if each:
            each(clock.t)
        res.append(core.cycle(bus, clock.t))
    return res


def ready(core, bus, clock):
    idle(core, clock, 1.2)
    core.torque_on(bus, now=clock.t)


# ------------------------------------------------------------ 不能出力的情況
def test_required_without_source_refuses():
    core, bus, _, clock = make(attach=False)
    core.set_heading(None, required=True)
    with pytest.raises(TrackCoreError) as e:
        core.torque_on(bus, now=clock.t)
    assert e.value.code == IMU_UNAVAILABLE
    assert not any(bus.torque[i] for i in (40, 41))
    with pytest.raises(TrackCoreError) as e:
        core.command_body(0.05, 0.0, clock.t)
    assert e.value.code == IMU_UNAVAILABLE


def test_bias_not_ready_blocks_first_start_only():
    core, bus, gyro, clock = make()
    clock.t += DT
    with pytest.raises(TrackCoreError) as e:
        core.torque_on(bus, now=clock.t)
    assert e.value.code == IMU_BIAS_NOT_READY
    idle(core, clock, 1.2)
    assert core.bias.ready
    assert core.bias.bias == pytest.approx(TRUE_BIAS, abs=1e-9)
    assert gyro.bias == pytest.approx(TRUE_BIAS, abs=1e-9)  # 寫回來源（來源自己扣）
    core.torque_on(bus, now=clock.t)
    assert all(bus.torque[i] for i in (40, 41))
    # 之後出發不等：關扭力、馬上再開
    core.torque_off(bus)
    core.torque_on(bus, now=clock.t + DT)


def test_imu_unreadable_refuses():
    core, bus, gyro, clock = make()
    idle(core, clock, 1.2)
    gyro.dead = True
    with pytest.raises(TrackCoreError) as e:
        core.torque_on(bus, now=clock.t + DT)
    assert e.value.code == IMU_UNAVAILABLE


def test_heading_problem_text_after_reinit():
    """IMU 重新初始化（epoch +1）後，原因不能寫成「從沒讀到」或「開機後第一次」；錯誤碼不變。"""
    core, _, gyro, clock = make()
    gyro.dead = True
    idle(core, clock, 0.2)
    code, text = core.heading_problem(clock.t)
    assert code == IMU_UNAVAILABLE and "從沒讀到" in text  # 開機後真的沒讀到過
    gyro.dead = False
    idle(core, clock, 1.2)
    assert core.heading_problem(clock.t) is None
    gyro.dead, gyro.epoch = True, 1
    idle(core, clock, 0.2)
    code, text = core.heading_problem(clock.t)
    assert code == IMU_UNAVAILABLE and "重新初始化後還沒有可用的讀值" in text and "從沒讀到" not in text
    gyro.dead = False
    idle(core, clock, 0.2)
    code, text = core.heading_problem(clock.t)
    assert code == IMU_BIAS_NOT_READY and "IMU 重新初始化後都要等這個" in text and "第一次" not in text


def test_invalid_imu_calibration_refuses_and_missing_is_default():
    bad = ImuCalibrationStatus("/x/imu_calibration.json", error="gyro_z_scale 5 不在 0.8～1.2")
    core, bus, _, clock = make(calibration=bad)
    idle(core, clock, 1.2)
    with pytest.raises(TrackCoreError) as e:
        core.torque_on(bus, now=clock.t)
    assert e.value.code == IMU_CALIBRATION_INVALID
    assert core.heading_snapshot(clock.t)["scale_source"] == "invalid"
    core2, _, _, _ = make(calibration=ImuCalibrationStatus("/x/imu_calibration.json"))
    assert core2.scale_source == "default"
    core3, _, _, _ = make(calibration=ImuCalibrationStatus("/x", ImuCalibration(0.972, "fixture")))
    assert core3.scale_source == "file"


def test_bias_not_updated_while_moving_or_head_shaking():
    core, bus, gyro, clock = make()
    gyro.true_bias = 0.0
    idle(core, clock, 1.2)
    assert core.bias.updates >= 1
    n = core.bias.updates
    # 車身在晃（讀值範圍 > 門檻）：那一段丟掉
    flip = [0.0]
    def shake(t):
        flip[0] = 0.03 if flip[0] <= 0 else -0.03
        gyro.true_bias = flip[0]
    for _ in range(40):
        clock.t += DT
        shake(clock.t)
        core.idle(clock.t)
    assert core.bias.updates == n


# ------------------------------------------------------------ 內迴路、applied、vx 讓路
def test_rate_loop_tracks_body_rate_through_slip():
    core, bus, gyro, clock = make()
    ready(core, bus, clock)
    run(core, bus, clock, 4.0, each=lambda t: core.command_body(0.0, 0.4, t))
    # 最後 1 s 的平均實際轉速（假陀螺儀的真轉速）
    y0 = gyro.true_yaw
    run(core, bus, clock, 1.0, each=lambda t: core.command_body(0.0, 0.4, t))
    assert (gyro.true_yaw - y0) / 1.0 == pytest.approx(0.4, rel=0.05)
    ex = core.status_extras(clock.t)
    assert ex["applied"]["yaw"] == pytest.approx(0.4, rel=0.05)  # 車身轉速，不是運動學轉速
    assert core.rate_out.kin_rate > 0.4 / EFF * 0.9  # 運動學給得比較大（補打滑）
    assert ex["heading"]["ok"] and ex["heading"]["bias_ready"]
    assert ex["yaw_max_body"] == pytest.approx(0.62, abs=0.01)


def test_yaw_priority_vx_yields():
    core, bus, gyro, clock = make()
    ready(core, bus, clock)
    run(core, bus, clock, 3.0, each=lambda t: core.command_body(0.11, 0.5, t))
    ex = core.status_extras(clock.t)
    assert ex["vx_yielded"] is True
    assert ex["vx_requested"] == pytest.approx(0.11)
    assert ex["applied"]["vx"] < 0.11
    assert not core.last_out.clamped  # 讓路之後 limit_pair 不用再等比例縮


def test_command_clamped_to_achievable_rate():
    core, bus, _, clock = make()
    ready(core, bus, clock)
    r = core.command_body(0.0, 2.0, clock.t)
    assert r["yaw_clamped"] is True and r["yaw_max_body"] == pytest.approx(core.yaw_max_body, abs=1e-4)


def test_deadman_stops_and_bias_resumes():
    core, bus, gyro, clock = make()
    ready(core, bus, clock)
    core.command_body(0.05, 0.0, clock.t)
    run(core, bus, clock, 2.0)
    assert core.last_out.stopped and core.last_out.deadman
    assert core._body is None
    n = core.bias.updates
    run(core, bus, clock, 1.5)
    assert core.bias.updates > n  # 停著（扭力開、速度 0）時零點偏差照常更新


# ------------------------------------------------------------ 轉到角度
def test_turn_to_90_reaches():
    core, bus, gyro, clock = make()
    ready(core, bus, clock)
    snap = core.turn_to(90, "t1", clock.t)
    assert snap["active"] and snap["timeout_s"] == pytest.approx(30.0)
    run(core, bus, clock, 15.0, each=lambda t: core.turn_to(90, "t1", t))
    assert core.turn.result == "reached"
    assert gyro.true_yaw / DEG == pytest.approx(90, abs=3)
    assert core.last_out.stopped
    # 結束後同一個 turn_id 再送只回結果
    assert core.turn_to(90, "t1", clock.t)["result"] == "reached"


def test_turn_negative_is_clockwise():
    core, bus, gyro, clock = make()
    ready(core, bus, clock)
    core.turn_to(-45, "r", clock.t)
    run(core, bus, clock, 10.0, each=lambda t: core.turn_to(-45, "r", t))
    assert core.turn.result == "reached"
    assert gyro.true_yaw / DEG == pytest.approx(-45, abs=3)


def test_turn_heartbeat_lost_stops():
    core, bus, gyro, clock = make()
    ready(core, bus, clock)
    core.turn_to(180, "hb", clock.t)
    run(core, bus, clock, 1.0)  # 沒有心跳
    assert core.turn.result == "heartbeat_lost"
    run(core, bus, clock, 1.0)
    assert core.last_out.stopped


def test_turn_cancelled_by_body_command():
    core, bus, _, clock = make()
    ready(core, bus, clock)
    core.turn_to(90, "c", clock.t)
    run(core, bus, clock, 0.3, each=lambda t: core.turn_to(90, "c", t))
    core.command_body(0.0, 0.0, clock.t)
    assert core.turn.result == "cancelled"
    core.turn_to(90, "c2", clock.t)
    core.stop_command(clock.t)
    assert core.turn.result == "cancelled"


def test_turn_imu_lost():
    core, bus, gyro, clock = make()
    ready(core, bus, clock)
    core.turn_to(180, "i", clock.t)
    run(core, bus, clock, 1.0, each=lambda t: core.turn_to(180, "i", t))
    gyro.dead = True
    res = run(core, bus, clock, 0.6, each=lambda t: core.turn.active and core.turn_to(180, "i", t))
    assert any(r.tripped for r in res)
    assert core.turn.result == "imu_lost"
    assert core.drive.estop_reason and "IMU" in core.drive.estop_reason
    with pytest.raises(TrackCoreError):
        core.turn_to(90, "again", clock.t)


def test_turn_limits_and_zero():
    core, bus, _, clock = make()
    ready(core, bus, clock)
    with pytest.raises(TrackCoreError) as e:
        core.turn_to(721, "big", clock.t)
    assert e.value.code == "invalid"
    assert core.turn_to(0, "zero", clock.t)["result"] == "reached"
    assert core.turn_to(720, "max", clock.t)["timeout_s"] == pytest.approx(70.0)
    assert turn_timeout_s(90) == pytest.approx(30.0) and turn_timeout_s(-720) == pytest.approx(70.0)


def test_turn_needs_heading_even_when_not_required():
    core, bus, _, clock = make(attach=False)
    with pytest.raises(TrackCoreError) as e:
        core.turn_to(90, "x", clock.t)
    assert e.value.code == IMU_UNAVAILABLE


def test_turn_max_yaw_caps_rate():
    core, bus, _, clock = make()
    ready(core, bus, clock)
    snap = core.turn_to(90, "slow", clock.t, max_yaw=0.1)
    assert snap["max_rate"] == pytest.approx(0.1)


# ------------------------------------------------------------ 開車中 IMU 出問題
def test_imu_dropout_while_driving_stops_within_timeout():
    core, bus, gyro, clock = make()
    ready(core, bus, clock)
    run(core, bus, clock, 1.0, each=lambda t: core.command_body(0.08, 0.0, t))
    gyro.dead = True
    res = run(core, bus, clock, 0.5, each=lambda t: core.drive.estop_reason or core.command_body(0.08, 0.0, t))
    first = next(k for k, r in enumerate(res) if r.tripped)
    assert (first + 1) * DT <= 0.3 + 2 * DT
    assert "IMU" in core.drive.estop_reason
    with pytest.raises(TrackCoreError) as e:
        core.command_body(0.05, 0.0, clock.t)
    assert e.value.code == "estop"
    run(core, bus, clock, 1.0)
    assert core.last_out.stopped  # 照減速斜坡停下


def test_stuck_gyro_trips_plausibility():
    core, bus, gyro, clock = make()
    ready(core, bus, clock)
    gyro.stuck = True
    res = run(core, bus, clock, 3.0, each=lambda t: core.drive.estop_reason or core.command_body(0.0, 0.4, t))
    assert any(r.tripped for r in res)
    assert "鏈輪對不上" in core.drive.estop_reason
    assert core.heading_fault[0] == "imu_lost"


def test_not_required_without_source_keeps_old_path():
    """J1 不改既有路徑：沒接航向（required=False）時 drive.command 照舊（A2 之前的 duckd、控制台）。"""
    core, bus, _, clock = make(attach=False)
    core.torque_on(bus, now=clock.t)
    run(core, bus, clock, 1.0, each=lambda t: core.drive.command(0.05, 0.0, t))
    assert core.last_out.left_mps > 0
    assert core.status_extras(clock.t)["heading"]["ok"] is False
    assert core.status_extras(clock.t)["heading"]["reason"] is None


def test_heading_snapshot_fields():
    core, bus, gyro, clock = make()
    idle(core, clock, 1.2)
    h = core.heading_snapshot(clock.t)
    for k in ("ok", "required", "reason", "age_s", "yaw_deg", "rate_avg", "bias_ready", "bias", "scale",
              "scale_source", "source"):
        assert k in h
    assert h["ok"] and h["age_s"] == pytest.approx(0.0)
    gyro.dead = True
    idle(core, clock, 0.5)
    h = core.heading_snapshot(clock.t)
    assert not h["ok"] and h["reason"] == IMU_UNAVAILABLE and h["age_s"] > 0.3
    assert math.isfinite(h["yaw_deg"])
