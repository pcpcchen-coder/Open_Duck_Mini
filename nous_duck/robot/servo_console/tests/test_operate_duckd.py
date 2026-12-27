"""「操控」頁經 duckd 一起控制整隻鴨子（tracks_duckd.py＋server）：用**假的 duckd**（fake_duckd.py，mock）測。

假 duckd 裡跑真的 track_core（航向回饋、轉到角度、零偏），航向來源是模擬陀螺儀（輪速 × 0.61＋零偏），
頭照 30°/s 走到目標。**不代表實機**；介面照共用筆記（j-heading-console-plan §5、§9～16）與 A 線提案 §1、§8。

重點：
- 開車有 IMU 航向回饋：搖桿的 yaw 夾到 yaw_max_body；轉到角度要心跳、到了回 reached。
- 頭頸 look 每次 hold_s 2；表情 express 帶 sound:true，回報照實轉給頁面（played null＝不知道）。
- 表情請求等回覆時不拿鎖（不卡搖桿與轉向心跳）。
- 舊版 duckd（A2a 之前）：每個功能照實寫不能用的原因。
- 調校（維修）模式：不能開車、不能從操控頁動頭。
- IMU 由 duckd 提供時控制台不開 I2C。
"""
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from servo_console.body_profile import filter_joints, make_profile  # noqa: E402
from servo_console.bus import MockBus  # noqa: E402
from servo_console.controller import CommandError, Controller  # noqa: E402
from servo_console.fake_duckd import MOCK_CAL, PRE_A2_CMDS, FakeDuckd  # noqa: E402
from servo_console.joints import load_joints  # noqa: E402
from servo_console.server import ConsoleApp  # noqa: E402
from servo_console.system import Sensors, SoundPlayer  # noqa: E402
from servo_console.tracks import TrackDrive  # noqa: E402
from servo_console.tracks_duckd import COMMAND_S, LOOK_HOLD_S, DuckdTrackDrive  # noqa: E402
from test_controller import config_file, joints_file  # noqa: E402,F401

#: 表情清單 fixture（形狀同 duckd 的 `expressions`；名稱是測試資料）
EXPRS = [{"id": "neutral", "name_zh": "平常", "sound": None, "nous_allowed": True},
         {"id": "happy", "name_zh": "開心", "sound": "chirp_happy", "nous_allowed": True},
         {"id": "low_battery", "name_zh": "沒電", "sound": None, "nous_allowed": False}]


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class Rig:
    def __init__(self, joints_file, config_file, tmp_path, cmds=None):  # noqa: F811
        self.clock = Clock()
        self.fake = FakeDuckd(expressions=EXPRS, clock=self.clock, **({"cmds": cmds} if cmds else {}))
        self.sent: list[dict] = []
        prof = make_profile("legless", "測試")
        joints = filter_joints(load_joints(joints_file), prof)
        self.bus = MockBus([j.servo_id for j in joints] + [40, 41])
        self.bus._wheel_init()
        self.bus.mode.update({40: 1, 41: 1})
        c = Controller(joints, lambda: self.bus, config_file, tmp_path / "poses.json", clock=self.clock, mock=True,
                       torque_locked=prof.torque_locked, builtin_poses={})
        self.t = DuckdTrackDrive(c, MOCK_CAL, "/fake/duckd.sock", request=self.request, clock=self.clock,
                                 local=TrackDrive(c, MOCK_CAL, clock=self.clock, sleep=lambda dt: None))
        self.sensors = Sensors(mock=True, feet=False)
        self.app = ConsoleApp(c, self.sensors, SoundPlayer(None, mock=True), None, b"<!doctype html>",
                              profile=prof, tracks=self.t)
        self.on_request = None

    def request(self, path, req, timeout):
        self.sent.append(dict(req))
        if self.on_request:
            self.on_request(req)
        return self.fake.handle(req)

    def run(self, seconds, dt=0.05, every=None):
        """模擬時間前進：假 duckd 的迴圈＋控制台的 tick。`every(i)` 每一步呼叫（送心跳用）。"""
        for i in range(int(round(seconds / dt))):
            self.clock.t += dt
            self.fake.step(self.clock.t)
            if every:
                every(i)
            self.t.tick()

    def last(self, cmd):
        return [r for r in self.sent if r["cmd"] == cmd][-1]


@pytest.fixture
def rig(joints_file, config_file, tmp_path):  # noqa: F811
    r = Rig(joints_file, config_file, tmp_path)
    r.run(1.5)  # 靜止 > 1 s：零點偏差估好了
    return r


def test_state_shows_whole_duck(rig):
    s = rig.app.state()
    tr = s["tracks"]
    f = tr["features"]
    assert f["drive"]["ok"] and f["heading"]["ok"] and f["head"]["ok"] and f["expressions"]["ok"] and f["imu"]["ok"]
    assert not f["turn"]["ok"] and "履帶出力" in f["turn"]["reason"]  # 還沒出力
    assert tr["heading"]["bias_ready"] and tr["yaw_max_body"] > 0
    assert tr["head"]["owner"] in ("parked", "conversation") and set(tr["head"]["bounds_deg"]) >= {"head_yaw"}
    assert [e["id"] for e in tr["expressions"]] == ["neutral", "happy"]  # 只列 Nous 也能叫的
    assert tr["eyes"]["expression_source"] == "presence" and tr["mock_duckd"]
    assert s["imu"]["via"] == "duckd" and "feet" not in s


def test_joystick_yaw_is_body_rate_capped_by_duckd(rig):
    rig.app.command("drive_torque", {"on": True})
    assert rig.fake.state == "ready"
    rig.run(0.3)
    body = rig.app.state()["tracks"]["yaw_max_body"]
    out = rig.app.command("drive", {"vx": 0.0, "yaw": 5.0})
    sent = rig.last("drive-cmd")
    assert sent["yaw"] == pytest.approx(body * 0.06 / 0.11, abs=1e-3)  # 預設檔位 0.06：按比例縮
    assert sent["duration"] == COMMAND_S and out["notes"]
    assert rig.app.state()["tracks"]["limits"]["yaw_max_rad_s"] == pytest.approx(body * 0.06 / 0.11, abs=1e-3)
    rig.app.command("drive_speed", {"mps": 0.11})
    rig.app.command("drive", {"vx": 0.0, "yaw": 5.0})
    cap = rig.last("drive-cmd")["yaw"]
    assert cap == pytest.approx(body, abs=1e-3)  # 最高檔＝duckd 的 yaw_max_body
    rig.run(1.0, every=lambda i: i % 3 == 0 and rig.app.command("drive", {"vx": 0.0, "yaw": cap}))
    assert rig.fake.gyro.true_yaw > 0.2  # 真的有轉（模擬）


def test_turn_to_angle_with_heartbeat_reaches(rig):
    rig.app.command("drive_torque", {"on": True})
    rig.run(0.3)
    rig.app.command("drive_turn", {"deg": 90, "turn_id": "t1"})
    rig.run(12.0, every=lambda i: i % 3 == 0 and (rig.app.state()["tracks"]["turn"] or {}).get("active")
            and rig.app.command("drive_turn", {"deg": 90, "turn_id": "t1"}))
    turn = rig.app.state()["tracks"]["turn"]
    assert turn["result"] == "reached" and abs(turn["turned_deg"] - 90) < 3
    assert abs(rig.fake.gyro.true_yaw * 57.2958 - 90) < 5  # 模擬的真實轉角


def test_turn_stops_when_heartbeat_stops(rig):
    rig.app.command("drive_torque", {"on": True})
    rig.run(0.3)
    rig.app.command("drive_turn", {"deg": 180, "turn_id": "t2"})
    rig.run(1.5)
    assert rig.app.state()["tracks"]["turn"]["result"] == "heartbeat_lost"


def test_turn_refused_before_torque_and_bad_args(rig):
    with pytest.raises(CommandError, match="履帶是 off"):
        rig.app.command("drive_turn", {"deg": 90, "turn_id": "x"})
    with pytest.raises(CommandError, match="720"):
        rig.app.command("drive_turn", {"deg": 800, "turn_id": "x"})
    with pytest.raises(CommandError, match="turn_id"):
        rig.app.command("drive_turn", {"deg": 90, "turn_id": ""})


@pytest.mark.parametrize("period", ["rest", "awake"])
def test_look_last_command_wins_and_returns_to_conversation(rig, period):
    rig.fake.handle({"cmd": "fake-awake", "period": period})
    rig.app.command("look", {"targets_deg": {"head_yaw": 30, "neck_pitch": 100}})
    sent = rig.last("look")
    assert sent["hold_s"] == LOOK_HOLD_S == 2.0 and sent["targets_deg"]["head_yaw"] == 30.0
    rig.run(0.2)
    head = rig.app.state()["tracks"]["head"]
    assert head["owner"] == "local" and head["goal_deg"]["neck_pitch"] == 63.0  # duckd 夾範圍
    assert rig.app.state()["tracks"]["last_look"]["clamped"]
    rig.run(5.0)  # 放手：走到目標＋2 s 後交還對話
    head = rig.app.state()["tracks"]["head"]
    assert head["owner"] == "conversation"
    if period == "rest":  # 休息時段（或 #301 之前）：交還後頭停在原地
        assert head["actual_deg"]["head_yaw"] == pytest.approx(30.0)
    else:  # 醒著時段（ADR-0031）：交還後走向對話姿勢＋東張西望（mock 的固定方向）
        aw = rig.app.state()["tracks"]["awake"]
        assert aw["idle_pose"] == "talk" and abs(head["actual_deg"]["head_yaw"] - aw["glance"]["now_deg"]["head_yaw"]) < 1


def test_look_rejects_unknown_joint(rig):
    with pytest.raises(CommandError, match="只能動"):
        rig.app.command("look", {"targets_deg": {"left_antenna": 10}})


def test_express_with_sound_reports_three_ways(rig):
    out = rig.app.command("express", {"name": "happy"})["express"]
    sent = rig.last("express")
    assert sent == {"cmd": "express", "name": "happy", "duration_s": 5.0, "sound": True}
    assert out["eyes"]["ok"] and out["sound"]["played"] is None and out["sound"]["reason"] == "mock"
    rig.run(0.2)
    eyes = rig.app.state()["tracks"]["eyes"]
    assert eyes["expression"] == "happy" and eyes["expression_source"] == "local"
    with pytest.raises(CommandError, match="不能手動按"):
        rig.app.command("express", {"name": "low_battery"})  # 反映真實狀態的本機專用表情


def test_express_waits_without_holding_the_lock(rig):
    """duckd 最多等 duck-voice 0.3 s：等的時候搖桿、轉向心跳、讀狀態不能被卡住。"""
    got = {}

    def try_lock():
        got["lock"] = rig.t.lock.acquire(timeout=0.2)
        if got["lock"]:
            rig.t.lock.release()

    def probe(req):
        if req["cmd"] == "express":
            th = threading.Thread(target=try_lock)
            th.start()
            th.join()
    rig.on_request = probe
    rig.app.command("express", {"name": "neutral"})
    assert got["lock"] is True


def test_estop_stops_tracks_and_head(rig):
    rig.app.command("drive_torque", {"on": True})
    rig.app.command("estop", {})
    rig.run(1.0)
    tr = rig.app.state()["tracks"]
    assert rig.fake.estop_reason and tr["head"]["owner"] == "estop"
    assert not tr["features"]["head"]["ok"] and rig.fake.state in ("stopping", "off")
    with pytest.raises(CommandError, match="緊急停止"):
        rig.app.command("drive_turn", {"deg": 30, "turn_id": "e"})


def test_imu_lost_refuses_drive_start_with_reason(rig):
    rig.fake.gyro.dead = True
    rig.run(0.5)
    with pytest.raises(CommandError, match="IMU"):
        rig.app.command("drive_torque", {"on": True})
    f = rig.app.state()["tracks"]["features"]
    assert not f["heading"]["ok"] and "IMU" in f["heading"]["reason"]


def test_service_mode_cannot_drive_or_move_head(rig):
    rig.app.command("connect", {})
    assert rig.t.service and not rig.sensors.is_open()  # duckd 持有 IMU：控制台不開 I2C
    f = rig.app.state()["tracks"]["features"]
    assert "先結束調校" in f["drive"]["reason"] and "關節滑桿" in f["head"]["reason"]
    for action, body in (("drive", {"vx": 0.03, "yaw": 0.0}), ("drive_torque", {"on": True}),
                         ("drive_turn", {"deg": 10, "turn_id": "s"})):
        with pytest.raises(CommandError, match="先結束調校"):
            rig.app.command(action, body)
    with pytest.raises(CommandError, match="關節滑桿"):
        rig.app.command("look", {"targets_deg": {"head_yaw": 0}})
    rig.app.command("release", {})
    rig.run(0.3)
    assert not rig.t.service and rig.app.state()["tracks"]["features"]["drive"]["ok"]


def test_old_duckd_says_what_is_missing(joints_file, config_file, tmp_path):  # noqa: F811
    r = Rig(joints_file, config_file, tmp_path, cmds=PRE_A2_CMDS)
    r.run(1.5)
    f = r.app.state()["tracks"]["features"]
    assert f["drive"]["ok"]  # 舊版也能開，但沒有航向回饋，照實寫
    assert not f["heading"]["ok"] and "舊版" in f["heading"]["reason"] and "IMU" in f["heading"]["reason"]
    assert not f["turn"]["ok"] and not f["head"]["ok"] and "head" in f["head"]["reason"]
    assert not f["expressions"]["ok"] and "沒有表情清單" in f["expressions"]["reason"]
    assert not f["imu"]["ok"] and "imu-status" in f["imu"]["reason"]
    assert not r.t.imu_owned()  # 舊版 duckd 不碰 BNO055：控制台可以自己讀
    out = r.app.command("express", {"name": "happy"})["express"]
    assert out["sound"] == {"requested": True, "played": False, "reason": "duckd_no_sound"}
    r.app.command("drive_torque", {"on": True})
    with pytest.raises(CommandError, match="舊版"):
        r.app.command("drive_turn", {"deg": 90, "turn_id": "o"})
    r.app.command("connect", {})
    assert r.sensors.is_open()
    r.app.release()


def test_duckd_down_every_feature_says_so(rig):
    rig.on_request = lambda req: None
    real = rig.fake.handle
    rig.fake.handle = lambda req: None
    rig.run(1.5)
    f = rig.app.state()["tracks"]["features"]
    assert all(not v["ok"] and "連不上 duckd" in v["reason"] for v in f.values())
    with pytest.raises(CommandError, match="連不上 duckd"):
        rig.app.command("express", {"name": "happy"})
    rig.fake.handle = real
    rig.run(1.5)  # duckd 回來：重新拿表情清單
    assert rig.app.state()["tracks"]["features"]["expressions"]["ok"]


# ---------------------------------------------------------------- 對齊 A2a #245／A2b #248 的實際回覆格式（2026-12-19）
def test_imu_status_top_level_fields_reach_sensors_tab(rig):
    """duckd 的 imu-status 欄位放在最上層（沒有巢狀 imu、沒有 mode）：感測分頁照收。"""
    rep = rig.fake.handle({"cmd": "imu-status"})
    assert "imu" not in rep and "mode" not in rep and rep["owner"] == "duckd" and rep["ok"]
    imu = rig.app.state()["imu"]
    assert imu["ok"] and imu["via"] == "duckd" and imu["calibration"] == [3, 3, 3, 0] and len(imu["euler_deg"]) == 3


def test_imu_stale_is_still_owned_by_duckd(rig):
    """讀值過期時 duckd 回 ok:false＋error：控制台照樣當作 duckd 持有（不開 I2C），畫面寫 error。"""
    rig.fake.handle({"cmd": "fake-imu", "dead": True})
    rig.run(1.3)  # 和 duckd 一樣：超過 1 s 沒更新才算過期
    assert rig.t.imu_owned()
    imu = rig.app.state()["imu"]
    assert not imu["ok"] and "過期" in imu["error"] and imu["via"] == "duckd"


def test_look_auto_engaged_is_passed_to_page(rig):
    assert rig.app.state()["tracks"]["head"]["goal_deg"] is None  # 停放、沒出力：和 duckd 一樣是 null
    rig.app.command("look", {"targets_deg": {"head_yaw": 10}})
    assert rig.app.state()["tracks"]["last_look"]["auto_engaged"] is True
    rig.app.command("look", {"targets_deg": {"head_yaw": 12}})
    assert rig.app.state()["tracks"]["last_look"]["auto_engaged"] is False  # 已經出力，不用再接手


def test_look_refused_shows_duckd_error(rig):
    rig.fake.handle({"cmd": "estop", "reason": "測試"})
    with pytest.raises(CommandError, match="estop"):
        rig.app.command("look", {"targets_deg": {"head_yaw": 10}})


def test_express_sound_fields_match_duckd(rig):
    out = rig.app.command("express", {"name": "happy"})["express"]
    assert set(out["sound"]) == {"requested", "sound", "cue_sent", "played", "reason", "waited_ms"}
    assert out["sound"]["sound"] == "chirp_happy"
    out = rig.app.command("express", {"name": "neutral"})["express"]
    assert out["sound"]["played"] is False and out["sound"]["reason"] == "no_sound"  # 這個表情沒有音效


def test_expressions_reply_has_current_expression(rig):
    rep = rig.fake.handle({"cmd": "expressions"})
    assert {"expression", "expression_source", "expression_until_s"} <= set(rep)


# ---------------------------------------------------------------- 誰在開車（ADR-0028 §2.3 第 3 點、§5 第 7 項；duckd #258）
def test_console_drive_commands_say_operator(rig):
    rig.app.command("drive_torque", {"on": True})
    rig.run(0.2)
    rig.app.command("drive", {"vx": 0.03, "yaw": 0.0})
    rig.app.command("drive_turn", {"deg": 30, "turn_id": "page-1"})
    rig.app.command("drive_torque", {"on": False})
    for cmd in ("drive-start", "drive-cmd", "drive-turn", "drive-stop"):
        assert rig.last(cmd)["source"] == "operator", cmd


def test_mission_owner_shown_and_operator_takes_over(rig):
    assert rig.fake.handle({"cmd": "fake-mission", "action": "start", "vx": 0.04, "yaw": 0.1, "seconds": 30})["ok"]
    rig.run(0.6)
    tr = rig.app.state()["tracks"]
    assert tr["owner_known"] and tr["owner"]["source"] == "mission" and tr["mock_mission"]["running"]
    assert tr["features"]["drive"]["ok"]  # 導航在開時人照樣可以操作（人優先）
    rig.app.command("drive", {"vx": 0.0, "yaw": 0.0})  # 推搖桿＝接手
    rig.run(0.3)
    rig.t.tick(force=True)
    tr = rig.app.state()["tracks"]
    assert tr["owner"]["source"] == "operator"
    assert tr["last_preempted"]["source"] == "mission" and tr["last_preempted"]["by"] == "operator"
    assert tr["mock_mission"]["last"]["result"] == "preempted"


def test_operator_takes_over_a_mission_turn_result_is_preempted(rig):
    rig.fake.handle({"cmd": "fake-mission", "action": "start", "seconds": 30})
    rig.run(0.3)
    assert rig.fake.handle({"cmd": "drive-turn", "deg": 90, "turn_id": "nav-7", "duration": 0.5, "source": "mission"})["ok"]
    rig.run(0.2)
    rig.app.command("drive_turn", {"deg": 10, "turn_id": "page-2"})  # 人按「轉到角度」：導航的轉向讓出
    assert rig.fake.core.turn.turn_id == "page-2"
    assert any(c.get("turn_id") == "nav-7" for c in rig.fake.calls)
    # 導航再送 nav-7：已經不是目前的轉向，算新的轉向，被人的轉向擋下（preempted），不會搶回來
    hb = rig.fake.handle({"cmd": "drive-turn", "deg": 90, "turn_id": "nav-7", "duration": 0.5, "source": "mission"})
    assert hb["reason"] == "preempted" and rig.fake.core.turn.turn_id == "page-2"


def test_stop_mission_button_sends_operator_stop(rig):
    rig.fake.handle({"cmd": "fake-mission", "action": "start", "vx": 0.05, "seconds": 30})
    rig.run(0.6)
    out = rig.app.command("drive_stop_mission", {})
    assert "停下" in out["message"]
    sent = rig.last("drive-stop")
    assert sent["source"] == "operator"
    rig.run(0.5)
    rig.t.tick(force=True)
    tr = rig.app.state()["tracks"]
    # 人的停止：擁有權留在人身上（保留期 hold "stop"，duckd #263），導航下一筆回 preempted → 任務結束
    assert tr["owner"]["source"] == "operator" and tr["owner"]["hold"] == "stop"
    assert tr["last_stop"]["source"] == "operator" and tr["mock_mission"]["running"] is False
    assert tr["mock_mission"]["last"]["result"] == "stopped"  # 保留期被擋：寫「被停止」，不是「被人接手」
    rig.run(2.0)
    assert rig.fake.state == "off"  # 照斜坡停下後放鬆，導航沒有再開


def test_old_duckd_without_owner_field_shows_nothing(joints_file, config_file, tmp_path):  # noqa: F811
    r = Rig(joints_file, config_file, tmp_path, cmds=PRE_A2_CMDS)
    orig = r.fake.handle

    def strip(req):  # #258 之前的 duckd：drive-status 沒有 owner 這幾個欄位
        rep = orig(req)
        for k in ("owner", "preempted_count", "last_preempted", "last_stop", "mock_mission"):
            rep.pop(k, None)
        return rep
    r.fake.handle = strip
    r.run(0.5)
    tr = r.app.state()["tracks"]
    assert tr["owner_known"] is False and tr["owner"] is None and tr["last_preempted"] is None and tr["last_stop"] is None


# ------------------------------------------------------------ 醒著時段（A 線 #301，ADR-0031；假 duckd，mock）
def test_awake_status_passed_through_and_old_duckd_is_none(rig):
    rig.run(0.2)
    aw = rig.app.state()["tracks"]["awake"]
    assert aw["period"] == "awake" and aw["reason"] == "schedule" and aw["docked_charging"] is None  # 沒有充電量測
    rig.fake.handle({"cmd": "fake-awake", "reason": "clock_unsynced"})
    rig.t.tick(force=True)
    aw = rig.app.state()["tracks"]["awake"]
    assert aw["period"] == "rest" and aw["clock_synced"] is False and aw["idle_pose"] == "level"
    rig.fake.handle({"cmd": "fake-awake", "present": False})  # #301 之前的 duckd：沒有 awake
    rig.t.tick(force=True)
    assert rig.app.state()["tracks"]["awake"] is None


def test_awake_idle_moves_head_only_when_idle_and_engaged(rig):
    rig.fake.handle({"cmd": "engage"})
    rig.run(3.0)
    assert rig.app.state()["tracks"]["awake"]["idle_pose"] == "talk"
    rig.fake.handle({"cmd": "fake-presence", "state": "listening"})  # 對話中：頭給對話用
    rig.t.tick(force=True)
    assert rig.app.state()["tracks"]["awake"]["idle_pose"] == "level"


def test_nav_look_wins_over_awake_idle(rig):
    """醒著閒置（ADR-0031）和看路請求（ADR-0029 §2.1）同時：看路優先，頭低著不東張西望（假 duckd，mock）。"""
    rig.fake.handle({"cmd": "engage"})
    rig.run(3.0)
    rig.run(3.0, every=lambda i: rig.fake.handle({"cmd": "head-look", "source": "mission"}))
    assert rig.fake.head_actual["head_pitch"] == pytest.approx(-38.0, abs=1) and rig.fake.head_actual["head_yaw"] == pytest.approx(0.0, abs=1)


@pytest.mark.parametrize("veto", ["battery_warn", "battery_critical", "temperature", "head_block:low_voltage"])
def test_awake_veto_rests_head_and_reaches_console(rig, veto):
    """整天抬頭被擋（A 線 #313，ADR-0031 §2.5；假 duckd，mock）：頭放鬆、不再東張西望，原因照原樣傳到控制台。"""
    rig.fake.handle({"cmd": "engage"})
    rig.run(3.0)
    assert rig.fake.handle({"cmd": "fake-awake", "veto": veto})["ok"]
    rig.t.tick(force=True)
    a = rig.app.state()["tracks"]["awake"]
    assert a["all_day"]["veto"] == veto and a["all_day"]["last_rest"]["why"] == veto and a["idle_pose"] == "level"
    assert not rig.fake.engaged
    rig.fake.handle({"cmd": "engage"})  # 手動出力：頭照舊不動，但不再東張西望
    rig.run(3.0)
    assert rig.app.state()["tracks"]["awake"]["idle_pose"] == "level"


def test_awake_break_counts_down_and_clears(rig):
    rig.fake.handle({"cmd": "engage"})
    rig.run(3.0)
    rig.fake.handle({"cmd": "fake-awake", "veto": "break", "break_remaining_s": 2.0})
    rig.t.tick(force=True)
    d = rig.app.state()["tracks"]["awake"]["all_day"]
    assert d["veto"] == "break" and d["last_rest"]["why"] == "max_engaged" and 0 < d["break_remaining_s"] <= 2.0
    rig.run(2.5)
    rig.t.tick(force=True)
    d = rig.app.state()["tracks"]["awake"]["all_day"]
    assert d["veto"] is None and d["break_remaining_s"] == 0.0


def test_awake_veto_invalid_is_rejected(rig):
    r = rig.fake.handle({"cmd": "fake-awake", "veto": "tired"})
    assert r["ok"] is False and r["reason"] == "invalid"


def test_battery_warn_threshold_passed_through(rig):
    """電池預警門檻（設定頁 eyes.low_battery_warn_v）照 duckd 的 battery_alert.warn_v 傳到頁面；舊版沒有 → None。"""
    rig.run(0.2)
    assert rig.app.state()["tracks"]["battery_alert"] == {"level": "ok", "warn_v": 7.2}
    rig.fake.handle({"cmd": "fake-power", "warn_v": 7.0})
    rig.fake.handle({"cmd": "fake-awake", "veto": "battery_warn"})
    rig.t.tick(force=True)
    assert rig.app.state()["tracks"]["battery_alert"] == {"level": "warn", "warn_v": 7.0}
    orig = rig.fake.handle  # 舊版 duckd：status 沒有 battery_alert

    def old(req):
        r = orig(req)
        if req.get("cmd") == "status":
            r.pop("battery_alert", None)
        return r

    rig.fake.handle = old
    rig.t.tick(force=True)
    assert rig.app.state()["tracks"]["battery_alert"] is None


def test_rest_guard_passed_through(rig):
    """休息時段擋 Nous 的頭部指令（A 線 #315）：active、本機喚醒的對話、被擋次數照原樣傳到頁面（假 duckd，mock）。"""
    rig.run(0.2)
    g = rig.app.state()["tracks"]["awake"]["rest_guard"]
    assert g["active"] is False and sum(g["blocked"].values()) == 0
    rig.fake.handle({"cmd": "fake-awake", "period": "rest", "block": "look"})
    rig.fake.handle({"cmd": "fake-awake", "block": "gesture"})
    rig.t.tick(force=True)
    g = rig.app.state()["tracks"]["awake"]["rest_guard"]
    assert g["active"] is True and g["blocked"]["look"] == 1 and g["blocked"]["gesture"] == 1 and g["last"]["what"] == "gesture"
    rig.fake.handle({"cmd": "fake-awake", "local_conversation": True})
    rig.t.tick(force=True)
    g = rig.app.state()["tracks"]["awake"]["rest_guard"]
    assert g["active"] is False and g["local_conversation"] is True and g["local_conversation_started_at"] is not None
    assert rig.fake.handle({"cmd": "fake-awake", "block": "nod"})["reason"] == "invalid"


# ---------------------------------------------------------------- 取得舵機控制：duckd 讓出匯流排後仍開著 I2C（2026-12-24 實機每次都失敗）
DUCKD_PROC = (3572250, "python -m duckd --body head")


def _with_users(rig, port=(), i2c=()):
    rig.app.controller.port_users = lambda: list(port)
    rig.app.controller.i2c_users = lambda: list(i2c)
    return rig.app.controller


def test_connect_ok_when_duckd_keeps_i2c_for_imu(rig):
    c = _with_users(rig, i2c=[DUCKD_PROC])
    rig.run(1.5)
    rig.app.command("connect", {})
    assert c.connected and not rig.sensors.is_open()  # 控制台自己沒有開 I2C
    rig.app.release()


def test_connect_asks_duckd_again_when_ownership_unknown(rig):
    """上次問 duckd 逾時：連線前重問，不會因為不知道就誤擋。"""
    c = _with_users(rig, i2c=[DUCKD_PROC])
    real, rig.fake.handle = rig.fake.handle, lambda req: None  # duckd 忙著，這段時間都問不到
    rig.run(1.5)
    assert not rig.t.imu_owned()
    rig.fake.handle = real
    rig.app.command("connect", {})
    assert c.connected and not rig.sensors.is_open()
    rig.app.release()


def test_connect_still_refused_when_serial_port_busy(rig, caplog):
    c = _with_users(rig, port=[(4242, "python v2_rl_walk_mujoco.py")], i2c=[DUCKD_PROC])
    rig.run(1.5)
    with pytest.raises(CommandError, match="4242"):
        rig.app.command("connect", {})
    assert not c.connected
    assert "取得舵機控制失敗" in caplog.text and "4242" in caplog.text  # 原因寫進服務紀錄
    assert any(e["level"] == "error" and "4242" in e["message"] for e in rig.app.state()["events"])


def test_connect_still_checks_i2c_when_console_reads_imu_itself(joints_file, config_file, tmp_path):  # noqa: F811
    """舊版 duckd 不持有 BNO055：控制台會自己開 I2C，別人占著就照舊拒絕。"""
    r = Rig(joints_file, config_file, tmp_path, cmds=PRE_A2_CMDS)
    c = _with_users(r, i2c=[(4242, "python other_imu.py")])
    r.run(1.5)
    with pytest.raises(CommandError, match="4242"):
        r.app.command("connect", {})
    assert not c.connected and not r.sensors.is_open()


def test_same_process_listed_once(rig):
    c = _with_users(rig, port=[DUCKD_PROC], i2c=[DUCKD_PROC])
    with pytest.raises(CommandError) as e:
        c.connect()
    assert str(e.value).count("3572250") == 1


# ---- 兩把鎖的順序（2026-12-24 實機：進入調校模式後控制台整個不回應）
class OrderedLock:
    """包住 RLock，記下「拿著履帶的鎖、還沒拿控制台的鎖，就去拿控制台的鎖」：和控制迴圈的順序相反，會互相卡死。"""

    def __init__(self, inner, name, held, bad):
        self.inner, self.name, self.held, self.bad = inner, name, held, bad

    def __enter__(self):
        h = self.held.__dict__.setdefault("names", [])
        if self.name == "controller" and "tracks" in h and "controller" not in h:
            self.bad.append(threading.current_thread().name)
        self.inner.acquire()
        h.append(self.name)
        return self

    def __exit__(self, *exc):
        self.held.names.remove(self.name)
        self.inner.release()


def test_service_mode_always_takes_controller_lock_first(rig):
    """控制迴圈是「控制台 → 履帶」。調校模式的每個動作（含緊急停止）都要照同一個順序。"""
    held, bad = threading.local(), []
    c = rig.app.controller
    c.lock = OrderedLock(c.lock, "controller", held, bad)
    rig.t.local.lock = c.lock  # 只讀履帶狀態的那支共用控制台的鎖
    rig.t.lock = OrderedLock(rig.t.lock, "tracks", held, bad)

    def order(what, fn):
        fn()
        assert not bad, f"{what}：先拿了履帶的鎖才拿控制台的鎖"

    order("進入調校模式", lambda: rig.app.command("connect", {}))
    assert rig.t.service
    order("讀狀態", rig.app.state)
    order("記一筆歷史", rig.app.sample)
    order("緊急停止", lambda: rig.app.command("estop", {}))
    order("解除緊急停止", lambda: rig.app.command("reset_estop", {}))
    order("履帶放鬆", lambda: rig.app.command("drive_torque", {"on": False}))
    order("速度上限", lambda: rig.app.command("drive_speed", {"mps": rig.t.speed_mps}))
    order("結束調校", lambda: rig.app.command("release", {}))
    order("平常讀狀態", rig.app.state)


def test_service_mode_state_does_not_hang_with_loop(rig):
    """真的開兩條執行緒：控制迴圈拿著控制台的鎖等履帶的鎖時，頁面同時讀狀態，兩邊都要能結束。"""
    rig.app.command("connect", {})
    c, real = rig.app.controller, rig.t.local.snapshot
    page_inside, loop_ready = threading.Event(), threading.Event()

    def slow_snapshot():
        page_inside.set()
        loop_ready.wait(1.0)
        return real()

    rig.t.local.snapshot = slow_snapshot

    def loop():
        page_inside.wait(2.0)
        got = c.lock.acquire(timeout=0.3)  # 修好後頁面先拿著控制台的鎖：這裡拿不到、照順序再等
        loop_ready.set()
        if not got:
            c.lock.acquire()
        try:
            rig.t.tick()
        finally:
            c.lock.release()

    page = threading.Thread(target=rig.t.snapshot, daemon=True)
    ctl = threading.Thread(target=loop, daemon=True)
    page.start(), ctl.start()
    page.join(5.0), ctl.join(5.0)
    assert not page.is_alive() and not ctl.is_alive(), "頁面讀狀態和控制迴圈互相卡死"


# ---------------------------------------------------------------- 鴨子燈（duckd light.py，2026-12-27）
def _light(rig):
    rig.run(1.1)  # status 每 1 s 讀一次
    return rig.app.state()["tracks"]["light"]


def test_light_not_enabled_is_said_and_refused(rig):
    li = _light(rig)
    assert not li["ok"] and li["on"] is None and li["reason"] == "這隻鴨子的燈還沒啟用"
    with pytest.raises(CommandError, match="還沒啟用"):
        rig.app.command("light", {"on": True})
    assert rig.app.state()["tracks"]["light"]["last"]["result"] == "refused"


def test_light_shows_readback(rig):
    rig.fake.handle({"cmd": "fake-light", "enabled": True})
    li = _light(rig)
    assert li["ok"] and li["on"] is False and li["mock"] is True
    assert rig.app.command("light", {"on": True})["light"]["result"] == "confirmed"
    assert rig.last("light") == {"cmd": "light", "on": True}
    assert rig.app.state()["tracks"]["light"]["on"] is True  # 用回覆裡的回讀，不用等下一次輪詢
    rig.fake.handle({"cmd": "light", "on": False})  # 別人關的（Nous、duckd-ctl）
    assert _light(rig)["on"] is False
    for bad in (None, 1, "true"):
        with pytest.raises(CommandError):
            rig.app.command("light", {"on": bad})


@pytest.mark.parametrize("fault, cause, result, on", [
    ("open", "light_open_failed", "refused", None),
    ("write", "light_write_failed", "failed", None),
    ("mismatch", "light_readback_mismatch", "failed", False),
])
def test_light_faults(rig, fault, cause, result, on):
    rig.fake.handle({"cmd": "fake-light", "enabled": True, "fault": fault})
    _light(rig)
    with pytest.raises(CommandError):
        rig.app.command("light", {"on": True})
    li = _light(rig)
    assert (li["last"]["cause"], li["last"]["result"], li["on"]) == (cause, result, on)
    assert li["ok"] and li["problem"]  # 還可以再試，duckd 會重新要一次腳位


@pytest.mark.parametrize("reply", [{"ok": True}, {"ok": True, "light": {"on": None, "mock": False}},
                                   {"ok": True, "light": {"on": False, "mock": False}}])
def test_light_without_matching_readback_is_unconfirmed(rig, reply):
    rig.fake.handle({"cmd": "fake-light", "enabled": True})
    _light(rig)
    real = rig.t._request
    rig.t._request = lambda p, req, t: reply if req["cmd"] == "light" else real(p, req, t)
    assert rig.app.command("light", {"on": True})["light"]["result"] == "unconfirmed"
    assert rig.app.state()["tracks"]["light"]["on"] is not True


def test_light_no_reply_is_unknown(rig):
    rig.fake.handle({"cmd": "fake-light", "enabled": True})
    _light(rig)
    rig.t._request = lambda p, req, t: None
    with pytest.raises(CommandError, match="不確定"):
        rig.app.command("light", {"on": True})
    li = rig.app.state()["tracks"]["light"]
    assert li["last"]["result"] == "unknown" and not li["ok"] and li["on"] is None  # 舊的回讀不再算數


def test_light_works_during_estop_and_service(rig):
    """燈不在匯流排上，也不參與安全判斷（duckd light.py）：緊急停止、調校模式都可以開關。"""
    rig.fake.handle({"cmd": "fake-light", "enabled": True})
    _light(rig)
    rig.app.command("estop", {})
    assert rig.app.command("light", {"on": True})["light"]["result"] == "confirmed"
    rig.t.service = True
    assert rig.app.command("light", {"on": False})["light"]["result"] == "confirmed"


def test_light_old_duckd(joints_file, config_file, tmp_path):  # noqa: F811
    r = Rig(joints_file, config_file, tmp_path, cmds=PRE_A2_CMDS)
    li = _light(r)
    assert not li["ok"] and "舊版" in li["reason"]
