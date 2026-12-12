"""差速運動學、正負號、速度上限、加減速斜坡、緊急停止、deadman。"""
import math

import pytest

from duck_tracks.drive import (
    SPROCKET_RADIUS_M,
    TRACK_WIDTH_M,
    DifferentialDrive,
    DriveConfig,
    body_speeds,
    limit_pair,
    ramp_step,
    track_speeds,
)

DT = 0.05


def test_geometry_constants():
    assert SPROCKET_RADIUS_M == pytest.approx(0.02292, abs=1e-5)  # 18 齒 × 8 mm / 2π
    assert TRACK_WIDTH_M == 0.2344  # 2026-12-12 中縮（外寬 269 mm）；之前 0.2744
    cfg = DriveConfig()
    # 3400 steps/s ≈ 0.83 圈/s × 144 mm ≈ 0.1195 m/s
    assert cfg.max_track_speed == pytest.approx(3400 / 4096 * 0.144, rel=1e-6)


def test_kinematics_roundtrip():
    vl, vr = track_speeds(0.1, 0.5, 0.27)
    assert (vl, vr) == pytest.approx((0.1 - 0.0675, 0.1 + 0.0675))
    assert body_speeds(vl, vr, 0.27) == pytest.approx((0.1, 0.5))


def test_limit_pair_keeps_ratio():
    vl, vr, clamped = limit_pair(0.05, 0.24, 0.12)
    assert clamped
    assert vr == pytest.approx(0.12)
    assert vl / vr == pytest.approx(0.05 / 0.24)
    assert limit_pair(0.1, -0.1, 0.12) == (0.1, -0.1, False)


def test_ramp_step_accel_and_decel():
    assert ramp_step(0.0, 0.1, DT, 0.5, 1.0) == pytest.approx(0.025)
    assert ramp_step(0.1, 0.0, DT, 0.5, 1.0) == pytest.approx(0.05)
    # 換方向：先用減速度降到 0，不會一步跨過去
    assert ramp_step(0.03, -0.1, DT, 0.5, 1.0) == 0.0
    assert ramp_step(0.0, -0.1, DT, 0.5, 1.0) == pytest.approx(-0.025)
    assert ramp_step(-0.1, -0.02, DT, 0.5, 1.0) == pytest.approx(-0.05)


def _run(drive, t0, seconds, cmd=None):
    outs = []
    t = t0
    n = int(round(seconds / DT))
    for _ in range(n):
        t += DT
        if cmd:
            cmd(t)
        outs.append(drive.update(t))
    return outs, t


def test_signs_applied_to_steps():
    d = DifferentialDrive(DriveConfig(left_sign=1, right_sign=-1))
    d.update(0.0)
    outs, _ = _run(d, 0.0, 1.0, cmd=lambda t: d.command(0.05, 0.0, t))
    last = outs[-1]
    assert last.left_mps == pytest.approx(0.05) and last.right_mps == pytest.approx(0.05)
    spm = d.cfg.steps_per_meter
    assert last.left_steps == pytest.approx(0.05 * spm)
    assert last.right_steps == pytest.approx(-0.05 * spm)


def test_bad_sign_rejected():
    with pytest.raises(ValueError):
        DriveConfig(left_sign=0)


def test_accel_limit_respected():
    d = DifferentialDrive(DriveConfig())
    d.update(0.0)
    outs, _ = _run(d, 0.0, 1.0, cmd=lambda t: d.command(0.12, 0.0, t))
    prev = 0.0
    for o in outs:
        assert o.left_mps - prev <= d.cfg.accel * DT + 1e-9
        prev = o.left_mps
    assert outs[0].left_mps == pytest.approx(0.025)  # 不是一步跳到 0.12


def test_clamped_to_max_speed():
    d = DifferentialDrive(DriveConfig())
    d.update(0.0)
    outs, _ = _run(d, 0.0, 1.0, cmd=lambda t: d.command(1.0, 0.0, t))
    assert outs[-1].clamped
    assert outs[-1].left_mps == pytest.approx(d.cfg.max_track_speed)
    assert abs(outs[-1].left_steps) <= d.cfg.max_steps + 1e-9


def test_stop_uses_decel_ramp():
    d = DifferentialDrive(DriveConfig())
    d.update(0.0)
    _, t = _run(d, 0.0, 1.0, cmd=lambda t: d.command(0.1, 0.0, t))
    d.stop()
    outs, _ = _run(d, t, 0.5)
    assert outs[0].left_mps == pytest.approx(0.05)  # 1 m/s² × 0.05 s
    assert outs[1].left_mps == pytest.approx(0.0)
    # 停下後還可以再接受指令
    assert d.command(0.05, 0.0, t + 1.0)


def test_estop_also_ramps_and_latches():
    d = DifferentialDrive(DriveConfig())
    d.update(0.0)
    _, t = _run(d, 0.0, 1.0, cmd=lambda t: d.command(0.12, 0.0, t))
    peak = d.left
    d.estop("測試")
    outs, t = _run(d, t, 0.5, cmd=lambda t: d.command(0.12, 0.0, t))  # 新指令被拒
    assert outs[0].left_mps == pytest.approx(peak - d.cfg.decel * DT)
    assert outs[0].left_mps > 0  # 不是直接寫 0
    prev = peak
    for o in outs:
        assert prev - o.left_mps <= d.cfg.decel * DT + 1e-9
        prev = o.left_mps
        assert o.estop_reason == "測試"
    assert outs[-1].stopped
    assert not d.command(0.1, 0.0, t)
    d.reset_estop()
    assert d.command(0.1, 0.0, t)


def test_decel_never_exceeds_limit_even_when_reversing():
    d = DifferentialDrive(DriveConfig(decel=1.0))
    d.update(0.0)
    _, t = _run(d, 0.0, 1.0, cmd=lambda t: d.command(0.1, 0.0, t))
    outs, _ = _run(d, t, 1.0, cmd=lambda t: d.command(-0.1, 0.0, t))
    speeds = [0.1] + [o.left_mps for o in outs]
    for a, b in zip(speeds, speeds[1:]):
        if abs(b) < abs(a):
            assert abs(a) - abs(b) <= 1.0 * DT + 1e-9


def test_deadman_ramps_to_zero_after_timeout():
    d = DifferentialDrive(DriveConfig(deadman_s=0.5))
    d.update(0.0)
    d.command(0.1, 0.0, 0.0)
    outs, _ = _run(d, 0.0, 2.0)  # 之後沒有新指令
    t_of = [round((i + 1) * DT, 2) for i in range(len(outs))]
    before = [o for o, t in zip(outs, t_of) if t <= 0.45]
    after = [o for o, t in zip(outs, t_of) if t >= 0.55]  # 0.5 附近有浮點誤差，不測
    assert all(not o.deadman for o in before)
    assert after[0].deadman
    assert after[0].left_mps > 0  # 也是走斜坡
    assert after[-1].stopped


def test_no_command_means_no_motion():
    d = DifferentialDrive(DriveConfig())
    outs, _ = _run(d, 0.0, 0.5)
    assert all(o.stopped for o in outs)


def test_spin_in_place_tracks_opposite():
    d = DifferentialDrive(DriveConfig())
    d.update(0.0)
    outs, _ = _run(d, 0.0, 1.0, cmd=lambda t: d.command(0.0, 0.5, t))
    o = outs[-1]
    assert o.left_mps == pytest.approx(-0.5 * TRACK_WIDTH_M / 2)
    assert o.right_mps == pytest.approx(0.5 * TRACK_WIDTH_M / 2)
    assert math.copysign(1, o.left_steps) == math.copysign(1, o.right_steps)  # 右邊安裝反向，所以指令同號


def test_large_dt_is_capped():
    d = DifferentialDrive(DriveConfig())
    d.update(0.0)
    d.command(0.12, 0.0, 5.0)
    o = d.update(5.0)  # 迴圈卡了 5 秒
    assert o.left_mps == pytest.approx(0.5 * 0.1)  # 最多算 0.1 s 的變化
