"""真的鏡頭：USB（UVC）雙目，左右兩眼併排在同一張影像裡。

鴨子 2026-11-29 接上的是 USB `1bcf:2d4f`「DECXIN Camera」（uvcvideo，480M）。感光元件型號從 USB 看不出來，
**是不是 AR0144 沒有確認**；所以內參只是名目值（`calibrated=False`），水平視角也是假設。

- 用 OpenCV 的 V4L2 後端開 `/dev/videoN`，要求格式、解析度、幀率，**開完回讀確認**；拿到的不是要的就照實報錯，不默默改用別的模式。
- 每一張併排影像切成左右兩半，`Frame.left` 是鴨子自己的左眼。這支鏡頭送出的影像是左右鏡像的（2026-11-29 實機：
  遮鴨子左邊的鏡頭、人站到鴨子左邊，兩個數字檢查都指向同一件事），所以預設 `mirror=True` 整張翻回來。
  檢查工具：`python -m duck_perception.camera_check`。
- 讀不到：連續 `max_failures` 次就丟 `CameraLost`（例如 USB 掉線），**不回傳舊畫面**。
- 影像只在記憶體裡（`Frame.left`／`Frame.right`），這個模組沒有寫檔、編碼或傳送影像的功能。

眼睛沒在顯示就不開（ADR-0013 §2.3）：開鏡頭前與串流中每秒問一次 duckd 眼睛的心跳（`eyes_gate`）；
不合格就不開、已開就關，丟 `CameraBlocked` 並照實說原因。**沒有旁路。**

鏡頭狀態：開著時每秒送一次給 duckd（UDP `127.0.0.1:8793`，`{"v":1,"kind":"status","source":"face","ok":…,"mock":false,"detail":…}`），
`detail` 開頭是 `streaming`（`ok:true`，只有這個是開著）、`off`、`blocked: <原因>`、`lost: <原因>`。眼睛外環照這個顯示；
duckd（F 線 PR #85）：`ok:true` 且 `mock:false` 才算開著，3 秒內沒再收到就當沒開，收到 `ok:false` 立刻熄。
狀態不管呼叫端有沒有要送方位都會送。

隱私：已知限制（面板沒有回讀、硬體指示燈沒裝，見 `eyes_gate`）解決之前，鏡頭只在使用者知情的測試時開
（`duck_perception.live`、`duck_perception.camera_check`），不做常駐服務。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from .camera import AR0144_BASELINE_M, CameraModel, Frame, StereoRig
from .eyes_gate import CHECK_EVERY_S

VENDOR_ID = "1bcf"
PRODUCT_ID = "2d4f"
SYSFS_V4L = Path("/sys/class/video4linux")

#: 名目水平視角（度）。沿用 AR0144 模組的規格；這支鏡頭的實際值**沒量過**。
NOMINAL_HFOV_DEG = 65.0
#: 假設每一眼的原生畫面是 1280×720（併排模式最大 2560×720 時每眼的大小）。
NATIVE_EYE = (1280, 720)
#: 2026-11-29 實機量到（`docs/validation/camera-uvc-2026-11-29.md`）：這支鏡頭送出的整張併排影像是**左右鏡像**的
#: （像自拍鏡頭）。鏡像會讓左右兩半對調、每一眼也左右相反，方位的正負號就反了。預設把整張翻回來。
MEASURED_MIRRORED = True
#: 同一天量到：640×240 的每一眼是原生 1280×720 **裁中間 4:3 再縮小**（不是整張壓扁）。
MEASURED_FIT = "crop"


class CameraError(RuntimeError):
    """開不起來、模式不對、已經關掉。"""


class CameraLost(CameraError):
    """開著之後讀不到畫面（例如 USB 掉線）。"""


class CameraBlocked(CameraError):
    """眼睛沒在顯示（沒有心跳、duckd 連不到），不准開或被關掉。"""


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


#: 預設：不壓縮、Pi 4 不必解 JPEG；每眼 320×240、20 fps（2026-11-29 列出的格式）。
DEFAULT_MODE = StereoMode(640, 240, "YUYV", 20)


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

    `fit` 是「小解析度的畫面怎麼從原生 1280×720 來的」：`squash`＝整張縮小（寬高比例不同，fx≠fy）、
    `crop`＝先裁中間 4:3 再縮小。哪一個對要在實機上量（`tools/camera_check.py --aspect`）。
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
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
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
    ) -> None:
        """`eyes_gate`（有 `check() -> GateResult`）與 `announce(ok, detail)` 只給測試換成假的；預設是問 duckd、送 UDP。"""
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
            raise CameraBlocked(f"眼睛沒在顯示，不開鏡頭：{g.reason}")
        self.last_gate = g
        self._cap = (open_capture or open_cv_capture)(self.node, mode)
        self._seq = 0
        self._failures = 0
        self._closed = False
        self.actual = self._check_mode()
        self._next_check = self.clock() + CHECK_EVERY_S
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
            self._say(False, detail)

    def _periodic(self) -> None:
        """每秒：再查一次眼睛的心跳，並重送「開著」。"""
        now = self.clock()
        if now < self._next_check:
            return
        self._next_check = now + CHECK_EVERY_S
        g = self._gate.check()
        self.last_gate = g
        if not g.ok:
            self._shutdown(f"blocked: {g.reason}")
            raise CameraBlocked(f"眼睛沒在顯示，關掉鏡頭：{g.reason}")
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
            img = img[:, ::-1]  # 整張左右翻回來：兩半對調、每一眼也轉正
        if self.rotate_180:
            img = img[::-1, ::-1]
        half = self.mode.width // 2
        a, b = img[:, :half], img[:, half:]
        # 哪一半是鴨子的左眼，一律在套用 rotate_180 之後用遮鏡頭的檢查決定（swap_eyes），不在這裡推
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
