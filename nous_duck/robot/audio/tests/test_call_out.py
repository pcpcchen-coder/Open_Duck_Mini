"""ADR-0035 §5～§7：叫人起床——叫人心跳、播本機句、聽回答。

假 duckd（真的 UDP）＋假麥克風＋假 KWS 引擎＋假喇叭；有模型時另跑真的引擎吃合成語音（**不是辨識率**）。
沒有一項是真人漏聽率、誤認次數或喇叭音量的驗證。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
from dataclasses import replace
import time
from pathlib import Path

import numpy as np
import pytest
from test_stop_phrase import EXPIRE_S, Duckd, _free_port, _have_runtime, _until
from test_stop_phrase import _hold as _hold_msgs

from duck_audio import call_out as co
from duck_audio import kws
from duck_audio import stop_phrase as sp
from duck_audio import voice_service as vs
from duck_audio.call_out import CallConfig, CallInputs, CallListen, ClipError
from duck_audio.kws import AUDIO_ROOT, KWS_RATE, WakeConfig, WakeEngine, WakeEvent
from duck_audio.playback import AplaySink, CaptureSink, PlaybackError
from duck_audio.wavio import read_wav, write_wav

HB = {"v": 1, "kind": "call", "id": "e1", "active": True, "n": 1, "where": "inside", "ttl_s": 1.0}
#: 和過期無關的測試用：機器慢到兩則心跳隔 1 秒以上時，叫人不會因為過期而被停掉（要配 `_run(..., long_ttl=True)`）
LONG_HB = {**HB, "ttl_s": 1000.0}
SAY = {"v": 1, "kind": "call_say", "id": "e1", "n": 1, "where": "inside"}
MISSION = {"v": 1, "kind": "mission", "id": "e1_return", "active": True, "origin": "voice", "ttl_s": 1.0}
CLIP = AUDIO_ROOT / "fixtures" / "call_qichuangle_synthetic_fixture.wav"


def inputs(**kw):
    return CallInputs(**{**dict(enabled=True, engine_error=None, mic_state="ok", fed_at=None, self_playback=False, conversation=False), **kw})


# ---------------------------------------------------------------- 規則


def test_heartbeat_ttl_is_capped_and_active_false_ends_only_its_own():
    c = CallListen()
    assert c.on_heartbeat({**HB, "ttl_s": 60}, 0.0) and c.active(0.99) and not c.active(1.0)
    c.on_heartbeat(HB, 5.0)
    assert not c.on_heartbeat({**HB, "id": "other", "active": False}, 5.1) and c.active(5.2)
    assert not c.on_heartbeat({**HB, "active": False}, 5.2) and not c.active(5.3)


@pytest.mark.parametrize("bad", [{"id": ""}, {"id": 5}, {"id": "x" * 65}, {"active": "yes"}, {"n": 4}, {"n": -1}, {"n": True}, {"n": None},
                                 {"where": "bed"}, {"where": ["inside"]}, {"ttl_s": 0}, {"ttl_s": float("nan")}, {"ttl_s": True}, {"ttl_s": 10**400}])
def test_malformed_heartbeat_is_ignored(bad):
    c = CallListen()
    if bad.get("ttl_s") == 10**400:  # 很大的整數不能讓服務當掉；壽命一樣夾到 1 s
        assert c.on_heartbeat({**HB, **bad}, 0.0) and not c.active(1.0)
        return
    assert not c.on_heartbeat({**HB, **bad}, 0.0) and not c.active(0.0)


def test_ack_says_why_it_is_not_listening():
    c = CallListen()
    c.on_heartbeat(HB, 10.0)
    assert c.gate(False, 10.0)
    for kw, why in [(dict(enabled=False), "disabled"), (dict(engine_error="model_not_loaded"), "model_not_loaded"), (dict(engine_error="x"), "error"),
                    (dict(mic_state="silent"), "no_mic"), (dict(conversation=True), "conversation"), (dict(self_playback=True), "self_playback"),
                    (dict(), "starting"), (dict(fed_at=9.9), "starting")]:
        a = c.ack(inputs(**kw), 10.1)
        assert (a["listening"], a["reason"]) == (False, why)
    assert c.ack(inputs(fed_at=10.1), 12.5)["reason"] == "no_mic"  # 聲音斷了，不是「在聽但沒人回答」
    assert c.ack(inputs(fed_at=12.4), 12.5) == {"v": 1, "kind": "call_ack", "id": "e1", "n": 1, "listening": True, "reason": None, "answer": None}


def test_answer_only_counts_while_listening():
    c = CallListen()
    assert not c.heard("ANSWER_QILAILE", 0.0)  # 沒有叫人
    c.on_heartbeat(HB, 0.0)
    c.gate(True, 0.1)
    assert not c.heard("ANSWER_QILAILE", 0.1)  # 自己在出聲或對話中
    c.gate(False, 0.2)
    assert not c.heard("ANSWER_QILAILE", 1.0)  # 心跳過期


def test_answer_stays_in_every_ack_until_this_errand_ends():
    c = CallListen()
    c.on_heartbeat(HB, 0.0)
    c.gate(False, 0.0)
    assert c.heard("ANSWER_QILAILE", 0.3) and not c.heard("ANSWER_ZHIDAOLE", 0.4)  # 只記第一個
    first = {"keyword_id": "ANSWER_QILAILE", "n": 1, "t_ms": 300}
    c.on_heartbeat({**HB, "n": 2}, 0.5)
    assert c.ack(inputs(self_playback=True), 0.5)["answer"] == first  # 沒在聽的時候也帶著
    c.on_heartbeat({**HB, "n": 2}, 9.0)  # 心跳斷過又回來：同一張單，回答還在
    assert c.ack(inputs(), 9.0)["answer"] == first
    c.on_heartbeat({**HB, "id": "e2"}, 9.1)
    assert c.ack(inputs(), 9.1)["answer"] is None  # 不能帶到下一張單
    c.gate(False, 9.1)
    c.heard("ANSWER_QILAILE", 9.2)
    c.on_heartbeat({**HB, "id": "e2", "active": False}, 9.3)
    c.on_heartbeat({**HB, "id": "e2"}, 9.4)
    assert c.ack(inputs(), 9.4)["answer"] is None


def test_audio_heard_before_own_speech_ended_does_not_count_as_listening():
    c = CallListen()
    c.on_heartbeat(HB, 0.0)
    c.gate(False, 0.0)
    c.gate(True, 0.3)
    c.gate(False, 0.6)
    assert c.ack(inputs(fed_at=0.29), 0.65)["reason"] == "starting"


def test_late_result_of_the_previous_errand_does_not_erase_this_one():
    c = CallListen()
    c.set_said("e1", 1, "pending", None)
    c.set_said("e2", 1, "pending", None)
    c.set_said("e1", 1, "failed", "stopped")
    assert c.said("e2", 1) == ("pending", None)  # 不會因此重播


def test_config_door_is_louder_and_default_clip_is_not_there_yet():
    cfg = CallConfig.load(vs.CALL_CONFIG, AUDIO_ROOT)
    assert cfg.volume("at_door") > cfg.volume("inside") and not cfg.clip_mock
    with pytest.raises(ClipError) as e:  # 正式音檔放進來之後，這一段改成檢查它讀得到
        cfg.read_clip()
    assert e.value.reason == "clip_missing"
    mock = CallConfig.load(vs.CALL_CONFIG, AUDIO_ROOT, CLIP)
    assert mock.clip_mock and len(mock.read_clip()[0]) > 0


@pytest.mark.parametrize("make", [lambda p: p.write_bytes(b"not a wav"), lambda p: write_wav(p, np.zeros(16000, np.float32), 16000),
                                  lambda p: write_wav(p, np.full(1000, 0.5, np.float32), 16000),
                                  lambda p: write_wav(p, np.full(16000 * 6, 0.5, np.float32), 16000)])
def test_unusable_clip_is_reported(tmp_path, make):
    p = tmp_path / "x.wav"
    make(p)
    with pytest.raises(ClipError) as e:
        CallConfig.load(vs.CALL_CONFIG, AUDIO_ROOT, p).read_clip()
    assert e.value.reason == "clip_bad"


@pytest.mark.parametrize("bad", [dict(volume_inside=0.6), dict(volume_at_door=1.5), dict(volume_inside=0), dict(volume_inside=True)])
def test_bad_volumes_refuse_to_start(tmp_path, bad):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({**json.loads(vs.CALL_CONFIG.read_text(encoding="utf-8")), **bad}), encoding="utf-8")
    with pytest.raises(ValueError):
        CallConfig.load(p, AUDIO_ROOT)


def test_answer_list_is_separate_from_wake_and_stop():
    ids = {e["id"] for e in WakeConfig.load(vs.ANSWER_CONFIG).entries}
    assert ids == {"ANSWER_QILAILE", "ANSWER_ZHIDAOLE"}
    assert not ids & {e["id"] for p in (vs.WAKE_CONFIG, vs.STOP_CONFIG) for e in WakeConfig.load(p).entries}


def test_rules_module_never_writes_or_logs_audio():
    text = Path(co.__file__).read_text(encoding="utf-8")
    for banned in ("write_wav", "wave.open", "np.save", ".tofile(", "write_bytes", "write_text", "socket", "logging"):
        assert banned not in text
    assert not re.search(r"(?<![.\w])open\(", text)


# ---------------------------------------------------------------- 接上服務


class Engine:
    """三組關鍵詞共用的假引擎。`fire`：下一塊要回報的關鍵詞。"""

    made: dict[str, "Engine"] = {}

    def __init__(self, cfg, spotter):
        self.fed, self.fire = 0, None
        Engine.made[cfg.entries[0]["id"].split("_")[0]] = self

    def reset(self):
        pass

    def accept(self, chunk, quiet=None):
        self.fed += 1
        kid, self.fire = self.fire, None
        return [WakeEvent(kid, 0.0)] if kid else []

    def group_of(self, k):
        return k


class Speaker(CaptureSink):
    """假喇叭：照實際時間吃聲音，可以馬上停。"""

    made: list["Speaker"] = []

    def __init__(self):
        super().__init__()
        self.killed = threading.Event()
        Speaker.made.append(self)

    def write(self, pcm):
        if self.killed.wait(0.1):
            raise PlaybackError("被停掉")
        super().write(pcm)

    def abort(self):
        self.killed.set()


class Source:
    def __init__(self, *a, **kw):
        pass

    def read(self):
        time.sleep(0.02)
        return np.zeros((320, 2), np.float32)

    def close(self):
        pass


def _run(tmp_path, monkeypatch, scenario, *, settings=None, call_out=True, clip=CLIP, source=Source, answers=None, long_ttl=False):
    if long_ttl:
        monkeypatch.setattr(co, "MAX_TTL_S", 1000.0)
        monkeypatch.setattr(sp, "MAX_TTL_S", 1000.0)
    Engine.made, Speaker.made = {}, []
    monkeypatch.setattr(vs, "WakeEngine", Engine)
    monkeypatch.setattr(kws, "build_spotter", lambda cfg, models_dir=None: None)
    monkeypatch.setattr(vs, "ArecordSource", source)
    if answers is not None:
        monkeypatch.setattr(vs, "ANSWER_CONFIG", answers)
    d = tmp_path / "settings"
    d.mkdir()
    (d / "settings.json").write_text(json.dumps({"schema": 1, "revision": 1, "values": settings or {}}), encoding="utf-8")
    ctl = _free_port()
    duckd = Duckd(ctl)
    svc = vs.VoiceService("ws://127.0.0.1:9/duck-voice", d, mode="wake", speaker="null", wake_udp=duckd.addr, control_udp=("127.0.0.1", ctl),
                          call_out=call_out, call_clip=clip)
    monkeypatch.setattr(svc, "_probe_mic", lambda: (None, None))
    svc._sink = Speaker

    async def go():
        task = asyncio.ensure_future(svc.run())
        try:
            await _until(lambda: svc._control_transport is not None)
            await scenario(svc, duckd)
        finally:
            svc.stop.set()
            svc._abort_call("stopped")
            task.cancel()

    try:
        asyncio.run(go())
    finally:
        duckd.close()


def _of(duckd, kind):
    return [m for m in duckd.drain() if m["kind"] == kind]


def _answers(duckd):
    return [m["answer"] for m in _of(duckd, "call_ack") if m["answer"]]


def _results(duckd, n=None):
    return [(m["n"], m["status"], m["reason"]) for m in _of(duckd, "call_say_result") if n is None or m["n"] == n]


async def _hold(duckd, cond, *msgs):
    """一邊送叫人心跳（或指定的訊息）一邊等。"""
    await _hold_msgs(duckd, cond, *(msgs or (HB,)))


def test_off_by_default_loads_no_engine_and_says_disabled(tmp_path, monkeypatch):
    async def scenario(svc, duckd):
        await _until(lambda: svc.mic_status == "on")
        await _hold(duckd, lambda: len(_of(duckd, "call_ack")) >= 3)
        duckd.send(SAY)
        duckd.send({"v": 1, "kind": "call_ready", "req": "r"})
        await _until(lambda: _of(duckd, "call_ready_result"))
        assert "ANSWER" not in Engine.made and Speaker.made == [] and not svc.answer_on.is_set()
        assert {a["reason"] for a in _of(duckd, "call_ack")} == {"disabled"}
        assert _results(duckd) == [(1, "failed", "disabled")]
        assert _of(duckd, "call_ready_result")[0]["reason"] == "disabled"

    assert vs.VoiceService.__init__.__defaults__[-3:] == (False, None, False)
    _run(tmp_path, monkeypatch, scenario, call_out=False, clip=None)


def test_say_then_listen_then_answer(tmp_path, monkeypatch):
    async def scenario(svc, duckd):
        await _until(lambda: svc.mic_status == "on")
        eng = Engine.made["ANSWER"]
        await asyncio.sleep(0.3)
        assert eng.fed == 0  # 沒有叫人心跳：回答引擎沒吃到任何聲音
        await _hold(duckd, lambda: svc.call.active(svc._now()))
        duckd.send(SAY)
        await _hold(duckd, lambda: (1, "started", None) in _results(duckd))
        fed = eng.fed
        eng.fire = "ANSWER_QILAILE"  # 自己出聲時聽到的不算
        duckd.send(SAY)  # 重送：不重播
        await _hold(duckd, lambda: (1, "done", None) in _results(duckd))
        assert eng.fed <= fed + 1 and not _answers(duckd)  # 停的那一刻可能正在吃最後一塊
        assert "self_playback" in {a["reason"] for a in _of(duckd, "call_ack")}
        eng.fire = None
        await _hold(duckd, lambda: _of(duckd, "call_ack")[-1]["listening"])
        duckd.send(SAY)  # 播完後重送：只回 done
        await _hold(duckd, lambda: _results(duckd).count((1, "done", None)) == 2)
        assert len(Speaker.made) == 1
        eng.fire = "ANSWER_QILAILE"
        await _hold(duckd, lambda: _answers(duckd))
        await _until(lambda: len(_of(duckd, "call_ack")) == duckd.sent.count(HB) + 1)  # 每則心跳回一則，聽到時另外多送一則
        assert set(_answers(duckd)[0]) == {"keyword_id", "n", "t_ms"} and _answers(duckd)[0]["keyword_id"] == "ANSWER_QILAILE"
        assert set(_of(duckd, "call_ack")[-1]) == {"v", "kind", "id", "n", "listening", "reason", "answer"}
        k = len(_answers(duckd))
        await _hold(duckd, lambda: len(_answers(duckd)) >= k + 2)  # 之後每一則都帶著
        await _until(lambda: not svc.answer_on.is_set(), EXPIRE_S)  # 心跳停了：不再聽
        fed = eng.fed
        await asyncio.sleep(0.4)
        assert eng.fed <= fed + 1  # 還在聽的話會多 4 塊

    _run(tmp_path, monkeypatch, scenario)


def test_door_is_louder_but_both_stay_under_the_local_cap(tmp_path, monkeypatch):
    async def scenario(svc, duckd):
        await _until(lambda: svc.mic_status == "on")
        await _hold(duckd, lambda: svc.call.active(svc._now()), LONG_HB)
        for n, where in ((1, "inside"), (2, "at_door")):
            duckd.send({**SAY, "n": n, "where": where})
            await _hold(duckd, lambda: (n, "done", None) in _results(duckd), LONG_HB)
        svc.gate.cfg.volume_cap_day = 0.1
        duckd.send({**SAY, "n": 3, "where": "at_door"})
        await _hold(duckd, lambda: (3, "done", None) in _results(duckd), LONG_HB)
        inside, door, capped = (float(np.max(np.abs(s.samples()))) for s in Speaker.made)
        assert 0 < inside < door <= 0.5 and capped <= 0.1

    _run(tmp_path, monkeypatch, scenario, long_ttl=True)


@pytest.mark.parametrize("how, reason", [({**HB, "active": False}, "stopped"), (None, "stopped"), ({**HB, "id": "e2"}, "stopped"),
                                         ({"v": 1, "kind": "presence", "state": "listening"}, "conversation")])
def test_playback_stops_at_once(tmp_path, monkeypatch, how, reason):
    async def scenario(svc, duckd):
        await _until(lambda: svc.mic_status == "on")
        await _hold(duckd, lambda: svc.call.active(svc._now()))
        duckd.send(SAY)
        await _hold(duckd, lambda: (1, "started", None) in _results(duckd))
        if how is not None:
            svc.on_control(json.dumps(how).encode())  # 直接交給服務，不必猜「多久算馬上」
            svc.wake_tick()  # 對話開始是下一個 0.1 s 週期停
            assert svc._call_abort == reason
            await _until(Speaker.made[0].killed.is_set)
        await _until(lambda: _results(duckd)[-1] == (1, "failed", reason), EXPIRE_S)  # 沒有明確訊息就等心跳過期
        assert Speaker.made[0].killed.is_set() and not svc._expr_lock.locked() and not svc.answer_on.is_set()

    long_clip = tmp_path / "long_fixture.wav"
    write_wav(long_clip, 0.5 * np.sin(np.arange(24000 * 4) / 10).astype(np.float32), 24000)
    _run(tmp_path, monkeypatch, scenario, clip=long_clip)


def test_conversation_pauses_calling_and_failed_say_can_be_retried(tmp_path, monkeypatch):
    async def scenario(svc, duckd):
        await _until(lambda: svc.mic_status == "on")
        duckd.send({"v": 1, "kind": "presence", "state": "listening"})
        await _hold(duckd, lambda: len(_of(duckd, "call_ack")) >= 3, LONG_HB)
        assert {a["reason"] for a in _of(duckd, "call_ack")} == {"conversation"} and Engine.made["ANSWER"].fed == 0
        duckd.send(SAY)
        await _hold(duckd, lambda: _results(duckd), LONG_HB)
        assert _results(duckd) == [(1, "failed", "conversation")] and Speaker.made == []
        duckd.send({"v": 1, "kind": "presence", "state": "idle"})
        duckd.send(SAY)
        await _hold(duckd, lambda: (1, "done", None) in _results(duckd), LONG_HB)

    _run(tmp_path, monkeypatch, scenario, long_ttl=True)


def test_say_without_heartbeat_or_with_bad_fields_makes_no_sound(tmp_path, monkeypatch):
    async def scenario(svc, duckd):
        await _until(lambda: svc.mic_status == "on")
        duckd.send(SAY)
        await _until(lambda: _results(duckd))
        assert _results(duckd) == [(1, "failed", "not_active")]
        await _hold(duckd, lambda: svc.call.active(svc._now()))
        for bad in ({"n": 0}, {"n": 4}, {"n": True}, {"where": "bed"}, {"id": None}):
            duckd.send({**SAY, **bad})
        k = len(_of(duckd, "call_ack"))
        await _hold(duckd, lambda: len(_of(duckd, "call_ack")) >= k + 5)  # 心跳排在壞訊息後面：回到了＝壞訊息都處理過
        assert len(_results(duckd)) == 1 and Speaker.made == []

    _run(tmp_path, monkeypatch, scenario)


def test_stop_phrase_still_works_while_calling_and_playing(tmp_path, monkeypatch):
    class Endless(Speaker):
        """一直播不完，直到被停掉。"""

        def write(self, pcm):
            super().write(pcm)
            if len(self.chunks) > 1:
                self.killed.wait()
                raise PlaybackError("被停掉")

    monkeypatch.setattr(vs, "PLAY_LIMIT_S", 1000.0)

    async def scenario(svc, duckd):
        await _until(lambda: svc.mic_status == "on")
        svc._sink = Endless
        await _hold(duckd, lambda: svc.call.active(svc._now()), LONG_HB, {**MISSION, "ttl_s": 1000.0})
        duckd.send(SAY)
        await _hold(duckd, lambda: (1, "started", None) in _results(duckd), LONG_HB, {**MISSION, "ttl_s": 1000.0})
        Engine.made["STOP"].fire = "STOP_YAZI_TING"
        await _hold(duckd, lambda: _of(duckd, "stop_phrase"), LONG_HB, {**MISSION, "ttl_s": 1000.0})
        assert svc._call_playing  # 還在播的時候就聽到了

    _run(tmp_path, monkeypatch, scenario, long_ttl=True)


def test_ready_reports_each_missing_piece(tmp_path, monkeypatch):
    async def scenario(svc, duckd):
        async def ask():
            k = len(_of(duckd, "call_ready_result"))
            duckd.send({"v": 1, "kind": "call_ready", "req": f"r{k}"})
            await _until(lambda: len(_of(duckd, "call_ready_result")) > k)
            m = _of(duckd, "call_ready_result")[-1]
            assert m["req"] == f"r{k}" and m["ready"] is (m["reason"] is None)
            return m["reason"], m["clip_mock"]

        await _until(lambda: svc.mic_status == "on")
        assert await ask() == (None, True)
        svc.gate.state.hard_mute = True
        assert await ask() == ("hard_mute", True)
        svc.gate.state.hard_mute = False
        svc.speaker = None
        monkeypatch.setattr(vs, "find_speaker", lambda: (_ for _ in ()).throw(vs.SpeakerNotFound("沒有")))
        assert await ask() == ("speaker_not_found", True)
        svc.speaker, svc.mic_status = "null", "error: x"
        assert await ask() == ("no_mic", True)
        svc.mic_status = "on"
        svc.answer_engine_error = "model_not_loaded"
        assert await ask() == ("model_not_loaded", True)
        svc.answer_engine_error = None
        svc.call_cfg = replace(svc.call_cfg, clip=tmp_path / "none.wav")
        assert await ask() == ("clip_missing", False)
        assert Speaker.made == []  # 問「能不能叫」不會出聲

    _run(tmp_path, monkeypatch, scenario)


def test_missing_clip_and_broken_speaker_are_failures_not_success(tmp_path, monkeypatch):
    async def scenario(svc, duckd):
        await _until(lambda: svc.mic_status == "on")
        await _hold(duckd, lambda: svc.call.active(svc._now()), LONG_HB)
        good, svc.call_cfg = svc.call_cfg, replace(svc.call_cfg, clip=tmp_path / "none.wav")
        duckd.send(SAY)
        await _hold(duckd, lambda: _results(duckd), LONG_HB)
        svc.call_cfg = good
        svc._sink = lambda: (_ for _ in ()).throw(PlaybackError("裝置被佔用"))
        duckd.send({**SAY, "n": 2})
        await _hold(duckd, lambda: len(_results(duckd)) == 2, LONG_HB)
        assert _results(duckd) == [(1, "failed", "clip_missing"), (2, "failed", "playback_error")] and not svc._expr_lock.locked()

    _run(tmp_path, monkeypatch, scenario, long_ttl=True)


def _fake_aplay(tmp_path, monkeypatch):
    """假的 `aplay`：開不了喇叭就一直等（不讀資料、不結束）。"""
    d = tmp_path / "bin"
    d.mkdir()
    (d / "aplay").write_text("#!/bin/sh\nexec sleep 60\n", encoding="utf-8")
    (d / "aplay").chmod(0o755)
    monkeypatch.setenv("PATH", f"{d}:{os.environ['PATH']}")


def test_stuck_speaker_is_killed_so_it_cannot_speak_much_later(tmp_path, monkeypatch):
    _fake_aplay(tmp_path, monkeypatch)
    monkeypatch.setattr(vs, "PLAY_LIMIT_S", 1000.0)
    sinks = []

    async def scenario(svc, duckd):
        await _until(lambda: svc.mic_status == "on")
        svc._sink = lambda: sinks.append(AplaySink("null")) or sinks[-1]
        await _hold(duckd, lambda: svc.call.active(svc._now()), LONG_HB)
        duckd.send(SAY)
        await _hold(duckd, lambda: _results(duckd), LONG_HB)
        svc._call_timeout(svc._call_seq)  # 期限到了（真的會排這個期限，見下一項測試）
        await _hold(duckd, lambda: _results(duckd) and _results(duckd)[-1][1] == "failed", LONG_HB)
        assert _results(duckd) == [(1, "started", None), (1, "failed", "playback_timeout")]  # started 不代表喇叭打開了
        assert sinks[0]._proc.poll() is not None and not svc._expr_lock.locked()

    _run(tmp_path, monkeypatch, scenario, long_ttl=True)


def test_timeout_of_an_earlier_call_does_not_stop_the_next_one(tmp_path, monkeypatch):
    monkeypatch.setattr(vs, "PLAY_LIMIT_S", 0.05)

    async def scenario(svc, duckd):
        await _until(lambda: svc.mic_status == "on")
        due, real = [], svc._call_timeout
        svc._call_timeout = due.append  # 期限到了先記下是第幾次的，由測試決定什麼時候交給服務
        await _hold(duckd, lambda: svc.call.active(svc._now()), LONG_HB)
        for n in (1, 2, 3):
            duckd.send({**SAY, "n": n})
            await _hold(duckd, lambda: (n, "started", None) in _results(duckd) and len(due) == n, LONG_HB)
            for old in due[:-1]:
                real(old)  # 前幾次的期限落在這一次播放中
            await _hold(duckd, lambda: _results(duckd, n) and _results(duckd, n)[-1][1] != "started", LONG_HB)
        assert [r for r in _results(duckd) if r[1] != "started"] == [(n, "done", None) for n in (1, 2, 3)]

    _run(tmp_path, monkeypatch, scenario, long_ttl=True)


def test_aplay_that_never_finishes_is_not_left_running(tmp_path, monkeypatch):
    _fake_aplay(tmp_path, monkeypatch)
    s = AplaySink("null")
    real = s._proc.wait
    monkeypatch.setattr(s._proc, "wait", lambda timeout=None: real(timeout=0.2 if timeout == 30 else timeout))
    with pytest.raises(PlaybackError):
        s.close()
    assert s._proc.poll() is not None


def test_listening_disabled_by_settings_never_opens_the_mic(tmp_path, monkeypatch):
    async def scenario(svc, duckd):
        await _hold(duckd, lambda: len(_of(duckd, "call_ack")) >= 3)
        assert {a["reason"] for a in _of(duckd, "call_ack")} == {"disabled"} and svc.mic_status == "off"

    _run(tmp_path, monkeypatch, scenario, settings={"privacy.wake_listening": False})


def test_broken_answer_list_does_not_break_wake_or_stop(tmp_path, monkeypatch):
    async def scenario(svc, duckd):
        await _until(lambda: svc.mic_status == "on")
        await _hold(duckd, lambda: len(_of(duckd, "call_ack")) >= 3)
        assert _of(duckd, "call_ack")[-1]["reason"] == "model_not_loaded" and "STOP" in Engine.made and svc.kws_on.is_set()

    bad = tmp_path / "a.json"
    bad.write_text("{}", encoding="utf-8")
    _run(tmp_path, monkeypatch, scenario, answers=bad)


# ---------------------------------------------------------------- 真的引擎：合成語音，**不是辨識率**


@pytest.mark.skipif(not _have_runtime(), reason="沒有 sherpa-onnx 或 KWS 模型（tools/fetch_models.py kws-zh-en）")
def test_real_engine_ignores_the_ducks_own_line_and_other_sentences():
    """只斷言合成的對照句（含鴨子自己說的「起床了」）不觸發。抓不抓得到真人的回答要在鴨子上量。"""
    man = json.loads((AUDIO_ROOT / "fixtures" / "manifest.json").read_text(encoding="utf-8"))
    files = [f for f in man["files"] if f["role"] in ("call_negative", "negative")]
    assert len(files) == 9 and any(f["text"].startswith("起床了") for f in files)
    eng = WakeEngine(WakeConfig.load(vs.ANSWER_CONFIG))
    for f in files:
        x, rate = read_wav(AUDIO_ROOT / "fixtures" / f["file"])
        assert rate == KWS_RATE
        y = np.concatenate([np.zeros(8000, np.float32), x, np.zeros(16000, np.float32)])
        assert [e for i in range(0, len(y), 1600) for e in eng.accept(y[i : i + 1600])] == [], f["text"]
