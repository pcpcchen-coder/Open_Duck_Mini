"""D2 人臉偵測：YuNet（OpenCV `FaceDetectorYN`）的薄包裝。

模型：`face_detection_yunet_2023mar.onnx`（OpenCV Zoo，MIT），與 AIOS 相同；用
`tools/fetch_models.py` 下載並核對 SHA-256，不進版控。

輸出只有位置、大小與分數：**不輸出影像、不算特徵、不做身分辨識**。
驗證層級：只在合成示意臉上做過煙霧測試；對真人的偵測率、最小像素、暗處表現都**沒有量過**。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np

DEFAULT_MODEL = Path(__file__).resolve().parents[1] / "models" / "face_detection_yunet_2023mar.onnx"


@dataclass(frozen=True)
class FaceDetection:
    """一個人臉偵測結果（像素；只有位置與大小）。"""

    u: float  # 框中心
    v: float
    width_px: float
    height_px: float
    score: float
    #: YuNet 的 5 個特徵點（右眼、左眼、鼻尖、右嘴角、左嘴角，各 (u, v)；以照片裡的人為準）。
    #: 只拿來檢查畫面是不是上下顛倒，不算臉部特徵、不做身分辨識。
    landmarks: tuple[tuple[float, float], ...] | None = None


def eyes_above_mouth(det: FaceDetection) -> bool | None:
    """兩眼的平均高度在嘴角上面＝畫面正立；沒有特徵點回 None。影像的 v 往下增加。"""
    if not det.landmarks or len(det.landmarks) < 5:
        return None
    eyes_v = (det.landmarks[0][1] + det.landmarks[1][1]) / 2
    mouth_v = (det.landmarks[3][1] + det.landmarks[4][1]) / 2
    return eyes_v < mouth_v


class ModelMissing(RuntimeError):
    """模型檔不存在：照實報錯，不退回假偵測。"""


class YuNetDetector:
    def __init__(
        self,
        input_size: tuple[int, int],
        model_path: Path | str = DEFAULT_MODEL,
        score_threshold: float = 0.6,  # 未校準：沿用 OpenCV 範例附近的值
        nms_threshold: float = 0.3,
        top_k: int = 50,
    ) -> None:
        import cv2  # 延後匯入：控制鏈的其他部分不需要 OpenCV

        path = Path(model_path)
        if not path.exists():
            raise ModelMissing(f"找不到 {path}；先執行 tools/fetch_models.py")
        self.input_size = input_size
        self._det = cv2.FaceDetectorYN.create(str(path), "", input_size, score_threshold, nms_threshold, top_k)

    def detect(self, image_bgr: np.ndarray) -> list[FaceDetection]:
        h, w = image_bgr.shape[:2]
        if (w, h) != self.input_size:
            raise ValueError(f"影像大小 {(w, h)} 與偵測器輸入 {self.input_size} 不同；先縮放影像並用 CameraModel.scaled()")
        _, faces = self._det.detect(image_bgr)
        if faces is None:
            return []
        out = []
        for r in faces:
            x, y, bw, bh = (float(v) for v in r[:4])
            marks = tuple((float(r[4 + 2 * i]), float(r[5 + 2 * i])) for i in range(5))
            out.append(FaceDetection(u=x + bw / 2, v=y + bh / 2, width_px=bw, height_px=bh, score=float(r[14]), landmarks=marks))
        return out


class DownscaledDetector:
    """先把影像縮小再偵測，結果換回原本的像素座標（方位仍用原解析度的內參算）。

    2026-11-29 實機：AR0144 每眼 640×360 直接偵測要 170 ms、一顆核心的 80%；縮成 320×180 再偵測省很多。
    縮小會讓遠處的小臉更難偵測（最小臉的像素數減半），這點**沒有量過**。
    """

    def __init__(self, inner, full_size: tuple[int, int]) -> None:
        self.inner = inner
        self.full_size = full_size
        self.small_size = tuple(inner.input_size)
        self.sx = full_size[0] / self.small_size[0]
        self.sy = full_size[1] / self.small_size[1]

    def detect(self, image_bgr: np.ndarray) -> list[FaceDetection]:
        import cv2

        h, w = image_bgr.shape[:2]
        if (w, h) != self.full_size:
            raise ValueError(f"影像大小 {(w, h)} 與 {self.full_size} 不同")
        small = image_bgr if (w, h) == self.small_size else cv2.resize(image_bgr, self.small_size, interpolation=cv2.INTER_AREA)
        sx, sy = self.sx, self.sy
        return [
            FaceDetection(
                u=d.u * sx, v=d.v * sy, width_px=d.width_px * sx, height_px=d.height_px * sy, score=d.score,
                landmarks=None if d.landmarks is None else tuple((a * sx, b * sy) for a, b in d.landmarks),
            )
            for d in self.inner.detect(small)
        ]


def detect_size(eye_size: tuple[int, int], width: int) -> tuple[int, int]:
    """偵測用的大小：寬 `width`、照原比例（不放大）。"""
    w, h = eye_size
    if width >= w:
        return w, h
    return width, int(round(h * width / w))
