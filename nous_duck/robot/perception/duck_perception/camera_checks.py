"""只用數字檢查真的鏡頭：對焦、左右是不是接反、上下是不是顛倒、小畫面是怎麼從原生畫面來的。

為什麼只用數字：鏡頭的原始影像不寫檔、不外傳，也不讀進對話給人或 AI 看（CLAUDE.md 隱私、ADR-0003 §6、ADR-0013）。
這些函式只回傳幾個數字；影像用完就丟。

輸入都是灰階 `uint8` 或 `float` 的 2D 陣列（H×W）。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


def to_gray(bgr: np.ndarray) -> np.ndarray:
    """BGR → 灰階（float32，0～255）；照 ITU-R BT.601 的權重。"""
    b, g, r = (bgr[..., i].astype(np.float32) for i in range(3))
    return 0.114 * b + 0.587 * g + 0.299 * r


def sharpness(gray: np.ndarray) -> float:
    """清晰度：4 鄰點拉普拉斯的變異數。越大越清楚；對焦糊掉、鏡頭被遮住都會變小。

    只能拿同一個場景、同一個解析度互相比（例如左右兩眼、轉對焦環前後），不是絕對的對焦分數。
    """
    g = gray.astype(np.float32)
    lap = -4 * g[1:-1, 1:-1] + g[:-2, 1:-1] + g[2:, 1:-1] + g[1:-1, :-2] + g[1:-1, 2:]
    return float(lap.var())


def brightness(gray: np.ndarray) -> float:
    return float(gray.mean())


def correlation(a: np.ndarray, b: np.ndarray) -> float:
    """兩張同大小影像的皮爾森相關係數（−1～1）；有一張完全平的回 0。"""
    x = a.astype(np.float64).ravel()
    y = b.astype(np.float64).ravel()
    x -= x.mean()
    y -= y.mean()
    d = float(np.sqrt((x * x).sum() * (y * y).sum()))
    return float((x * y).sum() / d) if d > 0 else 0.0


@dataclass(frozen=True)
class Shift:
    #: 右眼影像相對左眼影像往右移了多少像素（負＝往左）。
    dx: float
    dy: float
    #: 相位相關的峰值（0～1，越高越可信；畫面沒有紋理時很低）。
    peak: float


def stereo_shift(left: np.ndarray, right: np.ndarray) -> Shift:
    """用相位相關估右眼相對左眼的整體位移。

    兩眼平行時，同一個東西在**右眼**畫面裡比在左眼畫面裡**偏左**（u_右 < u_左，視差＝u_左 − u_右 > 0），
    所以 `dx < 0` 表示左右沒接反。整體位移是整個畫面的加權平均，近的東西越多越明顯；
    整個畫面都很遠（例如對著窗外）時 dx 接近 0，判斷不了。
    """
    a = left.astype(np.float64)
    b = right.astype(np.float64)
    h, w = a.shape
    win = np.outer(np.hanning(h), np.hanning(w))
    fa = np.fft.fft2((a - a.mean()) * win)
    fb = np.fft.fft2((b - b.mean()) * win)
    cross = fb * np.conj(fa)
    cross /= np.abs(cross) + 1e-12
    r = np.fft.ifft2(cross).real
    iy, ix = np.unravel_index(int(np.argmax(r)), r.shape)
    peak = float(r[iy, ix])
    # 次像素：拋物線內插
    def sub(m1: float, c: float, p1: float) -> float:
        den = m1 - 2 * c + p1
        return 0.0 if abs(den) < 1e-12 else 0.5 * (m1 - p1) / den

    dx = ix + sub(r[iy, (ix - 1) % w], r[iy, ix], r[iy, (ix + 1) % w])
    dy = iy + sub(r[(iy - 1) % h, ix], r[iy, ix], r[(iy + 1) % h, ix])
    if dx > w / 2:
        dx -= w
    if dy > h / 2:
        dy -= h
    return Shift(float(dx), float(dy), peak)


@dataclass(frozen=True)
class CoverResult:
    #: 被遮住的是哪一半（照 `Frame` 的 left／right）；分不出來是 None。
    covered: str | None
    left_drop: float
    right_drop: float


def covered_half(before: tuple[float, float], after: tuple[float, float], min_drop: float = 0.35) -> CoverResult:
    """遮住一邊鏡頭前後的某個數字（左, 右）→ 哪一半掉下去。

    數字可以是亮度或清晰度。**實機上要用清晰度**：這支鏡頭的自動曝光會把遮住那一半的亮度拉回來（2026-11-29：
    亮度 97→110 沒降，清晰度 473→22）。`drop` 是下降的比例；只有一邊下降超過 `min_drop`、而且比另一邊多一倍以上才算分得出來。
    """
    def drop(b: float, a: float) -> float:
        return 0.0 if b <= 1e-6 else max(0.0, (b - a) / b)

    ld, rd = drop(before[0], after[0]), drop(before[1], after[1])
    covered = None
    if ld >= min_drop and ld >= 2 * rd:
        covered = "left"
    elif rd >= min_drop and rd >= 2 * ld:
        covered = "right"
    return CoverResult(covered, round(ld, 3), round(rd, 3))


def aspect_fit(native_eye: np.ndarray, small_eye: np.ndarray) -> dict[str, float]:
    """小解析度的一眼（例如 320×240）是怎麼從原生的一眼（例如 1280×720）來的。

    回傳各個假設和實際小畫面的相關係數：`squash`＝整張縮小（寬高比例變了）、`crop`＝先裁中間成同樣寬高比再縮小、
    `center`＝不縮放、只取中間同樣大小的一塊（小畫面放得進原生畫面時才有）。寬高比相同時 `squash` 和 `crop` 一樣。
    兩張要是同一個靜止場景、幾乎同時拍的；高的那個就是。兩個都低（< 0.5）表示場景在動或判斷不了。
    """
    import cv2

    nh, nw = native_eye.shape
    sh, sw = small_eye.shape
    src = native_eye.astype(np.float32)
    squash = cv2.resize(src, (sw, sh), interpolation=cv2.INTER_AREA)
    cw = int(round(nh * sw / sh))
    x0 = max(0, (nw - cw) // 2)
    crop = cv2.resize(src[:, x0 : x0 + cw], (sw, sh), interpolation=cv2.INTER_AREA)
    s = small_eye.astype(np.float32)
    out = {"squash": round(correlation(squash, s), 3), "crop": round(correlation(crop, s), 3)}
    if sw <= nw and sh <= nh:  # 不縮放、只取中間同樣大小的一塊（視角變小）
        y0, x1 = (nh - sh) // 2, (nw - sw) // 2
        out["center"] = round(correlation(src[y0 : y0 + sh, x1 : x1 + sw], s), 3)
    return out
