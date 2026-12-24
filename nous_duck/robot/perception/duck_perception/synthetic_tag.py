"""**mock** 合成畫面：牆上貼著 tag36h11 標籤，從抬起的頭看過去（ADR-0037）。

把標籤圖案（含白邊）照針孔投影貼到有花紋的牆面背景上，可以加模糊、雜訊、亮度與遮擋。4 倍超取樣再縮小，邊緣才像真的。

**不是真的鏡頭畫面**，比真實容易：沒有畸變與反光、光線均勻、紙是平的，內參和頭角度與偵測程式用的完全一樣（除非測試故意加誤差）。
這裡的辨識距離與誤差**不能**當成實機的數字。影像只在記憶體裡。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from .front_calib import FrontStereoCalib
from .tag_detect import HeadAngles, camera_at_head

_SS = 4


@dataclass(frozen=True)
class WallTag:
    """機身座標裡的標籤。`yaw`：標籤面朝的方向（rad）；`spin_deg`：在牆面上轉幾度（180＝貼倒）。"""

    id: int
    x: float
    y: float
    z: float = 0.90
    yaw: float = math.pi
    size_m: float = 0.15
    spin_deg: float = 0.0
    #: 從右邊蓋住幾成（0～1）
    covered: float = 0.0


@dataclass
class TagScene:
    tags: list[WallTag] = field(default_factory=list)
    blur_px: float = 0.6  # 高斯模糊（失焦），640×360 的像素
    motion_px: int = 0  # 水平動態模糊
    noise_sigma: float = 2.0
    brightness: float = 1.0
    seed: int = 0


def tag_corners_base(tag: WallTag, half: float) -> np.ndarray:
    """從正面看的左上、右上、右下、左下（機身座標）。"""
    right = np.array([-math.sin(tag.yaw), math.cos(tag.yaw), 0.0])  # 面對標籤的人的右手邊
    up = np.array([0.0, 0.0, 1.0])
    a = math.radians(tag.spin_deg)
    r, u = math.cos(a) * right + math.sin(a) * up, -math.sin(a) * right + math.cos(a) * up
    c = np.array([tag.x, tag.y, tag.z])
    return np.array([c - half * r + half * u, c + half * r + half * u, c + half * r - half * u, c - half * r - half * u])


def render(calib: FrontStereoCalib, head: HeadAngles, scene: TagScene) -> np.ndarray:
    """左眼灰階影像（uint8，H×W）。標籤有一部分在鏡頭後面時不畫。"""
    w, h = calib.eye_size
    ri = calib.rectified
    rng = np.random.default_rng(scene.seed)
    coarse = rng.uniform(140, 200, (h // 20 + 2, w // 20 + 2)).astype(np.float32)
    img = cv2.resize(coarse, (w * _SS, h * _SS), interpolation=cv2.INTER_CUBIC)
    R, origin = camera_at_head(calib, head)
    dic = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11)
    for tag in scene.tags:
        px = 400  # 黑框 8 格 × 50；外面白邊 2 格
        pat = cv2.copyMakeBorder(cv2.aruco.generateImageMarker(dic, tag.id, px), 100, 100, 100, 100, cv2.BORDER_CONSTANT, value=255)
        pat = pat.astype(np.float32) * 0.85 + 15
        if tag.covered > 0:
            pat[:, 100 + round(px * (1 - tag.covered)):] = 120.0
        n = pat.shape[0]
        cam = (tag_corners_base(tag, tag.size_m / 2 * n / px) - origin) @ R
        if (cam[:, 2] < 0.05).any():
            continue
        # 像素中心在整數座標：放大後 u' = (u + 0.5)·SS − 0.5
        uv = np.stack([(ri.cx + ri.fx * cam[:, 0] / cam[:, 2] + 0.5) * _SS - 0.5, (ri.cy + ri.fy * cam[:, 1] / cam[:, 2] + 0.5) * _SS - 0.5], 1)
        H = cv2.getPerspectiveTransform(np.array([[-0.5, -0.5], [n - 0.5, -0.5], [n - 0.5, n - 0.5], [-0.5, n - 0.5]], np.float32), uv.astype(np.float32))
        size = (w * _SS, h * _SS)
        mask = cv2.warpPerspective(np.ones_like(pat), H, size, flags=cv2.INTER_LINEAR)
        img = img * (1 - mask) + cv2.warpPerspective(pat, H, size, flags=cv2.INTER_AREA) * mask
    img = cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA)
    if scene.blur_px > 0:
        img = cv2.GaussianBlur(img, (0, 0), scene.blur_px)
    if scene.motion_px > 1:
        img = cv2.blur(img, (scene.motion_px, 1))
    img = img * scene.brightness + rng.normal(0, scene.noise_sigma, img.shape)
    return np.clip(img, 0, 255).astype(np.uint8)
