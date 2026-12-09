"""鴨子肚子底面的高度圖，以及貼合它的支撐座頂面。

做法：把車上的鴨子（上游模型、站姿；坐車版抬高 LIFT，拆腿版拿掉腿、抬高 LEGLESS_LIFT）所有 z < 200 mm 的三角形投影到 XY，
在 1 mm 格點上取「正上方最低的那一面」的高度。支撐座頂面在每個節點取周圍 ±BELLY_WINDOW 內的最低值，
再往下讓出魔鬼氈厚度，所以頂面一定在肚子下方。
"""

from __future__ import annotations

from functools import lru_cache

import numpy as np
import trimesh
from manifold3d import Manifold

from . import params as P
from .duck import load_duck
from .geom import from_trimesh

FINE = 1.0  # 肚子高度圖格距（mm）
NODE = 2.5  # 支撐座頂面節點格距（mm）
BELLY_WINDOW = NODE  # 每個節點往外看多遠取最低（mm）：= 節點格距，格子裡任一點都在四個角的視窗內，內插後的頂面一定在肚子下方


def lift_of(legless: bool) -> float:
    return P.LEGLESS_LIFT if legless else P.LIFT


@lru_cache(maxsize=2)
def underside(legless: bool = False) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """回傳 (xs, ys, H)：H[i, j] 是 (xs[i], ys[j]) 正上方鴨子最低的高度（車座標、已抬高）；上方沒有東西是 inf。"""
    pad = BELLY_WINDOW + NODE
    xs = np.arange(P.SADDLE_X0 - pad, P.SADDLE_X1 + pad + 1e-9, FINE)
    ys = np.arange(-P.SADDLE_HALF_W - pad, P.SADDLE_HALF_W + pad + 1e-9, FINE)
    H = np.full((len(xs), len(ys)), np.inf)
    tris = np.vstack([np.asarray(tm.vertices)[np.asarray(tm.faces)] for _, _, tm in load_duck(legless=legless).meshes(lift_of(legless))])
    lo, hi = tris.min(axis=1), tris.max(axis=1)
    keep = (lo[:, 2] < 200) & (hi[:, 0] >= xs[0]) & (lo[:, 0] <= xs[-1]) & (hi[:, 1] >= ys[0]) & (lo[:, 1] <= ys[-1])
    for a, b, c in tris[keep]:
        t = np.array([a, b, c])
        i0, i1 = np.searchsorted(xs, t[:, 0].min()), np.searchsorted(xs, t[:, 0].max(), "right")
        j0, j1 = np.searchsorted(ys, t[:, 1].min()), np.searchsorted(ys, t[:, 1].max(), "right")
        if i1 <= i0 or j1 <= j0:
            continue
        v0, v1 = b[:2] - a[:2], c[:2] - a[:2]
        den = v0[0] * v1[1] - v1[0] * v0[1]
        if abs(den) < 1e-9:
            continue  # 垂直面：從下往上看不到
        X, Y = np.meshgrid(xs[i0:i1] - a[0], ys[j0:j1] - a[1], indexing="ij")
        u = (X * v1[1] - v1[0] * Y) / den
        v = (v0[0] * Y - X * v0[1]) / den
        m = (u >= -1e-6) & (v >= -1e-6) & (u + v <= 1 + 1e-6)
        z = a[2] + u * (b[2] - a[2]) + v * (c[2] - a[2])
        sub = H[i0:i1, j0:j1]
        sub[m] = np.minimum(sub[m], z[m])
    return xs, ys, H


def belly_at(x: float, y: float, window: float = BELLY_WINDOW, legless: bool = False) -> float:
    """(x, y) 周圍 ±window 內肚子的最低高度。"""
    xs, ys, H = underside(legless)
    mi = np.abs(xs - x) <= window + 1e-9
    mj = np.abs(ys - y) <= window + 1e-9
    return float(H[np.ix_(mi, mj)].min())


@lru_cache(maxsize=2)
def saddle_top(legless: bool = False) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """支撐座頂面節點 (xn, yn, T)：T = 周圍最低的肚子高度 − 魔鬼氈厚度。"""
    xn = np.linspace(P.SADDLE_X0, P.SADDLE_X1, int(round((P.SADDLE_X1 - P.SADDLE_X0) / NODE)) + 1)
    yn = np.linspace(-P.SADDLE_HALF_W, P.SADDLE_HALF_W, int(round(2 * P.SADDLE_HALF_W / NODE)) + 1)
    T = np.array([[belly_at(x, y, legless=legless) for y in yn] for x in xn]) - P.VELCRO_T
    if not np.isfinite(T).all():
        raise ValueError("支撐座範圍內有地方上方沒有鴨子的肚子（開口）；請縮小 SADDLE_* 範圍")
    return xn, yn, T


def heightfield_solid(xn: np.ndarray, yn: np.ndarray, T: np.ndarray, z0: float) -> Manifold:
    """底面 z0、頂面是節點高度 T 的實體（四邊垂直）。"""
    nx, ny = len(xn), len(yn)
    X, Y = np.meshgrid(xn, yn, indexing="ij")
    top = np.column_stack([X.ravel(), Y.ravel(), T.ravel()])
    bot = np.column_stack([X.ravel(), Y.ravel(), np.full(nx * ny, z0)])
    verts = np.vstack([top, bot])
    idx = np.arange(nx * ny).reshape(nx, ny)
    off = nx * ny
    faces = []
    for i in range(nx - 1):
        for j in range(ny - 1):
            a, b, c, d = idx[i, j], idx[i + 1, j], idx[i + 1, j + 1], idx[i, j + 1]
            faces += [(a, b, c), (a, c, d)]  # 頂面朝上
            faces += [(a + off, c + off, b + off), (a + off, d + off, c + off)]  # 底面朝下
    ring = [idx[i, 0] for i in range(nx)] + [idx[nx - 1, j] for j in range(1, ny)]
    ring += [idx[i, ny - 1] for i in range(nx - 2, -1, -1)] + [idx[0, j] for j in range(ny - 2, 0, -1)]
    for k in range(len(ring)):
        p, q = ring[k], ring[(k + 1) % len(ring)]
        faces += [(p, p + off, q + off), (p, q + off, q)]
    tm = trimesh.Trimesh(vertices=verts, faces=np.array(faces), process=False)
    if tm.volume < 0:
        tm.invert()
    return from_trimesh(tm)
