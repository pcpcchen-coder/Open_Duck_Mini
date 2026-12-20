"""**mock** 合成雙目畫面：低頭看地板的場景（ADR-0029 §10 層 1）。

用光線投射畫出校正後的左右眼灰階影像：有花紋的地板、遠處一面有花紋的牆，加上幾個方盒（箱子、細柱、
2 cm 薄板、白牆……）。幾何完全已知，用來驗證偵測程式的座標換算、地面去除、門檻、`reason` 與輸出格式。

**這不是真的鏡頭畫面**，比真實情況容易很多：

- 影像本來就是校正後的（沒有畸變、兩眼同一列對齊），內參與姿勢和偵測程式用的完全一樣；
- 花紋是程式產生的雜訊（每個表面都有清楚的紋理，除非刻意設成素色），光照均勻、沒有反光、沒有陰影；
- 只加一點高斯雜訊，沒有動態模糊、沒有曝光變化。

所以這裡量到的誤差**不能**當成真的鏡頭的誤差；真的誤差要等 Pi 上的量測（ADR-0029 §10 層 2）。
影像只在記憶體裡，不寫檔。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .front_calib import CameraPose, FrontStereoCalib, RectifiedIntrinsics, cam_to_base_rotation

# 名目值（與 tools/front_stop_geometry.py 一致；未實機量）
NOMINAL_EYE_W, NOMINAL_EYE_H = 640, 360
NOMINAL_HFOV_DEG = 65.0
NOMINAL_BASELINE_M = 0.052
NOMINAL_CAM_X_M = 0.11
NOMINAL_CAM_Z_M = 0.36
NOMINAL_PITCH_DOWN_DEG = 35.0
NOMINAL_HEAD_PITCH_REF_DEG = -38.0  # A 線建議的看路姿勢 head_pitch（待實機量）


def nominal_mock_calib(
    pitch_down_deg: float = NOMINAL_PITCH_DOWN_DEG,
    eye_w: int = NOMINAL_EYE_W,
    eye_h: int = NOMINAL_EYE_H,
    cam_x_m: float = NOMINAL_CAM_X_M,
    cam_z_m: float = NOMINAL_CAM_Z_M,
    head_pitch_ref_deg: float = NOMINAL_HEAD_PITCH_REF_DEG,
) -> FrontStereoCalib:
    """名目規格的**合成**校正參數（`mock=True`）。左眼在中線左邊半個基線。"""
    import math

    f = (eye_w / 2) / math.tan(math.radians(NOMINAL_HFOV_DEG) / 2)
    return FrontStereoCalib(
        eye_size=(eye_w, eye_h),
        rectified=RectifiedIntrinsics(fx=f, fy=f, cx=eye_w / 2, cy=eye_h / 2, baseline_m=NOMINAL_BASELINE_M),
        camera_pose=CameraPose(
            x_m=cam_x_m, y_m=NOMINAL_BASELINE_M / 2, z_m=cam_z_m, pitch_down_deg=pitch_down_deg,
            roll_deg=0.0, yaw_deg=0.0, head_pitch_ref_deg=head_pitch_ref_deg,
        ),
        mock=True,
        source="synthetic nominal (not measured)",
    )


@dataclass(frozen=True)
class SceneBox:
    """機身座標裡、各邊和座標軸平行的方盒（m）。"""

    x0: float
    x1: float
    y0: float
    y1: float
    z0: float
    z1: float
    #: False＝素色（沒有花紋，雙目比對不到）。
    textured: bool = True
    #: 素色時的灰階值；有花紋時是平均亮度。
    albedo: float = 128.0
    name: str = ""


@dataclass
class FloorScene:
    """地板＋遠牆＋方盒。`brightness` 乘在整張畫面上（0.02 ≈ 全黑）。"""

    boxes: list[SceneBox] = field(default_factory=list)
    floor_textured: bool = True
    floor_albedo: float = 128.0
    back_wall_x_m: float = 3.0
    brightness: float = 1.0
    noise_sigma: float = 1.5
    seed: int = 0


def _hash01(ix: np.ndarray, iy: np.ndarray, iz: np.ndarray, seed: int) -> np.ndarray:
    """整數格點 → [0, 1) 的偽亂數（固定種子，可重現）。"""
    h = (ix.astype(np.uint64) * np.uint64(73856093)) ^ (iy.astype(np.uint64) * np.uint64(19349663)) ^ (
        iz.astype(np.uint64) * np.uint64(83492791)
    ) ^ np.uint64(seed * 2654435761 % (1 << 32))
    h ^= h >> np.uint64(13)
    h *= np.uint64(0x5BD1E995)
    h ^= h >> np.uint64(15)
    return (h & np.uint64(0xFFFF)).astype(np.float64) / 65536.0


def _value_noise(p: np.ndarray, cell: float, seed: int) -> np.ndarray:
    """3D 值雜訊（三線性內插），p 是 (N, 3) 的公尺座標。"""
    q = p / cell + 1000.0  # 平移到正數，避免負數格點
    i = np.floor(q).astype(np.int64)
    f = q - i
    s = f * f * (3 - 2 * f)  # 平滑內插
    out = np.zeros(len(p))
    for dx in (0, 1):
        for dy in (0, 1):
            for dz in (0, 1):
                w = (s[:, 0] if dx else 1 - s[:, 0]) * (s[:, 1] if dy else 1 - s[:, 1]) * (s[:, 2] if dz else 1 - s[:, 2])
                out += w * _hash01(i[:, 0] + dx, i[:, 1] + dy, i[:, 2] + dz, seed)
    return out


def _texture(p: np.ndarray, seed: int) -> np.ndarray:
    """有花紋表面的亮度：兩層雜訊（約 6 mm 與 25 mm），0～1。"""
    return 0.6 * _value_noise(p, 0.006, seed) + 0.4 * _value_noise(p, 0.025, seed + 7)


def render_eye(calib: FrontStereoCalib, pose: CameraPose, scene: FloorScene, eye: str) -> np.ndarray:
    """畫一隻眼（"left"／"right"）的校正後灰階影像（uint8，H×W）。"""
    w, h = calib.eye_size
    ri = calib.rectified
    R = cam_to_base_rotation(pose.pitch_down_deg, pose.roll_deg, pose.yaw_deg)
    origin = np.array([pose.x_m, pose.y_m, pose.z_m])
    if eye == "right":
        origin = origin + R @ np.array([ri.baseline_m, 0.0, 0.0])  # 右眼在左眼的 +X（右）方向
    elif eye != "left":
        raise ValueError(eye)
    u, v = np.meshgrid(np.arange(w, dtype=np.float64), np.arange(h, dtype=np.float64))
    d_cam = np.stack([(u - ri.cx) / ri.fx, (v - ri.cy) / ri.fy, np.ones_like(u)], axis=-1).reshape(-1, 3)
    d = d_cam @ R.T
    n = len(d)
    t_best = np.full(n, np.inf)
    kind = np.zeros(n, dtype=np.int64)  # 0 沒打到、1 地板、2 遠牆、3+i 第 i 個方盒
    with np.errstate(divide="ignore", invalid="ignore"):
        t = np.where(d[:, 2] < -1e-9, -origin[2] / d[:, 2], np.inf)
        hit = t < t_best
        t_best[hit], kind[hit] = t[hit], 1
        t = np.where(d[:, 0] > 1e-9, (scene.back_wall_x_m - origin[0]) / d[:, 0], np.inf)
        hit = t < t_best
        t_best[hit], kind[hit] = t[hit], 2
        for bi, b in enumerate(scene.boxes):
            lo = np.array([b.x0, b.y0, b.z0])
            hi = np.array([b.x1, b.y1, b.z1])
            t1 = (lo - origin) / d
            t2 = (hi - origin) / d
            tmin = np.nanmax(np.minimum(t1, t2), axis=1)
            tmax = np.nanmin(np.maximum(t1, t2), axis=1)
            ok = (tmax >= tmin) & (tmin > 1e-6)
            t = np.where(ok, tmin, np.inf)
            hit = t < t_best
            t_best[hit], kind[hit] = t[hit], 3 + bi
    img = np.zeros(n)
    hitp = origin + d * np.where(np.isfinite(t_best), t_best, 0.0)[:, None]
    textured = np.zeros(n, dtype=bool)
    albedo = np.full(n, 128.0)
    textured[kind == 1] = scene.floor_textured
    albedo[kind == 1] = scene.floor_albedo
    textured[kind == 2] = True
    for bi, b in enumerate(scene.boxes):
        m = kind == 3 + bi
        textured[m] = b.textured
        albedo[m] = b.albedo
    tx = textured & (kind > 0)
    img[tx] = albedo[tx] - 90 + 180 * _texture(hitp[tx], scene.seed)
    img[~tx & (kind > 0)] = albedo[~tx & (kind > 0)]
    img[kind == 0] = 200.0
    img *= scene.brightness
    rng = np.random.default_rng(scene.seed * 2 + (0 if eye == "left" else 1))
    img += rng.normal(0.0, scene.noise_sigma, n)
    return np.clip(img, 0, 255).astype(np.uint8).reshape(h, w)


def render_pair(calib: FrontStereoCalib, scene: FloorScene, pose: CameraPose | None = None) -> tuple[np.ndarray, np.ndarray]:
    """左右眼（校正後、沒有鏡像）。pose 省略時用校正參數的姿勢。"""
    pose = pose or calib.camera_pose
    return render_eye(calib, pose, scene, "left"), render_eye(calib, pose, scene, "right")
