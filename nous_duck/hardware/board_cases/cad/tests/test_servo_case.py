"""舵機板外殼的幾何測試。只檢查模型本身；沒有列印、沒有對過實物。"""

import numpy as np
import pytest
import trimesh

from case_cad import params as P
from case_cad import servo as S
from case_cad.__main__ import OUT_DIR
from case_cad.geom import box, cyl_x, to_trimesh

PARTS = {p.key: p for p in S.parts()}
KEYS = ["servo_base", "servo_lid"]
BASE, LID = PARTS["servo_base"].solid, PARTS["servo_lid"].solid
REPO = OUT_DIR.parents[3]


def overlap(a, b) -> float:
    return (a ^ b).volume()


# ---------------------------------------------------------------- 模型與檔案
def test_part_list():
    assert list(PARTS) == KEYS


@pytest.mark.parametrize("key", KEYS)
def test_closed_one_piece_and_fits_bed(key):
    assert len(PARTS[key].solid.decompose()) == 1, "有浮空的碎塊"
    m = PARTS[key].printable()
    tm = to_trimesh(m)
    assert tm.is_watertight and tm.is_volume
    b = m.bounding_box()
    assert b[2] == pytest.approx(0.0, abs=1e-6)
    assert max(b[3] - b[0], b[4] - b[1], b[5] - b[2]) < P.BED - 10


@pytest.mark.parametrize("key", KEYS)
def test_committed_stl_matches_generator(key):
    committed = trimesh.load(OUT_DIR / f"{key}.stl", force="mesh")
    fresh = PARTS[key].printable()
    assert committed.volume == pytest.approx(fresh.volume(), rel=1e-4)
    assert np.allclose(committed.bounds.flatten(), fresh.bounding_box(), atol=1e-3)


def test_board_outline_matches_upstream_model():
    """電路板的長寬厚和上游 board.stl 一致（官方尺寸圖也是 42 × 33）。"""
    up = trimesh.load(REPO / "mini_bdx/robots/open_duck_mini_v2/board.stl", force="mesh")
    assert np.allclose(up.extents * 1000, (P.PCB_L, P.PCB_W, P.PCB_T), atol=0.05)


# ---------------------------------------------------------------- 裝得進去
def test_nothing_overlaps_when_assembled():
    assert overlap(BASE, LID) < 1e-6
    board = {"pcb": S.mock_pcb(), "solder": S.mock_solder(), "screws": S.mock_board_screws(), **S.mock_parts()}
    for name, m in board.items():
        assert overlap(BASE, m) < 1e-6, f"底座碰到 {name}"
        assert overlap(LID, m) < 1e-6, f"上蓋碰到 {name}"


def test_board_drops_into_base_from_above():
    """電路板連同焊點與接頭，從正上方直線放進底座。"""
    from case_cad.geom import union

    board = union([S.mock_pcb(), S.mock_solder(), *S.mock_parts().values()])
    for dz in np.arange(0.0, 20.1, 1.0):
        assert overlap(BASE, board.translate([0, 0, float(dz)])) < 1e-6, f"高 {dz} mm 時碰到"


def test_plugs_have_room():
    for name, m in S.mock_plugs().items():
        assert overlap(BASE, m) < 1e-6, f"底座擋到 {name}"
        assert overlap(LID, m) < 1e-6, f"上蓋擋到 {name}"


def test_lid_comes_off_with_cables_plugged_in():
    """上蓋直線往上拿：不碰到電路板、接頭、螺絲頭、底座，也不碰到任何插著的線。"""
    from case_cad.geom import union

    fixed = union([BASE, S.mock_pcb(), S.mock_board_screws(), *S.mock_parts().values(), *S.mock_plugs().values()])
    for dz in np.arange(0.0, 30.1, 1.0):
        assert overlap(LID.translate([0, 0, float(dz)]), fixed) < 1e-6, f"抬高 {dz} mm 時碰到"


def test_lid_turned_around_does_not_fit():
    """上蓋轉 180° 會撞到底座的擋牆，不會裝反。"""
    cx, cy = P.PCB_L / 2, P.PCB_W / 2
    turned = LID.translate([-cx, -cy, 0]).rotate([0, 0, 180]).translate([cx, cy, 0])
    assert overlap(turned, BASE) > 1.0


def test_headroom_over_tallest_part():
    tallest = max(p.h for p in P.PARTS)
    assert P.HEADROOM - tallest >= 1.5 - 1e-9


# ---------------------------------------------------------------- 螺絲
def test_board_screws_bite_and_do_not_poke_out():
    bite = P.SCREW_LEN - P.PCB_T
    assert bite >= 4.0
    assert P.Z_PCB - bite > 0.5, "螺絲尖會從底面跑出來"


def test_lid_screws_bite_and_stay_clear_of_board():
    bite = P.SCREW_LEN - P.WALL - P.FIT
    assert bite >= 4.0
    assert P.LUG_H < P.Z_PCB
    for side, y in (("left", P.LUG_Y_LEFT), ("right", P.LUG_Y_RIGHT)):
        x0, x1 = S.lug_box(side)[:2]
        # 螺絲外徑的圓柱要被側耳整圈包住：和同長度的實心側耳相減後，四周至少還有 0.8 mm
        ring = cyl_x(y, P.LUG_Z, P.SCREW_D + 1.6, x0 + 0.1, x1 - 0.1)
        filled = BASE + cyl_x(y, P.LUG_Z, P.PILOT_D + 0.02, x0, x1)
        assert (ring - filled).volume() < 1e-3, side


def test_screw_heads_do_not_stick_out_below():
    assert P.LUG_Z - P.SCREW_HEAD_D / 2 >= 0.0


def test_screw_heads_clear_the_strap_grooves():
    for y in (P.LUG_Y_LEFT, P.LUG_Y_RIGHT):
        for s in P.STRAP_Y:
            assert abs(y - s) >= (P.SCREW_HEAD_D + P.STRAP_W) / 2


# ---------------------------------------------------------------- 遮蔽與通風
def test_underside_is_covered():
    """板底焊點正下方全部有底板。"""
    for x0, x1, y0, y1 in P.UNDERSIDE:
        plate = box(x0, x1, y0, y1, 0.2, P.FLOOR - 0.2)
        assert overlap(plate, BASE) == pytest.approx(plate.volume(), rel=1e-3)


def test_side_gaps_to_the_solder_side_are_small():
    """板面以下，從外面橫向看進去的縫不超過 3 mm（USB-C 前面那一段最大）。"""
    assert P.Z_PCB - (P.Z_TOP - P.FRONT_TAB_USB_DROP) <= 1.0
    assert P.FRONT_TAB_USB_DROP <= 3.0


def test_vents_are_open_and_narrow():
    assert P.VENT_W <= 2.0
    for x in P.TOP_VENTS_X:
        assert overlap(LID, box(x + 0.1, x + P.VENT_W - 0.1, 10.5, 19.5, P.Z_CEIL + 0.1, P.Z_OUT - 0.1)) < 1e-6


# ---------------------------------------------------------------- 列印
@pytest.mark.parametrize("key", KEYS)
def test_prints_without_support(key):
    """逐層（0.2 mm）比對：新的一層超出下一層 45° 範圍的部分，窄邊不超過 4 mm。

    也就是只剩小孔與淺溝的頂部要搭橋，不用支撐。
    """
    from manifold3d import JoinType

    layer = 0.2
    m = PARTS[key].printable()
    top = m.bounding_box()[5]
    below = m.slice(layer / 2)
    for z in np.arange(layer * 1.5, top, layer):
        here = m.slice(float(z))
        hanging = here - below.offset(layer, JoinType.Miter)
        assert hanging.offset(-2.0, JoinType.Miter).area() < 1e-6, f"z = {z:.1f} 有寬於 4 mm 的懸空"
        below = here


@pytest.mark.parametrize("key", KEYS)
def test_first_layer_touches_bed(key):
    tm = to_trimesh(PARTS[key].printable())
    flat = (tm.face_normals[:, 2] < -0.99) & (tm.triangles_center[:, 2] < 1e-3)
    assert tm.area_faces[flat].sum() > 700
