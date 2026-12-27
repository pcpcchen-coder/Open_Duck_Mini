"""「拍一張」（ADR-0039）：使用者在喚醒詞對話裡叫鴨子看東西時，拍左眼一張，壓成 JPEG 交給**同一片 Pi 上的 duckd**。

由 `camera_service --photo` 使用，**預設關**。使用者 2026-12-26 決定：這一張可以送給對話用的雲端模型看
（只限這一種照片，ADR-0039 §3）。duckd 那一端是它自己的 `--photo`（`voice_photo.py`，也預設關），兩邊都打開才拍得到。

請求只從 duckd 的 `status` 讀（和看臉、導航同一條本機插座），沒有另外開埠，別的程式送不進來：

    "photo": {"session": "ph_7f3a", "req": 3, "want": "photo", "expires_in_s": 4.2}

- `session`：這一段對話；對話結束 duckd 就拿掉整個 `photo`，鏡頭當場關。是不是喚醒詞開始的對話由 duckd 判斷，這裡不判斷。
- `req`：每次開口加 1，同一個號碼只回一次。`want`：`open`（只打開鏡頭）或 `photo`（拍一張）。
- duckd 偶爾沒回答時沿用上次的最多 `STATUS_GAP_S`。

順序由 `camera_service.decide` 決定：隱私設定 → 借用鎖 → 導航任務 → 拍照 → 看臉。前三個擋著就立刻回原因。
眼睛心跳與青色環由 `uvc.UvcStereoSource` 檢查，沒有旁路；**確認環是青色之前不轉換、不看任何畫面**。
使用者開口要求時不受休息時段限制（整合線的裁定，不是使用者的決定）。

拍法：每次都用收到請求之後才曝光的畫面（先丟掉緩衝裡的），等亮度穩定才取。最多等 `ANSWER_S`。
不會回假圖或舊圖：拍不到就是 `ok: false` 加 `reason`（`REASONS`）。

開多久：最後一次開口後 `IDLE_S` 關；連續開著最多 `OPEN_MAX_S`，之後再開口會重開。對話結束、離開上面的順序就立刻關。

每 `READY_EVERY_S` 另外送一次 `{"cmd": "photo-ready", "ready": true, "mock": false}`，讓 duckd 知道這個服務在、能不能拍；
現在拍不了就是 `"ready": false` 加 `reason`（`privacy`、`busy`、`no_camera`）。在背景送，不拖慢前方障礙。

交出去的是 `{"cmd": "photo-result", ...}`，走 duckd 的 UNIX socket（只有同一個帳號連得到）。影像只在記憶體裡：不寫檔、
不進 log、不留副本；送不到就丟掉、不重送。`luma`、`chroma` 是整張的平均亮度與平均色差（0～255）：`chroma` 每次都接近 0，
代表這支鏡頭是灰階的。

驗證層級：**單元測試（合成畫面 mock、假 duckd）**。沒有開過真的鏡頭、沒有上 Pi。
"""

from __future__ import annotations

import base64
import math
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

#: 一張 JPEG 最大多少 bytes。base64 之後 58,668 字元，加上外框仍放得進 duck-link 一框的 65,536（ADR-0039 §4）。
MAX_JPEG_BYTES = 44_000
#: 依序試，第一個放得下的就用：(寬度, 品質)
LADDER = ((640, 85), (640, 75), (640, 65), (640, 50), (640, 35), (480, 50), (480, 35))
IDLE_S = 30.0
OPEN_MAX_S = 120.0
#: 一個請求最多多久要有結果（開鏡頭約 1 s、環最多 3 s、亮度穩定最多 `SETTLE_MAX_S`；都沒在實機量過）
ANSWER_S = 8.0
STATUS_GAP_S = 1.0
#: 亮度連續這麼多張變化都在 `SETTLE_STEP` 以內才算穩定；等超過 `SETTLE_MAX_S` 就照拍（未校準）
SETTLE_FRAMES = 3
SETTLE_STEP = 4.0
SETTLE_MAX_S = 1.5
#: 緩衝裡可能有收到請求之前的畫面（`uvc` 的 BUFFERSIZE 是 2）
STALE_FRAMES = 2
RETRY_RING_S = 30.0
READY_EVERY_S = 2.0
#: 交照片時等 duckd 回覆多久。12-26 量到 duckd 控制迴圈單圈最長 0.623 s，所以比平常問狀態的 0.5 s 長
DELIVER_TIMEOUT_S = 2.0

REASONS = ("privacy", "busy", "mission", "eyes_down", "ring_not_shown", "no_camera", "timeout", "too_large", "internal")
_SESSION = re.compile(r"[A-Za-z0-9_-]{1,64}")


@dataclass(frozen=True)
class PhotoRequest:
    session: str
    req: int
    want: str


def parse_request(status: dict | None) -> PhotoRequest | None:
    """duckd `status` 裡現在有效的請求；沒有、過期或不合格都是 None（不猜）。"""
    p = status.get("photo") if isinstance(status, dict) and status.get("ok") else None
    if not isinstance(p, dict):
        return None
    session, req, want, left = (p.get(k) for k in ("session", "req", "want", "expires_in_s"))
    if not isinstance(session, str) or not _SESSION.fullmatch(session) or type(req) is not int or req < 1 or want not in ("open", "photo"):
        return None
    if isinstance(left, bool) or not isinstance(left, (int, float)) or not 0 < left < math.inf:
        return None
    return PhotoRequest(session, req, want)


def encode_jpeg(bgr: np.ndarray, max_bytes: int = MAX_JPEG_BYTES) -> tuple[bytes, int, int, int] | None:
    """壓成放得下的 JPEG：(內容, 寬, 高, 品質)；怎麼壓都太大回 None。只在記憶體裡。"""
    import cv2

    h, w = bgr.shape[:2]
    for width, quality in LADDER:
        size = (min(width, w), round(h * min(width, w) / w))
        img = bgr if size == (w, h) else cv2.resize(bgr, size, interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
        if ok and len(buf) <= max_bytes:
            return buf.tobytes(), size[0], size[1], quality
    return None


def _small(bgr: np.ndarray) -> np.ndarray:
    return bgr[::4, ::4].astype(np.float32)


def luma(bgr: np.ndarray) -> float:
    return float((_small(bgr) @ np.array([0.114, 0.587, 0.299], np.float32)).mean())


def chroma(bgr: np.ndarray) -> float:
    s = _small(bgr)
    return float((s.max(axis=-1) - s.min(axis=-1)).mean())


@dataclass
class _Counters:
    opens: int = 0
    closes: int = 0
    photos: int = 0
    undelivered: int = 0
    failed: dict = field(default_factory=dict)


class PhotoTaker:
    """`update` 看有沒有事要做，`step` 做一小步；`camera_service` 每個週期各呼叫一次。

    `open_source()`：開鏡頭（`UvcStereoSource`）。`deliver(msg) -> bool`：交給 duckd，回有沒有收下。
    """

    def __init__(self, open_source: Callable[[], object], deliver: Callable[[dict], bool], clock: Callable[[], float] = time.monotonic) -> None:
        self.open_source, self.deliver, self.clock = open_source, deliver, clock
        self.source = None
        self.counters = _Counters()
        self._session: str | None = None
        self._req = 0  # 這一段對話看過最大的號碼
        self._pending: PhotoRequest | None = None
        self._seen = -math.inf  # 上次在 status 裡看到有效請求的時間
        self._ring_until = -math.inf
        self._since = self._opened = self._used = 0.0
        #: 設定頁可以改（`camera_settings`），下一個週期就照新的算
        self.idle_s, self.open_max_s = IDLE_S, OPEN_MAX_S

    # ---- 請求 ----

    def update(self, status: dict | None) -> bool:
        """要不要用鏡頭（有還沒回的請求，或鏡頭還開著等下一句）。"""
        now = self.clock()
        r = parse_request(status)
        if r is not None:
            self._seen = now
            if r.session != self._session:
                self.close()
                self._session, self._req = r.session, 0
            if r.req > self._req:
                self._req, self._pending, self._since = r.req, r, now
                self._reset_picture()
        elif (isinstance(status, dict) and status.get("ok")) or now - self._seen > STATUS_GAP_S:
            self.close()
        if self.source is not None and self._pending is None and (now - self._used >= self.idle_s or now - self._opened >= self.open_max_s):
            self._close_source()
        return self._pending is not None or self.source is not None

    def _reset_picture(self) -> None:
        self._skip, self._steady, self._last_luma, self._settle_from = STALE_FRAMES, 0, None, None

    def refuse(self, reason: str) -> None:
        """現在輪不到拍照：關鏡頭；有請求就回原因。"""
        self._close_source()
        self._fail(reason)

    # ---- 鏡頭 ----

    def _close_source(self) -> None:
        if self.source is not None:
            try:
                self.source.close()
            except Exception:  # noqa: BLE001 關的時候出錯也要算關了
                pass
            self.source = None
            self.counters.closes += 1

    def close(self) -> None:
        self._pending = None
        self._close_source()

    def _camera_failed(self, exc: Exception) -> None:
        from .uvc import CameraBlocked, CameraBusy

        reason = exc.kind if isinstance(exc, CameraBlocked) else "busy" if isinstance(exc, CameraBusy) else "no_camera"
        if reason == "ring_not_shown":  # 每試一次，鏡頭會開著約 3 秒而沒有提示
            self._ring_until = self.clock() + RETRY_RING_S
        self.refuse(reason)

    def step(self) -> None:
        from .uvc import CameraError

        try:
            if self.source is None:
                if self._pending is None:
                    return
                if self.clock() < self._ring_until:
                    self._fail("ring_not_shown")
                    return
                self.source = self.open_source()
                self.counters.opens += 1
                self._opened = self._used = self.clock()
                return
            self._look()
        except CameraError as exc:
            self._camera_failed(exc)
        except Exception:  # noqa: BLE001 拍照出錯不能弄停鏡頭服務（前方障礙也在裡面）
            self.refuse("internal")

    def _look(self) -> None:
        want = self._pending
        if want is None:
            self.source.grab()  # 等下一句：照樣查眼睛與環，緩衝也不會放到舊
            return
        if self.clock() - self._since >= ANSWER_S:
            self._fail("timeout")
            return
        if not self.source.ring_confirmed:  # 還沒有看得見的提示：不看
            self.source.grab()
            return
        if want.want == "open":
            self._answer({"ok": True})
            return
        if self._skip > 0:
            if self.source.grab():
                self._skip -= 1
            return
        frame = self.source.read()
        if frame is None:
            return
        now, bright = self.clock(), luma(frame.left)
        if self._settle_from is None:
            self._settle_from = now
        self._steady = self._steady + 1 if self._last_luma is not None and abs(bright - self._last_luma) <= SETTLE_STEP else 0
        self._last_luma = bright
        if self._steady < SETTLE_FRAMES and now - self._settle_from < SETTLE_MAX_S:
            return
        got = encode_jpeg(frame.left)
        if got is None:
            self._fail("too_large")
            return
        data, w, h, quality = got
        self._answer({"ok": True, "jpeg_b64": base64.b64encode(data).decode("ascii"), "width": w, "height": h, "quality": quality,
                      "age_s": round(max(0.0, now - frame.t_capture), 3), "luma": round(bright, 1), "chroma": round(chroma(frame.left), 1),
                      "mock": bool(frame.mock)})

    # ---- 回覆 ----

    def _fail(self, reason: str) -> None:
        if self._pending is not None:
            self.counters.failed[reason] = self.counters.failed.get(reason, 0) + 1
            self._answer({"ok": False, "reason": reason})

    def _answer(self, body: dict) -> None:
        r, self._pending = self._pending, None
        self._used = self.clock()
        try:
            taken = self.deliver({"session": r.session, "req": r.req, "want": r.want, **body})
        except Exception:  # noqa: BLE001 例外內容可能帶著照片：不印
            taken = False
        if not taken:
            self.counters.undelivered += 1
        elif "jpeg_b64" in body:
            self.counters.photos += 1


def deliver_to_duckd(msg: dict) -> bool:
    """交給 duckd。duckd 沒開 `--photo`、是舊版或請求已經取消時回 False，照片丟掉。"""
    from .eyes_gate import request_duckd

    reply = request_duckd({"cmd": "photo-result", **msg}, timeout_s=DELIVER_TIMEOUT_S)
    return bool(reply and reply.get("ok") is True)


class ReadySender:
    """在背景送「可以拍照」；上一次還沒送完就跳過這一次。"""

    def __init__(self, send: Callable[[dict], object] | None = None) -> None:
        self._send = send or self._to_duckd
        self._thread: threading.Thread | None = None

    @staticmethod
    def _to_duckd(msg: dict) -> None:
        from .eyes_gate import request_duckd

        request_duckd(msg)

    def __call__(self, msg: dict) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._send, args=(msg,), daemon=True)
            self._thread.start()
