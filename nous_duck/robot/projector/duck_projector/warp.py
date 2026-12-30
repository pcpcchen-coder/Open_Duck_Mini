"""方向、縮放、位移與梯形修正：把平的畫面變形成面板上的畫面。

座標都是 0～1，y 往下。變形是一次透視轉換；縮放與位移在梯形之前做，所以搬動畫面不會破壞調好的梯形。
"""
from __future__ import annotations

from .settings import Settings

Mat = tuple[tuple[float, float, float], ...]


def mul(a: Mat, b: Mat) -> Mat:
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)) for i in range(3))


def apply(m: Mat, x: float, y: float) -> tuple[float, float]:
    u, v, w = (r[0] * x + r[1] * y + r[2] for r in m)
    return u / w, v / w


def inverse(m: Mat) -> Mat:
    (a, b, c), (d, e, f), (g, h, i) = m
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    adj = ((e * i - f * h, c * h - b * i, b * f - c * e), (f * g - d * i, a * i - c * g, c * d - a * f), (d * h - e * g, b * g - a * h, a * e - b * d))
    return tuple(tuple(v / det for v in row) for row in adj)


def scale(sx: float, sy: float, tx: float = 0.0, ty: float = 0.0) -> Mat:
    return ((sx, 0.0, tx), (0.0, sy, ty), (0.0, 0.0, 1.0))


def _shrink_top(k: float) -> Mat:
    """單位方形 → 上緣縮成 (1−k) 的梯形，下緣不動。"""
    r = 1.0 - k  # 上緣的比例；w 從上緣 1 變到下緣 r，x 除以 w 才會上窄下寬
    return ((r, (r - 1) / 2, k / 2), (0.0, r, 0.0), (0.0, r - 1, 1.0))


FLIP_Y: Mat = ((1.0, 0.0, 0.0), (0.0, -1.0, 1.0), (0.0, 0.0, 1.0))
SWAP: Mat = ((0.0, 1.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0))


def keystone(v_pct: float, h_pct: float) -> Mat:
    """上下與左右兩個梯形接起來。兩個都是透視轉換，所以結果一定是凸四邊形，而且在面板裡。"""

    def one(pct: float) -> Mat:
        m = _shrink_top(abs(pct) / 100)
        return m if pct >= 0 else mul(FLIP_Y, mul(m, FLIP_Y))

    # 左右的：交換 x、y；正值縮右緣，所以符號相反（交換後的上緣是左緣）
    return mul(mul(SWAP, mul(one(-h_pct), SWAP)), one(v_pct))


def placement(s: Settings) -> Mat:
    """內容（單位方形）→ 面板（單位方形）。方向另外在畫的時候轉。"""
    k = s.scale / 100
    return mul(keystone(s.keystone_v, s.keystone_h), scale(k, k, (1 - k) / 2 + s.shift_x / 100, (1 - k) / 2 + s.shift_y / 100))


def canvas_size(panel: tuple[int, int], aspect: float) -> tuple[int, int]:
    """平的畫布大小：長邊和面板長邊一樣，比例是面板比例乘上 `aspect`。"""
    w, h = panel
    ratio = h / w * aspect
    long = max(w, h)
    return (long, max(16, round(long * ratio))) if ratio <= 1 else (max(16, round(long / ratio)), long)


def warp(canvas, panel: tuple[int, int], s: Settings):
    """把畫布變形成面板大小的圖；畫面以外是黑的（不出光）。先畫兩倍大再縮小，縮得多的那一端才不會有鋸齒。"""
    from PIL import Image

    big = (panel[0] * 2, panel[1] * 2)
    # 輸出像素 → 畫布像素
    m = mul(scale(canvas.width, canvas.height), mul(inverse(placement(s)), scale(1 / big[0], 1 / big[1])))
    c = [v / m[2][2] for row in m for v in row][:8]
    out = canvas.transform(big, Image.Transform.PERSPECTIVE, c, Image.Resampling.BICUBIC, fillcolor=(0, 0, 0))
    return out.reduce(2)
