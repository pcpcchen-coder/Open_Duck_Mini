"""ADR-0032 §4.1.2：導航任務中的停止句——任務心跳、`mission_ack`、`stop_phrase`。

假 duckd（UDP）＋假麥克風＋假 KWS 引擎測規則；有模型時另跑真的引擎吃合成語音 fixture（**不是辨識率**）。
沒有一項是漏聽率、誤觸率或反應時間的驗證。
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time

import numpy as np
import pytest

from duck_audio import stop_phrase as sp
from duck_audio import voice_service as vs
from duck_audio.kws import AUDIO_ROOT, KWS_RATE, MODEL_DIRS, WakeConfig, WakeEngine
from duck_audio.stop_phrase import ListenInputs, MissionListen
from duck_audio.wavio import read_wav

HB = {"v": 1, "kind": "mission", "id": "m1", "active": True, "origin": "voice", "ttl_s": 1.0}
#: 等一個條件最多等多久（秒）。只是「壞掉時不要永遠等」的上限，條件成立就馬上往下走。CI 變慢時最久的一項實測 7.5 s，取 4 倍。
WAIT_S = 30.0
#: 心跳停了以後最多多久要收掉（ttl 1 s＋每 0.1 s 檢查一次；留餘裕）。這個要收緊：收太慢是真的問題。
EXPIRE_S = 5.0


def inputs(**kw):
    d = dict(enabled=True, engine_error=None, mic_state="ok", fed_at=None, self_playback=False)
    d.update(kw)
    return ListenInputs(**d)


# ---------------------------------------------------------------- 規則（純邏輯）


def test_heartbeat_starts_and_expires_after_ttl():
    m = MissionListen()
    assert m.on_heartbeat(HB, 10.0) and m.active(10.5) and m.id == "m1" and m.origin == "voice"
    assert not m.tick(10.9) and m.tick(11.0) and not m.active(11.0) and m.id is None


def test_ttl_is_capped_at_one_second():
    m = MissionListen()
    m.on_heartbeat({**HB, "ttl_s": 30}, 0.0)
    assert m.active(0.99) and not m.active(1.0)


def test_active_false_ends_only_its_own_mission_and_gets_no_ack():
    m = MissionListen()
    m.on_heartbeat(HB, 0.0)
    assert not m.on_heartbeat({**HB, "id": "other", "active": False}, 0.1) and m.active(0.2)
    assert not m.on_heartbeat({**HB, "active": False}, 0.2) and not m.active(0.3)


@pytest.mark.parametrize("bad", [{"id": ""}, {"id": 5}, {"id": "x" * 65}, {"active": "yes"}, {"ttl_s": 0}, {"ttl_s": -1},
                                 {"ttl_s": True}, {"ttl_s": float("nan")}, {"ttl_s": "1"}])
def test_malformed_heartbeat_ignored_no_ack(bad):
    m = MissionListen()
    assert not m.on_heartbeat({**HB, **bad}, 0.0) and not m.active(0.0)


def test_ack_reasons_in_order():
    m = MissionListen()
    m.on_heartbeat(HB, 100.0)
    assert m.ack(inputs(enabled=False), 100.0)["reason"] == "disabled"
    assert m.ack(inputs(engine_error="model_not_loaded"), 100.0)["reason"] == "model_not_loaded"
    assert m.ack(inputs(engine_error="weird"), 100.0)["reason"] == "error"
    assert m.ack(inputs(mic_state="recovering"), 100.0)["reason"] == "no_mic"
    assert m.ack(inputs(), 101.0)["reason"] == "starting"  # 任務剛開始，還沒吃到聲音
    assert m.ack(inputs(), 102.5)["reason"] == "no_mic"  # 過了寬限期還沒聲音
    a = m.ack(inputs(fed_at=102.3), 102.5)
    assert a == {"v": 1, "kind": "mission_ack", "id": "m1", "listening": True, "reason": None, "degraded": None}
    assert m.ack(inputs(fed_at=101.9), 102.5)["listening"] is False  # 聲音斷了 0.6 s


def test_audio_from_before_this_mission_does_not_count():
    m = MissionListen()
    m.on_heartbeat(HB, 0.0)
    m.tick(1.0)
    m.on_heartbeat({**HB, "id": "m2"}, 1.2)
    assert m.ack(inputs(fed_at=1.1), 1.3)["reason"] == "starting"


def test_degraded_only_when_listening():
    m = MissionListen()
    m.on_heartbeat(HB, 0.0)
    assert m.ack(inputs(fed_at=0.4, self_playback=True), 0.5)["degraded"] == "self_playback"
    off = m.ack(inputs(enabled=False, self_playback=True), 0.5)
    assert off["listening"] is False and off["degraded"] is None


def test_stop_event_carries_mission_id_and_is_not_repeated():
    m = MissionListen()
    assert m.stop_event("STOP_YAZI_TING", 0.0) is None  # 沒有任務：不送
    m.on_heartbeat(HB, 0.0)
    e = m.stop_event("STOP_YAZI_TING", 0.3)
    assert e == {"v": 1, "kind": "stop_phrase", "keyword_id": "STOP_YAZI_TING", "t_ms": 300, "mission_id": "m1"}
    assert m.stop_event("STOP_YAZI_TING", 0.8) is None  # 同一句 1 s 內不重送
    assert m.stop_event("STOP_YAZI_ZAIZHEDENG", 0.8) is not None
    m.on_heartbeat(HB, 0.9)
    assert m.stop_event("STOP_YAZI_TING", 1.4) is not None
    assert m.stop_event("STOP_YAZI_TING", 5.0) is None  # 任務過期


def test_stop_phrase_list_starts_with_the_duck_name_and_loads():
    cfg = WakeConfig.load(vs.STOP_CONFIG)
    assert cfg.model in MODEL_DIRS and cfg.status == "uncalibrated"
    for e in cfg.entries:
        assert e["text"].startswith("鴨子") and e["tokens"].startswith("y ā z i ") and e["id"].startswith("STOP_")
    wake_ids = {e["id"] for e in WakeConfig.load(vs.WAKE_CONFIG).entries}
    assert not wake_ids & {e["id"] for e in cfg.entries}


def test_messages_have_no_audio_fields():
    m = MissionListen()
    m.on_heartbeat(HB, 0.0)
    assert set(m.ack(inputs(), 0.1)) == {"v", "kind", "id", "listening", "reason", "degraded"}
    assert set(m.stop_event("STOP_YAZI_TING", 0.1)) == {"v", "kind", "keyword_id", "t_ms", "mission_id"}


# ---------------------------------------------------------------- 接上服務：假 duckd（UDP）、假麥克風、假引擎


class FakeEngine:
    """喚醒和停止句共用的假引擎。`fire` 設成 True：停止句引擎下一塊回報一次停止句。"""

    instances: list["FakeEngine"] = []
    fire = False

    def __init__(self, cfg, spotter):
        self.stop = cfg.entries[0]["id"].startswith("STOP_")
        self.fed = 0
        FakeEngine.instances.append(self)

    def reset(self):
        pass

    def accept(self, chunk, quiet=None):
        from duck_audio.kws import WakeEvent

        self.fed += 1
        if self.stop and FakeEngine.fire:
            FakeEngine.fire = False
            return [WakeEvent("STOP_YAZI_TING", 0.0)]
        return []

    def group_of(self, k):
        return k

    @classmethod
    def stop_engine(cls):
        return next((e for e in cls.instances if e.stop), None)


def _free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Duckd:
    """假 duckd：從一個埠送心跳／presence 到 duck-voice 的控制埠，在另一個埠收 ack 與停止句。"""

    def __init__(self, ctl_port):
        self.rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.rx.bind(("127.0.0.1", 0))
        self.rx.setblocking(False)
        self.tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.ctl = ("127.0.0.1", ctl_port)
        self.got: list[dict] = []
        self.sent: list[dict] = []

    @property
    def addr(self):
        return self.rx.getsockname()

    def send(self, msg):
        self.sent.append(msg)
        self.tx.sendto(json.dumps(msg).encode(), self.ctl)

    def drain(self):
        while True:
            try:
                self.got.append(json.loads(self.rx.recv(4096)))
            except BlockingIOError:
                return self.got

    def acks(self):
        return [m for m in self.drain() if m["kind"] == "mission_ack"]

    def close(self):
        self.rx.close()
        self.tx.close()


def _service(tmp_path, monkeypatch, settings=None, stop_config=None):
    from duck_audio import kws

    FakeEngine.instances = []
    FakeEngine.fire = False
    monkeypatch.setattr(vs, "WakeEngine", FakeEngine)
    monkeypatch.setattr(kws, "build_spotter", lambda cfg, models_dir=None: None)
    if stop_config is not None:
        monkeypatch.setattr(vs, "STOP_CONFIG", stop_config)

    class FakeSource:
        def __init__(self, *a, **kw):
            pass

        def read(self):
            time.sleep(0.02)  # 一框 20 ms
            return np.zeros((320, 2), np.float32)

        def close(self):
            pass

    monkeypatch.setattr(vs, "ArecordSource", FakeSource)
    d = tmp_path / "settings"
    d.mkdir()
    if settings:
        (d / "settings.json").write_text(json.dumps({"schema": 1, "revision": 1, "values": settings}), encoding="utf-8")
    ctl = _free_port()
    duckd = Duckd(ctl)
    svc = vs.VoiceService("ws://127.0.0.1:9/duck-voice", d, mode="wake", wake_udp=duckd.addr, control_udp=("127.0.0.1", ctl))
    monkeypatch.setattr(svc, "_probe_mic", lambda: (None, None))
    svc._sink = lambda: (_ for _ in ()).throw(RuntimeError("測試不出聲"))
    return svc, duckd


async def _until(cond, timeout=WAIT_S):
    t0 = time.monotonic()
    while not cond():
        assert time.monotonic() - t0 < timeout, "等太久"
        await asyncio.sleep(0.02)


async def _hold(duckd, cond, *msgs, timeout=WAIT_S):
    """一邊送心跳一邊等條件成立。不要用「送幾秒就看結果」：機器慢的時候結果還沒來。"""
    t0 = time.monotonic()
    while not cond():
        assert time.monotonic() - t0 < timeout, "等太久"
        for m in msgs:
            duckd.send(m)
        await asyncio.sleep(0.05)


def test_service_listens_only_during_mission_acks_and_sends_stop(tmp_path, monkeypatch):
    svc, duckd = _service(tmp_path, monkeypatch)

    async def scenario():
        task = asyncio.ensure_future(svc.run())
        await _until(lambda: FakeEngine.stop_engine() is not None and svc.mic_status == "on")
        await asyncio.sleep(0.4)
        assert FakeEngine.stop_engine().fed == 0 and duckd.drain() == []  # 沒有任務：不聽停止句、不回 ack
        await _hold(duckd, lambda: duckd.acks() and duckd.acks()[-1]["listening"], HB)
        acks = duckd.acks()
        assert all(a["id"] == "m1" for a in acks)
        assert acks[-1]["listening"] is True and acks[-1]["reason"] is None and acks[-1]["degraded"] is None
        assert FakeEngine.stop_engine().fed > 0

        # 對話中（Nous 說話）：喚醒詞不聽，停止句照聽，回 degraded
        duckd.send({"v": 1, "kind": "presence", "state": "speaking"})
        await _hold(duckd, lambda: not svc.kws_on.is_set() and duckd.acks()[-1]["degraded"] == "self_playback", HB)
        assert duckd.acks()[-1]["listening"] is True
        fed = FakeEngine.stop_engine().fed
        await _hold(duckd, lambda: FakeEngine.stop_engine().fed > fed + 1, HB)

        # 偵測到停止句 → 送 stop_phrase，帶任務 id，只有代號和時間
        FakeEngine.fire = True
        await _hold(duckd, lambda: any(m["kind"] == "stop_phrase" for m in duckd.drain()), HB)
        stops = [m for m in duckd.drain() if m["kind"] == "stop_phrase"]
        assert len(stops) == 1
        assert set(stops[0]) == {"v", "kind", "keyword_id", "t_ms", "mission_id"}
        assert stops[0]["keyword_id"] == "STOP_YAZI_TING" and stops[0]["mission_id"] == "m1"

        # 不再送心跳：ttl 過了就不聽
        await _until(lambda: not svc.stop_on.is_set(), EXPIRE_S)
        fed = FakeEngine.stop_engine().fed
        await asyncio.sleep(0.4)
        assert FakeEngine.stop_engine().fed <= fed + 1  # 停的那一刻可能正在吃最後一塊；還在聽的話會多 4 塊

        # active:false 立刻結束：直接交給服務，不必猜「多久算立刻」
        svc.on_control(json.dumps({**HB, "id": "m2"}).encode())
        assert svc.stop_on.is_set()
        svc.on_control(json.dumps({**HB, "id": "m2", "active": False}).encode())
        assert not svc.stop_on.is_set()
        svc.stop.set()
        task.cancel()

    try:
        asyncio.run(scenario())
    finally:
        duckd.close()


def test_listening_disabled_by_settings_reports_disabled(tmp_path, monkeypatch):
    svc, duckd = _service(tmp_path, monkeypatch, settings={"privacy.wake_listening": False})

    async def scenario():
        task = asyncio.ensure_future(svc.run())
        await _hold(duckd, lambda: len(duckd.acks()) >= 3, HB)
        assert all(a["listening"] is False and a["reason"] == "disabled" for a in duckd.acks())
        assert svc.mic_status == "off"  # 設定關掉就不開麥克風，任務也不會偷開
        svc.stop.set()
        task.cancel()

    try:
        asyncio.run(scenario())
    finally:
        duckd.close()


def test_stop_list_failing_to_load_reports_model_not_loaded_but_wake_still_runs(tmp_path, monkeypatch):
    bad = tmp_path / "stop.json"
    bad.write_text("{}", encoding="utf-8")
    svc, duckd = _service(tmp_path, monkeypatch, stop_config=bad)

    async def scenario():
        task = asyncio.ensure_future(svc.run())
        await _until(lambda: svc.mic_status == "on")
        await _hold(duckd, lambda: len(duckd.acks()) >= 3, HB)
        assert duckd.acks()[-1] == {"v": 1, "kind": "mission_ack", "id": "m1", "listening": False, "reason": "model_not_loaded",
                                      "degraded": None}
        assert FakeEngine.stop_engine() is None and any(not e.stop for e in FakeEngine.instances)
        svc.stop.set()
        task.cancel()

    try:
        asyncio.run(scenario())
    finally:
        duckd.close()


def test_mic_dead_reports_no_mic(tmp_path, monkeypatch):
    """麥克風沒有聲音（假麥克風讀不到）：任務中回 no_mic，不假裝在聽。"""
    from duck_audio.capture import CaptureStalled

    svc, duckd = _service(tmp_path, monkeypatch)

    class Dead:
        def __init__(self, *a, **kw):
            pass

        def read(self):
            time.sleep(0.05)
            raise CaptureStalled("麥克風沒有聲音（測試）")

        def close(self):
            pass

    monkeypatch.setattr(vs, "ArecordSource", Dead)

    async def scenario():
        task = asyncio.ensure_future(svc.run())
        await _hold(duckd, lambda: duckd.acks() and duckd.acks()[-1]["reason"] == "no_mic", HB)
        k = len(duckd.acks())
        await _hold(duckd, lambda: len(duckd.acks()) >= k + 5, HB)
        acks = duckd.acks()
        assert all(a["listening"] is False for a in acks)
        assert {a["reason"] for a in acks[k:]} == {"no_mic"}  # 麥克風還沒失敗前可以是 starting；之後不會退回去
        svc.stop.set()
        task.cancel()

    try:
        asyncio.run(scenario())
    finally:
        duckd.close()


@pytest.mark.parametrize("stuck", ["disk", "amixer"])
def test_slow_disk_or_amixer_does_not_hold_up_acks_or_stop_phrase(tmp_path, monkeypatch, stuck):
    """寫回報檔（fsync）或查喇叭音量卡住時，心跳照回、停止句照送。放開之前一直卡著，所以不看時間。"""
    svc, duckd = _service(tmp_path, monkeypatch)
    monkeypatch.setattr(sp, "MAX_TTL_S", 1000.0)  # 這裡不測過期：機器慢到心跳斷 1 秒時，假停止句不會剛好被丟掉
    hb = {**HB, "ttl_s": 1000.0}
    from duck_settings import reader  # 服務建好後才找得到（voice_service 會加路徑）

    entered, release, gave_up = threading.Event(), threading.Event(), threading.Event()

    def block(*a, **kw):
        entered.set()
        if not release.wait(WAIT_S * 2):  # 沒人放開＝事件迴圈被卡住，跑不到下面的 release
            gave_up.set()

    if stuck == "disk":
        monkeypatch.setattr(reader.os, "fsync", block)
    else:
        svc.speaker = "plughw:CARD=FAKE,DEV=0"

        class StuckMixer:
            def __init__(self, card):
                self.card, self.control = card, "PCM"

            def get(self):
                block()
                raise vs.MixerError("測試")

        svc.mixer_factory = StuckMixer

    async def scenario():
        task = asyncio.ensure_future(svc.run())
        await _until(entered.is_set)
        await _hold(duckd, lambda: duckd.acks() and duckd.acks()[-1]["listening"], hb)
        FakeEngine.fire = True
        await _hold(duckd, lambda: any(m["kind"] == "stop_phrase" for m in duckd.drain()), hb)
        assert not gave_up.is_set()  # 到這裡都還卡著，不是等到自己放開
        release.set()
        report = tmp_path / "settings" / "applied" / "duck-voice.json"
        await _until(report.is_file)  # 放開後回報檔照樣寫出來
        svc.stop.set()
        task.cancel()

    try:
        asyncio.run(scenario())
    finally:
        release.set()
        duckd.close()


def test_chores_run_in_order_without_repeats_and_survive_errors():
    from duck_audio.chores import Chores

    c, done, go, started = Chores(), [], threading.Event(), threading.Event()

    def first():
        started.set()
        go.wait(WAIT_S)
        done.append("first")

    def bad():
        done.append("bad")
        raise RuntimeError("測試")

    end = threading.Event()
    c.submit(first)
    assert started.wait(WAIT_S)
    for fn in (bad, bad, first, end.set):  # bad 還在排隊：不重複；first 正在做：做完再做一次
        c.submit(fn)
    go.set()
    assert end.wait(WAIT_S) and done == ["first", "bad", "first"]


def test_stop_phrase_module_never_writes_audio():
    import re
    from pathlib import Path

    text = (Path(sp.__file__)).read_text(encoding="utf-8")
    for banned in ("write_wav", "wave.open", "np.save", ".tofile(", "write_bytes", "write_text", "socket"):
        assert banned not in text
    assert not re.search(r"(?<![.\w])open\(", text)


# ---------------------------------------------------------------- 真的引擎（有模型時）：合成語音，**不是辨識率**


def _have_runtime() -> bool:
    try:
        import sherpa_onnx  # noqa: F401
    except ImportError:
        return False
    return (AUDIO_ROOT / "models" / MODEL_DIRS["kws-zh-en"][0] / "tokens.txt").exists()


@pytest.mark.skipif(not _have_runtime(), reason="沒有 sherpa-onnx 或 KWS 模型（tools/fetch_models.py kws-zh-en）")
def test_real_engine_loads_stop_list_and_ignores_non_stop_sentences():
    """煙霧測試：停止句清單在真的模型上建得起來；不是停止句的合成句子（含「鴨子」「停」）不觸發。

    MeloTTS 的合成聲音連喚醒詞也幾乎認不出（2026-11-25 紀錄 1／9），所以這裡**不**斷言停止句被抓到——
    抓不抓得到要用真人在鴨子上量（ADR-0032 §4.1 第 2 點）。"""
    eng = WakeEngine(WakeConfig.load(vs.STOP_CONFIG))
    man = json.loads((AUDIO_ROOT / "fixtures" / "manifest.json").read_text(encoding="utf-8"))
    files = [f for f in man["files"] if f["role"] in ("stop_negative", "negative")]
    assert len(files) >= 7
    events = []
    for f in files:
        x, rate = read_wav(AUDIO_ROOT / "fixtures" / f["file"])
        assert rate == KWS_RATE
        y = np.concatenate([np.zeros(8000, np.float32), x, np.zeros(16000, np.float32)])
        for i in range(0, len(y), 1600):
            events += eng.accept(y[i : i + 1600])
    assert events == []
    stops = [f for f in man["files"] if f["role"] == "stop_phrase"]
    assert len(stops) == 6 and all(f["text"].startswith("鴨子") for f in stops)
