"""補強後的肚子底殼：上游 `body_middle_bottom` 原樣保留，前方兩片側板加厚、加肋，正面封起來；
後段（接電池盒那頭）螺柱連成補強塊、斜底板加厚、側牆加厚加肋。"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from manifold3d import Manifold

from . import params as P
from .geom import box, cyl, extrude_xz, extrude_yz, subtract_all, union_all
from .upstream import load


@dataclass
class Part:
    key: str
    solid: Manifold
    material: str
    qty: int
    note: str

    def printable(self) -> Manifold:
        return self.solid  # 和上游檔案同座標、同方向


def front_x() -> float:
    """延伸後的正面（接胸板那面）。"""
    return P.PLATE_X1 + P.FRONT_EXTEND_MM


def extend_front(m: Manifold) -> Manifold:
    """在 EXTEND_SPLIT_X 切開，前段整塊往前移 FRONT_EXTEND_MM，中間用切口截面補齊。"""
    d, xs = P.FRONT_EXTEND_MM, P.EXTEND_SPLIT_X
    if d <= 0:
        return m
    big = 1000.0
    rear = m ^ Manifold.cube([big, 2 * big, 2 * big]).translate([xs - big, -big, -big])
    front = (m ^ Manifold.cube([big, 2 * big, 2 * big]).translate([xs, -big, -big])).translate([d, 0, 0])
    to_yzx = np.array([[0, 1, 0, 0], [0, 0, 1, 0], [1, 0, 0, 0]], float)  # (x,y,z) → (y,z,x)
    back = np.array([[0, 0, 1, 0], [1, 0, 0, 0], [0, 1, 0, 0]], float)
    cs = m.transform(to_yzx).slice(xs)
    fill = cs.extrude(d + 0.02).translate([0, 0, xs - 0.01]).transform(back)
    return rear + fill + front


def plate_x0() -> float:
    return P.PLATE_X0 - P.WIDEN_MM


def rib_xs() -> list[float]:
    x0 = plate_x0()
    return [x0 + P.RIB_FROM_REAR, (x0 + front_x()) / 2]


def _side_plus_y() -> Manifold:
    """+y 側（左）的補強；−y 側用鏡射。"""
    yi = P.PLATE_Y_OUT - P.NEW_T
    x0, x1 = plate_x0(), front_x()
    # 加厚（與加寬）後的側板截面：外面和下緣斜邊照上游，內面往內 NEW_T
    (_, zb), (y70, z70), (y80, z80) = P.BEVEL_OUT
    wall = [(yi, P.PLATE_Z_TOP), (P.PLATE_Y_OUT, P.PLATE_Z_TOP), (P.PLATE_Y_OUT, zb), (y70, z70), (y80, z80), (P.RIB_IN_Y, -82.0), (P.RIB_IN_Y, -75.0), (yi, zb)]
    pieces = [extrude_yz(wall, x0, x1)]
    rib = [(P.RIB_IN_Y, P.PLATE_Z_TOP), (yi + 0.5, P.PLATE_Z_TOP), (yi + 0.5, zb), (P.RIB_IN_Y, P.RIB_BOTTOM_Z)]
    for x in rib_xs():
        pieces.append(extrude_yz(rib, x - P.RIB_T / 2, x + P.RIB_T / 2))
    return union_all(pieces)


def _front_gussets_plus_y() -> list[Manifold]:
    """[使用者] 2026-12-06：前段（胸板那頭）也照後段，肋往下延伸成角撐接到底板、內角整條加斜角。底板上面平在 z −88.8。"""
    ft = P.FLAT_FLOOR_TOP
    g = [(P.RIB_IN_Y + 0.5, ft + P.REAR_GUSSET_H), (P.RIB_IN_Y + 0.5, ft - 3.0), (P.REAR_GUSSET_Y_IN, ft - 3.0), (P.REAR_GUSSET_Y_IN, ft - 0.3)]
    out = [extrude_yz(g, x - P.REAR_GUSSET_T / 2, x + P.REAR_GUSSET_T / 2) for x in rib_xs()]
    (ya, ha), (yb, hb) = P.REAR_FILLET
    out.append(extrude_yz([(ya, ft + ha), (ya, ft - 4), (yb, ft - 4), (yb, ft + hb - 0.3)], plate_x0(), front_x() - P.FRONT_WALL_T + 0.5))
    return out


def h_rib_plus_y(x0: float, x1: float) -> Manifold:
    """+y 側一條橫向肋（_hrib 版本）：從側板加厚後的內面往內凸到 |y| RIB_IN_Y，上面平、下面 45° 斜面（不用支撐）。"""
    yi = P.PLATE_Y_OUT - P.NEW_T + 0.5
    zc, t = P.H_RIB_Z, P.H_RIB_T / 2
    prof = [(yi, zc + t), (P.RIB_IN_Y, zc + t), (P.RIB_IN_Y, zc - t), (yi, zc - t - (yi - P.RIB_IN_Y))]
    return extrude_yz(prof, x0, x1)


def reinforcement() -> Manifold:
    s = _side_plus_y()
    g = union_all(_front_gussets_plus_y())
    if P.H_RIB:
        g = g + h_rib_plus_y(plate_x0(), front_x() - P.FRONT_WALL_T + 0.5)
    g = (g + g.mirror([0, 1, 0])) ^ extend_front(load("body_middle_bottom")).hull()
    return s + s.mirror([0, 1, 0]) + g


def front_wall() -> Manifold:
    """正面封板：兩片側板之間、接胸板那面整片封起來（前面平貼胸板）。"""
    half = P.FRONT_WALL_HALF
    pts = half + [(-y, z) for y, z in reversed(half)]
    return extrude_yz(pts, front_x() - P.FRONT_WALL_T, front_x())


def rear_floor_top(x: float) -> float:
    """加厚後後段斜底板上面的 z（垂直量 REAR_FLOOR_T，比照外面的斜度）。"""
    (xa, za), (xb, zb) = P.REAR_FLOOR_OUT
    return za + (zb - za) * (x - xa) / (xb - xa) + P.REAR_FLOOR_T


def _floor_top(x: float) -> float:
    """補強後後段底板上面的 z（斜板段 rear_floor_top，前面是平底板上面 −88.8）。"""
    return max(rear_floor_top(x), P.FLAT_FLOOR_TOP)


def rear_reinforcement() -> Manifold:
    """後段補強，全部裁在上游外形（凸包）裡面：外面一點都不多。"""
    x0 = P.REAR_X0
    flat = -88.8  # [STL] 平底板上面
    x_meet = next(x for x in [P.REAR_X1 - 0.5 * i for i in range(200)] if rear_floor_top(x) >= flat)
    floor = extrude_xz([(x0 - 1, -101.0), (x0 - 1, rear_floor_top(x0 - 1)), (x_meet, flat), (x_meet + 4, flat - 0.1), (x_meet + 4, -101.0)], -56.0, 56.0)
    yi = P.PLATE_Y_OUT - P.NEW_T
    (_, zb), (y70, z70), (y80, z80) = P.BEVEL_OUT
    wall = [(yi, P.PLATE_Z_TOP), (P.PLATE_Y_OUT, P.PLATE_Z_TOP), (P.PLATE_Y_OUT, zb), (y70, z70), (y80, z80), (P.RIB_IN_Y, -82.0), (P.RIB_IN_Y, -75.0), (yi, zb)]
    rib = [(P.RIB_IN_Y, P.PLATE_Z_TOP), (yi + 0.5, P.PLATE_Z_TOP), (yi + 0.5, zb), (P.RIB_IN_Y, P.RIB_BOTTOM_Z)]
    pieces = [floor]
    for s in (1, -1):
        sy = lambda pts: [(s * y, z) for y, z in pts]  # noqa: E731
        pieces.append(extrude_yz(sy(wall), x0 - 1, P.REAR_WALL_X1))
        pieces += [extrude_yz(sy(rib), x - P.RIB_T / 2, x + P.RIB_T / 2) for x in P.REAR_RIB_XS]
        # 角撐：肋往下延伸接到底板（底板上面以下的料埋進底板、底下多出的被凸包裁掉）
        for x in P.REAR_RIB_XS:
            ft = _floor_top(x)
            g = [(P.RIB_IN_Y + 0.5, ft + P.REAR_GUSSET_H), (P.RIB_IN_Y + 0.5, -101.0), (P.REAR_GUSSET_Y_IN, -101.0), (P.REAR_GUSSET_Y_IN, ft - 0.3)]
            pieces.append(extrude_yz(sy(g), x - P.REAR_GUSSET_T / 2, x + P.REAR_GUSSET_T / 2))
        # 內角斜角：斜底板那段用兩端截面做凸包（跟著斜度走），平底板那段直接擠出
        (ya, ha), (yb, hb) = P.REAR_FILLET
        tri = lambda x: sy([(ya, _floor_top(x) + ha), (ya, _floor_top(x) - 4), (yb, _floor_top(x) - 4), (yb, _floor_top(x) + hb - 0.3)])  # noqa: E731
        xa, xb = P.REAR_BLOCK_X1 - 0.5, x_meet
        pieces.append((extrude_yz(tri(xa), xa, xa + 0.01) + extrude_yz(tri(xb), xb - 0.01, xb)).hull())
        pieces.append(extrude_yz(tri(xb), xb - 0.01, P.REAR_WALL_X1))
        if P.H_RIB:
            h = h_rib_plus_y(P.REAR_BLOCK_X1 - 0.5, P.REAR_WALL_X1)
            pieces.append(h if s > 0 else h.mirror([0, 1, 0]))
        pieces.append(box(x0 - 1, P.REAR_BLOCK_X1, s * P.REAR_BLOCK_Y_IN, s * (P.PLATE_Y_OUT - 1.0), -101.0, P.REAR_BLOCK_Z_TOP))
    clear = [box(x0_, x1_, s * y0_, s * y1_, z0_, z1_) for x0_, x1_, y0_, y1_, z0_, z1_ in [P.REAR_TRUNK_CLEAR] for s in (1, -1)]
    return subtract_all(union_all(pieces) ^ load("body_middle_bottom").hull(), clear)


def rear_holes() -> list[Manifold]:
    """鎖電池盒的孔：後面 Ø4 熱熔螺母段照上游，後面接 Ø2.8 自攻導孔一路穿過補強塊。"""
    x0 = P.REAR_X0
    out = []
    for y, z in P.REAR_SCREWS:
        out.append(cyl("x", (0, y, z), P.REAR_INSERT_D / 2, x0 - 1, x0 + P.REAR_INSERT_DEPTH))
        out.append(cyl("x", (0, y, z), P.REAR_PILOT_D / 2, x0, P.REAR_BLOCK_X1 + 1))
    return out


def build_body() -> Manifold:
    body = extend_front(load("body_middle_bottom")) + reinforcement() + front_wall() + rear_reinforcement()
    body = subtract_all(body, rear_holes())
    # 鎖胸板的 4 個孔（跟著前段往前移）：封板蓋到的那段照上游孔徑重新打通
    fx = front_x()
    body = subtract_all(body, [cyl("x", (0, y, z), P.CHEST_HOLE_D / 2, fx - P.FRONT_WALL_T - 0.1, fx + 1) for y, z in P.CHEST_SCREWS])
    return Manifold.compose([m for m in body.decompose() if m.volume() > 1.0])


def build_all() -> list[Part]:
    return [Part("body_middle_bottom_strong", build_body(), "PLA", 1, "和上游 body_middle_bottom 同方向放進切片軟體")]
