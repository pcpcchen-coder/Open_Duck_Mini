"""任務途中的本機短句「我繼續走了」：假 duckd（真的 UDP）＋假麥克風＋假引擎＋假喇叭；有模型時另跑真的引擎吃合成語音（**不是辨識率**）。"""

from __future__ import annotations

import json
import shutil
import threading

import numpy as np
import pytest
from test_call_out import Engine, Speaker, _fake_aplay, _of, _run
from test_stop_phrase import WAIT_S, _have_runtime, _hold, _until

from duck_audio import call_out as co
from duck_audio import mission_say as ms
from duck_audio import stop_phrase as sp
from duck_audio import voice_service as vs
from duck_audio.kws import AUDIO_ROOT, KWS_RATE, WakeConfig, WakeEngine
from duck_audio.playback import AplaySink, PlaybackError
from duck_audio.wavio import read_wav

FIXTURE = AUDIO_ROOT / "fixtures" / "mission_resume_synthetic_fixture.wav"
MISSION = {"v": 1, "kind": "mission", "id": "m1", "active": True, "origin": "voice", "ttl_s": 1000.0}
SAY = {"v": 1, "kind": "mission_say", "id": "m1", "n": 1, "say": "resume"}


class Endless(Speaker):
    """一直播不完，直到被停掉。"""

    def write(self, pcm):
        super().write(pcm)
        if len(self.chunks) > 1:
            self.killed.wait(WAIT_S * 2)  # 有上限：測試失敗時不要永遠卡著
            raise PlaybackError("被停掉")


def _results(duckd):
    return [(m["n"], m["status"], m["reason"]) for m in _of(duckd, "mission_say_result")]


def _go(tmp_path, monkeypatch, scenario, *, clip=None, on=True, slack=1000.0):
    """`clip`：音檔（預設把合成檔複製成看起來是正式的檔名，只在暫存資料夾）。心跳不會過期、播放沒有時間上限，機器慢也不影響；要測上限的自己給 `slack`。"""
    monkeypatch.setattr(ms, "SLACK_S", slack)
    monkeypatch.setattr(sp, "MAX_TTL_S", 1000.0)
    if clip is None:
        clip = tmp_path / "resume.wav"
        shutil.copy(FIXTURE, clip)

    async def go(svc, duckd):
        svc.say_on, svc.say_lines = on, {"resume": ms.Line(clip, 0.35)}
        await _until(lambda: svc.mic_status == "on")
        await scenario(svc, duckd)

    _run(tmp_path, monkeypatch, go, call_out=False, clip=None)


async def _start(duckd, svc):
    await _hold(duckd, lambda: svc.mission.id == "m1", MISSION)


def test_plays_once_and_a_repeat_only_returns_the_same_result(tmp_path, monkeypatch):
    async def scenario(svc, duckd):
        await _start(duckd, svc)
        duckd.send(SAY)
        await _hold(duckd, lambda: _results(duckd), MISSION)
        duckd.send(SAY)
        await _hold(duckd, lambda: len(_results(duckd)) == 2, MISSION)
        assert _results(duckd) == [(1, "done", None)] * 2 and len(Speaker.made) == 1
        assert set(_of(duckd, "mission_say_result")[0]) == {"v", "kind", "id", "n", "status", "reason"}
        assert 0 < np.max(np.abs(Speaker.made[0].samples())) <= 0.351
        duckd.send({**SAY, "n": 2})
        await _hold(duckd, lambda: (2, "done", None) in _results(duckd), MISSION)
        assert len(Speaker.made) == 2 and not svc._expr_lock.locked()

    _go(tmp_path, monkeypatch, scenario)


def test_stop_phrase_is_heard_while_speaking_and_acks_never_say_not_listening(tmp_path, monkeypatch):
    """回 `listening:false` 車會停；喊停要馬上送，也停掉自己的聲音。"""

    async def scenario(svc, duckd):
        svc._sink = Endless
        await _hold(duckd, lambda: duckd.acks() and duckd.acks()[-1]["listening"], MISSION)
        k = len(duckd.acks())
        duckd.send(SAY)
        await _hold(duckd, lambda: Speaker.made and len(Speaker.made[0].chunks) > 1, MISSION)
        j = len(duckd.acks())
        await _hold(duckd, lambda: len(duckd.acks()) >= j + 10, MISSION)
        during = duckd.acks()
        assert all(a["listening"] for a in during[k:]) and {a["degraded"] for a in during[j + 1:]} == {"self_playback"}
        assert not svc.kws_on.is_set()  # 自己的聲音不當喚醒詞
        Engine.made["STOP"].fire = "STOP_YAZI_TING"
        await _hold(duckd, lambda: _results(duckd), MISSION)
        kinds = [m["kind"] for m in duckd.drain()]
        assert kinds.index("stop_phrase") < kinds.index("mission_say_result") and _results(duckd) == [(1, "failed", "stopped")]

    _go(tmp_path, monkeypatch, scenario)


@pytest.mark.parametrize("how, reason", [({**MISSION, "active": False}, "stopped"), ({**MISSION, "id": "m2"}, "stopped"), (None, "stopped"),
                                         ({"v": 1, "kind": "presence", "state": "listening"}, "conversation")])
def test_ending_the_mission_or_a_conversation_stops_it(tmp_path, monkeypatch, how, reason):
    async def scenario(svc, duckd):
        svc._sink = Endless
        await _start(duckd, svc)
        await _until(svc.kws_on.is_set)
        svc.on_control(json.dumps(SAY).encode())
        assert not svc.kws_on.is_set()  # 出聲前就關，不等下一次檢查
        await _until(lambda: Speaker.made and Speaker.made[0].chunks)
        if how is None:
            svc.mission.expires_at = svc._now()  # 心跳過期
        else:
            svc.on_control(json.dumps(how).encode())
        await _until(lambda: _results(duckd))
        assert _results(duckd) == [(1, "failed", reason)] and Speaker.made[0].killed.is_set() and not svc._expr_lock.locked()

    _go(tmp_path, monkeypatch, scenario)


def test_stopping_a_stuck_speaker_does_not_hold_up_acks(tmp_path, monkeypatch):
    """收掉 `aplay` 時卡住，心跳照回。放開之前一直卡著，所以不看時間。"""
    entered, release, gave_up = threading.Event(), threading.Event(), threading.Event()

    class Stuck(Endless):
        def abort(self):
            entered.set()
            if not release.wait(WAIT_S * 2):  # 沒人放開＝事件迴圈被卡住，跑不到下面的 release
                gave_up.set()
            super().abort()

    async def scenario(svc, duckd):
        svc._sink = Stuck
        await _hold(duckd, lambda: duckd.acks() and duckd.acks()[-1]["listening"], MISSION)
        duckd.send(SAY)
        await _hold(duckd, lambda: Speaker.made and Speaker.made[0].chunks, MISSION)
        Engine.made["STOP"].fire = "STOP_YAZI_TING"
        await _hold(duckd, entered.is_set, MISSION)
        k = len(duckd.acks())
        await _hold(duckd, lambda: len(duckd.acks()) >= k + 5, MISSION)
        assert all(a["listening"] for a in duckd.acks()[k:]) and not gave_up.is_set() and _results(duckd) == []
        release.set()
        await _until(lambda: _results(duckd) == [(1, "failed", "stopped")])

    try:
        _go(tmp_path, monkeypatch, scenario)
    finally:
        release.set()


def test_stop_phrase_right_when_the_line_ends_does_not_raise(tmp_path, monkeypatch):
    """播放執行緒會在任何時候清掉 `_saying`：讀第二次就可能是 None。"""

    async def scenario(svc, duckd):
        await _start(duckd, svc)
        s, reads = vs._Saying("m1", 1, svc._now()), []

        class Racy(type(svc)):
            @property
            def _saying(self):
                reads.append(1)
                return s if len(reads) == 1 else None

            @_saying.setter
            def _saying(self, v):
                pass

        monkeypatch.setattr(svc, "__class__", Racy)
        svc._on_stop_phrase("STOP_YAZI_TING")
        monkeypatch.undo()
        assert s.why == "stopped"

    _go(tmp_path, monkeypatch, scenario)


def test_renamed_placeholder_is_still_a_placeholder(tmp_path, monkeypatch):
    monkeypatch.setattr(co, "SOUNDS_DIR", tmp_path.resolve())
    man = json.loads((AUDIO_ROOT / "fixtures" / "manifest.json").read_text(encoding="utf-8"))["files"]
    clips = [e for e in man if e["role"] in ("call_clip", "say_clip")]
    assert len(clips) == 2 and sorted(e["sha256"] for e in clips) == json.loads(co.MOCK_CLIPS.read_text(encoding="utf-8"))["sha256"]
    for e in clips:
        shutil.copy(AUDIO_ROOT / "fixtures" / e["file"], tmp_path / "real.wav")
        assert co.is_mock_clip(tmp_path / "real.wav")
    shutil.copy(AUDIO_ROOT / "sounds" / "listen_on.wav", tmp_path / "other.wav")
    assert not co.is_mock_clip(tmp_path / "other.wav") and not co.is_mock_clip(tmp_path / "none.wav")


def test_not_said_and_not_queued_when_it_cannot_be_said_now(tmp_path, monkeypatch):
    async def scenario(svc, duckd):
        async def ask(n, **kw):
            duckd.send({**SAY, "n": n, **kw})
            await _until(lambda: any(r[0] == n for r in _results(duckd)))
            return _results(duckd)[-1][2]

        assert await ask(1) == "not_active"  # 還沒有任務
        await _start(duckd, svc)
        assert await ask(2, id="other") == "not_active"
        duckd.send({"v": 1, "kind": "presence", "state": "working"})
        assert await ask(3) == "conversation"
        duckd.send({"v": 1, "kind": "presence", "state": "idle"})
        with svc._expr_lock:
            assert await ask(4) == "busy"
        svc.gate.state.hard_mute = True
        assert await ask(5) == "hard_mute"
        svc.gate.state.hard_mute = False
        svc._sink = lambda: (_ for _ in ()).throw(vs.SpeakerNotFound("沒有"))
        assert await ask(6) == "speaker_not_found"
        svc._sink = lambda: (_ for _ in ()).throw(PlaybackError("被佔用"))
        assert await ask(7) == "playback_error"
        assert Speaker.made == []
        for bad in ({"n": 0}, {"n": 100}, {"n": True}, {"say": "hello"}, {"say": None}, {"id": ""}):
            duckd.send({**SAY, **bad})
        svc._sink = Speaker
        assert await ask(8) is None  # 前面沒說的不會補說
        assert len(Speaker.made) == 1 and len(_results(duckd)) == 8

    _go(tmp_path, monkeypatch, scenario)


@pytest.mark.parametrize("make, reason", [(lambda d: d / "none.wav", "clip_missing"), (lambda d: FIXTURE, "clip_mock"), (lambda d: _write(d / "bad.wav", b"x"), "clip_bad")])
def test_unusable_clips_are_not_played(tmp_path, monkeypatch, make, reason):
    async def scenario(svc, duckd):
        await _start(duckd, svc)
        duckd.send(SAY)
        await _until(lambda: _results(duckd))
        assert _results(duckd) == [(1, "failed", reason)] and Speaker.made == [] and not svc._expr_lock.locked()

    _go(tmp_path, monkeypatch, scenario, clip=make(tmp_path))


def _write(p, data):
    p.write_bytes(data)
    return p


def test_off_by_default(tmp_path, monkeypatch):
    async def scenario(svc, duckd):
        await _start(duckd, svc)
        duckd.send(SAY)
        await _until(lambda: _results(duckd))
        assert _results(duckd) == [(1, "failed", "disabled")] and Speaker.made == []

    _go(tmp_path, monkeypatch, scenario, on=False)


def test_real_config_has_no_clip_yet():
    line = ms.load_lines(vs.MISSION_SAY_CONFIG, AUDIO_ROOT)["resume"]
    assert not line.clip.exists() and not vs.is_mock_clip(line.clip)  # 正式音檔放進來的 PR 要改這一條


def test_stuck_speaker_is_killed_soon_after_the_clip_should_have_ended(tmp_path, monkeypatch):
    """喇叭打不開也不能一直等：音檔長度＋SLACK_S 就停掉，`aplay` 不能留著。"""
    _fake_aplay(tmp_path, monkeypatch)
    sinks = []

    async def scenario(svc, duckd):
        svc._sink = lambda: sinks.append(AplaySink("null")) or sinks[-1]
        await _start(duckd, svc)
        duckd.send(SAY)
        await _hold(duckd, lambda: _results(duckd), MISSION)
        assert _results(duckd) == [(1, "failed", "playback_timeout")] and all(s._proc.poll() is not None for s in sinks)

    _go(tmp_path, monkeypatch, scenario, slack=0.5)


def test_slow_disk_means_it_is_not_said_late(tmp_path, monkeypatch):
    never = threading.Event()

    async def scenario(svc, duckd):
        svc._sink = lambda: never.set() or Speaker()
        await _start(duckd, svc)
        duckd.send(SAY)
        await _until(lambda: _results(duckd))
        assert _results(duckd) == [(1, "failed", "playback_timeout")] and not never.is_set()

    _go(tmp_path, monkeypatch, scenario, slack=0.0)  # 讀檔一定比 0 秒久


def test_late_result_of_the_previous_mission_is_not_mixed_in():
    log = ms.SaidLog()
    log.begin("m1", 1)
    log.begin("m2", 1)
    assert log.finish("m1", 1, None)["id"] == "m1" and log.seen("m2", 1) and log.result("m2", 1) is None


@pytest.mark.skipif(not _have_runtime(), reason="沒有 sherpa-onnx 或 KWS 模型（tools/fetch_models.py kws-zh-en）")
@pytest.mark.parametrize("config", ["STOP_CONFIG", "WAKE_CONFIG", "ANSWER_CONFIG"])
def test_real_engine_is_not_triggered_by_the_ducks_own_sentence(config):
    """合成聲音、直接餵進引擎，沒有經過喇叭和麥克風。正式音檔錄好後要再測。"""
    man = json.loads((AUDIO_ROOT / "fixtures" / "manifest.json").read_text(encoding="utf-8"))
    files = [f for f in man["files"] if f["role"] == "say_negative"]
    assert len(files) == 3
    eng = WakeEngine(WakeConfig.load(getattr(vs, config)))
    for f in files:
        x, rate = read_wav(AUDIO_ROOT / "fixtures" / f["file"])
        assert rate == KWS_RATE
        y = np.concatenate([np.zeros(8000, np.float32), x, np.zeros(16000, np.float32)])
        assert [e for i in range(0, len(y), 1600) for e in eng.accept(y[i : i + 1600])] == []
