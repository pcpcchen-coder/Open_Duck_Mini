"""跌倒偵測（duckd/fall.py）：合成的 IMU 讀值（mock），**不是實機驗證**。"""
import math

import pytest

from duckd.fall import BASE_SKIP, BASE_WAIT, FallDetector, direction, tilt_deg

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


DT = 0.02


def roll_to(f, t, from_deg, to_deg, secs):
    """往左倒（accel_roll 的方向）從 from_deg 轉到 to_deg，陀螺儀和加速度一致（機身繞 x 軸轉，往左倒是 ω_x < 0）。"""
    n = max(1, round(secs / DT))
    w = -math.radians(to_deg - from_deg) / (n * DT)
    s = None
    for i in range(1, n + 1):
        t += DT
        s = f.update(t, accel_roll(from_deg + (to_deg - from_deg) * i / n), (w, 0.0, 0.0))
    return t, s


def hold(f, t, deg, secs, extra=(0.0, 0.0, 0.0)):
    s = None
    for _ in range(max(1, round(secs / DT))):
        t += DT
        a = accel_roll(deg)
        s = f.update(t, (a[0] + extra[0], a[1] + extra[1], a[2] + extra[2]), (0.0, 0.0, 0.0))
    return t, s


def test_relative_tilt_against_baseline():
    f = FallDetector()
    f.set_baseline(accel_roll(5))
    t, s = hold(f, 0.0, 5, 0.1)
    assert s.rel_tilt_deg == pytest.approx(0, abs=0.1)
    t, s = roll_to(f, t, 5, 15, 0.3)
    assert s.rel_tilt_deg == pytest.approx(10, abs=0.5)
    t, s = roll_to(f, t, 15, 22, 0.1)
    t, s = hold(f, t, 22, 0.25)
    assert s.rel_over and not s.fallen
    assert ("tilt_stop", {"rel_tilt_deg": s.rel_tilt_deg}) in f.pop_events()
    t, s = roll_to(f, t, 22, 8, 0.3)
    assert not s.rel_over


def test_sideways_acceleration_fools_raw_but_not_complementary():
    """C 線 PR #160 的合成情況 1：機身沒轉、側向加速度 3 m/s² 0.3 秒。舊算法約 17°，互補濾波 < 8°，不會停。"""
    f = FallDetector(rel_stop_deg=10)
    f.set_baseline((0.0, 0.0, G))
    t, _ = hold(f, 0.0, 0, 0.1)
    peak_raw = peak = 0.0
    for _ in range(15):
        t, s = hold(f, t, 0, DT, extra=(0.0, 3.0, 0.0))
        peak_raw, peak = max(peak_raw, s.rel_tilt_raw_deg), max(peak, s.rel_tilt_deg)
    assert peak_raw == pytest.approx(math.degrees(math.atan2(3.0, G)), abs=0.1)
    assert peak < 8.0
    t, s = hold(f, t, 0, 0.5)
    assert not s.rel_over and f.pop_events() == []


def test_real_tilt_tracked_by_gyro():
    """合成情況 2：真的往左倒 20°（0.5 秒內）：互補濾波靠陀螺儀跟上，誤差 < 1°。"""
    f = FallDetector()
    f.set_baseline((0.0, 0.0, G))
    t, _ = hold(f, 0.0, 0, 0.1)
    t, s = roll_to(f, t, 0, 20, 0.5)
    assert s.rel_tilt_deg == pytest.approx(20, abs=1.0)
    assert s.rel_tilt_raw_deg == pytest.approx(20, abs=0.1)


def test_impact_spike_is_gated():
    """合成情況 3：落地衝擊 |a| ≈ 2g 的一筆不拿來修正，互補濾波不動；舊算法會跳。"""
    f = FallDetector()
    f.set_baseline((0.0, 0.0, G))
    t, _ = hold(f, 0.0, 0, 0.1)
    s = f.update(t + DT, (0.0, 8.0, 2 * G), (0.0, 0.0, 0.0))
    assert s.rel_tilt_raw_deg > 10.0
    assert s.rel_tilt_deg < 0.05


def test_stale_samples_do_not_integrate():
    """上游暫停時 IMU 是同一筆：fresh=False 不積分陀螺儀（否則凍結的 ω 會一直轉 g）。"""
    f = FallDetector()
    f.set_baseline((0.0, 0.0, G))
    t, _ = hold(f, 0.0, 0, 0.1)
    for i in range(100):
        s = f.update(t + DT * (i + 1), (0.0, 0.0, G), (0.5, 0.0, 0.0), fresh=False)
    assert s.rel_tilt_deg == pytest.approx(0, abs=0.01)


def test_gap_realigns_to_accel():
    """兩筆之間隔超過 0.1 s（暫停後）：不拿上一筆的 ω 積分整段，直接用加速度對齊。"""
    f = FallDetector()
    f.set_baseline((0.0, 0.0, G))
    t, _ = hold(f, 0.0, 0, 0.1)
    s = f.update(t + 3.0, accel_roll(6), (2.0, 0.0, 0.0))
    assert s.rel_tilt_deg == pytest.approx(6, abs=0.1)


def test_baseline_is_average_of_still_samples():
    f = FallDetector()
    f.begin_baseline()
    t = 0.0
    for _ in range(BASE_SKIP):  # 暫停前留下的舊讀值：丟掉
        t += DT
        f.update(t, accel_roll(30), (0.0, 0.0, 0.0))
    t += DT
    s = f.update(t, accel_roll(20), (1.0, 0.0, 0.0))  # 在動：不算進基準
    assert s.rel_tilt_deg is None and not s.baseline_ready
    for deg in (4, 6, 4, 6, 5):
        t += DT
        s = f.update(t, accel_roll(deg), (0.0, 0.0, 0.0))
    assert tilt_deg(f.baseline) == pytest.approx(5, abs=0.05)
    assert s.baseline_ready and not s.baseline_fallback and s.rel_tilt_deg is not None


def test_stale_samples_after_resume_are_skipped():
    """整合線 2026-12-05：resume 後最先的 2 筆是上次停下那一刻的舊讀值（今天凍結在 6.4°）。不能進基準，也不能拉歪濾波。"""
    f = FallDetector()
    f.set_baseline((0.0, 0.0, G))
    t, _ = hold(f, 0.0, 0, 0.1)
    f.begin_baseline()
    t += 3.0  # 暫停了一陣子
    for _ in range(BASE_SKIP):
        t += DT
        f.update(t, accel_roll(6.4), (0.49, 0.0, 0.0))  # 舊的
    t, s = hold(f, t, 0, 0.2)  # 現在站得正正的
    assert s.baseline_ready and tilt_deg(f.baseline) == pytest.approx(0, abs=0.05)
    assert s.rel_tilt_deg == pytest.approx(0, abs=0.1)


def test_baseline_falls_back_to_filter_not_a_swing_sample():
    """一直在擺、湊不到靜止的讀值：等 BASE_WAIT 筆後用濾波的重力方向當基準並標記，不挑 |ω| 過零那一筆（擺到最歪）。"""
    f = FallDetector()
    f.begin_baseline()
    t = 0.0
    for _ in range(BASE_SKIP):
        t += DT
        f.update(t, accel_roll(0), (0.0, 0.0, 0.0))
    t, s = hold(f, t, 0, DT)  # 第一筆（真的）：濾波對齊 0°
    assert not s.baseline_ready
    seen = 1
    while not s.baseline_ready:
        t += DT
        s = f.update(t, accel_roll(12), (1.0, 0.0, 0.0))  # 一直在轉；加速度說歪 12°，但只有 1 筆就換基準了
        seen += 1
        assert seen <= BASE_WAIT
    assert seen == BASE_WAIT and s.baseline_fallback
    assert ("baseline_fallback", {"still_samples": 1}) in f.pop_events()
    assert s.rel_tilt_deg == pytest.approx(0, abs=0.01)


def test_rel_stop_threshold_can_only_be_tightened():
    f = FallDetector(rel_stop_deg=10)
    f.set_baseline(accel_roll(5))
    t, _ = hold(f, 0.0, 5, 0.1)
    t, _ = roll_to(f, t, 5, 17, 0.2)
    t, s = hold(f, t, 17, 0.25)
    assert s.rel_over  # 12° > 10°
    assert FallDetector(rel_stop_deg=30).rel_stop_deg == 15.0  # 不能放寬
    assert FallDetector(rel_stop_deg=1).rel_stop_deg == 5.0
