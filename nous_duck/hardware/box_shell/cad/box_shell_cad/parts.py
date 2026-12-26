"""可列印的零件（車座標；`Part.printable()` 轉成列印方向）。設計 v0、未列印。

組裝順序：鎖架 → 側箱（從側面鎖）→ 前裙板。拆下來就是反過來。
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from manifold3d import JoinType

from . import params as P
from .deps import Manifold, box, cyl, extrude_yz
from .shape import _inner_keepout, _louvres, csk_x, optional_parts, outer, visor


def _mirror(m: Manifold) -> Manifold:
    return m.mirror([0, 1, 0])


def _csk_y(x: float, z: float, y_face: float) -> Manifold:
    """朝左（+y）那面的 M3 沉頭。"""
    r0, r1, h = P.M3_CLEAR / 2, P.M3_CSK_D / 2, P.M3_CSK_H
    return Manifold.cylinder(h + 0.2, r0, r1 + 0.2 * (r1 - r0) / h, 48).rotate([-90, 0, 0]).translate([x, y_face - h, z])


def _front_boss(y: float, z: float) -> Manifold:
    """側箱前壁後面的熱熔螺母座；朝外壁那邊有 45° 斜面，外面朝下列印時不用支撐。"""
    x1 = P.BOX_X1 - P.WALL + 0.1
    d = P.INSERT_DEPTH + 0.6
    r = 4.6
    block = box(x1 - d, x1, y - r, y + r, z - r, z + r)
    foot = box(x1 - 0.1, x1, y - r, y + r + d, z - r, z + r)
    return Manifold.batch_hull([block, foot])


@lru_cache(maxsize=None)
def side_pod_left() -> Manifold:
    keep = _inner_keepout()
    left = box(-400, 400, 0, 400, 0, 400)
    shell = (outer() - outer(P.WALL) - keep) ^ left
    # 開口邊緣加厚到 EDGE_T，每 0.2 mm 收 0.2 mm（45°），外面朝下列印時不會懸空
    m = shell
    step = 0.2
    for i in range(round((P.EDGE_T - P.WALL) / step)):
        w = P.EDGE_W - i * step
        near = box(-400, 400, 0, P.BODY_HALF_W + P.BODY_GAP + w, 0, 400) + box(P.HIP_X[0] - 1, P.HIP_X[1] + 1, 0, P.HIP_HALF_W + w, 0, P.HIP_TOP_Z)
        m += ((outer(P.WALL + i * step - 0.05) - outer(P.WALL + (i + 1) * step)) ^ near ^ left) - keep
    m -= _louvres(1)
    # 直肋（格柵後面看得到，把長條撐住）
    y1 = P.BOX_HALF_W - P.WALL + 0.1
    ribs = Manifold()
    for x in P.RIB_X:
        ribs += box(x - P.RIB_T / 2, x + P.RIB_T / 2, y1 - P.RIB_H, y1, P.BOX_Z0, P.BOX_Z1)
    m += ribs ^ outer(P.WALL - 0.1)
    # 側面四顆：鎖到鎖架
    for x in P.FOOT_X:
        for z in P.ARM_SCREW_Z:
            m += cyl("y", (x, 0, z), 6.0, y1 - P.PAD_T - 0.1, y1)
            m -= cyl("y", (x, 0, z), P.M3_CLEAR / 2, 90, 110) + _csk_y(x, z, P.BOX_HALF_W)
    # 選配側飾的 2 個孔：外皮留 0.4 mm，要裝側飾才從裡面鑽穿
    for x, z in P.TRIM_SCREW:
        m -= cyl("y", (x, 0, z), P.M3_CLEAR / 2, 90, P.BOX_HALF_W - P.TRIM_SKIN, 32)
    # 前面兩顆：前裙板
    for y, z in P.SKIRT_SCREW:
        m += _front_boss(y, z) ^ outer(P.WALL - 0.1)
        m -= cyl("x", (0, y, z), P.INSERT_D / 2, P.BOX_X1 - P.WALL - P.INSERT_DEPTH, P.BOX_X1 + 1, 32)
    return m


@lru_cache(maxsize=None)
def rail_left() -> Manifold:
    """鎖架：下面兩個舌片壓在骨盆架腳的螺絲頭底下，往上往外撐住側箱的四顆螺絲。

    倒過來印（上緣朝下）。只有兩個舌片尖端（各約 7 × 6 mm）要一點支撐。
    """
    x0, x1 = P.RAIL_X
    y0, y1 = P.RAIL_Y
    z0, z1 = P.RAIL_Z
    top, tt = P.HIP_FOOT_TOP_Z, P.HIP_FOOT_TOP_Z + P.TONGUE_T
    a, b = P.FOOT_X
    m = box(x0, x1, y0, y1, z0, z1)
    # 中間整片挖空，只留兩根柱與上下橫條；倒過來印，下端收成 45°
    c, hw = (a + b) / 2, (b - a) / 2 - 7
    lo, hi = z0 + 6, z1 - 10
    m -= Manifold.batch_hull([box(c - hw, c + hw, y0 - 1, y1 + 1, lo + hw - 2, hi), box(c - 2, c + 2, y0 - 1, y1 + 1, lo, lo + 1)])
    for hx, xa, xb in ((a, x0, -52.4), (b, 15.6, x1)):
        yi = P.FOOT_Y - P.TONGUE_R
        # 舌片座＋上方 45° 斜撐
        m += extrude_yz([(yi, top), (y1, top), (y1, tt + y1 - yi), (yi, tt)], xa, xb)
        # 舌片伸進斜撐座裡 2 mm，各面都內縮一點，避免面貼面產生非封閉邊
        root = -54.4 if hx == a else 17.6
        m += Manifold.batch_hull([cyl("z", (hx, P.FOOT_Y, 0), P.TONGUE_R, top + 0.03, tt - 0.03), box(root - 0.1, root + 0.1, yi + 0.03, P.FOOT_Y + P.TONGUE_R, top + 0.03, tt - 0.03)])
        m -= cyl("z", (hx, P.FOOT_Y, 0), P.M3_CLEAR / 2, top - 1, tt + 1, 32)
    for x in P.FOOT_X:
        for z in P.ARM_SCREW_Z:
            arm = box(x - 5, x + 5, y1 - 0.5, P.ARM_END_Y, z - 5, z + 5)
            root = box(x - 5, x + 5, y1 - 0.5, y1, z - 5, min(z1, z + 5 + P.ARM_END_Y - y1))
            m += Manifold.batch_hull([arm, root])
            m -= cyl("y", (x, 0, z), P.INSERT_D / 2, P.ARM_END_Y - P.INSERT_DEPTH, P.ARM_END_Y + 1, 32)
    # 讓開骨盆架腳上的斜撐（從腳頂面 x ±3 處往上斜到 z 158.7，y 60～72）
    for hx, tip, rise in ((a, -52.2, -41.0), (b, 15.4, 4.2)):
        lo_x, hi_x = min(tip, rise), max(tip, rise)
        wedge = Manifold.batch_hull([box(lo_x, hi_x, 59.7, 72.3, top - 0.1, top), box(rise, rise + 0.1, 59.7, 72.3, top, 159.5)])
        m -= wedge - cyl("z", (hx, P.FOOT_Y, 0), P.TONGUE_R + 0.1, 0, 400)
    return m


@lru_cache(maxsize=None)
def front_skirt() -> Manifold:
    x0, w, t = P.BOX_X1, P.SKIRT_HALF_W, P.SKIRT_T
    z0, z1, r = P.BOX_Z0 + P.EDGE_R, P.SKIRT_TOP_Z, 6.0
    m = Manifold.batch_hull([cyl("x", (0, y, z), r - e, xa, xb, 32) for e, xa, xb in ((0.0, x0, x0 + t - 0.8), (0.8, x0, x0 + t)) for y in (-w + r, w - r) for z in (z0 + r, z1 - r)])
    # 背面兩條橫肋，避免薄板晃
    hw = P.BODY_HALF_W
    for z in (z0 + 3, z1 - 3):
        m += box(x0 - 3.0, x0 + 0.1, -hw, hw, z - 1, z + 1)
    for z in P.SKIRT_LOUVRE_Z:
        a = P.SKIRT_LOUVRE_HALF_W - P.LOUVRE_H / 2
        m -= Manifold.batch_hull([cyl("x", (0, y, z), P.LOUVRE_H / 2, x0 - 1, x0 + t + 1, 24) for y in (-a, a)])
    for y, z in P.SKIRT_SCREW:
        for s in (1, -1):
            m -= cyl("x", (0, s * y, z), P.M3_CLEAR / 2, x0 - 1, x0 + t + 1, 32) + csk_x(s * y, z, x0 + t)
    return m


def placed() -> dict[str, Manifold]:
    pod, rail = side_pod_left(), rail_left()
    return {
        "side_pod_left": pod,
        "side_pod_right": _mirror(pod),
        "rail_left": rail,
        "rail_right": _mirror(rail),
        "front_skirt": front_skirt(),
    }


# ------------------------------------------------------------------ 列印
@dataclass
class Part:
    key: str
    solid: Manifold
    rot: tuple[float, float, float]  # 轉成列印方向的尤拉角
    note: str

    def printable(self) -> Manifold:
        m = self.solid.simplify(0.02).rotate(list(self.rot))  # 併掉幾乎重合的頂點，STL 才會是封閉的
        b = np.array(m.bounding_box())
        return m.translate([-(b[0] + b[3]) / 2, -(b[1] + b[4]) / 2, -b[2]])


def print_parts() -> list[Part]:
    p, trim = placed(), optional_parts()
    return [
        Part("side_pod_left", p["side_pod_left"], (-90, 0, 0), "外側面朝下、開口朝上"),
        Part("side_pod_right", p["side_pod_right"], (90, 0, 0), "外側面朝下、開口朝上"),
        Part("rail_left", p["rail_left"], (180, 0, 0), "上緣朝下；兩個舌片尖端要一點支撐"),
        Part("rail_right", p["rail_right"], (180, 0, 0), "上緣朝下；兩個舌片尖端要一點支撐"),
        Part("front_skirt", p["front_skirt"], (0, 90, 0), "正面朝下"),
        Part("visor", visor(), (0, 90, 0), "正面朝下"),
        Part("side_trim_left", trim["side_trim_left"], (-90, 0, 0), "選配；外側面朝下"),
        Part("side_trim_right", trim["side_trim_right"], (90, 0, 0), "選配；外側面朝下"),
    ]


def unsupported_mm2(m: Manifold, layer: float = 0.2, reach: float = 0.25) -> tuple[float, float]:
    """逐層切片：每一層超出下一層 reach（約 50°）以外的面積。回傳（合計、單層最大），這些要靠橋接。"""
    top = m.bounding_box()[5]
    prev = m.slice(layer / 2)
    total = worst = 0.0
    for i in range(1, int(top / layer)):
        cur = m.slice((i + 0.5) * layer)
        a = (cur - prev.offset(reach, JoinType.Round)).area()
        total, worst, prev = total + a, max(worst, a), cur
    return total, worst
