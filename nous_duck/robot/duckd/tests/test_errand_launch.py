"""委託單的出發流程（ADR-0035 §3.4.1、§5、§8）：準備、去程、叫人、回程或留在原地。

全部是 mock：tapgo 是假的（多數是假物件，兩個測試開真的子行程跑假的 tapgo），叫人的程式是假的，履帶是假的（只記停止），
MockBody，合成的地點與驗證紀錄。驗證層級：單元測試，沒有 Pi、沒有實機。"""
import json
import math
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_errands import PARAMS, PLACES, T0
from test_voice_mission import FakeProc
from test_voice_mission import Rig as VoiceRig

from duckd import __main__ as main_mod
from duckd import errand_launch as el
from duckd import voice_mission as vm
from duckd.errand_gate import BLOCKING, SMOOTH_RUNS_NEEDED, Gate, digest
from duckd.errand_launch import ErrandLauncher, LaunchConfig, leg_info, tapgo_args
from duckd.errand_service import CoreProbes, ErrandService
from duckd.errands import Book, ErrandError, Store, write_atomic
from duckd.voice_mission import NavConfig

NAV = dict(python="/nav/python", map_path="/nav/home.duckmap.json", front_camera=True)


class Proc(FakeProc):
    """假 tapgo：關 stdin 就退出（`stubborn` 不肯）。"""

    def __init__(self, cmd, stubborn=False):
        super().__init__(cmd)
        self.stubborn, self.killed = stubborn, False

    def close_stdin(self):
        super().close_stdin()
        if not self.stubborn and self.code is None:
            self.exit(1)

    def kill(self):
        self.killed = True
        self.exit(-9)


class FakeCaller:
    """假的叫人程式（mock）：由測試決定叫了幾次、有沒有人回答。"""

    def __init__(self):
        self.why, self.requests, self.stops, self.nous = None, [], [], []
        self.st = {"phase": "calling", "calls": 0}

    def ready(self):
        return self.why

    def start(self, request):
        self.requests.append(request)

    def poll(self, nous_connected):
        self.nous.append(nous_connected)
        return self.st

    def stop(self, cause):
        self.stops.append(cause)

    def step(self, now):
        pass

    def end(self, result, calls=1):
        self.st = {"phase": "ended", "calls": calls, "result": result}


class Rig(VoiceRig):
    def __init__(self, tmp_path, return_home=False, caller=True, engage=False, period="awake", **cfg):
        super().__init__(engage=engage)
        self.core.awake.period = lambda now: (period, "test")
        self.core.features["head_auto_engage"] = True
        self.core.features["awake_head_up"] = False  # 頭只由委託單抬
        self.tracks.state, self.tracks.fault, self.tracks.core = "off", [], SimpleNamespace(limits=None)
        self.stubborn = False

        def spawn(cmd, env=None):
            self.procs.append(Proc(cmd, self.stubborn))
            return self.procs[-1]

        self.core.missions.spawn = spawn
        self.core.missions.cfg = None  # 沒開 --voice-go-to 也能用
        self.fail_writes, self.ms, self.live = False, T0, {}
        self.dir = tmp_path / "errands"
        self.store = Store(self.dir, writer=self.writer)
        gate = Gate(self.store, self.dir, {n: (lambda n=n: PARAMS[n]) for n in BLOCKING},
                    {n: (lambda n=n: self.live.get(n)) for n in BLOCKING}, lambda: "route1")
        self.gate = gate
        probes = CoreProbes(self.core)
        probes.clock_synced, probes.places = (lambda: True), (lambda: list(PLACES))
        self.caller = caller(self.core) if callable(caller) else FakeCaller() if caller else None
        nav = NavConfig(**NAV, dock_installed=return_home)
        self.launcher = ErrandLauncher(self.core, LaunchConfig(nav, return_home=return_home, **cfg), self.caller, clock=lambda: self.h.t)
        self.svc = ErrandService(Book(self.store), gate, probes, self.launcher, wall_ms=lambda: self.ms, clock=lambda: self.h.t)
        probes.present = lambda: self.core.missions._presence_code(self.h.t) is None
        recs = {n: {"passed": True, "confirmed_at_ms": T0 - 1, "test_version": v,
                    "fingerprint": {k: digest(x) for k, x in PARAMS[n].items()}} for n, v in BLOCKING.items()}
        self.dir.mkdir(exist_ok=True)
        (self.dir / "verifications.json").write_text(json.dumps({"format": 1, "records": recs}))
        for i in range(SMOOTH_RUNS_NEEDED):
            gate.record_run(f"r{i}", "room_a", True, True, T0, "route1")
            gate.set_verdict(f"r{i}", True)
        assert self.svc.handle("errand-switch", {"enabled": True})["ok"]

    def writer(self, path, doc):
        if self.fail_writes:
            raise OSError(28, "No space left")
        write_atomic(path, doc)

    def go(self, seconds):
        """控制迴圈照 20 ms 跑，委託單每 0.5 s 一圈（和真的一樣是分開的節奏）。"""
        for _ in range(round(seconds / 0.5)):
            self.run(0.5)
            self.ms += 500
            self.svc.step()

    def book_now(self):
        e = self.svc.book.create("room_a", self.ms + 1, "settings_page", self.ms, PLACES)
        return e["id"]

    def until_proc(self, n=1, seconds=20):
        for _ in range(seconds * 2):
            if len(self.procs) >= n:
                break
            self.go(0.5)

    def depart(self):
        """到點 → 開去程的 tapgo run。"""
        eid = self.book_now()
        self.until_proc()
        assert self.errand(eid)["state"] == "running", (self.errand(eid), self.launcher.r)
        assert len(self.procs) == 1
        return eid

    def beat(self, leg="go"):
        eid = self.launcher.r["id"]
        return self.core.missions.nav_heartbeat(self.h.t, f"{eid}_{leg}", "voice", "going", 1.0, False)

    def result(self, leg, result, ok=False, call="none", **kw):
        info = {"leg": leg, "code": result, "call": call, "door": kw.pop("door", None), "near": kw.pop("near", None)}
        self.beat(leg)
        self.procs[-1].say(type="result", ok=ok, errand=info, **kw)
        self.procs[-1].exit(0 if ok else 1)

    def arrive(self):
        eid = self.depart()
        self.result("go", "arrived", ok=True, call="inside", near="room_a")
        self.go(1)
        return eid

    def errand(self, eid):
        return self.svc.book.get(eid)

    def end(self, eid):
        e = self.errand(eid)
        assert e["state"] == "ended", (e, self.launcher.r)
        assert self.core.missions.m is None and self.core.missions.hb is None and self.launcher.r is None
        return e["result"], e.get("reason"), e.get("outcome") or {}


@pytest.fixture
def make(tmp_path):
    return lambda **kw: Rig(tmp_path, **kw)


# ------------------------------------------------------------------ 出發前
def test_prepares_silently_then_waits_three_seconds(make):
    r = make(engage=False)
    eid = r.book_now()
    r.go(0.5)
    assert r.errand(eid)["state"] == "preparing" and r.core.engaged and not r.procs
    t = None
    for _ in range(60):
        r.go(0.5)
        if t is None and r.launcher.r["head_at"] is not None:
            t = r.launcher.r["head_at"]
        if r.procs:
            break
    assert r.procs and r.h.t - t >= el.HEAD_WAIT_S
    assert r.h.events("mission_progress") == [] and r.h.events("mission_started") == []
    assert r.errand(eid)["used"] is True
    cmd = r.procs[0].cmd
    assert cmd[cmd.index("--place") + 1] == "room_a" and "--errand" in cmd and "--front-camera" in cmd
    assert cmd[cmd.index("--mission-id") + 1] == f"{eid}_go"
    assert "--errand" in r.checks[0] and "--origin" not in r.checks[0]


def test_stop_phrase_must_be_listening_before_departure(make):
    r = make()
    r.voice.reply = {"listening": False, "reason": "mic", "degraded": None}
    eid = r.book_now()
    r.go(el.PREPARE_MAX_S + 5)
    assert not r.procs and r.end(eid)[:2] == ("failed", "voice_not_listening")


@pytest.mark.parametrize("setup,reason", [
    (lambda r: r.check_out.update(ok=False, code="too_far_uncertain"), "too_far_uncertain"),
    (lambda r: setattr(r.core, "read_throttled", lambda: 0x1), "low_voltage"),
    (lambda r: setattr(r.core, "read_throttled", lambda: None), "throttled"),
    (lambda r: r.core.features.update(head_auto_engage=False), "auto_engage_off"),
])
def test_failed_checks_never_drive(make, setup, reason):
    r = make()
    setup(r)
    eid = r.book_now()
    r.go(el.PREPARE_MAX_S + 5)
    assert not r.procs and r.end(eid)[:2] == ("failed", reason) and r.errand(eid)["used"] is False


@pytest.mark.parametrize("setup", [
    lambda r: setattr(r.tracks, "state", "ready"),
    lambda r: setattr(r.tracks, "owner_view", lambda now: {"source": "operator"}),
    lambda r: setattr(r.core.missions, "m", {"state": "other", "id": "m_1", "kind": "go_to"}),
])
def test_console_and_other_missions_go_first(make, setup):
    r = make()
    setup(r)
    eid = r.book_now()
    r.svc.step()
    r.ms += 10
    r.svc.step()
    assert r.errand(eid)["state"] == "active" and r.svc._waiting[eid] == "busy"


def test_no_caller_or_no_camera_never_departs(make):
    r = make(caller=False)
    eid = r.book_now()
    r.go(1)
    assert r.end(eid)[:2] == ("failed", "call_not_available") and not r.core.engaged  # 頭也沒抬
    assert not r.checks and not r.procs and r.errand(eid)["used"] is False
    assert r.svc.handle("errand-list", {})["departure_available"] is False


def test_caller_not_ready_never_departs(make):
    r = make()
    r.caller.why = "local_voice_missing"
    eid = r.book_now()
    r.go(1)
    assert r.end(eid)[:2] == ("failed", "local_voice_missing") and not r.procs


def test_used_flag_write_failure_means_no_departure(make):
    r = make()
    eid = r.book_now()
    r.go(1)
    r.fail_writes = True
    for _ in range(40):
        r.run(0.5)
        r.ms += 500
        try:
            r.svc.step()
        except ErrandError as exc:
            assert exc.code == "store_write_failed"
    assert not r.procs and r.launcher.r is None and r.core.missions.m is None
    r.fail_writes = False
    r.go(1)
    assert r.end(eid)[:2] == ("failed", "store_write_failed")


def test_write_failure_after_the_run_is_retried_with_outcome(make):
    r = make()
    eid = r.arrive()
    r.caller.end("answered")
    r.run(0.5)
    r.fail_writes = True
    with pytest.raises(ErrandError):
        r.svc.step()
    r.fail_writes = False
    r.go(1)
    result, _, out = r.end(eid)
    assert result == "completed" and out["answer"] == "answered" and len(r.procs) == 1


def test_conditions_lost_between_ready_and_departure_do_not_drive(make):
    r = make()
    r.book_now()
    r.svc.step()
    r.ms += 10
    r.svc.step()
    for _ in range(1000):
        r.run(0.02)
        if r.launcher.r["ready"]:
            break
    assert r.launcher.r["ready"]
    r.core.battery.filtered_v = 7.0
    r.launcher.depart({"id": r.launcher.r["id"]})
    assert not r.procs and r.launcher.r is None


def test_caller_lost_during_preparation_does_not_drive(make):
    r = make()
    eid = r.book_now()
    r.go(1)
    r.caller.why = "local_voice_missing"
    r.go(15)
    assert r.end(eid)[:2] == ("failed", "local_voice_missing") and not r.procs


# ------------------------------------------------------------------ 去程與叫人
def test_round_trip(make):
    r = make(return_home=True)
    eid = r.arrive()
    assert r.caller.requests == [{"errand_id": eid, "place": "room_a", "where": "inside", "times": 3, "interval_s": 30.0}]
    r.caller.end("answered", calls=2)
    r.go(6)
    assert len(r.procs) == 2, r.launcher.r
    back = r.procs[1].cmd
    assert "--return-home" in back and "--dock-installed" in back and "--place" not in back and back[back.index("--mission-id") + 1] == f"{eid}_return"
    r.result("return", "docked", ok=True)
    r.go(1)
    assert r.end(eid) == ("completed", None, {"go": "arrived", "near": "room_a", "call": "inside", "calls": 2, "answer": "answered",
                                             "returned": "docked"})
    assert r.svc.handle("errand-list", {})["returns_to_dock"] is True
    run = r.store.doc["runs"][-1]
    assert run["completed"] and run["docked"] is True and run["attended"] is False


@pytest.mark.parametrize("code", ["door_closed", "room_unreachable"])
def test_closed_door_calls_at_the_door(make, code):
    r = make()
    eid = r.depart()
    r.result("go", code, call="at_door", door="d_a", near="hall", reason=code)
    r.go(1)
    assert r.caller.requests[0]["where"] == "at_door"
    r.caller.end("no_answer", calls=3)
    r.go(1)
    assert r.end(eid) == ("completed", None, {"go": code, "door": "d_a", "near": "hall", "call": "at_door", "calls": 3,
                                             "answer": "no_answer", "returned": "stayed", "return_reason": "return_off"})


@pytest.mark.parametrize("code,kw,reason", [
    ("not_reached", {"reason": "blocked", "cause": "front_obstacle"}, "front_obstacle"),
    ("not_reached", {"reason": "blocked"}, "blocked"),
    ("not_started", {"code": "too_far_uncertain"}, "too_far_uncertain"),
    ("stopped", {"reason": "cancelled", "cause": "operator_preempted"}, "operator_preempted"),
    ("not_reached", {"reason": "Bad Reason!"}, "not_reached"),
])
def test_not_reaching_the_room_stays_and_does_not_call(make, code, kw, reason):
    r = make(return_home=True)
    eid = r.depart()
    r.result("go", code, near="hall", **kw)
    r.go(3)
    result, why, out = r.end(eid)
    assert (result, why) == ("failed", reason) and out == {"go": code, "near": "hall"}
    assert not r.caller.requests and len(r.procs) == 1


@pytest.mark.parametrize("info", [
    None, "x", {"leg": "return", "code": "docked"}, {"leg": "go", "code": "arrived", "call": "none"},
    {"leg": "go", "code": "arrived", "call": "at_door"}, {"leg": "go", "code": ["arrived"], "call": "inside"},
    {"leg": "go", "code": "new_code", "call": "inside"}, {"leg": "go", "code": "not_reached", "call": "none"}])
def test_contradicting_result_is_not_trusted(info):
    assert leg_info({"ok": True, "errand": info}, "go") is None


def test_old_navigation_without_errand_result_fails(make):
    r = make()
    eid = r.depart()
    r.beat()
    r.procs[0].say(type="result", ok=True)
    r.go(1)
    assert r.end(eid)[:2] == ("failed", "nav_bad_output") and not r.caller.requests


def test_nous_disconnect_keeps_going_and_tells_the_caller(make):
    """使用者 2026-12-24：出發後斷線照走。叫人的程式要知道斷線了（只能播不含名字的那句）。"""
    r = make()
    eid = r.depart()
    r.h.heartbeats = False
    r.core.on_close(r.h.t)
    for _ in range(10):
        r.beat()
        r.go(0.5)
    assert r.errand(eid)["state"] == "running" and not r.procs[0].stdin_closed
    r.result("go", "arrived", ok=True, call="inside")
    r.go(1)
    assert r.caller.nous and not any(r.caller.nous)
    r.caller.end("no_answer", 3)
    r.go(1)
    assert r.end(eid)[0] == "completed"


def test_not_played_is_a_failure_and_stays(make):
    r = make(return_home=True)
    eid = r.arrive()
    r.caller.end("not_played", 0)
    r.go(3)
    result, why, out = r.end(eid)
    assert (result, why) == ("failed", "call_not_played") and "returned" not in out and len(r.procs) == 1


@pytest.mark.parametrize("bad", [None, {}, {"phase": "ended", "result": "woke_up"}])
def test_broken_caller_is_not_reported_as_called(make, bad):
    r = make()
    eid = r.arrive()
    r.caller.st = bad
    r.go(1)
    assert r.end(eid)[:2] == ("failed", "call_not_played")


def test_caller_that_never_ends_is_stopped(make):
    r = make()
    eid = r.arrive()
    r.go(175)
    assert r.launcher.r is not None  # 3 ×（30＋20）＋30
    r.go(10)
    assert r.end(eid)[:2] == ("failed", "call_timeout") and r.caller.stops[0] == "call_timeout"


# ------------------------------------------------------------------ 回程
def test_return_blocked_by_check_stays_in_the_room(make):
    """C 線：照現在的出發前檢查，多數回程會被擋下。這是主要情況。"""
    r = make(return_home=True)
    eid = r.arrive()
    r.check_out = {"ok": False, "code": "too_far_uncertain"}
    r.caller.end("answered")
    r.go(6)
    result, why, out = r.end(eid)
    assert (result, why, out["returned"], out["return_reason"]) == ("completed", None, "stayed", "too_far_uncertain")
    assert len(r.procs) == 1 and r.svc.handle("errand-list", {})["returns_to_dock"] is False
    assert r.store.doc["runs"][-1]["docked"] is False


def test_low_battery_after_calling_stays(make):
    r = make(return_home=True)
    eid = r.arrive()
    r.caller.end("answered")
    r.core.missions._body_code = lambda now, *a: "low_voltage"
    r.go(el.PREPARE_MAX_S + 5)
    result, _, out = r.end(eid)
    assert result == "completed" and out["return_reason"] == "low_voltage" and len(r.procs) == 1


@pytest.mark.parametrize("code,kw,returned,why", [
    ("not_started", {"code": "pose_unknown"}, "stayed", "pose_unknown"),
    ("return_failed", {"reason": "blocked"}, "return_failed", "blocked"),
    ("dock_unconfirmed", {"reason": "dock_failed"}, "dock_unconfirmed", "dock_failed"),
])
def test_return_that_does_not_dock_is_not_docked(make, code, kw, returned, why):
    r = make(return_home=True)
    eid = r.arrive()
    r.caller.end("answered")
    r.go(6)
    r.result("return", code, **kw)
    r.go(3)
    result, _, out = r.end(eid)
    assert result == "completed" and (out["returned"], out["return_reason"]) == (returned, why)
    assert len(r.procs) == 2 and r.svc.handle("errand-list", {})["returns_to_dock"] is False


def test_latest_return_decides_returns_to_dock(make):
    r = make(return_home=True)
    r.gate.record_run("x1", "room_a", True, False, T0, "route1", True)
    assert r.svc._list({})["returns_to_dock"] is True
    r.gate.record_run("x2", "room_a", True, False, T0, "route1")  # 這趟沒有要回座：不影響
    r.gate.record_run("x3", "room_a", True, False, T0, "other", False)  # 別的路線
    assert r.svc._list({})["returns_to_dock"] is True
    r.gate.record_run("x4", "room_b", True, False, T0, "route1", False)
    assert r.svc._list({})["returns_to_dock"] is False
    r.gate.record_run("x5", "room_a", True, False, T0, "route1", True)
    r.launcher.cfg.return_home = False
    assert r.svc._list({})["returns_to_dock"] is False


# ------------------------------------------------------------------ 停下
def stop_phrase(r):
    hb = r.core.missions.hb
    r.feed(json.dumps({"v": 1, "kind": "stop_phrase", "keyword_id": "STOP_YAZI_TING", "t_ms": int(r.h.t * 1000),
                       "mission_id": hb and hb["id"]}).encode())


def test_stop_phrase_while_driving(make):
    r = make(return_home=True)
    eid = r.depart()
    stop_phrase(r)
    r.run(0.1)
    assert r.tracks.stops
    r.result("go", "stopped", reason="cancelled", cause="local_voice")
    r.go(3)
    assert r.end(eid)[:2] == ("failed", "local_voice") and not r.caller.requests and len(r.procs) == 1


def test_stop_phrase_while_calling_stops_the_voice_and_does_not_return(make):
    r = make(return_home=True)
    eid = r.arrive()
    assert r.core.missions.hb["phase"] == "calling"  # duck-voice 靠任務心跳知道要聽停止句
    stop_phrase(r)
    r.go(6)
    assert r.end(eid)[:2] == ("failed", "local_voice") and r.caller.stops and len(r.procs) == 1


def test_stop_phrase_while_preparing(make):
    r = make()
    eid = r.book_now()
    r.go(1)
    stop_phrase(r)
    r.go(5)
    assert r.end(eid)[:2] == ("failed", "local_voice") and not r.procs


SAFETY = {
    "tilt": lambda r: setattr(r.tracks, "last_stop", {"t": round(r.h.t, 3), "cause": "tilt"}),
    "tilt_unknown": lambda r: setattr(r.tracks, "last_stop", {"t": round(r.h.t, 3), "cause": "tilt_unknown"}),
    "low_voltage": lambda r: setattr(r.core, "read_throttled", lambda: 0x1),
    "estop": lambda r: r.core.local_estop("test", r.h.t),
}


@pytest.mark.parametrize("why", list(SAFETY))
@pytest.mark.parametrize("leg", ["go", "return"])
def test_safety_stop_ends_tapgo_and_fails(make, why, leg):
    r = make(return_home=True)
    eid = r.depart() if leg == "go" else r.arrive()
    if leg == "return":
        r.caller.end("answered")
        r.go(6)
        assert len(r.procs) == 2
    r.beat(leg)
    SAFETY[why](r)
    r.go(3)
    assert r.procs[-1].stdin_closed and r.tracks.stops
    result, reason, out = r.end(eid)
    assert reason == why and result == ("voided" if why.startswith("tilt") else "failed")
    assert out.get("returned") == (None if leg == "go" else "return_failed")
    assert r.svc.gate.enabled is not why.startswith("tilt")
    r.go(5)
    assert len(r.procs) == (1 if leg == "go" else 2)  # 不重試
    assert r.store.doc["runs"][-1]["completed"] is False


@pytest.mark.parametrize("why,setup", [
    ("tilt", lambda r: setattr(r.tracks, "tilt_problem", lambda now, s: ("tilt", "x"))),
    ("low_voltage", lambda r: setattr(r.core, "read_throttled", lambda: 0x1)),
    ("low_voltage", lambda r: setattr(r.tracks, "_low_v_held", lambda now, s: {"ok": False})),
    ("estop", lambda r: r.core.local_estop("test", r.h.t)),
])
def test_safety_while_calling(make, why, setup):
    r = make(return_home=True)
    eid = r.arrive()
    setup(r)
    r.go(3)
    assert r.end(eid)[1] == why and r.caller.stops and len(r.procs) == 1


def test_one_bad_tilt_reading_while_calling_is_not_a_trip(make):
    r = make()
    r.arrive()
    r.tracks.tilt_problem = lambda now, s: ("tilt_unknown", "x")
    r.run(0.5)
    r.tracks.tilt_problem = lambda now, s: None
    r.go(3)
    assert r.launcher.r["stage"] == "calling"


def test_stop_phrase_not_heard_while_driving_stops(make):
    r = make()
    eid = r.depart()
    r.beat()
    r.voice.reply = {"listening": False, "reason": "mic", "degraded": None}
    for _ in range(12):
        if not r.launcher.r:
            break
        r.beat()
        r.go(0.5)
    assert r.end(eid)[:2] == ("failed", "voice_not_listening") and r.procs[0].stdin_closed


def test_tapgo_crash(make):
    r = make(return_home=True)
    eid = r.depart()
    r.beat()
    r.procs[0].exit(1)
    r.go(3)
    assert r.end(eid)[:2] == ("failed", "nav_exited") and not r.caller.requests and len(r.procs) == 1


def test_tapgo_crash_on_the_way_back(make):
    r = make(return_home=True)
    eid = r.arrive()
    r.caller.end("answered")
    r.go(6)
    r.beat("return")
    r.procs[1].exit(1)
    r.go(3)
    result, why, out = r.end(eid)
    assert (result, why, out["returned"]) == ("failed", "nav_exited", "return_failed")


def test_tapgo_that_never_takes_over_or_goes_silent(make):
    r = make()
    eid = r.depart()
    r.go(vm.HANDOVER_S + 2)
    assert r.end(eid)[:2] == ("failed", "mission_not_started")


def test_silent_navigation_is_stopped(make):
    r = make()
    eid = r.depart()
    r.beat()
    # duck-voice 還在聽（這個測試只看導航沒回應）
    r.core.missions._listen_guard = lambda now: None
    r.go(el.NAV_SILENT_S + 3)
    assert r.end(eid)[:2] == ("failed", "nav_silent") and r.procs[0].stdin_closed


def test_tapgo_that_refuses_to_exit_is_killed(make):
    r = make()
    r.stubborn = True
    eid = r.depart()
    r.beat()
    r.svc.handle("errand-cancel", {"id": eid})
    r.go(8)
    p = r.procs[0]
    assert p.stdin_closed and p.terminated and p.killed
    assert r.end(eid)[:2] == ("cancelled", "cancelled")


def test_lingering_tapgo_is_reaped_before_returning(make):
    """去程有結果了但行程沒退出：先收掉，回程才開（任務鎖與鏡頭的埠都還在它手上）。"""
    r = make(return_home=True)
    r.stubborn = True
    r.depart()
    r.beat()
    r.procs[0].say(type="result", ok=True, errand={"leg": "go", "code": "arrived", "call": "inside"})
    r.go(0.5)
    r.caller.end("answered")
    r.go(1)
    assert len(r.procs) == 1 and r.procs[0].stdin_closed
    for _ in range(18):
        r.go(0.5)
        assert len(r.procs) == 1 or r.procs[0].killed
    assert r.procs[0].killed and len(r.procs) == 2


@pytest.mark.parametrize("stage", ["prepare", "driving", "calling"])
def test_cancel_and_switch_off(make, stage):
    r = make(return_home=True)
    if stage == "prepare":
        eid = r.book_now()
        r.go(1)
        r.svc.handle("errand-cancel", {"id": eid})
    else:
        eid = r.depart() if stage == "driving" else r.arrive()
        assert r.svc.handle("errand-switch", {"enabled": False})["ok"]
    r.go(3)
    assert r.end(eid)[0] == "cancelled" and len(r.procs) == (0 if stage == "prepare" else 1)


@pytest.mark.parametrize("action", ["stop", "cancel_mission"])
def test_nous_stop_commands_stop_the_errand(make, action):
    r = make()
    eid = r.depart()
    r.beat()
    assert r.h.cmd(action, {} if action == "cancel_mission" else None)["status"] == "accepted"
    r.go(2)
    assert r.end(eid)[0] == "failed" and r.procs[0].stdin_closed


# ------------------------------------------------------------------ 一次一趟、在場檢查
def test_other_moves_are_busy_during_an_errand(make):
    r = make()
    eid = r.arrive()
    r.core.missions.cfg = NavConfig(**NAV)
    r.converse()
    r.send("go_to", {"place": "room_b"})
    assert r.ack()["reason"] == "busy_mission"
    with pytest.raises(ErrandError) as x:
        r.svc.start_now("room_b")
    assert x.value.code == "busy"
    assert r.errand(eid)["state"] == "running" and len(r.procs) == 1


def test_go_to_still_needs_presence_with_the_switch_on(make):
    r = make()
    r.book_now()
    r.core.missions.cfg = NavConfig(**NAV)
    r.h.cmd("presence", {"state": "listening"})  # Nous 自己開口：不是本機喚醒
    r.send("go_to", {"place": "room_a"})
    assert r.ack()["reason"] == "not_present"


# ------------------------------------------------------------------ 「現在去叫」（有人在場）
def attended(r):
    r.svc.handle("errand-switch", {"enabled": False})  # 階段一：總開關關著
    r.converse()
    return r.svc.start_now("room_a")["id"]


def say(r, seconds=1.0):
    r.h.cmd("presence", {"state": "speaking"})
    r.go(seconds)
    r.h.cmd("presence", {"state": "listening"})


def test_go_now_waits_for_the_spoken_confirmation_and_counts_as_attended(make):
    r = make(engage=True)
    eid = attended(r)
    r.go(1)
    say(r)
    r.go(2)
    assert not r.procs  # 說完還沒過 3 s
    r.until_proc()
    assert len(r.procs) == 1
    r.result("go", "arrived", ok=True, call="inside")
    r.go(1)
    r.caller.end("answered")
    r.go(1)
    assert r.end(eid)[0] == "completed" and r.store.doc["runs"][-1]["attended"] is True
    assert r.svc.handle("errand-run-verdict", {"run_id": eid, "smooth": True})["ok"]


def test_go_now_without_confirmation_does_not_go(make):
    r = make(engage=True)
    eid = attended(r)
    r.go(12)
    assert r.end(eid)[:2] == ("failed", "announce_timeout") and not r.procs


def test_go_now_confirmation_must_finish_in_time(make):
    r = make(engage=True)
    eid = attended(r)
    r.go(1)
    say(r, 15)
    r.go(5)
    assert r.end(eid)[:2] == ("failed", "announce_timeout") and not r.procs


def test_go_now_needs_someone_at_the_duck(make):
    r = make(engage=True)
    with pytest.raises(ErrandError) as x:
        r.svc.start_now("room_a")
    assert x.value.code == "not_present"
    r.h.cmd("presence", {"state": "listening"})
    with pytest.raises(ErrandError):
        r.svc.start_now("room_a")
    assert r.svc.book.all() == []


def test_go_now_has_no_outside_entry(make):
    r = make()
    assert r.svc.handle("errand-start-now", {"place": "room_a"})["code"] == "unknown_command"
    with pytest.raises(ErrandError):
        r.svc.nous("errand_start_now", {"place": "room_a"})


def test_go_now_ends_when_the_conversation_ends(make):
    r = make(engage=True)
    eid = attended(r)
    r.go(1)
    r.core._local_conv = None
    r.go(1)
    assert r.end(eid)[:2] == ("failed", "conversation_ended") and not r.procs


def test_go_now_does_not_need_the_unattended_prerequisites(make):
    """階段一就是用來走順的：沒有實機驗證紀錄也能走（身體、路線、停止句的檢查照舊）。"""
    r = make(engage=True)
    eid = attended(r)
    (r.dir / "verifications.json").unlink()
    r.go(1)
    say(r)
    r.until_proc()
    assert len(r.procs) == 1 and r.errand(eid)["state"] == "running"


# ------------------------------------------------------------------ 邊界
def test_front_camera_is_required(make):
    r = make()
    r.launcher.cfg.nav.front_camera = False
    eid = r.book_now()
    r.go(1)
    assert r.end(eid)[:2] == ("failed", "front_camera_off")


def test_booking_waits_while_someone_is_talking_to_the_duck(make):
    r = make(engage=True)
    r.converse()
    eid = r.book_now()
    r.go(2)
    assert r.errand(eid)["state"] == "active" and r.svc._waiting[eid] == "busy"


def test_listening_for_another_mission_does_not_count(make):
    r = make()
    r.voice.reply = None
    eid = r.book_now()
    for _ in range(20):
        r.listen("m_other")
        r.go(0.5)
    assert not r.procs and r.errand(eid)["state"] == "preparing" and r.launcher.r["waiting"] == "voice_not_listening"


def test_arrival_after_a_cancel_does_not_start_calling(make):
    r = make()
    r.stubborn = True
    eid = r.depart()
    r.beat()
    r.svc.handle("errand-cancel", {"id": eid})
    r.run(0.1)
    r.procs[0].say(type="result", ok=True, errand={"leg": "go", "code": "arrived", "call": "inside"})
    r.go(1)
    assert r.end(eid)[0] == "cancelled" and not r.caller.requests


def test_docked_needs_an_ok_result():
    assert leg_info({"ok": False, "errand": {"leg": "return", "code": "docked"}}, "return") is None
    assert leg_info({"ok": True, "errand": {"leg": "return", "code": "return_failed"}}, "return") is None


@pytest.mark.parametrize("leg,why", [("go", "tilt"), ("return", "tilt"), ("return", "drive_mismatch")])
def test_safety_reason_reported_by_navigation(make, leg, why):
    """導航自己先回報安全原因：回程也算失敗，不會被當成「留在原地」。"""
    r = make(return_home=True)
    eid = r.depart() if leg == "go" else r.arrive()
    if leg == "return":
        r.caller.end("answered")
        r.until_proc(2)
    r.result(leg, "not_reached" if leg == "go" else "return_failed", reason="cancelled", cause=why)
    r.go(1)
    result, reason, _ = r.end(eid)
    assert reason == why and result == ("voided" if why == "tilt" else "failed") and not r.svc.gate.enabled


def test_heartbeat_is_restored_while_calling(make):
    """心跳被別的來源換掉又過期時補回來，不然停止句沒人在聽。"""
    r = make()
    r.arrive()
    r.core.missions.nav_heartbeat(r.h.t, "m_late", "voice", None, 0.5, False)
    r.go(2)
    assert r.core.missions.hb["id"] == r.launcher.r["m"]["id"]


def test_run_without_return_enabled_says_nothing_about_docking(make):
    r = make()
    r.arrive()
    r.caller.end("answered")
    r.go(1)
    assert "docked" not in r.store.doc["runs"][-1]


# ------------------------------------------------------------------ 喊停和結果的先後（#406 審查）
def phrase(r, leg="go", t_ms=1):
    eid = r.launcher.r["id"]
    r.core.missions.on_stop_phrase({"mission_id": f"{eid}_{leg}", "keyword_id": "STOP_1", "t_ms": t_ms}, r.h.t)


@pytest.mark.parametrize("gap", [0.0, 0.1, 1.0])
def test_stop_phrase_then_arrived_neither_calls_nor_returns(make, gap):
    """喊停先到，或和「走到了」同一圈（gap 0：兩件都在下一圈之前就在佇列裡）。"""
    r = make(return_home=True)
    eid = r.depart()
    r.beat()
    phrase(r)
    if gap:
        r.run(gap)
    r.procs[0].say(type="result", ok=True, errand={"leg": "go", "code": "arrived", "call": "inside"})
    r.go(3)
    assert r.end(eid)[:2] == ("failed", "local_voice") and not r.caller.requests and len(r.procs) == 1
    assert r.store.doc["runs"][-1]["completed"] is False


def test_arrived_then_stop_phrase_stops_calling_and_does_not_return(make):
    r = make(return_home=True)
    eid = r.depart()
    r.beat()
    r.procs[0].say(type="result", ok=True, errand={"leg": "go", "code": "arrived", "call": "inside"})
    r.run(0.02)
    phrase(r)  # 還帶著去程的任務 id
    r.caller.end("answered")
    r.go(3)
    assert r.end(eid)[:2] == ("failed", "local_voice") and r.caller.stops and len(r.procs) == 1


def test_stop_phrase_while_docking_is_a_stopped_trip_with_the_real_position(make):
    r = make(return_home=True)
    eid = r.arrive()
    r.caller.end("answered")
    r.until_proc(2)
    r.beat("return")
    phrase(r, "return")
    r.result("return", "docked", ok=True)
    r.go(1)
    result, reason, out = r.end(eid)
    assert (result, reason, out["returned"]) == ("failed", "local_voice", "docked")


# ------------------------------------------------------------------ 出發流程自己出錯（#406 審查）
class Boom(RuntimeError):
    pass


def boom(*_a, **_k):
    raise Boom("test")


def tracks_steps(r):
    """數控制迴圈有沒有走到行駛控制。"""
    n = []
    r.tracks.step = n.append
    return n


def assert_loop_alive(r):
    n = tracks_steps(r)
    r.run(0.2)
    assert len(n) >= 9
    r.core.local_estop("test", r.h.t)
    r.run(0.1)
    assert r.core.arbiter.estop_reason


@pytest.mark.parametrize("where", ["local_rise", "_pi_gap", "_end_hb", "_end"])
def test_begin_that_raises_fails_cleanly(make, monkeypatch, where):
    r = make()
    if where == "_end":  # 抬頭被拒、收尾又出錯
        monkeypatch.setattr(r.core, "local_rise", lambda *a, **k: {"ok": False, "reason": "x"})
        monkeypatch.setattr(r.launcher, "_end", boom)
    else:
        monkeypatch.setattr(r.core if where == "local_rise" else r.core.missions, where, boom)
    eid = r.book_now()
    r.ms += 500
    r.svc.step()
    assert r.launcher.r is None and r.core.missions.m is None
    monkeypatch.undo()
    r.go(1)
    assert r.end(eid)[:2] == ("failed", "internal_error") and not r.procs and r.errand(eid)["used"] is False
    assert_loop_alive(r)


@pytest.mark.parametrize("stage", ["prepare", "driving", "calling", "return"])
def test_step_that_raises_stops_the_car_and_the_loop_goes_on(make, monkeypatch, stage):
    r = make(return_home=True)
    if stage == "prepare":
        eid = r.book_now()
        r.go(0.5)
    elif stage == "driving":
        eid = r.depart()
        r.beat()
    else:
        eid = r.arrive()
        if stage == "return":
            r.caller.end("answered")
            r.run(0.04)
            assert r.launcher.r["stage"] == "return"
    n = tracks_steps(r)
    stops = len(r.tracks.stops)
    monkeypatch.setattr(r.launcher, "step", boom)  # 每一圈都出錯
    r.run(0.2)
    assert len(n) >= 9 and len(r.tracks.stops) == stops + 1
    r.core.local_estop("test", r.h.t)
    assert r.core.arbiter.estop_reason
    monkeypatch.undo()
    r.go(5)
    assert r.end(eid)[:2] == ("failed", "internal_error") and all(p.stdin_closed or p.code is not None for p in r.procs)
    assert len(r.procs) == (0 if stage == "prepare" else 1)
    if stage == "calling":
        assert "internal_error" in r.caller.stops
    if stage != "prepare":
        assert r.store.doc["runs"][-1]["completed"] is False


@pytest.mark.parametrize("name", ["leg_ended", "accepted", "cancel"])
def test_other_loop_entries_that_raise_are_contained(make, monkeypatch, name):
    r = make()
    eid = r.depart()
    r.beat()
    monkeypatch.setattr(r.launcher, name, boom)
    if name == "cancel":
        r.core.missions.cancel(r.h.t, "stop")
    else:
        r.procs[0].say(type="accepted" if name == "accepted" else "result", ok=True)
    n = tracks_steps(r)
    r.run(0.1)
    assert len(n) >= 4 and r.launcher.r is None and r.procs[0].stdin_closed
    monkeypatch.undo()
    r.go(1)
    assert r.end(eid)[:2] == ("failed", "internal_error")


def test_crash_cleanup_steps_do_not_depend_on_each_other(make, monkeypatch):
    r = make()
    r.stubborn = True
    eid = r.depart()
    r.beat()
    monkeypatch.setattr(r.launcher, "step", boom)
    monkeypatch.setattr(r.core.missions, "_operator_stop", boom)
    monkeypatch.setattr(r.caller, "stop", boom)
    r.run(0.1)
    monkeypatch.undo()
    assert r.procs[0].stdin_closed and r.core.missions.m is None
    r.go(8)
    assert r.procs[0].killed and r.end(eid)[:2] == ("failed", "internal_error")


def test_depart_that_raises_does_not_drive(make, monkeypatch):
    r = make()
    monkeypatch.setattr(r.launcher, "_spawn", boom)
    eid = r.book_now()
    r.go(15)
    assert r.end(eid)[:2] == ("failed", "internal_error") and not r.procs


def test_error_without_a_trip_does_not_touch_the_car(make, monkeypatch):
    r = make()
    monkeypatch.setattr(r.launcher, "step", boom)
    r.run(0.2)
    assert r.tracks.stops == []


# ------------------------------------------------------------------ 補寫、重啟、結束（#406 審查）
@pytest.mark.parametrize("ok", [True, False])
def test_unsaved_end_also_saves_the_run_later(make, ok):
    """寫檔失敗的那一圈：單子與這一趟的紀錄之後一起補，期間不說會回座。"""
    r = make(return_home=True)
    r.gate.record_run("old", "room_a", True, True, T0, "route1", True)
    assert r.svc.handle("errand-list", {})["returns_to_dock"] is True
    eid = r.arrive()
    r.caller.end("answered")
    r.until_proc(2)
    r.result("return", "docked" if ok else "dock_unconfirmed", ok=ok)
    r.run(0.5)
    r.fail_writes = True
    for _ in range(3):
        with pytest.raises(ErrandError):
            r.svc.step()
            raise ErrandError("store_write_failed", "step swallowed it")  # 第二圈起只記 log
    assert r.svc.handle("errand-list", {})["returns_to_dock"] is False
    r.fail_writes = False
    r.go(1)
    runs = [x for x in r.store.doc["runs"] if x["id"] == eid]
    assert len(runs) == 1 and runs[0]["docked"] is ok and runs[0]["route"] == "route1"
    assert r.end(eid)[0] == "completed" and r.svc.handle("errand-list", {})["returns_to_dock"] is ok


def test_unsaved_failure_resets_the_streak(make):
    r = make()
    assert r.gate.room_ready("room_a")
    eid = r.depart()
    r.result("go", "not_reached", reason="blocked")
    r.run(0.5)
    r.fail_writes = True
    with pytest.raises(ErrandError):
        r.svc.step()
    r.fail_writes = False
    r.go(1)
    assert r.end(eid)[0] == "failed" and not r.gate.room_ready("room_a")


def test_run_is_recorded_before_the_errand_ends(make, monkeypatch):
    """紀錄寫不進去就不能先把單子結束：這時重開才補得回來。"""
    r = make()
    eid = r.depart()
    r.result("go", "not_reached", reason="blocked")
    r.run(0.5)
    monkeypatch.setattr(r.gate, "record_run", lambda *a, **k: (_ for _ in ()).throw(ErrandError("store_write_failed", "x")))
    with pytest.raises(ErrandError):
        r.svc.step()
    assert r.errand(eid)["state"] == "running"


@pytest.mark.parametrize("stage,used", [("prepare", False), ("driving", True)])
def test_restart_does_not_run_the_same_errand_again(tmp_path, stage, used):
    """真的 Launcher：duckd 重開後（同一個資料夾）結束掉，不抬頭、不查路線、不開 tapgo。"""
    r = Rig(tmp_path)
    if stage == "driving":
        eid = r.depart()
    else:
        eid = r.book_now()
        r.go(0.5)
    assert r.errand(eid)["state"] == ("running" if used else "preparing")
    new = Rig.__new__(Rig)
    first = Store(r.dir)
    assert next(e for e in first.doc["errands"] if e["id"] == eid)["used"] is used
    new.__init__(tmp_path)
    new.ms = r.ms
    new.go(20)
    assert new.end(eid)[:2] == ("failed", "duckd_restarted") and not new.procs and not new.checks and not new.core.engaged
    assert [x["completed"] for x in new.store.doc["runs"] if x["id"] == eid] == ([False] if used else [])


def test_restart_record_survives_a_write_failure(make):
    r = make()
    eid = r.depart()
    svc = ErrandService(Book(r.store), r.gate, r.svc.probes, None, wall_ms=lambda: r.ms, clock=lambda: r.h.t)
    r.fail_writes = True
    with pytest.raises(ErrandError):
        svc.step()
    r.fail_writes = False
    svc.step()
    assert [x["completed"] for x in r.store.doc["runs"] if x["id"] == eid] == [False]


def test_stopping_duckd_collects_tapgo(make, monkeypatch):
    monkeypatch.setattr(el, "CLOSE_TERM_S", 0.1)
    monkeypatch.setattr(el, "CLOSE_KILL_S", 0.2)
    r = make()
    r.stubborn = True
    r.depart()
    r.beat()
    r.svc.stop()  # 控制迴圈沒有在跑也要收得掉
    p = r.procs[0]
    assert p.stdin_closed and p.terminated and p.killed and r.tracks.stops


def test_no_new_trip_once_duckd_is_stopping(make):
    r = make()
    eid = r.book_now()
    r.svc.stop()
    r.go(20)
    assert not r.procs and r.errand(eid)["state"] == "active"


def test_crash_in_rest_hours_puts_the_head_back(make, monkeypatch):
    r = make(period="rest")
    r.arrive()
    assert r.core.engaged
    monkeypatch.setattr(r.launcher, "_call_step", boom)
    r.run(0.1)
    r.go(el.REST_WAIT_S + 10)
    assert not r.core.engaged


def test_stop_phrase_handler_that_raises_is_contained(make, monkeypatch):
    r = make()
    eid = r.arrive()
    monkeypatch.setattr(r.launcher, "cancel", boom)
    phrase(r, "return")
    monkeypatch.undo()
    r.go(1)
    assert r.end(eid)[:2] == ("failed", "internal_error") and r.caller.stops


# ------------------------------------------------------------------ 控制台優先、上限、已經在房間（#406 審查）
@pytest.mark.parametrize("take", [
    lambda r: setattr(r.tracks, "owner_view", lambda now: {"source": "operator"}),
    lambda r: setattr(r.core, "bus_lent", {"holder": "console", "pid": 1, "since": 0.0, "was_engaged": True}),
    lambda r: r.core.missions.nav_heartbeat(r.h.t, "c_1", "console", None, 1.0, False),
])
@pytest.mark.parametrize("stage", ["prepare", "calling", "return"])
def test_console_takes_over_while_the_car_is_standing(make, take, stage):
    r = make(return_home=True)
    if stage == "prepare":
        eid = r.book_now()
        r.go(0.5)
    else:
        eid = r.arrive()
        if stage == "return":
            r.caller.end("answered")
            r.run(0.04)
    assert r.launcher.r["stage"] == stage
    stops, procs = len(r.tracks.stops), len(r.procs)
    take(r)
    r.run(0.04)
    assert r.launcher.r is None and len(r.tracks.stops) == stops  # 不去停控制台的車
    r.core.missions.hb = None
    r.go(3)
    result, reason, out = r.end(eid)
    assert len(r.procs) == procs
    if stage == "return":  # 人已經叫了
        assert (result, out["returned"], out["return_reason"]) == ("completed", "stayed", "operator_took_over")
    else:
        assert (result, reason) == ("failed", "operator_took_over")
    if stage == "calling":
        assert r.caller.stops == ["operator_took_over"]


def test_navigation_still_owning_the_car_is_not_a_takeover(make):
    r = make()
    r.arrive()
    r.tracks.owner_view = lambda now: {"source": "mission"}
    r.go(1)
    assert r.launcher.r["stage"] == "calling"


def test_console_taking_over_at_the_last_moment_does_not_drive(make):
    r = make()
    r.book_now()
    for _ in range(40):
        r.run(0.5)
        if r.launcher.r and r.launcher.r["ready"]:
            break
        r.ms += 500
        r.svc.step()
    assert r.launcher.r["ready"]
    r.tracks.owner_view = lambda now: {"source": "operator"}
    r.svc.step()
    assert not r.procs


@pytest.mark.parametrize("limit", [600.0, 900.0])
def test_outer_limit_follows_tapgo(make, limit):
    r = make()
    eid = r.depart()
    r.procs[0].say(type="accepted", time_limit_s=limit)
    r.beat()
    r.run(0.1)
    m, t0 = r.launcher.r["m"], r.h.t
    assert m["deadline"] == pytest.approx(t0 + limit + el.RUN_GRACE_S, abs=0.2)
    r.h.t = m["deadline"] - 0.5
    r.beat()
    r.listen(f"{eid}_go")
    m["beat_at"] = r.h.t
    r.run(0.1)
    assert not r.procs[0].stdin_closed
    r.h.t = m["deadline"] + 0.1
    r.beat()
    r.listen(f"{eid}_go")
    r.run(0.1)
    r.go(1)
    assert r.end(eid)[:2] == ("failed", "nav_timeout") and r.procs[0].stdin_closed


@pytest.mark.parametrize("speed,kept", [(0.11, 0.11), (0.06, 0.06), (None, None), ("0.06", None), (True, None), (0, None), (float("nan"), None)])
def test_run_records_the_navigation_speed(make, speed, kept):
    r = make()
    eid = r.depart()
    r.procs[0].say(type="accepted", time_limit_s=100.0, speed_mps=speed)
    r.beat()
    r.run(0.1)
    r.launcher.stop(eid, "cancelled")
    r.go(2)
    assert r.end(eid)[2].get("speed_mps") == kept
    [run] = [x for x in r.svc.gate.store.doc["runs"] if x["id"] == eid]
    assert run.get("speed_mps") == kept


@pytest.mark.parametrize("bad", [None, "600", True, 0, -1, float("inf"), float("nan")])
def test_bad_time_limit_is_ignored(make, bad):
    r = make()
    r.depart()
    r.procs[0].say(type="accepted", time_limit_s=bad)
    r.beat()
    r.run(0.1)
    assert "deadline" not in r.launcher.r["m"]


def _running(make, limit=100.0, leg="go"):
    r = make(return_home=True)
    eid = r.depart() if leg == "go" else r.arrive()
    if leg == "return":
        r.caller.end("answered")
        r.go(6)
    r.procs[-1].say(type="accepted", time_limit_s=limit)
    r.beat(leg)
    r.run(0.1)
    return r, eid


def _drive(r, eid, seconds, paused=None, leg="go"):
    """導航照常送心跳與 progress；`paused(經過秒數)` 是回報的累計等待。回傳停下時過了幾秒，沒停是 None。"""
    for i in range(round(seconds / 0.5)):
        t = i * 0.5
        extra = {} if paused is None else {"paused_s": paused(t)}
        r.procs[-1].say(type="progress", phase="docking", **extra)
        r.beat(leg)
        r.listen(f"{eid}_{leg}")
        r.run(0.5)
        if r.procs[-1].stdin_closed:
            return t + 0.5
    return None


LIMIT = 100.0 + el.RUN_GRACE_S


@pytest.mark.parametrize("leg", ["go", "return"])
def test_reported_wait_extends_the_outer_limit(make, leg):
    r, eid = _running(make, leg=leg)
    # 第 20 秒開始等 60 秒
    t = _drive(r, eid, 300, lambda t: min(max(t - 20.0, 0.0), 60.0), leg)
    assert t == pytest.approx(LIMIT + 60, abs=1.5)
    r.go(1)
    assert r.end(eid)[:2] == ("failed", "nav_timeout")


def test_old_navigation_without_the_field_keeps_the_limit(make, caplog):
    r, eid = _running(make)
    assert _drive(r, eid, 300) == pytest.approx(LIMIT, abs=1.5)
    assert not any("paused_s" in x.getMessage() for x in caplog.records)


@pytest.mark.parametrize("bad", [None, "60", True, [60], float("nan"), float("inf"), -5, 1e9, 60.0])
def test_unreasonable_wait_is_ignored(make, bad, caplog):
    """60.0：第一筆就說等了 60 秒，比時間走得快。"""
    r, eid = _running(make)
    assert _drive(r, eid, 20, lambda t: bad) is None
    assert (r.launcher.r["m"].get("paused") or (0.0,))[0] == 0.0
    assert sum("paused_s 不合理" in x.getMessage() for x in caplog.records) == 1
    assert _drive(r, eid, 300) == pytest.approx(LIMIT - 20, abs=1.5)


def test_wait_never_goes_back_or_jumps(make):
    r, eid = _running(make)
    assert _drive(r, eid, 30, lambda t: t) is None
    for v in (5.0, 0.0, 40.0):  # 變小、突然多 10 秒：沿用 29.5
        _drive(r, eid, 0.5, lambda t: v)
        assert r.launcher.r["m"]["paused"][0] == 29.5
    assert _drive(r, eid, 0.5, lambda t: 31.0) is None
    assert r.launcher.r["m"]["paused"][0] == 31.0  # 之後合理的照樣採用


def test_sudden_wait_late_in_the_run_is_ignored(make):
    r, eid = _running(make)
    _drive(r, eid, 60, lambda t: 0.0)
    _drive(r, eid, 5, lambda t: 40.0)  # 沒超過經過的時間，但不可能突然等了 40 秒
    assert r.launcher.r["m"]["paused"][0] == 0.0


def test_wait_reported_after_missing_lines_is_accepted(make):
    r, eid = _running(make)
    _drive(r, eid, 20, lambda t: 0.0)
    _drive(r, eid, 10)  # 這 10 秒的 progress 沒帶到欄位
    _drive(r, eid, 0.5, lambda t: 10.0)
    assert r.launcher.r["m"]["paused"][0] == 10.0


def test_slack_does_not_add_up(make):
    r, eid = _running(make)
    _drive(r, eid, 60, lambda t: t * 4)  # 每行都多報一點，仍然不會超過真的經過的時間
    m = r.launcher.r["m"]
    assert m["paused"][0] <= r.h.t - m["t_spawn"]


def test_total_wait_is_capped(make):
    r, eid = _running(make)
    t = _drive(r, eid, el.RUN_PAUSE_MAX_S + 400, lambda t: t)  # 導航出錯：一直說在等
    assert t == pytest.approx(LIMIT + el.RUN_PAUSE_MAX_S, abs=1.5)
    r.go(1)
    assert r.end(eid)[:2] == ("failed", "nav_timeout")


def test_wait_of_the_first_leg_does_not_carry_over(make):
    r, eid = _running(make)
    assert _drive(r, eid, 30, lambda t: t) is None
    r.result("go", "arrived", ok=True, call="inside", near="room_a")
    r.go(1)
    r.caller.end("answered")
    r.go(6)
    assert len(r.procs) == 2 and not r.launcher.r["m"].get("paused")


def test_wait_limit_covers_the_longest_dock_confirmation_and_a_conversation():
    """和導航的數字核對：`dock_confirm.py` 改長時這裡會失敗。"""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "navigation"))
    try:
        from duck_nav.dock_confirm import ConfirmConfig, window_s
    finally:
        sys.path.pop(0)
    c = ConfirmConfig()
    longest = c.still_timeout_s + max(window_s("voice", s) for s in ("lan", None)) + c.restart_extra_s + c.still_timeout_s
    talk = 300.0  # 一趟累計最多等對話 5 分鐘（使用者 2026-12-25）
    assert 3 * longest == 480.0 and 3 * longest + talk < el.RUN_PAUSE_MAX_S


def test_conversation_and_dock_waits_in_one_leg_are_all_counted(make):
    """同一段先等對話 300 秒，再等回充確認 480 秒，中間照走：外層時限不能先到，最後剛好延長 780 秒。"""
    r, eid = _running(make, leg="return")
    t = _drive(r, eid, 1200, lambda t: min(max(t - 10, 0), 300) + min(max(t - 340, 0), 480), "return")
    assert t == pytest.approx(LIMIT + 780, abs=1.5)


class SayVoice:
    """記下「我繼續走了」的請求；其他照原本的假 duck-voice。"""

    def __init__(self, r, fail=False):
        self.said = []

        def mission_say(mid, n, say):
            self.said.append((mid, n, say))
            if fail:
                raise OSError("no route")

        r.voice.mission_say = mission_say


def _progress(r, eid, **kw):
    r.procs[-1].say(type="progress", phase="going", **kw)
    r.beat()
    r.listen(f"{eid}_go")
    r.run(0.1)


def test_resume_line_is_asked_for_once_per_wait(make):
    r, eid = _running(make)
    v = SayVoice(r)
    for n in (0, 0, 1, 1, 1, 0, 1, 2, 2):
        _progress(r, eid, resumes=n)
    assert v.said == [(f"{eid}_go", 1, "resume"), (f"{eid}_go", 2, "resume")]
    assert not r.procs[-1].stdin_closed


@pytest.mark.parametrize("bad", [None, True, "1", 1.0, -1, 100, [1]])
def test_bad_resume_count_says_nothing(make, bad):
    r, eid = _running(make)
    v = SayVoice(r)
    _progress(r, eid, resumes=bad)
    assert v.said == [] and not r.procs[-1].stdin_closed


@pytest.mark.parametrize("old", [True, False])
def test_failing_to_speak_does_not_stop_the_errand(make, old):
    """舊的聲音輸出沒有這個方法，或送出時出錯：照走，等待也照樣採計。"""
    r, eid = _running(make)
    if not old:
        SayVoice(r, fail=True)
    _drive(r, eid, 5, lambda t: t)
    r.procs[-1].say(type="progress", phase="going", resumes=1, paused_s=5.0)
    r.beat()
    r.run(0.1)
    assert r.launcher.r is not None and not r.procs[-1].stdin_closed and r.launcher.r["m"]["paused"][0] == 5.0
    r.result("go", "arrived", ok=True, call="inside")
    r.go(1)
    assert len(r.caller.requests) == 1


def test_stopped_duck_does_not_say_it_keeps_going(make):
    r, eid = _running(make)
    v = SayVoice(r)
    r.procs[-1].stubborn = True
    r.launcher.cancel(r.h.t, "local_voice")
    r.procs[-1].say(type="progress", phase="going", resumes=1)
    r.run(0.1)
    assert v.said == []


def test_resume_line_has_a_limit_per_errand(make, caplog):
    """導航一直加 `resumes`：說到上限就不再說，照走；去程和回程合起來算。"""
    r, eid = _running(make)
    v = SayVoice(r)
    n = el.RESUME_SAYS_MAX - 1
    for i in range(1, n + 1):
        _progress(r, eid, resumes=i)
    assert len(v.said) == n
    r.result("go", "arrived", ok=True, call="inside")
    r.go(1)
    r.caller.end("answered")
    r.until_proc(2)
    r.beat("return")
    for i in range(1, 30):
        r.procs[-1].say(type="progress", phase="returning", resumes=i)
        r.beat("return")
        r.listen(f"{eid}_return")
        r.run(0.1)
    assert v.said[n:] == [(f"{eid}_return", 1, "resume")]
    assert sum("不再說" in x.getMessage() for x in caplog.records) == 1
    assert not r.procs[-1].stdin_closed


def test_console_takes_over_while_waiting_for_a_conversation(make):
    """等對話時控制台接手：行駛中由導航讓開並回報；單子結束，不叫、不說「我繼續走了」、不回去。"""
    r, eid = _running(make)
    v = SayVoice(r)
    _drive(r, eid, 60, lambda t: t)
    r.tracks.owner_view = lambda now: {"source": "operator"}
    r.result("go", "stopped", reason="cancelled", cause="operator_preempted")
    r.go(3)
    assert r.end(eid)[:2] == ("failed", "operator_preempted")
    assert not r.caller.requests and v.said == [] and len(r.procs) == 1


def test_result_of_the_resume_line_is_only_logged(make, caplog):
    caplog.set_level("INFO")
    r, eid = _running(make)
    msg = {"v": 1, "kind": "mission_say_result", "id": f"{eid}_go", "n": 12, "status": "failed", "reason": "clip_missing"}
    r.p.feed(json.dumps(msg).encode())
    r.p.feed(json.dumps({**msg, "status": "started"}).encode())  # 沒有這個狀態
    _progress(r, eid)
    assert sum("clip_missing" in x.getMessage() for x in caplog.records) == 1
    assert r.p.dropped == 1 and r.p.take_call_msgs() == [] and not r.procs[-1].stdin_closed


def test_low_voltage_while_waiting_for_a_conversation_ends_the_errand(make):
    r, eid = _running(make)
    _drive(r, eid, 100, lambda t: t)
    r.tracks.last_stop = {"t": r.h.t, "cause": "low_voltage"}
    r.go(3)
    assert r.end(eid)[:2] == ("failed", "low_voltage")


@pytest.mark.parametrize("leg", ["go", "return"])
def test_head_low_voltage_protection_is_recorded_as_low_voltage(make, leg):
    """頭部保護先發生：履帶跟著頭放開而停（操作者身分），導航回報被接手；單子要記真的原因。"""
    r, eid = _running(make, leg=leg)
    r.procs[-1].stubborn = True  # 先印結果再退出
    read = r.h.body.read
    r.h.body.read = lambda now: replace(read(now), block=("low_battery", "servo bus 6.5 V"), faults=["low_voltage"])
    r.run(0.1)
    r.result(leg, "stopped", cause="operator_preempted")
    r.go(2)
    assert r.end(eid)[:2] == ("failed", "low_voltage") and r.procs[-1].stdin_closed


def test_operator_takeover_is_still_recorded_as_such(make):
    r, eid = _running(make)
    r.result("go", "stopped", cause="operator_preempted")
    r.go(2)
    assert r.end(eid)[:2] == ("failed", "operator_preempted")


def _here(r, sigma=0.05, **kw):
    r.check_out.update({"ok": False, "code": "already_here", "start": {"sigma_xy": sigma}, "limit_sigma_m": 0.35, **kw})


@pytest.mark.parametrize("by", ["check", "run"])
def test_already_in_the_room_calls_without_driving(make, by):
    r = make()
    if by == "check":
        _here(r)
        eid = r.book_now()
        r.go(6)
        assert not r.procs
    else:
        eid = r.depart()
        r.result("go", "not_started", code="already_here", cause="already_here")
        r.go(1)
    assert r.errand(eid)["used"] is True
    assert r.caller.requests == [{"errand_id": eid, "place": "room_a", "where": "inside", "times": 3, "interval_s": 30.0}]
    r.caller.end("answered")
    r.go(1)
    result, reason, out = r.end(eid)
    assert (result, reason) == ("completed", None)
    assert (out["go"], out["call"], out["near"], out["returned"]) == ("already_here", "inside", "room_a", "stayed")
    assert len(r.procs) == (by == "run")


def test_calling_in_place_still_waits_for_the_head_and_the_checks(make):
    r = make(engage=False)
    _here(r)
    r.book_now()
    t = None
    for _ in range(60):
        r.go(0.5)
        if t is None and r.launcher.r and r.launcher.r["head_at"] is not None:
            t = r.launcher.r["head_at"]
        if r.caller.requests:
            break
    assert r.caller.requests and r.h.t - t >= el.HEAD_WAIT_S


@pytest.mark.parametrize("setup,reason", [
    (lambda r: setattr(r.core, "read_throttled", lambda: 0x1), "low_voltage"),
    (lambda r: setattr(r.caller, "why", "call_clip_missing"), "call_clip_missing"),
    (lambda r: r.voice.__setattr__("reply", {"listening": False, "reason": "mic", "degraded": None}), "voice_not_listening"),
])
def test_calling_in_place_keeps_the_departure_checks(make, setup, reason):
    r = make()
    _here(r)
    setup(r)
    eid = r.book_now()
    r.go(el.PREPARE_MAX_S + 5)
    assert not r.caller.requests and r.end(eid)[:2] == ("failed", reason) and r.errand(eid)["used"] is False


@pytest.mark.parametrize("kw", [
    {"sigma": 0.35}, {"sigma": 2.0}, {"sigma": None}, {"sigma": True}, {"sigma": False}, {"sigma": float("nan")}, {"sigma": -0.1}, {"start": None},
    {"limit_sigma_m": None}, {"limit_sigma_m": "0.35"},
])
def test_unsure_position_does_not_call_in_place(make, kw):
    """判斷 already_here 時導航沒有比誤差：不確定就不能在這裡出聲。"""
    r = make()
    _here(r, **kw)
    eid = r.book_now()
    r.go(5)
    assert not r.caller.requests and not r.procs and r.end(eid)[:2] == ("failed", "too_far_uncertain")


def test_moved_away_between_two_checks_drives_after_all(make):
    r = make()
    _here(r)
    r.voice.reply = {"listening": False, "reason": "mic", "degraded": None}
    r.book_now()
    r.go(2)
    r.voice.reply = {"listening": True, "reason": None, "degraded": None}
    r.go(1)
    assert r.launcher.r["here"] is True
    r.check_out = {"ok": True, "code": None}
    r.launcher.r["check"] = r.h.t - el.CHECK_FRESH_S - 1
    r.until_proc()
    assert len(r.procs) == 1 and not r.caller.requests


def test_already_here_on_the_way_back_is_not_a_call(make):
    r = make(return_home=True)
    eid = r.arrive()
    _here(r)
    r.caller.end("no_answer", 3)
    r.go(5)
    assert len(r.caller.requests) == 1
    result, _, out = r.end(eid)
    assert result == "completed" and (out["go"], out["returned"], out["return_reason"]) == ("arrived", "stayed", "already_here")


def test_stopped_while_navigation_says_already_here_does_not_call(make):
    r = make()
    eid = r.depart()
    r.launcher.cancel(r.h.t, "local_voice")
    r.result("go", "not_started", code="already_here", cause="already_here")
    r.go(1)
    assert r.end(eid)[:2] == ("failed", "local_voice") and not r.caller.requests


def test_run_without_driving_is_not_one_of_the_five(make):
    r = make()
    _here(r)
    r.gate.record_run("walked", "room_a", True, True, T0, "route1")
    n = r.gate.streak("room_a")
    eid = r.book_now()
    r.go(6)
    r.launcher.r["attended"] = True
    r.svc.book.get(eid)["attended"] = True
    r.caller.end("answered")
    r.go(1)
    assert r.end(eid)[0] == "completed"
    run = r.store.doc["runs"][-1]
    assert run["id"] == eid and run["went"] is False and r.gate.streak("room_a") == n
    assert [x["id"] for x in r.gate.unanswered()] == ["walked"]


def test_blocked_inside_the_room_calls_where_it_stands(make):
    r = make()
    eid = r.depart()
    r.result("go", "room_reached", call="inside", near="room_a", reason="blocked", cause="front_obstacle")
    r.go(1)
    assert r.caller.requests[0]["where"] == "inside"
    r.caller.end("answered")
    r.go(1)
    result, reason, out = r.end(eid)
    assert (result, reason, out["go"], out["call"]) == ("completed", None, "room_reached", "inside")
    assert "went" not in r.store.doc["runs"][-1]


@pytest.mark.parametrize("ok,call", [(True, "inside"), (False, "none"), (False, "at_door")])
def test_contradicting_room_reached_results_do_not_call(make, ok, call):
    r = make()
    eid = r.depart()
    r.result("go", "room_reached", ok=ok, call=call)
    r.go(1)
    assert r.end(eid)[0] == "failed" and not r.caller.requests


CALLING = [("arrived", True, "inside"), ("room_reached", False, "inside"), ("door_closed", False, "at_door"),
           ("room_unreachable", False, "at_door")]


@pytest.mark.parametrize("cause", [*el.SAFETY, *el.HUMAN_STOP])
@pytest.mark.parametrize("code,ok,call", CALLING)
def test_trip_ended_for_safety_never_calls(make, code, ok, call, cause):
    """導航的結果寫要叫，但原因是安全或被人停下：不叫、不回去。"""
    r = make(return_home=True)
    eid = r.depart()
    r.result("go", code, ok=ok, call=call, near="hall", reason="cancelled", cause=cause)
    r.go(3)
    result, reason, out = r.end(eid)
    assert result in ("failed", "voided") and reason == cause and out == {"go": code, "near": "hall"}
    assert not r.caller.requests and len(r.procs) == 1


@pytest.mark.parametrize("code,ok,call", CALLING)
@pytest.mark.parametrize("why,setup", [
    ("tilt", lambda r: setattr(r.tracks, "last_stop", {"t": round(r.h.t, 3), "cause": "tilt"})),
    ("low_voltage", lambda r: setattr(r.tracks, "last_stop", {"t": round(r.h.t, 3), "cause": "low_voltage"})),
    ("low_voltage", lambda r: setattr(r.core, "read_throttled", lambda: 0x1)),
    ("estop", lambda r: setattr(r.core.arbiter, "estop_reason", "test")),
    ("operator_took_over", lambda r: setattr(r.tracks, "owner_view", lambda now: {"source": "operator"})),
    ("operator_took_over", lambda r: setattr(r.core, "bus_lent", {"holder": "console", "pid": 1, "since": 0.0, "was_engaged": True})),
])
def test_safety_seen_by_duckd_as_the_result_arrives_does_not_call(make, code, ok, call, why, setup):
    """結果和安全原因同一刻到：導航還不知道，duckd 已經看到。"""
    r = make()
    eid = r.depart()
    r.beat()
    m = r.launcher.r["m"]
    setup(r)
    out = {"ok": ok, "errand": {"leg": "go", "code": code, "call": call}}
    with r.core.lock:
        r.launcher.leg_ended(r.h.t, out)
    assert m["state"] == "errand" and not r.caller.requests
    r.core.bus_lent = None
    r.go(1)
    assert r.end(eid)[1] == why


def test_safety_stop_of_an_earlier_trip_does_not_silence_this_one(make):
    r = make()
    r.tracks.last_stop = {"t": round(r.h.t, 3), "cause": "low_voltage"}
    r.arrive()
    assert len(r.caller.requests) == 1


@pytest.mark.parametrize("by", ["check", "run"])
def test_already_in_the_room_then_drives_home(make, by):
    """已經在房間、回程開著：叫完自己回充電座（使用者 2026-12-24：「自己回充電座。」）。"""
    r = make(return_home=True)
    if by == "check":
        _here(r)
        eid = r.book_now()
        r.go(6)
        assert not r.procs
    else:
        eid = r.depart()
        r.result("go", "not_started", code="already_here", cause="already_here")
        r.go(1)
    n = len(r.procs)
    assert len(r.caller.requests) == 1
    r.check_out = {"ok": True, "code": None}  # 回程的檢查：充電座不在這裡
    r.caller.end("answered")
    r.until_proc(n + 1)
    assert len(r.procs) == n + 1 and "--return-home" in r.procs[-1].cmd
    r.result("return", "docked", ok=True)
    r.go(1)
    result, reason, out = r.end(eid)
    assert (result, reason, out["go"], out["returned"]) == ("completed", None, "already_here", "docked")


def test_refused_return_keeps_where_the_duck_is(make):
    """遠處回程被擋：回程的 near 是空的，單子留著去程的。"""
    r = make(return_home=True)
    eid = r.arrive()
    r.caller.end("no_answer", 3)
    r.until_proc(2)
    r.result("return", "not_started", code="too_far_uncertain", cause="too_far_uncertain")
    r.go(1)
    result, _, out = r.end(eid)
    assert (result, out["returned"], out["return_reason"], out["near"]) == ("completed", "stayed", "too_far_uncertain", "room_a")


# ------------------------------------------------------------------ 收尾、參數、開關
@pytest.mark.parametrize("period,rests", [("rest", True), ("awake", False)])
def test_head_goes_back_to_rest_only_in_rest_hours(make, period, rests):
    r = make(period=period)
    r.arrive()
    assert r.core.engaged
    r.caller.end("answered")
    r.go(15)
    assert r.core.engaged is not rests


def test_head_stays_up_while_calling(make):
    r = make(period="rest")
    r.arrive()
    r.go(100)
    assert r.core.engaged and r.launcher.r["stage"] == "calling" and r.core.head_hold["kind"] == "rise"


def test_tapgo_arguments():
    nav = NavConfig(**NAV, dock_installed=True, odom_cal="/o.json", settings_dir="/s")
    plain = LaunchConfig(nav)
    go = tapgo_args(plain, "run", "go", "room_a", "e_1_go")
    assert go[-8:] == ["--origin", "voice", "--mission-id", "e_1_go", "--odom-cal", "/o.json", "--settings-dir", "/s"]
    assert "--find-tags" not in go and "--door-look" not in go and "--speed" not in go
    both = LaunchConfig(nav, find_tags=True, door_look=True)
    assert {"--find-tags", "--door-look"} <= set(tapgo_args(both, "run", "go", "room_a", "x"))
    back = tapgo_args(both, "run", "return", "room_a", "x")
    assert "--find-tags" in back and "--door-look" not in back and "room_a" not in back
    check = tapgo_args(both, "check", "go", "room_a")
    assert check[-3:] == ["--errand", "--front-camera", "--find-tags"]  # 其他是 run 才有的參數，check 不收
    assert "--find-tags" in tapgo_args(both, "check", "return", "room_a")  # 不帶的話，遠處回座只算里程，會被擋下
    assert tapgo_args(plain, "check", "return", "room_a")[-2:] == ["--errand", "--front-camera"]
    align = LaunchConfig(nav, return_home=True, dock_align=True)
    for action in ("check", "run"):
        assert "--dock-align" in tapgo_args(align, action, "return", "room_a", "x")
        assert "--dock-align" not in tapgo_args(align, action, "go", "room_a", "x")
        assert "--dock-align" not in tapgo_args(both, action, "return", "room_a", "x")


def _args(*extra):
    base = dict(errands=False, nav_places=False, nav_front_camera=False, dock_installed=False, errand_launch=False, errand_call=False, voice_port=8794, no_percept=False,
                errand_return_home=False, errand_find_tags=False, errand_door_look=False, errand_dock_align=False)
    return SimpleNamespace(**{**base, **dict.fromkeys(extra, True)})


class Refused(Exception):
    pass


class Parser:
    def error(self, msg):
        raise Refused(msg)


@pytest.mark.parametrize("extra", [
    ("errand_launch",), ("errands", "nav_places", "errand_launch"), ("errands", "nav_places", "errand_return_home"),
    ("errands", "nav_places", "nav_front_camera", "errand_launch", "errand_return_home"), ("errand_door_look",), ("errands",),
    ("errands", "nav_places", "nav_front_camera", "errand_launch", "errand_dock_align")])
def test_flags_need_their_prerequisites(extra):
    with pytest.raises(Refused):
        main_mod.check_errand_args(Parser(), _args(*extra))


def test_default_has_no_launcher():
    core = SimpleNamespace(places=SimpleNamespace(cfg=NavConfig(**NAV)))
    assert main_mod.launch_config(core, _args("errands", "nav_places")) is None
    main_mod.check_errand_args(Parser(), _args("errands", "nav_places", "nav_front_camera", "errand_launch"))
    cfg = main_mod.launch_config(core, _args("errands", "nav_places", "nav_front_camera", "errand_launch"))
    assert (cfg.return_home, cfg.find_tags, cfg.door_look, cfg.dock_align) == (False, False, False, False)
    full = _args("errands", "nav_places", "nav_front_camera", "dock_installed", "errand_launch", "errand_return_home", "errand_dock_align")
    main_mod.check_errand_args(Parser(), full)
    assert main_mod.launch_config(core, full).dock_align is True


# ------------------------------------------------------------------ 停車抬頭看的姿勢夠不夠高
def talk_pose(r, neck, head):
    r.core.apply_settings({"head.talk_neck_pitch_deg": neck, "head.talk_pitch_deg": head})


@pytest.mark.parametrize("pose,nav_pose,goes", [((-16, 0), None, False), ((-16, 0), "look_up", True), ((-16, 0), "talk", False),
                                                ((5, 20), None, True), ((5, 14), None, False), ((5, 15), None, True)])
def test_return_needs_a_high_enough_look_when_it_must_align(make, pose, nav_pose, goes):
    r = make(return_home=True, dock_align=True)
    talk_pose(r, *pose)
    if nav_pose:
        r.check_out["look_pose"] = nav_pose
    eid = r.arrive()  # 去程不受影響
    r.caller.end("answered")
    r.go(8)
    assert len(r.procs) == (2 if goes else 1)
    if not goes:
        result, _, out = r.end(eid)
        assert (result, out["returned"], out["return_reason"], out["look_pose"]) == ("completed", "stayed", "look_pose_too_low", "too_low")
    else:
        assert "look_pose" not in r.launcher.r["outcome"]


@pytest.mark.parametrize("dock,limit,goes", [
    ("dock_look", None, True), ("dock_look", -7.05, True), ("dock_look", -6.95, False), ("look_up", None, True),
    ("some_new_pose", None, False), ("talk", None, False), (7, None, False), (["dock_look"], None, False)])
def test_return_with_a_named_dock_pose_is_not_judged_by_height(make, dock, limit, goes):
    """矮標籤：座前對位的姿勢本來就低，不能用「合計 20° 以上」擋；頭部範圍夾掉太多、或名稱不認得才擋。對話姿勢多低都沒關係。"""
    r = make(return_home=True, dock_align=True)
    talk_pose(r, -16, 0)
    r.check_out.update(look_pose="look_up", dock_look_pose=dock)
    if limit is not None:
        lim = r.core.arbiter.limits.head_range
        lim["head_pitch"] = (math.radians(limit), lim["head_pitch"][1])
    eid = r.arrive()
    r.caller.end("answered")
    r.go(8)
    assert len(r.procs) == (2 if goes else 1)
    if goes:
        assert "look_pose" not in r.launcher.r["outcome"]
    else:
        result, _, out = r.end(eid)
        assert (result, out["returned"], out["return_reason"]) == ("completed", "stayed", "dock_pose_unavailable")


def test_dock_pose_is_judged_by_itself_not_by_the_pose_used_on_the_way(make):
    r = make(return_home=True, dock_align=True)
    talk_pose(r, -16, 0)
    r.check_out["dock_look_pose"] = "look_up"  # 路上沒說用哪個姿勢＝對話姿勢，很低
    r.arrive()
    r.caller.end("answered")
    r.go(8)
    assert len(r.procs) == 2 and r.launcher.r["outcome"]["look_pose"] == "too_low"  # 路上看不到只是記下來


@pytest.mark.parametrize("cfg", [{"find_tags": True}, {"dock_align": True}])
@pytest.mark.parametrize("look,tag_check,goes", [
    ("look_up", {"ok": True}, True), (None, {"ok": True}, False), (None, {"ok": False}, True), (None, None, True), (None, "ok", True),
    (None, {"ok": 1}, True), (None, {"ok": "true"}, True)])
def test_way_back_that_only_works_with_tags_needs_a_high_enough_look(make, cfg, look, tag_check, goes):
    """只算里程過不了、靠路上的標籤才過：抬頭看不到標籤就不出發。只算里程就過的照走。"""
    r = make(return_home=True, **cfg)
    talk_pose(r, -16, 0)
    r.check_out.update(dock_look_pose="dock_look", tag_check=tag_check, **({"look_pose": look} if look else {}))
    eid = r.arrive()
    r.caller.end("answered")
    r.go(8)
    assert len(r.procs) == (2 if goes else 1)
    if not goes:
        assert r.end(eid)[2]["return_reason"] == "look_pose_too_low"


@pytest.mark.parametrize("cfg,noted", [({"find_tags": True}, True), ({"door_look": True}, True), ({}, False), ({"dock_align": True}, False)])
def test_helpers_with_a_low_look_are_noted_but_do_not_stop_the_trip(make, caplog, cfg, noted):
    r = make(return_home=True, **cfg)
    talk_pose(r, -16, 0)
    r.depart()
    assert (r.launcher.r["outcome"].get("look_pose") == "too_low") is noted
    assert len([x for x in caplog.records if "看不到標籤或門口" in x.getMessage()]) == int(noted)


def test_low_look_with_everything_on_blocks_only_the_way_back(make):
    r = make(return_home=True, find_tags=True, door_look=True, dock_align=True)
    talk_pose(r, -16, 0)
    eid = r.arrive()
    r.caller.end("answered")
    r.go(8)
    assert len(r.procs) == 1 and r.end(eid)[2]["return_reason"] == "look_pose_too_low"


def test_finding_tags_with_a_low_look_does_not_stop_the_way_back(make, caplog):
    r = make(return_home=True, find_tags=True)
    talk_pose(r, -16, 0)
    r.arrive()
    r.caller.end("answered")
    r.go(8)
    assert len(r.procs) == 2 and r.launcher.r["outcome"]["look_pose"] == "too_low"
    assert len([x for x in caplog.records if "看不到標籤或門口" in x.getMessage()]) == 1  # 兩段只記一次


def test_door_look_alone_does_not_matter_on_the_way_back(make):
    r = make(return_home=True, door_look=True)
    r.arrive()
    talk_pose(r, -16, 0)
    r.launcher.r["outcome"].pop("look_pose", None)
    r.caller.end("answered")
    r.go(8)
    assert len(r.procs) == 2 and "look_pose" not in r.launcher.r["outcome"]


# ------------------------------------------------------------------ 真的子行程（假的 tapgo）
FAKE_TAPGO = """
import json, sys
mode = sys.argv[1]
if mode == "crash":
    sys.exit(3)
sys.stdin.read()  # 等 stdin 被關
print(json.dumps({"type": "result", "ok": False, "reason": "cancelled", "cause": "console_gone",
                  "errand": {"leg": "go", "code": "stopped", "call": "none", "door": None, "near": None}}), flush=True)
"""


@pytest.mark.parametrize("mode,reason", [("crash", "nav_exited"), ("wait", "cancelled")])
def test_real_subprocess_is_collected(make, tmp_path, mode, reason):
    import time

    r = make()
    script = tmp_path / "fake_tapgo.py"
    script.write_text(FAKE_TAPGO)
    procs = []

    def spawn(cmd, env=None):
        procs.append(vm.default_spawn([sys.executable, str(script), mode]))
        return procs[-1]

    r.core.missions.spawn = spawn
    eid = r.book_now()
    for _ in range(60):
        r.go(0.5)
        if procs:
            break
    if mode == "wait":
        r.beat()
        r.svc.handle("errand-cancel", {"id": eid})
    end = time.monotonic() + 20
    while r.launcher.r is not None and time.monotonic() < end:
        r.run(0.02)
        time.sleep(0.01)
    r.go(0.5)
    assert r.end(eid)[1] == reason and procs[0].p.wait(timeout=10) is not None
