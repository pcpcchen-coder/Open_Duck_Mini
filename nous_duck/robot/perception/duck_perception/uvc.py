"""真的鏡頭：USB（UVC）雙目，左右兩眼併排在同一張影像裡。

鴨子的鏡頭 2026-11-29 換成 Waveshare AR0144 Stereo USB Camera (A)：USB `26e0:ccb1`「CCB Camera」（uvcvideo，480M）。
感光元件型號從 USB 看不出來，是照使用者說的；內參只是 AR0144 的名目值（`calibrated=False`），水平視角 65° 也沒量過。
之前那台「微控」400 萬像素（`1bcf:2d4f`）2026-11-29 量的數字只適用於它，換給 Nous 了。

- 用 OpenCV 的 V4L2 後端開 `/dev/videoN`，要求格式、解析度、幀率，**開完回讀確認**；拿到的不是要的就照實報錯，不默默改用別的模式。
- 每一張併排影像切成左右兩半，原始畫面的左半就是 `Frame.left`（鴨子自己的左眼），**不翻**。2026-12-25 實機用標籤圖樣、頭的轉向和
  兩眼視差確認（`docs/validation/dock-tag-onsite-2026-12-25.md`），更正 11-29「整張左右鏡像」的結論。
  再確認一次：`tools/dock_tag_scan_run.py facing`（要看得到充電座標籤）。
- 讀不到：連續 `max_failures` 次就丟 `CameraLost`（例如 USB 掉線），**不回傳舊畫面**。
- 影像只在記憶體裡（`Frame.left`／`Frame.right`），這個模組沒有寫檔、編碼或傳送影像的功能。

眼睛沒在顯示就不開（ADR-0013 §2.3）：開鏡頭前與串流中每 0.25 秒問一次 duckd 眼睛的心跳（`eyes_gate`）；
不合格就不開、已開就關，丟 `CameraBlocked` 並照實說原因。**沒有旁路。**
開了之後青色環要真的畫出來（3 秒內），之後不是青色超過 1 秒就關（`eyes_gate`）。
檢查跟著取畫面走；開著鏡頭卻暫時不取畫面時（等人按 Enter、算參數）要用 `kept_alive` 包起來。

鏡頭狀態：開著時每秒送一次給 duckd（UDP `127.0.0.1:8793`，`{"v":1,"kind":"status","source":"face","ok":…,"mock":false,"detail":…}`），
`detail` 開頭是 `streaming`（`ok:true`，只有這個是開著）、`off`、`blocked: <原因>`、`lost: <原因>`。眼睛外環照這個顯示；
duckd（F 線 PR #85）：`ok:true` 且 `mock:false` 才算開著，3 秒內沒再收到就當沒開，收到 `ok:false` 立刻熄。
狀態不管呼叫端有沒有要送方位都會送。

隱私：已知限制（面板沒有回讀、硬體指示燈沒裝，見 `eyes_gate`）解決之前，鏡頭只在使用者知情的測試時開
（`duck_perception.live`、`duck_perception.camera_check`）；`camera_service` 寫好了但沒有部署。
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from .camera import AR0144_BASELINE_M, CameraModel, Frame, StereoRig
from .camera_lock import BorrowLock
from .eyes_gate import CHECK_EVERY_S, EYES_DOWN, RING_CYAN, RING_GRACE_S, RING_LOST_S, RING_NOT_SHOWN

#: 開著時多久送一次「開著」給 duckd（秒）。
ANNOUNCE_EVERY_S = 1.0

VENDOR_ID = "26e0"
PRODUCT_ID = "ccb1"
SYSFS_V4L = Path("/sys/class/video4linux")

#: 名目水平視角（度）。AR0144 模組的規格；這支鏡頭的實際值**沒量過**。
NOMINAL_HFOV_DEG = 65.0
#: 每一眼的原生畫面是 1280×720（併排模式最大 2560×720 時每眼的大小）。
NATIVE_EYE = (1280, 720)
#: 鏡頭送出的影像**沒有**左右鏡像，左半就是左眼（2026-12-25 實機，`docs/validation/dock-tag-onsite-2026-12-25.md`）。
#: 11-29 靠人分左右的兩個檢查得到相反的結論，當時設成 True 是錯的：標籤認不出來，方位的左右也反了。
MEASURED_MIRRORED = False
#: 2026-11-29 量到：1280×360 的每一眼是原生 1280×720 **整張縮小**（寬高比相同，視角不變）；
#: 1280×480、1600×600 則是裁中間 4:3 再縮小（`crop`）。
MEASURED_FIT = "squash"


class CameraError(RuntimeError):
    """開不起來、模式不對、已經關掉。"""


class CameraLost(CameraError):
    """開著之後讀不到畫面（例如 USB 掉線）。"""


class CameraBusy(CameraError):
    """別的程式正在用鏡頭（`camera_lock`）。"""


class CameraBlocked(CameraError):
    """眼睛沒在顯示（`eyes_down`）或青色環沒畫出來（`ring_not_shown`），不准開或被關掉。"""

    def __init__(self, message: str, kind: str = EYES_DOWN) -> None:
        super().__init__(message)
        self.kind = kind


def _udp_announce() -> Callable[[bool, str], None]:
    from .link import UdpTargetSender

    sender = UdpTargetSender()
    return lambda ok, detail: sender.send_status("face", ok, False, detail)


@dataclass(frozen=True)
class StereoMode:
    """併排影像的模式：`width` 是兩眼合起來的寬度。"""

    width: int
    height: int
    fourcc: str = "YUYV"
    fps: int = 20

    @property
    def eye_size(self) -> tuple[int, int]:
        return self.width // 2, self.height


#: 預設：不壓縮、Pi 4 不必解 JPEG；每眼 640×360（完整 16:9 視角）、20 fps。2026-11-29 實機量到 19.9 fps。
#: 這支鏡頭最小的併排模式就是 1280×360（640×240 沒有，要了會給 640×352 單張）。
DEFAULT_MODE = StereoMode(1280, 360, "YUYV", 20)
DEFAULT_MODE_TEXT = f"{DEFAULT_MODE.width}x{DEFAULT_MODE.height}:{DEFAULT_MODE.fourcc}:{DEFAULT_MODE.fps}"
#: 偵測前把左眼縮到這個寬度（`live --detect-width`）。
DETECT_WIDTH = 320


@dataclass(frozen=True)
class UvcDevice:
    node: Path
    name: str


def find_camera(sysfs: Path = SYSFS_V4L, vendor: str = VENDOR_ID, product: str = PRODUCT_ID) -> UvcDevice | None:
    """找鏡頭的擷取節點（同一支鏡頭的 metadata 節點 `index` 不是 0，跳過）。沒接就回 None。"""
    try:
        entries = sorted(sysfs.glob("video*"), key=lambda p: int(p.name[5:]) if p.name[5:].isdigit() else 1 << 30)
    except OSError:
        return None
    for p in entries:
        try:
            if (p / "index").read_text().strip() != "0":
                continue
            usb = (p / "device").resolve().parent
            if (usb / "idVendor").read_text().strip() != vendor or (usb / "idProduct").read_text().strip() != product:
                continue
            return UvcDevice(Path("/dev") / p.name, (p / "name").read_text().strip())
        except (OSError, ValueError):
            continue
    return None


def eye_model(eye_size: tuple[int, int], fit: str = "squash", hfov_deg: float = NOMINAL_HFOV_DEG) -> CameraModel:
    """每一眼的名目內參（未校準）。

    `fit` 是「小解析度的畫面怎麼從原生 1280×720 來的」：`squash`＝整張縮小（寬高比例不同時 fx≠fy）、
    `crop`＝先裁中間成同樣寬高比再縮小。哪一個對要在實機上量（`python -m duck_perception.camera_check aspect`）。
    """
    nw, nh = NATIVE_EYE
    native = CameraModel.from_hfov(nw, nh, hfov_deg)
    w, h = eye_size
    if fit == "squash" or w * nh == h * nw:
        return native.scaled(w, h)
    if fit == "crop":
        cw = nh * w / h  # 從 1280 寬裁成和小畫面相同的寬高比
        cropped = CameraModel(native.fx, native.fy, native.cx - (nw - cw) / 2, native.cy, int(round(cw)), nh)
        return cropped.scaled(w, h)
    raise ValueError("fit 只能是 squash 或 crop")


def fourcc_code(text: str) -> int:
    a, b, c, d = (ord(ch) for ch in text)
    return a | (b << 8) | (c << 16) | (d << 24)


def _fourcc_str(code: float) -> str:
    c = int(code)
    return "".join(chr((c >> (8 * i)) & 0xFF) for i in range(4))


def open_cv_capture(node: Path, mode: StereoMode):  # pragma: no cover - 需要真的鏡頭
    import cv2

    cap = cv2.VideoCapture(str(node), cv2.CAP_V4L2)
    if not cap.isOpened():
        raise CameraError(f"開不了 {node}（被別的程式占用、沒有 video 群組權限，或鏡頭沒接好）")
    cap.set(cv2.CAP_PROP_FOURCC, fourcc_code(mode.fourcc))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, mode.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, mode.height)
    cap.set(cv2.CAP_PROP_FPS, mode.fps)
    # 不能設 1：2026-11-29 實機量到設 1 時每個模式都只拿到標示幀率的一半（20→10、30→15、60→30），設 2 或不設就正常。
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 2)
    return cap


class UvcStereoSource:
    """`FrameSource`：真的 UVC 雙目鏡頭。`open_capture` 可換成假的（測試用）。"""

    mock = False

    def __init__(
        self,
        device: UvcDevice | Path | str | None = None,
        mode: StereoMode = DEFAULT_MODE,
        *,
        mirror: bool = MEASURED_MIRRORED,
        swap_eyes: bool = False,
        rotate_180: bool = False,
        fit: str = MEASURED_FIT,
        hfov_deg: float = NOMINAL_HFOV_DEG,
        max_failures: int = 10,
        open_capture: Callable | None = None,
        clock: Callable[[], float] = time.monotonic,
        eyes_gate=None,
        announce: Callable[[bool, str], None] | None = None,
        lock=None,
    ) -> None:
        """`eyes_gate`（有 `check() -> GateResult`）與 `announce(ok, detail)` 只給測試換成假的；預設是問 duckd、送 UDP。
        `lock`：同時只有一個程式開鏡頭（`camera_lock`）。預設照手動工具的方式向常駐服務借；常駐服務自己傳 `ServiceLock`。"""
        from .eyes_gate import DuckdEyesGate

        self._gate = DuckdEyesGate() if eyes_gate is None else eyes_gate
        self._announce = _udp_announce() if announce is None else announce
        self._closed = True  # 開成功之前算關著
        if device is None:
            device = find_camera()
            if device is None:
                raise CameraError(f"找不到鏡頭（USB {VENDOR_ID}:{PRODUCT_ID} 沒有接上）")
        self.node = device.node if isinstance(device, UvcDevice) else Path(device)
        self.mode = mode
        self.mirror, self.swap_eyes, self.rotate_180 = mirror, swap_eyes, rotate_180
        self.max_failures = max_failures
        self.clock = clock
        self.model = eye_model(mode.eye_size, fit, hfov_deg)
        self.rig = StereoRig(left=self.model, right=self.model, baseline_m=AR0144_BASELINE_M, rectified=False, calibrated=False)
        g = self._gate.check()
        if not g.ok:
            self._say(False, f"blocked: {g.reason}")
            raise CameraBlocked(f"眼睛沒在顯示，不開鏡頭：{g.reason}", g.kind)
        self.last_gate = g
        self._lock = BorrowLock() if lock is None else lock
        try:
            got = self._lock.acquire()
        except OSError as exc:
            raise CameraError(f"鏡頭的鎖檔不能用：{exc}") from exc
        if not got:
            raise CameraBusy("別的程式正在用鏡頭")
        try:
            self._cap = (open_capture or open_cv_capture)(self.node, mode)
            self._seq = 0
            self._failures = 0
            self._closed = False
            self.actual = self._check_mode()
        except BaseException:
            self._lock.release()
            raise
        #: 開了之後有沒有看到眼睛畫出青色環
        self.ring_confirmed = False
        self._ring_deadline = self.clock() + RING_GRACE_S
        self._next_check = self.clock() + CHECK_EVERY_S
        self._next_announce = self.clock() + ANNOUNCE_EVERY_S
        self._say(True, "streaming")

    def _say(self, ok: bool, detail: str) -> None:
        try:
            self._announce(ok, detail[:80])
        except Exception:  # noqa: BLE001 送不出去不能讓鏡頭狀態判斷出錯
            pass

    def _shutdown(self, detail: str) -> None:
        if not self._closed:
            self._closed = True
            try:
                self._cap.release()
            except Exception:  # noqa: BLE001 關的時候出錯也要算關了
                pass
            self._lock.release()
            self._say(False, detail)

    def keep_alive(self) -> None:
        """不取畫面，只做該做的檢查與回報（`kept_alive` 用）。"""
        if self._closed:
            raise CameraError("鏡頭已經關掉")
        self._periodic()

    def _periodic(self) -> None:
        """每 `CHECK_EVERY_S` 再查一次眼睛的心跳；每 `ANNOUNCE_EVERY_S` 重送「開著」。"""
        now = self.clock()
        if now < self._next_check:
            return
        self._next_check = now + CHECK_EVERY_S
        g = self._gate.check()
        self.last_gate = g
        if not g.ok:
            self._shutdown(f"blocked: {g.reason}")
            raise CameraBlocked(f"眼睛沒在顯示，關掉鏡頭：{g.reason}", g.kind)
        if g.ring in RING_CYAN:
            self.ring_confirmed = True
            self._ring_deadline = now + RING_LOST_S
        elif now >= self._ring_deadline:
            self._shutdown(f"blocked: ring is {g.ring}")
            raise CameraBlocked(f"眼睛沒畫出鏡頭開著的青色環（現在是 {g.ring}），關掉鏡頭", RING_NOT_SHOWN)
        if now >= self._next_announce:
            self._next_announce = now + ANNOUNCE_EVERY_S
            self._say(True, "streaming")

    def _check_mode(self) -> dict:
        import cv2

        w = int(self._cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(self._cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fourcc = _fourcc_str(self._cap.get(cv2.CAP_PROP_FOURCC))
        fps = float(self._cap.get(cv2.CAP_PROP_FPS))
        if (w, h) != (self.mode.width, self.mode.height) or fourcc != self.mode.fourcc:
            self.close()
            raise CameraError(f"鏡頭給的是 {fourcc} {w}×{h}，不是要的 {self.mode.fourcc} {self.mode.width}×{self.mode.height}")
        return {"width": w, "height": h, "fourcc": fourcc, "fps": fps}

    def _split(self, img: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        if img.ndim != 3 or img.shape[2] != 3 or img.shape[1] != self.mode.width or img.shape[0] != self.mode.height:
            raise CameraLost(f"畫面大小不對：{img.shape}")
        if self.mirror:
            img = img[:, ::-1]  # 整張左右翻：兩半對調、每一眼也左右相反（這支鏡頭不需要）
        if self.rotate_180:
            img = img[::-1, ::-1]
        half = self.mode.width // 2
        a, b = img[:, :half], img[:, half:]
        # 套用 rotate_180 之後左半當左眼；不對時用 swap_eyes 換。該用什麼設定由 `tools/dock_tag_scan_run.py facing` 量，不在這裡推
        if self.swap_eyes:
            a, b = b, a
        return np.ascontiguousarray(a), np.ascontiguousarray(b)

    def _fail(self, why: str) -> None:
        self._failures += 1
        if self._failures >= self.max_failures or not self.node.exists():
            self._shutdown(f"lost: no frames ({why})")
            raise CameraLost(f"連續 {self._failures} 次讀不到畫面（{why}）；{self.node} {'還在' if self.node.exists() else '不見了'}")

    def grab(self) -> bool:
        """只抓、不轉換（不做偵測的那幾張用，省 CPU）。抓不到照 `read` 的規則計數。"""
        if self._closed:
            raise CameraError("鏡頭已經關掉")
        self._periodic()
        if self._cap.grab():
            self._failures = 0
            return True
        self._fail("grab")
        return False

    def retrieve(self) -> Frame | None:
        """把最近一次 `grab` 的畫面轉成 `Frame`。"""
        if self._closed:
            raise CameraError("鏡頭已經關掉")
        t = self.clock()
        ok, img = self._cap.retrieve()
        if not ok or img is None:
            self._fail("retrieve")
            return None
        self._failures = 0
        left, right = self._split(img)
        self._seq += 1
        return Frame(seq=self._seq, t_capture=t, left=left, right=right, mock=False)

    def read(self) -> Frame | None:
        """抓下一張並轉換；暫時讀不到回 None，連續讀不到丟 `CameraLost`。"""
        if not self.grab():
            return None
        return self.retrieve()

    def close(self) -> None:
        self._shutdown("off")


@contextmanager
def kept_alive(source, every_s: float = 0.1):
    """鏡頭開著、但這段時間不取畫面（等人按 Enter、算參數）：在背景照樣查眼睛、回報「開著」。

    裡面不能同時用 `source`。不合格時鏡頭當場關掉，離開這一段才丟例外。沒有 `keep_alive` 的來源（合成畫面）什麼都不做。
    """
    if not hasattr(source, "keep_alive"):
        yield
        return
    stop, failed = threading.Event(), []

    def loop() -> None:
        try:
            while not stop.is_set():
                source.keep_alive()
                stop.wait(every_s)
        except Exception as exc:  # noqa: BLE001 帶回主執行緒再丟
            failed.append(exc)

    t = threading.Thread(target=loop, name="camera-keep-alive", daemon=True)
    t.start()
    try:
        yield
    finally:
        stop.set()
        t.join()
    if failed:
        raise failed[0]
