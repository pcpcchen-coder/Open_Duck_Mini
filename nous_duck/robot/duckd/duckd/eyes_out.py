"""眼睛輸出：把 `duck_eyes` 的渲染接進 duckd。

- 表情由 `express` 與 `presence` 決定；**狀態環只吃真實裝置狀態**（鏡頭是否串流、對話是否進行、
  是否需要幫忙），表情改不到它。
- 兩種輸出，可以同時開：
  - 實體螢幕：兩片 GC9A01（`duck_eyes.gc9a01`，SPI0）。面板沒有回讀，只能確認「資料送出去了」。
    打不開（沒開 SPI、少套件、腳位被占）就記下原因、退回虛擬面板，不假裝有螢幕。
  - 虛擬面板：把兩眼畫面並排寫成 PNG（給人看的預覽），**不是**實體螢幕。有實體螢幕時每秒最多寫一次。
- 渲染在自己的執行緒，不占控制迴圈的時間。
- 實體螢幕定期重新初始化：軟的每 `refresh_s`（預設 30 秒）、硬的（拉 RES，兩眼黑一下約 0.3 秒）每 `hard_refresh_s`（預設 60 秒，
  2026-11-29 實機：一眼黑了超過 1 分鐘，軟的做了好幾次都沒救回來，硬的才回來；使用者選每 1 分鐘）。面板沒有回讀，控制器被重置（3.3 V／RES 瞬斷、接觸不良）
  時 duckd 看不出來，只送局部更新會一直黑著（2026-11-29 實機）。`request_panel_reinit` 是手動版（`duckd-ctl eyes-reinit`）。
"""
from __future__ import annotations

import collections
import logging
import os
import queue
import struct
import threading
import time
import zlib
from pathlib import Path

from ._paths import ensure_sibling_packages

FPS_REST_DEFAULT = 5.0  # 休息時的幀率預設（暫定，2026-12-24；使用者觀察到幀率影響耗電，沒有量測數字）
REFRESH_S = 30.0  # 定期軟重新初始化的間隔；0＝不做
REFRESH_RANGE = (5.0, 600.0)
HARD_REFRESH_S = 60.0  # 定期硬重新初始化（拉 RES）的間隔；0＝不做
SPEECH_CAP_S = 30.0  # 「這段話的情緒」（express until=speech_end）最多撐多久；Nous 沒給 duration_s 或給更長時用這個
#: 還沒開始說話時，「這段話的情緒」可以等過的對話狀態（模型在想、在做事，下一步就要說了）
SPEECH_WAIT_STATES = ("thinking", "working")
#: 有時限的 express（例如「眼睛給我愛心」5 秒）在這些對話狀態之間切換時不清掉；離開對話（idle／error／sleeping）或重新喚醒才清
TIMED_KEEP_STATES = ("listening", "thinking", "speaking", "working")


def encode_png(rgb) -> bytes:
    """uint8 H×W×3 → PNG（只用標準函式庫）。"""
    h, w = rgb.shape[:2]
    raw = b"".join(b"\x00" + rgb[y].tobytes() for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 1)) + chunk(b"IEND", b"")


class EyesOutput:
    def __init__(self, panel_path: Path | None = None, fps: float = 5.0, seed: int = 0, hardware=None):
        """`hardware`：已初始化的實體螢幕（`duck_eyes.gc9a01.open_eyes()` 的結果，或同介面：show／close／last_sent）。"""
        ensure_sibling_packages()
        import duck_eyes  # 需要 numpy
        import numpy as np

        self._np = np
        self._de = duck_eyes
        self.panel_path = Path(panel_path) if panel_path else None
        self.fps = fps  # 平時的目標幀率（設定頁 eyes.fps）
        #: 休息時的目標幀率（設定頁 eyes.fps_rest，2026-12-24 使用者要求）；`set_resting(True)` 而且沒有插播時才用
        self.fps_rest = FPS_REST_DEFAULT
        self._resting = False  # duckd 判斷的「休息中」（core._eyes_resting）
        self.auto_blink = True  # 自動眨眼（設定頁 eyes.auto_blink）；畫每一幀時交給 EyeAnimator
        self.brightness = 1.0  # 畫面亮度（軟體調暗；背光沒有 PWM）
        self.ring_style = duck_eyes.RingStyle()  # 設定頁挑的外環外觀（鏡頭開著時只用到寬度）
        self._shown_at: collections.deque = collections.deque(maxlen=64)  # 最近送出的時間，算實際幀率
        self._lock = threading.Lock()
        self._anim = duck_eyes.EyeAnimator("neutral", seed=seed, t0=0.0)
        self._t0 = time.monotonic()
        self._base = "neutral"  # presence 決定的表情
        self._override: tuple[str, float] | None = None  # express 指定的（表情, 到期時間）
        self._override_kind: str | None = None  # None＝沒指定時限；"timed"＝有 duration_s；"speech"＝這段話的情緒（until=speech_end）
        #: 指定表情是誰叫的（status 的 eyes.expression_source）："nous"／"local"（本機操控頁、設定頁預覽）／"speech"
        self._override_source = "nous"
        #: 本機警示（例如快沒電）：（表情, 到期時間）。蓋過 presence 與 express，到期自己消失（不永久蓋掉其他表情）
        self._alert: tuple[str, float] | None = None
        #: 節慶圖示（"festive_*"，duckd 決定時機）：只蓋過 presence 的表情，警示與指定表情都在它上面
        self._festive: str | None = None
        self._festival_day: tuple = (None, None)  # （日期, 節日）
        self._speech_started = False  # "speech" 的：鴨子已經進入過 speaking（之後一離開 speaking 就結束）
        self._device = duck_eyes.DeviceState(camera_streaming=False)
        self._audio_level: float | None = None
        self._gaze: tuple[float, float] | None = None
        self.render_ms: list[float] = []
        self.send_ms: list[float] = []
        self.hardware = hardware
        self.hardware_error: str | None = None  # 實體螢幕打不開或送失敗的原因
        self._png_at = -float("inf")
        self.last_hw_sent: float | None = None  # 最後一次把一幀送進實體螢幕的 time.monotonic()；螢幕被放棄後保留，年齡會一直變大
        self.ring = "none"  # 最近一幀的狀態環（status.RingSpec.name）
        self.frames = 0
        self.refresh_s = REFRESH_S
        self.hard_refresh_s = HARD_REFRESH_S
        self.reinits = {"auto": 0, "auto_hard": 0, "manual": 0}
        self.reinit_ms: list[float] = []
        self._last_reinit = time.monotonic()  # 開螢幕時已經初始化過（含拉 RES）
        self._last_hard_reinit = self._last_reinit
        self._reinit_pending: bool | None = None  # 手動要求：None＝沒有；True＝硬（拉 RES）；False＝軟
        self.reinit_seq = 0  # 手動要求的序號（父行程 → 子行程）
        self._reinit_seq_hard = True
        self._reinit_seen: int | None = None  # 子行程：看過的序號（第一份快照只記下，不重做）
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    @property
    def panel_kind(self) -> str:
        """`gc9a01`＝實體螢幕在用；`virtual_png`＝只有虛擬面板（或實體螢幕打不開）。"""
        return "gc9a01" if self.hardware is not None else "virtual_png"

    @property
    def expressions(self) -> list[str]:
        return sorted(self._de.NOUS_ALLOWED)

    def can_request(self, name: str) -> bool:
        return self._de.nous_can_request(name)

    def known(self, name: str) -> bool:
        return name in self._de.EXPRESSIONS

    def sound_of(self, name: str) -> str | None:
        """這個表情的音效代號（`duck_eyes` 的 `sound` 欄位）；沒有就 None。播不播由 duck-voice 決定（ADR-0024）。"""
        e = self._de.EXPRESSIONS.get(name)
        return e.sound if e is not None else None

    def set_base(self, name: str, camera_streaming: bool = False, night: bool = False) -> None:
        if name == "sleeping":
            name = self._de.resting_expression(self._de.DeviceState(camera_streaming=camera_streaming, night=True), charging=False)
        with self._lock:
            self._base = name

    @property
    def speech_emotions(self) -> list[str]:
        """說話時可以依那句話的情緒換的表情（hello 的 speech_emotions，ADR-0023）。"""
        return list(self._de.SPEECH_EMOTIONS)

    def speech_emotion_ok(self, name: str) -> bool:
        return self._de.speech_emotion_ok(name)

    def express(self, name: str, duration_s: float | None, until: str | None = None, speaking: bool = False,
                source: str = "nous") -> None:
        """`until="speech_end"`：這段話的情緒，說完（離開 speaking）就回到對話狀態的表情；`speaking`＝現在已經在說話。

        `source`：誰叫的（"nous"／"local"），只給 status 看；本機和 Nous 寫同一個欄位，最後一個指令贏。"""
        with self._lock:
            self._override_source = "speech" if until == "speech_end" else source
            if until == "speech_end":
                hold = SPEECH_CAP_S if duration_s is None else min(float(duration_s), SPEECH_CAP_S)
                self._override = (name, self._t() + hold)
                self._override_kind, self._speech_started = "speech", speaking
                return
            until_t = float("inf") if duration_s is None else self._t() + duration_s
            self._override = (name, until_t)
            self._override_kind = None if duration_s is None else "timed"

    def show_alert(self, name: str, seconds: float) -> None:
        """本機警示插播 `seconds` 秒（快沒電，2026-12-05）。不經 Nous；到期後回到原本該顯示的表情。"""
        with self._lock:
            self._alert = (name, self._t() + float(seconds))

    def clear_alert(self) -> None:
        with self._lock:
            self._alert = None

    @property
    def alert(self) -> str | None:
        with self._lock:
            if self._alert and self._t() >= self._alert[1]:
                self._alert = None
            return self._alert[0] if self._alert else None

    def festival_on(self, today) -> str | None:
        """`today`（date）在哪個節日的範圍；每圈都會問，同一天只算一次。"""
        if self._festival_day[0] != today:
            self._festival_day = (today, self._de.festival_on(today))
        return self._festival_day[1]

    def set_festive(self, festival: str | None) -> None:
        """待機時插播的節慶圖示（節日代號；None＝不顯示）。每圈都可以呼叫。"""
        with self._lock:
            self._festive = None if festival is None else self._de.icon_of(festival)

    def base_showing(self) -> bool:
        """現在沒有警示、也沒有指定表情（節慶圖示的待機條件）。"""
        with self._lock:
            self._current()  # 過期的先清掉
            return self._alert is None and self._override is None

    def clear_express(self) -> None:
        with self._lock:
            self._override, self._override_kind = None, None

    def presence_changed(self, state: str) -> None:
        """對話狀態（presence）變了：決定 express 指定的表情要不要留著（ADR-0023 §3）。

        - 這段話的情緒：還沒開始說時，經過 thinking／working 留著；進入 speaking 留著；說完（離開 speaking）或
          沒說就離開（listening、idle、error…）就清掉，回到對話狀態的表情。
        - 有時限的（`duration_s`）：在 listening／thinking／speaking／working 之間切換時照自己的時限；離開對話或重新喚醒就清掉。
          以前一切換就清掉，模型叫了表情、接著開口說「好」的那一刻表情就沒了。
        - 沒有時限的：照舊，對話狀態一變就清掉。
        """
        with self._lock:
            kind = self._override_kind if self._override else None
            if kind == "speech":
                if state == "speaking":
                    self._speech_started = True
                    return
                if not self._speech_started and state in SPEECH_WAIT_STATES:
                    return
            elif kind == "timed" and state in TIMED_KEEP_STATES:
                return
            self._override, self._override_kind = None, None

    def set_device(self, *, camera_streaming: bool, conversation_active: bool, needs_help: bool, night: bool = False) -> None:
        with self._lock:
            self._device = self._de.DeviceState(
                camera_streaming=camera_streaming, conversation_active=conversation_active, needs_help=needs_help, night=night
            )

    def set_inputs(self, audio_level: float | None, gaze: tuple[float, float] | None) -> None:
        with self._lock:
            self._audio_level, self._gaze = audio_level, gaze

    #: 亮度與幀率的範圍（和 duck_settings 的 eyes.brightness／eyes.fps／eyes.fps_rest 一致；這裡再夾一次，不信任呼叫端）。
    #: 平時與休息共用同一個範圍。下限 2 不再往下：感知服務要眼睛最後一次送出不超過 1 秒才讓鏡頭開
    #: （perception eyes_gate.MAX_HEARTBEAT_AGE_S），1 fps 正好卡在線上，鏡頭會被時開時關。
    BRIGHTNESS_RANGE = (0.1, 1.0)
    FPS_RANGE = (2.0, 20.0)

    def set_brightness(self, value: float) -> None:
        lo, hi = self.BRIGHTNESS_RANGE
        with self._lock:
            self.brightness = min(hi, max(lo, float(value)))

    def set_fps(self, value: float) -> None:
        lo, hi = self.FPS_RANGE
        with self._lock:
            self.fps = min(hi, max(lo, float(value)))

    def set_fps_rest(self, value: float) -> None:
        lo, hi = self.FPS_RANGE
        with self._lock:
            self.fps_rest = min(hi, max(lo, float(value)))

    def set_auto_blink(self, enabled: bool) -> None:
        """自動眨眼開關；下一幀生效（`EyeAnimator.set_auto_blink`）。眨單眼這類動作型表情照常。"""
        with self._lock:
            self.auto_blink = bool(enabled)

    def set_resting(self, resting: bool) -> None:
        """duckd 告訴眼睛現在是不是「休息中」（休息時段、沒有對話也沒有任務）。"""
        with self._lock:
            self._resting = bool(resting)

    def _rest_fps_active(self) -> bool:  # 呼叫端持有 _lock
        """休息中、而且沒有警示插播（快沒電）也沒有指定表情（失敗表情、預覽、這段話的情緒）在播，才用休息幀率。
        插播的動畫照平時的幀率播，播完回到休息幀率。"""
        if not self._resting:
            return False
        if self._alert and self._t() < self._alert[1]:
            return False
        if self._override and self._t() < self._override[1]:
            return False
        return True

    def rest_fps_active(self) -> bool:
        with self._lock:
            return self._rest_fps_active()

    def effective_fps(self) -> float:
        """現在實際要用的目標幀率。"""
        with self._lock:
            return self.fps_rest if self._rest_fps_active() else self.fps

    def set_refresh_s(self, value: float) -> None:
        """0＝不定期重新初始化；其他值夾在 REFRESH_RANGE。"""
        v = float(value)
        with self._lock:
            self.refresh_s = 0.0 if v <= 0 else min(REFRESH_RANGE[1], max(REFRESH_RANGE[0], v))

    def set_hard_refresh_s(self, value: float) -> None:
        """0＝不定期拉 RES；其他值夾在 REFRESH_RANGE。"""
        v = float(value)
        with self._lock:
            self.hard_refresh_s = 0.0 if v <= 0 else min(REFRESH_RANGE[1], max(REFRESH_RANGE[0], v))

    def request_panel_reinit(self, hard: bool = True) -> int:
        """手動要求重新初始化實體螢幕（送的執行緒在下一幀之前做）。回傳要求序號。"""
        with self._lock:
            self._reinit_pending = bool(hard) or bool(self._reinit_pending)
            self.reinit_seq += 1
            self._reinit_seq_hard = bool(hard)
            return self.reinit_seq

    def _maybe_reinit(self) -> None:
        """送的執行緒呼叫（和 show 同一條，SPI 不會被兩邊同時用）。失敗就丟例外，交給 `_send_one` 放棄實體螢幕。"""
        hw = self.hardware
        if hw is None or not hasattr(hw, "reinit"):
            return
        now = time.monotonic()
        with self._lock:
            manual, self._reinit_pending = self._reinit_pending, None
            due = self.refresh_s > 0 and now - self._last_reinit >= self.refresh_s
            hard_due = self.hard_refresh_s > 0 and now - self._last_hard_reinit >= self.hard_refresh_s
        if manual is None and not due and not hard_due:
            return
        hard = bool(manual) if manual is not None else hard_due
        t0 = time.perf_counter()
        hw.reinit(hard=hard)
        self._last_reinit = time.monotonic()
        if hard:
            self._last_hard_reinit = self._last_reinit
        self.reinits["manual" if manual is not None else ("auto_hard" if hard else "auto")] += 1
        self.reinit_ms.append((time.perf_counter() - t0) * 1000.0)
        del self.reinit_ms[:-20]

    #: 設定頁 key → 重新初始化間隔的 setter 名稱
    REFRESH_KEYS = {"eyes.panel.refresh_s": "set_refresh_s", "eyes.panel.hard_refresh_s": "set_hard_refresh_s"}

    def refresh_settings(self) -> dict:
        """實際在用的重新初始化間隔（給 settings_applied；夾過範圍後的值）。"""
        return {"eyes.panel.refresh_s": int(round(self.refresh_s)), "eyes.panel.hard_refresh_s": int(round(self.hard_refresh_s))}

    #: 設定頁 key → RingStyle 欄位
    RING_KEYS = {"eyes.ring.width": "width_px", "eyes.ring.level": "level", "eyes.ring.palette": "palette",
                 "eyes.ring.conversation": "conversation", "eyes.ring.standby": "standby"}

    def set_ring_style(self, **fields) -> None:
        """更新外環外觀（`RingStyle.make` 會夾範圍、不認得的值退回預設）；沒給的欄位維持原值。"""
        with self._lock:
            cur = self.ring_style
            merged = {k: fields.get(k, getattr(cur, k)) for k in ("width_px", "level", "palette", "conversation", "standby")}
            self.ring_style = self._de.RingStyle.make(**merged)

    def ring_settings(self) -> dict:
        """實際在用的外環外觀，key 用設定頁的 key（給 settings_applied）。"""
        st = self.ring_style
        return {key: getattr(st, f) for key, f in self.RING_KEYS.items()}

    def apply_snapshot(self, snap: dict) -> None:
        """眼睛子行程用：照父行程（duckd）送來的快照畫。表情已經由父行程決定（含 express 到期），這裡不再判斷。"""
        with self._lock:
            self._base, self._override, self._override_kind = snap["expression"], None, None
            self._festive = snap.get("festive")
            self._device = snap["device"]
            self._audio_level, self._gaze = snap.get("audio_level"), snap.get("gaze")
        if "brightness" in snap:
            self.set_brightness(snap["brightness"])
        if "fps" in snap:
            self.set_fps(snap["fps"])
        if "fps_rest" in snap:
            self.set_fps_rest(snap["fps_rest"])
        if "auto_blink" in snap:
            self.set_auto_blink(snap["auto_blink"])
        if "resting" in snap:  # 父行程已經算進警示與指定表情（rest_fps_active）；子行程這邊沒有插播，直接照用
            self.set_resting(snap["resting"])
        if "ring_style" in snap:
            self.set_ring_style(**snap["ring_style"])
        if "refresh_s" in snap:
            self.set_refresh_s(snap["refresh_s"])
        if "hard_refresh_s" in snap:
            self.set_hard_refresh_s(snap["hard_refresh_s"])
        if "reinit" in snap:
            seq, hard = snap["reinit"]
            if self._reinit_seen is not None and seq != self._reinit_seen:
                self.request_panel_reinit(hard)
            self._reinit_seen = seq

    @property
    def expression(self) -> str:
        """現在的表情代號（會送給 Nous）。節慶圖示不是表情：顯示時這裡仍是底下的表情，圖示看 `stats()["festive_icon"]`。"""
        with self._lock:
            return self._current()

    def _festive_now(self) -> str | None:  # 呼叫端持有 _lock
        self._current()  # 過期的警示與指定表情先清掉
        return self._festive if self._alert is None and self._override is None else None

    def expression_state(self) -> dict:
        """現在的表情、誰決定的（alert／local／nous／speech／presence）、還剩幾秒（沒有時限是 null）。"""
        with self._lock:
            name = self._current()
            t = self._t()
            if self._alert:
                return {"expression": name, "expression_source": "alert",
                        "expression_until_s": round(max(self._alert[1] - t, 0.0), 2)}
            if self._override:
                end = self._override[1]
                return {"expression": name, "expression_source": self._override_source,
                        "expression_until_s": None if end == float("inf") else round(max(end - t, 0.0), 2)}
            return {"expression": name, "expression_source": "presence", "expression_until_s": None}

    def catalog(self) -> list[dict]:
        """本機 `expressions`：每個表情的 id、中文名、音效代號、Nous 能不能叫（不能＝本機專用，反映真實狀態）。"""
        return [{"id": e.id, "name_zh": e.name_zh, "sound": e.sound, "nous_allowed": self._de.nous_can_request(e.id)}
                for e in self._de.EXPRESSIONS.values()]

    def _t(self) -> float:
        return time.monotonic() - self._t0

    def _current(self) -> str:
        if self._alert:
            if self._t() < self._alert[1]:
                return self._alert[0]
            self._alert = None
        if self._override and self._t() >= self._override[1]:
            self._override, self._override_kind = None, None
        return self._override[0] if self._override else self._base

    def render_once(self):
        """畫一幀，回傳（左眼, 右眼）兩張 240×240 RGB。"""
        with self._lock:
            t = self._t()
            self._anim.set_expression(self._festive_now() or self._current(), t)
            self._anim.set_auto_blink(self.auto_blink, t)
            frame = self._anim.frame(t, self._de.Inputs(gaze=self._gaze, audio_level=self._audio_level))
            device = self._device
            brightness = self.brightness
            style = self.ring_style
        t0 = time.perf_counter()
        # 亮度在渲染時套用：表情層與狀態環一起調暗，但「鏡頭開著」的青色環有最低亮度（ADR-0006 §4.2.2）
        left, right = self._de.render_frame(frame, device, t, brightness=brightness, ring_style=style)
        self.ring = self._de.ring_spec(device, t, brightness, style).name
        self.render_ms.append((time.perf_counter() - t0) * 1000.0)
        if len(self.render_ms) > 200:
            del self.render_ms[:100]
        self.frames += 1
        return left, right

    def write_panel(self, left, right) -> None:
        if self.panel_path is None:
            return
        if self.hardware is not None:  # 有實體螢幕：PNG 只是預覽，每秒最多一次
            now = time.monotonic()
            if now - self._png_at < 1.0:
                return
            self._png_at = now
        img = self._np.concatenate([left, self._np.zeros((left.shape[0], 16, 3), dtype=left.dtype), right], axis=1)
        tmp = self.panel_path.with_name(f"{self.panel_path.name}.{os.getpid()}.tmp")  # 每個行程自己的：重開時新舊兩個可能同時在寫
        self.panel_path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(encode_png(self._np.ascontiguousarray(img)))
        os.replace(tmp, self.panel_path)

    def show(self, left, right) -> None:
        """送到實體螢幕（有的話）並寫虛擬面板。"""
        self._shown_at.append(time.monotonic())
        if self.hardware is not None:
            self._maybe_reinit()
            t0 = time.perf_counter()
            self.hardware.show(left, right)
            self.last_hw_sent = time.monotonic()
            self.send_ms.append((time.perf_counter() - t0) * 1000.0)
            if len(self.send_ms) > 200:
                del self.send_ms[:100]
        self.write_panel(left, right)

    def _drop_hardware(self, why: str) -> None:
        log = logging.getLogger("duckd.eyes")
        log.error("實體眼睛螢幕不能用，退回虛擬面板：%s", why)
        self.hardware_error = why[:150]
        hw, self.hardware = self.hardware, None
        try:
            hw.close()
        except Exception:  # noqa: BLE001
            log.exception("關閉實體螢幕失敗")

    def _send_one(self, left, right) -> None:
        try:
            self.show(left, right)
        except Exception as exc:  # noqa: BLE001 眼睛壞了不能拖垮身體
            if self.hardware is not None:
                self._drop_hardware(f"send failed: {exc}")
            else:
                logging.getLogger("duckd.eyes").exception("虛擬面板寫入失敗")
                self._stop.wait(2.0)

    def start(self) -> None:
        """渲染與傳送分兩個執行緒：送第 N 幀時同時畫第 N+1 幀（中間只放一幀，送不完渲染就等）。

        兩邊加起來的時間變成取較慢的那一邊。numpy 渲染時放開 GIL；spidev 的 ioctl 是否放開 GIL
        以 Pi 上實測為準（驗證紀錄）。
        """
        if self._thread:
            return
        self._stop.clear()
        self._queue: queue.Queue = queue.Queue(maxsize=1)

        def render_loop() -> None:
            next_t = time.monotonic()
            while True:
                next_t += 1.0 / self.effective_fps()  # 每圈重讀：設定頁改幀率、進出休息即時生效
                wait = next_t - time.monotonic()
                if wait < 0:  # 落後就不追，從現在重新起算
                    next_t, wait = time.monotonic(), 0.0
                if self._stop.wait(wait):
                    break
                try:
                    frame = self.render_once()
                except Exception:  # noqa: BLE001
                    logging.getLogger("duckd.eyes").exception("眼睛渲染失敗")
                    self._stop.wait(2.0)
                    continue
                while not self._stop.is_set():  # 上一幀還沒送走就等（不丟幀、不堆積）
                    try:
                        self._queue.put(frame, timeout=0.2)
                        break
                    except queue.Full:
                        continue

        def send_loop() -> None:
            while not self._stop.is_set():
                try:
                    frame = self._queue.get(timeout=0.2)
                except queue.Empty:
                    continue
                self._send_one(*frame)

        self._sender = threading.Thread(target=send_loop, name="duckd-eyes-send", daemon=True)
        self._sender.start()
        self._thread = threading.Thread(target=render_loop, name="duckd-eyes", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None
        if getattr(self, "_sender", None):
            self._sender.join(timeout=2.0)  # 送完手上那一幀才關螢幕
            self._sender = None
        if self.hardware is not None:
            try:
                self.hardware.close()  # 只放開 SPI／GPIO；BLK 沒有下拉，背光可能維持亮著（設計文件 §1.2）
            except Exception:  # noqa: BLE001
                logging.getLogger("duckd.eyes").exception("關閉實體螢幕失敗")

    def stats(self) -> dict:
        with self._lock:
            camera = bool(self._device.camera_streaming)
            festive = self._festive_now()
        out: dict = {"panel": self.panel_kind, "frames": self.frames, **self.expression_state(), "festive_icon": festive,
                     "brightness": self.brightness, "auto_blink": self.auto_blink, "fps_target": self.effective_fps(), "fps_normal": self.fps,
                     "fps_rest": self.fps_rest, "fps_mode": "rest" if self.rest_fps_active() else "normal", "camera_streaming": camera, "ring": self.ring,
                     "ring_style": self.ring_settings()}
        recent = [t for t in self._shown_at if time.monotonic() - t <= 3.0]
        if len(recent) >= 2:
            out["fps_actual"] = round((len(recent) - 1) / (recent[-1] - recent[0]), 1)  # 最近 3 秒
        if self.hardware_error:
            out["hardware_error"] = self.hardware_error
        ms = sorted(self.render_ms)
        if ms:
            out.update(render_ms_median=round(ms[len(ms) // 2], 1), render_ms_max=round(ms[-1], 1))
        sm = sorted(self.send_ms)
        if sm:
            out.update(send_ms_median=round(sm[len(sm) // 2], 1), send_ms_max=round(sm[-1], 1))
        hw = self.hardware
        if hw is not None and getattr(hw, "frames", 0):
            out["px_per_frame"] = round(hw.pixels_sent / hw.frames)  # 兩眼合計
            out["blits_per_frame"] = round(getattr(hw, "blits", 0) / hw.frames, 1)
        if hw is not None and hasattr(hw, "reinit"):
            out["refresh_s"] = self.refresh_s
            out["hard_refresh_s"] = self.hard_refresh_s
            out["panel_reinits"] = dict(self.reinits)
            out["last_reinit_age_s"] = round(time.monotonic() - self._last_reinit, 1)
            if self.reinit_ms:
                out["reinit_ms_max"] = round(max(self.reinit_ms), 1)
        last = self.last_hw_sent
        if last is not None:
            # 渲染心跳（ADR-0013 §2.3）：最後一次把一幀送進實體螢幕的 SPI 到現在幾秒。面板沒有回讀，送出不等於畫面亮著。
            out["last_sent_mono"] = last
            out["last_sent_age_s"] = round(time.monotonic() - last, 2)
        return out
