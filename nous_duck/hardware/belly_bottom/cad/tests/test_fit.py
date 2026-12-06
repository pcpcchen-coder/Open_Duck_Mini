"""上游原樣保留（前段整塊往前移 10 mm）、胸板介面照舊；側板加厚一倍、有肋條；正面封起來。"""

import pytest

from belly_cad import params as P
from belly_cad.geom import box, cyl
from belly_cad.parts import extend_front, front_x, plate_x0, rib_xs
from belly_cad.upstream import load

SIDES = (1, -1)


@pytest.fixture(scope="module")
def up_ext():
    return extend_front(load("body_middle_bottom"))


def test_upstream_kept_entirely(body, up_ext):
    """切口後面的上游原樣；前段往前移後也每一點都在（只加料，不挖料）。"""
    up = load("body_middle_bottom")
    rear = box(-200, P.EXTEND_SPLIT_X, -100, 100, -200, 100)
    # 鎖電池盒的 Ø4 熱熔螺母段照上游孔徑重新打（只差圓柱的多邊形細分）
    inserts = [cyl("x", (0, y, z), P.REAR_INSERT_D / 2 + 0.1, P.REAR_X0 - 1, P.REAR_X0 + P.REAR_INSERT_DEPTH + 0.1) for y, z in P.REAR_SCREWS]
    keep = (up ^ rear) - inserts[0] - inserts[1] - inserts[2] - inserts[3]
    assert (keep - body).volume() < 0.5
    assert (up_ext - body - inserts[0] - inserts[1] - inserts[2] - inserts[3]).volume() < 0.5


def test_extended_10mm_including_side_plates(body):
    """往前延伸 10 mm：正面在 x = 65；兩片側板也跟著加寬（不是只加長底板）。"""
    assert front_x() == pytest.approx(P.PLATE_X1 + 10.0)
    assert body.bounding_box()[3] == pytest.approx(front_x(), abs=1e-3)
    for s in SIDES:
        for x in (P.EXTEND_SPLIT_X + 1.0, P.EXTEND_SPLIT_X + 5.0, P.EXTEND_SPLIT_X + 9.0):
            if any(abs(x - r) < P.RIB_T for r in rib_xs()):
                continue
            probe = box(x - 0.3, x + 0.3, s * (P.PLATE_Y_OUT - 2.5), s * (P.PLATE_Y_OUT - 0.5), -50, -30)
            assert (body ^ probe).volume() > 0.95 * probe.volume(), f"x={x} 側板沒有跟著加寬"


def test_outside_unchanged(body, up_ext):
    """外面（|y| > 55）、前面（正面以外，接胸板）、上面（接上蓋）沒有多料；側板外表面和上游一樣。"""
    fx = front_x()
    for region in (box(-200, 200, P.PLATE_Y_OUT + 0.01, 100, -200, 100), box(-200, 200, -100, -P.PLATE_Y_OUT - 0.01, -200, 100),
                   box(fx + 0.01, 300, -100, 100, -200, 100), box(-200, 200, -100, 100, P.PLATE_Z_TOP + 0.01, 100)):
        assert ((body ^ region) - up_ext).volume() < 0.5
    for s in SIDES:
        skin = box(P.PLATE_X0, fx, s * (P.PLATE_Y_OUT - 1.0), s * (P.PLATE_Y_OUT + 1.0), -64.0, P.PLATE_Z_TOP)
        assert ((body ^ skin) - up_ext).volume() < 0.5
    # 新加的料全部在上游外形（凸包）裡面：底下、後面（接電池盒）、斜邊外面都沒有多
    assert (body - up_ext.hull()).volume() < 0.5


@pytest.mark.parametrize("y,z", P.CHEST_SCREWS)
def test_chest_screw_holes_moved_with_front(body, y, z):
    """鎖胸板的 4 個孔跟著正面往前移，前段 Ø4 熱熔螺母段是空的。"""
    fx = front_x()
    hole = cyl("x", (0, y, z), 1.9, fx - 5.5, fx + 0.5)
    assert (body ^ hole).volume() < 0.05
    ring = cyl("x", (0, y, z), 3.5, fx - 5.0, fx - 0.5) - cyl("x", (0, y, z), 2.3, fx - 5.0, fx - 0.5)
    assert (body ^ ring).volume() > 0.9 * ring.volume(), "孔外面要有料（熱熔螺母咬得住）"


def test_chest_plate_fits_moved_forward(body):
    """上游胸板 body_front 不用改，往前移 10 mm 剛好貼在新的正面、不重疊。"""
    chest = load("body_front").translate([P.FRONT_EXTEND_MM, 0, 0])
    assert chest.bounding_box()[0] == pytest.approx(front_x(), abs=1e-3)
    assert (body ^ chest).volume() < 0.05


@pytest.mark.parametrize("s", SIDES)
def test_plate_doubled(body, s):
    """側板厚度 3 → 6 mm（往內長）。"""
    x0 = plate_x0()
    for z in (-30.0, -45.0):
        for x in (x0 + 0.6, front_x() - 8.0, P.EXTEND_SPLIT_X + 5.0):
            if any(abs(x - r) < P.RIB_T for r in rib_xs()):
                continue
            solid = box(x - 0.3, x + 0.3, s * (P.PLATE_Y_OUT - P.NEW_T + 0.2), s * (P.PLATE_Y_OUT - 0.2), z - 0.3, z + 0.3)
            assert (body ^ solid).volume() > 0.95 * solid.volume(), f"x={x} z={z}"
            inside = box(x - 0.3, x + 0.3, s * (P.PLATE_Y_OUT - P.NEW_T - 2.0), s * (P.PLATE_Y_OUT - P.NEW_T - 0.3), z - 0.3, z + 0.3)
            if not (P.H_RIB and P.H_RIB_Z - 9.0 < z < P.H_RIB_Z + 2.0):
                assert (body ^ inside).volume() < 0.01, "肋以外不能更厚"
    behind = box(x0 - 2.0, x0 - 0.2, s * 50, s * 54, -45, -30)
    assert (body ^ behind).volume() < 0.01, "側板後緣沒有往後（不擋髖部轉向）"


@pytest.mark.parametrize("s", SIDES)
def test_ribs_full_height(body, s):
    """每片側板兩條肋，和側板成 90°，從底斜邊一路到上緣。"""
    y = s * (P.RIB_IN_Y + 1.0)
    for x in rib_xs():
        for z in (P.PLATE_Z_TOP - 1.0, -40.0, -65.0):
            probe = box(x - 0.8, x + 0.8, y - 0.5, y + 0.5, z - 0.5, z + 0.5)
            assert (body ^ probe).volume() > 0.9 * probe.volume(), f"x={x} z={z}"


def test_front_closed(body):
    """正面（接胸板那面）兩片側板之間整片封起來，前面平貼胸板。"""
    fx = front_x()
    for y in (-35.0, -10.0, 0.0, 10.0, 35.0):
        for z in (-20.0, -40.0, -60.0, -80.0):
            probe = box(fx - P.FRONT_WALL_T + 0.3, fx - 0.3, y - 0.5, y + 0.5, z - 0.5, z + 0.5)
            assert (body ^ probe).volume() > 0.95 * probe.volume(), f"y={y} z={z} 沒封"
    assert (load("body_middle_bottom") ^ box(52.3, 54.7, -1, 1, -50, -40)).volume() < 0.01, "上游這裡本來是空的"


@pytest.mark.parametrize("s", (1, -1))
def test_front_ribs_gusseted_down_to_floor(body, s):
    """使用者 2026-12-06：前段（胸板那頭）兩條肋也往下延伸成角撐接到底板，內角整條加斜角（和後段同一組尺寸）。"""
    ft = P.FLAT_FLOOR_TOP
    t = P.REAR_GUSSET_T / 2 - 0.3
    for x in rib_xs():
        for y, z in [(42.0, ft + 20.0), (35.0, ft + 10.0), (26.0, ft + 2.0)]:
            probe = box(x - t, x + t, s * (y - 0.3), s * (y + 0.3), z - 0.3, z + 0.3)
            assert (body ^ probe).volume() > 0.97 * probe.volume(), f"角撐 x={x} y={s * y} z={z}"
    for x in (36.0, 44.0, 57.0, 61.0):
        probe = box(x - 0.3, x + 0.3, s * 39.7, s * 40.3, ft + 2.7, ft + 3.3)
        assert (body ^ probe).volume() > 0.97 * probe.volume(), f"內角斜角 x={x}"


@pytest.mark.parametrize("s", (1, -1))
def test_horizontal_rib_only_in_hrib_variant(body, s):
    """_hrib 版本（使用者 2026-12-06「試試看」）：兩個螺絲孔中間的高度，前後兩段側板各一條橫向肋，穿過所有垂直肋；現行版沒有。"""
    z = P.H_RIB_Z
    xs = [plate_x0() + 1.0, *[(a + b) / 2 for a, b in zip(rib_xs(), rib_xs()[1:])], *rib_xs(), front_x() - P.FRONT_WALL_T - 1.0,
          -78.0, -57.5, *P.REAR_RIB_XS, P.REAR_WALL_X1 - 1.0]
    for x in xs:
        probe = box(x - 0.3, x + 0.3, s * (P.RIB_IN_Y + 0.5), s * (P.RIB_IN_Y + 1.5), z - 1.0, z + 1.0)
        full = (body ^ probe).volume() > 0.97 * probe.volume()
        if P.H_RIB:
            assert full, f"橫向肋 x={x}"
        elif all(abs(x - r) > P.RIB_T for r in [*rib_xs(), *P.REAR_RIB_XS]):
            assert (body ^ probe).volume() < 0.01, f"現行版不該有橫向肋 x={x}"
