"""表情音效（ADR-0024）：duck-voice 的規則、試聽、播完的喚醒詞尾端保護。

全部是合成的：沒有喇叭（記憶體 sink）、沒有麥克風、沒有 duckd（直接送 UDP 或呼叫 on_control）。
"""

import asyncio
import json
import socket
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from duck_audio import expression_sound as es
from duck_audio import sfx_synth
from duck_audio.playback import CaptureSink, DuckAudioOut, PlaybackError, PlaybackGate
from duck_audio.wavio import read_wav

NAMES = frozenset(s.name for s in sfx_synth.SFX)
NOON = 12 * 60


def gate(**settings):
    g = es.ExpressionSoundGate(NAMES, {s.name: s.cooldown_s for s in sfx_synth.SFX})
    g.settings = es.SoundSettings(**{"enabled": True, **settings})
    return g


def ask(g, sound="quack_happy", now=100.0, minute=NOON, preview=False, conversation=False, playing=False):
    return g.decide(sound, now, minute, preview=preview, conversation=conversation, playing=playing)


# ---------------------------------------------------------------- 規則（純邏輯）


def test_allowed_when_enabled_quiet_room_and_daytime():
    assert ask(gate()) == es.Decision(True)


@pytest.mark.parametrize(
    "settings, kw, reason",
    [
        ({"enabled": False}, {}, "disabled"),
        ({"mute": True}, {}, "hard_mute"),
        ({}, {"conversation": True}, "conversation"),
        ({}, {"minute": 23 * 60}, "night_quiet"),
        ({}, {"minute": 6 * 60 + 59}, "night_quiet"),
        ({}, {"playing": True}, "busy"),
        ({"volume": 0.0}, {}, "volume_zero"),
        ({}, {"sound": "no_such_sound"}, "unknown_sound"),
    ],
)
def test_each_reason(settings, kw, reason):
    d = ask(gate(**settings), **kw)
    assert d == es.Decision(False, reason) and d.reason_zh


def test_order_mute_beats_conversation_beats_night():
    g = gate(mute=True)
    assert ask(g, conversation=True, minute=23 * 60).reason == "hard_mute"
    assert ask(gate(), conversation=True, minute=23 * 60).reason == "conversation"


def test_night_window_crosses_midnight_and_can_be_turned_off():
    assert es.in_window("22:00", "07:00", 22 * 60) and es.in_window("22:00", "07:00", 0)
    assert not es.in_window("22:00", "07:00", 7 * 60) and not es.in_window("22:00", "07:00", NOON)
    assert es.in_window("13:00", "14:00", 13 * 60 + 30) and not es.in_window("13:00", "13:00", 13 * 60)
    assert ask(gate(night_quiet=False), minute=23 * 60).allowed
    # 讀不懂的時段：往安靜的方向錯
    assert ask(gate(night_start="25:99"), minute=NOON).reason == "night_quiet"


def test_social_throttle_gap_and_window():
    g = gate()
    t = 1000.0
    assert ask(g, "quack_happy", t).allowed
    g.played("quack_happy", t, preview=False)
    assert ask(g, "coo_love", t + es.MIN_GAP_S - 0.1).reason == "throttled"  # 換一個音效也一樣
    played = 1
    while played < es.MAX_PER_WINDOW:
        t += es.MIN_GAP_S
        name = ["coo_love", "sad_slide", "wink_click"][played % 3]
        assert ask(g, name, t).allowed, played
        g.played(name, t, preview=False)
        played += 1
    t += es.MIN_GAP_S
    assert ask(g, "grumble", t).reason == "throttled"  # 60 秒內已經 6 個
    assert ask(g, "grumble", 1000.0 + es.WINDOW_S + 0.1).allowed  # 最舊的那個過期了


def test_per_sound_cooldown_from_manifest():
    g2 = gate()
    g2.played("help_call", 0.0, preview=False)  # 狀態類：不受節流，但有 20 秒冷卻
    assert ask(g2, "help_call", 10.0).reason == "cooldown"
    assert ask(g2, "quack_hello", 0.5).allowed  # 狀態類不算進社交節流
    assert ask(g2, "help_call", 20.1).allowed


def test_preview_skips_switch_night_throttle_cooldown_but_not_mute_conversation_busy():
    g = gate(enabled=False)
    g.played("quack_happy", 0.0, preview=False)
    assert ask(g, "quack_happy", 0.1, minute=23 * 60, preview=True).allowed
    g.played("quack_happy", 0.2, preview=True)
    assert g._last["quack_happy"] == 0.0  # 試聽不算冷卻與節流
    assert ask(gate(mute=True), preview=True).reason == "hard_mute"
    assert ask(gate(), preview=True, conversation=True).reason == "conversation"
    assert ask(gate(), preview=True, playing=True).reason == "busy"


def test_preview_has_a_short_gap_and_does_not_affect_cues():
    g = gate(enabled=False, night_quiet=True)
    assert ask(g, "wink_click", 100.0, minute=3 * 60, preview=True).allowed  # 總開關關著、半夜：試聽照樣准
    assert ask(g, "quack_happy", 100.5, preview=True).reason == "preview_gap"  # 連按（換別的音效也一樣）
    assert ask(g, "quack_happy", 100.5 + es.PREVIEW_GAP_S, preview=True).allowed
    g2 = gate()
    assert ask(g2, "wink_click", 50.0, preview=True).allowed
    assert ask(g2, "quack_happy", 50.2).allowed  # duckd 的提示不受試聽間隔影響
    assert ask(gate(mute=True), "wink_click", 0.0, minute=3 * 60, preview=True).reason == "hard_mute"  # 本機靜音擋得住半夜試聽


# ---------------------------------------------------------------- 播放（音量覆寫、等級）


def test_play_sfx_uses_given_volume_capped_and_level_gain():
    sinks = []
    out = DuckAudioOut(lambda: sinks.append(CaptureSink()) or sinks[-1], PlaybackGate())
    out.gate.request_volume(0.2)  # 提示音音量
    r = out.play_sfx("quack_happy", volume=0.4)  # 表情音效音量（中等級 −6 dB）
    assert r.status == "played" and r.gain == pytest.approx(0.4)
    x, _ = read_wav(out.sounds_dir / "quack_happy.wav")
    expect = float(np.max(np.abs(x))) * 10 ** (-6 / 20) * 0.4
    assert float(np.max(np.abs(sinks[-1].samples()))) == pytest.approx(expect, rel=0.05)
    assert out.play_sfx("coo_love", volume=0.9).gain == pytest.approx(0.5)  # 夾到白天上限 0.5
    assert out.play_sfx("quack_happy", volume=0.4).reason == "cooldown"
    assert out.play_sfx("quack_happy", volume=0.4, ignore_cooldown=True).status == "played"


def test_audition_file_is_reproducible_and_level_scaled(tmp_path):
    a, b = tmp_path / "a.wav", tmp_path / "b.wav"
    order = sfx_synth.write_audition(a)
    sfx_synth.write_audition(b)
    assert a.read_bytes() == b.read_bytes()
    assert [o[1] for o in order] == [s.name for s in sfx_synth.SFX]
    x, rate = read_wav(a)
    total = sum(len(sfx_synth.render(s.name)) for s in sfx_synth.SFX) + len(sfx_synth.SFX) * round(sfx_synth.AUDITION_GAP_S * rate)
    assert len(x) == total
    peak = float(np.max(np.abs(x)))
    assert peak == pytest.approx(sfx_synth.PEAK * 10 ** (-6 / 20), abs=2e-3)  # 最大的是「中」等級


# ---------------------------------------------------------------- duck-voice 服務


pytest.importorskip("websockets")
sys.path.append(str(Path(__file__).resolve().parents[2] / "settings"))
from duck_audio import voice_service as vs  # noqa: E402


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def make_service(tmp_path, monkeypatch, settings):
    d = tmp_path / "settings"
    d.mkdir()
    (d / "settings.json").write_text(json.dumps({"schema": 1, "revision": 1, "values": settings}), encoding="utf-8")
    monkeypatch.setattr(vs.VoiceService, "mic_thread", lambda self: None)
    monkeypatch.setattr(vs.VoiceService, "apply_speaker_volume", lambda self: self._report())
    port = free_port()
    svc = vs.VoiceService("ws://127.0.0.1:9/duck-voice", d, mode="wake", wake_udp=None, control_udp=("127.0.0.1", port))
    sinks = []

    def sink():
        sinks.append(CaptureSink())
        return sinks[-1]

    svc._sink = sink
    svc.sfx.sink_factory = sink
    return svc, sinks, port


async def until(cond, timeout=5.0):
    t0 = time.time()
    while not cond():
        assert time.time() - t0 < timeout, "逾時"
        await asyncio.sleep(0.02)


def cue(sound="quack_happy", expression="happy"):
    return json.dumps({"v": 1, "kind": "expression_sound", "sound": sound, "expression": expression, "cause": "nous_express"}).encode()


def test_service_plays_cue_only_when_enabled_and_not_in_conversation(tmp_path, monkeypatch):
    svc, sinks, _ = make_service(tmp_path, monkeypatch, {"features.expression_sounds": True, "audio.expression_night_quiet": False,
                                                         "audio.expression_volume": 0.3})

    async def scenario():
        task = asyncio.ensure_future(svc.run())
        await until(lambda: svc._control_transport is not None)
        svc.on_control(cue())
        await until(lambda: len(sinks) == 1 and not svc._expr_lock.locked())
        assert float(np.max(np.abs(sinks[0].samples()))) <= 0.3 + 1e-4
        assert svc.expr_gate.counts["played"] == 1
        # 播完 0.5 秒內不聽喚醒詞
        svc.wake_tick()
        assert not svc.kws_on.is_set()
        await asyncio.sleep(es.KWS_TAIL_S + 0.05)
        svc.wake_tick()
        assert svc.kws_on.is_set()
        # 對話中：不播
        svc.on_control(b'{"v":1,"kind":"presence","state":"thinking"}')
        svc.on_control(cue("coo_love", "love"))
        await asyncio.sleep(0.1)
        assert len(sinks) == 1 and svc.expr_gate.counts["conversation"] == 1
        # 對話結束、但太密：節流
        svc.on_control(b'{"v":1,"kind":"presence","state":"idle"}')
        svc.on_control(cue("coo_love", "love"))
        await asyncio.sleep(0.1)
        assert len(sinks) == 1 and svc.expr_gate.counts["throttled"] == 1
        svc.on_control(b"garbage")
        svc.on_control(b'{"v":1,"kind":"expression_sound","sound":42}')
        svc.stop.set()
        task.cancel()

    asyncio.run(scenario())


def test_service_default_is_off(tmp_path, monkeypatch):
    svc, sinks, _ = make_service(tmp_path, monkeypatch, {})

    async def scenario():
        task = asyncio.ensure_future(svc.run())
        await until(lambda: svc._control_transport is not None)
        assert svc.expr_gate.settings.enabled is False
        svc.on_control(cue())
        await asyncio.sleep(0.1)
        assert sinks == [] and svc.expr_gate.counts["disabled"] == 1
        svc.stop.set()
        task.cancel()

    asyncio.run(scenario())


def test_preview_over_udp_replies_with_result(tmp_path, monkeypatch):
    svc, sinks, port = make_service(tmp_path, monkeypatch, {"audio.expression_volume": 0.25})  # 總開關關著也能試聽
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.setblocking(False)

    async def recv():
        t0 = time.time()
        while time.time() - t0 < 5:
            try:
                return json.loads(rx.recv(4096))
            except BlockingIOError:
                await asyncio.sleep(0.02)
        raise AssertionError("沒有回覆")

    async def scenario():
        task = asyncio.ensure_future(svc.run())
        await until(lambda: svc._control_transport is not None)
        rx.sendto(b'{"v":1,"kind":"sound_preview","sound":"wink_click"}', ("127.0.0.1", port))
        r = await recv()
        assert r["kind"] == "sound_result" and r["status"] == "played" and r["sound"] == "wink_click"
        assert r["gain"] == pytest.approx(0.25) and len(sinks) == 1
        rx.sendto(b'{"v":1,"kind":"sound_preview","sound":"nope"}', ("127.0.0.1", port))
        r = await recv()
        assert r["status"] == "refused" and r["reason"] == "unknown_sound" and r["reason_zh"]
        svc.on_control(b'{"v":1,"kind":"presence","state":"speaking"}')
        rx.sendto(b'{"v":1,"kind":"sound_preview","sound":"wink_click"}', ("127.0.0.1", port))
        r = await recv()
        assert r["status"] == "refused" and r["reason"] == "conversation"
        # duckd 的提示不回覆（只有試聽會回）
        svc.on_control(b'{"v":1,"kind":"presence","state":"idle"}')
        rx.sendto(cue(), ("127.0.0.1", port))
        await asyncio.sleep(0.2)
        with pytest.raises(BlockingIOError):
            rx.recv(4096)
        svc.stop.set()
        task.cancel()

    asyncio.run(scenario())
    rx.close()


def test_playback_error_is_reported_not_faked(tmp_path, monkeypatch):
    svc, sinks, port = make_service(tmp_path, monkeypatch, {})

    class Busy:
        def write(self, pcm):
            raise PlaybackError("aplay: Device or resource busy")

        def close(self):
            pass

    svc.sfx.sink_factory = Busy
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(5)

    async def scenario():
        task = asyncio.ensure_future(svc.run())
        await until(lambda: svc._control_transport is not None)
        rx.sendto(b'{"v":1,"kind":"sound_preview","sound":"wink_click"}', ("127.0.0.1", port))
        r = await asyncio.get_running_loop().run_in_executor(None, lambda: json.loads(rx.recv(4096)))
        assert r["status"] == "error" and "busy" in r["reason_zh"]
        assert "played" not in svc.expr_gate.counts and not svc._expr_lock.locked()
        svc.stop.set()
        task.cancel()

    asyncio.run(scenario())
    rx.close()


@pytest.mark.parametrize("settings, cap", [({"audio.expression_volume": 0.9}, 0.5), ({"audio.expression_volume": 0.9, "audio.volume_cap_day": 0.2}, 0.2)])
def test_preview_volume_is_capped_by_the_prompt_volume_cap(tmp_path, monkeypatch, settings, cap):
    """試聽（總開關關著）也走 PlaybackGate：表情音效音量再大，也夾到提示音音量上限（audio.volume_cap_day）。"""
    svc, sinks, port = make_service(tmp_path, monkeypatch, settings)
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(5)

    async def scenario():
        task = asyncio.ensure_future(svc.run())
        await until(lambda: svc._control_transport is not None)
        assert svc.expr_gate.settings.enabled is False
        rx.sendto(b'{"v":1,"kind":"sound_preview","sound":"coo_love"}', ("127.0.0.1", port))
        r = await asyncio.get_running_loop().run_in_executor(None, lambda: json.loads(rx.recv(4096)))
        assert r["status"] == "played" and r["gain"] == pytest.approx(cap)
        x, _ = read_wav(svc.sfx.sounds_dir / "coo_love.wav")
        level = sfx_synth.LEVEL_GAIN_DB[{s.name: s.level for s in sfx_synth.SFX}["coo_love"]]
        expect = float(np.max(np.abs(x))) * 10 ** (level / 20) * cap
        assert float(np.max(np.abs(sinks[-1].samples()))) == pytest.approx(expect, rel=0.05)
        # 馬上再按一次：試聽間隔擋下，不出聲
        rx.sendto(b'{"v":1,"kind":"sound_preview","sound":"coo_love"}', ("127.0.0.1", port))
        r = await asyncio.get_running_loop().run_in_executor(None, lambda: json.loads(rx.recv(4096)))
        assert (r["status"], r["reason"]) == ("refused", "preview_gap") and len(sinks) == 1
        svc.stop.set()
        task.cancel()

    asyncio.run(scenario())
    rx.close()


def id_cue(rid, sound="quack_happy", expression="happy"):
    return json.dumps({"v": 1, "kind": "expression_sound", "sound": sound, "expression": expression,
                       "cause": "local_express", "id": rid}).encode()


def test_cue_with_id_replies_played_at_start_or_refused_with_reason(tmp_path, monkeypatch):
    """duckd 本機手動表情（A2）：提示帶 id → 回 expression_sound_result。played＝第一段已寫進播放裝置（不等播完）。"""
    svc, sinks, port = make_service(tmp_path, monkeypatch, {"features.expression_sounds": True,
                                                            "audio.expression_night_quiet": False})
    playing_when_replied = []
    real_sink = svc.sfx.sink_factory

    def slow_sink():  # 每段寫入停一下：音效要比回覆慢很多才播完
        s = real_sink()
        w = s.write

        def write(pcm):
            w(pcm)
            time.sleep(0.01)
        s.write = write
        return s
    svc.sfx.sink_factory = slow_sink
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(5)

    def recv():
        r = json.loads(rx.recv(4096))
        playing_when_replied.append(svc.sfx.is_playing)
        return r

    async def scenario():
        loop = asyncio.get_running_loop()
        task = asyncio.ensure_future(svc.run())
        await until(lambda: svc._control_transport is not None)
        rx.sendto(id_cue("a1"), ("127.0.0.1", port))
        r = await loop.run_in_executor(None, recv)
        assert r == {"v": 1, "kind": "expression_sound_result", "id": "a1", "played": True, "reason": None}
        assert playing_when_replied == [True]  # 開始播就回，不等播完
        await until(lambda: not svc._expr_lock.locked())
        # 對話中：沒播，帶原因
        svc.on_control(b'{"v":1,"kind":"presence","state":"listening"}')
        rx.sendto(id_cue("a2", "coo_love", "love"), ("127.0.0.1", port))
        r = await loop.run_in_executor(None, recv)
        assert r["id"] == "a2" and r["played"] is False and r["reason"] == "conversation"
        svc.stop.set()
        task.cancel()

    asyncio.run(scenario())
    rx.close()


def test_cue_with_id_reports_playback_error_as_not_played(tmp_path, monkeypatch):
    svc, sinks, port = make_service(tmp_path, monkeypatch, {"features.expression_sounds": True,
                                                            "audio.expression_night_quiet": False})

    class Busy:
        def write(self, pcm):
            raise PlaybackError("aplay: Device or resource busy")

        def close(self):
            pass

    svc.sfx.sink_factory = Busy
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(5)

    async def scenario():
        task = asyncio.ensure_future(svc.run())
        await until(lambda: svc._control_transport is not None)
        rx.sendto(id_cue("b1"), ("127.0.0.1", port))
        r = await asyncio.get_running_loop().run_in_executor(None, lambda: json.loads(rx.recv(4096)))
        assert r["id"] == "b1" and r["played"] is False and r["reason"] == "playback_error"
        svc.stop.set()
        task.cancel()

    asyncio.run(scenario())
    rx.close()
