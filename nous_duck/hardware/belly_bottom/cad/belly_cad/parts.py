"""補強後的肚子底殼：上游 `body_middle_bottom` 原樣保留，前方兩片側板加厚、加肋，正面封起來（_wide3 另外往後加寬）。"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from manifold3d import Manifold

from . import params as P
from .geom import cyl, extrude_yz, subtract_all, union_all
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


def reinforcement() -> Manifold:
    s = _side_plus_y()
    return s + s.mirror([0, 1, 0])


def front_wall() -> Manifold:
    """正面封板：兩片側板之間、接胸板那面整片封起來（前面平貼胸板）。"""
    half = P.FRONT_WALL_HALF
    pts = half + [(-y, z) for y, z in reversed(half)]
    return extrude_yz(pts, front_x() - P.FRONT_WALL_T, front_x())


def build_body() -> Manifold:
    body = extend_front(load("body_middle_bottom")) + reinforcement() + front_wall()
    # 鎖胸板的 4 個孔（跟著前段往前移）：封板蓋到的那段照上游孔徑重新打通
    fx = front_x()
    body = subtract_all(body, [cyl("x", (0, y, z), P.CHEST_HOLE_D / 2, fx - P.FRONT_WALL_T - 0.1, fx + 1) for y, z in P.CHEST_SCREWS])
    return Manifold.compose([m for m in body.decompose() if m.volume() > 1.0])


def build_all() -> list[Part]:
    return [Part("body_middle_bottom_strong", build_body(), "PLA", 1, "和上游 body_middle_bottom 同方向放進切片軟體")]
