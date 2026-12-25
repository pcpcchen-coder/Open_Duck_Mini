"""duck-voice：鴨子端的語音服務。

**預設模式 `wake`（路線 2，使用者 2026-11-26 決定）**：只做本機喚醒詞偵測。聽到喚醒詞 → 播本機提示音 →
把 `wake_word` 用 UDP 丟給 duckd（由它轉成 duck-link 的 `wake_word` 事件，叫 Pi 上 Chromium 的 Nous 頁面開始對話）。
對話的收音與播放由 Chromium 做，**不經過這個服務**，也不經過變聲。這個模式下音訊完全不離開這個行程。

    python -m duck_audio.voice_service --settings-dir ~/duck/settings

**`--mode native`（實驗，未採用）**：原生上下行通道——喚醒後把語音送到 Nous 端的 `/duck-voice`、把回話變聲後播出。
路線 2 定案前寫的，對模擬的 Nous 跑通過；Nous 端沒有採用，留著當實驗，不是鴨子現有的能力。

    python -m duck_audio.voice_service --mode native --url ws://127.0.0.1:8791/duck-voice --settings-dir ~/duck/settings

- 介面：`protocol/proposals/d-duck-voice-media-channel.md`（duck-voice v0）。規則在 `session.py`。
- 麥克風：XVF3800 的處理後聲道（ch0）；喇叭：自動找（`speaker.py`，卡名以 CD002 開頭的 USB 音效卡），同時把播出的聲音送給 XVF3800 當回音消除的參考。
- 麥克風卡住（開機後 XVF3800 偶爾起在異常模式，開得起來但沒有資料）：`mic_health.py` 的規則偵測，
  送晶片自己的 REBOOT 指令恢復（`xvf3800.py`）；救不回來就在設定頁照實顯示「麥克風沒有聲音」，不假裝在聽。
- 設定：只從「鴨子設定」（`robot/settings`，ADR-0019）讀，每秒看一次；`privacy.wake_listening` 關掉時**不開麥克風**。
- 隱私（ADR-0003 §6）：喚醒前的音訊只經過喚醒引擎，在記憶體裡用完就丟；這個檔案沒有任何寫檔的程式；
  log 只有狀態與計數，沒有音訊、沒有辨識文字。只有 `LISTENING` 狀態的音訊會離開這個行程，而且只送到 loopback。
- 不碰舵機、不呼叫 duckd 的內部函式。要讓 duckd 做動作，用 `--notify-duckd` 把狀態用 UDP 丟給它
  （duckd 那一端還沒做，預設關；見 `docs/validation/voice-duck-side-2026-11-26.md` 給 A 線的清單）。

驗證層級見 `robot/audio/README.md`。
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import logging
import signal
import socket
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import numpy as np

from . import mission_say, xvf3800
from .call_out import PLAY_LIMIT_S, CallConfig, CallInputs, CallListen, ClipError, is_mock_clip, read_local_clip, say_result
from .capture import MIC_DEVICE, ArecordSource, CaptureError, CaptureStalled
from .chores import Chores
from .mic_health import MicHealth
from .expression_sound import KWS_TAIL_S, ExpressionSoundGate, SoundSettings
from .kws import AUDIO_ROOT, KWS_RATE, WakeConfig, WakeEngine, WakeRuntimeMissing
from .playback import AplaySink, DuckAudioOut, GateConfig, PlaybackError, PlaybackGate, RefSink, StreamPlayer, TeeSink
from .mixer import TOLERANCE_PCT, MixerError, SpeakerMixer, card_of
from .speaker import SpeakerNotFound, find_speaker
from .session import Action, SessionConfig, State, VoiceSession
from .stop_phrase import MIC_BAD_STATES, ListenInputs, MissionListen
from .voice import make_voice_changer

log = logging.getLogger("duck-voice")
PROTOCOL = 0
UPLINK = {"rate": KWS_RATE, "format": "s16le", "channels": 1, "frame_ms": 20}
DOWNLINK = {"rate": 24000, "format": "s16le", "channels": 1}
SPEAKER = None  # 啟動時用 speaker.find_speaker() 找（換喇叭不用改程式）
SETTINGS_SERVICE = "duck-voice"
WAKE_CONFIG = AUDIO_ROOT / "config" / "wake_keywords.json"
#: 導航任務中的停止句（ADR-0032 §4.1）：同一個模型、另一組關鍵詞、另一個開關
STOP_CONFIG = AUDIO_ROOT / "config" / "stop_phrases.json"
#: 叫人起床（ADR-0035，`--call-out` 才用）：回答的關鍵詞、本機句與音量
ANSWER_CONFIG = AUDIO_ROOT / "config" / "call_answers.json"
CALL_CONFIG = AUDIO_ROOT / "config" / "call_out.json"
MISSION_SAY_CONFIG = AUDIO_ROOT / "config" / "mission_say.json"

#: 設定鍵 → 這個服務用到的值（登記在 robot/settings/duck_settings/schema.py）。
KEYS = (
    "features.wake_word", "privacy.wake_listening", "audio.wake_keyword", "audio.wake_sensitivity", "audio.wake_holdoff_s",
    "audio.volume", "audio.volume_cap_day", "audio.volume_cap_night", "audio.mute", "features.sound_effects",
    "audio.speaker_volume",
    # 表情音效（ADR-0024）
    "features.expression_sounds", "audio.expression_volume", "audio.expression_night_quiet", "audio.night_start", "audio.night_end",
)
#: 每隔幾秒重新確認一次喇叭的硬體音量（喇叭拔插後混音器會回到驅動的預設值；別人用 alsamixer 改了也會被改回設定值）。
SPEAKER_VOLUME_CHECK_S = 5.0
#: 只有實驗的 native 模式用得到、設定頁上沒有的值（路線 2 不適用，所以不做成看起來有效的開關）。
NATIVE_DEFAULTS = {
    "audio.voice_changer": "phase_vocoder", "audio.voice_semitones": 5.0, "audio.voice_formant_ratio": 1.12,
    "audio.listen_no_speech_s": 8.0, "audio.listen_end_silence_s": 1.5, "audio.listen_max_s": 30.0, "audio.reply_timeout_s": 15.0,
    "audio.aec_reference": True, "audio.barge_in": False,
}
WAKE_UDP = ("127.0.0.1", 8793)  # duckd 的感知輸入埠
CONTROL_UDP = ("127.0.0.1", 8794)  # 這個服務收「現在的對話狀態」的埠（duckd 或終端送）
#: 這些狀態下不聽喚醒詞（對話進行中；Chromium 在用麥克風與喇叭）。
BUSY_STATES = ("wake", "listening", "thinking", "speaking", "working")


class EnergyVad:
    """依底噪調整的能量門檻（XVF3800 的 ch0 有自動增益，固定門檻不能用）。只回答「這一框像不像有人在說話」。

    底噪＝最近的最小 RMS（往下立刻跟、往上慢慢漲）。**未校準**：倍數與下限是 2026-11-26 在一個房間裡看讀值定的。
    """

    def __init__(self, ratio: float = 3.0, floor_min: float = 1e-4, rise: float = 1.002) -> None:
        self.ratio, self.floor_min, self.rise = ratio, floor_min, rise
        self.floor = 0.0

    def update(self, frame: np.ndarray) -> bool:
        rms = float(np.sqrt(np.mean(frame * frame)))
        if self.floor <= 0.0 or rms < self.floor:
            self.floor = max(rms, self.floor_min)
        else:
            self.floor = min(self.floor * self.rise, rms)
        return rms > self.floor * self.ratio


def loopback_url(url: str) -> str:
    """語音只能送到 loopback（經 SSH 通道到 Mac）；其他位址直接拒絕。"""
    u = urlparse(url)
    host = u.hostname or ""
    ok = host == "localhost"
    if not ok:
        try:
            ok = ipaddress.ip_address(host).is_loopback
        except ValueError:
            ok = False
    if u.scheme != "ws" or not ok:
        raise ValueError(f"duck-voice 只連 loopback 的 ws://（收到 {url}）")
    return url


class _Saying:
    """正在播的一句任務短句。"""

    def __init__(self, mid: str, n: int, t0: float) -> None:
        self.mid, self.n, self.t0 = mid, n, t0
        self.sink = None
        self.why: str | None = None  # 被停掉的原因
        self.over = False


class VoiceService:
    def __init__(self, url: str, settings_dir: Path | None, mic_device: str | None = None, speaker: str | None = SPEAKER,
                 notify_duckd: tuple[str, int] | None = None, models_dir: Path | None = None, mode: str = "wake",
                 wake_udp: tuple[str, int] | None = WAKE_UDP, control_udp: tuple[str, int] | None = CONTROL_UDP,
                 call_out: bool = False, call_clip: Path | None = None, mission_say_on: bool = False) -> None:
        if mode not in ("wake", "native"):
            raise ValueError("mode 必須是 wake 或 native")
        self.mode = mode
        self.wake_udp, self.control_udp = wake_udp, control_udp
        self._wake_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._holdoff_until = 0.0
        self._busy_until = 0.0
        self.wake_sent = 0
        self.url = loopback_url(url)
        self.mic_device, self.speaker = mic_device, speaker
        self._speaker_error: str | None = None
        self.models_dir = models_dir
        self.session = VoiceSession()
        self.gate = PlaybackGate()
        self.values: dict = {}
        self.watcher = self._make_watcher(settings_dir)
        self.loop: asyncio.AbstractEventLoop | None = None
        self.ws = None
        self.kws_on = threading.Event()
        self.kws_reload = threading.Event()
        self.mic_wanted = threading.Event()
        self.stop = threading.Event()
        self.sfx = DuckAudioOut(self._sink, self.gate)
        #: 表情音效（ADR-0024）：duckd 的提示與設定頁的試聽都經過這個閘門
        m = self.sfx.manifest()
        self.expr_gate = ExpressionSoundGate(frozenset(e["name"] for e in m["sounds"]),
                                             {e["name"]: float(e["cooldown_s"]) for e in m["sounds"]})
        self._expr_lock = threading.Lock()
        self._control_transport = None
        #: 鴨子自己出聲後，這個時間之前不偵測喚醒詞（麥克風緩衝與殘響；播的時候本來就不偵測）
        self._quiet_until = 0.0
        self.player = StreamPlayer(self._sink, self.gate, self._shifter, in_rate=DOWNLINK["rate"],
                                   on_started=lambda: self._post(self._on_play_started),
                                   on_done=lambda reason: self._post(self._on_play_done, reason),
                                   on_level=self._on_level)
        self._notify_addr = notify_duckd
        self._notify_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM) if notify_duckd else None
        self._level = 0.0
        self.mic_status = "off"
        self.health = MicHealth()
        #: 停止句（ADR-0032 §4.1.2）：任務心跳有效時才偵測；和喚醒詞的開關（`kws_on`）分開
        self.mission = MissionListen()
        self.stop_on = threading.Event()
        self._stop_fed_at: float | None = None
        self.stop_engine_error: str | None = None
        #: 叫人起床（ADR-0035）：沒開就不載入回答引擎，收到的訊息一律回 `disabled`
        self.call_cfg = CallConfig.load(CALL_CONFIG, AUDIO_ROOT, call_clip) if call_out else None
        self.call = CallListen()
        self.answer_on = threading.Event()
        self._answer_fed_at: float | None = None
        self.answer_engine_error: str | None = None if call_out else "disabled"
        self._call_out = DuckAudioOut(self._call_sink, self.gate)
        self._call_live = None  # 正在播的 sink（要能馬上停）
        self._call_playing = False
        self._call_seq = 0  # 第幾次播放（逾時只能停掉它自己那一次）
        self._call_for: str | None = None  # 正在播的是哪一張委託單
        self._call_abort: str | None = None  # 停掉這一次播放的原因
        #: 任務途中的短句（「我繼續走了」）：沒開就一律回 `disabled`
        self.say_lines = mission_say.load_lines(MISSION_SAY_CONFIG, AUDIO_ROOT) if mission_say_on else dict.fromkeys(mission_say.SAYS)
        self.say_on = mission_say_on
        self._said = mission_say.SaidLog()
        self._saying: _Saying | None = None  # 正在播的那一句
        self._presence_state = "idle"
        self._health_reported = ""
        self.wakes = 0
        #: 喇叭硬體音量（`audio.speaker_volume`）：實際回讀到的值與失敗原因。對話的聲音只能靠它調（Chromium 直接播）。
        self.mixer_factory = SpeakerMixer
        self._mixer: SpeakerMixer | None = None
        self.speaker_volume_actual: int | None = None
        self.speaker_volume_error = ""
        self._chores = Chores()

    # ---- 設定 ----

    def _make_watcher(self, directory: Path | None):
        sibling = Path(__file__).resolve().parents[2] / "settings"
        if (sibling / "duck_settings").is_dir() and str(sibling) not in sys.path:
            sys.path.append(str(sibling))
        from duck_settings.reader import Watcher  # noqa: PLC0415

        w = Watcher(directory, SETTINGS_SERVICE)
        w.poll(force=True)
        return w

    def apply_settings(self, t: float) -> list[Action]:
        v = {**NATIVE_DEFAULTS, **{k: self.watcher.view.values[k] for k in KEYS}}
        old, self.values = self.values, v
        self.gate.cfg = GateConfig(volume_cap_day=v["audio.volume_cap_day"], volume_cap_night=v["audio.volume_cap_night"])
        self.gate.state.hard_mute = bool(v["audio.mute"])
        self.gate.request_volume(v["audio.volume"])
        self.expr_gate.settings = SoundSettings(
            enabled=bool(v["features.expression_sounds"]), volume=float(v["audio.expression_volume"]),
            night_quiet=bool(v["audio.expression_night_quiet"]), night_start=str(v["audio.night_start"]),
            night_end=str(v["audio.night_end"]), mute=bool(v["audio.mute"]))
        s = self.session.cfg
        s.no_speech_timeout_s, s.end_silence_s = v["audio.listen_no_speech_s"], v["audio.listen_end_silence_s"]
        s.max_listen_s, s.reply_timeout_s, s.barge_in = v["audio.listen_max_s"], v["audio.reply_timeout_s"], bool(v["audio.barge_in"])
        if any(old.get(k) != v[k] for k in ("audio.wake_keyword", "audio.wake_sensitivity")):
            self.kws_reload.set()
        enabled = bool(v["features.wake_word"]) and bool(v["privacy.wake_listening"])
        (self.mic_wanted.set if enabled else self.mic_wanted.clear)()
        self._chore(self.apply_speaker_volume)
        return self.session.set_enabled(enabled, t)

    def _chore(self, fn) -> None:
        """會等磁碟或 `amixer` 的事：服務在跑時交給背景執行緒，不擋事件迴圈（心跳回覆、停止句都在迴圈上）。"""
        if self.loop is None:
            fn()
        else:
            self._chores.submit(fn)

    def apply_speaker_volume(self) -> None:
        """把喇叭的硬體音量設成 `audio.speaker_volume`，回讀確認，然後回報。失敗照實回報原因、不重試到卡住。
        會等 `amixer` 和磁碟：不要直接在事件迴圈上呼叫，用 `_chore`。"""
        wanted = int(round(self.values["audio.speaker_volume"]))
        try:
            card = card_of(self._speaker())
            if self._mixer is None or self._mixer.card != card:
                self._mixer = self.mixer_factory(card)
            current = self._mixer.get()
            if abs(current - wanted) > TOLERANCE_PCT or self._mixer.muted():
                current = self._mixer.set(wanted)
                log.info("喇叭音量（%s %s）設成 %d%%，回讀 %d%%", card, self._mixer.control, wanted, current)
            self.speaker_volume_actual, self.speaker_volume_error = current, ""
        except (SpeakerNotFound, MixerError) as e:
            if str(e) != self.speaker_volume_error:
                log.warning("喇叭音量設不了：%s", e)
            self._mixer = None
            self.speaker_volume_actual, self.speaker_volume_error = None, str(e)[:160]
        self._report()

    def _report(self) -> None:
        v = self.values  # 整份一起取：在背景執行緒跑，逐項讀會讀到換到一半的設定
        values = {k: v[k] for k in KEYS}
        actual = self.speaker_volume_actual
        # 回讀和設定值差在捨入範圍內就回報設定值（設定頁才會顯示「已生效」）；差太多或失敗就回報實際值（None＝讀不到）。
        if actual is None or abs(actual - values["audio.speaker_volume"]) > TOLERANCE_PCT:
            values["audio.speaker_volume"] = actual
        note = f"喇叭音量：{self.speaker_volume_error}" if self.speaker_volume_error else ""
        alert = self.health.alert
        inactive = None
        if alert:
            # 麥克風沒有聲音時，喚醒詞相關的設定讀到了也不會有效果：不讓設定頁寫「已生效」
            inactive = {k: alert for k in ("features.wake_word", "privacy.wake_listening", "audio.wake_keyword", "audio.wake_sensitivity")}
        self.watcher.report(values, note, inactive=inactive, alerts=[alert] if alert else None)

    def _speaker(self) -> str:
        """喇叭的 ALSA 名稱；沒指定就每次播之前重新找（喇叭可以在服務執行中換）。"""
        if self.speaker:
            return self.speaker
        return find_speaker()

    def _sink(self):
        main = AplaySink(self._speaker())
        return TeeSink(main, RefSink()) if self.values.get("audio.aec_reference", True) else main

    def _shifter(self, rate: int):
        v = self.values
        return make_voice_changer(v["audio.voice_changer"], rate, v["audio.voice_semitones"], v["audio.voice_formant_ratio"])

    # ---- 執行緒之間 ----

    def _post(self, fn, *args) -> None:
        if self.loop is not None:
            try:
                self.loop.call_soon_threadsafe(fn, *args)
            except RuntimeError:  # 事件迴圈已經關了（服務在停）：麥克風執行緒的最後幾框丟掉就好
                pass

    def _on_level(self, level: float) -> None:
        self._level = level

    def _health_changed(self) -> None:
        """麥克風健康狀態變了（在麥克風執行緒呼叫）：寫 log，交給背景執行緒回報到設定頁。"""
        label = self.health.label
        if label == self._health_reported:
            return
        self._health_reported = label
        (log.info if self.health.state in ("ok", "off", "starting") else log.warning)("麥克風：%s", label)
        if self.loop is not None and self.values:
            self._chore(self._report)

    # ---- 麥克風卡住時的恢復（mic_health.py 決定要不要做） ----

    def _is_xvf(self) -> bool:
        dev = self.mic_device or MIC_DEVICE
        return xvf3800.SYSFS_USB.is_dir() and ("Array" in dev or "duck_mic" in dev)

    def _probe_mic(self) -> tuple[bool | None, int | None]:
        if not self._is_xvf():
            return None, None
        if xvf3800.find_device() is None:
            return False, None
        return True, xvf3800.capture_packet_interval_us()

    def _reboot_mic(self) -> None:
        """送 XVF3800 的 REBOOT：只有麥克風從 USB 掉線約 2 秒（同一個 hub 上的舵機驅動板與喇叭不受影響）。"""
        log.warning("重開麥克風晶片（第 %d 次）：%s", self.health.reboots, self.health.detail)
        t0 = time.monotonic()
        try:
            dev = xvf3800.find_device()
            with xvf3800.Xvf3800(dev) as x:
                x.reboot()
            new = xvf3800.wait_for_device(dev, timeout_s=15.0)
            if new is None:
                raise xvf3800.XvfError("重開後 15 秒內沒有重新出現")
            time.sleep(1.5)  # 等 ALSA 的卡建好
            log.info("麥克風晶片 %.1f 秒後重新出現（%s），收音封包間隔 %s µs",
                     time.monotonic() - t0, new.port, xvf3800.capture_packet_interval_us())
        except xvf3800.XvfError as e:
            self.health.on_reboot_failed(self._now(), str(e))
            self._health_changed()
            time.sleep(5)

    # ---- 麥克風執行緒：喚醒詞在這裡算；音訊不離開這個函式，除非主迴圈說可以上行 ----

    def _load_engine(self, build_spotter, path: Path, what: str) -> tuple[WakeEngine | None, str | None]:
        """同一個 KWS 模型、另一組關鍵詞。載入失敗不影響喚醒詞，回傳原因。"""
        try:
            cfg = WakeConfig.load(path)
            eng = WakeEngine(cfg, build_spotter(cfg, self.models_dir))
        except (WakeRuntimeMissing, ValueError, KeyError, TypeError, OSError) as e:  # 沒模型、清單壞了或讀不到
            log.error("%s引擎起不來：%s（會回 listening:false）", what, e)
            return None, "model_not_loaded"
        except Exception as e:  # noqa: BLE001
            log.error("%s引擎起不來：%s", what, e)
            return None, "error"
        log.info("%s：%d 句（只在心跳有效時偵測）", what, len(cfg.entries))
        return eng, None

    def mic_thread(self) -> None:
        engine: WakeEngine | None = None
        stop_engine: WakeEngine | None = None
        answer_engine: WakeEngine | None = None
        vad = EnergyVad()
        while not self.stop.is_set():
            if not self.mic_wanted.is_set():
                self.mic_status = "off"  # 設定關掉：不開麥克風
                if self.health.state != "off":
                    self.health.disabled(self._now())
                    self._health_changed()
                time.sleep(0.2)
                continue
            try:
                if engine is None or self.kws_reload.is_set():
                    self.kws_reload.clear()
                    cfg = WakeConfig.load(WAKE_CONFIG, only_group=self.values["audio.wake_keyword"],
                                          threshold_scale=self.values["audio.wake_sensitivity"])
                    from .kws import build_spotter  # noqa: PLC0415

                    engine = WakeEngine(cfg, build_spotter(cfg, self.models_dir))
                    log.info("喚醒詞：%s（門檻倍數 %.2f）", self.values["audio.wake_keyword"], self.values["audio.wake_sensitivity"])
                    stop_engine, self.stop_engine_error = self._load_engine(build_spotter, STOP_CONFIG, "停止句")
                    if self.call_cfg is not None:
                        answer_engine, self.answer_engine_error = self._load_engine(build_spotter, ANSWER_CONFIG, "叫人的回答")
                todo = self.health.before_open(self._now(), *self._probe_mic())
                self._health_changed()
                if todo == "wait":
                    time.sleep(10)
                    continue
                if todo == "reboot":
                    self._reboot_mic()
                    continue  # 重新檢查一次再開收音
                src = ArecordSource(self.mic_device) if self.mic_device else ArecordSource()
            except (CaptureError, WakeRuntimeMissing, ValueError) as e:
                self.mic_status = f"error: {e}"
                if engine is None and not isinstance(e, CaptureError):
                    self.stop_engine_error = "model_not_loaded"  # 喚醒引擎都起不來，停止句也沒有
                    if self.call_cfg is not None:
                        self.answer_engine_error = "model_not_loaded"
                log.error("麥克風或喚醒引擎起不來：%s（5 秒後再試）", e)
                time.sleep(5)
                continue
            self.mic_status = "on"
            block: list[np.ndarray] = []
            was_on = was_stop = was_answer = False
            try:
                while not self.stop.is_set() and self.mic_wanted.is_set() and not self.kws_reload.is_set():
                    frame = src.read()[:, 0]  # ch0：處理後（回音消除、波束、降噪）
                    if self.health.on_frame(self._now()):
                        self._health_changed()
                    speech = vad.update(frame)
                    self._post(self._on_frame, frame, speech)
                    on = self.kws_on.is_set()
                    stop_on = stop_engine is not None and self.stop_on.is_set()  # 和喚醒詞分開：對話中、播音時也聽
                    answer_on = answer_engine is not None and self.answer_on.is_set()
                    if not (was_on or was_stop or was_answer):
                        block.clear()
                    if on and not was_on:
                        engine.reset()
                    if stop_on and not was_stop:
                        stop_engine.reset()
                    if answer_on and not was_answer:
                        answer_engine.reset()
                        block.clear()  # 開始聽之前的聲音（可能是鴨子自己的）不算
                    was_on, was_stop, was_answer = on, stop_on, answer_on
                    if not (on or stop_on or answer_on):
                        continue
                    block.append(frame)
                    if len(block) == 5:  # 100 ms
                        chunk = np.concatenate(block)
                        block.clear()
                        if on:
                            for ev in engine.accept(chunk, quiet=not speech):
                                self._post(self._on_wake, engine.group_of(ev.keyword_id))
                        if stop_on:
                            for ev in stop_engine.accept(chunk, quiet=not speech):
                                self._post(self._on_stop_phrase, ev.keyword_id)
                            self._stop_fed_at = self._now()
                        if answer_on:
                            for ev in answer_engine.accept(chunk, quiet=not speech):
                                self._post(self._on_answer, ev.keyword_id)
                            self._answer_fed_at = self._now()
            except CaptureStalled as e:
                self.mic_status = f"error: {e}"
                todo = self.health.on_stall(self._now(), str(e))
                self._health_changed()
                src.close()
                if todo == "reboot":
                    self._reboot_mic()
                elif todo == "wait":
                    time.sleep(10)
            except CaptureError as e:
                self.mic_status = f"error: {e}"
                log.error("收音中斷：%s（2 秒後重開）", e)
                time.sleep(2)
            finally:
                src.close()
        self.mic_status = "off"

    # ---- 主迴圈上的事件 ----

    def _now(self) -> float:
        return time.monotonic()

    def _on_frame(self, frame: np.ndarray, speech: bool) -> None:
        if self.sfx.is_playing:
            return  # 提示音播完才開始送（eye_expressions §5.1）
        if self.session.on_mic_frame(self._now(), speech) and self.ws is not None:
            pcm = (np.clip(frame, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
            asyncio.ensure_future(self._send_bytes(pcm))

    def _on_wake(self, keyword: str) -> None:
        self.wakes += 1
        log.info("喚醒詞 %s（第 %d 次）", keyword, self.wakes)
        if self.mode == "native":
            self.perform(self.session.on_wake(self._now(), keyword))
            return
        # ---- 路線 2：播提示音、送 wake_word，然後先不聽（對話由 Chromium 接手）----
        now = self._now()
        if self.session.state is not State.IDLE or now < self._holdoff_until or now < self._busy_until:
            return
        self._holdoff_until = now + float(self.values["audio.wake_holdoff_s"])
        self.kws_on.clear()
        self.perform([Action("sfx", {"name": "listen_on"})])
        self.send_wake(keyword)

    def send_wake(self, keyword: str) -> bool:
        """把喚醒事件丟給 duckd（UDP、只到 loopback）。只有關鍵詞代號與時間，沒有任何音訊。"""
        if self.wake_udp is None:
            return False
        msg = {"v": 1, "kind": "wake_word", "keyword_id": keyword, "doa_deg": None, "t_ms": int(self._now() * 1000), "mock": False}
        try:
            self._wake_sock.sendto(json.dumps(msg, separators=(",", ":")).encode(), self.wake_udp)
        except OSError:
            return False
        self.wake_sent += 1
        return True

    def on_control(self, data: bytes, addr=None) -> None:
        """控制埠（只在 loopback）收到的訊息：

        - `{"v":1,"kind":"presence","state":"speaking"}`：對話狀態。對話進行中不聽喚醒詞、不播表情音效。30 秒沒更新就當作結束。
        - `{"v":1,"kind":"expression_sound","sound":"quack_happy","expression":"happy","cause":"nous_express"}`：duckd 的表情音效提示。
        - `{"v":1,"kind":"sound_preview","sound":"quack_happy"}`：設定頁「用鴨子喇叭播」；播完（或被擋下）回覆到送來的位址。
        - 表情音效提示多帶 `"id"`（duckd 本機手動表情，A2）：回覆 `{"v":1,"kind":"expression_sound_result","id":…,
          "played":true|false,"reason":…}` 到送來的位址。`played: true`＝第一段聲音已寫進播放裝置（開始播了），
          不代表喇叭真的有聲音；`false` 帶原因。沒帶 `id` 不回（舊版 duckd、Nous 的 express 照舊）。規則不變。
        """
        try:
            m = json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return
        if not isinstance(m, dict) or m.get("v") != 1:
            return
        if m.get("kind") in ("expression_sound", "sound_preview") and isinstance(m.get("sound"), str):
            preview = m["kind"] == "sound_preview"
            rid = m.get("id") if not preview and isinstance(m.get("id"), str) else None
            self.request_sound(m["sound"][:40], preview=preview, cause="preview" if preview else str(m.get("cause", ""))[:40],
                               expression=str(m.get("expression", ""))[:40], reply_to=addr if preview else None,
                               result_to=(addr, rid[:40]) if rid and addr is not None else None)
            return
        if m.get("kind") == "mission":
            self.on_mission(m)
            return
        if m.get("kind") == "mission_say":
            self.on_mission_say(m)
            return
        if m.get("kind") in ("call", "call_say", "call_ready"):
            self.on_call(m)
            return
        if m.get("kind") != "presence":
            return
        self._presence_state = str(m.get("state", ""))[:20]
        self._busy_until = self._now() + 30.0 if m.get("state") in BUSY_STATES else 0.0
        if self._busy_until == 0.0:
            self._holdoff_until = min(self._holdoff_until, self._now() + 1.0)  # 對話結束：1 秒後就可以再叫

    # ---- 叫人起床（ADR-0035，規則在 call_out.py）----

    def on_call(self, m: dict) -> None:
        now, kind = self._now(), m["kind"]
        if kind == "call":
            if self.call.on_heartbeat(m, now):
                self._sync_call()
                self._send_up(self.call.ack(self._call_inputs(now), now))
            else:
                self._sync_call()
        elif kind == "call_ready":
            if isinstance(m.get("req"), str) and len(m["req"]) <= 64:
                why = self._call_not_ready()
                self._send_up({"v": 1, "kind": "call_ready_result", "req": m["req"], "ready": why is None, "reason": why,
                               "clip_mock": bool(self.call_cfg and self.call_cfg.clip_mock)})
        elif self.call.valid_say(m):
            self._call_say(m["id"], m["n"], m["where"])

    def _call_inputs(self, now: float) -> CallInputs:
        return CallInputs(enabled=self.call_cfg is not None and self.mic_wanted.is_set(), engine_error=self.answer_engine_error,
                          mic_state=self.health.state, fed_at=self._answer_fed_at, self_playback=self._self_playback(now),
                          conversation=now < self._busy_until)

    def _call_not_ready(self) -> str | None:
        """能不能叫：聽得到、播得出來都要有。不會出聲。"""
        if self.call_cfg is None or not self.mic_wanted.is_set():
            return "disabled"
        if self.answer_engine_error is not None:
            return self.answer_engine_error
        if self.mic_status != "on" or self.health.state in MIC_BAD_STATES:
            return "no_mic"
        try:
            self.call_cfg.read_clip()
            self._speaker()
        except ClipError as e:
            return e.reason
        except SpeakerNotFound:
            return "speaker_not_found"
        return self.gate.decide("voice", self.call_cfg.volume("inside")).reason

    def _sync_call(self) -> None:
        """現在要不要聽回答；心跳停了或對話開始，馬上停掉正在播的本機句。"""
        now = self._now()
        talking = now < self._busy_until
        if self._call_playing and (talking or not self.call.active(now) or self.call.id != self._call_for):
            self._abort_call("conversation" if talking else "stopped")
        on = self.call.gate(talking or self._self_playback(now), now) and self.call_cfg is not None
        (self.answer_on.set if on else self.answer_on.clear)()

    def _on_answer(self, keyword_id: str) -> None:
        self._sync_call()
        now = self._now()
        if self.call.heard(keyword_id, now):
            log.info("聽到回答 %s（第 %d 次）", keyword_id, self.call.n)
            self._send_up(self.call.ack(self._call_inputs(now), now))  # 不等下一次心跳

    def _call_say(self, cid: str, n: int, where: str) -> None:
        now = self._now()
        why = None
        if self.call_cfg is None:
            why = "disabled"
        elif not self.call.active(now) or self.call.id != cid:
            why = "not_active"
        elif (got := self.call.said(cid, n)) is not None:  # 重送：不重播；還沒真的開始播就先不回（開始時會回）
            if got[0] != "pending":
                self._send_up(say_result(cid, n, *got))
            return
        elif now < self._busy_until:
            why = "conversation"
        elif self.sfx.is_playing or self.player.is_playing or not self._expr_lock.acquire(blocking=False):
            why = "busy"
        if why is not None:
            self._send_up(say_result(cid, n, "failed", why))
            return
        # 從這裡開始佔著喇叭（`_expr_lock`），由 `_play_call` 放開
        self._call_playing, self._call_for, self._call_abort = True, cid, None
        self.call.set_said(cid, n, "pending", None)
        self._sync_call()  # 出聲前就先停止聽回答
        assert self.loop is not None
        self._call_seq += 1
        self.loop.call_later(PLAY_LIMIT_S, self._call_timeout, self._call_seq)
        self.loop.run_in_executor(None, self._play_call, cid, n, where)

    def _call_timeout(self, seq: int) -> None:
        if self._call_playing and seq == self._call_seq:
            log.error("叫人的聲音 %.0f 秒還沒播完，停掉", PLAY_LIMIT_S)
            self._abort_call("playback_timeout")

    def _call_sink(self):
        if self._call_abort is not None:
            raise PlaybackError("還沒開始播就被停掉")
        sink = self._call_live = self._sink()
        if self._call_abort is not None:  # 開裝置的時候被停掉
            sink.abort()
        return sink

    def _abort_call(self, why: str) -> None:
        if self._call_abort is not None:
            return
        self._call_abort = why
        self._kill_sink(self._call_live)

    def _kill_sink(self, sink) -> None:
        """停掉正在播的聲音。`aplay` 收掉要等（最久 5 秒），所以在執行緒裡做，不擋事件迴圈。"""
        def kill() -> None:
            try:
                sink.abort()
            except Exception as e:  # noqa: BLE001
                log.error("停不了正在播的聲音：%s", e)

        if sink is not None:
            threading.Thread(target=kill, name="duck-voice-kill", daemon=True).start()

    def _play_call(self, cid: str, n: int, where: str) -> None:
        """在執行緒裡播一次本機句。"""
        def tell(status: str, reason: str | None) -> None:
            self._post(lambda: self._send_up(self.call.set_said(cid, n, status, reason)))

        status, reason = "failed", "playback_error"
        try:
            assert self.call_cfg is not None
            x, rate = self.call_cfg.read_clip()
            r = self._call_out.play_raw(x, rate, kind="voice", volume=self.call_cfg.volume(where),
                                        on_started=lambda: tell("started", None))
            status, reason = ("done", None) if r.status == "played" else ("failed", r.reason)
            log.info("叫人第 %d 次（%s）：%s，增益 %.2f", n, where, reason or "播完", r.gain)
        except ClipError as e:
            reason = e.reason
            log.error("叫人第 %d 次沒播：%s", n, e)
        except SpeakerNotFound as e:
            reason = "speaker_not_found"
            log.error("叫人第 %d 次沒播：找不到喇叭（%s）", n, e)
        except Exception as e:  # noqa: BLE001  例如 Chromium 正佔著喇叭
            if self._call_abort is None:
                log.error("叫人第 %d 次播放失敗：%s", n, e)
        finally:
            if self._call_abort is not None:
                status, reason = "failed", self._call_abort
            self._quiet_until = self._now() + KWS_TAIL_S
            self._call_live, self._call_playing = None, False
            self._expr_lock.release()
        tell(status, reason)

    # ---- 任務途中的短句（規則在 mission_say.py）----

    def on_mission_say(self, m: dict) -> None:
        if not self._said.valid(m, self.say_lines):
            return
        mid, n, now = m["id"], m["n"], self._now()
        if self._said.seen(mid, n):  # 不重播；還在播就先不回，播完會回
            if (r := self._said.result(mid, n)) is not None:
                self._send_up(r)
            return
        why = None
        if not self.say_on:
            why = "disabled"
        elif not self.mission.active(now) or self.mission.id != mid:
            why = "not_active"
        elif now < self._busy_until:
            why = "conversation"
        elif self.sfx.is_playing or self.player.is_playing or not self._expr_lock.acquire(blocking=False):
            why = "busy"
        if why is not None:
            if why not in ("disabled", "not_active"):
                self._said.begin(mid, n)
                self._said.finish(mid, n, why)
            self._send_up(mission_say.result(mid, n, why))
            return
        # 從這裡開始佔著喇叭（`_expr_lock`），由 `_play_say` 放開
        self._said.begin(mid, n)
        s = self._saying = _Saying(mid, n, now)
        self.wake_tick()  # 出聲前就先停止聽喚醒詞與回答，不等下一次檢查
        assert self.loop is not None
        self.loop.run_in_executor(None, self._play_say, s, self.say_lines[m["say"]])

    def _sync_say(self) -> None:
        """任務結束或開始對話：馬上停。"""
        s, now = self._saying, self._now()
        if s is not None and now < self._busy_until:
            self._abort_say(s, "conversation")
        elif s is not None and (not self.mission.active(now) or self.mission.id != s.mid):
            self._abort_say(s, "stopped")

    def _abort_say(self, s: "_Saying", why: str) -> None:
        if s.why is None and not s.over:
            s.why = why
            self._kill_sink(s.sink)

    def _play_say(self, s: "_Saying", line: mission_say.Line) -> None:
        """在執行緒裡播一次。"""
        def open_sink():
            if s.why is not None:
                raise PlaybackError("還沒開始播就被停掉")
            s.sink = self._sink()
            if s.why is not None:  # 開裝置的時候被停掉
                s.sink.abort()
            return s.sink

        reason: str | None = "playback_error"
        try:
            if is_mock_clip(line.clip):
                raise ClipError("clip_mock", f"合成的佔位檔不播：{line.clip.name}")
            x, rate = read_local_clip(line.clip)
            if self._now() - s.t0 > mission_say.SLACK_S:  # 光讀檔就太久：不說了
                s.why = s.why or "playback_timeout"
            left = s.t0 + len(x) / rate + mission_say.SLACK_S - self._now()
            self._post(lambda: self.loop.call_later(max(0.0, left), self._abort_say, s, "playback_timeout"))
            r = DuckAudioOut(open_sink, self.gate).play_raw(x, rate, kind="voice", volume=line.volume)
            reason = None if r.status == "played" else r.reason
        except ClipError as e:
            reason = e.reason
        except SpeakerNotFound:
            reason = "speaker_not_found"
        except Exception as e:  # noqa: BLE001  例如 Chromium 正佔著喇叭
            if s.why is None:
                log.error("任務短句播放失敗：%s", e)
        finally:
            s.over = True
            reason = s.why or reason
            self._quiet_until = self._now() + KWS_TAIL_S
            self._saying = None
            self._expr_lock.release()
        log.info("任務短句（第 %d 次）：%s", s.n, reason or "播完")
        self._post(lambda: self._send_up(self._said.finish(s.mid, s.n, reason)))

    # ---- 停止句（ADR-0032 §4.1.2）----

    def on_mission(self, m: dict) -> None:
        """duckd 的任務心跳：有效期間開停止句偵測，每收到一次 `active:true` 就回一次 `mission_ack`。"""
        now = self._now()
        was = self.mission.id
        reply = self.mission.on_heartbeat(m, now)
        self._sync_stop(was)
        self._sync_say()
        if reply:
            self._send_up(self.mission.ack(self._listen_inputs(now), now))

    def _sync_stop(self, was: str | None) -> None:
        if self.mission.active(self._now()):
            if was != self.mission.id:
                log.info("任務 %s 開始（%s）：偵測停止句", self.mission.id, self.mission.origin)
            self.stop_on.set()
        else:
            if was is not None:
                log.info("任務 %s 結束：停止句不再偵測", was)
            self.stop_on.clear()

    def _self_playback(self, now: float) -> bool:
        """鴨子正在出聲（可能聽不清楚停止句）：Nous 說話中（presence speaking）、播音效、表情音效、回話、剛播完的餘音。"""
        talking = self._presence_state == "speaking" and now < self._busy_until
        return bool(talking or self.sfx.is_playing or self._expr_lock.locked() or self.player.is_playing or now < self._quiet_until)

    def _listen_inputs(self, now: float) -> ListenInputs:
        return ListenInputs(enabled=self.mic_wanted.is_set(), engine_error=self.stop_engine_error, mic_state=self.health.state,
                            fed_at=self._stop_fed_at, self_playback=self._self_playback(now))

    def _on_stop_phrase(self, keyword_id: str) -> None:
        msg = self.mission.stop_event(keyword_id, self._now())
        if msg is None:
            return
        log.info("停止句 %s（任務 %s）", keyword_id, msg["mission_id"])
        self._send_up(msg)
        if (s := self._saying) is not None:  # 先送出停止句，再停自己的聲音。只讀一次：播放執行緒隨時會清掉它
            self._abort_say(s, "stopped")

    def _send_up(self, msg: dict) -> None:
        """送給 duckd 的感知埠（只到 loopback）。只有代號、時間與狀態，沒有任何音訊。"""
        if self.wake_udp is None:
            return
        try:
            self._wake_sock.sendto(json.dumps(msg, separators=(",", ":")).encode(), self.wake_udp)
        except OSError:
            pass

    def wake_tick(self) -> None:
        """路線 2：決定現在聽不聽喚醒詞（停止句的任務過期也在這裡收）。"""
        now = self._now()
        if self.mission.id is not None:
            was = self.mission.id
            if self.mission.tick(now):
                self._sync_stop(was)
        if self.call_cfg is not None:
            self._sync_call()
        self._sync_say()
        want = (self.session.state is State.IDLE and now >= self._holdoff_until and now >= self._busy_until and not self.sfx.is_playing
                and not self._call_playing and self._saying is None and now >= self._quiet_until)
        if want != self.kws_on.is_set():
            (self.kws_on.set if want else self.kws_on.clear)()

    def _on_play_started(self) -> None:
        self.perform(self.session.on_playback_started())

    def _on_play_done(self, reason: str) -> None:
        if reason == "error":
            log.error("播放失敗")
        self.perform(self.session.on_playback_done(self._now()))

    async def _send_bytes(self, data: bytes) -> None:
        try:
            if self.ws is not None:
                await self.ws.send(data)
        except Exception:  # noqa: BLE001  連線問題由接收迴圈處理
            pass

    def perform(self, actions: list[Action]) -> None:
        for a in actions:
            if a.kind == "send":
                if self.ws is not None:
                    asyncio.ensure_future(self._send_text(a.data))
            elif a.kind == "sfx":
                if self.values.get("features.sound_effects", True):
                    self.loop.run_in_executor(None, self._play_sfx, a.data["name"])  # type: ignore[union-attr]
            elif a.kind == "flush_playback":
                self.loop.run_in_executor(None, self.player.flush)  # type: ignore[union-attr]
            elif a.kind == "kws":
                if self.mode == "native" or not a.data["on"]:  # 路線 2 由 wake_tick 決定什麼時候再聽
                    (self.kws_on.set if a.data["on"] else self.kws_on.clear)()
            elif a.kind == "notify":
                log.info("狀態 → %s（第 %s 輪）%s", a.data.get("state"), a.data.get("turn_id"), a.data.get("reason", ""))
                if self._notify_sock is not None:
                    msg = {"v": 1, "kind": "voice_state", "t_ms": int(self._now() * 1000), **a.data}
                    try:
                        self._notify_sock.sendto(json.dumps(msg, separators=(",", ":")).encode(), self._notify_addr)
                    except OSError:
                        pass

    def _play_sfx(self, name: str) -> None:
        try:
            r = self.sfx.play_sfx(name)
            if r.status != "played":
                log.info("音效 %s 沒播：%s", name, r.reason)
        except SpeakerNotFound as e:
            log.error("音效 %s 沒播：找不到喇叭（%s）", name, e)
        except Exception as e:  # noqa: BLE001
            log.error("音效 %s 播放失敗：%s", name, e)
        finally:
            self._quiet_until = self._now() + KWS_TAIL_S

    # ---- 表情音效（ADR-0024）----

    def request_sound(self, sound: str, *, preview: bool, cause: str = "", expression: str = "", reply_to=None,
                      result_to=None) -> None:
        """在事件迴圈上呼叫：照 `expression_sound` 的規則決定播不播；要播就丟到執行緒播（不卡住事件迴圈）。

        `result_to`：(位址, id)，duckd 本機手動表情要知道有沒有開始播（見 `on_control`）。"""
        now = self._now()
        lt = time.localtime()
        d = self.expr_gate.decide(sound, now, lt.tm_hour * 60 + lt.tm_min, preview=preview, conversation=now < self._busy_until,
                                  playing=self.sfx.is_playing or self._expr_lock.locked())
        what = f"{'試聽' if preview else '表情音效'} {sound}" + (f"（{expression}，{cause}）" if expression else "")
        if d.allowed and not self._expr_lock.acquire(blocking=False):
            d = self.expr_gate.refuse("busy")
        if not d.allowed:
            (log.debug if d.reason == "disabled" else log.info)("%s 沒播：%s", what, d.reason_zh)
            self._reply(reply_to, {"sound": sound, "status": "refused", "reason": d.reason, "reason_zh": d.reason_zh})
            self._send_result(result_to, False, d.reason)
            return
        assert self.loop is not None
        self.loop.run_in_executor(None, self._play_expression, sound, preview, what, reply_to, result_to)

    def _play_expression(self, sound: str, preview: bool, what: str, reply_to, result_to=None) -> None:
        """在執行緒裡播。`_expr_lock` 已經由 `request_sound` 拿到，這裡負責放開。"""
        out: dict = {"sound": sound}
        started = []

        def on_started() -> None:  # 播放執行緒：第一段寫進裝置，馬上回報（不等播完）
            started.append(True)
            self._post(self._send_result, result_to, True, None)

        try:
            r = self.sfx.play_sfx(sound, volume=self.expr_gate.settings.volume, ignore_cooldown=True, on_started=on_started)
            if r.status == "played":
                out.update(status="played", duration_s=round(r.duration_s, 3), gain=round(r.gain, 3))
                log.info("%s：播了 %.2f 秒（增益 %.2f）", what, r.duration_s, r.gain)
            else:
                out.update(status="refused", reason=r.reason, reason_zh=r.reason or "")
                log.info("%s 沒播：%s", what, r.reason)
        except SpeakerNotFound as e:
            out.update(status="error", reason="speaker_not_found", reason_zh=f"找不到喇叭：{e}"[:200])
            log.error("%s 沒播：找不到喇叭（%s）", what, e)
        except Exception as e:  # noqa: BLE001  例如 Chromium 正佔著喇叭，aplay 打不開
            out.update(status="error", reason="playback_error", reason_zh=f"播放失敗：{e}"[:200])
            log.error("%s 播放失敗：%s", what, e)
        finally:
            self._quiet_until = self._now() + KWS_TAIL_S
            self._expr_lock.release()
        if out["status"] == "played":
            t = self._now()
            self._post(lambda: self.expr_gate.played(sound, t, preview=preview))
        if not started:  # 沒開始播（擋下、找不到喇叭、播放失敗）：回報沒播與原因
            self._post(self._send_result, result_to, False, out.get("reason") or out["status"])
        self._post(self._reply, reply_to, out)

    def _send_result(self, result_to, played: bool, reason: str | None) -> None:
        """回覆 duckd 本機手動表情「有沒有開始播」。只回 loopback；沒帶 id 的提示不回。"""
        if result_to is None or self._control_transport is None:
            return
        addr, rid = result_to
        try:
            if not ipaddress.ip_address(addr[0]).is_loopback:
                return
            msg = {"v": 1, "kind": "expression_sound_result", "id": rid, "played": played, "reason": reason}
            self._control_transport.sendto(json.dumps(msg, separators=(",", ":")).encode(), addr)
        except (OSError, ValueError):
            pass

    def _reply(self, addr, msg: dict) -> None:
        """試聽的結果回給送來的程式（設定頁）。只回 loopback。"""
        if addr is None or self._control_transport is None:
            return
        try:
            if not ipaddress.ip_address(addr[0]).is_loopback:
                return
            self._control_transport.sendto(json.dumps({"v": 1, "kind": "sound_result", **msg}, ensure_ascii=False).encode(), addr)
        except (OSError, ValueError):
            pass

    async def _send_text(self, data: dict) -> None:
        try:
            if self.ws is not None:
                await self.ws.send(json.dumps(data, separators=(",", ":")))
        except Exception:  # noqa: BLE001
            pass

    def handle_text(self, text: str) -> None:
        try:
            msg = json.loads(text)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        before = self.session.state
        acts = self.session.on_remote(msg, self._now())
        if msg.get("type") == "speak_start" and self.session.state is State.SPEAKING and before is not State.SPEAKING:
            ok, reason = self.player.begin()
            if not ok:
                log.info("回話被本機閘門擋下：%s", reason)
                acts.append(Action("send", {"type": "playback", "turn_id": self.session.turn_id, "state": "refused", "reason": reason}))
                acts += self.session.on_remote({"type": "session_end"}, self._now())
        elif msg.get("type") == "speak_end" and self.session.state is State.SPEAKING:
            self.player.finish()
        self.perform(acts)

    def handle_binary(self, data: bytes) -> None:
        if self.session.accepts_downlink() and self.player.is_playing and len(data) % 2 == 0:
            self.player.feed(np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0)

    # ---- 連線 ----

    async def link_loop(self) -> None:
        import websockets  # noqa: PLC0415

        delay = 1.0
        while not self.stop.is_set():
            try:
                async with websockets.connect(self.url, max_size=1 << 20, ping_interval=10, ping_timeout=10) as ws:
                    self.ws = ws
                    delay = 1.0
                    await ws.send(json.dumps({"type": "hello", "v": PROTOCOL, "uplink": UPLINK, "downlink": DOWNLINK}))
                    log.info("已連上 %s", self.url)
                    self.perform(self.session.on_link(True, self._now()))
                    async for message in ws:
                        if isinstance(message, bytes):
                            self.handle_binary(message)
                        else:
                            self.handle_text(message)
            except (OSError, asyncio.TimeoutError, websockets.WebSocketException) as e:  # type: ignore[attr-defined]
                log.info("連不上或斷線：%s（%.0f 秒後重試）", type(e).__name__, delay)
            finally:
                self.ws = None
                self.perform(self.session.on_link(False, self._now()))
            await asyncio.sleep(delay)
            delay = min(delay * 2, 15.0)

    async def tick_loop(self) -> None:
        n = 0
        while not self.stop.is_set():
            await asyncio.sleep(0.1)
            if self.mode == "wake":
                self.wake_tick()
            else:
                self.perform(self.session.tick(self._now()))
            n += 1
            if n % 10 == 0 and self.watcher.poll() is not None:
                self.perform(self.apply_settings(self._now()))
            elif n % round(SPEAKER_VOLUME_CHECK_S * 10) == 0:
                self._chore(self.apply_speaker_volume)

    async def run(self) -> None:
        self.loop = asyncio.get_running_loop()
        try:  # 測試用的本機手動喚醒：在鴨子上 `sudo systemctl kill -s USR1 duck-voice`（等於按一下「開始聽」）
            self.loop.add_signal_handler(signal.SIGUSR1, self._on_wake, "MANUAL")
        except (NotImplementedError, RuntimeError, ValueError):
            pass
        self.perform(self.apply_settings(self._now()))
        if self.session.state is State.IDLE:
            self.kws_on.set()
        threading.Thread(target=self.mic_thread, name="duck-voice-mic", daemon=True).start()
        transport = None
        if self.mode == "wake" and self.control_udp is not None:
            svc = self

            class _Control(asyncio.DatagramProtocol):
                def datagram_received(self, data, addr):  # noqa: ANN001
                    svc.on_control(data, addr)

            transport, _ = await self.loop.create_datagram_endpoint(_Control, local_addr=self.control_udp)
            self._control_transport = transport
        try:
            if self.mode == "native":
                await asyncio.gather(self.link_loop(), self.tick_loop())
            else:
                log.info("模式 wake：喚醒事件送 %s；不連 Nous、音訊不離開這個行程", self.wake_udp)
                await self.tick_loop()
        finally:
            self.stop.set()
            self.player.flush()
            if transport is not None:
                transport.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="duck-voice：鴨子端語音服務")
    ap.add_argument("--mode", choices=("wake", "native"), default="wake", help="wake＝只做喚醒偵測（路線 2，預設）；native＝實驗的原生上下行通道")
    ap.add_argument("--wake-udp-port", type=int, default=WAKE_UDP[1], help="喚醒事件送到 127.0.0.1 的哪個埠（duckd 的感知輸入）；0＝不送")
    ap.add_argument("--control-udp-port", type=int, default=CONTROL_UDP[1], help="在 127.0.0.1 的哪個埠收對話狀態；0＝不收")
    ap.add_argument("--url", default="ws://127.0.0.1:8791/duck-voice", help="（native）Nous 端的 duck-voice 端點（只接受 loopback）")
    ap.add_argument("--settings-dir", type=Path, default=None, help="鴨子設定資料夾（預設 ~/duck/settings）")
    ap.add_argument("--mic-device", default=None)
    ap.add_argument("--speaker", default=None, help="喇叭的 ALSA 裝置（預設自動找，見 duck_audio/speaker.py）")
    ap.add_argument("--models-dir", type=Path, default=None)
    ap.add_argument("--notify-duckd", default=None, metavar="HOST:PORT", help="把語音狀態用 UDP 丟給 duckd（duckd 端尚未實作；預設關）")
    ap.add_argument("--call-out", action="store_true",
                    help="叫人起床：播本機句、聽回答（ADR-0035，預設關）。多載入一組關鍵詞；只在 duckd 的叫人心跳有效時聽")
    ap.add_argument("--call-clip", type=Path, default=None, help="（測試用）改用這個本機句音檔，例如 fixtures/ 的合成佔位檔")
    ap.add_argument("--mission-say", action="store_true", help="任務途中的短句（「我繼續走了」，預設關）：duckd 要求時播本機音檔")
    a = ap.parse_args()
    if a.mission_say and a.mode != "wake":
        ap.error("--mission-say 只能用在 --mode wake")
    if a.call_clip and not a.call_out:
        ap.error("--call-clip 要和 --call-out 一起用")
    if a.call_out and a.mode != "wake":
        ap.error("--call-out 只能用在 --mode wake")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s duck-voice %(message)s")
    notify = None
    if a.notify_duckd:
        host, port = a.notify_duckd.rsplit(":", 1)
        if not ipaddress.ip_address(host).is_loopback:
            ap.error("--notify-duckd 只能是 loopback")
        notify = (host, int(port))
    svc = VoiceService(a.url, a.settings_dir, a.mic_device, a.speaker, notify, a.models_dir, a.mode,
                       ("127.0.0.1", a.wake_udp_port) if a.wake_udp_port else None,
                       ("127.0.0.1", a.control_udp_port) if a.control_udp_port else None,
                       call_out=a.call_out, call_clip=a.call_clip, mission_say_on=a.mission_say)
    try:
        asyncio.run(svc.run())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
