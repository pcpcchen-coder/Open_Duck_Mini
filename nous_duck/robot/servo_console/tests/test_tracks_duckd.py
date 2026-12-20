"""拆腿版「經 duckd 開車」（tracks_duckd.py，--tracks-via-duckd）：假的 duckd（記下收到的指令），不需要硬體、不開 socket。

重點：
- 不用進入調校模式（不借匯流排）就能開；控制台從頭到尾沒有打開匯流排。
- 頭沒接手時先 engage 再 release（停放，叫醒時照常抬頭對話），再 drive-start；已停放或出力中就直接 drive-start。
- 每筆 drive-cmd 只管 0.5 s（等於 deadman）；速度先在控制台夾住。
- 放開方向鍵＝速度 0（扭力保持）；履帶放鬆＝drive-stop；緊急停止／解除＝duckd estop／clear-estop。
- duckd 連不上、舊版、匯流排借出：照實回報，不假裝成功。
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from servo_console.body_profile import filter_joints, make_profile  # noqa: E402
from servo_console.bus import MockBus  # noqa: E402
from servo_console.controller import CommandError, Controller  # noqa: E402
from servo_console.joints import load_joints  # noqa: E402
from servo_console.server import ConsoleApp  # noqa: E402
from servo_console.system import Sensors, SoundPlayer  # noqa: E402
from servo_console.tracks_duckd import COMMAND_S, DuckdTrackDrive  # noqa: E402
from test_controller import config_file, joints_file  # noqa: E402,F401

from duck_tracks.calibration import TrackCalibration, calibrated  # noqa: E402

#: fixture：數值同 2026-12-19 實機 T3 的校正結果，這裡只是測試資料
T3_CAL = calibrated(TrackCalibration(40, 41, -1, 1, "fixture（數值同 2026-12-19 實機 T3）"))


class FakeDuckd:
    """假的 duckd 本機控制介面（mock）：只模擬這個模組會用到的回覆。"""

    def __init__(self, engaged=False, parked=False, tracks=True, bus_lent=None):
        self.calls: list[dict] = []
        self.engaged, self.parked, self.tracks, self.bus_lent = engaged, parked, tracks, bus_lent
        self.state = "off"
        self.alive = True
        self.estop = None

    def __call__(self, path, req, timeout):
        if not self.alive:
            return None
        self.calls.append(req)
        cmd = req["cmd"]
        if cmd == "status":
            return {"ok": True, "engaged": self.engaged, "parked": self.parked,
                    "tracks": {"state": self.state} if self.tracks else None,
                    "bus_lent": self.bus_lent, "auto_engage": {"state": "waiting"}}
        if cmd == "engage":
            self.engaged = True
            return {"ok": True, "head_rad": {}}
        if cmd == "release":
            self.engaged, self.parked = False, True
            return {"ok": True, "released": True, "parked": True}
        if cmd == "drive-start":
            if not (self.engaged or self.parked):
                return {"ok": False, "error": "duckd 沒有接手匯流排（先 duckd-ctl engage），或沒有設定履帶驅動"}
            self.state = "ready"
            return {"ok": True, "state": "ready"}
        if cmd == "drive-cmd":
            if self.state != "ready":
                return {"ok": False, "reason": "not_ready", "error": f"履帶是 {self.state}（先 drive-start）"}
            return {"ok": True, "clamped": False}
        if cmd == "drive-stop":
            self.state = "stopping" if self.state == "ready" else self.state
            return {"ok": True, "state": self.state}
        if cmd == "drive-status":
            if not self.tracks:
                return {"ok": False, "error": "這個 duckd 沒有啟用履帶驅動（拆腿版加 --tracks）"}
            on = self.state in ("ready", "stopping")
            return {"ok": True, "state": self.state, "fault": [], "warnings": [],
                    "calibration": {"calibrated": True, "left_id": 40, "right_id": 41},
                    "wheels": [{"id": 40, "torque": on, "voltage": 8.0, "current_ma": 30.0},
                               {"id": 41, "torque": on, "voltage": 8.0, "current_ma": 31.0}],
                    "drive": {"cmd_vx": 0.0, "cmd_yaw": 0.0, "left_mps": 0.0, "right_mps": 0.0,
                              "stopped": True, "estop": self.estop, "deadman": False, "clamped": False},
                    "odometry": {"distance_m": 0.0}}
        if cmd == "estop":
            self.estop = "local operator"
            return {"ok": True}
        if cmd == "clear-estop":
            self.estop = None
            return {"ok": True, "cleared": True}
        return {"ok": False, "error": f"unknown cmd {cmd!r}"}

    def cmds(self):
        return [c["cmd"] for c in self.calls if c["cmd"] not in ("status", "drive-status", "expressions", "imu-status")]


def make_app(joints_file, config_file, tmp_path, duckd):  # noqa: F811
    prof = make_profile("legless", "測試")
    joints = filter_joints(load_joints(joints_file), prof)
    opened = []

    def factory():
        opened.append(1)
        return MockBus([j.servo_id for j in joints])

    c = Controller(joints, factory, config_file, tmp_path / "poses.json", mock=True,
                   torque_locked=prof.torque_locked, builtin_poses={})
    tracks = DuckdTrackDrive(c, T3_CAL, "/fake/duckd.sock", request=duckd)
    app = ConsoleApp(c, Sensors(mock=True), SoundPlayer(None, mock=True), None, b"<!doctype html>", profile=prof, tracks=tracks)
    return app, tracks, opened


def test_drive_without_calibration_mode_engages_parks_then_starts(joints_file, config_file, tmp_path):  # noqa: F811
    duckd = FakeDuckd()
    app, t, opened = make_app(joints_file, config_file, tmp_path, duckd)
    t.tick(force=True)
    snap = app.state()["tracks"]
    assert snap["via"] == "duckd" and snap["available"] and not app.controller.connected
    app.command("drive_torque", {"on": True})
    assert duckd.cmds() == ["engage", "release", "drive-start"]  # 頭接手後馬上停放，叫醒時照常抬頭對話
    app.command("drive", {"vx": 0.06, "yaw": 0.0})
    sent = duckd.calls[-1]
    assert sent["cmd"] == "drive-cmd" and sent["vx"] == pytest.approx(0.06) and sent["duration"] == COMMAND_S == 0.5
    assert sent["vy"] == 0.0
    assert not opened  # 控制台從頭到尾沒有打開匯流排


def test_already_parked_skips_engage(joints_file, config_file, tmp_path):  # noqa: F811
    duckd = FakeDuckd(parked=True)
    app, t, _ = make_app(joints_file, config_file, tmp_path, duckd)
    app.command("drive_torque", {"on": True})
    assert duckd.cmds() == ["drive-start"]


def test_speed_is_clamped_before_sending(joints_file, config_file, tmp_path):  # noqa: F811
    duckd = FakeDuckd(engaged=True)
    app, t, _ = make_app(joints_file, config_file, tmp_path, duckd)
    app.command("drive_torque", {"on": True})
    app.command("drive_speed", {"mps": 0.03})
    out = app.command("drive", {"vx": 0.2, "yaw": 5.0})
    sent = duckd.calls[-1]
    assert sent["vx"] == pytest.approx(0.03) and sent["yaw"] == pytest.approx(0.03 / (0.2344 / 2), rel=0.01)
    assert out["notes"]
    with pytest.raises(CommandError):
        app.command("drive_speed", {"mps": 0.5})


def test_release_sends_zero_keeps_torque_and_relax_sends_drive_stop(joints_file, config_file, tmp_path):  # noqa: F811
    duckd = FakeDuckd(engaged=True)
    app, t, _ = make_app(joints_file, config_file, tmp_path, duckd)
    app.command("drive_torque", {"on": True})
    t.tick(force=True)
    app.command("drive_stop", {})
    assert duckd.calls[-1] == {"cmd": "drive-cmd", "vx": 0.0, "vy": 0.0, "yaw": 0.0, "duration": COMMAND_S,
                               "source": "operator"}
    app.command("drive_torque", {"on": False})
    assert duckd.calls[-1]["cmd"] == "drive-stop"


def test_estop_and_reset_go_to_duckd(joints_file, config_file, tmp_path):  # noqa: F811
    duckd = FakeDuckd(engaged=True)
    app, t, _ = make_app(joints_file, config_file, tmp_path, duckd)
    app.command("drive_torque", {"on": True})
    app.command("estop", {})
    assert "estop" in duckd.cmds()
    with pytest.raises(CommandError, match="緊急停止"):
        app.command("drive", {"vx": 0.03, "yaw": 0.0})
    app.command("reset_estop", {})
    assert duckd.cmds()[-1] == "clear-estop" and t._estop is None


def test_duckd_unreachable_is_reported_not_faked(joints_file, config_file, tmp_path):  # noqa: F811
    duckd = FakeDuckd(engaged=True)
    app, t, _ = make_app(joints_file, config_file, tmp_path, duckd)
    duckd.alive = False
    t.tick(force=True)
    snap = app.state()["tracks"]
    assert not snap["available"] and "連不上 duckd" in snap["reason"]
    with pytest.raises(CommandError, match="連不上 duckd"):
        app.command("drive_torque", {"on": True})


def test_bus_lent_or_no_tracks_refuses(joints_file, config_file, tmp_path):  # noqa: F811
    app, t, _ = make_app(joints_file, config_file, tmp_path, FakeDuckd(bus_lent={"holder": "舵機控制台"}))
    with pytest.raises(CommandError, match="匯流排借給"):
        app.command("drive_torque", {"on": True})
    duckd = FakeDuckd(tracks=False)
    app, t, _ = make_app(joints_file, config_file, tmp_path, duckd)
    t.tick(force=True)
    assert "--tracks" in app.state()["tracks"]["reason"]
    with pytest.raises(CommandError, match="--tracks"):
        app.command("drive_torque", {"on": True})


def test_old_duckd_says_update(joints_file, config_file, tmp_path):  # noqa: F811
    duckd = FakeDuckd()
    duckd.tracks = True

    def old(path, req, timeout):
        if req["cmd"] == "drive-status":
            return {"ok": False, "error": "unknown cmd 'drive-status'"}
        return duckd(path, req, timeout)

    app, t, _ = make_app(joints_file, config_file, tmp_path, old)
    t.tick(force=True)
    assert "舊版" in app.state()["tracks"]["reason"]
