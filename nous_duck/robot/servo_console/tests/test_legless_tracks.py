"""舵機控制台的拆腿版（機體設定 legless，body_profile.py）頁面用的部分與履帶（tracks.py）：模擬匯流排，不需要硬體。

髖部鎖定、拆掉的關節不 ping，A 線在 test_body_profile.py 測過；這裡測控制台多出來的：
- 雙足（預設）的狀態和 API 沒有多出 body、tracks、履帶動作。
- 拆腿版：狀態多 body；鎖住的髖擋住 kp、偏移；沒有內建「零點」「站姿」；姿勢檔和雙足分開。
- 履帶（tracks.py）：2026-12-19 起調校（維修）模式**只讀、不開車**（使用者「移動都要參考055」「不要再切開」，
  開車一律經 duckd，見 test_operate_duckd.py）。這裡測：拒絕開車與出力、照實寫不能用的原因、進來時扭力開著就關掉、
  放鬆與結束調校照規則關扭力、不改模式不寫 EEPROM。斜坡、deadman、過熱、堵轉、拔 USB 的停車規則在共用核心，
  由 duckd 的 tests/test_tracks.py 與 test_track_core_heading.py 測。
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from servo_console.body_profile import (  # noqa: E402
    LEGLESS_REMOVED_IDS,
    filter_joints,
    make_profile,
)
from servo_console.bus import MockBus  # noqa: E402
from servo_console.controller import CommandError, Controller  # noqa: E402
from servo_console.joints import load_joints  # noqa: E402
from servo_console.server import ConsoleApp  # noqa: E402
from servo_console.system import Sensors, SoundPlayer  # noqa: E402
from servo_console.tracks import TrackDrive  # noqa: E402
from test_controller import config_file, joints_file  # noqa: E402,F401

from duck_tracks.calibration import CalibrationStatus, TrackCalibration, calibrated  # noqa: E402

#: fixture：數值是 2026-12-19 實機 T3 的校正結果（左 40 −1、右 41 +1），這裡只是測試資料
T3_CAL = calibrated(TrackCalibration(40, 41, -1, 1, "fixture（數值同 2026-12-19 實機 T3）"))

REMOVED = set(LEGLESS_REMOVED_IDS)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, dt):
        self.t += dt


def make_app(joints_file, config_file, tmp_path, profile="legless", wheel_mode=1, calibration=T3_CAL):  # noqa: F811
    prof = make_profile(profile, "測試")
    joints = filter_joints(load_joints(joints_file), prof)
    clock = Clock()
    wheels = [calibration.left_id, calibration.right_id] if prof.legless else []
    bus = MockBus([j.servo_id for j in joints] + wheels, start_deg={j.servo_id: 0.0 for j in joints})
    bus._wheel_init()
    bus.mode.update({i: wheel_mode for i in wheels})
    bus.drive_dt = 0.05
    c = Controller(joints, lambda: bus, config_file, tmp_path / "poses.json", clock=clock, mock=True,
                   torque_locked=prof.torque_locked, builtin_poses={} if prof.legless else None)
    tracks = TrackDrive(c, calibration, clock=clock, sleep=clock.sleep) if prof.legless else None
    app = ConsoleApp(c, Sensors(mock=True), SoundPlayer(None, mock=True), None, b"<!doctype html>", profile=prof, tracks=tracks)
    return app, c, bus, clock


def run(app, clock, seconds, dt=0.02):
    """模擬控制迴圈（不開執行緒）：和 server._loop 做一樣的事。"""
    for _ in range(int(round(seconds / dt))):
        clock.t += dt
        app.controller.tick()
        if app.controller.estop_reason and not app.tracks.drive.estop_reason:
            app.tracks.estop(app.controller.estop_reason)
        app.tracks.tick()


def signed(reg):
    return -(reg & 0x7FFF) if reg & 0x8000 else reg


# ---------------------------------------------------------------- 雙足不變


def test_biped_state_and_api_unchanged(joints_file, config_file, tmp_path):  # noqa: F811
    app, c, bus, _ = make_app(joints_file, config_file, tmp_path, profile="biped")
    state = app.state()
    assert "body" not in state and "tracks" not in state
    assert [p["key"] for p in state["poses"]][:2] == ["zero", "stance"]
    assert len(state["joints"]) == 14
    with pytest.raises(KeyError):
        app.command("drive", {"vx": 0.05})
    app.command("connect", {})
    app.command("torque", {"joints": "all", "on": True})
    assert all(j.torque for j in c.joints.values())
    app.command("kp", {"joints": ["left_hip_roll"], "kp": 8})  # 雙足的髖照常能改


# ---------------------------------------------------------------- 拆腿：位置舵機


def test_legless_state(joints_file, config_file, tmp_path):  # noqa: F811
    app, c, bus, _ = make_app(joints_file, config_file, tmp_path)
    assert c.ids == [10, 11, 20, 21, 30, 31, 32, 33] or sorted(c.ids) == [10, 11, 20, 21, 30, 31, 32, 33]
    state = app.state()
    assert state["body"]["key"] == "legless" and state["body"]["removed_ids"] == sorted(REMOVED)
    assert state["torque_locked"] == sorted(["left_hip_roll", "left_hip_yaw", "right_hip_roll", "right_hip_yaw"])
    assert state["poses"] == []  # 沒有內建零點、站姿


def test_locked_hips_refuse_kp_offset(joints_file, config_file, tmp_path):  # noqa: F811
    app, c, bus, _ = make_app(joints_file, config_file, tmp_path)
    app.command("connect", {})
    with pytest.raises(CommandError, match="鎖定關扭力"):
        app.command("kp", {"joints": ["right_hip_yaw"], "kp": 8})
    with pytest.raises(CommandError, match="鎖定關扭力"):
        app.command("offset", {"joint": "left_hip_yaw", "delta_deg": 0.2})
    with pytest.raises(CommandError, match="鎖定關扭力"):
        app.command("kp", {"joints": "all", "kp": 16})  # 全部也不行：要改只能選頭頸
    app.command("kp", {"joints": ["head_yaw"], "kp": 16})
    assert bus.kp[10] == 32 and bus.kp[32] == 16
    with pytest.raises(CommandError, match="沒有這個姿勢"):
        app.command("pose_apply", {"key": "stance"})


# ---------------------------------------------------------------- 拆腿：履帶（調校模式只讀）


def test_service_mode_refuses_driving(joints_file, config_file, tmp_path):  # noqa: F811
    app, c, bus, clock = make_app(joints_file, config_file, tmp_path)
    app.command("connect", {})
    assert app.tracks.reason is None, app.tracks.reason
    for action, body in (("drive", {"vx": 0.05, "yaw": 0.0}), ("drive_torque", {"on": True})):
        with pytest.raises(CommandError, match="調校（維修）模式不能開車.*先結束調校"):
            app.command(action, body)
    run(app, clock, 0.5)
    assert not bus.torque[40] and not bus.torque[41] and not bus.speed_writes
    snap = app.state()["tracks"]
    assert snap["read_only"] and snap["via"] == "service" and len(snap["wheels"]) == 2
    assert app.command("drive_torque", {"on": False})["message"] == "履帶放鬆"  # 往安全方向的照樣可以


def test_connect_turns_off_leftover_wheel_torque(joints_file, config_file, tmp_path):  # noqa: F811
    """duckd 放開前應該已經關了；萬一驅動舵機還開著扭力，控制台先寫速度 0 再關掉。"""
    app, c, bus, clock = make_app(joints_file, config_file, tmp_path)
    bus.torque[40] = bus.torque[41] = True
    app.command("connect", {})
    run(app, clock, 0.1)
    assert not bus.torque[40] and not bus.torque[41]
    assert bus.speed_writes and bus.speed_writes[-1] == {40: 0, 41: 0}


def test_release_leaves_wheels_torque_off(joints_file, config_file, tmp_path):  # noqa: F811
    app, c, bus, clock = make_app(joints_file, config_file, tmp_path)
    bus.torque[40] = True
    app.command("connect", {})
    app.command("release", {})
    assert not c.connected and not app.tracks.attached
    assert bus.torque[40] is False and bus.torque[41] is False


def test_not_wheel_mode_reported_without_writing_eeprom(joints_file, config_file, tmp_path):  # noqa: F811
    app, c, bus, clock = make_app(joints_file, config_file, tmp_path)
    bus.mode[41] = 0  # 位置模式
    app.command("connect", {})
    assert c.connected  # 頭部照樣能用
    assert "不是輪模式" in app.state()["tracks"]["reason"]
    assert bus.mode[41] == 0 and not bus.speed_writes  # 控制台沒有改模式、沒有寫速度


def test_missing_drive_servo_does_not_block_head(joints_file, config_file, tmp_path):  # noqa: F811
    app, c, bus, clock = make_app(joints_file, config_file, tmp_path)
    bus.missing = {40}
    app.command("connect", {})
    assert c.connected and "沒有回應" in app.tracks.reason
    app.command("torque", {"joints": ["head_yaw"], "on": True})


def test_legless_with_legs_still_on_bus_reports(joints_file, config_file, tmp_path):  # noqa: F811
    """設定是 legless 但腿裝回去了（匯流排上找得到 12～14、22～24）：照實寫（ADR-0026 §2.5）。"""
    app, c, bus, clock = make_app(joints_file, config_file, tmp_path)
    for i in (14, 24):
        bus.pos[i] = 0.0  # 模擬腳踝還接在匯流排上
    c.connect()
    app.tracks.attach()
    assert app.tracks.reason and "設定與實機不符" in app.tracks.reason and "[14, 24]" in app.tracks.reason


def test_uncalibrated_tracks_say_why(joints_file, config_file, tmp_path):  # noqa: F811
    app, c, bus, clock = make_app(joints_file, config_file, tmp_path,
                                  calibration=CalibrationStatus(str(tmp_path / "none.json")))
    app.command("connect", {})
    snap = app.state()["tracks"]
    assert snap["available"] is False and "方向未校正" in snap["reason"]
    assert snap["calibration"]["calibrated"] is False
    assert not bus.torque[40] and not bus.torque[41]


def test_swapped_ids_from_calibration(joints_file, config_file, tmp_path):  # noqa: F811
    """左右裝反時改校正檔的 ID（left=41、right=40）：狀態照校正檔標左右。"""
    cal = calibrated(TrackCalibration(41, 40, 1, -1, "fixture：左右對調"))
    app, c, bus, clock = make_app(joints_file, config_file, tmp_path, calibration=cal)
    app.command("connect", {})
    run(app, clock, 0.5)
    snap = app.state()["tracks"]
    assert [(w["id"], w["side"]) for w in snap["wheels"]] == [(41, "left"), (40, "right")]
    assert snap["calibration"]["left_id"] == 41 and snap["calibration"]["source"] == "fixture：左右對調"


def test_legless_state_has_no_feet(joints_file, config_file, tmp_path):  # noqa: F811
    prof = make_profile("legless", "測試")
    joints = filter_joints(load_joints(joints_file), prof)
    c = Controller(joints, lambda: MockBus([j.servo_id for j in joints]), config_file, tmp_path / "p.json", mock=True,
                   torque_locked=prof.torque_locked, builtin_poses={})
    app = ConsoleApp(c, Sensors(mock=True, feet=False), SoundPlayer(None, mock=True), None, b"<!doctype html>",
                     profile=prof, tracks=None)
    assert "feet" not in app.state() and "imu" in app.state()
