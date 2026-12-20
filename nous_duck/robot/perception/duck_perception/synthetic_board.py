"""**mock** 合成棋盤格雙目畫面：驗證校正流程（ADR-0029 §11 PR 2）。

已知內參、兩眼相對位置的針孔鏡頭（沒有畸變），把 9×6 內角點、25 mm 方格的棋盤格（外加一格白邊）
畫在指定姿勢，3×3 超取樣去鋸齒。**不是真的鏡頭畫面**：沒有畸變、雜訊很小、光照均勻、對焦完美，
所以在這裡校出來的誤差比真實小很多。影像只在記憶體裡。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .front_calibrate import PATTERN, SQUARE_M


@dataclass(frozen=True)
class TrueStereo:
    """合成用的真值（原始左右眼內參與右眼相對左眼的 R、T）。"""

    K1: np.ndarray
    K2: np.ndarray
    R: np.ndarray
    T: np.ndarray
    eye_size: tuple[int, int] = (640, 360)

    @classmethod
    def nominal(cls, toe_in_deg: float = 0.5, cy_offset: float = 2.0) -> "TrueStereo":
        f = 320 / math.tan(math.radians(32.5))
        K1 = np.array([[f, 0, 320.0], [0, f, 180.0], [0, 0, 1]])
        K2 = np.array([[f * 1.004, 0, 322.0], [0, f * 1.004, 180.0 + cy_offset], [0, 0, 1]])
        a = math.radians(toe_in_deg)
        R = np.array([[math.cos(a), 0, math.sin(a)], [0, 1, 0], [-math.sin(a), 0, math.cos(a)]])
        T = np.array([-0.052, 0.0004, 0.0002])
        return cls(K1, K2, R, T)


def rot(rx_deg: float, ry_deg: float, rz_deg: float) -> np.ndarray:
    rx, ry, rz = (math.radians(v) for v in (rx_deg, ry_deg, rz_deg))
    Rx = np.array([[1, 0, 0], [0, math.cos(rx), -math.sin(rx)], [0, math.sin(rx), math.cos(rx)]])
    Ry = np.array([[math.cos(ry), 0, math.sin(ry)], [0, 1, 0], [-math.sin(ry), 0, math.cos(ry)]])
    Rz = np.array([[math.cos(rz), -math.sin(rz), 0], [math.sin(rz), math.cos(rz), 0], [0, 0, 1]])
    return Rz @ Ry @ Rx


def render_board(
    K: np.ndarray,
    Rb: np.ndarray,
    tb: np.ndarray,
    eye_size: tuple[int, int],
    pattern: tuple[int, int] = PATTERN,
    square_m: float = SQUARE_M,
    background: float = 90.0,
    noise_sigma: float = 1.0,
    seed: int = 0,
    ss: int = 3,
) -> np.ndarray:
    """棋盤在鏡頭座標的姿勢 (Rb, tb)：棋盤點 p 在鏡頭座標是 Rb @ p + tb。回傳灰階 uint8。"""
    w, h = eye_size
    pw, ph = pattern
    off = (np.arange(ss) + 0.5) / ss - 0.5
    u, v = np.meshgrid(np.arange(w, dtype=np.float64), np.arange(h, dtype=np.float64))
    acc = np.zeros((h, w))
    Kinv = np.linalg.inv(K)
    n = Rb[:, 2]
    for du in off:
        for dv in off:
            pix = np.stack([u + du, v + dv, np.ones_like(u)], axis=-1)
            d = pix @ Kinv.T
            denom = d @ n
            with np.errstate(divide="ignore", invalid="ignore"):
                t = np.where(np.abs(denom) > 1e-9, (tb @ n) / denom, np.nan)
            P = d * t[..., None]
            b = (P - tb) @ Rb  # 棋盤座標（Rb 的轉置）
            bx, by = b[..., 0] / square_m, b[..., 1] / square_m
            inside = (t > 0) & (bx >= -2) & (bx < pw + 1) & (by >= -2) & (by < ph + 1)
            squares = (bx >= -1) & (bx < pw) & (by >= -1) & (by < ph)
            black = (np.floor(bx).astype(np.int64) + np.floor(by).astype(np.int64)) % 2 == 0
            val = np.full((h, w), background)
            val[inside] = 235.0
            val[inside & squares & black] = 25.0
            acc += val
    img = acc / (ss * ss)
    img += np.random.default_rng(seed).normal(0, noise_sigma, img.shape)
    return np.clip(img, 0, 255).astype(np.uint8)


def render_stereo_board(truth: TrueStereo, Rb: np.ndarray, tb: np.ndarray, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """左右眼（右眼座標：X2 = R X1 + T）。"""
    left = render_board(truth.K1, Rb, tb, truth.eye_size, seed=seed * 2)
    right = render_board(truth.K2, truth.R @ Rb, truth.R @ tb + truth.T, truth.eye_size, seed=seed * 2 + 1)
    return left, right


def _corners_in_view(K, Rb, tb, eye_size, margin=12.0) -> bool:
    pw, ph = PATTERN
    pts = np.array([[x, y, 0.0] for x in (-1, pw) for y in (-1, ph)]) * SQUARE_M
    P = pts @ Rb.T + tb
    if np.any(P[:, 2] <= 0.05):
        return False
    uv = (P / P[:, 2:3]) @ K.T
    w, h = eye_size
    return bool(np.all((uv[:, 0] > margin) & (uv[:, 0] < w - margin) & (uv[:, 1] > margin) & (uv[:, 1] < h - margin)))


def calibration_poses(truth: TrueStereo, count: int = 24, seed: int = 0) -> list[tuple[np.ndarray, np.ndarray]]:
    """像使用者那樣擺的姿勢：0.3～1.0 m、前後左右斜 ±25°、蓋到畫面各處。兩眼都完整入鏡的才收。"""
    rng = np.random.default_rng(seed)
    pw, ph = PATTERN
    center = np.array([(pw - 1) / 2, (ph - 1) / 2, 0.0]) * SQUARE_M
    out = []
    tries = 0
    while len(out) < count and tries < count * 200:
        tries += 1
        z = rng.uniform(0.35, 1.0)
        u = rng.uniform(80, truth.eye_size[0] - 80)
        v = rng.uniform(60, truth.eye_size[1] - 60)
        Rb = rot(rng.uniform(-25, 25), rng.uniform(-25, 25), rng.uniform(-15, 15))
        c_cam = np.linalg.inv(truth.K1) @ np.array([u, v, 1.0]) * z
        tb = c_cam - Rb @ center
        R2, t2 = truth.R @ Rb, truth.R @ tb + truth.T
        if _corners_in_view(truth.K1, Rb, tb, truth.eye_size) and _corners_in_view(truth.K2, R2, t2, truth.eye_size):
            out.append((Rb, tb))
    return out


def ground_board_pose(cam_pitch_down_deg: float, cam_height_m: float, cam_x_m: float, first_corner_x_m: float, first_corner_y_m: float, yaw_deg: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
    """棋盤平放在地上時，它在（沒有旋轉的）左眼座標的姿勢。棋盤 x 軸朝機身 −y（往右）、y 軸朝機身 −x（往鴨子），
    所以第一個內角點在左前方離鴨子最遠的地方。鏡頭在機身 (cam_x_m, 0, cam_height_m)。"""
    from .front_calib import cam_to_base_rotation

    Rcb = cam_to_base_rotation(cam_pitch_down_deg)
    a = math.radians(yaw_deg)
    bx = np.array([-math.sin(a), -math.cos(a), 0.0])  # 棋盤 x 軸（機身）
    by = np.array([-math.cos(a), math.sin(a), 0.0])  # 棋盤 y 軸（機身）
    bz = np.cross(bx, by)
    Rb_base = np.stack([bx, by, bz], axis=1)
    origin_base = np.array([first_corner_x_m, first_corner_y_m, 0.0])
    cam_base = np.array([cam_x_m, 0.0, cam_height_m])
    Rb = Rcb.T @ Rb_base
    tb = Rcb.T @ (origin_base - cam_base)
    return Rb, tb
