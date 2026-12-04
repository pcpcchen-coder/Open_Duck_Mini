"""跌倒偵測（duckd/fall.py）：合成的 IMU 讀值（mock），**不是實機驗證**。"""
import math

import pytest

from duckd.fall import FallDetector, direction, tilt_deg

G = 9.81


def accel_pitch(deg):  # 往前倒 deg 度（機身 x 往下轉）
    r = math.radians(deg)
    return (-G * math.sin(r), 0.0, G * math.cos(r))


def accel_roll(deg):  # 往左倒
    r = math.radians(deg)
    return (0.0, -G * math.sin(r), G * math.cos(r))


def test_tilt_from_gravity():
    assert tilt_deg((0, 0, G)) == pytest.approx(0)
    assert tilt_deg(accel_pitch(30)) == pytest.approx(30, abs=0.01)
    assert tilt_deg((0, 0, -G)) == pytest.approx(180)
    assert tilt_deg((0, 0, 0)) is None and tilt_deg(None) is None and tilt_deg((math.nan, 0, 1)) is None


def test_direction_signs():
    assert direction(accel_pitch(60)) == "forward" and direction(accel_pitch(-60)) == "back"
    assert direction(accel_roll(60)) == "left" and direction(accel_roll(-60)) == "right"
    assert direction((0.1, 0.1, G)) is None  # 幾乎直立：不判斷方向


def test_fallen_needs_hold_time_and_latches():
    f = FallDetector()
    assert not f.update(0.0, accel_pitch(60)).fallen
    assert not f.update(0.1, accel_pitch(60)).fallen
    s = f.update(0.25, accel_pitch(60))
    assert s.fallen and s.direction == "forward"
    assert f.update(0.3, accel_pitch(0)).fallen  # 鎖住，要人工復位
    assert f.reset() and not f.state.fallen


def test_brief_spike_is_not_a_fall():
    f = FallDetector()
    f.update(0.0, accel_pitch(60))
    f.update(0.1, accel_pitch(10))  # 回來了：計時重來
    f.update(0.25, accel_pitch(60))
    assert not f.state.fallen


def test_falling_warning_uses_gyro_magnitude_only():
    f = FallDetector()
    for gyro in ((3.0, 0, 0), (-3.0, 0, 0), (0, 0, 3.0), (0, -2.2, -1.5)):  # 正負號、軸都不影響
        f = FallDetector()
        assert f.update(0.0, accel_pitch(30), gyro).falling, gyro
    assert not FallDetector().update(0.0, accel_pitch(10), (3.0, 0, 0)).falling  # 傾角小：不算
    assert not FallDetector().update(0.0, accel_pitch(30), (1.0, 0, 0)).falling  # 轉得慢：不算
    assert not FallDetector().update(0.0, accel_pitch(30), None).falling  # 沒有陀螺儀：不判斷


def test_events_are_reported_once():
    f = FallDetector()
    f.update(0.0, accel_pitch(30), (3, 0, 0))
    f.update(0.1, accel_pitch(50), (3, 0, 0))
    f.update(0.35, accel_pitch(50), (3, 0, 0))
    kinds = [k for k, _ in f.pop_events()]
    assert kinds == ["falling", "fallen"] and f.pop_events() == []


def test_relative_tilt_against_baseline():
    f = FallDetector()
    f.set_baseline(accel_roll(5))
    assert f.update(0.0, accel_roll(15)).rel_tilt_deg == pytest.approx(10, abs=0.1)
    f.update(0.1, accel_roll(22))
    s = f.update(0.35, accel_roll(22))
    assert s.rel_over and not s.fallen
    assert ("tilt_stop", {"rel_tilt_deg": s.rel_tilt_deg}) in f.pop_events()
    assert not f.update(0.4, accel_roll(8)).rel_over


def test_rel_stop_threshold_can_only_be_tightened():
    f = FallDetector(rel_stop_deg=10)
    f.set_baseline(accel_roll(5))
    f.update(0.0, accel_roll(17))
    assert f.update(0.25, accel_roll(17)).rel_over  # 12° > 10°
    assert FallDetector(rel_stop_deg=30).rel_stop_deg == 15.0  # 不能放寬
    assert FallDetector(rel_stop_deg=1).rel_stop_deg == 5.0
