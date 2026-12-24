"""叫人與聽回答（`errand_call.LocalCaller`，ADR-0035 §5～§7）。

前半：假時鐘＋假的 duck-voice（回覆由測試決定，經真的 `PerceptInput.feed`）。後半：**真的 D 線程式**（`robot/audio` 的
`VoiceService`）走真的 UDP，麥克風、喇叭、關鍵詞引擎是假的，音檔是合成的佔位檔。全部是 mock 等級：沒有出聲、沒有真人、沒有上 Pi。"""
import asyncio
import json
import socket
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from conftest import ROOT
from test_errand_launch import Parser, Refused, _args
from test_errand_launch import Rig as LaunchRig
from test_voice_mission import FakeVoice

from duckd import __main__ as main_mod
from duckd import errand_call as ec
from duckd import errand_launch as el
from duckd.errand_call import LocalCaller
from duckd.percept import PerceptInput, parse_call_msg
from duckd.voice_out import PresenceRelay

REQ = {"errand_id": "e_1", "place": "room_a", "where": "inside", "times": 3, "interval_s": 30.0}
ANSWER = {"keyword_id": "ANSWER_QILAILE", "n": 1, "t_ms": 5}


class CallVoice(FakeVoice):
    """假的 duck-voice：心跳就回 ack；`say` 決定 call_say 的回覆（狀態、原因），一秒後補 done。"""

    def __init__(self, clock, feed):
        super().__init__()
        self.clock, self.feed = clock, feed
        self.sent, self.ack = [], {"listening": True, "reason": None, "answer": None}
        self.ready = {"ready": True, "reason": None, "clip_mock": False}
        self.say = lambda n: ("started", None)
        self.pending = []

    def emit(self, **m):
        self.feed(json.dumps({"v": 1, **m}).encode())

    def call(self, msg):
        self.sent.append((round(self.clock(), 2), msg))
        kind = msg["kind"]
        if kind == "call_ready" and self.ready is not None:
            self.emit(kind="call_ready_result", req=msg["req"], **self.ready)
        elif kind == "call" and msg["active"] and self.ack is not None:
            self.emit(kind="call_ack", id=msg["id"], n=msg["n"], **self.ack)
        elif kind == "call_say":
            got = self.say(msg["n"])
            if got is not None:
                self.emit(kind="call_say_result", id=msg["id"], n=msg["n"], status=got[0], reason=got[1])
                if got[0] == "started":
                    self.pending.append((self.clock() + 1.0, msg))
        return True

    def tick(self):
        for item in [p for p in self.pending if p[0] <= self.clock()]:
            self.pending.remove(item)
            self.emit(kind="call_say_result", id=item[1]["id"], n=item[1]["n"], status="done", reason=None)

    def says(self):
        return [(t, m["n"]) for t, m in self.sent if m["kind"] == "call_say"]


class Bench:
    def __init__(self):
        self.t = 100.0
        self.p = PerceptInput(lambda: self.t)
        self.v = CallVoice(lambda: self.t, self.p.feed)
        self.c = LocalCaller(SimpleNamespace(percept=self.p, voice=self.v))

    def run(self, seconds):
        for _ in range(round(seconds / 0.02)):
            self.v.tick()
            self.c.step(self.t)
            self.t += 0.02

    def start(self, **kw):
        self.run(0.1)
        self.v.sent.clear()
        self.t0 = self.t
        self.c.start({**REQ, **kw})

    def result(self):
        st = self.c.poll(True)
        return (st["phase"], st["result"], st["calls"]) if st["phase"] == "ended" else (st["phase"], None, st["calls"])


@pytest.fixture
def b():
    return Bench()


# ------------------------------------------------------------------ 能不能叫
def test_ready_needs_a_fresh_positive_answer(b):
    assert b.c.ready() == "busy"  # 還沒問到：在時間窗內等
    b.run(0.1)
    assert b.c.ready() is None
    b.v.ready = None  # duck-voice 不見了
    b.run(ec.READY_MAX_AGE_S - 1)
    assert b.c.ready() is None
    b.run(6)
    assert b.c.ready() == "call_voice_silent"


def test_voice_service_that_never_answers_is_not_ready(b):
    b.v.ready = None
    b.run(5)
    assert b.c.ready() == "busy"
    b.run(12)
    assert b.c.ready() == "call_voice_silent"


@pytest.mark.parametrize("reply,why", [
    ({"ready": False, "reason": "clip_missing", "clip_mock": False}, "call_clip_missing"),
    ({"ready": False, "reason": "disabled", "clip_mock": False}, "call_disabled"),
    ({"ready": False, "reason": None, "clip_mock": False}, "call_not_ready"),
    ({"ready": True, "reason": None, "clip_mock": True}, "call_clip_mock"),
])
def test_not_ready_reasons(b, reply, why):
    b.v.ready = reply
    b.run(0.1)
    assert b.c.ready() == why
    b.v.ready = {"ready": True, "reason": None, "clip_mock": False}
    b.run(5.1)
    assert b.c.ready() is None


def test_late_ready_answer_does_not_count(b):
    b.run(0.1)
    b.v.ready = None
    for _ in range(5):
        b.run(5)
        b.v.emit(kind="call_ready_result", req="r1", ready=True, reason=None, clip_mock=False)
    b.run(0.1)
    assert b.c.ready() == "call_voice_silent"


# ------------------------------------------------------------------ 次數、間隔、結果
def test_three_calls_thirty_seconds_apart_then_no_answer(b):
    b.start(where="at_door")
    b.run(100)
    assert b.result() == ("ended", "no_answer", 3)
    times = [t for t, _ in b.v.says()]
    assert [n for _, n in b.v.says()] == [1, 2, 3]
    assert [y - x for x, y in zip(times, times[1:])] == pytest.approx([31, 31], abs=0.2)  # 播 1 s＋聽 30 s
    assert {m["where"] for _, m in b.v.sent if m["kind"] == "call_say"} == {"at_door"}
    beats = [(t, m) for t, m in b.v.sent if m["kind"] == "call"]
    assert max(y[0] - x[0] for x, y in zip(beats, beats[1:])) <= 0.6 and beats[0][1]["n"] == 1  # 不送 n 0
    assert beats[-1][1]["active"] is False
    assert not any("room" in json.dumps(m) for _, m in b.v.sent)  # 連地點都不送


def test_answer_stops_calling_at_once(b):
    b.start()
    b.run(5)
    b.v.emit(kind="call_ack", id="e_1", n=1, listening=True, reason=None, answer=ANSWER)
    b.run(0.02)
    assert b.result() == ("ended", "answered", 1) and b.v.sent[-1][1] == {"kind": "call", "id": "e_1", "active": False}
    n = len(b.v.says())
    b.run(60)
    assert len(b.v.says()) == n == 1


def test_answer_in_a_heartbeat_reply_is_enough_when_the_first_one_is_lost(b):
    b.start()
    b.run(5)
    b.v.ack = {**b.v.ack, "answer": ANSWER}
    b.run(0.6)
    assert b.result()[1] == "answered"


def test_answer_before_any_sound_is_cleared_not_counted(b):
    b.v.say = lambda n: None
    b.v.ack = {**b.v.ack, "answer": ANSWER}
    b.start()
    b.run(0.1)
    assert b.result()[0] == "calling" and any(m.get("active") is False for _, m in b.v.sent)
    b.v.ack = {**b.v.ack, "answer": None}
    b.v.say = lambda n: ("started", None)
    b.run(100)
    assert b.result() == ("ended", "no_answer", 3)


def answer(b, n=1):
    b.v.emit(kind="call_ack", id="e_1", n=n, listening=True, reason=None, answer={**ANSWER, "n": n})


def test_answer_without_any_finished_playback_does_not_count(b):
    """喇叭卡住：先回 started，後來才 failed。這時的「回答」不是在回答鴨子（#409 審查）。"""
    b.v.say = lambda n: None
    b.start()
    for n in (1, 2, 3):
        while not b.v.says() or b.v.says()[-1][1] != n:
            b.run(0.1)
        b.v.emit(kind="call_say_result", id="e_1", n=n, status="started", reason=None)
        b.run(0.5)
        answer(b, n)  # 還沒播完
        b.run(0.1)
        assert b.result() == ("calling", None, 0) and any(m.get("active") is False for _, m in b.v.sent)
        b.v.emit(kind="call_say_result", id="e_1", n=n, status="failed", reason="playback_timeout")
        b.run(5)
        answer(b, n)  # 失敗之後
        b.run(0.1)
        assert b.result() == ("calling", None, 0)
    b.run(31)
    assert b.result() == ("ended", "not_played", 0)


def test_answer_counts_when_an_earlier_call_was_played(b):
    b.start()
    b.run(5)
    b.v.say = lambda n: ("failed", "playback_error")
    b.run(30)
    assert b.v.says()[-1][1] == 2
    answer(b, 2)
    b.run(0.02)
    assert b.result() == ("ended", "answered", 1)


def test_only_one_of_three_played_is_no_answer_with_the_real_count(b):
    b.start()
    b.run(5)
    b.v.say = lambda n: ("failed", "playback_error")
    b.run(80)
    assert b.result() == ("ended", "no_answer", 1)


def test_answer_for_another_errand_is_ignored(b):
    b.start()
    b.run(5)
    b.v.emit(kind="call_ack", id="e_0", n=1, listening=True, reason=None, answer=ANSWER)
    b.run(0.1)
    assert b.result()[0] == "calling"


# ------------------------------------------------------------------ 沒在聽
@pytest.mark.parametrize("ack", [{"listening": False, "reason": "no_mic", "answer": None}, None])
def test_not_listening_is_not_reported_as_no_answer(b, ack):
    b.start()
    b.run(20)
    b.v.ack = ack
    b.run(ec.DEAF_MAX_S + 2.5)
    b.v.ack = {"listening": True, "reason": None, "answer": None}
    b.run(80)
    assert b.result() == ("ended", "not_listening", 3)


def test_short_gaps_and_own_sound_still_count_as_listening(b):
    b.start()
    b.run(3)
    b.v.ack = {"listening": False, "reason": "self_playback", "answer": None}
    b.run(20)
    b.v.ack = {"listening": False, "reason": "starting", "answer": None}
    b.run(5)
    b.v.ack = {"listening": True, "reason": None, "answer": None}
    b.run(80)
    assert b.result()[1] == "no_answer"


# ------------------------------------------------------------------ 播不出來
def test_nothing_played(b):
    b.v.say = lambda n: ("failed", "playback_error")
    b.start()
    b.run(ec.START_WAIT_S * 3 + 1)
    assert b.result() == ("ended", "not_played", 0)
    says = b.v.says()
    assert {n for _, n in says} == {1, 2, 3} and min(y[0] - x[0] for x, y in zip(says, says[1:])) >= 1.9


def test_silence_before_start_is_waited_for_and_not_replayed(b):
    b.v.say = lambda n: None
    b.start()
    b.run(8)
    assert b.result()[0] == "calling" and {n for _, n in b.v.says()} == {1}
    b.v.emit(kind="call_say_result", id="e_1", n=1, status="started", reason=None)
    b.run(1)
    n = len(b.v.says())
    b.v.emit(kind="call_say_result", id="e_1", n=1, status="done", reason=None)
    b.run(28)
    assert len(b.v.says()) == n and b.result() == ("calling", None, 1)


def test_late_start_goes_back_instead_of_calling_twice(b):
    b.v.say = lambda n: None
    b.start()
    b.run(ec.START_WAIT_S + 1)
    assert b.v.says()[-1][1] == 2
    b.v.emit(kind="call_say_result", id="e_1", n=1, status="started", reason=None)
    b.run(1)
    b.v.emit(kind="call_say_result", id="e_1", n=1, status="done", reason=None)
    k = len(b.v.says())
    b.run(29)
    assert len(b.v.says()) == k
    b.run(2)
    assert b.v.says()[-1][1] == 2 and len(b.v.says()) > k


def test_failure_after_the_sound_started_is_not_replayed(b):
    b.start()
    b.v.say = lambda n: None
    b.run(0.1)
    b.v.emit(kind="call_say_result", id="e_1", n=1, status="started", reason=None)
    b.run(0.5)
    b.v.emit(kind="call_say_result", id="e_1", n=1, status="failed", reason="playback_error")
    k = len(b.v.says())
    b.run(29)
    assert len(b.v.says()) == k and b.result() == ("calling", None, 0)
    b.v.say = lambda n: ("started", None)
    b.run(1.5)
    assert b.v.says()[-1][1] == 2  # 從失敗那一刻起聽 30 s
    b.run(80)
    assert b.result() == ("ended", "no_answer", 2)


def test_blocked_speaker_says_started_but_never_plays(b):
    """喇叭卡住（D 線 #408）：馬上回 started，8 秒後才 failed。沒有一次播完就不能算有叫到。"""
    due = []
    b.v.say = lambda n: due.append((b.t + 8.0, n))
    b.start()
    for _ in range(130):
        b.run(1)
        for t, n in [d for d in due if d[0] - 7.9 <= b.t]:
            b.v.emit(kind="call_say_result", id="e_1", n=n, status="started", reason=None)
            if t <= b.t:
                due.remove((t, n))
                b.v.emit(kind="call_say_result", id="e_1", n=n, status="failed", reason="playback_timeout")
    assert b.result() == ("ended", "not_played", 0)
    first = {}
    for t, n in b.v.says():
        first.setdefault(n, t)
    assert [first[2] - first[1], first[3] - first[2]] == pytest.approx([39, 39], abs=2)  # 8 s＋聽 30 s，不是等滿 10 s 再聽


def test_start_without_done_moves_on(b):
    b.start()
    b.v.say = lambda n: None
    b.run(0.1)
    b.v.emit(kind="call_say_result", id="e_1", n=1, status="started", reason=None)
    b.run(ec.DONE_WAIT_S + 29)
    assert {n for _, n in b.v.says()} == {1}
    b.run(3)
    assert b.v.says()[-1][1] == 2


def test_nothing_is_said_before_the_heartbeat_is_accepted(b):
    b.v.ack = None
    b.start()
    b.run(5)
    assert b.v.says() == []


# ------------------------------------------------------------------ 對話中暫停
def test_conversation_pauses_and_continues(b):
    b.start()
    b.run(11)  # 播完 1 s、聽了 10 s
    b.v.ack = {"listening": False, "reason": "conversation", "answer": None}
    b.run(60)
    assert b.v.says() == [(b.v.says()[0][0], 1)]
    beats = [t for t, m in b.v.sent if m["kind"] == "call" and m["active"]]
    assert max(y - x for x, y in zip(beats, beats[1:])) <= 0.6  # 心跳照送
    b.v.ack = {"listening": True, "reason": None, "answer": None}
    b.run(ec.RESUME_S + 18)
    assert len(b.v.says()) == 1
    b.run(4)  # 剩下的 20 s 聽完才叫第二次
    assert [n for _, n in b.v.says()] == [1, 2]
    b.run(70)
    assert b.result() == ("ended", "no_answer", 3)  # 對話的時間不算「沒在聽」
    assert b.c.poll(True)["paused_s"] == pytest.approx(65, abs=1.5)


def test_call_cut_off_by_a_conversation_is_said_again_afterwards(b):
    b.start()
    b.v.say = lambda n: None
    b.run(0.1)
    b.v.emit(kind="call_say_result", id="e_1", n=1, status="started", reason=None)
    b.run(0.3)
    b.v.ack = {"listening": False, "reason": "conversation", "answer": None}
    b.v.emit(kind="call_say_result", id="e_1", n=1, status="failed", reason="conversation")
    k = len(b.v.says())
    b.run(20)
    assert len(b.v.says()) == k
    b.v.ack = {"listening": True, "reason": None, "answer": None}
    b.v.say = lambda n: ("started", None)
    b.run(ec.RESUME_S - 1)
    assert len(b.v.says()) == k
    b.run(2.5)
    assert len(b.v.says()) == k + 1 and b.v.says()[-1][1] == 1


def test_very_long_conversation_ends_the_calling(b):
    b.start()
    b.run(3)
    b.v.ack = {"listening": False, "reason": "conversation", "answer": None}
    b.run(ec.PAUSE_MAX_S + 2)
    assert b.result() == ("ended", "interrupted", 1)


def test_voice_service_dying_in_a_conversation_does_not_pause_forever(b):
    b.start()
    b.run(3)
    b.v.ack = {"listening": False, "reason": "conversation", "answer": None}
    b.run(2)
    b.v.ack = None
    b.run(150)
    assert b.result()[:2] == ("ended", "not_listening")


# ------------------------------------------------------------------ 停下、格式
def test_stop_is_immediate_and_repeatable(b):
    b.start()
    b.run(3)
    b.c.stop("local_voice")
    b.c.stop("local_voice")
    assert b.v.sent[-1][1]["active"] is False
    k = len(b.v.sent)
    b.run(3)
    assert all(m["kind"] == "call_ready" for _, m in b.v.sent[k:])


@pytest.mark.parametrize("bad", [
    {"kind": "call_ack", "id": "e_1", "n": 4, "listening": True}, {"kind": "call_ack", "id": "e_1", "n": True, "listening": True},
    {"kind": "call_ack", "id": "e_1", "n": 1, "listening": 1}, {"kind": "call_ack", "id": "e 1", "n": 1, "listening": True},
    {"kind": "call_ack", "id": "e_1", "n": 1, "listening": True, "answer": "yes"},
    {"kind": "call_ack", "id": "e_1", "n": 1, "listening": True, "answer": {"keyword_id": "有 人"}},
    {"kind": "call_ack", "id": "e_1", "n": 1, "listening": False, "reason": "a b"},
    {"kind": "call_say_result", "id": "e_1", "n": 1, "status": "ok"}, {"kind": "call_say_result", "id": None, "n": 1, "status": "done"},
    {"kind": "call_ready_result", "req": "r1", "ready": "yes", "clip_mock": False}, {"kind": "call_ready_result", "req": "r1", "ready": True},
])
def test_malformed_replies_are_dropped(bad):
    assert parse_call_msg(json.dumps({"v": 1, **bad}).encode()) is None
    p = PerceptInput(lambda: 0.0)
    p.feed(json.dumps({"v": 1, **bad}).encode())
    assert p.dropped == 1 and p.take_call_msgs() == []


# ------------------------------------------------------------------ 接上出發流程
def launch_rig(tmp_path, ready=None, **kw):
    r = LaunchRig(tmp_path, caller=LocalCaller, **kw)
    v = CallVoice(lambda: r.h.t, r.p.feed)
    v.percept = r.p
    if ready is not None:
        v.ready = ready
    r.core.voice = r.voice = v
    return r


def go(r, seconds):
    for _ in range(round(seconds / 0.5)):
        r.voice.tick()
        r.go(0.5)


def arrive(r, call="inside", code="arrived"):
    go(r, 1)
    eid = r.depart()
    r.result("go", code, ok=code == "arrived", call=call, near="room_a")
    go(r, 1)
    assert r.launcher.r["stage"] == "calling"
    return eid


def test_missing_clip_is_known_before_departure(tmp_path):
    r = launch_rig(tmp_path, ready={"ready": False, "reason": "clip_missing", "clip_mock": False})
    go(r, 1)
    eid = r.book_now()
    go(r, 1)
    assert r.end(eid)[:2] == ("failed", "call_clip_missing") and not r.core.engaged and not r.procs and not r.checks
    assert r.errand(eid)["used"] is False and r.voice.says() == []


def test_due_right_after_startup_waits_for_the_first_answer(tmp_path):
    r = launch_rig(tmp_path)
    r.voice.ready = None
    eid = r.book_now()
    go(r, 3)
    assert r.errand(eid)["state"] == "active"
    r.voice.ready = {"ready": True, "reason": None, "clip_mock": False}
    go(r, 3)
    assert r.errand(eid)["state"] == "preparing"


def test_door_closed_calls_three_times_at_the_door_and_stop_phrase_keeps_working(tmp_path):
    r = launch_rig(tmp_path)
    eid = arrive(r, "at_door", "door_closed")
    beats = len(r.voice.missions)
    go(r, 40)
    assert {m["where"] for _, m in r.voice.sent if m["kind"] == "call_say"} == {"at_door"}
    assert len([m for m in r.voice.missions[beats:] if m[1]]) > 60 and r.core.missions.listen["listening"]  # 停止句一直在聽
    go(r, 60)
    result, _, out = r.end(eid)
    assert (result, out["answer"], out["calls"], out["returned"]) == ("completed", "no_answer", 3, "stayed")


def test_stop_phrase_while_calling_silences_the_voice(tmp_path):
    r = launch_rig(tmp_path)
    eid = arrive(r)
    r.core.missions.on_stop_phrase({"mission_id": f"{eid}_return", "keyword_id": "STOP_1", "t_ms": 1}, r.h.t)
    assert [m for _, m in r.voice.sent if m["kind"] == "call"][-1]["active"] is False
    go(r, 1)
    assert r.end(eid)[:2] == ("failed", "local_voice")


@pytest.mark.parametrize("setup,reason,answer", [
    (lambda v: setattr(v, "ack", {"listening": False, "reason": "no_mic", "answer": None}), "call_not_listening", "not_listening"),
    (lambda v: setattr(v, "say", lambda n: ("failed", "playback_error")), "call_not_played", "not_played"),
])
def test_results_that_are_not_a_completed_call(tmp_path, setup, reason, answer):
    r = launch_rig(tmp_path, return_home=True)
    setup(r.voice)
    eid = arrive(r)
    go(r, 110)
    result, why, out = r.end(eid)
    assert (result, why, out["answer"]) == ("failed", reason, answer) and len(r.procs) == 1  # 不回程


def test_long_conversation_is_not_a_timeout_by_the_launcher(tmp_path):
    r = launch_rig(tmp_path)
    eid = arrive(r)
    r.voice.ack = {"listening": False, "reason": "conversation", "answer": None}
    go(r, 250)
    r.voice.ack = {"listening": True, "reason": None, "answer": None}
    go(r, 100)
    assert r.end(eid)[0] == "completed"


def test_long_conversation_is_interrupted(tmp_path):
    r = launch_rig(tmp_path)
    eid = arrive(r)
    r.voice.ack = {"listening": False, "reason": "conversation", "answer": None}
    go(r, ec.PAUSE_MAX_S + 5)
    result, why, out = r.end(eid)
    assert (result, why, out["returned"]) == ("failed", "call_interrupted", "stayed")


@pytest.mark.parametrize("stage", ["idle", "calling"])
def test_caller_errors_do_not_reach_the_control_loop(tmp_path, monkeypatch, stage):
    r = launch_rig(tmp_path)
    eid = arrive(r) if stage == "calling" else None
    monkeypatch.setattr(r.caller, "step", lambda now: 1 / 0)
    steps = []
    r.tracks.step = steps.append
    go(r, 1)
    assert len(steps) >= 48
    if eid:
        assert r.end(eid)[:2] == ("failed", "call_not_played")


def test_ready_answer_expiring_just_before_departure_does_not_drive(tmp_path):
    r = launch_rig(tmp_path)
    go(r, 1)
    eid = r.book_now()
    r.svc.step()
    r.ms += 10
    r.svc.step()
    r.voice.ready = None  # duck-voice 在準備時不見了
    for _ in range(1000):
        r.run(0.02)
        if r.launcher.r["ready"]:
            break
    assert r.launcher.r["ready"] and r.caller.ready() is None
    r.caller._ready = (r.h.t - ec.READY_MAX_AGE_S - 0.1, None)
    r.launcher.depart({"id": eid})
    assert not r.procs and r.launcher.r is None
    go(r, 1)
    assert r.end(eid)[:2] == ("failed", "call_voice_silent") and r.voice.says() == []


@pytest.mark.parametrize("setup,reason", [
    (lambda r: setattr(r.tracks, "tilt_problem", lambda now, s: ("tilt", "x")), "tilt"),
    (lambda r: setattr(r.core, "read_throttled", lambda: 0x1), "low_voltage"),
    (lambda r: setattr(r.tracks, "owner_view", lambda now: {"source": "operator"}), "operator_took_over"),
    (lambda r: r.svc.stop(), "duckd_stopping"),
])
def test_everything_that_ends_the_run_also_silences_the_voice(tmp_path, setup, reason):
    r = launch_rig(tmp_path, return_home=True)
    eid = arrive(r)
    assert r.caller.c is not None
    setup(r)
    r.run(3)
    assert r.launcher.r is None and r.caller.c is None and len(r.procs) == 1  # 不回程
    assert r.launcher.poll(eid)["reason"] == reason
    calls = [m for _, m in r.voice.sent if m["kind"] != "call_ready"]
    assert calls[-1] == {"kind": "call", "id": eid, "active": False}


def test_caller_errors_while_idle_are_logged_but_not_every_tick(tmp_path, monkeypatch, caplog):
    r = launch_rig(tmp_path)
    monkeypatch.setattr(r.caller, "step", lambda now: 1 / 0)
    r.run(el.CALLER_LOG_EVERY_S - 1)
    logged = lambda: [x for x in caplog.records if "叫人的程式出錯" in x.getMessage() and x.exc_info]  # noqa: E731
    assert len(logged()) == 1
    r.run(2)
    assert len(logged()) == 2


@pytest.mark.parametrize("paused,limit", [(1e9, 480), (float("inf"), 480), (-1e9, 180), (60.0, 240)])
def test_reported_pause_cannot_stretch_the_time_limit_forever(tmp_path, paused, limit):
    assert el.CALL_PAUSE_MAX_S == ec.PAUSE_MAX_S
    r = LaunchRig(tmp_path)
    eid = r.arrive()
    r.caller.st = {"phase": "calling", "calls": 1, "paused_s": paused}
    r.go(limit - 5)
    assert r.launcher.r is not None
    r.go(10)
    assert r.end(eid)[:2] == ("failed", "call_timeout")


CALL_FLAGS = ("errands", "nav_places", "nav_front_camera", "errand_launch", "errand_call")


@pytest.mark.parametrize("args", [
    _args("errand_call"), _args("errands", "nav_places", "errand_call"),
    SimpleNamespace(**{**vars(_args(*CALL_FLAGS)), "voice_port": 0}), _args(*CALL_FLAGS, "no_percept"),
])
def test_errand_call_flag_needs_its_prerequisites(args):
    with pytest.raises(Refused, match="--errand-call"):
        main_mod.check_errand_args(Parser(), args)


def test_errand_call_flag_builds_the_caller_only_when_given():
    main_mod.check_errand_args(Parser(), _args(*CALL_FLAGS))
    assert isinstance(main_mod.errand_caller(None, _args(*CALL_FLAGS)), LocalCaller)
    assert main_mod.errand_caller(None, _args(*CALL_FLAGS[:-1])) is None


def test_budget_covers_the_slowest_calling():
    slow = el.CALL_TIMES * (ec.START_WAIT_S + ec.DONE_WAIT_S + el.CALL_INTERVAL_S)
    assert ec.START_WAIT_S + ec.DONE_WAIT_S == el.CALL_SAY_MAX_S and slow < el.CALL_TIMES * (el.CALL_INTERVAL_S + el.CALL_SAY_MAX_S) + el.CALL_GRACE_S


# ------------------------------------------------------------------ 契約：真的 D 線程式
AUDIO = ROOT.parent / "audio"


class Service:
    """在另一條執行緒跑真的 `VoiceService`；麥克風、喇叭、關鍵詞引擎是假的。"""

    def __init__(self, tmp_path, monkeypatch, percept_port, clip, call_out=True):
        np = pytest.importorskip("numpy")
        monkeypatch.syspath_prepend(str(AUDIO))
        from duck_audio import kws
        from duck_audio import voice_service as vs
        from duck_audio.playback import CaptureSink, PlaybackError

        made = self.engines = {}
        speakers = self.speakers = []

        class Engine:
            def __init__(self, cfg, spotter):
                self.fire = None
                made[cfg.entries[0]["id"].split("_")[0]] = self

            def reset(self):
                pass

            def accept(self, chunk, quiet=None):
                kid, self.fire = self.fire, None
                return [kws.WakeEvent(kid, 0.0)] if kid else []

            def group_of(self, k):
                return k

        class Mic:
            def __init__(self, *a, **kw):
                pass

            def read(self):
                time.sleep(0.02)
                return np.zeros((320, 2), np.float32)

            def close(self):
                pass

        class Speaker(CaptureSink):
            def __init__(self):
                super().__init__()
                self.killed = threading.Event()
                speakers.append(self)

            def write(self, pcm):
                if self.killed.wait(0.05):
                    raise PlaybackError("被停掉")
                super().write(pcm)

            def abort(self):
                self.killed.set()

        monkeypatch.setattr(vs, "WakeEngine", Engine)
        monkeypatch.setattr(kws, "build_spotter", lambda cfg, models_dir=None: None)
        monkeypatch.setattr(vs, "ArecordSource", Mic)
        d = tmp_path / "voice_settings"
        d.mkdir()
        (d / "settings.json").write_text(json.dumps({"schema": 1, "revision": 1, "values": {}}), encoding="utf-8")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.svc = vs.VoiceService("ws://127.0.0.1:9/duck-voice", d, mode="wake", speaker="null", wake_udp=("127.0.0.1", percept_port),
                                   control_udp=("127.0.0.1", self.port), call_out=call_out, call_clip=clip)
        monkeypatch.setattr(self.svc, "_probe_mic", lambda: (None, None))
        self.svc._sink = Speaker
        self.thread = threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True)
        self.thread.start()
        end = time.monotonic() + 10
        while self.svc._control_transport is None or self.svc.mic_status != "on":
            assert time.monotonic() < end and self.thread.is_alive(), "duck-voice 沒有起來"
            time.sleep(0.02)

    async def _main(self):
        task = asyncio.ensure_future(self.svc.run())
        self.quit = asyncio.Event()
        self.loop = asyncio.get_running_loop()
        await self.quit.wait()
        self.svc.stop.set()
        self.svc._abort_call("stopped")
        task.cancel()

    def close(self):
        self.loop.call_soon_threadsafe(self.quit.set)
        self.thread.join(timeout=5)


@pytest.fixture
def real(tmp_path, monkeypatch):
    made = []

    def build(clip="fixture", call_out=True):
        p = PerceptInput(time.monotonic, ("127.0.0.1", 0))
        p.start()
        path = AUDIO / "fixtures" / "call_qichuangle_synthetic_fixture.wav" if clip == "fixture" else clip
        s = Service(tmp_path, monkeypatch, p._sock.getsockname()[1], path, call_out)
        v = PresenceRelay(("127.0.0.1", s.port))
        c = LocalCaller(SimpleNamespace(percept=p, voice=v))
        made.append((s, p, v))
        return s, c, v

    yield build
    for s, p, v in made:
        s.close()
        p.stop()
        v.close()


def spin(c, cond, timeout=15.0):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "等太久"
        c.step(time.monotonic())
        time.sleep(0.01)


def test_contract_missing_clip_is_not_ready(real):
    """D 線現在的預設：正式音檔還沒有。正式音檔放進來之後，這一段會失敗，要改成檢查 `ready()` 是 None。"""
    _, c, _ = real(clip=None)
    spin(c, lambda: c.ready() != "busy")
    assert c.ready() == "call_clip_missing"


def test_contract_without_call_out_is_not_ready(real):
    _, c, _ = real(clip=None, call_out=False)
    spin(c, lambda: c.ready() != "busy")
    assert c.ready() == "call_disabled"


def test_contract_synthetic_clip_is_never_used_for_a_real_errand(real):
    _, c, _ = real()
    spin(c, lambda: c.ready() != "busy")
    assert c.ready() == "call_clip_mock"


def test_contract_three_calls_without_an_answer(real):
    s, c, _ = real()
    c.start({**REQ, "interval_s": 1.5})
    spin(c, lambda: c.c is None, 25)
    assert c.poll(True)["result"] == "no_answer" and c.poll(True)["calls"] == 3 and len(s.speakers) == 3


def test_contract_answer_ends_the_calling(real):
    s, c, _ = real()
    c.start({**REQ, "interval_s": 10.0})
    spin(c, lambda: c.c["phase"] == "listen" and c.c["ack"]["listening"])
    s.engines["ANSWER"].fire = "ANSWER_QILAILE"
    spin(c, lambda: c.c is None, 2)
    assert c.poll(True)["result"] == "answered" and len(s.speakers) == 1
    t = time.monotonic()
    while s.svc.answer_on.is_set():  # 結束就不再聽
        assert time.monotonic() - t < 1
        time.sleep(0.01)


def test_contract_conversation_pauses_then_the_same_call_is_repeated(real, monkeypatch):
    monkeypatch.setattr(ec, "RESUME_S", 0.3)
    s, c, v = real()
    c.start({**REQ, "interval_s": 10.0})
    spin(c, lambda: 1 in c.c["started"])
    v.presence("listening", time.monotonic())
    spin(c, lambda: c.c["talk"] and 1 not in c.c["started"], 3)
    assert s.speakers[0].killed.is_set()
    k = time.monotonic()
    spin(c, lambda: time.monotonic() - k > 1.0)
    assert len(s.speakers) == 1
    v.presence("idle", time.monotonic())
    spin(c, lambda: 1 in c.c["done"], 8)
    assert len(s.speakers) == 2


def test_contract_stop_cuts_the_sound(real):
    s, c, _ = real()
    c.start(REQ)
    spin(c, lambda: 1 in c.c["started"])
    c.stop("local_voice")
    assert s.speakers[0].killed.wait(1.0)
