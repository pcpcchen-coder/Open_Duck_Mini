"""上游原樣保留、和胸板與上蓋的介面不變；側板加厚一倍、有肋條。"""

import pytest

from belly_cad import params as P
from belly_cad.geom import box, cyl
from belly_cad.parts import plate_x0, rib_xs
from belly_cad.upstream import load

SIDES = (1, -1)


def test_upstream_kept_entirely(body):
    """上游 body_middle_bottom 每一點都還在（只加料，不挖料）。"""
    assert (load("body_middle_bottom") - body).volume() < 0.5


def test_outside_unchanged_except_widening(body, result):
    """側板外面（含下緣斜邊）、外面（|y| > 55）、前面（x > 55，接胸板）、上面（z > 上緣，接上蓋）都沒有多出料。"""
    up = load("body_middle_bottom")
    for region in (box(-200, 200, P.PLATE_Y_OUT + 0.01, 100, -200, 100), box(-200, 200, -100, -P.PLATE_Y_OUT - 0.01, -200, 100),
                   box(P.PLATE_X1 + 0.01, 200, -100, 100, -200, 100), box(-200, 200, -100, 100, P.PLATE_Z_TOP + 0.01, 100)):
        assert ((body ^ region) - up).volume() < 0.5
    # 側板外面一層（離外表面 1 mm 內）不能比上游多料：外觀和原本一樣
    from belly_cad.parts import plate_x0

    for s in (1, -1):
        skin = box(P.PLATE_X0, P.PLATE_X1, s * (P.PLATE_Y_OUT - 1.0), s * (P.PLATE_Y_OUT + 1.0), -64.0, P.PLATE_Z_TOP)
        assert ((body ^ skin) - up).volume() < 0.5


@pytest.mark.parametrize("y,z", P.CHEST_SCREWS)
def test_chest_screw_holes_untouched(body, y, z):
    """鎖胸板的 4 個孔（前面 Ø4 熱熔螺母段）和上游一樣是空的（封板也打通）。"""
    hole = cyl("x", (0, y, z), 1.9, 49.5, P.PLATE_X1 + 0.5)
    assert (body ^ hole).volume() < 0.05
    assert (load("body_middle_bottom") ^ hole).volume() < 0.05


@pytest.mark.parametrize("s", SIDES)
def test_plate_doubled(body, s):
    """側板厚度 3 → 6 mm（往內長）；寬度照版本。"""
    x0 = plate_x0()
    for z in (-30.0, -45.0):
        for x in (x0 + 0.6, P.PLATE_X1 - 8.0):
            if any(abs(x - r) < P.RIB_T for r in rib_xs()):
                continue
            solid = box(x - 0.3, x + 0.3, s * (P.PLATE_Y_OUT - P.NEW_T + 0.2), s * (P.PLATE_Y_OUT - 0.2), z - 0.3, z + 0.3)
            assert (body ^ solid).volume() > 0.95 * solid.volume(), f"x={x} z={z}"
            inside = box(x - 0.3, x + 0.3, s * (P.PLATE_Y_OUT - P.NEW_T - 2.0), s * (P.PLATE_Y_OUT - P.NEW_T - 0.3), z - 0.3, z + 0.3)
            assert (body ^ inside).volume() < 0.01, "肋以外不能更厚"
    behind = box(x0 - 2.0, x0 - 0.2, s * 50, s * 54, -45, -30)
    assert (body ^ behind).volume() < 0.01, "側板後緣在版本規定的位置"


@pytest.mark.parametrize("s", SIDES)
def test_ribs_full_height(body, s):
    """每片側板兩條肋，和側板成 90°，從底斜邊一路到上緣。"""
    y = s * (P.RIB_IN_Y + 1.0)
    for x in rib_xs():
        for z in (P.PLATE_Z_TOP - 1.0, -40.0, -65.0):
            probe = box(x - 0.8, x + 0.8, y - 0.5, y + 0.5, z - 0.5, z + 0.5)
            assert (body ^ probe).volume() > 0.9 * probe.volume(), f"x={x} z={z}"


def test_front_closed(body):
    """正面（接胸板那面）兩片側板之間整片封起來，前面平貼 x = 55。"""
    for y in (-35.0, -10.0, 0.0, 10.0, 35.0):
        for z in (-20.0, -40.0, -60.0, -80.0):
            probe = box(P.PLATE_X1 - P.FRONT_WALL_T + 0.3, P.PLATE_X1 - 0.3, y - 0.5, y + 0.5, z - 0.5, z + 0.5)
            assert (body ^ probe).volume() > 0.95 * probe.volume(), f"y={y} z={z} 沒封"
    assert (load("body_middle_bottom") ^ box(52.3, 54.7, -1, 1, -50, -40)).volume() < 0.01, "上游這裡本來是空的"
