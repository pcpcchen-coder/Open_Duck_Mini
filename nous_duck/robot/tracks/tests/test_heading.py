"""航向回饋（ADR-0027）：控制器、看門狗、合理性檢查、模擬車身（打滑）、CLI 的 turn／straight。

全部是單元測試＋模擬（mock）。打滑比例 0.37 是照 2026-12-19 木地板原地轉的數字（鏈輪估 356°、
陀螺儀 225°，A 線回報）挑的常數，不是履帶與地面的模型。
"""
import math

import pytest

from duck_tracks import heading as hdg
from duck_tracks.__main__ import main
from duck_tracks.drive import DriveConfig
from duck_tracks.rig import RigConfig, TrackRig, run_guarded
from duck_tracks.sim import SimChassis, SimClock, SimLink, SimServo
from duck_tracks.sts import Bus
from duck_tracks.wheel import MODE_WHEEL

D = math.pi / 180
CAL = ["--left-sign", "-1", "--right-sign", "1"]  # 這台車 T3 的正負號（fixture）


# ---------------------------------------------------------------- 航向來源


def test_gyro_integrator_trapezoid_bias_and_gap():
    rates = iter([0.1, 0.1, 0.3, None, 0.3, 0.3])
    g = hdg.GyroIntegrator(lambda: next(rates), bias=0.1)
    assert g.read(0.0).yaw == 0.0
    assert g.read(0.1).yaw == pytest.approx(0.0)  # 扣掉偏差後是 0
    assert g.read(0.2).yaw == pytest.approx(0.5 * (0.0 + 0.2) * 0.1)
    assert g.read(0.3) is None  # 讀不到
    r = g.read(0.6)  # 跟上一筆差 0.4 s > 0.25 s：那一段不積分
    assert r.yaw == pytest.approx(0.01) and g.skipped_gaps == 1
    assert g.read(0.65).yaw == pytest.approx(0.01 + 0.2 * 0.05)


def test_gyro_integrator_sign():
    g = hdg.GyroIntegrator(lambda: 0.5, sign=-1)
    for k in range(21):
        r = g.read(k * 0.05)
    assert r.yaw == pytest.approx(-0.5)


def test_angle_heading_unwraps_across_pi():
    angles = iter([170 * D, -170 * D, -150 * D, 170 * D])
    a = hdg.AngleHeading(lambda: next(angles))
    a.read(0.0)
    assert a.read(0.05).yaw == pytest.approx(20 * D)  # 170 → −170 是往左轉 20°，不是往右轉 340°
    assert a.read(0.10).yaw == pytest.approx(40 * D)
    assert a.read(0.15).yaw == pytest.approx(0.0)


def test_estimate_bias():
    assert hdg.estimate_bias([0.01, 0.012, 0.011, 0.009, 0.01]) == pytest.approx(0.0104)
    with pytest.raises(ValueError, match="在動"):
        hdg.estimate_bias([0.0, 0.0, 0.2, 0.0, 0.0])
    with pytest.raises(ValueError, match="不夠"):
        hdg.estimate_bias([0.0, None, None])


def test_watchdog_stops_after_timeout_only():
    w = hdg.HeadingWatchdog(0.3)
    r = hdg.HeadingReading(0.0, 0.0)
    assert w.feed(r, 0.0) is None
    assert w.feed(None, 0.2) is None
    assert w.feed(None, 0.3) is None
    assert "0.3 s 讀不到" in w.feed(None, 0.35)
    assert w.feed(r, 0.4) is None  # 又讀到了
    w2 = hdg.HeadingWatchdog(0.3)
    assert w2.feed(None, 1.0) is None
    assert w2.feed(None, 1.31) is not None  # 從來沒讀到過：從第一次問起算


def test_plausibility_check():
    p = hdg.PlausibilityCheck()
    assert p.feed(0.5, 0.315, 0.0) is None  # 63 %：打滑，正常
    assert p.feed(0.05, 0.0, 0.0) is None  # 鏈輪幾乎沒轉，不檢查
    msgs = [p.feed(0.5, 0.0, 0.05 * k) for k in range(21)]  # 陀螺儀卡在 0
    assert msgs[19] is None
    msg = msgs[20]
    assert msg and "對不上" in msg
    p2 = hdg.PlausibilityCheck()
    msgs = [p2.feed(0.5, -0.3, 0.05 * k) for k in range(21)]
    assert msgs[19] is None and "方向相反" in msgs[20]


# ---------------------------------------------------------------- 控制器


def test_turn_speed_profile_and_done():
    t = hdg.TurnToAngle(90 * D)
    assert t.speed_for(90 * D) == pytest.approx(hdg.TURN_MAX_RATE)
    assert t.speed_for(60 * D) == pytest.approx(hdg.TURN_MAX_RATE)
    assert t.speed_for(1.5 * D) == pytest.approx(hdg.TURN_MIN_RATE, abs=0.01)
    assert t.speed_for(-30 * D) < 0
    assert t.update(hdg.HeadingReading(0.0, 5.0), 0.0).yaw_rate == pytest.approx(0.5)  # 起點是第一次讀到的 5.0
    assert t.update(hdg.HeadingReading(1.0, 5.0 + 89.5 * D), 1.0).done
    over = hdg.TurnToAngle(-90 * D)
    over.update(hdg.HeadingReading(0.0, 0.0), 0.0)
    assert over.update(hdg.HeadingReading(1.0, -95 * D), 1.0).done  # 轉過頭：停，不往回修


def test_turn_timeout_and_missing_reading():
    t = hdg.TurnToAngle(90 * D, hdg.TurnConfig(timeout_s=2.0))
    assert t.update(None, 0.0).yaw_rate == 0.0  # 讀不到：不轉
    t.update(hdg.HeadingReading(0.1, 0.0), 0.1)
    cmd = t.update(hdg.HeadingReading(2.5, 10 * D), 2.5)
    assert cmd.fault and "還沒到" in cmd.fault


def test_hold_heading_corrects_toward_target_and_stops_on_big_error():
    h = hdg.HoldHeading(0.05)
    h.update(hdg.HeadingReading(0.0, 1.0), 0.0)
    cmd = h.update(hdg.HeadingReading(0.1, 1.0 - 2 * D), 0.1)  # 往右偏 2°：往左修
    assert cmd.vx == 0.05 and cmd.yaw_rate == pytest.approx(hdg.HOLD_KP * 2 * D)
    assert h.update(hdg.HeadingReading(0.2, 1.0 + 20 * D), 0.2).yaw_rate == -hdg.HOLD_MAX_CORRECTION
    assert "偏了" in h.update(hdg.HeadingReading(0.3, 1.0 + 40 * D), 0.3).fault


# ---------------------------------------------------------------- 模擬車身＋rig


def _rig(slip=0.0, right_scale=1.0, dropout_at=None, gyro_sign=1, bias=0.0):
    clock = SimClock()
    link = SimLink([SimServo(40, mode=MODE_WHEEL), SimServo(41, mode=MODE_WHEEL)], clock=clock)
    cfg = DriveConfig(left_sign=-1, right_sign=1)
    chassis = SimChassis(link, 40, 41, left_sign=-1, right_sign=1, steps_per_meter=cfg.steps_per_meter,
                         track_width_m=cfg.track_width_m, slip=slip, right_scale=right_scale,
                         dropout_at=dropout_at, gyro_bias=bias)
    src = hdg.GyroIntegrator(chassis.gyro_rate, sign=gyro_sign, bias=bias)
    lines = []
    rig = TrackRig(Bus(link, timeout=0.001), RigConfig(40, 41), cfg, clock, out=lines.append, heading=src)
    rig.check_ready()
    return rig, chassis, lines


def _turn(rig, ctl, seconds=40.0):
    from duck_tracks.__main__ import _heading_command, _Quit

    def body():
        try:
            rig.loop(seconds, command=lambda now: _heading_command(rig, ctl, now))
        except _Quit:
            pass
    return run_guarded(rig, body, out=rig.out)


@pytest.mark.parametrize("deg", [90, -90, 360])
def test_turn_with_slip_reaches_angle_by_gyro_not_by_sprockets(deg):
    rig, chassis, _ = _rig(slip=0.37)
    out = _turn(rig, hdg.TurnToAngle(deg * D))
    assert out.ok, out
    assert chassis.yaw / D == pytest.approx(deg, abs=1.5)  # 真實轉角到了（含停車過衝）
    assert rig.tracks_turned / D == pytest.approx(deg / 0.63, rel=0.03)  # 鏈輪估的多很多：打滑
    assert rig.odom.pose.yaw_source == "gyro"


def test_open_loop_turn_with_same_slip_falls_short():
    """對照：同樣的打滑下，照鏈輪算的開迴路轉 90° 只轉到約 57°。這就是要用 IMU 的原因。"""
    rig, chassis, _ = _rig(slip=0.37)
    secs = (90 * D) / 0.5
    run_guarded(rig, lambda: rig.loop(secs, command=lambda now: rig.drive.command(0.0, 0.5, now)), out=rig.out)
    assert 50 < chassis.yaw / D < 65


def test_imu_dropout_mid_turn_stops_within_timeout():
    rig, chassis, lines = _rig(slip=0.37, dropout_at=1.0)
    out = _turn(rig, hdg.TurnToAngle(180 * D))
    assert out.result == "安全停車" and out.stopped_confirmed and out.torque_off_confirmed
    assert any("IMU 超過 0.3 s 讀不到" in r for r in out.reasons)
    assert chassis.yaw / D < 60  # 1 s 後就停了，沒有一直轉


def test_wrong_gyro_sign_is_caught_instead_of_spinning_until_timeout():
    rig, chassis, _ = _rig(slip=0.37, gyro_sign=-1)
    out = _turn(rig, hdg.TurnToAngle(90 * D))
    assert out.result == "安全停車"
    assert any("方向相反" in r for r in out.reasons)
    assert abs(chassis.yaw / D) < 45


def test_straight_hold_heading_vs_open_loop_drift():
    rig, chassis, _ = _rig(right_scale=0.97)
    from duck_tracks.__main__ import _heading_command
    ctl = hdg.HoldHeading(0.06)
    run_guarded(rig, lambda: rig.loop(5.0, command=lambda now: _heading_command(rig, ctl, now)), out=rig.out)
    held = abs(chassis.yaw / D)
    rig2, chassis2, _ = _rig(right_scale=0.97)
    run_guarded(rig2, lambda: rig2.loop(5.0, command=lambda now: rig2.drive.command(0.06, 0.0, now)), out=rig2.out)
    drift = abs(chassis2.yaw / D)
    assert drift > 1.5 and held < 0.5 and ctl.max_abs_error / D < 0.5, (drift, held)


# ---------------------------------------------------------------- CLI


def _setup():
    assert main(["setup", "--sim", "--yes"]) == 0


def test_cli_turn_sim_prints_heading_summary(capsys):
    _setup()
    capsys.readouterr()
    rc = main(["turn", "--sim", "--deg", "90", "--sim-slip", "0.37", *CAL])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "【模擬航向（mock）】" in out and "航向來源：模擬陀螺儀" in out
    assert "目標 +90°" in out and "有效約 63 %" in out
    assert "轉角 +89" in out or "轉角 +90" in out


def test_cli_straight_sim(capsys):
    _setup()
    capsys.readouterr()
    rc = main(["straight", "--sim", "--vx", "0.05", "--seconds", "3", "--sim-right-scale", "0.97", *CAL])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "直行時航向最大偏差" in out


def test_cli_turn_imu_dropout_exits_nonzero(capsys):
    _setup()
    capsys.readouterr()
    rc = main(["turn", "--sim", "--deg", "180", "--sim-slip", "0.37", "--sim-imu-dropout", "2.0", *CAL])
    out = capsys.readouterr().out
    assert rc == 1 and "IMU 超過 0.3 s 讀不到" in out


def test_cli_turn_lifted_cart_stops(capsys):
    """架空（車身不會轉）：陀螺儀一直是 0，鏈輪在轉 → 1 s 後停車，不會轉到逾時。"""
    _setup()
    capsys.readouterr()
    rc = main(["turn", "--sim", "--deg", "90", "--sim-slip", "0.999", *CAL])
    out = capsys.readouterr().out
    assert rc == 1 and "陀螺儀和鏈輪對不上" in out


def test_cli_turn_without_sim_refuses_until_real_imu_is_wired(capsys):
    rc = main(["turn", "--port", "/dev/does-not-exist", "--deg", "90", *CAL])
    out = capsys.readouterr().out
    assert rc == 1 and "還沒接進台架工具" in out  # 連線前就拒絕，不會碰序列埠


def test_cli_moving_during_bias_refuses(capsys):
    _setup()
    capsys.readouterr()
    rc = main(["turn", "--sim", "--deg", "90", "--sim-gyro-noise", "0.1", *CAL])
    out = capsys.readouterr().out
    assert rc == 1 and "車子可能在動" in out
