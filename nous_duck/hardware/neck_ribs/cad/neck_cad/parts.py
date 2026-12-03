"""三種頸部連接件：上游原件（唯讀）＋外側肋條。"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from manifold3d import Manifold

from . import params as P
from .geom import box, cyl, extrude_xz, union_all
from .upstream import load


@dataclass
class Part:
    key: str  # 上游檔名
    body: str  # robot.xml 的 body
    ribs: Manifold
    note: str

    @property
    def upstream(self) -> Manifold:
        return load(self.key)

    @property
    def solid(self) -> Manifold:
        out = self.upstream + self.ribs
        pieces = [p for p in out.decompose() if p.volume() > 1.0]
        return Manifold.compose(pieces) if len(pieces) > 1 else pieces[0]

    def printable(self) -> Manifold:
        """和上游 STL 同座標、同方向輸出（切片軟體裡自己轉成要的列印方向）。"""
        return self.solid


def edge_x(name: str, z: float) -> tuple[float, float]:
    """上游側板在高度 z 的左右邊緣（x）。"""
    xs = np.vstack([np.asarray(p) for p in load(name).slice(z).to_polygons()])[:, 0]
    return float(xs.min()), float(xs.max())


def _rib_hull(pts_base, pts_top) -> Manifold:
    return Manifold.hull_points([list(map(float, p)) for p in (*pts_base, *pts_top)])


def neck_ribs(name: str) -> Manifold:
    """外側板面三條直肋：沿兩條斜邊各一條，中間一條；兩端 45° 收尾。肋高受 body_middle_top 開口限制（params）。"""
    face, s = P.NECK_SHEETS[name]
    h = P.NECK_RIB_H[name]
    y0, y1 = face - s * P.FUSE, face + s * h
    z0, z1 = P.NECK_EDGE_Z
    ribs = []
    for side in (0, 1):
        def strip(z, y):
            lo, hi = edge_x(name, z)
            x = (lo, lo + P.RIB_W) if side == 0 else (hi - P.RIB_W, hi)
            return [(x[0], y, z), (x[1], y, z)]

        base = strip(z0, y0) + strip(z1, y0)
        top = strip(z0 + h, y1) + strip(z1 - h, y1)
        ribs.append(_rib_hull(base, top))
    cz0, cz1 = P.NECK_CENTER_Z
    cx0, cx1 = P.NECK_CENTER_X - P.RIB_W / 2, P.NECK_CENTER_X + P.RIB_W / 2
    base = [(x, y0, z) for x in (cx0, cx1) for z in (cz0, cz1)]
    top = [(x, y1, z) for x in (cx0, cx1) for z in (cz0 + h, cz1 - h)]
    ribs.append(_rib_hull(base, top))
    return union_all(ribs)


def hpy_ribs() -> Manifold:
    """C 形架直立牆背面兩條邊緣肋（牆＋肋變成槽形），上臂與牆的轉角加三角補強。"""
    x_in, x_out = P.HPY_WALL_X + P.FUSE, P.HPY_WALL_X - P.RIB_H
    z0, z1 = P.HPY_WALL_Z
    hy = P.HPY_WALL_HALF_Y
    ribs = [
        box(x_out, x_in, hy - P.RIB_W, hy, z0, z1),
        box(x_out, x_in, -hy, -hy + P.RIB_W, z0, z1),
    ]
    zt = z1 - P.FUSE
    gusset = extrude_xz([(x_out, zt), (P.HPY_TOP_GUSSET_X1, zt), (x_out, P.HPY_TOP_GUSSET_Z1)], -hy, hy)
    ax, ay = P.HPY_YAW_AXIS_XY
    keep = cyl("z", (ax, ay, 0), P.HPY_MAX_R, z0 - 5, P.HPY_TOP_GUSSET_Z1 + 5, seg=256)
    return union_all(ribs + [gusset]) ^ keep


def hyr_ribs() -> Manifold:
    """側擺舵盤立牆的左右兩側各一片三角補強，坐在底環上、貼著立牆側面（x 55.1～58.5 那段）。"""
    hy = P.HYR_WALL_HALF_Y - P.FUSE
    zb = P.HYR_RING_TOP - P.FUSE
    prof = [
        (P.HYR_GUSSET_X0, zb),
        (P.HYR_GUSSET_X1, zb),
        (P.HYR_GUSSET_X1, P.HYR_GUSSET_TOP_Z),
    ]
    t = P.HYR_GUSSET_T
    return union_all([extrude_xz(prof, hy, hy + t + P.FUSE), extrude_xz(prof, -hy - t - P.FUSE, -hy)])


def build_all() -> list[Part]:
    return [
        Part("neck_left_sheet", "neck_pitch_assembly", neck_ribs("neck_left_sheet"), "外側三條直肋（高 {:.1f} mm）；平放印時內側朝下、下段要開支撐".format(P.NECK_RIB_H["neck_left_sheet"])),
        Part("neck_right_sheet", "neck_pitch_assembly", neck_ribs("neck_right_sheet"), "外側三條直肋（高 {:.1f} mm）；平放印時內側朝下、下段要開支撐".format(P.NECK_RIB_H["neck_right_sheet"])),
        Part("head_pitch_to_yaw", "head_pitch_to_yaw", hpy_ribs(), "C 形牆背面兩條肋＋上臂轉角補強；照上游方向側躺印不用支撐"),
        Part("head_yaw_to_roll", "neck_yaw_assembly", hyr_ribs(), "側擺立牆兩側三角補強；底環朝下印不用支撐"),
    ]
