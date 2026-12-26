"""外形：箱體輪廓、讓位與比較用的外形。可列印的零件在 `parts.py`。"""

from __future__ import annotations

from functools import lru_cache

import numpy as np

from . import params as P
from .deps import Manifold, box, cyl, hp


def _rounded_plan(x0, x1, hw, r, z0, z1) -> Manifold:
    posts = [cyl("z", (x, y, 0), r, z0, z1) for x in (x0 + r, x1 - r) for y in (-hw + r, hw - r)]
    # 側箱外面朝下列印：圓角碰到外側面的那段改成 45° 切線，不用支撐
    t = r * (2**0.5 - 1)
    posts += [box(x - 0.01, x + 0.01, s * hw - 0.01 * (s > 0), s * hw + 0.01 * (s < 0), z0, z1) for x in (x0 + r - t, x1 - r + t) for s in (1, -1)]
    return Manifold.batch_hull(posts)


def below_shoulder(m: Manifold, inset: float = 0.0) -> Manifold:
    """切掉斜肩以上的部分；inset 是往內退的距離。"""
    (xa, za), (xb, zb) = P.SHOULDER_A, P.SHOULDER_B
    n = np.array([za - zb, 0.0, xb - xa]) / np.hypot(za - zb, xb - xa)  # 朝前上方
    off = n @ np.array([xa, 0, za]) - inset
    return m.trim_by_plane((-n).tolist(), float(-off))


@lru_cache(maxsize=None)
def outer(inset: float = 0.0) -> Manifold:
    """整個箱體的外形（實心）。inset > 0 是往內縮的內腔。"""
    x0, x1, hw = P.BOX_X0 + inset, P.BOX_X1 - inset, P.BOX_HALF_W - inset
    z0, z1, r, e = P.BOX_Z0 + inset, P.BOX_Z1 - inset, P.CORNER_R - inset, P.EDGE_R
    mid = _rounded_plan(x0, x1, hw, r, z0 + e, z1 - e)
    caps = _rounded_plan(x0 + e, x1 - e, hw - e, r - e, z0, z1)
    return below_shoulder(Manifold.batch_hull([mid, caps]), inset)


def _inner_keepout(extra: float = 0.0) -> Manifold:
    """機身、骨盆架、支撐座占的空間（左右對稱）。"""
    w = P.BODY_HALF_W + P.BODY_GAP + extra
    big = 400.0
    return box(-big, big, -w, w, 0, big) + box(P.HIP_X[0] - extra, P.HIP_X[1] + extra, -P.HIP_HALF_W - extra, P.HIP_HALF_W + extra, 0, P.HIP_TOP_Z + extra)


def _louvres(side: int) -> Manifold:
    y0, y1 = sorted((side * (P.BOX_HALF_W - 6), side * (P.BOX_HALF_W + 6)))
    r = P.LOUVRE_H / 2
    out = Manifold()
    for z in P.LOUVRE_Z:
        a, b = P.LOUVRE_X
        out += Manifold.batch_hull([cyl("y", (x, 0, z), r, y0, y1, 24) for x in (a + r, b - r)])
    return out


def csk_x(y: float, z: float, x_face: float) -> Manifold:
    """朝前（+x）那面的 M3 沉頭。"""
    r0, r1, h = P.M3_CLEAR / 2, P.M3_CSK_D / 2, P.M3_CSK_H
    return Manifold.cylinder(h + 0.2, r0, r1 + 0.2 * (r1 - r0) / h, 48).rotate([0, 90, 0]).translate([x_face - h, y, z])


@lru_cache(maxsize=None)
def side_trim(side: int) -> Manifold:
    """選配：固定在側箱外面的短飾板（不動）。裡面 2 個熱熔螺母柱，從側箱內側鎖。"""
    y0 = P.BOX_HALF_W
    x0, x1, z0, z1, r = *P.ARM_X, *P.ARM_Z, P.ARM_R

    def pill(i: float, ya: float, yb: float) -> Manifold:
        return Manifold.batch_hull([cyl("y", (x, 0, z), r - i, ya, yb, 32) for x in (x0 + r, x1 - r) for z in (z0 + r, z1 - r)])

    y1, c = y0 + P.ARM_T, P.ARM_CHAMFER
    body = Manifold.batch_hull([pill(0, y0, y1 - c), pill(c, y1 - c, y1)])
    m = body - Manifold.batch_hull([pill(P.WALL, y0 - 1, y1 - P.WALL - c), pill(P.WALL + c, y1 - P.WALL - c, y1 - P.WALL)])
    for x, z in P.TRIM_SCREW:
        m += cyl("y", (x, 0, z), 4.0, y0, y1 - P.WALL + 0.1, 32)
        m -= cyl("y", (x, 0, z), P.INSERT_D / 2, y0 - 1, y0 + P.INSERT_DEPTH, 32)
    return m if side > 0 else m.mirror([0, 1, 0])


def _rounded_front(hw: float, z0: float, z1: float, r: float, x0: float, x1: float) -> Manifold:
    return Manifold.batch_hull([cyl("x", (0, y, z), r, x0, x1) for y in (-hw + r, hw - r) for z in (z0 + r, z1 - r)])


@lru_cache(maxsize=None)
def visor() -> Manifold:
    """H1：前面板外圈的面罩框（頭殼列印座標）。不超出現有頭殼的寬與高。"""
    H = hp()
    from head_cad.parts import front_half_width

    x0 = H.FRONT_X + H.PANEL_T
    hw, z0, z1, b, w = front_half_width(), H.SHEET_Z0, H.Z_TOP, P.VISOR_BAND, P.VISOR_WALL
    ring = _rounded_front(hw, z0, z1, 4.0, x0, x0 + P.VISOR_DEPTH) - _rounded_front(hw - b, z0 + b * 0.6, z1 - b * 0.6, P.VISOR_R, x0 - 1, x0 + P.VISOR_DEPTH + 1)
    hollow = _rounded_front(hw - w, z0 + w, z1 - w, 3.0, x0 - 1, x0 + P.VISOR_DEPTH - w) - _rounded_front(
        hw - b - w, z0 + b * 0.6 - w, z1 - b * 0.6 + w, P.VISOR_R + w, x0 - 2, x0 + P.VISOR_DEPTH
    )
    v = ring - hollow
    # 4 個實心柱：沿用前面板現有的螺絲位置，螺絲加長 VISOR_DEPTH
    from head_cad.parts import front_screw_y

    for y in (front_screw_y(), -front_screw_y()):
        for z in H.PANEL_SCREW_Z:
            v += cyl("x", (0, y, z), 3.9, x0, x0 + P.VISOR_DEPTH)
            v -= cyl("x", (0, y, z), P.M3_CLEAR / 2, x0 - 1, x0 + P.VISOR_DEPTH + 1) + csk_x(y, z, x0 + P.VISOR_DEPTH)
    return v


@lru_cache(maxsize=None)
def head_box_h2() -> Manifold:
    """H2：整個套住頭的箱型殼，只用來比重量（上面開口讓麥克風，前後開口）。"""
    from head_cad.parts import front_half_width

    hw = front_half_width() + P.H2_GAP + P.H2_WALL
    x0, x1 = P.H2_X
    z0, z1 = P.H2_Z
    o = _rounded_plan(x0, x1, hw, 20.0, z0, z1)
    i = _rounded_plan(x0 + P.H2_WALL, x1 - P.H2_WALL, hw - P.H2_WALL, 20.0 - P.H2_WALL, z0 - 1, z1 - P.H2_WALL)
    H = hp()
    openings = (
        cyl("z", (H.MIC_X, H.MIC_Y, 0), H.MIC_D / 2 + 6, z1 - 5, z1 + 5)
        + box(x1 - 25, x1 + 5, -hw + 12, hw - 12, z0 - 1, z1 - 8)
        + box(x0 - 5, x0 + 25, -48, 48, z0 - 1, z1 - 8)
    )
    return o - i - openings


def body_parts() -> dict[str, Manifold]:
    """身體罩子的全部零件，放在車上的位置。"""
    from .parts import placed

    return placed()


def optional_parts() -> dict[str, Manifold]:
    return {"side_trim_left": side_trim(1), "side_trim_right": side_trim(-1)}


def envelope() -> Manifold:
    """碰撞檢查用的實心外形（側箱內部當成滿的；含選配側飾，取最壞情況）。"""
    filled = outer() - _inner_keepout()
    skirt = box(P.BOX_X1 - 3, P.BOX_X1 + P.SKIRT_T, -P.SKIRT_HALF_W, P.SKIRT_HALF_W, P.BOX_Z0 + P.EDGE_R, P.SKIRT_TOP_Z)
    return filled + skirt + side_trim(1) + side_trim(-1)
