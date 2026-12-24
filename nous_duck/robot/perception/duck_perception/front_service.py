"""前方障礙的送出服務（ADR-0029 PR 3）：導航任務期間開鏡頭，把 `front_obstacles` 送給 duck-nav。

    python -m duck_perception.camera_service --calib ~/duck/d-line/front_stereo_calib.json

（2026-12-24 起由 `camera_service` 執行；它是唯一會開鏡頭的常駐程式。`python -m duck_perception.front_service` 照舊可用，會轉過去。）

每個週期（預設 10 Hz）：

1. 問 duckd 的 `status`（本機 UNIX socket，和 `eyes_gate` 同一條），讀 `head`：
   - `head.look.requested`：導航的看路請求有沒有在有效期內。**這就是「導航任務期間」的訊號**：runner 從任務開始到結束
     每 0.5 s 送一次 `head-look`（ttl ≤ 1 s；C 線 #298：停下、原地轉、倒退、重新規劃都照送，有沒有帶 `--front-camera`
     都送），任務結束、失敗、被搶車時送 `release`，runner 當掉時 1 s 後自己過期。
     所以這個服務常駐、又有校正檔時，**沒帶 `--front-camera` 的導航任務也會開鏡頭**（只是導航不讀）。這符合
     使用者「只在導航任務期間開」的決定（整合線 2026-12-21 同意）。互動校正程式（`front_calib_run`）送的看路請求
     也一樣是 `source: mission`；它開鏡頭時會先借（`camera_lock`），這個服務會讓出來，期間送 `camera_off`。
   - `head.actual_deg`、`head.actual_t`：頭的讀回角度與讀回時間（`time.monotonic()`，和拍攝時間同一個時鐘）。
   - `head.look.at_pose`、`head.look.blocked`、`head.owner`。
2. **鏡頭只在導航任務期間開**（使用者 2026-12-20 決定）：看路請求有效 → 開；請求過期後再等 `grace_s`（預設 5 s，
   避免 runner 重啟等短暫空檔一直開關）就關。沒有校正檔時**不開鏡頭**，直接回 `no_calibration`。
   開鏡頭照舊經過 `uvc.UvcStereoSource`：眼睛沒在顯示就不准開（`eyes_gate`，沒有旁路），開著時眼睛外環亮。
3. 鏡頭開著：抓一張新的（先丟掉緩衝裡的一張），用讀回的頭角度跑 `FrontObstacleDetector`，送一包。
   鏡頭沒開、開不起來、掉了：送 `camera_off`（任務期間 5 Hz，沒有任務時 1 Hz）。隱私設定不准是 `privacy`、
   眼睛沒在顯示是 `eyes_down`、青色環沒畫出來是 `ring_not_shown`（這種隔 `retry_ring_s` 才再試）。
4. 送到 UDP `127.0.0.1:8796`，緊湊 JSON（ADR-0029 §8.1）。只准送 loopback。

頭角度怎麼換成鏡頭俯角：看路姿勢是 `neck_pitch` 0°、`head_pitch` −38°（duckd 設定），兩個關節的轉軸平行、同方向
（`robot.xml` 兩個都是 `axis="0 0 1"`、中間沒有旋轉；休息姿勢兩個都是負值往下），所以鏡頭俯角跟著
**`neck_pitch + head_pitch` 的和**走。送進偵測的 `HeadReading.pitch_deg` 就是這個和，校正檔的 `head_pitch_ref_deg`
也要用同樣的和（`front_calib.CameraPose`）。脖子轉動也會讓鏡頭位置移一點（±5° 約 1 cm 高度），**沒修正**。
`head_yaw`、`head_roll` 不修正：偏離超過 `yaw_roll_tol_deg`（2°，未校準）就當成頭不在位（`head_pose`）；
讀回裡**沒有** `head_yaw` 或 `head_roll` 也當成不在位（保守；duckd 現在四個關節都會回）。

回報 `head_pose` 的情況：duckd 連不到或沒有讀回、`look.blocked` 不是 null（頭被對話、手勢、本機操控、追蹤拿走，
或停放、放鬆、休息、急停）、`look.at_pose` 不是 true、讀回時間和拍攝時間差超過 `head_max_age_s`、yaw／roll 偏太多或沒有讀回。

驗證層級：**單元測試（假 duckd status、合成雙目畫面 mock、假 UDP）**。沒有接真的鏡頭跑過、沒有上 Pi。
已知沒量的：`status` 在 Pi 上一次要多久（回覆很大）、UVC 緩衝讓實際曝光比 `t_capture` 早多少（`t_capture` 是取出畫面的時間）。
影像只在記憶體裡，這個模組沒有寫檔或傳送影像的功能；送出去的只有點、看過的範圍與原因代碼。
"""

from __future__ import annotations

import ipaddress
import json
import math
import socket
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .front_calib import FrontStereoCalib
from .front_obstacles import FrontObstacleDetector, FrontObstacleResult, HeadReading, front_obstacles_message, invalid

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8796
PITCH_JOINTS = ("neck_pitch", "head_pitch")


@dataclass(frozen=True)
class ServiceConfig:
    rate_hz: float = 10.0  # 鏡頭開著時的處理頻率上限（深度至少 5 Hz，§8.3）
    idle_rate_hz: float = 1.0  # 沒有任務時送 camera_off 的頻率
    waiting_rate_hz: float = 5.0  # 任務中但鏡頭沒開（開不起來、掉了）時送 camera_off 的頻率
    grace_s: float = 5.0  # 看路請求過期後再等多久才關鏡頭（暫定）
    retry_open_s: float = 2.0  # 開不起來時多久再試
    retry_ring_s: float = 30.0  # 環沒畫出來時隔多久再試：每試一次，鏡頭會開著約 3 秒而沒有提示
    head_max_age_s: float = 0.3  # 頭的讀回時間和拍攝時間最多差多少（未校準）
    yaw_roll_tol_deg: float = 2.0  # head_yaw、head_roll 偏離多少就當不在位（未校準；不受重力影響）


@dataclass(frozen=True)
class HeadState:
    """從 duckd `status` 讀出來的頭部狀態。"""

    reading: HeadReading | None
    requested: bool
    actual_t: float | None
    #: reading 是 None 或不能用的原因（給人看）
    error: str | None = None
    yaw_roll_deg: tuple[float, float] = (0.0, 0.0)


def head_from_status(status: dict | None) -> HeadState:
    """duckd `status` → `HeadState`（純邏輯）。`status` 是 None＝duckd 連不到。"""
    if not isinstance(status, dict) or not status.get("ok", False):
        return HeadState(None, False, None, "duckd unreachable")
    head = status.get("head")
    if not isinstance(head, dict):
        return HeadState(None, False, None, "duckd status has no head")
    look = head.get("look") if isinstance(head.get("look"), dict) else {}
    requested = look.get("requested") is True
    actual = head.get("actual_deg")
    t = head.get("actual_t")
    if not isinstance(actual, dict) or not all(isinstance(actual.get(n), (int, float)) for n in PITCH_JOINTS):
        return HeadState(None, requested, None, "no head readback")
    blocked = look.get("blocked")
    at_pose = look.get("at_pose")
    reading = HeadReading(
        pitch_deg=float(actual["neck_pitch"]) + float(actual["head_pitch"]),
        yaw_deg=float(actual["head_yaw"]) if isinstance(actual.get("head_yaw"), (int, float)) else None,
        # 頭被別人拿走（blocked）時就算角度剛好對也不算在位：隨時會動
        at_pose=bool(at_pose is True and blocked is None),
        owner=head.get("owner") if isinstance(head.get("owner"), str) else None,
        blocked=blocked if isinstance(blocked, str) else None,
    )
    # 沒有 yaw／roll 讀回就當成偏很多（不在位），不要當成 0 放行
    yaw = float(actual["head_yaw"]) if isinstance(actual.get("head_yaw"), (int, float)) else math.inf
    roll = float(actual["head_roll"]) if isinstance(actual.get("head_roll"), (int, float)) else math.inf
    return HeadState(reading, requested, float(t) if isinstance(t, (int, float)) else None, None, (yaw, roll))


def udp_sender(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> Callable[[dict], None]:
    """只准送 loopback：障礙點不離開這片板子。"""
    if not ipaddress.ip_address(host).is_loopback:
        raise ValueError(f"只能送到 loopback，不能送到 {host}")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def send(msg: dict) -> None:
        try:
            sock.sendto(encode(msg), (host, port))
        except OSError:
            pass  # duck-nav 沒開（沒有任務）時送不到是正常的；導航靠過期判斷

    return send


def encode(msg: dict) -> bytes:
    return json.dumps(msg, separators=(",", ":")).encode("utf-8")


@dataclass
class _Counters:
    sent: int = 0
    by_reason: dict = field(default_factory=dict)
    opens: int = 0
    open_failures: int = 0
    closes: int = 0
    last_open_error: str | None = None


class FrontObstacleService:
    """一個週期一個 `step()`；`run()` 照頻率一直跑。所有對外的東西（duckd、鏡頭、UDP、時鐘）都可以換成假的。"""

    def __init__(
        self,
        calib: FrontStereoCalib | None,
        status_fn: Callable[[], dict | None],
        open_source: Callable[[], object],
        send: Callable[[dict], None],
        *,
        calib_error: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        config: ServiceConfig | None = None,
        detector: FrontObstacleDetector | None = None,
    ) -> None:
        self.calib = calib
        self.calib_error = calib_error if calib is None else None
        self.status_fn, self.open_source, self.send, self.clock = status_fn, open_source, send, clock
        self.cfg = config or ServiceConfig()
        self.detector = detector if detector is not None else (FrontObstacleDetector(calib) if calib is not None else None)
        if self.detector is not None and self.detector.calib_error:
            self.calib_error = self.detector.calib_error
        self.source = None
        #: 最近一次開不起來或掉線的例外；鏡頭開著時是 None
        self.open_failure: Exception | None = None
        #: 這個週期抓到的畫面（還沒看過頭在不在位）；沒有就是 None。找標籤用同一張（`tag_look`）
        self.frame = None
        self.seq = 0
        self._last_requested: float | None = None
        self._next_open = 0.0
        self._next_idle_send = 0.0
        self.counters = _Counters()

    # ---- 鏡頭 ----

    @property
    def camera_open(self) -> bool:
        return self.source is not None

    def _close(self) -> None:
        if self.source is not None:
            try:
                self.source.close()
            except Exception:  # noqa: BLE001 關的時候出錯也要算關了
                pass
            self.source = None
            self.counters.closes += 1

    def close(self) -> None:
        self._close()

    def _failed(self, now: float, exc: Exception) -> None:
        self.open_failure = exc
        self.counters.last_open_error = str(exc)[:120]
        self._next_open = now + (self.cfg.retry_ring_s if self.off_reason() == "ring_not_shown" else self.cfg.retry_open_s)

    def off_reason(self) -> str:
        """任務中鏡頭沒開的原因代碼。"""
        from .uvc import CameraBlocked

        return self.open_failure.kind if isinstance(self.open_failure, CameraBlocked) else "camera_off"

    def _try_open(self, now: float) -> None:
        from .uvc import CameraError

        if now < self._next_open:
            return
        try:
            self.source = self.open_source()
            self.counters.opens += 1
            self.counters.last_open_error = None
            self.open_failure = None
        except CameraError as exc:  # 包含 CameraBlocked（眼睛沒在顯示）
            self.source = None
            self.counters.open_failures += 1
            self._failed(now, exc)

    # ---- 一個週期 ----

    def _emit(self, result: FrontObstacleResult, t_capture: float, mock: bool) -> dict:
        self.seq += 1
        msg = front_obstacles_message(result, self.seq, t_capture, mock)
        self.send(msg)
        self.counters.sent += 1
        self.counters.by_reason[result.reason] = self.counters.by_reason.get(result.reason, 0) + 1
        return msg

    def _emit_idle(self, now: float, result: FrontObstacleResult, rate_hz: float) -> dict | None:
        if now < self._next_idle_send:
            return None
        self._next_idle_send = now + 1.0 / rate_hz
        return self._emit(result, now, self.calib.mock if self.calib is not None else False)

    def _head_problem(self, head: HeadState, t_capture: float) -> str | None:
        if head.reading is None:
            return head.error or "no head reading"
        if head.actual_t is None:
            return "no head readback time"
        if abs(t_capture - head.actual_t) > self.cfg.head_max_age_s:
            return f"head readback {abs(t_capture - head.actual_t):.2f} s from capture"
        yaw, roll = head.yaw_roll_deg
        if not (math.isfinite(yaw) and math.isfinite(roll)):
            return "no head yaw/roll readback"
        if max(abs(yaw), abs(roll)) > self.cfg.yaw_roll_tol_deg:
            return f"head yaw/roll {yaw:.1f}/{roll:.1f} deg"
        return None

    def mission_active(self, status: dict | None, now: float) -> bool:
        """導航任務期間（看路請求有效，或過期還在緩衝期內）。重複呼叫沒有關係。"""
        if head_from_status(status).requested:
            self._last_requested = now
        return self._last_requested is not None and now - self._last_requested <= self.cfg.grace_s

    def step(self, blocked: str | None = None, hold: bool = False) -> dict | None:
        """跑一個週期；回傳這個週期送出的訊息（沒送就 None）。

        `blocked`：現在不准開鏡頭的原因（`camera_service` 給的，例如隱私設定）；有給就關鏡頭，
        `"privacy"` 照送，其他送 `camera_off`。
        `hold`：看路已經放開，但導航在停車找標籤，鏡頭要繼續開著（`tag_look`）。頭不在看路姿勢，所以照樣送 `head_pose`。
        """
        from .uvc import CameraError

        now = self.clock()
        self.frame = None
        status = self.status_fn()
        head = head_from_status(status)
        mission = self.mission_active(status, now) or hold

        if blocked is not None:
            self._close()
            return self._emit_idle(now, invalid("privacy" if blocked == "privacy" else "camera_off", head.reading, error=blocked),
                                   self.cfg.waiting_rate_hz if mission else self.cfg.idle_rate_hz)
        if self.detector is None:  # 沒有校正檔：不開鏡頭
            self._close()
            return self._emit_idle(now, invalid("no_calibration", head.reading, error=self.calib_error),
                                   self.cfg.waiting_rate_hz if mission else self.cfg.idle_rate_hz)
        if not mission:
            self._close()
            return self._emit_idle(now, invalid("camera_off", head.reading, error="no navigation look request"), self.cfg.idle_rate_hz)
        if self.source is None:
            self._try_open(now)
        if self.source is None:
            return self._emit_idle(now, invalid(self.off_reason(), head.reading, error=self.counters.last_open_error or "camera not open"),
                                   self.cfg.waiting_rate_hz)

        try:
            self.source.grab()  # 丟掉緩衝裡比較舊的一張
            frame = self.source.read()
        except CameraError as exc:  # 掉線（CameraLost）、眼睛停了（CameraBlocked）
            self._close()
            self._failed(now, exc)
            self._next_idle_send = 0.0
            return self._emit_idle(now, invalid(self.off_reason(), head.reading, error=self.counters.last_open_error), self.cfg.waiting_rate_hz)
        if frame is None or frame.right is None:
            return None  # 暫時沒有新畫面：這一拍不送，導航靠過期判斷
        self.frame = frame

        problem = self._head_problem(head, frame.t_capture)
        if problem is not None:
            result = invalid("head_pose", head.reading, error=problem)
        else:
            result = self.detector.detect(frame.left, frame.right, head.reading, frame.t_capture, self.clock())
        return self._emit(result, frame.t_capture, bool(frame.mock or self.calib.mock))

    def run(self, should_stop: Callable[[], bool] = lambda: False) -> None:  # pragma: no cover - 迴圈本身
        try:
            while not should_stop():
                t0 = self.clock()
                self.step()
                period = 1.0 / (self.cfg.rate_hz if self.camera_open else self.cfg.waiting_rate_hz)
                time.sleep(max(0.0, period - (self.clock() - t0)))
        finally:
            self._close()


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - 要真的鏡頭與 duckd
    """常駐程式只有一個：`camera_service`。這裡留著舊的指令，等於不開人臉的 `camera_service`。"""
    from .camera_service import main as camera_main

    return camera_main(argv)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
