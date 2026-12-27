"""外形：圓筒＋圓頂的輪廓、頭頂圓頂圈、碰撞檢查用的實心外形。"""

from __future__ import annotations

from functools import lru_cache

import numpy as np
from manifold3d import CrossSection

from . import params as P
from .deps import BC, BP, Manifold, box, cyl, hp


@lru_cache(maxsize=None)
def outer(inset: float = 0.0) -> Manifold:
    """圓筒＋圓頂（實心，還沒切前後與斜肩）。inset 是往內縮。"""
    r, z0, h = P.RADIUS - inset, P.Z0 + inset, P.DOME_Z1 - P.DOME_Z0 - inset
    t = np.linspace(0, np.pi / 2, 31)
    c = P.CHAMFER - 0.41 * inset  # 平行往內退的倒角
    prof = [(0, z0), (r - c, z0), (r, z0 + c)] + [(r * np.cos(a), P.DOME_Z0 + h * np.sin(a)) for a in t[:-1]] + [(0, P.DOME_Z0 + h)]
    return Manifold.revolve(CrossSection([prof]), 240).translate([P.AXIS_X, 0, 0])


def cut_planes(m: Manifold, inset: float = 0.0, rear: float = 0.0) -> Manifold:
    """切出前緣、後緣與斜肩。rear > 0 表示後面不留壁。"""
    m = m.trim_by_plane([-1, 0, 0], -(P.SIDE_X1 - inset)).trim_by_plane([1, 0, 0], P.SIDE_X0 - rear)
    (xa, za), (xb, zb) = P.SHOULDER_A, P.SHOULDER_B
    n = np.array([za - zb, 0.0, xb - xa]) / np.hypot(za - zb, xb - xa)
    return m.trim_by_plane((-n).tolist(), float(-(n @ np.array([xa, 0, za]) - inset)))


def keepout() -> Manifold:
    """機身、骨盆架、支撐座占的空間（和箱型外殼同一組數字）。"""
    w = BP.BODY_HALF_W + BP.BODY_GAP
    return box(-400, 400, -w, w, 0, 400) + box(*BP.HIP_X, -BP.HIP_HALF_W, BP.HIP_HALF_W, 0, BP.HIP_TOP_Z)


@lru_cache(maxsize=None)
def belly_solid(inset: float = 0.0) -> Manifold:
    """圓肚的實心外形：同一個圓筒在前緣之前的那一段。"""
    r, z0, z1, e = P.RADIUS - inset, P.Z0 + inset, P.BELLY_Z1 - inset, P.BELLY_EDGE
    c = P.CHAMFER - 0.41 * inset
    prof = [(0, z0), (r - c, z0), (r, z0 + c), (r, z1 - e), (r - e, z1), (0, z1)]
    m = Manifold.revolve(CrossSection([prof]), 240).translate([P.AXIS_X, 0, 0])
    return m.trim_by_plane([1, 0, 0], P.SIDE_X1)


# ------------------------------------------------------------------ 頭
@lru_cache(maxsize=1)
def _head_outline() -> np.ndarray:
    """頭頂外緣（含前面板與後艙蓋）的凸輪廓。"""
    pts = []
    for k in ("head_body", "head_front_panel", "head_rear_hatch"):
        for poly in BC.head_solids()[k].slice(hp().Z_TOP - 0.3).to_polygons():
            pts.append(np.asarray(poly))
    return np.asarray(CrossSection.hull_points(np.vstack(pts)).to_polygons()[0])


def _cap(z1: float, r_top: float, inset: float) -> Manifold:
    """從頭頂外緣長到半徑 r_top 的圓（中心在麥克風）的圓頂，剖面是四分之一橢圓。"""
    H = hp()
    c = np.array([H.MIC_X, H.MIC_Y])
    ol = _head_outline() - c
    ang = np.linspace(0, 2 * np.pi, 97)[:-1]
    # 輪廓在每個角度的半徑
    a, b = ol, np.roll(ol, -1, 0)
    rad = []
    for t in ang:
        d = np.array([np.cos(t), np.sin(t)])
        den = d[0] * (b - a)[:, 1] - d[1] * (b - a)[:, 0]
        with np.errstate(divide="ignore", invalid="ignore"):
            s = (a[:, 0] * (b - a)[:, 1] - a[:, 1] * (b - a)[:, 0]) / den
            u = (a[:, 0] * d[1] - a[:, 1] * d[0]) / den
        ok = (s > 0) & (u >= -1e-9) & (u <= 1 + 1e-9)
        rad.append(s[ok].max())
    rad = np.array(rad) - inset
    pts = []
    for f in np.linspace(0, np.pi / 2, 9):
        r = r_top + (rad - r_top) * np.cos(f)
        z = P.CROWN_Z0 + (z1 - inset - P.CROWN_Z0) * np.sin(f)
        pts.append(np.column_stack([c[0] + r * np.cos(ang), c[1] + r * np.sin(ang), np.full(len(r), z)]))
    return Manifold.hull_points(np.vstack(pts))


@lru_cache(maxsize=None)
def crown() -> Manifold:
    """頭頂圓頂圈：低矮、鏤空，中間讓出麥克風。4 個鎖耳用頭上現有的螺絲。"""
    H = hp()
    from head_cad.parts import front_screw_y, rear_screw_y

    w, big = P.CROWN_WALL, 400.0
    bore = lambda r: cyl("z", (H.MIC_X, H.MIC_Y, 0), r, 0, big, 128)  # noqa: E731
    solid = _cap(P.CROWN_Z1, P.CROWN_R, 0.0)
    skin = solid - _cap(P.CROWN_Z1, P.CROWN_R, w) - bore(P.CROWN_R)
    # 留下外圈、內圈與放射肋，其他鏤空
    rim = skin ^ box(-big, big, -big, big, 0, P.CROWN_Z0 + P.CROWN_RIM)
    rim += skin ^ bore(P.CROWN_R + P.CROWN_RIM)
    spokes = Manifold()
    for i in range(P.CROWN_SPOKES):
        t = 360.0 * (i + 0.5) / P.CROWN_SPOKES
        spokes += box(0, big, -P.CROWN_SPOKE_W / 2, P.CROWN_SPOKE_W / 2, 0, big).rotate([0, 0, t]).translate([H.MIC_X, H.MIC_Y, 0])
    m = rim + (skin ^ spokes)
    xf, xr = H.FRONT_X + H.PANEL_T, H.REAR_X - H.HATCH_T
    for x, sx, ys, zs in ((xf, 1, front_screw_y(), H.PANEL_SCREW_Z[1]), (xr, -1, rear_screw_y(), H.HATCH_SCREW_Z[1])):
        x0, x1 = sorted((x + sx * 0.02, x + sx * P.TAB_T))
        for s in (1, -1):
            y = s * ys
            tab = Manifold.batch_hull([cyl("x", (0, y, zs), P.TAB_W / 2, x0, x1, 32), box(x0, x1, y - P.TAB_W / 2, y + P.TAB_W / 2, P.CROWN_Z0, P.CROWN_Z0 + 1.5)])
            root = box(min(x0, x - sx * 3), max(x1, x - sx * 3), y - P.TAB_W / 2, y + P.TAB_W / 2, P.CROWN_Z0, P.CROWN_Z0 + 1.5)
            m += tab + root
            r0, r1 = BP.M3_CLEAR / 2, BP.M3_CSK_D / 2
            cone = Manifold.cylinder(BP.M3_CSK_H + 0.2, r0, r1 + 0.18, 48).rotate([0, 90 * sx, 0]).translate([x + sx * (P.TAB_T - BP.M3_CSK_H), y, zs])
            m -= cyl("x", (0, y, zs), r0, x0 - 1, x1 + 1, 32) + cone
    return m


@lru_cache(maxsize=None)
def full_dome() -> Manifold:
    """對照：連麥克風一起蓋住的整顆圓頂，只用來比重量，不建議。"""
    return _cap(P.FULL_Z1, 0.0, 0.0) - _cap(P.FULL_Z1, 0.0, P.FULL_WALL).translate([0, 0, -0.01])


def body_parts() -> dict[str, Manifold]:
    from .parts import placed

    return placed()


def envelope() -> Manifold:
    """碰撞檢查用的實心外形（側殼與圓肚內部當成滿的）。弧面簡化到 0.2 mm 以內，檢查才不會太慢。"""
    return ((cut_planes(outer()) - keepout()) + belly_solid()).simplify(0.2)
