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


def _rig(slip=0.0, right_scale=1.0, dropout_at=None, gyro_sign=1, bias=0.0, rate_loop=False):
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
    if rate_loop:
        vmax, b = cfg.max_track_speed, cfg.track_width_m
        rig.rate_loop = hdg.YawRateTracker(hdg.achievable_yaw_rate(vmax, b), 2 * vmax / b)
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


def test_cli_turn_real_imu_missing_library_refuses_before_touching_the_bus(capsys):
    rc = main(["turn", "--port", "/dev/does-not-exist", "--deg", "90", *CAL])
    out = capsys.readouterr().out
    assert rc == 1 and "沒有 adafruit_bno055" in out  # 先開 IMU，打不開就不碰序列埠
    assert "序列埠" not in out


def test_cli_moving_during_bias_refuses(capsys):
    _setup()
    capsys.readouterr()
    rc = main(["turn", "--sim", "--deg", "90", "--sim-gyro-noise", "0.1", *CAL])
    out = capsys.readouterr().out
    assert rc == 1 and "車子可能在動" in out


# ---------------------------------------------------------------- 轉速追蹤內迴路（和 C 線對齊，ADR-0027 §2.4）


def test_achievable_yaw_rate_matches_c_line_numbers():
    b = DriveConfig().track_width_m
    assert hdg.achievable_yaw_rate(DriveConfig().max_track_speed, b) == pytest.approx(0.62, abs=0.005)
    assert hdg.achievable_yaw_rate(0.09, b) == pytest.approx(0.47, abs=0.005)


def _plant(tracker, desired, eff, seconds=3.0, dt=0.05):
    measured, outs = None, []
    for k in range(int(seconds / dt)):
        out = tracker.update(desired(k * dt) if callable(desired) else desired, measured, k * dt)
        measured = eff * out.kin_rate  # 打滑：真的轉速＝有效比例 × 運動學轉速
        outs.append((out, measured))
    return outs


def test_rate_tracker_compensates_slip_once():
    t = hdg.YawRateTracker(0.64, 1.02)
    out, measured = _plant(t, 0.3, 0.63)[-1]
    assert measured == pytest.approx(0.3, abs=0.005)  # 實際轉速追到指令
    assert out.applied == 0.3 and out.kin_rate == pytest.approx(0.3 / 0.63, abs=0.01)
    assert not out.saturated


def test_rate_tracker_clips_to_achievable_and_does_not_wind_up():
    t = hdg.YawRateTracker(0.64, 1.02)
    outs = _plant(t, lambda now: 0.918 if now < 3 else 0.2, 0.5, seconds=4.0)
    first = outs[59][0]  # 3 s 內：指令 0.918 超過做得到的 0.64，地面又特別滑（0.5）
    assert first.applied == pytest.approx(0.64) and first.saturated and first.kin_rate == pytest.approx(1.02)
    assert abs(t.integral) <= 1.02
    tail = [m for _, m in outs[-5:]]
    assert tail[-1] == pytest.approx(0.2, abs=0.02)  # 指令降下來後 1 s 內就回到 0.2，沒有被積分拖住


def test_rate_tracker_zero_means_zero_and_missing_reading_holds():
    t = hdg.YawRateTracker(0.64, 1.02)
    _plant(t, 0.3, 0.63)
    assert t.update(0.0, 0.3, 10.0).kin_rate == 0.0 and t.integral == 0.0
    t.update(0.3, 0.1, 10.05)
    held = t.integral
    t.update(0.3, None, 10.10)
    assert t.integral == held  # 這一拍沒有陀螺儀：不更新積分（停不停由看門狗決定）


def test_rig_rate_loop_reaches_commanded_body_rate_despite_slip():
    rig, chassis, _ = _rig(slip=0.37, rate_loop=True)
    run_guarded(rig, lambda: rig.loop(4.0, command=lambda now: rig.command_body(0.0, 0.3, now)), out=rig.out)
    rate = (chassis.yaw - 0.0) / 4.0
    assert rate == pytest.approx(0.3, rel=0.12)  # 含起步斜坡與停車
    rig2, chassis2, _ = _rig(slip=0.37)
    run_guarded(rig2, lambda: rig2.loop(4.0, command=lambda now: rig2.command_body(0.0, 0.3, now)), out=rig2.out)
    assert chassis2.yaw / 4.0 == pytest.approx(0.3 * 0.63, rel=0.12)  # 沒有內迴路：只有 63 %


def test_rig_rate_loop_records_applied_body_command():
    rig, _, _ = _rig(slip=0.37, rate_loop=True)

    class Log:
        rows = []

        def write(self, rec):
            self.rows.append(rec)
    rig.log = Log()
    run_guarded(rig, lambda: rig.loop(1.0, command=lambda now: rig.command_body(0.0, 0.9, now)), out=rig.out)
    rows = [r for r in rig.log.rows if r.get("kin_yaw_cmd")]
    yaws = [r["body_yaw_cmd"] for r in rows]
    assert yaws[0] < 0.2  # 斜坡剛開始：回報斜坡後的值
    cap = hdg.achievable_yaw_rate(rig.drive_cfg.max_track_speed, rig.drive_cfg.track_width_m)
    assert max(yaws) == pytest.approx(cap, abs=0.001)  # 斜坡走完：夾到做得到的上限之後的車身指令，不是鏈輪速度
    assert all(y <= cap + 1e-4 for y in yaws)
    assert rows[-1]["rate_saturated"] and rows[-1]["imu_ok"]


@pytest.mark.parametrize("deg", [90, -90, 360])
def test_turn_with_rate_loop(deg):
    rig, chassis, _ = _rig(slip=0.37, rate_loop=True)
    out = _turn(rig, hdg.TurnToAngle(deg * D))
    assert out.ok, out
    assert chassis.yaw / D == pytest.approx(deg, abs=2.0)


# ---------------------------------------------------------------- 背景讀取（實機讀法，A 線 imu_spin.py 的做法）


class _Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_background_gyro_integrates_and_goes_stale():
    clk = _Clock()
    vals = iter([0.5] * 50 + [OSError("i2c")] * 10)

    def read():
        v = next(vals)
        if isinstance(v, Exception):
            raise v
        return v
    g = hdg.BackgroundGyro(read, clock=clk, bias=0.0)
    for _ in range(50):
        g.sample_once()
        clk.t += 0.02
    r = g.read(clk.t)
    assert r.yaw == pytest.approx(0.5 * 0.98, abs=1e-6) and g.samples == 50
    for _ in range(10):  # I2C 一直失敗：不丟例外，最新一筆變舊之後 read 回 None
        g.sample_once()
        clk.t += 0.02
    assert g.errors == 10 and "OSError" in g.last_error
    assert g.read(clk.t) is None and g.raw_rate() is None


def test_background_gyro_thread_starts_and_stops():
    import time
    g = hdg.BackgroundGyro(lambda: 0.1, period_s=0.005)
    g.start()
    time.sleep(0.05)
    g.close()
    assert g.samples >= 3 and g.read(time.monotonic()) is not None


def test_cli_no_rate_loop_still_turns(capsys):
    _setup()
    capsys.readouterr()
    rc = main(["turn", "--sim", "--deg", "90", "--sim-slip", "0.37", "--no-rate-loop", *CAL])
    out = capsys.readouterr().out
    assert rc == 0 and "沒有內迴路" in out


# ---------------------------------------------------------------- 邊走邊轉（C 線核對 ADR-0027 第 1、2、3 點）


def test_yaw_priority_vx():
    vmax, b = 0.1195, 0.2344
    assert hdg.yaw_priority_vx(0.1195, 0.0, vmax, b) == pytest.approx(0.1195)
    assert hdg.yaw_priority_vx(0.1195, 0.5, vmax, b) == pytest.approx(0.1195 - 0.5 * b / 2)
    assert hdg.yaw_priority_vx(-0.1195, -0.5, vmax, b) == pytest.approx(-(0.1195 - 0.5 * b / 2))
    assert hdg.yaw_priority_vx(0.03, 0.5, vmax, b) == pytest.approx(0.03)  # 夠用就不縮
    assert hdg.yaw_priority_vx(0.1, 1.02, vmax, b) == pytest.approx(0.0, abs=1e-3)  # 原地轉到上限：vx 讓光


def test_rate_tracker_limited_flag_stops_windup():
    t = hdg.YawRateTracker(0.64, 1.02)
    for k in range(40):  # 一直被夾（實際只有一半），但運動學轉速還沒碰到 max_kin
        t.update(0.3, 0.1, k * 0.05, limited=True)
    assert t.integral == 0.0
    t2 = hdg.YawRateTracker(0.64, 1.02)
    t2.update(0.3, 0.5, 0.0, limited=True)
    t2.update(0.3, 0.5, 0.05, limited=True)
    assert t2.integral < 0  # 往回的誤差照樣積分（可以退出飽和）


def _log_rows(rig):
    class Log:
        rows = []

        def write(self, rec):
            self.rows.append(rec)
    rig.log = Log()
    return rig.log.rows


def test_full_speed_forward_plus_heading_correction_yields_vx_and_does_not_wind_up():
    """導航行進中 fwd＝v_max 0.1195 再加航向修正：以前 limit_pair 會把兩邊一起縮，轉速追不上、積分一直累積。"""
    rig, chassis, _ = _rig(slip=0.37, rate_loop=True)
    rows = _log_rows(rig)
    vmax, b = rig.drive_cfg.max_track_speed, rig.drive_cfg.track_width_m
    run_guarded(rig, lambda: rig.loop(4.0, command=lambda now: rig.command_body(vmax, 0.2, now)), out=rig.out)
    steady = [r for r in rows if 2.0 < r["t"] < 3.9]
    assert steady and not any(r["clamped"] for r in steady)  # limit_pair 沒有再縮
    kin = steady[-1]["kin_yaw_cmd"]
    assert steady[-1]["body_vx_cmd"] == pytest.approx(vmax - kin * b / 2, abs=1e-3)  # 回報讓路後的 vx
    assert steady[-1]["vx_requested"] == pytest.approx(vmax, abs=1e-4)
    assert steady[-1]["body_yaw_cmd"] == pytest.approx(0.2, abs=1e-3)
    assert abs(rig.rate_loop.integral) < 0.5
    real = [r["imu_rate_avg"] for r in steady if r.get("imu_rate_avg") is not None]
    assert sum(real) / len(real) == pytest.approx(0.2, abs=0.01)  # 實際轉速追到 0.2


def test_body_vx_cmd_is_after_the_ramp():
    rig, _, _ = _rig(rate_loop=True)
    rows = _log_rows(rig)
    run_guarded(rig, lambda: rig.loop(1.0, command=lambda now: rig.command_body(0.1, 0.0, now)), out=rig.out)
    assert rows[0]["body_vx_cmd"] < 0.05 and rows[0]["drive_limited"]  # 加速斜坡上：回報斜坡後的值
    assert max(r["body_vx_cmd"] for r in rows) == pytest.approx(0.1, abs=1e-6)


def test_record_has_instant_and_average_rate():
    rig, _, _ = _rig(slip=0.37, rate_loop=True)
    rows = _log_rows(rig)
    run_guarded(rig, lambda: rig.loop(2.0, command=lambda now: rig.command_body(0.0, 0.3, now)), out=rig.out)
    r = [x for x in rows if x.get("imu_rate_avg") is not None]
    assert r and all("imu_rate" in x for x in r)
    early = r[2]  # 加速中：瞬時值比整個週期的平均大
    assert early["imu_rate"] >= early["imu_rate_avg"]


# ------------------------------------------------------------ 零點偏差追蹤、轉向工作階段（J1，2026-12-19）
def test_bias_tracker_updates_after_still_window():
    b = hdg.BiasTracker()
    t = 0.0
    out = None
    for _ in range(21):  # 20 Hz、1 s
        t += 0.05
        out = b.feed(0.003, True, t) or out
    assert b.ready and out == pytest.approx(0.003) and b.updates == 1
    for _ in range(21):  # 靜止多久就更新多久
        t += 0.05
        b.feed(0.004, True, t)
    assert b.updates == 2 and b.bias == pytest.approx(0.004)


def test_bias_tracker_rejects_motion_spread_and_large_values():
    b = hdg.BiasTracker()
    t = 0.0
    for k in range(60):
        t += 0.05
        b.feed(0.003, k % 10 != 5, t)  # 每 0.5 s 有一拍不是靜止：一段都湊不滿
    assert not b.ready
    for k in range(60):
        t += 0.05
        b.feed(0.003 + (0.03 if k % 2 else 0.0), True, t)  # 範圍 0.03 > 0.02
    assert not b.ready
    for _ in range(60):
        t += 0.05
        b.feed(0.2, True, t)  # 太大：在轉
    assert not b.ready
    for _ in range(60):
        t += 0.05
        b.feed(None, True, t)  # 讀不到
    assert not b.ready


def test_sources_set_bias():
    g = hdg.GyroIntegrator(lambda: 0.01)
    g.set_bias(0.01)
    assert g.read(0.0).rate == pytest.approx(0.0)
    clock = [0.0]
    bg = hdg.BackgroundGyro(lambda: 0.01, clock=lambda: clock[0])
    bg.set_bias(0.004)
    bg.sample_once()
    assert bg.read(0.0).rate == pytest.approx(0.006)
    assert bg.raw_rate() == pytest.approx(0.01)  # 扣偏差前


def test_turn_session_results_and_heartbeat():
    s = hdg.TurnSession("a", 90, 0.0)
    assert s.active and s.ctl.cfg.timeout_s == pytest.approx(30.0)
    assert s.update(hdg.HeadingReading(0.1, 0.0, 0.0), 0.1) > 0  # 左轉＝正
    assert s.update(None, 0.7) == 0.0 and s.result == "heartbeat_lost"
    s2 = hdg.TurnSession("b", -30, 0.0)
    assert s2.update(hdg.HeadingReading(0.1, 0.0, 0.0), 0.1) < 0
    s2.heartbeat(0.4)
    assert s2.update(hdg.HeadingReading(0.8, -30 * hdg.DEG, 0.0), 0.8) == 0.0 and s2.result == "reached"
    s2.finish("cancelled", 1.0)
    assert s2.result == "reached"  # 結果只設一次
    assert hdg.TurnSession("z", 0, 0.0).result == "reached"
    for bad in (721, float("nan"), "90"):
        with pytest.raises(ValueError):
            hdg.TurnSession("x", bad, 0.0)
    with pytest.raises(ValueError):
        hdg.TurnSession("", 10, 0.0)
    with pytest.raises(ValueError):
        s.finish("weird", 0.0)


def test_turn_session_timeout_formula():
    assert hdg.turn_timeout_s(0) == pytest.approx(30.0)
    assert hdg.turn_timeout_s(360) == pytest.approx(40.0)
    assert hdg.turn_timeout_s(720) == pytest.approx(70.0)
    s = hdg.TurnSession("t", 360, 0.0, max_rate=0.1)
    assert s.ctl.cfg.min_rate == pytest.approx(0.1)  # 最高轉速比預設最低還小：最低跟著降
    t = 0.0
    while s.active:
        t += 0.25
        s.heartbeat(t)
        s.update(hdg.HeadingReading(t, 0.0, 0.0), t)  # 一直沒轉
    assert s.result == "timeout" and t == pytest.approx(40.25, abs=0.3)
