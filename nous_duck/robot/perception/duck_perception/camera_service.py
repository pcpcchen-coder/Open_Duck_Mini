"""鏡頭服務：**唯一會開鏡頭的常駐程式**，把畫面分給前方障礙偵測（ADR-0029）、找標籤（ADR-0037）與人臉偵測（ADR-0036 階段 1b）。

    python -m duck_perception.camera_service --calib ~/duck/d-line/front_stereo_calib.json [--tags] [--door-view] [--photo] [--face]

**`--face` 預設關**。關著時和原本的 `front_service` 一樣，只在導航任務期間開鏡頭，另外多了隱私設定與借用的檢查。

**`--tags` 預設關**：導航停車抬頭找牆上標籤時，看路請求已經放開，鏡頭原本 5 秒後就關。加了這個選項，導航的「找標籤」請求有效時
（`tag_look`；要對得上 duckd 的任務心跳，時間上限見 `tag_look`）算在「導航任務中」，用已經開著的那個鏡頭，不關掉重開。
**`--photo` 也預設關**（ADR-0039）：使用者在對話裡叫鴨子看東西時拍一張，見 `photo`。設定頁的 `camera.photo` 有寫就用設定，
沒寫才看這個參數；執行中改設定約 1 秒內生效（`camera_settings`）。看臉、找標籤、門口還只看啟動參數。
**`--door-view` 也預設關**：停在門口抬頭看是不是箱子（`door_view`），請求、期限與檢查和找標籤完全相同。

同一時間只跑一種。由上往下，第一個成立的算數（`decide`）：

| 情況 | 鏡頭 | 前方障礙 | 臉的狀態 |
|---|---|---|---|
| `privacy.camera` 關、完全隱私、讀不到隱私設定 | 關 | `privacy` | None，`privacy` |
| 手動工具借用中（`camera_lock`） | 工具在用 | `camera_off` | None，`busy` |
| 導航任務中（看路，結束後再等 5 秒；或停車找標籤） | 有校正檔才開 | 跑 | None，`mission` |
| 對話裡叫它拍照（`--photo`；休息時段也可以） | 開 | `camera_off` | None，`busy` |
| 沒加 `--face` | 關 | `camera_off` | 不送 |
| 讀不到 duckd 的狀態 | 關 | `camera_off` | None，`no_status` |
| 休息時段（使用者 2026-12-24 決定，見 `--face-while-resting`） | 關 | `camera_off` | None，`resting` |
| 其他 | 開 | `camera_off` | 跑 |

眼睛沒在顯示時，`uvc.UvcStereoSource` 自己不准開、已開就關（沒有旁路），臉的狀態是 None、`eyes_down`；恢復後自動重開。
青色環沒畫出來也一樣關，是 `ring_not_shown`，隔 30 秒才再試；確認環是青色之前不做人臉偵測。

休息時段先關（使用者 2026-12-24：「建議：現在先關。」），因為現在那段時間開著沒有用途；**不是改掉 ADR-0013 的鏡頭常開**。家庭監控做出來時要照 ADR-0013 打開。

隱私設定（`robot/settings`）每秒直接看一次檔案：不在、壞掉、值不合格都當成不准，不用設定套件的預設值代替（那等於放寬）。
讀不到的原因改變時在 stderr 印一次。使用者 2026-12-24 決定不做訪客模式；設定檔裡是訪客或夜間時和一般一樣。

輸出都只送 loopback：前方障礙到 8796（格式不變）；臉的狀態到 duckd 的 8793（`face_state.face_state_message`），每秒一次、有變就立刻送。
寫檔只有設定的回報與即時狀態（`camera_settings`）。影像只在記憶體裡、不寫檔；除了 `--photo` 把一張 JPEG 交給同一片 Pi 上的 duckd，這裡沒有傳送影像的功能。log 只有次數與錯誤，**不記什麼時候看到臉**（那等於作息紀錄）。

驗證層級：**單元測試（合成畫面 mock、假 duckd、假 UDP）**。沒有開過真的鏡頭、沒有上 Pi、沒有部署。要等
使用者同意、實機量測之後才能加 `--face` 跑。看臉功能使用者 2026-12-24 決定不裝硬體指示燈，限制見 `eyes_gate`。
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .camera_settings import CameraSettings, CameraValues, StatusFile
from .face_state import (
    FaceState,
    FaceStateConfig,
    FaceStateTracker,
    face_state_message,
    head_pose_from_status,
    unknown,
)
from .front_calib import load_calib
from .front_service import DEFAULT_HOST, DEFAULT_PORT, FrontObstacleService, ServiceConfig, udp_sender
from .link import DEFAULT_PORT as DUCKD_PORT
from .photo import READY_EVERY_S, PhotoTaker, ReadySender, deliver_to_duckd
from .tag_look import OBS_PORT, TagFinder, TagLookRequests, udp_receiver
from .target import to_bearing

#: 認得的模式（設定套件登記的）；只有 `full` 會關鏡頭（ADR-0006 §2.3 的定義）
PRIVACY_MODES = ("normal", "guest", "night", "full")


@dataclass(frozen=True)
class Privacy:
    camera: bool
    mode: str
    #: 讀不到或不合格時的原因（給 log）；正常是空字串
    problem: str = ""


PRIVACY_CLOSED = Privacy(False, "full", "還沒讀到")


def add_settings_path() -> None:
    """讓旁邊的 `robot/settings` 匯入得到（沒有這個資料夾就要靠執行環境裝好的 `duck_settings`）。"""
    sibling = Path(__file__).resolve().parents[2] / "settings"
    if (sibling / "duck_settings").is_dir() and str(sibling) not in sys.path:
        sys.path.insert(0, str(sibling))


def read_privacy(directory: Path | None = None) -> Privacy:
    """直接看設定檔。設定頁這兩項現在還不能改（規劃中），檔案裡沒有就用登記的預設；檔案本身不能用就當成不准。"""
    add_settings_path()
    try:
        from duck_settings import reader, schema  # noqa: PLC0415

        path = (Path(directory) if directory else reader.default_dir()) / reader.SETTINGS_FILE
        if not path.exists():
            return Privacy(False, "full", f"{path.name} 不存在")
        doc, problems = reader.read_file(path)
        values = doc.get("values")
        if not isinstance(values, dict):
            return Privacy(False, "full", "；".join(problems) or f"{path.name} 沒有設定值")
        got = {}
        for key in ("privacy.camera", "privacy.mode"):
            s = schema.BY_KEY[key]
            got[key] = s.validate(values.get(key, s.default))
        if not isinstance(got["privacy.camera"], bool) or got["privacy.mode"] not in PRIVACY_MODES:
            return Privacy(False, "full", "隱私設定的值不合格")
        return Privacy(got["privacy.camera"], got["privacy.mode"])
    except Exception as exc:  # noqa: BLE001 任何讀不到都要收緊，不能放寬
        return Privacy(False, "full", f"{type(exc).__name__}: {exc}"[:120])


@dataclass(frozen=True)
class Decision:
    mode: str  # "off"｜"front"｜"photo"｜"face"
    #: 不准前方障礙偵測開鏡頭的原因；None＝由它自己照任務決定
    front_blocked: str | None = None
    #: 臉的狀態不看的原因（`face_state.WHY`）；mode 是 "face" 時為 None
    face_why: str | None = None


def decide(privacy: Privacy, borrowed: bool, mission: bool, face_enabled: bool, status: dict | None, face_while_resting: bool, photo: bool = False) -> Decision:
    """現在誰可以用鏡頭（純邏輯）。順序就是優先權。"""
    if not privacy.camera or privacy.mode not in ("normal", "guest", "night"):
        return Decision("off", "privacy", "privacy")
    if borrowed:
        return Decision("off", "camera borrowed", "busy")
    if mission:
        return Decision("front", None, "mission")
    if photo:
        return Decision("photo", None, "busy")
    if not face_enabled:
        return Decision("off")
    awake = status.get("awake") if isinstance(status, dict) and status.get("ok") else None
    period = awake.get("period") if isinstance(awake, dict) else None
    if period not in ("awake", "rest"):
        return Decision("off", None, "no_status")
    if period == "rest" and not face_while_resting:
        return Decision("off", None, "resting")
    return Decision("face")


@dataclass(frozen=True)
class CameraServiceConfig:
    detect_hz: float = 5.0
    status_every_s: float = 0.2  # 看臉時多久問一次 duckd；導航任務中每個週期都問
    privacy_every_s: float = 1.0
    send_every_s: float = 1.0
    retry_open_s: float = 2.0
    retry_ring_s: float = 30.0  # 環沒畫出來時：每試一次，鏡頭會開著約 3 秒而沒有提示
    face_while_resting: bool = False


@dataclass
class _Counters:
    face_opens: int = 0
    face_closes: int = 0
    face_open_failures: int = 0
    detections: int = 0
    detect_errors: int = 0
    last_error: str | None = None
    sent: int = 0


@dataclass
class CameraService:
    """一個週期一個 `step()`。所有對外的東西都可以換成假的。

    - `front`：前方障礙；它自己開關鏡頭，但只有 `decide` 說可以時才輪得到它。`status_fn` 會被換成這裡問到的同一份狀態。
    - `open_face`：開看臉用的鏡頭來源；`make_detector()`：做人臉偵測器。`open_face` 是 None＝沒加 `--face`。
    """

    front: FrontObstacleService
    status_fn: Callable[[], dict | None]
    privacy_fn: Callable[[], Privacy]
    borrowed_fn: Callable[[], bool]
    send_face: Callable[[dict], None]
    open_face: Callable[[], object] | None = None
    make_detector: Callable[[], object] | None = None
    #: 鏡頭有沒有接著（只看系統的裝置清單，不開鏡頭）
    present_fn: Callable[[], bool] = lambda: True
    #: 停車找標籤（`tag_look.TagFinder`）；None＝沒加 `--tags`
    tags: TagFinder | None = None
    log: Callable[[str], None] = lambda text: print(text, file=sys.stderr, flush=True)
    clock: Callable[[], float] = time.monotonic
    cfg: CameraServiceConfig = field(default_factory=CameraServiceConfig)
    face_cfg: FaceStateConfig = field(default_factory=FaceStateConfig)
    #: 對話裡拍一張（`photo.PhotoTaker`）；None＝沒加 `--photo`
    photo: PhotoTaker | None = None
    #: 送「可以拍照」給 duckd（`photo.ReadySender`）
    send_photo_ready: Callable[[dict], None] = lambda msg: None
    #: 設定頁的鏡頭設定（`camera_settings`）；None＝不看設定，有 `photo` 就是開著（量測工具）
    settings: CameraSettings | None = None
    status_file: StatusFile | None = None
    #: 校正檔：ok｜missing｜invalid
    calibration: str = "missing"

    def __post_init__(self) -> None:
        self.counters = _Counters()
        self.tracker = FaceStateTracker(self.face_cfg)
        self.source = None
        self.detector = None
        self.decision = Decision("off")
        self._status: dict | None = None
        self._privacy = PRIVACY_CLOSED
        self._logged_problem = ""
        self._present = True
        self._values = CameraValues()
        self._why: str | None = None  # 看臉的鏡頭開不起來的原因
        self._next_status = self._next_privacy = self._next_open = self._next_detect = self._next_send = self._next_ready = 0.0
        self._sent_key: tuple | None = None
        self.front.status_fn = lambda: self._status

    # ---- 看臉的鏡頭 ----

    def _close_face(self) -> None:
        if self.source is not None:
            try:
                self.source.close()
            except Exception:  # noqa: BLE001 關的時候出錯也要算關了
                pass
            self.source = None
            self.counters.face_closes += 1
        self.tracker.reset(None)

    def _fail(self, now: float, exc: Exception) -> None:
        from .uvc import CameraBlocked, CameraBusy

        self._close_face()
        self._why = exc.kind if isinstance(exc, CameraBlocked) else "busy" if isinstance(exc, CameraBusy) else "no_camera"
        self.counters.last_error = str(exc)[:120]
        self._next_open = now + (self.cfg.retry_ring_s if self._why == "ring_not_shown" else self.cfg.retry_open_s)

    def _try_open_face(self, now: float) -> None:
        from .face_detect import ModelMissing
        from .uvc import CameraError

        if now < self._next_open:
            return
        try:
            if self.detector is None:  # 沒有模型就不必開鏡頭
                self.detector = self.make_detector()
            self.source = self.open_face()
            self.counters.face_opens += 1
            self._why = None
            self.tracker.reset(self.clock())
            self._next_detect = 0.0
        except ModelMissing as exc:
            self._why, self.counters.last_error = "no_model", str(exc)[:120]
            self._next_open = now + self.cfg.retry_open_s
        except CameraError as exc:
            self.counters.face_open_failures += 1
            self._fail(now, exc)

    def _face_step(self, now: float) -> None:
        from .uvc import CameraError

        if self.source is None:
            self._try_open_face(now)
        if self.source is None:
            return
        try:
            if now < self._next_detect:
                self.source.grab()  # 每一張都抓，才不會拿到緩衝裡的舊畫面
                return
            if not self.source.ring_confirmed:  # 還沒有看得見的提示：不看
                self.source.grab()
                self.tracker.reset(self.clock())
                return
            frame = self.source.read()
        except CameraError as exc:
            self._fail(now, exc)
            return
        self._next_detect = now + 1.0 / self.cfg.detect_hz
        if frame is None:
            return
        try:
            found = self.detector.detect(frame.left)
        except Exception as exc:  # noqa: BLE001 偵測出錯：不送結果，太久沒有結果就會變 stale
            self.counters.detect_errors += 1
            self.counters.last_error = f"{type(exc).__name__}: {exc}"[:120]
            return
        self.counters.detections += 1
        faces = [to_bearing(d, self.source.model) for d in found]
        self.tracker.update(frame.t_capture, [(f.yaw, f.pitch, f.width_px) for f in faces],
                            head_pose_from_status(self._status), bool(frame.mock))

    def face_state(self) -> FaceState:
        if self.decision.mode != "face":
            return unknown(self.decision.face_why)
        if self.source is None:
            return unknown(self._why or "starting")
        return self.tracker.state(self.clock())

    @property
    def _photo_on(self) -> bool:
        return self.photo is not None and (self.settings is None or self._values.photo)

    def _apply_settings(self) -> None:
        """每秒一次，跟在隱私設定後面。關掉拍照時馬上關鏡頭；還沒回的請求照實說不准。"""
        try:
            self._values = v = self.settings.read()
        except Exception as exc:  # noqa: BLE001 設定出錯不能弄停鏡頭服務（前方障礙也在裡面）；拍照當成關
            self._values = v = CameraValues(problems=(f"讀不到鏡頭設定，拍照已當成關：{type(exc).__name__}: {exc}"[:160],))
        if self.photo is not None:
            self.photo.idle_s, self.photo.open_max_s = v.photo_idle_s, v.photo_open_max_s
            if not v.photo:
                self.photo.refuse("privacy")

    def _report_settings(self) -> None:
        allowed = self._privacy.camera and not self._privacy.problem
        why = "鏡頭總開關關著，或讀不到隱私設定" if not allowed else "現在是完全隱私模式" if self._privacy.mode == "full" else None if self._present else "沒有接鏡頭"
        try:
            self.settings.report(self._values, allowed, why, self._privacy.problem)
        except Exception as exc:  # noqa: BLE001 回報失敗不影響鏡頭
            self.counters.last_error = f"{type(exc).__name__}: {exc}"[:120]

    def _doing(self) -> str:
        """開著的鏡頭現在給誰用。"""
        if self._photo_open:
            return "photo"
        if self.source is not None:
            return "face"
        if not self.front.camera_open:
            return "none"
        look = self.tags.look if self.tags is not None else None
        return "front" if look is None else "tags" if look.door is None else "door"

    def _why_closed(self) -> str | None:
        """鏡頭關著的原因；`idle`＝現在沒有事要用鏡頭。"""
        d = self.decision
        if d.mode == "off" and d.face_why in ("privacy", "busy"):
            return d.face_why
        if not self._present:
            return "no_camera"
        if d.mode == "off":
            return d.face_why or "idle"
        if d.mode == "front":
            return self._closed_reason()
        return (self._why if d.mode == "face" else None) or "starting"

    def _write_status(self) -> None:
        camera = self.camera_state()
        features = {"photo": bool(self._values.from_args) and self._photo_on, "face": self.open_face is not None,
                    "tags": self.tags is not None and self.tags.requests.allow_tags, "door_view": self.tags is not None and self.tags.requests.allow_door}
        self.status_file.write(camera=camera, doing=self._doing(), why=None if camera == "on" else self._why_closed(),
                               calibration=self.calibration, args_in_use=[k for k, on in features.items() if on])

    @property
    def _photo_open(self) -> bool:
        return self.photo is not None and self.photo.source is not None

    def photo_ready(self) -> dict:
        """現在開口要求拍照的話拍不拍得了。導航任務由 duckd 自己知道，這裡不報；眼睛與青色環要開了鏡頭才查得到。"""
        why = self.decision.face_why if self.decision.mode == "off" and self.decision.face_why in ("privacy", "busy") else None if self._present else "no_camera"
        return {"cmd": "photo-ready", "ready": why is None, "mock": False, **({"reason": why} if why else {})}

    def camera_state(self) -> str:
        """鏡頭現在的狀態（`face_state.CAMERA`）。"""
        from .uvc import CameraBlocked, CameraBusy

        if self.source is not None or self.front.camera_open or self._photo_open:
            return "on"
        if self.decision.mode == "front":
            failure = self.front.open_failure
            if isinstance(failure, CameraBusy):
                return "busy"
            if failure is not None and not isinstance(failure, CameraBlocked):
                return "missing"
        elif self.decision.face_why == "busy" or self._why == "busy":
            return "busy"
        elif self._why == "no_camera":
            return "missing"
        return "off" if self._present else "missing"

    # ---- 一個週期 ----

    def step(self) -> None:
        now = self.clock()
        if now >= self._next_privacy:
            self._next_privacy = now + self.cfg.privacy_every_s
            self._privacy = self.privacy_fn()
            if self._privacy.problem != self._logged_problem:
                self._logged_problem = self._privacy.problem
                self.log(f"讀不到隱私設定，不開鏡頭：{self._logged_problem}" if self._logged_problem else "隱私設定讀得到了")
            self._present = self.present_fn()
            if self.settings is not None:
                self._apply_settings()
                self._report_settings()
        if now >= self._next_status or self.decision.mode == "front":
            self._next_status = now + self.cfg.status_every_s
            self._status = self.status_fn()
        looking = self.tags is not None and self.tags.update(self._status)
        mission = self.front.mission_active(self._status, now) or looking
        self.decision = decide(self._privacy, self.borrowed_fn(), mission, self.open_face is not None, self._status, self.cfg.face_while_resting,
                               self._photo_on and self.photo.update(self._status))

        if self.decision.mode != "face":
            self._close_face()  # 一定要在前方障礙偵測開鏡頭之前
            if self._why != "ring_not_shown":
                self._next_open, self._why = 0.0, None
        if self._photo_on and now >= self._next_ready:
            self._next_ready = now + READY_EVERY_S
            self.send_photo_ready(self.photo_ready())
        if self.photo is not None and self.decision.mode != "photo":  # 也要在前方障礙偵測與看臉之前
            self.photo.refuse(self.decision.face_why if self.decision.face_why in ("privacy", "busy", "mission") else "internal")
        self.front.step(self.decision.front_blocked, hold=looking)
        if self.tags is not None:  # 沒有有效的請求時它自己不做事；太遠的門不開鏡頭，但要回覆
            self.tags.step(self.front.frame, self._closed_reason(), getattr(self.front.source, "ring_confirmed", False))
        if self.decision.mode == "photo":
            self.photo.step()
        if self.decision.mode == "face":
            self._face_step(now)
        if self.open_face is not None:
            self._send(self.clock())
        if self.status_file is not None:
            self._write_status()

    def _closed_reason(self) -> str | None:
        """找標籤時鏡頭沒開的原因；開著是 None。"""
        if self.front.camera_open:
            return None
        if self.decision.front_blocked is not None:
            return "privacy" if self.decision.front_blocked == "privacy" else "camera_off"
        return "no_calibration" if self.front.detector is None else self.front.off_reason()

    def _send(self, now: float) -> None:
        s, camera = self.face_state(), self.camera_state()
        key = (*s.key(), camera)
        if key == self._sent_key and now < self._next_send:
            return
        self._sent_key, self._next_send = key, now + self.cfg.send_every_s
        self.send_face(face_state_message(s, int(round(now * 1000)), camera))
        self.counters.sent += 1

    def close(self) -> None:
        self._close_face()
        if self.photo is not None:
            self.photo.close()
        self.front.close()

    def period_s(self) -> float:
        """這個週期最少多久。看臉時由抓圖（20 fps）決定步調，這裡只防止空轉。"""
        if self.source is not None or self._photo_open:
            return 0.01
        return 1.0 / (self.front.cfg.rate_hz if self.front.camera_open else self.front.cfg.waiting_rate_hz)

    def run(self, should_stop: Callable[[], bool], sleep: Callable[[float], None] = time.sleep) -> None:
        try:
            while not should_stop():
                t0 = self.clock()
                self.step()
                sleep(max(0.0, self.period_s() - (self.clock() - t0)))
        finally:
            self.close()


def build_service(calib, calib_error: str | None, *, send_front: Callable[[dict], None], send_face: Callable[[dict], None],
                  settings_dir: Path | None = None, face: bool = False, tags: bool = False, door: bool = False, photo: bool = False, face_while_resting: bool = False, rate_hz: float = ServiceConfig.rate_hz,
                  lock: Callable[[], object] | None = None, borrowed_fn: Callable[[], bool] | None = None,
                  wrap_detector: Callable[[object], object] | None = None, settings: CameraSettings | None = None,
                  status_file: StatusFile | None = None, calibration: str = "missing") -> CameraService:
    """接上真的鏡頭與 duckd（這裡還不會開鏡頭）。`lock`、`borrowed_fn`、`wrap_detector` 給限時量測工具用（`face_measure`）；
    `settings` 只有常駐服務給：有給的話拍照開不開每秒看設定，`photo` 只是沒寫時的值。"""
    import cv2

    from .camera_lock import ServiceLock, borrow_requested
    from .eyes_gate import query_duckd
    from .face_detect import DownscaledDetector, YuNetDetector, detect_size
    from .uvc import DEFAULT_MODE, DETECT_WIDTH, StereoMode, UvcStereoSource, find_camera

    front_mode = StereoMode(2 * calib.eye_size[0], calib.eye_size[1]) if calib is not None else DEFAULT_MODE
    all_threads = cv2.getNumThreads()

    def open_front():
        cv2.setNumThreads(all_threads)
        return UvcStereoSource(mode=front_mode, lock=(lock or ServiceLock)())

    def open_face():
        cv2.setNumThreads(1)  # 2026-11-29 量的 CPU 是單執行緒的數字
        return UvcStereoSource(mode=DEFAULT_MODE, lock=(lock or ServiceLock)())

    def make_detector():
        eye = DEFAULT_MODE.eye_size
        det = DownscaledDetector(YuNetDetector(detect_size(eye, DETECT_WIDTH)), eye)
        return det if wrap_detector is None else wrap_detector(det)

    front = FrontObstacleService(calib, query_duckd, open_front, send_front, calib_error=calib_error, config=ServiceConfig(rate_hz=rate_hz))
    finder = None
    if tags or door:
        from .door_view import DoorViewer
        from .tag_detect import TagDetector

        usable = front.detector is not None and front.calib_error is None
        finder = TagFinder(TagLookRequests(udp_receiver(), tags=tags, door=door),
                           TagDetector(calib, maps=front.detector.maps) if usable and tags else None,
                           udp_sender(DEFAULT_HOST, OBS_PORT), bool(calib is not None and calib.mock),
                           door_viewer=DoorViewer(calib, maps=front.detector.maps) if usable and door else None)
    return CameraService(front, query_duckd, lambda: read_privacy(settings_dir), borrowed_fn or borrow_requested, send_face,
                         open_face if face else None, make_detector, lambda: find_camera() is not None, finder,
                         cfg=CameraServiceConfig(face_while_resting=face_while_resting),
                         photo=PhotoTaker(open_face, deliver_to_duckd) if photo or settings is not None else None, send_photo_ready=ReadySender(),
                         settings=settings, status_file=status_file, calibration=calibration)


def calibration_state(path: Path, calib, error: str | None) -> str:
    if calib is None or error:
        return "invalid" if path.exists() else "missing"
    return "invalid" if calib.mock else "ok"  # 模擬用的校正檔不能當成真的


def open_settings(directory: Path | None, photo_arg: bool, log: Callable[[str], None]) -> CameraSettings | None:
    """設定套件不能用時回 None：照啟動參數跑（隱私設定那時也讀不到，鏡頭本來就不會開）。"""
    add_settings_path()
    try:
        return CameraSettings(directory, photo_arg)
    except Exception as exc:  # noqa: BLE001
        log(f"讀不到鏡頭設定，照啟動參數跑：{type(exc).__name__}: {exc}"[:200])
        return None


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - 要真的鏡頭與 duckd
    p = argparse.ArgumentParser(description="鏡頭服務：前方障礙（ADR-0029）與看到臉的狀態（ADR-0036 1b，預設關）")
    p.add_argument("--calib", type=Path, required=True, help="雙目校正參數 JSON（front_calibrate 產生）；沒有這個檔時不跑前方障礙")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help="前方障礙送到哪個 UDP 埠")
    p.add_argument("--rate", type=float, default=ServiceConfig.rate_hz)
    p.add_argument("--settings-dir", type=Path, default=None, help="鴨子設定的資料夾（預設 ~/duck/settings）")
    p.add_argument("--face", action="store_true", help="待機時看有沒有臉（預設關；使用者同意之前不要開）")
    p.add_argument("--tags", action="store_true", help="導航停車抬頭時找牆上的標籤（ADR-0037；預設關，實機量測之前不要開）")
    p.add_argument("--door-view", action="store_true", help="停在門口抬頭看是不是箱子（給 ADR-0035 的導航用；預設關，實機量測之前不要開）")
    p.add_argument("--photo", action="store_true", help="對話裡叫鴨子看東西時拍一張（ADR-0039；預設關）。設定頁有寫 camera.photo 時以設定為準")
    p.add_argument("--face-while-resting", action="store_true", help="休息時段也看（預設關）")
    args = p.parse_args(argv)

    calib, err = load_calib(args.calib)
    svc = build_service(calib, err, send_front=udp_sender(DEFAULT_HOST, args.port), send_face=udp_sender(DEFAULT_HOST, DUCKD_PORT),
                        settings_dir=args.settings_dir, face=args.face, tags=args.tags, door=args.door_view, photo=args.photo, face_while_resting=args.face_while_resting, rate_hz=args.rate,
                        settings=open_settings(args.settings_dir, args.photo, lambda text: print(text, file=sys.stderr)),
                        status_file=StatusFile(StatusFile.default_path()), calibration=calibration_state(args.calib, calib, err))
    if calib is not None and svc.front.calib_error:  # 讀得到但內容不一致
        svc.calibration = "invalid"
    stop: list[int] = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))  # 正常收尾：關鏡頭、告訴 duckd 關了
    print(json.dumps({"service": "camera", "front_port": args.port, "calib": str(args.calib), "calib_error": err, "face": args.face, "tags": args.tags, "door_view": args.door_view, "photo": args.photo},
                     ensure_ascii=False), file=sys.stderr)
    try:
        svc.run(lambda: bool(stop))
    except KeyboardInterrupt:
        pass
    print(json.dumps({"front": svc.front.counters.__dict__, "face": svc.counters.__dict__,
                      "looks": svc.tags.counters.__dict__ if svc.tags is not None else None,
                      "photo": svc.photo.counters.__dict__ if svc.photo is not None else None}, ensure_ascii=False), file=sys.stderr)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
