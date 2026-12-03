"""上游原件一點都不少、肋只長在外側、不蓋到螺絲孔、最弱的截面真的變硬（驗證層級＝幾何）。"""

import numpy as np
import pytest
from manifold3d import Manifold

from neck_cad import params as P
from neck_cad.geom import box, cyl

TOL = 0.05  # mm³


def test_upstream_untouched(parts):
    """加肋只加料：上游原件每一處都還在（孔、舵盤面、舵機鎖點都沒動）。"""
    for p in parts.values():
        assert (p.upstream - p.solid).volume() < TOL, p.key


def test_upstream_faces_measured(parts):
    """params 裡的板面位置和上游網格一致（上游改了這裡會失敗）。"""
    for name, (face, s) in P.NECK_SHEETS.items():
        y0, y1 = np.array(parts[name].upstream.bounding_box()).reshape(2, 3)[:, 1]
        assert (y1 if s > 0 else y0) == pytest.approx(face, abs=0.05), name
    hx0 = parts["head_pitch_to_yaw"].upstream.bounding_box()[0]
    assert hx0 == pytest.approx(P.HPY_WALL_X, abs=0.05)
    hyr = parts["head_yaw_to_roll"].upstream
    assert hyr.bounding_box()[3] == pytest.approx(P.HYR_WALL_X[1], abs=0.05)
    wall = hyr ^ box(P.HYR_WALL_X[0] + 0.5, P.HYR_WALL_X[1], -30, 30, 115, 145)
    wy = np.array(wall.bounding_box()).reshape(2, 3)[:, 1]
    assert wy == pytest.approx([-P.HYR_WALL_HALF_Y, P.HYR_WALL_HALF_Y], abs=0.1)


def test_ribs_only_on_outer_side(parts):
    """新加的料只在外側、不超過肋高（用體積判斷；布林運算會在網格裡留下零體積的頂點，包圍盒不準）。"""
    B = 500.0
    for name, (face, s) in P.NECK_SHEETS.items():
        ribs = parts[name].solid - parts[name].upstream
        inner = face - s * (P.FUSE + 0.01)
        outer = face + s * (P.NECK_RIB_H[name] + 0.01)
        for y0, y1 in ((inner, inner - s * B), (outer, outer + s * B)):
            assert (ribs ^ box(-B, B, y0, y1, -B, B)).volume() < TOL, name
    ribs = parts["head_pitch_to_yaw"].solid - parts["head_pitch_to_yaw"].upstream
    assert (ribs ^ box(-B, P.HPY_WALL_X - P.RIB_H - 0.01, -B, B, -B, B)).volume() < TOL
    assert (ribs ^ box(P.HPY_TOP_GUSSET_X1 + 0.01, B, -B, B, -B, B)).volume() < TOL
    ribs = parts["head_yaw_to_roll"].solid - parts["head_yaw_to_roll"].upstream
    # 補強片在立牆兩側（|y| ≥ 12.2），不擋立牆中間的舵盤；也不超出立牆外緣 x 61
    assert (ribs ^ box(-B, B, -P.HYR_WALL_HALF_Y + 0.3, P.HYR_WALL_HALF_Y - 0.3, -B, B)).volume() < TOL
    assert (ribs ^ box(P.HYR_WALL_X[1] + 0.01, B, -B, B, -B, B)).volume() < TOL
    lim = P.HYR_WALL_HALF_Y + P.HYR_GUSSET_T + 0.01
    assert (ribs ^ (box(-B, B, lim, B, -B, B) + box(-B, B, -B, -lim, -B, B))).volume() < TOL


def _keepouts():
    r = P.SCREW_HEAD_R
    out = {}
    for name, (face, s) in P.NECK_SHEETS.items():
        holes = P.NECK_HORN_HOLES + P.NECK_SERVO_HOLES[name]
        out[name] = [cyl("y", (x, 0, z), r, face - 1, face + s * 10) if s > 0 else cyl("y", (x, 0, z), r, face - 10, face + 1) for x, z in holes]
    out["head_pitch_to_yaw"] = [cyl("z", (x, y, 0), r, 140, 170) for x, y in P.HPY_HORN_HOLES] + [cyl("z", (x, y, 0), r, 95, 112) for x, y in P.HPY_HORN_HOLES]
    out["head_yaw_to_roll"] = [cyl("x", (0, y, z), r, 50, 70) for y, z in P.HYR_HORN_HOLES]
    return out


def test_screw_heads_stay_clear(parts):
    """每顆舵盤／舵機螺絲的螺絲頭周圍（半徑 3.25 mm）沒有新加的料。"""
    for name, cutters in _keepouts().items():
        ribs = parts[name].solid - parts[name].upstream
        for c in cutters:
            assert (ribs ^ c).volume() < TOL, name


def _bending_I(m: Manifold, z: float, axis: int, clip=None) -> float:
    """在高度 z 的水平截面（可先用 clip 只取一段），往 axis（0＝x、1＝y）方向彎曲的面積慣性矩（mm⁴）。"""
    if clip is not None:
        m = m ^ box(*clip)
    A = S = Q = 0.0
    for poly in m.slice(z).to_polygons():
        p = np.asarray(poly)
        u, un = p[:, axis], np.roll(p[:, axis], -1)
        w, wn = p[:, 1 - axis], np.roll(p[:, 1 - axis], -1)
        cr = (u * wn - un * w) if axis == 0 else (w * un - wn * u)
        A += cr.sum() / 2
        S += ((u + un) * cr).sum() / 6
        Q += ((u * u + u * un + un * un) * cr).sum() / 12
    return Q - S * S / A


#: (零件, 截面高度 z, 彎曲方向的座標軸, 只取哪一段, 至少變硬幾倍)
#: 實際算出來（mm⁴）：左側板 z 34 113 → 約 150（肋只能 1.0 mm）；右側板 117 → 約 245（2.5 mm）；
#: C 形牆 114 → 266；側擺立牆根部 282 → 1270
STIFFER = [
    ("neck_left_sheet", 34.0, 1, None, 1.3),  # 舵盤正上方、板厚只有 4 mm 那段，板子往外彎
    ("neck_right_sheet", 34.0, 1, None, 2.0),
    ("head_pitch_to_yaw", 130.0, 0, None, 2.2),  # C 形牆前後彎
    ("head_yaw_to_roll", 118.0, 0, (40, 70, -30, 30, 100, 160), 4.0),  # 側擺立牆根部前後彎（不算後面的軸座）
]


@pytest.mark.parametrize("name,z,axis,clip,ratio", STIFFER, ids=[s[0] for s in STIFFER])
def test_weak_section_stiffer(parts, name, z, axis, clip, ratio):
    old = _bending_I(parts[name].upstream, z, axis, clip)
    new = _bending_I(parts[name].solid, z, axis, clip)
    assert new >= ratio * old, (name, round(old), round(new))


def test_neck_ribs_clear_body_slot(parts):
    """脖子穿過 body_middle_top 上板的長方孔：先從上游網格量孔的側牆，再確認肋離側牆至少 NECK_SLOT_CLEAR。"""
    from neck_cad import kinematics as K

    dk = K.duck()
    dk.set_pose()
    for name, (face, s) in P.NECK_SHEETS.items():
        top = [K.solid(v, f) for b, n, v, f in dk.others(name, "neck_pitch_assembly") if n == "body_middle_top"][0]
        wall = top ^ box(0, 40, -40 if s < 0 else 0, 40 if s > 0 else 0, 35, 45)
        wy = np.array(wall.bounding_box()).reshape(2, 3)[:, 1]
        measured = wy[0] if s > 0 else wy[1]
        assert measured == pytest.approx(P.NECK_SLOT_WALL_Y[name], abs=0.1), name
        ribs = parts[name].solid - parts[name].upstream
        lim = measured - s * P.NECK_SLOT_CLEAR
        far = box(-100, 100, lim, lim + s * 100, -100, 200)
        assert (ribs ^ far).volume() < TOL, name
