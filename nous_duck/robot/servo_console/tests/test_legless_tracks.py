"""舵機控制台的拆腿版（機體設定 legless，body_profile.py）頁面用的部分與履帶（tracks.py）：模擬匯流排，不需要硬體。

髖部鎖定、拆掉的關節不 ping，A 線在 test_body_profile.py 測過；這裡測控制台多出來的：
- 雙足（預設）的狀態和 API 沒有多出 body、tracks、履帶動作。
- 拆腿版：狀態多 body；鎖住的髖擋住 kp、偏移；沒有內建「零點」「站姿」；姿勢檔和雙足分開。
- 履帶：用 FeetechBus／MockBus 的 read_mode、read_drive_fast、write_speeds（A 線，#193）；要先出力；
  速度上限、斜坡（減速度 ≤ 1 m/s²）、指令期限、緊急停止走減速斜坡再關扭力、結束調校前停下並關扭力、
  不是輪模式就不准用（不改模式）、安全條件（過熱）會停車。
"""
import math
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
from servo_console.tracks import DECEL_MPS2, DEADMAN_S, TrackDrive  # noqa: E402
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


# ---------------------------------------------------------------- 拆腿：履帶


def connected(joints_file, config_file, tmp_path, torque=True):  # noqa: F811
    app, c, bus, clock = make_app(joints_file, config_file, tmp_path)
    app.command("connect", {})
    assert app.tracks.reason is None, app.tracks.reason
    if torque:
        app.command("drive_torque", {"on": True})
    return app, c, bus, clock


def test_drive_requires_torque_and_connection(joints_file, config_file, tmp_path):  # noqa: F811
    app, c, bus, clock = make_app(joints_file, config_file, tmp_path)
    with pytest.raises(CommandError, match="還沒進入調校模式"):
        app.command("drive", {"vx": 0.05})
    app.command("connect", {})
    with pytest.raises(CommandError, match="還沒出力"):
        app.command("drive", {"vx": 0.05})


def test_drive_forward_ramps_and_respects_speed_limit(joints_file, config_file, tmp_path):  # noqa: F811
    app, c, bus, clock = connected(joints_file, config_file, tmp_path)
    t = app.tracks
    r = app.command("drive", {"vx": 1.0, "yaw": 0.0})
    assert r["notes"]  # 被夾到上限
    t0 = clock.t
    for _ in range(25):  # 0.5 s，期間一直送（像頁面按住按鈕）
        app.command("drive", {"vx": 1.0, "yaw": 0.0})
        run(app, clock, 0.02)
        # 加速度 0.5 m/s²（履帶 20 Hz 更新，用經過的時間算）
        assert t.drive.left <= 0.5 * (clock.t - t0) + 1e-9
    assert t.drive.left == pytest.approx(0.06)  # 預設上限 0.06 m/s
    assert t.drive.right == pytest.approx(0.06)
    # 模擬舵機真的在轉，回讀換算回來是往前（同一套假設，不能證明方向是對的）
    snap = app.state()["tracks"]
    assert all(w["speed_mps"] > 0.04 for w in snap["wheels"])
    # 校正值（T3）左 −1、右 +1：前進時左邊寫負速度、右邊寫正速度（MockBus 的速度暫存器）
    assert signed(bus.speed_reg[40]) < 0 < signed(bus.speed_reg[41])


def test_spin_in_place(joints_file, config_file, tmp_path):  # noqa: F811
    app, c, bus, clock = connected(joints_file, config_file, tmp_path)
    ymax = app.state()["tracks"]["limits"]["yaw_max_rad_s"]
    for _ in range(30):
        app.command("drive", {"vx": 0.0, "yaw": ymax})
        run(app, clock, 0.02)
    t = app.tracks
    assert t.drive.left == pytest.approx(-0.06, abs=1e-4) and t.drive.right == pytest.approx(0.06, abs=1e-4)  # yaw_max 狀態裡四捨五入到 0.001


def test_deadman_stops_with_decel_limit(joints_file, config_file, tmp_path):  # noqa: F811
    app, c, bus, clock = connected(joints_file, config_file, tmp_path)
    app.command("drive_speed", {"mps": 0.11})
    for _ in range(30):
        app.command("drive", {"vx": 0.11})
        run(app, clock, 0.02)
    t = app.tracks
    assert t.drive.left == pytest.approx(0.11)
    # 瀏覽器斷線：不再送 drive
    speeds = []
    for _ in range(int((DEADMAN_S + 0.5) / 0.02)):
        run(app, clock, 0.02)
        speeds.append(t.drive.left)
    assert speeds[-1] == 0.0
    # 減速度不超過 1 m/s²：每 0.02 s 一格，但履帶 20 Hz 更新，看每 0.1 s 的變化
    v = [0.11] + speeds
    assert max(v[k] - v[k + 5] for k in range(len(v) - 5)) <= DECEL_MPS2 * 0.1 + 0.05 * DECEL_MPS2 + 1e-9
    assert t.drive.left == 0.0 and app.state()["tracks"]["drive"]["deadman"]


def test_estop_ramps_then_torque_off(joints_file, config_file, tmp_path):  # noqa: F811
    app, c, bus, clock = connected(joints_file, config_file, tmp_path)
    for _ in range(20):
        app.command("drive", {"vx": 0.06})
        run(app, clock, 0.02)
    app.command("estop", {})
    t = app.tracks
    assert t.drive.estop_reason
    run(app, clock, 0.02)
    assert t.drive.left > 0  # 不是直接寫 0：照減速斜坡
    run(app, clock, 0.2)
    assert t.drive.stopped and t.torque == {40: False, 41: False}
    assert bus.torque[40] is False and bus.speed_reg[40] == 0
    with pytest.raises(CommandError, match="緊急停止"):
        app.command("drive", {"vx": 0.05})
    with pytest.raises(CommandError, match="緊急停止"):
        app.command("drive_torque", {"on": True})
    app.command("reset_estop", {})
    app.command("drive_torque", {"on": True})
    app.command("drive", {"vx": 0.03})


def test_overheat_stops_tracks(joints_file, config_file, tmp_path):  # noqa: F811
    app, c, bus, clock = connected(joints_file, config_file, tmp_path)
    for _ in range(10):
        app.command("drive", {"vx": 0.06})
        run(app, clock, 0.02)
    bus.temp[41] = 70.0
    t0, tripped_at = clock.t, None
    t = app.tracks
    # 溫度每 0.25 s 讀一次（SLOW_EVERY_S），最近 3 筆有 2 筆過門檻才停：最久 0.5 s（safety.Limits.worst_delay_s）
    for _ in range(80):
        if tripped_at is None:
            app.command("drive", {"vx": 0.06})
        run(app, clock, 0.02)
        if tripped_at is None and t.drive.estop_reason:
            tripped_at = clock.t
    assert t.drive.estop_reason and "溫度" in t.drive.estop_reason
    from duck_tracks.safety import Limits
    from servo_console.track_core import SLOW_EVERY_S
    assert tripped_at - t0 <= Limits().worst_delay_s(SLOW_EVERY_S) + 0.021 <= 0.53
    assert t.drive.stopped and t.torque[41] is False


def test_single_hot_reading_does_not_stop_tracks(joints_file, config_file, tmp_path):  # noqa: F811
    """單筆過溫（下一次讀值就回來）只警告、不停車；沿用中的舊值不重複計數。"""
    app, c, bus, clock = connected(joints_file, config_file, tmp_path)
    t = app.tracks
    for _ in range(60):  # 先讀滿 3 筆正常值（離群標記要有 3 筆才判斷）
        app.command("drive", {"vx": 0.06})
        run(app, clock, 0.02)
    bus.temp[41] = 70.0
    for _ in range(40):  # 等到讀到一次 70 °C 就馬上改回 30（只讓它讀到一筆）
        app.command("drive", {"vx": 0.06})
        run(app, clock, 0.02)
        if t.telemetry[41] is not None and t.telemetry[41].temp_c == 70:
            break
    else:
        raise AssertionError("沒有讀到 70 °C")
    bus.temp[41] = 30.0
    for _ in range(75):
        app.command("drive", {"vx": 0.06})
        run(app, clock, 0.02)
    assert not t.drive.estop_reason
    assert t.monitor.outlier_counts[41]["溫度"] == 1
    # 離群事件補上下一筆後寫進控制台 log（哪顆、值、前後值、同一拍另一顆）
    logs = [e["message"] for e in app.state()["events"] if "離群讀值" in e["message"]]
    assert logs and "ID 41 溫度 70 °C" in logs[0] and "下一筆 30" in logs[0] and "ID 40 30 °C" in logs[0]


def test_release_stops_and_torques_off(joints_file, config_file, tmp_path):  # noqa: F811
    app, c, bus, clock = connected(joints_file, config_file, tmp_path)
    for _ in range(20):
        app.command("drive", {"vx": 0.06})
        run(app, clock, 0.02)
    app.command("drive", {"vx": 0.06})
    app.command("release", {})
    assert not c.connected and not app.tracks.attached
    assert bus.torque[40] is False and bus.torque[41] is False and bus.speed_reg == {**bus.speed_reg, 40: 0, 41: 0}
    assert app.tracks.drive.stopped


def test_not_wheel_mode_refused_without_writing_eeprom(joints_file, config_file, tmp_path):  # noqa: F811
    app, c, bus, clock = make_app(joints_file, config_file, tmp_path)
    bus.mode[41] = 0  # 位置模式
    app.command("connect", {})
    assert c.connected  # 頭部照樣能用
    assert "不是輪模式" in app.state()["tracks"]["reason"]
    with pytest.raises(CommandError, match="不是輪模式"):
        app.command("drive_torque", {"on": True})
    assert bus.mode[41] == 0 and not bus.speed_writes  # 控制台沒有改模式、沒有寫速度
    assert not bus.torque[40] and not bus.torque[41]


def test_missing_drive_servo_does_not_block_head(joints_file, config_file, tmp_path):  # noqa: F811
    app, c, bus, clock = make_app(joints_file, config_file, tmp_path)
    bus.missing = {40}
    app.command("connect", {})
    assert c.connected and "沒有回應" in app.tracks.reason
    app.command("torque", {"joints": ["head_yaw"], "on": True})


def test_speed_choices(joints_file, config_file, tmp_path):  # noqa: F811
    app, *_ = connected(joints_file, config_file, tmp_path)
    with pytest.raises(CommandError):
        app.command("drive_speed", {"mps": 0.5})
    app.command("drive_speed", {"mps": 0.03})
    lim = app.state()["tracks"]["limits"]
    assert lim["speed_mps"] == 0.03 and lim["decel_mps2"] == 1.0
    # 輪距跟著 duck_tracks 的 DriveConfig（2026-12-12 縮窄後 0.2344 m）
    assert lim["yaw_max_rad_s"] == pytest.approx(0.03 / (app.tracks.drive.cfg.track_width_m / 2), abs=1e-3)
    assert app.tracks.drive.cfg.track_width_m == pytest.approx(0.2344)
    assert math.isclose(app.tracks.drive.cfg.max_track_speed, 0.03, rel_tol=1e-6)


def test_position_estop_also_stops_tracks(joints_file, config_file, tmp_path):  # noqa: F811
    """頭頸過熱自動緊急停止時，履帶也停。"""
    app, c, bus, clock = connected(joints_file, config_file, tmp_path)
    for _ in range(10):
        app.command("drive", {"vx": 0.06})
        run(app, clock, 0.02)
    bus.temp[31] = 70
    run(app, clock, 2.0)
    assert c.estop_reason and app.tracks.drive.estop_reason
    assert app.tracks.drive.stopped and app.tracks.torque[40] is False


def test_connect_turns_off_leftover_wheel_torque(joints_file, config_file, tmp_path):  # noqa: F811
    """duckd 放開前應該已經關了；萬一驅動舵機還開著扭力，控制台先寫速度 0 再關掉。"""
    app, c, bus, clock = make_app(joints_file, config_file, tmp_path)
    bus.torque[40] = bus.torque[41] = True
    app.command("connect", {})
    run(app, clock, 0.1)
    assert not bus.torque[40] and not bus.torque[41]
    assert bus.speed_writes and bus.speed_writes[-1] == {40: 0, 41: 0}


def test_stall_stops_tracks(joints_file, config_file, tmp_path):  # noqa: F811
    app, c, bus, clock = connected(joints_file, config_file, tmp_path)
    bus.stalled = {40}
    for _ in range(80):
        if app.tracks.drive.estop_reason:
            break
        app.command("drive", {"vx": 0.06})
        run(app, clock, 0.02)
    t = app.tracks
    with pytest.raises(CommandError, match="緊急停止"):
        app.command("drive", {"vx": 0.06})
    assert t.drive.estop_reason and ("堵轉" in t.drive.estop_reason or "電流" in t.drive.estop_reason)


def test_legless_with_legs_still_on_bus_refuses_tracks(joints_file, config_file, tmp_path):  # noqa: F811
    """設定是 legless 但腿裝回去了（匯流排上找得到 12～14、22～24）：履帶不能用（ADR-0026 §2.5）。"""
    app, c, bus, clock = make_app(joints_file, config_file, tmp_path)
    for i in (14, 24):
        bus.pos[i] = 0.0  # 模擬腳踝還接在匯流排上
    c.connect()
    app.tracks.attach()
    assert app.tracks.reason and "設定與實機不符" in app.tracks.reason and "[14, 24]" in app.tracks.reason
    with pytest.raises(CommandError, match="設定與實機不符"):
        app._drive("drive_torque", {"on": True})


# 校正檔 ---------------------------------------------------------------------


def test_uncalibrated_tracks_unavailable_and_say_why(joints_file, config_file, tmp_path):  # noqa: F811
    app, c, bus, clock = make_app(joints_file, config_file, tmp_path,
                                  calibration=CalibrationStatus(str(tmp_path / "none.json")))
    app.command("connect", {})
    snap = app.state()["tracks"]
    assert snap["available"] is False and "方向未校正" in snap["reason"]
    assert snap["calibration"]["calibrated"] is False
    with pytest.raises(CommandError, match="方向未校正"):
        app.command("drive_torque", {"on": True})
    with pytest.raises(CommandError, match="方向未校正"):
        app.command("drive", {"vx": 0.06})
    assert not bus.torque[40] and not bus.torque[41]


def test_swapped_ids_from_calibration(joints_file, config_file, tmp_path):  # noqa: F811
    """左右裝反時改校正檔的 ID（left=41、right=40），不改正負號。"""
    cal = calibrated(TrackCalibration(41, 40, 1, -1, "fixture：左右對調"))
    app, c, bus, clock = make_app(joints_file, config_file, tmp_path, calibration=cal)
    app.command("connect", {})
    app.command("drive_torque", {"on": True})
    for _ in range(40):
        app.command("drive", {"vx": 0.06})
        run(app, clock, 0.02)
    snap = app.state()["tracks"]
    assert [(w["id"], w["side"]) for w in snap["wheels"]] == [(41, "left"), (40, "right")]
    assert signed(bus.speed_reg[41]) > 0 > signed(bus.speed_reg[40])
    assert snap["calibration"]["left_id"] == 41 and snap["calibration"]["source"] == "fixture：左右對調"


def test_torque_on_low_voltage_message_says_retry(joints_file, config_file, tmp_path):  # noqa: F811
    """出力前一筆低電壓就拒絕（不濾波）；訊息說明可能是單筆讀低、再按一次，不是只說電壓不夠。"""
    app, c, bus, clock = make_app(joints_file, config_file, tmp_path)
    app.command("connect", {})
    bus.voltage = 6.4
    with pytest.raises(CommandError) as e:
        app.command("drive_torque", {"on": True})
    msg = str(e.value)
    assert "這一次讀到 6.4 V" in msg and "再按一次" in msg and "請量電池" in msg
    assert not any(bus.torque[i] for i in (40, 41))
    bus.voltage = 7.6
    app.command("drive_torque", {"on": True})  # 再按一次就好
    assert all(bus.torque[i] for i in (40, 41))


def _unplug(bus):
    """模擬 run 中拔 USB：之後所有讀寫都失敗。

    實機的 FeetechBus._call 把 pypot／pyserial 的例外（SerialException 是 OSError 的子類別）全部包成 BusError，
    這裡照那個樣子丟。"""
    from servo_console.bus import BusError

    def gone(*_a, **_k):
        raise BusError("SerialException: write failed: [Errno 19] No such device（模擬拔 USB）")
    for name in ("read_positions", "read_drive_fast", "read_status", "write_speeds", "set_torque", "write_goals"):
        setattr(bus, name, gone)


def test_unplugged_bus_says_cut_power_instead_of_claiming_torque_off(joints_file, config_file, tmp_path):  # noqa: F811
    """2026-12-19 實機 T4b：拔 USB 後輪子照最後的速度繼續轉。控制台不能崩潰，也不能說「已關扭力」。"""
    app, c, bus, clock = connected(joints_file, config_file, tmp_path)
    t = app.tracks
    for _ in range(20):
        app.command("drive", {"vx": 0.06})
        run(app, clock, 0.02)
    _unplug(bus)
    for _ in range(10):
        run(app, clock, 0.02)  # 不應該丟例外
    assert t.drive.estop_reason and "寫速度失敗" in t.drive.estop_reason
    errors = [e["message"] for e in app.state()["events"] if e["level"] == "error" and "寫速度失敗" in e["message"]]
    assert errors and "切斷舵機電源" in errors[0] and "已關扭力" not in errors[0]
    assert all(t.torque[i] is None for i in (40, 41))  # 不知道（沒有讀回），不是 False
