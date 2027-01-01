"""用說的短距離移動（duck-link `move`，ADR-0034）的 duckd 端，加上相對轉頭與 `ack.cause`。

履帶是真的 TrackDrive 接模擬匯流排（MockBus 輪模式，mock）＋假陀螺儀（mock）；duck-voice 是假的（mock）；身體是 MockBody。
**不代表真的走了多遠、轉了多少**，沒有 Pi、沒有實機。
"""
import json
import math

import pytest
from conftest import make_harness
from test_tracks import DRIVE_IDS, steps_written
from test_tracks_heading import rig as track_rig
from test_tracks_low_voltage import feed_voltages
from test_voice_mission import FakeVoice
from test_wake import wake

from duckd.limits import Limits
from duckd.percept import PerceptInput
from duckd.voice_mission import NavConfig
from servo_console.body_profile import LEGLESS_TORQUE_LOCKED_IDS, load_body_profile

RID = "req_move_00001"


class Rig:
    def __init__(self, tmp_path):
        self.t = [100.0]
        self.p = PerceptInput(lambda: self.t[0])
        self.voice = FakeVoice()
        self.voice.percept = self.p
        self.h = make_harness(percept=self.p, voice=self.voice)
        self.core = self.h.core
        self.core.read_throttled = lambda: 0
        self.tracks, self.bus, self.gyro = track_rig(tmp_path)
        self.core.tracks = self.tracks
        self.run(1.5)  # 電壓有讀值、陀螺儀零偏估好

    def run(self, s):
        for _ in range(round(s / 0.02)):
            self.t[0] = self.h.t
            self.h.run(0.02)

    def converse(self):
        self.t[0] = self.h.t
        self.p.feed(wake())
        self.run(0.1)
        assert self.h.cmd("presence", {"state": "listening"})["status"] == "accepted"
        self.run(0.1)
        return self

    def send(self, params, rid=RID, ttl_ms=3000):
        self.h.raw({"type": "command", "request_id": rid, "action": "move", "ttl_ms": ttl_ms, "params": params})

    def ack(self, rid=RID):
        acks = [m for m in self.h.sent if m["type"] == "ack" and m["request_id"] == rid]
        assert len(acks) <= 1, acks
        return acks[0] if acks else None

    def done(self, rid=RID):
        ev = [e for e in self.h.events("walk_done") if e["request_id"] == rid]
        assert len(ev) <= 1, ev
        return ev[0] if ev else None

    def go(self, params, rid=RID):
        self.send(params, rid)
        self.run(0.2)
        assert self.ack(rid)["status"] == "accepted", self.ack(rid)

    def stop_phrase(self):
        self.t[0] = self.h.t
        mid = self.core.missions.hb["id"] if self.core.missions.hb else None
        self.p.feed(json.dumps({"v": 1, "kind": "stop_phrase", "keyword_id": "STOP", "t_ms": int(self.h.t * 1000),
                                "mission_id": mid}).encode())


@pytest.fixture
def r(tmp_path):
    return Rig(tmp_path)


# ------------------------------------------------------------ 做得到的
@pytest.mark.parametrize("dist", [0.10, 0.50, -0.20])
def test_straight_move_reaches_the_distance_and_reports_what_was_measured(r, dist):
    r.converse().go({"distance_m": dist})
    assert r.ack()["applied"] == {"distance_m": dist, "speed_mps": 0.06} and "clamped" not in r.ack()
    assert "mission_id" not in r.ack()
    assert r.done() is None
    r.run(abs(dist) / 0.06 + 4)  # 模擬匯流排的時間步比控制週期粗，比標稱速度慢一點
    e = r.done()
    d = e["data"]
    assert d["kind"] == "move" and d["result"] == "done" and "reason" not in e
    assert d["requested"] == {"distance_m": dist}
    assert d["actual"]["distance_m"] == pytest.approx(dist, abs=0.01)
    assert abs(d["actual"]["turn_deg"]) < 2
    assert r.tracks.state == "off" and not any(r.bus.torque[i] for i in DRIVE_IDS)
    assert r.core.drive_moves.m is None and r.core.missions.hb is None
    assert r.voice.missions[-1][1] is False  # 告訴 duck-voice 不用再聽停止句


@pytest.mark.parametrize("deg", [90, -90, 180, -15])
def test_turn_left_is_positive_and_right_is_negative_from_the_ducks_own_side(r, deg):
    """使用者 2026-12-24「鴨子自己的右邊」：左轉＝正＝逆時針＝右履帶往前。"""
    r.converse().go({"turn_deg": deg})
    r.run(0.4)
    left, right = r.tracks.drive.left, r.tracks.drive.right
    assert (right > 0 > left) if deg > 0 else (left > 0 > right)
    r.run(abs(deg) / 15 + 3)
    d = r.done()["data"]
    assert d["result"] == "done" and d["requested"] == {"turn_deg": deg}
    assert d["actual"]["turn_deg"] == pytest.approx(deg, abs=3)
    assert abs(d["actual"]["distance_m"]) < 0.02


def test_straight_move_steers_back_to_the_starting_heading(r):
    r.converse().go({"distance_m": 0.5})
    r.run(0.5)
    r.gyro.yaw += math.radians(5)  # 被撞歪：左偏 5°
    r.run(0.1)
    assert r.tracks._cmd[1] < 0  # 往右修
    r.run(10)
    assert abs(r.done()["data"]["actual"]["turn_deg"]) < 2


def test_speed_is_capped_at_the_slow_speed_and_says_so(r):
    r.converse().go({"distance_m": 0.1, "speed_mps": 0.12})
    assert r.ack()["applied"]["speed_mps"] == 0.06 and r.ack()["clamped"] is True


# ------------------------------------------------------------ 直行速度可以設（使用者 2026-12-27）
@pytest.mark.parametrize("speed", [0.03, 0.06, 0.09, 0.11])
@pytest.mark.parametrize("dist", [0.05, 0.5, -0.2])
def test_straight_move_uses_the_set_speed_and_still_stops_at_the_distance(r, speed, dist):
    r.core.drive_moves.set_speed(speed)
    r.converse().go({"distance_m": dist})
    assert r.ack()["applied"]["speed_mps"] == speed and "clamped" not in r.ack()
    top = 0.0
    for _ in range(round((abs(dist) / speed * 1.6 + 4) / 0.02)):
        r.run(0.02)
        top = max(top, abs(r.tracks.drive.left), abs(r.tracks.drive.right))
    d = r.done()["data"]
    assert d["result"] == "done" and d["actual"]["distance_m"] == pytest.approx(dist, abs=0.005)
    assert top == pytest.approx(speed, abs=0.004)


@pytest.mark.parametrize("asked, used", [(0.5, 0.11), (0.12, 0.11), (0.001, 0.03), (0, 0.03), (-1, 0.03)])
def test_set_speed_is_clamped_to_the_hard_limits_in_duckd(r, asked, used):
    r.core.drive_moves.set_speed(asked)
    assert r.core.drive_moves.speed_mps == used


@pytest.mark.parametrize("bad", [None, "0.09", True, float("nan"), float("inf")])
def test_unusable_speed_keeps_the_current_one(r, bad):
    r.core.drive_moves.set_speed(bad)
    assert r.core.drive_moves.speed_mps == 0.06


KEY = "motion.voice_speed_cm_s"


@pytest.mark.parametrize("value, cm, mps", [
    (3, 3, 0.03), (6, 6, 0.06), (7, 7, 0.07), (11, 11, 0.11),
    (12, 11, 0.11), (100, 11, 0.11), (0, 3, 0.03), (-5, 3, 0.03),
    (8.0, 8, 0.08), (7.6, 8, 0.08), (7.4, 7, 0.07),
    (None, 6, 0.06), ("9", 6, 0.06), (True, 6, 0.06), (float("nan"), 6, 0.06), (float("inf"), 6, 0.06), ([9], 6, 0.06),
])
def test_settings_page_speed_is_whole_centimetres_and_reports_what_is_used(r, value, cm, mps):
    r.core.apply_settings({KEY: 9})  # 先換掉預設，才看得出不能用的值有沒有回到 6
    applied = r.core.apply_settings({KEY: value})
    assert applied[KEY] == cm and type(applied[KEY]) is int
    assert r.core.drive_moves.speed_mps == mps
    assert r.core._hello()["move_limits"]["speed_mps"] == mps


def test_without_the_setting_the_speed_is_six_centimetres(r):
    assert r.core.settings_applied()[KEY] == 6
    r.core.apply_settings({KEY: 9})
    assert r.core.apply_settings({})[KEY] == 6


@pytest.mark.parametrize("kind", ["drive_servo", "pi_under_voltage"])
def test_low_voltage_at_the_top_speed_is_reported_as_low_voltage(r, kind):
    """電量低時高速比較容易欠壓停車：結果要寫真正的原因，不能只寫失敗。"""
    r.core.apply_settings({KEY: 11})
    r.converse().go({"distance_m": 0.5})
    r.run(1)
    if kind == "drive_servo":
        feed_voltages(r.bus, [7.2] * 8)
    else:
        r.core.read_throttled = lambda: 0x1
    r.run(3)
    e = r.done()
    assert (e["data"]["result"], e["reason"], e["data"]["cause"]) == ("failed", "low_voltage", kind)
    assert 0 < e["data"]["actual"]["distance_m"] < 0.5 and r.tracks.state == "off"


def test_speed_change_applies_to_the_next_move_only(r):
    r.converse().go({"distance_m": 0.3})
    r.core.drive_moves.set_speed(0.11)
    r.run(0.5)
    assert abs(r.tracks.drive.left) == pytest.approx(0.06, abs=0.002)
    r.run(8)
    r.go({"distance_m": 0.1}, "req_move_00002")
    assert r.ack("req_move_00002")["applied"]["speed_mps"] == 0.11


def test_nous_can_ask_for_slower_but_not_faster_than_the_set_speed(r):
    r.core.drive_moves.set_speed(0.09)
    r.converse().go({"distance_m": 0.05, "speed_mps": 0.05})
    assert r.ack()["applied"]["speed_mps"] == 0.05 and "clamped" not in r.ack()
    r.run(4)
    r.go({"distance_m": 0.05, "speed_mps": 0.11}, "req_move_00002")
    assert r.ack("req_move_00002")["applied"]["speed_mps"] == 0.09 and r.ack("req_move_00002")["clamped"] is True


def test_set_speed_does_not_change_turning(r):
    r.core.drive_moves.set_speed(0.03)
    r.converse().go({"turn_deg": 90})
    r.run(0.5)
    assert r.tracks.core.turn.snapshot()["max_rate"] == 0.5


def test_stop_phrase_at_the_top_speed_stops_within_two_centimetres(r):
    """從 duckd 收到停止句算起（mock 匯流排）；從開口到辨識出來要多久不在這裡。"""
    r.core.drive_moves.set_speed(0.11)
    r.converse().go({"distance_m": 0.5})
    r.run(1.5)
    before = r.core.drive_moves._dist()
    r.stop_phrase()
    r.run(3)
    assert r.done()["data"]["result"] == "stopped" and r.tracks.state == "off"
    assert 0 < r.core.drive_moves._dist() - before < 0.02


def test_hello_is_sent_again_with_the_new_speed(r):
    r.run(1.2)
    n = len([m for m in r.h.sent if m["type"] == "hello"])
    r.core.drive_moves.set_speed(0.09)
    r.run(1.2)
    hellos = [m for m in r.h.sent if m["type"] == "hello"]
    assert len(hellos) == n + 1 and hellos[-1]["move_limits"]["speed_mps"] == 0.09


def test_locked_hip_servos_never_get_a_goal_speed_or_torque(r):
    r.bus.speed_writes.clear()
    r.converse().go({"distance_m": 0.1})
    r.run(3)
    r.send({"turn_deg": -90}, "req_move_00002")
    r.run(8)
    assert r.done("req_move_00002")["data"]["result"] == "done"
    assert r.bus.speed_writes and all(set(w) <= set(DRIVE_IDS) for w in r.bus.speed_writes)
    assert not any(r.bus.torque[i] for i in LEGLESS_TORQUE_LOCKED_IDS)


# ------------------------------------------------------------ 拒絕
@pytest.mark.parametrize("params", [{"distance_m": 0.51}, {"distance_m": -0.21}, {"turn_deg": 181}, {"turn_deg": -200}])
def test_beyond_the_limit_is_refused_not_clamped(r, params):
    r.converse().send(params)
    a = r.ack()
    assert a["status"] == "rejected" and a["reason"] == "out_of_range" and "limit" in a["detail"]
    r.run(0.5)
    assert r.tracks.state == "off" and r.done() is None


def test_needs_a_conversation_started_by_the_ducks_own_wake_word(r):
    r.h.cmd("presence", {"state": "listening"})  # Nous 自己開口
    r.send({"distance_m": 0.1})
    assert r.ack()["reason"] == "not_present" and r.ack()["cause"] == "not_present"


def test_long_conversation_can_still_move(r):
    """和語音出發同一個在場檢查：沒有「喚醒後 10 分鐘內」的上限（2026-12-28 拿掉，ADR-0032 §1.4）。"""
    r.converse()
    r.core._local_conv["started_at"] -= 3600
    r.send({"distance_m": 0.1})
    r.run(0.5)
    assert r.ack()["status"] == "accepted"


@pytest.mark.parametrize("setup,reason,cause", [
    (lambda r: setattr(r.core, "read_throttled", lambda: 0x1), "hardware_fault", "throttled"),
    (lambda r: setattr(r.core.battery, "filtered_v", 7.19), "low_battery", "low_voltage"),
    (lambda r: r.core.arbiter.estop("test", r.h.t), "estop_latched", None),
    (lambda r: setattr(r.core.arbiter, "fallen", True), "fallen", None),
])
def test_body_checks_refuse(r, setup, reason, cause, caplog):
    r.converse()
    setup(r)
    with caplog.at_level("INFO", logger="duckd.voice_move"):
        r.send({"distance_m": 0.1})
    assert f"move 拒絕：{reason}（{cause or '—'}）" in caplog.text  # 實機 12-25：沒寫原因，事後查不到是哪一關
    assert r.ack()["reason"] == reason and r.ack().get("cause") == cause


def move_state(r):
    """最新一則送給 Nous 的 state.move（每秒至少一則；harness 會照 schema 檢查送出的訊息）。"""
    r.run(1.1)
    return [m for m in r.h.sent if m["type"] == "state"][-1]["move"]


def test_state_says_ready_before_any_move_even_without_a_conversation(r):
    assert move_state(r) == {"ready": True}  # 在場、忙碌要看當次指令，不算進來
    r.converse().go({"distance_m": 0.1})
    r.run(4)
    assert r.done()["data"]["result"] == "done" and move_state(r) == {"ready": True}


@pytest.mark.parametrize("setup", [
    lambda r: setattr(r.core, "read_throttled", lambda: 0x1),
    lambda r: setattr(r.core, "read_throttled", lambda: None),
    lambda r: r.core.features.update(voice_move=False),
    lambda r: r.core.arbiter.estop("test", r.h.t),
    lambda r: setattr(r.core.arbiter, "fallen", True),
    lambda r: setattr(r.tracks, "tilt_source", lambda: None),
    lambda r: setattr(r.tracks, "tilt_source", lambda: (40.0, r.h.t)),
    lambda r: setattr(r.tracks, "_low_v_hold_until", r.h.t + 10),
    lambda r: setattr(r.gyro, "dead", True),
], ids=["throttled", "throttled_unknown", "disabled", "estop", "fallen", "tilt_unknown", "tilt", "low_v_hold", "imu"])
def test_state_reason_is_the_code_the_refusal_gives(r, setup):
    """事先說的原因要和真的拒絕時同一個代碼；`ready` 不影響判斷，指令照樣走原本的檢查。"""
    r.converse()
    setup(r)
    got = move_state(r)
    r.send({"distance_m": 0.1})
    r.run(0.3)
    a = r.ack()
    assert a["status"] == "rejected" and got["ready"] is False
    precise = a["detail"] if a.get("cause") == "not_started" else a.get("cause") or a["reason"]
    assert got["reason"] == precise


def test_state_ready_comes_back_after_the_sensor_recovers(r):
    r.gyro.dead = True
    assert move_state(r) == {"ready": False, "reason": "imu_unavailable"}
    r.gyro.dead = False
    r.run(1.5)
    assert move_state(r) == {"ready": True}


def test_state_reports_move_not_available_without_tracks():
    h = make_harness()
    h.run(1.1)
    assert [m for m in h.sent if m["type"] == "state"][-1]["move"] == {"ready": False, "reason": "move_not_available"}


def test_refused_while_a_navigation_mission_is_running(r):
    r.converse()
    assert r.core.missions.nav_heartbeat(r.h.t, "nav_1", "console", "moving", 1.0, False)["ok"]
    r.send({"distance_m": 0.1})
    assert r.ack()["reason"] == "busy_mission"


def test_refused_while_someone_drives_from_the_console(r):
    r.converse()
    assert r.tracks.start(r.h.t)["ok"] and r.tracks.command(0.05, 0, 0, 1.0, r.h.t)["ok"]
    r.send({"distance_m": 0.1})
    assert r.ack()["reason"] == "controller_active"
    assert r.tracks._cmd is not None  # 沒有停到人的操作


@pytest.mark.parametrize("reply", [None, {"listening": False, "reason": "mic_off", "degraded": None}])
def test_does_not_move_unless_the_stop_phrase_is_being_listened_for(r, reply):
    r.converse()
    r.voice.reply = reply
    r.send({"distance_m": 0.1})
    r.run(0.5)
    assert r.ack() is None and r.tracks.state == "off"
    r.run(0.7)
    assert r.ack()["reason"] == "voice_not_listening"
    assert r.tracks.state == "off" and r.done() is None and r.core.missions.hb is None


def test_track_drive_that_cannot_start_is_a_rejection_not_an_accept(r):
    r.converse()
    r.gyro.dead = True  # IMU 讀不到：移動一律參考 BNO055
    r.run(0.5)
    r.send({"distance_m": 0.1})
    r.run(0.2)
    a = r.ack()
    assert a["reason"] == "hardware_fault" and a["cause"] == "not_started" and a["detail"] == "imu_unavailable"
    assert r.done() is None


def test_without_tracks_or_voice_relay_it_is_unsupported_and_not_announced():
    h = make_harness()
    assert "move_limits" not in h.core._hello()
    a = h.cmd("move", {"distance_m": 0.1})
    assert a["reason"] == "unsupported" and a["cause"] == "move_not_available"


def test_hello_announces_the_limits(r):
    r.run(1.2)
    hello = [m for m in r.h.sent if m["type"] == "hello"][-1]
    assert hello["move_limits"] == {"forward_m": 0.5, "backward_m": 0.2, "turn_deg": 180.0, "speed_mps": 0.06}
    assert hello["look_relative"] is True


# ------------------------------------------------------------ 每次的上限（設定頁，使用者 2027-01-01）
CAPS = ("motion.voice_forward_limit_cm", "motion.voice_backward_limit_cm", "motion.voice_turn_limit_deg")


def test_limits_follow_the_settings_and_hello_is_sent_again(r):
    r.run(1.2)
    n = len([m for m in r.h.sent if m["type"] == "hello"])
    out = r.core.apply_settings(dict(zip(CAPS, (100, 40, 270))))
    assert [out[k] for k in CAPS] == [100, 40, 270]
    r.run(1.2)
    hellos = [m for m in r.h.sent if m["type"] == "hello"]
    assert len(hellos) == n + 1
    assert hellos[-1]["move_limits"] == {"forward_m": 1.0, "backward_m": 0.4, "turn_deg": 270.0, "speed_mps": 0.06}


@pytest.mark.parametrize("ok,over,name", [({"distance_m": 1.0}, {"distance_m": 1.01}, "forward_m limit is 1"),
                                          ({"distance_m": -0.4}, {"distance_m": -0.41}, "backward_m limit is 0.4"),
                                          ({"turn_deg": -270}, {"turn_deg": -271}, "turn_deg limit is 270")])
def test_requests_up_to_the_set_limit_run_and_beyond_it_are_refused_not_shortened(r, ok, over, name):
    r.core.apply_settings(dict(zip(CAPS, (100, 40, 270))))
    r.converse().send(over)
    r.run(0.5)
    assert r.ack()["reason"] == "out_of_range" and name in r.ack()["detail"] and r.tracks.state == "off"
    r.go(ok, "req_move_00002")
    assert r.ack("req_move_00002")["status"] == "accepted"


def test_lower_limits_refuse_what_used_to_be_allowed(r):
    r.core.apply_settings(dict(zip(CAPS, (10, 10, 45))))
    r.converse()
    for i, p in enumerate(({"distance_m": 0.11}, {"distance_m": -0.11}, {"turn_deg": 46})):
        r.send(p, f"req_move_0001{i}")
        assert r.ack(f"req_move_0001{i}")["reason"] == "out_of_range"


def test_bad_or_missing_limits_use_the_defaults_and_the_range_is_enforced(r):
    for bad in ({}, dict.fromkeys(CAPS), dict.fromkeys(CAPS, "x"), dict.fromkeys(CAPS, float("nan")), dict.fromkeys(CAPS, True)):
        r.core.drive_moves.set_limits(dict.fromkeys(CAPS, 60))
        r.core.drive_moves.set_limits(bad)
        assert list(r.core.drive_moves.limits_applied().values()) == [50, 20, 180]
    r.core.drive_moves.set_limits(dict.fromkeys(CAPS, 9999))
    assert list(r.core.drive_moves.limits_applied().values()) == [180, 100, 360]
    r.core.drive_moves.set_limits(dict.fromkeys(CAPS, 0))
    assert list(r.core.drive_moves.limits_applied().values()) == [10, 10, 45]


def test_lowering_the_limit_does_not_stop_the_move_that_is_running(r):
    r.converse().go({"distance_m": 0.3})
    r.run(1)
    r.core.apply_settings(dict(zip(CAPS, (10, 10, 45))))
    r.run(7)
    assert r.done()["data"]["result"] == "done" and r.done()["data"]["actual"]["distance_m"] == pytest.approx(0.3, abs=0.02)


@pytest.mark.parametrize("params,max_s", [({"distance_m": 1.8}, 40), ({"turn_deg": 360}, 40)])
def test_the_largest_moves_finish_before_nous_stops_waiting(r, params, max_s):
    """Nous 最多等 50 秒（B 線 2027-01-01）。預設速度、模擬匯流排；打滑或低電壓時實際會更久。"""
    r.core.apply_settings(dict(zip(CAPS, (180, 100, 360))))
    r.converse().go(params)
    r.run(max_s)
    assert r.done()["data"]["result"] == "done" and r.done()["data"]["duration_s"] < max_s


# ------------------------------------------------------------ 開關（features.voice_move，預設開）
def test_is_on_by_default_in_duckd_and_the_settings_page(r):
    """使用者 2026-12-24 決定預設開。"""
    from duck_settings import schema

    assert r.core.features["voice_move"] is True and schema.BY_KEY["features.voice_move"].default is True
    assert r.core._hello()["move_limits"]["forward_m"] == 0.5


def test_switched_off_refuses_and_says_so(r):
    r.core.apply_settings({"features.voice_move": False})
    r.converse()
    assert "move_limits" not in r.core._hello()
    r.send({"distance_m": 0.1})
    a = r.ack()
    assert (a["status"], a["reason"], a["cause"]) == ("rejected", "unsupported", "move_disabled")
    r.run(0.5)
    assert r.tracks.state == "off"


def test_switching_resends_hello(r):
    r.run(1.2)
    for on in (False, True):
        n = len([m for m in r.h.sent if m["type"] == "hello"])
        r.core.apply_settings({"features.voice_move": on})
        r.run(1.2)
        hellos = [m for m in r.h.sent if m["type"] == "hello"]
        assert len(hellos) == n + 1 and ("move_limits" in hellos[-1]) is on


@pytest.mark.parametrize("params", [{"distance_m": 0.5}, {"turn_deg": 180}])
def test_switching_off_while_moving_stops(r, params):
    r.converse().go(params)
    r.run(0.5)
    r.core.apply_settings({"features.voice_move": False})
    r.run(0.5)
    assert r.done()["data"]["result"] == "stopped" and r.done()["reason"] == "operator"
    assert r.tracks.state == "off" and not any(r.bus.torque[i] for i in DRIVE_IDS)


def test_switching_off_before_it_starts_rejects_and_never_moves(r):
    r.converse()
    r.voice.reply = None
    r.send({"distance_m": 0.1})
    r.run(0.3)
    r.core.apply_settings({"features.voice_move": False})
    r.run(0.1)
    assert r.ack()["cause"] == "move_disabled" and r.ack()["reason"] == "unsupported"
    r.run(1.0)
    assert r.tracks.state == "off" and r.done() is None


def test_switching_off_also_rejects_the_queued_replacement(r):
    r.converse().go({"distance_m": 0.5})
    r.send({"turn_deg": 45}, "req_move_00002")
    r.core.apply_settings({"features.voice_move": False})
    r.run(1.0)
    assert r.ack("req_move_00002")["cause"] == "move_disabled"
    assert r.done()["data"]["result"] == "stopped" and r.tracks.state == "off"


def test_settings_page_is_told_when_the_switch_has_no_effect(r):
    assert "features.voice_move" not in r.core.settings_inactive()
    h = make_harness()
    h.core.apply_settings({"features.voice_move": True})
    assert "--tracks" in h.core.settings_inactive()["features.voice_move"]


# ------------------------------------------------------------ 停
def test_stop_phrase_stops_the_move_and_allows_another_right_after(r):
    r.converse().go({"distance_m": 0.5})
    r.run(1.0)
    r.stop_phrase()
    r.run(0.5)
    e = r.done()
    assert e["reason"] == "local_voice" and e["data"]["result"] == "stopped"
    assert 0.03 < e["data"]["actual"]["distance_m"] < 0.12
    assert r.tracks.state == "off"
    r.go({"distance_m": -0.05}, "req_move_00002")  # 「停」之後馬上「退後一點」


def test_nous_stop_stops_the_move(r):
    r.converse().go({"turn_deg": 180})
    r.run(1.0)
    assert r.h.cmd("stop")["status"] == "accepted"
    r.run(0.5)
    assert r.done()["reason"] == "stop" and r.tracks.state == "off"


def test_stops_when_the_stop_phrase_is_no_longer_listened_for(r):
    r.converse().go({"distance_m": 0.5})
    r.voice.reply = None
    r.run(1.6)
    assert r.done()["reason"] == "voice_not_listening" and r.tracks.state == "off"


@pytest.mark.parametrize("params", [{"distance_m": 0.5}, {"turn_deg": 180}])
def test_console_joystick_takes_over_and_keeps_driving(r, params):
    r.converse().go(params)
    r.run(0.5)
    for _ in range(10):
        assert r.tracks.command(-0.05, 0, 0, 0.5, r.h.t, source="operator")["ok"]
        r.run(0.1)
    assert r.done()["reason"] == "operator" and r.done()["data"]["result"] == "stopped"
    assert r.tracks.state == "ready" and r.tracks.drive.left < 0  # 人的指令還在開
    r.stop_phrase()  # 這時說停：照樣停得下來
    r.run(0.5)
    assert r.tracks.state == "off"


def test_console_stop_button(r):
    r.converse().go({"distance_m": 0.5})
    r.run(0.5)
    r.tracks.stop(r.h.t, "local drive-stop（operator）")
    r.run(0.5)
    assert r.done()["reason"] == "operator"


def test_newer_move_replaces_the_running_one(r):
    r.converse().go({"distance_m": 0.5})
    r.run(1.0)
    r.send({"turn_deg": 45}, "req_move_00002")
    r.run(6)
    assert r.done()["reason"] == "superseded" and r.done()["data"]["result"] == "stopped"
    assert r.done("req_move_00002")["data"]["result"] == "done"


def test_a_refused_newer_move_leaves_the_running_one_alone(r):
    r.converse().go({"distance_m": 0.1})
    r.send({"distance_m": 2.0}, "req_move_00002")
    r.run(3)
    assert r.ack("req_move_00002")["reason"] == "out_of_range"
    assert r.done()["data"]["result"] == "done"


@pytest.mark.parametrize("setup,reason", [
    (lambda r: r.core.local_estop("test", r.h.t), "estop"),
    (lambda r: setattr(r.gyro, "dead", True), "imu_lost"),
    (lambda r: setattr(r.core.arbiter, "fallen", True), "fell"),
    (lambda r: setattr(r.tracks, "low_v_stop_v", 99.0), "low_voltage"),
])
@pytest.mark.parametrize("params", [{"distance_m": 0.5}, {"turn_deg": 180}])
def test_failures_stop_and_report_the_real_reason(r, params, setup, reason):
    r.converse().go(params)
    r.run(0.4)
    setup(r)
    r.run(1.5)
    e = r.done()
    assert e["data"]["result"] == "failed" and e["reason"] == reason
    assert r.tracks.state == "off" and not any(r.bus.torque[i] for i in DRIVE_IDS)


def test_wheels_that_do_not_turn_time_out(r):
    r.converse().go({"distance_m": 0.1})
    r.core.drive_moves._dist = lambda: 0.0
    r.run(0.1 / 0.06 * 1.5 + 4)
    assert r.done()["reason"] == "timeout" and r.tracks.state == "off"


def test_link_loss_does_not_stop_it_and_the_result_is_sent_later(r):
    r.converse().go({"distance_m": 0.1})
    r.h.heartbeats = False
    r.run(3.5)
    assert r.done()["data"]["result"] == "done"


def test_voice_go_to_accepted_during_a_move_stops_the_move(r):
    ms = r.core.missions
    ms.cfg = NavConfig(python="/nav/python", map_path="/nav/home.duckmap.json")
    ms.check, ms.starter = (lambda cmd, env=None: {"ok": True}), (lambda fn: fn())
    r.converse().go({"distance_m": 0.5})
    r.h.raw({"type": "command", "request_id": "req_goto_00001", "action": "go_to", "ttl_ms": 5000, "params": {"place": "kitchen"}})
    r.run(0.6)
    assert r.done()["reason"] == "superseded" and r.tracks.state == "off"


def test_status_shows_the_move(r):
    r.converse().go({"distance_m": 0.1})
    assert r.core.drive_moves.view(r.h.t)["active"]["distance_m"] == 0.1


# ------------------------------------------------------------ 相對轉頭、ack.cause
def test_relative_look_adds_to_the_current_target_and_acks_absolute():
    h = make_harness(limits=Limits())
    h.cmd("presence", {"state": "thinking"})
    a = h.cmd("look", {"head_yaw": -0.2, "duration_s": 0.5})
    assert a["applied"]["head_yaw"] == pytest.approx(-0.2)
    h.run(1.0)
    b = h.cmd("look", {"head_yaw": -0.26, "duration_s": 0.5, "relative": True})  # 再往右一點
    assert b["applied"]["head_yaw"] == pytest.approx(-0.46) and "relative" not in b["applied"]
    h.run(1.0)
    c = h.cmd("look", {"head_yaw": -1.0, "relative": True})
    assert c["clamped"] is True and c["applied"]["head_yaw"] == pytest.approx(math.radians(-45), abs=1e-4)


def test_look_rejections_say_the_real_cause():
    h = make_harness(engage=False)
    a = h.cmd("look", {"head_yaw": 0.1})
    assert (a["reason"], a["cause"]) == ("unsupported", "head_not_engaged")
    h.core.apply_settings({"features.head_auto_engage": True})
    h.cmd("presence", {"state": "listening"})
    assert h.cmd("look", {"head_yaw": 0.1})["cause"] == "head_engaging"
    h.run(0.1)
    assert h.cmd("look", {"head_yaw": 0.1})["status"] == "accepted"
    h.core.begin_release(h.t, relax=True, why="test")
    assert h.cmd("look", {"head_yaw": 0.1})["cause"] == "head_releasing"


@pytest.mark.rest_guard
def test_rest_period_cause():
    h = make_harness()
    a = h.cmd("look", {"head_yaw": 0.1})
    assert (a["reason"], a["cause"]) == ("unsupported", "rest_period")


def test_legless_walk_gives_the_legless_reason(r):
    r.core.body_profile = load_body_profile(override="legless")
    a = r.h.cmd("walk", {"vx": 0.05, "duration_s": 1.0})
    assert a["reason"] == "unsupported" and "move" in a["detail"] and a["cause"] == "legless"


# ------------------------------------------------------------ 出發電壓（使用者 2026-12-25：7.2 V，只改短距離移動）
def test_move_starts_down_to_7_2_v_but_navigation_still_needs_7_8(r):
    r.converse()
    r.core.battery.filtered_v = 7.2
    now = r.h.t
    assert r.core.drive_moves._refuse({"distance_m": 0.1}, now) is None
    assert r.core.missions._body_code(now) == "low_voltage"  # 用說的出發、委託單的門檻不變
    r.core.battery.filtered_v = 7.19
    d = r.core.drive_moves._refuse({"distance_m": 0.1}, now)
    assert (d.accepted, d.reason, d.cause) == (False, "low_battery", "low_voltage")
