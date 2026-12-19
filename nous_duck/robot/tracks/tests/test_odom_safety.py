"""里程與安全條件。"""
import math

import pytest

from duck_tracks.drive import TRACK_WIDTH_M, DriveConfig
from duck_tracks.odom import Odometry
from duck_tracks.safety import Limits, SafetyMonitor
from duck_tracks.wheel import STATUS_ANGLE, STATUS_CURRENT, STATUS_OVERHEAT, STATUS_OVERLOAD, STATUS_VOLTAGE, Telemetry

REV = 4096


# 里程 -----------------------------------------------------------------------


def test_one_revolution_straight_is_144_mm():
    o = Odometry(DriveConfig(left_sign=1, right_sign=-1))
    # 右邊安裝反向：往前走時右舵機位置往負的方向轉
    p = o.update(REV, -REV)
    assert p.x == pytest.approx(0.144, abs=1e-6)
    assert p.y == pytest.approx(0.0, abs=1e-9)
    assert p.theta == pytest.approx(0.0, abs=1e-9)
    assert p.distance == pytest.approx(0.144, abs=1e-6)
    assert p.yaw_source == "tracks" and not p.yaw_reliable


def test_spin_in_place_from_track_difference():
    cfg = DriveConfig(left_sign=1, right_sign=-1)
    o = Odometry(cfg)
    # 左履帶往後、右履帶往前各 d → 轉角 2d/B
    d_steps = 1000
    p = o.update(-d_steps, -d_steps)
    d = d_steps / REV * 0.144
    assert p.theta == pytest.approx(2 * d / TRACK_WIDTH_M)
    assert p.x == pytest.approx(0.0, abs=1e-12)
    assert p.distance == pytest.approx(0.0, abs=1e-12)


def test_quarter_circle_arc():
    cfg = DriveConfig(left_sign=1, right_sign=1)
    o = Odometry(cfg)
    radius = 0.5  # 車身中心的轉彎半徑
    arc = math.pi / 2
    n = 400
    spm = cfg.steps_per_meter
    for _ in range(n):
        dl = (radius - TRACK_WIDTH_M / 2) * arc / n * spm
        dr = (radius + TRACK_WIDTH_M / 2) * arc / n * spm
        o.update(dl, dr)
    p = o.pose
    assert p.theta == pytest.approx(math.pi / 2, abs=1e-6)
    assert p.x == pytest.approx(radius, abs=1e-4)
    assert p.y == pytest.approx(radius, abs=1e-4)


def test_gyro_overrides_track_yaw():
    o = Odometry(DriveConfig(left_sign=1, right_sign=1))
    # 履帶差說轉很多（打滑），陀螺儀說只轉 0.1 rad/s × 1 s
    p = o.update(-2000, 2000, gyro_yaw_rate=0.1, dt=1.0)
    assert p.theta == pytest.approx(0.1)
    assert p.yaw_source == "gyro" and p.yaw_reliable
    with pytest.raises(ValueError):
        o.update(0, 0, gyro_yaw_rate=0.1)


def test_turned_accumulates_past_pi():
    o = Odometry(DriveConfig(left_sign=1, right_sign=1))
    for _ in range(10):
        o.update(0, 0, gyro_yaw_rate=1.0, dt=1.0)
    assert o.pose.turned == pytest.approx(10.0)
    assert -math.pi <= o.pose.theta <= math.pi


# 安全 -----------------------------------------------------------------------


def tel(sid=40, temp=30, volt=7.4, status=0, current_ma=200.0):
    return Telemetry(sid=sid, position_raw=0, speed_steps=0, load_pct=0, voltage_v=volt, temp_c=temp,
                     status=status, moving=0, current_ma=current_ma)


def test_normal_sample_no_stop():
    m = SafetyMonitor()
    v = m.check({40: tel(), 41: tel(41)}, 0.0)
    assert not v.stop and v.warnings == []


def test_temperature_warn_and_stop():
    m = SafetyMonitor()
    v = m.check({40: tel(temp=60)}, 0.0)
    assert not v.stop and "60" in v.warnings[0]
    v = m.check({40: tel(temp=65)}, 0.1)  # 第 1 筆過門檻：只警告（最近 3 筆要有 2 筆）
    assert not v.stop and "單筆溫度 65" in v.warnings[0]
    v = m.check({40: tel(temp=65)}, 0.2)
    assert v.stop and "溫度" in v.reasons[0]
    # 鎖住：溫度降回來也不會自己解除
    assert m.check({40: tel(temp=40)}, 0.3).stop


def test_low_voltage_stop():
    m = SafetyMonitor()
    assert not m.check({40: tel(volt=6.6)}, 0.0).stop
    v = m.check({40: tel(volt=6.5)}, 0.1)
    assert not v.stop and "單筆電壓 6.5" in v.warnings[0]
    v = m.check({40: tel(volt=6.5)}, 0.2)
    assert v.stop and "電壓" in v.reasons[0]


@pytest.mark.parametrize("bit", [STATUS_OVERHEAT, STATUS_OVERLOAD, STATUS_CURRENT])
def test_status_bits_stop(bit):
    v = SafetyMonitor().check({40: tel(status=bit)}, 0.0)
    assert v.stop


@pytest.mark.parametrize("bit", [STATUS_VOLTAGE, STATUS_ANGLE])
def test_other_status_bits_only_warn(bit):
    v = SafetyMonitor().check({40: tel(status=bit)}, 0.0)
    assert not v.stop and v.warnings


def test_stall_needs_sustained_current():
    m = SafetyMonitor(Limits(stall_current_a=1.5, stall_hold_s=1.0))
    assert not m.check({40: tel(current_ma=1600)}, 0.0).stop
    assert not m.check({40: tel(current_ma=-1600)}, 0.9).stop  # 方向位元不影響大小
    v = m.check({40: tel(current_ma=1600)}, 1.0)
    assert v.stop and "堵轉" in v.reasons[0]


def test_stall_timer_resets_when_current_drops():
    m = SafetyMonitor()
    m.check({40: tel(current_ma=1600)}, 0.0)
    m.check({40: tel(current_ma=300)}, 0.5)
    m.check({40: tel(current_ma=1600)}, 0.6)
    assert not m.check({40: tel(current_ma=1600)}, 1.5).stop
    assert m.check({40: tel(current_ma=1600)}, 1.6).stop


def test_consecutive_read_failures_stop():
    m = SafetyMonitor(Limits(bus_fail_limit=3))
    assert not m.check({40: None, 41: tel(41)}, 0.0).stop
    assert not m.check({40: None, 41: tel(41)}, 0.1).stop
    m2 = SafetyMonitor(Limits(bus_fail_limit=3))
    m2.check({40: None}, 0.0)
    m2.check({40: tel()}, 0.1)  # 中間成功一次就重新計數
    m2.check({40: None}, 0.2)
    assert not m2.check({40: None}, 0.3).stop
    v = m.check({40: None, 41: tel(41)}, 0.2)
    assert v.stop and "匯流排" in v.reasons[0]


def test_reasons_recorded_once_per_kind():
    m = SafetyMonitor()
    for i in range(5):
        m.check({40: tel(temp=70 + i)}, i * 0.1)
    assert len(m.reasons) == 1
