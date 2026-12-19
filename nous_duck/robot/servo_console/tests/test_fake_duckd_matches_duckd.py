"""假 duckd（fake_duckd.py，mock）的回覆欄位要和真的 duckd 一樣（ADR-0028 §5 第 6 項）。

導航執行器（duck_nav/runner.py）和控制台都拿假 duckd 當閉迴路測試的對手，欄位越像真的越好。
這裡直接 import 真的 duckd 程式（`duckd/tracks.py` 的 TrackDrive、`duckd/imu.py` 的 DuckdImu，都用模擬匯流排／假 BNO055，
不開硬體）取欄位名稱來比，duckd 加了欄位、假 duckd 沒跟上，這裡會失敗。驗證層級：單元測試。
"""
from __future__ import annotations

import math
import sys
import threading
from pathlib import Path

import pytest

ROBOT = Path(__file__).resolve().parents[2]
for p in (ROBOT / "duckd", ROBOT / "servo_console", ROBOT / "tracks"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from duckd.imu import DuckdImu  # noqa: E402
from duckd.tracks import TrackDrive  # noqa: E402
from servo_console.bus import MockBus  # noqa: E402
from servo_console.fake_duckd import IMU_STALE_S, MOCK_CAL, FakeDuckd  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class TinyBno:
    """假 BNO055（fixture）：只給 DuckdImu 讀得到的屬性。"""
    gyro = (0.0, 0.0, 0.01)
    euler = (10.0, 0.0, 0.0)
    acceleration = (0.0, 0.0, 9.8)
    calibration_status = (0, 3, 1, 0)
    temperature = 30


def real_drive_status() -> dict:
    bus = MockBus([40, 41])
    bus.open()
    bus._wheel_init()
    bus.mode.update({40: 1, 41: 1})
    td = TrackDrive(lambda: (threading.Lock(), bus), calibration=MOCK_CAL)
    return {"ok": True, **td.snapshot(100.0)}


def real_imu_status(fresh: bool) -> dict:
    clock = Clock()
    imu = DuckdImu(opener=lambda: (TinyBno(), lambda: None, "fixture"), calibration_path=Path("/nonexistent/imu.json"),
                   clock=clock, start_thread=False)
    for _ in range(12):
        clock.t += 0.02
        imu.gyro.sample_once()
    if not fresh:
        clock.t += 2.0
    return imu.status(clock.t, {"bias_ready": True})


def fake_rig():
    clock = Clock()
    fake = FakeDuckd(expressions=[], clock=clock)

    def run(seconds, every=None):
        for i in range(int(round(seconds / 0.05))):
            clock.t += 0.05
            fake.step(clock.t)
            if every:
                every(i)
    run(1.5)  # 靜止 > 1 s：零偏估好
    return fake, clock, run


def test_drive_status_has_every_real_field():
    real = real_drive_status()
    fake, _, _ = fake_rig()
    got = fake.handle({"cmd": "drive-status"})
    missing = set(real) - set(got)
    assert not missing, f"真 duckd 有、假 duckd 沒有：{sorted(missing)}"
    for k in ("limits", "odometry", "drive", "ids"):
        assert set(got[k]) == set(real[k]), k
    assert got["mock"] is True  # 假的要自己標


def test_imu_status_shape_matches_real():
    fake, clock, run = fake_rig()
    ok_real, ok_fake = real_imu_status(True), fake.handle({"cmd": "imu-status"})
    assert ok_real["ok"] and ok_fake["ok"]
    assert set(ok_fake) - {"mock"} == set(ok_real), (sorted(set(ok_fake) ^ set(ok_real)))
    fake.gyro.dead = True
    run(IMU_STALE_S + 0.2)
    stale_real, stale_fake = real_imu_status(False), fake.handle({"cmd": "imu-status"})
    assert not stale_real["ok"] and not stale_fake["ok"]
    assert set(stale_fake) - {"mock"} == set(stale_real)
    assert stale_fake["age_s"] > IMU_STALE_S and "過期" in stale_fake["error"]


def test_odometry_counts_chain_and_turns_with_gyro():
    fake, clock, run = fake_rig()
    assert fake.handle({"cmd": "drive-start"})["ok"]
    cmd = lambda i: i % 4 == 0 and fake.handle({"cmd": "drive-cmd", "vx": 0.08, "vy": 0, "yaw": 0.0, "duration": 0.5})  # noqa: E731
    run(3.0, cmd)
    od = fake.handle({"cmd": "drive-status"})["odometry"]
    assert od["yaw_source"] == "gyro" and od["yaw_reliable"]
    assert 0.15 < od["distance_m"] < 0.25 and od["x_m"] > 0.15 and abs(od["y_m"]) < 0.02
    turn = lambda i: i % 4 == 0 and fake.handle({"cmd": "drive-cmd", "vx": 0, "vy": 0, "yaw": 0.4, "duration": 0.5})  # noqa: E731
    run(2.0, turn)
    st = fake.handle({"cmd": "drive-status"})
    # 轉角用陀螺儀（有效比例 0.61 的模擬），和航向一致，不是鏈輪左右差
    assert math.degrees(st["odometry"]["theta_rad"]) == pytest.approx(st["heading"]["yaw_deg"], abs=2.0)


def test_last_is_the_drive_output_not_the_request():
    """last.cmd 和真 duckd 一樣：斜坡、內迴路之後給運動學的 vx、yaw（不是客戶端送的值）。"""
    fake, clock, run = fake_rig()
    fake.handle({"cmd": "drive-start"})
    turn = lambda i: i % 4 == 0 and fake.handle({"cmd": "drive-cmd", "vx": 0, "vy": 0, "yaw": 0.3, "duration": 0.5})  # noqa: E731
    run(3.0, turn)
    st = fake.handle({"cmd": "drive-status"})
    assert st["applied"]["yaw"] == pytest.approx(0.3, abs=1e-3)
    assert st["last"]["cmd"][1] > 0.4  # 有效比例 0.61：內迴路給輪子的轉速比要求大
    assert set(st["last"]) == {"t", "cmd", "tracks_mps", "steps", "clamped", "deadman"}


def test_torque_off_reason_reported():
    fake, clock, run = fake_rig()
    fake.handle({"cmd": "drive-start"})
    run(10.5)  # 停著超過 10 s：關扭力
    st = fake.handle({"cmd": "drive-status"})
    assert st["state"] == "off" and "10" in st["torque_off"]["why"] and st["torque_off"]["confirmed"]


def test_interface_used_by_navigation_tests_is_kept():
    """duck_nav 的閉迴路測試（#254）用到的介面。"""
    fake, clock, _ = fake_rig()
    assert callable(fake.handle) and callable(fake.step) and callable(fake.serve_unix) and callable(fake.close)
    assert hasattr(fake.gyro, "true_yaw") and hasattr(fake.gyro, "dead")
    assert hasattr(fake.core, "last_out") and hasattr(fake.core.drive, "left") and hasattr(fake.core.drive, "right")
