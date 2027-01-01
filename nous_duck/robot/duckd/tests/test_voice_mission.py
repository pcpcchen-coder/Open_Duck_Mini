"""用說的出發的 duckd 端（ADR-0032，A 線）：在場檢查、出發前檢查、複誦與空檔、tapgo 子行程、任務心跳、停止句。

全部是 mock：喚醒詞與 duck-voice 的回覆是合成的 UDP 資料，tapgo 是假的（不開子行程），履帶是假的（只記停止），
MockBody。驗證層級：單元測試，沒有 Pi、沒有實機。"""
import json
import queue

import pytest

from conftest import make_harness
from test_wake import wake

from duckd import voice_mission as vm
from duckd.percept import PerceptInput, parse_mission_msg
from duckd.voice_mission import NavConfig


class FakeTracks:
    low_v_stop_v = 7.3  # 設定頁回報用

    def __init__(self):
        self.stops = []
        self.last_stop = None
        self.pi_unmonitored_s = 0.0
        self.last_motion_t = None

    def step(self, now):
        pass

    def __getattr__(self, name):  # core 用到的其他方法：不做事
        return lambda *a, **k: None

    def stop(self, now, why="stop", source="operator"):
        self.stops.append((round(now, 2), why, source))
        self.last_stop = {"source": source, "why": why, "t": round(now, 3)}
        return {"ok": True}


class FakeProc:
    def __init__(self, cmd):
        self.cmd = cmd
        self.lines = queue.Queue()
        self.stdin_closed = False
        self.terminated = False
        self.code = None

    def say(self, **o):
        self.lines.put(json.dumps(o) + "\n")

    def exit(self, code=0):
        self.code = code
        self.lines.put(None)

    def close_stdin(self):
        self.stdin_closed = True

    def terminate(self):
        self.terminated = True

    def poll(self):
        return self.code


class FakeVoice:
    """PresenceRelay＋duck-voice 的替身：記任務心跳，並像 D 線的 duck-voice 一樣每收到 active:true 就回 mission_ack
    （經真的 PerceptInput.feed）。`reply=None` 不回。"""

    def __init__(self):
        self.missions = []
        self.percept = None
        self.reply = {"listening": True, "reason": None, "degraded": None}

    def presence(self, state, now):
        return False

    def mission(self, mid, active, origin, now, force=False):
        self.missions.append((mid, active, origin))
        if active and self.reply is not None and self.percept is not None:
            self.percept.feed(json.dumps({"v": 1, "kind": "mission_ack", "id": mid, **self.reply}).encode())
        return True


class Rig:
    def __init__(self, check=None, dock_installed=False, engage=True):
        self.t = [100.0]
        self.p = PerceptInput(lambda: self.t[0])
        self.voice = FakeVoice()
        self.voice.percept = self.p
        self.h = make_harness(percept=self.p, voice=self.voice, engage=engage)
        self.core = self.h.core
        self.core.read_throttled = lambda: 0
        self.core.tracks = self.tracks = FakeTracks()
        self.checks, self.procs = [], []
        self.check_out = check or {"ok": True, "code": None}

        def fake_check(cmd, env=None):
            self.checks.append(cmd)
            return self.check_out

        def fake_spawn(cmd, env=None):
            pr = FakeProc(cmd)
            self.procs.append(pr)
            return pr

        m = self.core.missions
        m.cfg = NavConfig(python="/nav/python", map_path="/nav/home.duckmap.json", dock_installed=dock_installed)
        m.check, m.spawn, m.starter = fake_check, fake_spawn, (lambda fn: fn())
        self.h.run(1.5)  # 電壓中位數要有讀值

    def feed(self, data):
        self.t[0] = self.h.t
        self.p.feed(data)

    def run(self, s):
        out = self.h.run(s)
        self.t[0] = self.h.t
        return out

    def converse(self):
        """本機喚醒 → Nous 接手（送 presence）。"""
        self.feed(wake())
        self.run(0.1)
        assert self.h.cmd("presence", {"state": "listening"})["status"] == "accepted"
        self.run(0.1)

    def send(self, action, params=None, rid="req_voice_0001"):
        fields = {"type": "command", "request_id": rid, "action": action, "ttl_ms": 3000}
        if params is not None:
            fields["params"] = params
        return self.h.raw(fields)

    def ack(self, rid="req_voice_0001"):
        acks = [m for m in self.h.sent if m["type"] == "ack" and m["request_id"] == rid]
        assert len(acks) <= 1, acks
        return acks[0] if acks else None

    def listen(self, mid, listening=True, degraded=None, reason=None):
        self.feed(json.dumps({"v": 1, "kind": "mission_ack", "id": mid, "listening": listening, "reason": reason,
                              "degraded": degraded}).encode())

    def start_mission(self, place="kitchen", rid="req_voice_0001"):
        """出發到開 tapgo run 為止（含複誦與 3 s 空檔）；回傳 (mission_id, FakeProc)。"""
        self.converse()
        self.send("go_to", {"place": place}, rid=rid)
        self.run(0.1)
        a = self.ack(rid)
        assert a and a["status"] == "accepted", a
        mid = a["mission_id"]
        self.h.cmd("presence", {"state": "speaking"})
        self.run(1.0)
        self.h.cmd("presence", {"state": "listening"})
        self.listen(mid, degraded="self_playback")
        self.run(vm.ANNOUNCE_GAP_S + 0.1)
        assert self.procs, "空檔過後應該開 tapgo run"
        return mid, self.procs[-1]


def test_datagrams_from_duck_voice_parse_and_bad_ones_are_dropped():
    ok = parse_mission_msg(b'{"v":1,"kind":"mission_ack","id":"m_1","listening":true,"reason":null,"degraded":"self_playback"}')
    assert ok == {"kind": "mission_ack", "id": "m_1", "listening": True, "reason": None, "degraded": "self_playback"}
    sp = parse_mission_msg(b'{"v":1,"kind":"stop_phrase","keyword_id":"STOP_YAZI_TING","t_ms":12,"mission_id":"m_1"}')
    assert sp["keyword_id"] == "STOP_YAZI_TING" and sp["t_ms"] == 12
    for bad in (b'{"v":1,"kind":"mission_ack","id":"m_1","listening":"yes"}', b'{"v":2,"kind":"stop_phrase"}',
                b'{"v":1,"kind":"stop_phrase","keyword_id":"X","t_ms":true}', b"not json"):
        assert parse_mission_msg(bad) is None


def test_go_to_without_local_wake_is_rejected_not_present_with_enum_reason():
    r = Rig()
    r.h.cmd("presence", {"state": "listening"})  # Nous 自己開口：不是本機喚醒
    r.send("go_to", {"place": "kitchen"})
    a = r.ack()
    assert a["status"] == "rejected" and a["reason"] == "not_present" and a["detail"] == "not_present"
    assert "data" not in a
    assert not r.checks and not r.procs


def test_local_wake_but_nous_never_sent_presence_is_not_present():
    r = Rig()
    r.feed(wake())
    r.run(0.5)
    r.send("go_to", {"place": "kitchen"})
    assert r.ack()["detail"] == "not_present"


def _talk_minutes(r, minutes: int) -> None:
    for _ in range(minutes):
        r.h.cmd("presence", {"state": "listening"})
        r.run(60.0)


def test_long_conversation_can_still_set_off():
    """「對話超過 10 分鐘要再叫醒一次」2026-12-28 依使用者決定拿掉（ADR-0032 §1.4）。"""
    r = Rig()
    r.converse()
    _talk_minutes(r, 12)
    r.send("go_to", {"place": "kitchen"})
    r.run(0.1)
    assert r.ack()["status"] == "accepted"


def test_long_conversation_that_ended_needs_a_new_wake():
    r = Rig()
    r.converse()
    _talk_minutes(r, 12)
    r.h.cmd("presence", {"state": "idle"})
    r.run(35.0)  # 尾巴 30 s
    r.send("go_to", {"place": "kitchen"})
    assert r.ack()["detail"] == "not_present"


@pytest.mark.parametrize("setup,code,reason", [
    (lambda r: setattr(r.core, "read_throttled", lambda: 0x4), "throttled", "hardware_fault"),
    (lambda r: setattr(r.core, "read_throttled", lambda: None), "throttled", "hardware_fault"),
    (lambda r: setattr(r.core.battery, "filtered_v", 7.6), "low_voltage", "low_battery"),
])
def test_body_check_rejects(setup, code, reason):
    r = Rig()
    r.converse()
    setup(r)
    r.send("go_to", {"place": "kitchen"})
    a = r.ack()
    assert a["status"] == "rejected" and a["detail"] == code and a["reason"] == reason


def test_tapgo_check_failure_code_is_passed_through_and_ack_waits_for_the_check():
    r = Rig(check={"ok": False, "code": "too_far_distance", "message": "…"})
    r.converse()
    out = r.send("go_to", {"place": "garage"})
    assert not [m for m in out if m["type"] == "ack"]  # 檢查還沒收：ack 延後
    r.run(0.05)
    a = r.ack()
    assert a["status"] == "rejected" and a["reason"] == "too_far_distance" and a["detail"] == "too_far_distance"
    assert r.checks[0][-2:] == ["--place", "garage"] and r.checks[0][3] == "check"
    assert r.core.missions.m is None


def test_check_usage_error_and_busy():
    r = Rig(check={"ok": False, "error": {"code": "usage", "message": "…"}})
    r.converse()
    r.send("go_to", {"place": "kitchen"})
    r.run(0.05)
    assert r.ack()["detail"] == "usage" and r.ack()["reason"] == "internal"
    r.check_out = {"ok": False, "code": "busy"}
    r.send("go_to", {"place": "kitchen"}, rid="req_voice_0002")
    r.run(0.05)
    assert r.ack("req_voice_0002")["reason"] == "busy_mission"


def test_accept_announce_then_gap_then_spawn_and_forward_events():
    r = Rig()
    mid, pr = r.start_mission("kitchen")
    ev = r.h.events("mission_progress")
    assert ev[0]["mission_id"] == mid and ev[0]["data"]["phase"] == "announcing" and ev[0]["data"]["place"] == "kitchen"
    assert pr.cmd[3] == "run" and "--place" in pr.cmd and pr.cmd[pr.cmd.index("--mission-id") + 1] == mid
    assert pr.cmd[pr.cmd.index("--origin") + 1] == "voice" and "--no-fail-express" not in pr.cmd
    # duckd 自己送任務心跳（交接前）
    assert (mid, True, "voice") in r.voice.missions
    # 導航接手心跳；轉事件；座標不轉
    assert r.core.missions.nav_heartbeat(r.h.t, mid, "voice", "departing", 1.0, False)["ok"]
    r.listen(mid)
    pr.say(type="accepted", path=[[0, 0], [1, 1]], length_m=1.4)
    pr.say(type="event", event="mission_progress", data={"kind": "go_to", "phase": "departing", "pose": [1, 2, 0]})
    pr.say(type="progress", phase="moving", pose=[1, 2, 0])
    r.run(0.1)
    fwd = r.h.events("mission_progress")[-1]
    assert fwd["data"] == {"kind": "go_to", "phase": "departing"} and fwd["mission_id"] == mid
    assert r.h.last_state() is not None
    pr.say(type="event", event="mission_done", data={"kind": "go_to", "place": "kitchen"})
    pr.say(type="result", ok=True, code=None)
    pr.exit(0)
    r.listen(mid)
    r.run(0.1)
    assert len(r.h.events("mission_done")) == 1  # result 不再補一個
    assert r.core.missions.m is None and r.core.missions.last["ok"]
    st = r.h.cmd("mission_status")
    assert st["status"] == "accepted" and st["data"]["last"]["mission_id"] == mid


def test_announce_timeout_does_not_depart():
    """10 s 內沒播完複誦：不開 tapgo run，以 announce_timeout 結束、放開心跳（整合線 12-21）。"""
    r = Rig()
    r.converse()
    r.send("go_to", {"place": "kitchen"})
    r.run(0.1)
    mid = r.ack()["mission_id"]
    r.run(vm.ANNOUNCE_MAX_S + 4)  # Nous 一直沒播複誦
    assert not r.procs and r.core.missions.m is None
    f = r.h.events("mission_failed")[-1]
    assert f["mission_id"] == mid and f["reason"] == "announce_timeout" and f["data"]["announce_timeout"] is True
    assert (mid, False, "voice") in r.voice.missions and r.core.missions.hb is None
    assert not r.tracks.stops


def test_chatter_already_playing_at_accept_is_not_the_announcement():
    """受理當下正在講的那句（例如「好，我看看」）講完不算複誦：要等受理後新的一段 speaking 開始又結束。"""
    r = Rig()
    r.converse()
    r.h.cmd("presence", {"state": "speaking"})  # 工具回來前先講一句
    r.send("go_to", {"place": "kitchen"})
    r.run(0.1)
    assert r.ack()["status"] == "accepted"
    r.run(1.0)
    r.h.cmd("presence", {"state": "thinking"})  # 閒話講完
    r.run(vm.ANNOUNCE_GAP_S + 1)
    assert not r.procs  # 不能當成複誦播完
    r.h.cmd("presence", {"state": "speaking"})  # 真正的複誦
    r.run(1.5)
    r.h.cmd("presence", {"state": "listening"})
    r.run(vm.ANNOUNCE_GAP_S - 0.5)
    assert not r.procs  # 播完後還要等滿 3 s
    r.run(1.0)
    assert r.procs


def test_running_voice_mission_continues_when_nous_link_drops():
    """Nous 斷線時已經在跑的語音任務照走（停車規則都在本機）；事件存著，重連後補送。"""
    r = Rig()
    mid, pr = r.start_mission()
    r.core.missions.nav_heartbeat(r.h.t, mid, "voice", "moving", 1.0, False)
    r.h.heartbeats = False
    r.core.on_close(r.h.t)
    for _ in range(6):
        r.core.missions.nav_heartbeat(r.h.t, mid, "voice", "moving", 1.0, False)
        r.run(0.5)
    assert not r.core.arbiter.lease_ok
    assert not r.tracks.stops and not pr.stdin_closed and r.core.missions.m["state"] == "running"
    pr.say(type="event", event="mission_done", data={"kind": "go_to", "place": "kitchen"})
    pr.say(type="result", ok=True)
    pr.exit(0)
    r.run(0.1)
    assert r.core.missions.m is None and r.core.missions.last["ok"]
    before = len(r.h.events("mission_done"))
    r.h.heartbeats = True
    r.h.open()  # 重連：斷線期間的事件補送
    assert len(r.h.events("mission_done")) == before + 1
    # 本機停車規則照樣有效：斷線中停止句一樣停車
    r.core.on_close(r.h.t)
    r.feed(json.dumps({"v": 1, "kind": "stop_phrase", "keyword_id": "STOP_YAZI_TING", "t_ms": 77, "mission_id": "x"}).encode())
    r.run(0.1)
    assert r.tracks.stops


def test_mission_result_says_how_long_pi_power_was_not_monitored():
    r = Rig()
    r.converse()
    mid, pr = r.start_mission()
    r.tracks.pi_unmonitored_s = 12.34
    pr.say(type="event", event="mission_done", data={"kind": "go_to", "place": "kitchen"})
    pr.say(type="result", ok=True)
    pr.exit(0)
    r.run(0.1)
    assert r.h.events("mission_done")[-1]["data"]["pi_unmonitored_s"] == 12.3
    assert r.core.missions.last["pi_unmonitored_s"] == 12.3


def test_stop_phrase_during_announce_cancels_without_spawning():
    r = Rig()
    r.converse()
    r.send("go_to", {"place": "kitchen"})
    r.run(0.1)
    mid = r.ack()["mission_id"]
    r.feed(json.dumps({"v": 1, "kind": "stop_phrase", "keyword_id": "STOP_YAZI_TING", "t_ms": 5, "mission_id": mid}).encode())
    r.run(0.1)
    f = r.h.events("mission_failed")[-1]
    assert f["reason"] == "cancelled" and f["data"]["cause"] == "local_voice"
    assert r.tracks.stops and r.tracks.stops[-1][2] == "operator" and r.tracks.last_stop["cause"] == "local_voice"
    r.run(vm.ANNOUNCE_GAP_S + 1)
    assert not r.procs
    assert (mid, False, "voice") in r.voice.missions  # 心跳結束
    vs = r.core.missions.voice_stop
    assert vs["mission_id"] == mid and not vs["stale"]


def test_stop_phrase_while_running_stops_now_then_cancels_and_dedupes():
    r = Rig()
    mid, pr = r.start_mission()
    r.core.missions.nav_heartbeat(r.h.t, mid, "voice", "moving", 1.0, False)
    sp = json.dumps({"v": 1, "kind": "stop_phrase", "keyword_id": "STOP_YAZI_TING", "t_ms": 9, "mission_id": mid}).encode()
    r.feed(sp)
    r.feed(sp)  # 重複的 t_ms 丟掉
    r.listen(mid)
    r.run(0.1)
    assert len(r.tracks.stops) == 1 and r.core.missions.stats["stop_phrase"] == 1
    assert not pr.stdin_closed  # 先給導航自己以 cancelled 結束
    for _ in range(4):
        r.core.missions.nav_heartbeat(r.h.t, mid, "voice", "stopped", 1.0, False)
        r.listen(mid)
        r.run(1.0)
    assert pr.stdin_closed  # 導航沒結束：關 stdin 取消
    pr.say(type="result", ok=False, code="cancelled", cause="local_voice")
    pr.exit(1)
    r.run(0.1)
    f = r.h.events("mission_failed")[-1]
    assert f["reason"] == "cancelled" and f["data"]["cause"] == "local_voice"


def test_stale_stop_phrase_still_stops():
    r = Rig()
    r.feed(json.dumps({"v": 1, "kind": "stop_phrase", "keyword_id": "STOP_YAZI_TING", "t_ms": 1, "mission_id": "old"}).encode())
    r.run(0.1)
    assert r.tracks.stops and r.core.missions.voice_stop["stale"] is True


def test_no_reply_at_all_stops_the_car():
    r = Rig()
    mid, pr = r.start_mission()
    r.voice.reply = None
    for _ in range(3):
        r.core.missions.nav_heartbeat(r.h.t, mid, "voice", "moving", 1.0, False)
        r.run(0.5)
    assert r.tracks.last_stop["cause"] == "voice_not_listening"
    assert r.tracks.last_stop["mission_id"] == mid


def test_voice_not_listening_stops_the_car_within_about_a_second():
    r = Rig()
    mid, pr = r.start_mission()
    r.core.missions.nav_heartbeat(r.h.t, mid, "voice", "moving", 1.0, False)
    r.listen(mid)
    r.run(0.5)
    assert not r.tracks.stops
    r.voice.reply = {"listening": False, "reason": "error", "degraded": None}
    r.run(1.2)
    assert r.tracks.stops and r.tracks.last_stop["cause"] == "voice_not_listening"
    assert r.core.missions.voice_stop["cause"] == "voice_not_listening"
    ds = r.core.missions.listen_view(r.h.t)
    assert ds["id"] == mid and ds["listening"] is False and ds["reason"] == "error"


def test_degraded_self_playback_does_not_stop():
    r = Rig()
    mid, pr = r.start_mission()
    r.voice.reply = {"listening": True, "reason": None, "degraded": "self_playback"}
    for _ in range(10):
        r.core.missions.nav_heartbeat(r.h.t, mid, "voice", "moving", 1.0, False)
        r.run(0.5)
    assert not r.tracks.stops


def test_nav_never_takes_over_heartbeat_cancels_mission_not_started():
    r = Rig()
    mid, pr = r.start_mission()
    for _ in range(int(vm.HANDOVER_S) + 1):
        r.listen(mid)
        r.run(1.0)
    assert r.core.missions.stats["mission_not_started"] == 1 and pr.stdin_closed
    assert (mid, False, "voice") in r.voice.missions
    pr.exit(1)
    r.run(0.1)
    f = r.h.events("mission_failed")[-1]
    assert f["data"]["cause"] == "mission_not_started"


def test_cancel_mission_and_stop_from_nous():
    r = Rig()
    mid, pr = r.start_mission()
    r.core.missions.nav_heartbeat(r.h.t, mid, "voice", "moving", 1.0, False)
    r.listen(mid)
    assert r.h.cmd("cancel_mission", {"mission_id": "other"})["reason"] == "no_mission"
    a = r.h.cmd("cancel_mission")
    assert a["status"] == "accepted" and pr.stdin_closed and r.tracks.stops[-1][2] == "operator"
    r.run(vm.TERM_AFTER_S + 0.2)
    assert pr.terminated  # 2 s 沒結束送 SIGTERM
    pr.exit(1)
    r.run(0.1)
    assert r.h.events("mission_failed")[-1]["data"]["cause"] == "cancel_mission"
    # stop：進行中的任務也取消
    r.converse()
    mid2, pr2 = r.start_mission(rid="req_voice_0002")
    r.listen(mid2)
    r.h.cmd("stop")
    assert pr2.stdin_closed


def test_conversation_ending_before_departure_cancels():
    r = Rig()
    r.converse()
    r.send("go_to", {"place": "kitchen"})
    r.run(0.1)
    r.core._local_conv = None  # 對話結束（§3.2 的定義；這裡直接設）
    r.run(0.1)
    f = r.h.events("mission_failed")[-1]
    assert f["data"]["cause"] == "conversation_ended" and not r.procs


def test_return_home_without_dock_is_rejected_and_with_dock_passes_flag():
    r = Rig()
    r.converse()
    r.send("return_home")
    a = r.ack()
    assert a["status"] == "rejected" and a["reason"] == "dock_not_installed" and not r.checks
    r2 = Rig(dock_installed=True)
    r2.converse()
    r2.send("return_home")
    r2.run(0.1)
    assert r2.checks[-1][-2:] == ["--return-home", "--dock-installed"]


def test_without_nav_config_go_to_is_unsupported_and_capability_honest():
    h = make_harness()
    a = h.cmd("go_to", {"place": "kitchen"})
    assert a["status"] == "rejected" and a["reason"] == "unsupported" and a["detail"] == "navigation_off"
    assert h.core.capabilities()["navigation"]["status"] == "unsupported"
    r = Rig()
    assert r.core.capabilities()["navigation"]["status"] == "degraded"


def test_heartbeat_handover_by_id_and_console_missions():
    r = Rig()
    m = r.core.missions
    assert m.nav_heartbeat(r.h.t, "c_1", "console", "moving", 5.0, False)["ttl_s"] == 1.0  # 上限 1 s
    r.run(0.1)
    assert ("c_1", True, "console") in r.voice.missions
    m.nav_heartbeat(r.h.t, "c_2", "console", "moving", 1.0, False)
    assert ("c_1", False, "console") in r.voice.missions  # 不同 id：舊的先結束
    r.run(1.2)  # 過期
    assert ("c_2", False, "console") in r.voice.missions and m.hb is None
    assert not r.tracks.stops  # 控制台任務不受「沒在聽就停車」影響
    assert m.nav_heartbeat(r.h.t, "", "console", None, 1.0, False)["ok"] is False


def test_localctl_mission_and_drive_status_fields():
    from duckd import localctl

    class T(FakeTracks):
        def snapshot(self, now):
            return {"state": "idle", "last_stop": self.last_stop}

    r = Rig()
    r.core.tracks = T()
    out = localctl.handle(r.core, None, {"cmd": "mission", "id": "c_9", "origin": "console", "phase": "moving"}, now=r.h.t)
    assert out["ok"]
    r.listen("c_9")
    r.run(0.05)
    ds = localctl.handle(r.core, None, {"cmd": "drive-status"}, now=r.h.t)
    assert ds["mission_listen"]["id"] == "c_9" and ds["mission_listen"]["listening"] is True
    rel = localctl.handle(r.core, None, {"cmd": "mission", "id": "c_9", "release": True}, now=r.h.t)
    assert rel["released"] and r.core.missions.hb is None


def test_stop_while_the_check_is_still_running_rejects_instead_of_accepting():
    r = Rig()
    pending = []
    r.core.missions.starter = pending.append  # 檢查還沒跑完
    r.converse()
    r.send("go_to", {"place": "kitchen"})
    assert r.h.cmd("stop")["status"] == "accepted"
    pending[0]()
    r.run(0.1)
    a = r.ack()
    assert a["status"] == "rejected" and a["reason"] == "cancelled" and a["detail"] == "cancelled" and not r.procs


def test_duplicate_request_while_checking_gets_exactly_one_ack():
    r = Rig()
    pending = []
    r.core.missions.starter = pending.append
    r.converse()
    r.send("go_to", {"place": "kitchen"})
    r.send("go_to", {"place": "kitchen"})  # 同一個 request_id 重送
    pending[0]()
    r.run(0.1)
    assert r.ack()["status"] == "accepted" and len(pending) == 1


def test_announcing_goes_out_in_the_same_tick_as_the_ack():
    """Nous 的工具讀到 ack＋同一個 mission_id 的 announcing 才回傳（整合線 12-21，b 案）：兩則要一起送。"""
    r = Rig()
    r.converse()
    r.send("go_to", {"place": "kitchen"})
    out = r.h.tick()
    kinds = [(m["type"], m.get("event")) for m in out if m["type"] in ("ack", "event")]
    assert kinds[:2] == [("ack", None), ("event", "mission_progress")]
    assert out[[m["type"] for m in out].index("event")]["mission_id"] == r.ack()["mission_id"]


def test_bad_output_from_nav_does_not_break_the_control_loop():
    r = Rig()
    mid, pr = r.start_mission()
    r.core.missions.nav_heartbeat(r.h.t, mid, "voice", "Moving Fast", 1.0, False)  # phase 不合 name：state 不帶
    r.run(0.1)
    assert "phase" not in r.core._mission_state() and r.core._mission_state()["mission_id"] == mid
    pr.say(type="event", event="mission_failed", reason="Bad Reason!", data={"kind": "go_to"})
    pr.exit(1)
    r.run(0.1)
    f = r.h.events("mission_failed")[-1]
    assert f["reason"] == "nav_bad_output" and r.core.missions.m is None


def test_real_subprocess_reader_and_check_with_a_tiny_fake_tapgo(tmp_path):
    """真的開子行程（一支假的 tapgo：python -c），確認 stdout 逐行讀、stdin 關掉子行程會結束、check 讀最後一行 JSON。"""
    import sys
    import time

    src = ("import json,sys\n"
           "print(json.dumps({'type':'accepted'}), flush=True)\n"
           "sys.stdin.read()\n"
           "print(json.dumps({'type':'result','ok':False,'code':'cancelled'}), flush=True)\n")
    pr = vm.default_spawn([sys.executable, "-c", src])
    first = pr.lines.get(timeout=10)
    assert json.loads(first)["type"] == "accepted"
    pr.close_stdin()
    last = pr.lines.get(timeout=10)
    assert json.loads(last)["code"] == "cancelled"
    assert pr.lines.get(timeout=10) is None
    for _ in range(100):
        if pr.poll() is not None:
            break
        time.sleep(0.05)
    assert pr.poll() == 0
    out = vm.default_check([sys.executable, "-c", "print('noise'); print('{\"ok\": false, \"code\": \"no_path\"}')"])
    assert vm.check_code(out) == "no_path"
    assert vm.check_code(vm.default_check([sys.executable, "-c", "print('not json')"])) == "check_failed"


def test_contract_with_d_line_duck_voice_mission_listen():
    """對照 D 線真的 duck-voice 程式（robot/audio/duck_audio/stop_phrase.py，#314）：duckd 送的心跳它收得下，
    它回的 mission_ack 與 stop_phrase duckd 解得出來。只對格式，不跑麥克風或引擎。"""
    import sys
    from pathlib import Path

    audio = Path(__file__).resolve().parents[2] / "audio"
    if not (audio / "duck_audio" / "stop_phrase.py").exists():
        pytest.skip("repo 裡沒有 robot/audio")
    sys.path.insert(0, str(audio))
    try:
        from duck_audio.stop_phrase import ListenInputs, MissionListen
    finally:
        sys.path.remove(str(audio))
    from duckd.voice_out import PresenceRelay

    class Sock:
        def __init__(self):
            self.sent = []

        def setblocking(self, flag):
            pass

        def sendto(self, data, addr):
            self.sent.append(json.loads(data))

    sock = Sock()
    relay = PresenceRelay(sock=sock)
    relay.mission("m_0001_000001", True, "voice", 10.0)
    relay.mission("m_0001_000001", True, "voice", 10.2)  # 0.5 s 內不重送
    relay.mission("m_0001_000001", True, "voice", 10.5)
    assert len(sock.sent) == 2
    ml = MissionListen()
    assert ml.on_heartbeat(sock.sent[-1], 10.5) is True
    ack = ml.ack(ListenInputs(enabled=True, engine_error=None, mic_state="ok", fed_at=10.5, self_playback=True), 10.6)
    got = parse_mission_msg(json.dumps(ack).encode())
    assert got == {"kind": "mission_ack", "id": "m_0001_000001", "listening": True, "reason": None,
                   "degraded": "self_playback"}
    sp = parse_mission_msg(json.dumps(ml.stop_event("STOP_YAZI_TING", 11.0)).encode())
    assert sp["mission_id"] == "m_0001_000001" and sp["keyword_id"] == "STOP_YAZI_TING"
    relay.mission("m_0001_000001", False, "voice", 11.1, force=True)
    ml.on_heartbeat(sock.sent[-1], 11.1)
    assert not ml.active(11.2)
    # duckd 開 run 前至少等複誦後的空檔（3 s），比 D 線的 starting 寬限（2 s）長：不會一開 run 就因 starting 停車
    from duck_audio import stop_phrase
    assert vm.ANNOUNCE_GAP_S > stop_phrase.STARTING_GRACE_S
