"""和已印好的充電座（不能改）相容：停好時不撞、餘裕和原版凸台一樣、觸片位置一樣。"""

import pytest

from box_cad import params as P
from box_cad.dock_fit import box_in_dock_frame, dock


@pytest.fixture(scope="module")
def dk():
    return dock()


def test_dock_numbers_unchanged(dk, result):
    """觸點面、觸片和已印好的充電座一致（「往後 10 mm」版本的觸點面整個往後平移）。"""
    dp, _, _ = dk
    assert P.BOSS_FACE_X == dp.BOSS_FACE_X - result.shift
    assert P.BOSS_FACE_HALF_W == dp.BOSS_FACE_HALF_W
    for k in ("STRIP_W", "STRIP_L", "STRIP_T", "STRIP_Y", "STRIP_Z0", "STRIP_POCKET_CLEAR", "STRIP_POCKET_DEPTH"):
        assert getattr(P, k) == getattr(dp, k), k


@pytest.mark.parametrize("shift", [(0, 0, 0), (-1.0, 0, 0), (0, 1.5, 0), (0, -1.5, 0)])
def test_no_collision_with_printed_dock(dk, result, solids, shift):
    """停好的位置不撞；再往後 1 mm、或左右偏 1.5 mm 也不撞（原版觸點凸台的餘裕是 1 mm）。
    「往後 10 mm」版本：觸點面往後 10 mm，鴨子停好時整隻比原設計往前 10 mm。"""
    _, r, _ = dk
    for key, s in solids.items():
        m = box_in_dock_frame(s).translate([shift[0] + result.shift, shift[1], shift[2]])
        for d in r.parts:
            assert (m ^ d.solid).volume() < 0.01, f"{key} 撞到充電座 {d.key}（偏移 {shift}）"


def test_strip_pockets_where_dock_pins_are(dk, solids):
    """兩條觸片的淺槽在觸點面上，位置和充電座設計的觸片一樣。"""
    from box_cad.geom import box

    body = solids["battery_box"]
    for s in (1, -1):
        y = s * P.STRIP_Y
        for z in (P.STRIP_Z0 + 2, (P.STRIP_Z0 + P.STRIP_Z1) / 2, P.STRIP_Z1 - 2):
            probe = box(P.BOSS_FACE_X - 0.01, P.BOSS_FACE_X + P.STRIP_POCKET_DEPTH - 0.05, y - 1, y + 1, z - 1, z + 1)
            assert (body ^ probe).volume() < 0.01, f"y={y} z={z} 沒有觸片槽"
            behind = box(P.BOSS_FACE_X + P.STRIP_POCKET_DEPTH + 0.1, P.BOSS_FACE_X + P.WALL - 0.1, y - 1, y + 1, z - 1, z + 1)
            assert (body ^ behind).volume() > 0.1, "觸片槽後面要有實心壁"


def test_body_parts_clear_at_home_pose(dk, solids):
    """鴨子站姿時，新電池盒不碰機身其他零件（上游網格取凸包，保守）。"""
    from manifold3d import Manifold

    _, _, duck = dk
    skip = {"body_back", "battery_pack_lid", "cell", "holder", "bms", "usb_c_charger", "power_switch"}
    m = box_in_dock_frame(solids["battery_box"])
    for part in duck.parts:
        if part.name in skip:
            continue
        assert (Manifold.hull_points(part.vertices.tolist()) ^ m).volume() < 0.5, part.name
