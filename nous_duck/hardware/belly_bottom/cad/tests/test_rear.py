"""後段（接電池盒那頭）補強：使用者 2026-12-06 實機在後段斜底板的轉折線斷掉（README §3.3）。"""

import pytest

from belly_cad import params as P
from belly_cad.geom import box, cyl
from belly_cad.parts import _floor_top, rear_floor_top
from belly_cad.upstream import load

SIDES = (1, -1)


def _solid(body, probe, frac=0.97):
    return (body ^ probe).volume() > frac * probe.volume()


def z_out(x: float) -> float:
    (xa, za), (xb, zb) = P.REAR_FLOOR_OUT
    return za + (zb - za) * (x - xa) / (xb - xa)


def test_upstream_rear_floor_was_thin():
    """上游後段斜板只有約 3 mm 厚（垂直量），在 x ≈ −62 和平底板接成內角——就是斷的地方。"""
    up = load("body_middle_bottom")
    x = -75.0
    assert not _solid(up, box(x - 0.3, x + 0.3, -1, 1, z_out(x) + 3.5, z_out(x) + 4.0), 0.1)


@pytest.mark.parametrize("x", [-93.0, -85.0, -75.0, -65.0, -62.0, -55.0])
@pytest.mark.parametrize("y", [-30.0, 0.0, 30.0])
def test_rear_floor_thickened(body, x, y):
    """後段斜底板整段加厚到 7 mm（垂直量），一直接到平底板；轉折線（x ≈ −62）也包在裡面。"""
    probe = box(x - 0.3, x + 0.3, y - 0.3, y + 0.3, z_out(x) + 0.3, z_out(x) + P.REAR_FLOOR_T - 0.3)
    assert _solid(body, probe), f"x={x} y={y}"
    assert rear_floor_top(-62.0) > -88.8 + 3.0, "轉折處比平底板上面再高 3 mm 以上（內角變鈍）"


@pytest.mark.parametrize("y,z", P.REAR_SCREWS)
def test_rear_screw_hole_deeper(body, y, z):
    """鎖電池盒的孔：Ø4 熱熔螺母段照上游 6 mm，後面接 Ø2.8 自攻導孔，總深 7 → 15 mm；孔外一圈有料。"""
    x0 = P.REAR_X0
    assert (body ^ cyl("x", (0, y, z), 1.9, x0 - 0.5, x0 + P.REAR_INSERT_DEPTH - 0.2)).volume() < 0.05
    assert (body ^ cyl("x", (0, y, z), 1.3, x0, P.REAR_BLOCK_X1 + 0.5)).volume() < 0.05, "導孔要一路通到補強塊前面"
    depth = P.REAR_BLOCK_X1 - x0
    assert depth >= 15.0
    ring = cyl("x", (0, y, z), 4.0, x0 + P.REAR_INSERT_DEPTH + 0.5, P.REAR_BLOCK_X1 - 0.5) - cyl("x", (0, y, z), 1.6, x0, P.REAR_BLOCK_X1)
    assert _solid(body, ring), "導孔外面要有料（螺絲咬得住）"


@pytest.mark.parametrize("s", SIDES)
def test_rear_bosses_joined_down_to_floor(body, s):
    """同一側兩顆鎖孔連成一整塊，往下一路接到底板、往外接側牆（中間、下面都沒有空）。"""
    y0 = s * (P.REAR_BLOCK_Y_IN + 0.5)
    # 下段從接電池盒那面就開始實心（使用者追問後取消讓腿的角落），往外只量到 |y| 46（再外面是斜邊外面）
    for x0, x1, y1, z0, z1 in ((P.REAR_X0 + 3.0, P.REAR_BLOCK_X1 - 1.0, P.PLATE_Y_OUT - 0.5, -58.0, -27.0), (P.REAR_X0 + 0.5, P.REAR_BLOCK_X1 - 1.0, 46.0, -78.0, -66.0)):
        probe = box(x0, x1, y0, s * y1, z0, z1)
        hole = cyl("x", (0, s * 45.0, -62.03), 2.1, x0 - 1, x1 + 1)
        assert _solid(body, probe - hole), f"z {z0}～{z1}"


@pytest.mark.parametrize("s", SIDES)
def test_rear_walls_thick_with_ribs(body, s):
    """後段側牆和前方側板一樣加厚到 6 mm，每片 2 條肋從下到上；肋和補強塊以外不更厚。"""
    for x in (-72.0, -57.0, P.REAR_WALL_X1 - 1.0):
        for z in (-30.0, -45.0):
            solid = box(x - 0.3, x + 0.3, s * (P.PLATE_Y_OUT - P.NEW_T + 0.2), s * (P.PLATE_Y_OUT - 0.2), z - 0.3, z + 0.3)
            assert _solid(body, solid, 0.95), f"x={x} z={z}"
            inside = box(x - 0.3, x + 0.3, s * (P.PLATE_Y_OUT - P.NEW_T - 2.0), s * (P.PLATE_Y_OUT - P.NEW_T - 0.3), z - 0.3, z + 0.3)
            if not (P.H_RIB and P.H_RIB_Z - 9.0 < z < P.H_RIB_Z + 2.0):
                assert (body ^ inside).volume() < 0.01
    for x in P.REAR_RIB_XS:
        for z in (P.PLATE_Z_TOP - 1.0, -40.0, -65.0):
            probe = box(x - 0.8, x + 0.8, s * (P.RIB_IN_Y + 0.5), s * (P.RIB_IN_Y + 1.5), z - 0.5, z + 0.5)
            assert _solid(body, probe, 0.9), f"肋 x={x} z={z}"


@pytest.mark.parametrize("s", SIDES)
@pytest.mark.parametrize("x", P.REAR_RIB_XS)
def test_rear_ribs_gusseted_down_to_floor(body, s, x):
    """使用者第二次（2026-12-06）：斷在側板接底板的內角 → 每條肋往下延伸成角撐，一路接到底板上面 |y| 22。"""
    ft = _floor_top(x)
    t = P.REAR_GUSSET_T / 2 - 0.3
    for y, z in [(42.0, ft + 20.0), (35.0, ft + 10.0), (26.0, ft + 2.0)]:
        probe = box(x - t, x + t, s * (y - 0.3), s * (y + 0.3), z - 0.3, z + 0.3)
        assert _solid(body, probe), f"x={x} y={s * y} z={z:.1f}"


@pytest.mark.parametrize("s", SIDES)
@pytest.mark.parametrize("x", [-77.0, -70.0, -57.0, -45.0, -40.0])
def test_rear_wall_floor_corner_filleted(body, s, x):
    """側板接底板的內角整條加斜角：角落 (|y| 40, 底板上面＋3) 是實心，不再是直角內角。"""
    ft = _floor_top(x)
    probe = box(x - 0.3, x + 0.3, s * 39.7, s * 40.3, ft + 2.7, ft + 3.3)
    assert _solid(body, probe), f"x={x}"
    assert not _solid(load("body_middle_bottom"), probe, 0.1) or x > -50, "上游在斜板段這裡是空的"


def test_rear_face_flat_for_battery_box(body):
    """接電池盒的面（x = −95）還是平的：沒有東西凸出去，電池盒照樣貼上來。"""
    assert body.bounding_box()[0] == pytest.approx(P.REAR_X0, abs=1e-3)
