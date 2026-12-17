"""導輪張緊滑塊（2026-12-17 第二輪試做）。

使用者（整合線轉述）：「我不覺得螺絲會彎誒...那個螺絲孔...PLA應該會先凹陷吧？」手算見 tracks_cad/idler_loads.py：
M4 頭壓在長槽兩邊只有約 9.9 mm²，PLA 先凹；夾緊力掉了以後沿長槽只剩摩擦，導輪會往後滑。
試做的改法：導輪板內側面挖淺槽，滑塊坐在槽裡、M4 頭壓在滑塊上；M3 × 25 從前牆前面穿過來鎖進滑塊後端的螺帽，
履帶拉力壓在這根螺絲上。這裡核對：整段張緊行程（x 72～80）滑塊不碰底盤、螺栓頭和六角扳手從內側進得去、
M3 的路是空的而且吃得到螺帽、車頭前面轉得到 M3、M4 疊起來的長度不變、各接觸面的面壓。
全部是 CAD 幾何和手算，沒有實物、沒有切片。
"""

import pytest

from tracks_cad import idler_loads as L
from tracks_cad import params as P
from tracks_cad.geom import box, cyl
from tracks_cad.parts import (
    assembly_solids,
    build_chassis,
    build_tensioner,
    mirror_y,
    tensioner_channel_floor_y,
    tensioner_place,
    tensioner_screw_y,
)

TRAVEL = (P.X_IDLER - P.IDLER_ADJUST, P.X_IDLER, P.X_IDLER + P.IDLER_ADJUST)
KEY_R = 1.75  # 3 mm 六角扳手對角 3.46
M4_HEAD_D = 7.0


@pytest.fixture(scope="module")
def chassis():
    return build_chassis()


@pytest.fixture(scope="module")
def block():
    return build_tensioner()


def _both(m):
    return [m, mirror_y(m)]


@pytest.mark.parametrize("xb", TRAVEL)
def test_block_clear_of_chassis_over_travel(chassis, block, xb):
    for m in _both(tensioner_place(block, xb)):
        assert (chassis ^ m).volume() == pytest.approx(0.0, abs=1e-6)
    x0, _, z0, x1, _, z1 = tensioner_place(block, xb).bounding_box()
    assert x0 >= P.FRONT_BEAM_X1 + 0.3 and x1 <= P.IDLER_FRONT_GUSSET_X[0] - 0.3
    assert z1 <= P.FRONT_DECK_Z0 - 0.2


@pytest.mark.parametrize("xb", TRAVEL)
def test_bolt_head_and_hex_key_get_in(chassis, block, xb):
    """裝螺栓：M4 頭從內側沿 y 進到凹槽（Ø7 的路）；鎖的時候 3 mm 六角扳手短邊沿 y 插進頭，長邊從底部開口伸出去。"""
    head_in = cyl("y", (xb, 0, P.WHEEL_Z), M4_HEAD_D / 2 + 0.1, 40.0, P.IDLER_PLATE_Y0 - 0.01, 48)
    key_down = box(xb - KEY_R, xb + KEY_R, 60.0, 64.0, P.CHASSIS_Z0 - 5, P.WHEEL_Z)
    m = tensioner_place(block, xb)
    for probe in (head_in, key_down):
        assert (m ^ probe).volume() == pytest.approx(0.0, abs=1e-6)
        assert (chassis ^ probe).volume() == pytest.approx(0.0, abs=1e-6)


@pytest.mark.parametrize("xb", TRAVEL)
def test_m3_path_clear_and_engages_nut(chassis, block, xb):
    """M3 × 25：頭靠在前牆前面（x 90），穿過前牆和滑塊的孔，尖端到 x 65（前梁端面 64）。整段行程都吃得到螺帽 ≥ 2 mm。"""
    y, z = tensioner_screw_y(), P.TENS_SCREW_Z
    fx1 = P.IDLER_FRONT_GUSSET_X[1]
    tip = fx1 - P.TENS_SCREW_L
    assert tip >= P.FRONT_BEAM_X1 + 0.5
    screw = cyl("x", (0, y, z), 1.45, tip, fx1, 24)
    assert (chassis ^ screw).volume() == pytest.approx(0.0, abs=1e-6)
    assert (tensioner_place(block, xb) ^ screw).volume() == pytest.approx(0.0, abs=1e-6)
    # 螺帽被拉到螺帽槽的前壁
    nut1 = xb - P.TENS_BACK + P.TENS_NUT_POCKET[1]
    nut0 = nut1 - P.TENS_NUT_H
    assert nut1 - max(nut0, tip) >= 2.0


def test_m3_reachable_from_front(parts):
    """車頭前面（x 90 往前 40 mm）M3 的頭和 2.5 mm 扳手的位置沒有任何零件。"""
    placed = assembly_solids(list(parts.values()), kit="legless")
    y, z = tensioner_screw_y(), P.TENS_SCREW_Z
    x1 = P.IDLER_FRONT_GUSSET_X[1]
    for s in (1, -1):
        reach = cyl("x", (0, s * y, z), 3.0, x1 + 0.01, x1 + 40, 24)
        for key, ms in placed.items():
            for m in ms:
                assert (m ^ reach).volume() == pytest.approx(0.0, abs=1e-6), key


def test_stack_length_and_plate(block):
    """M4 頭壓緊後的位置：滑塊被壓到槽底（往外 0.1）。加墊圈時頭在 y 89.1、不加時頭坐進墊圈凹槽 y 89.9；
    M4 × 45 露出防鬆螺帽都還有 ≥ 2.1（3 牙）。導輪板挖槽那段剩 5.4。"""
    floor = tensioner_channel_floor_y()
    head_with_washer = floor - P.TENS_BASE_T
    head_without = head_with_washer + P.TENS_WASHER_T
    assert head_with_washer == pytest.approx(P.IDLER_PLATE_Y0 + 0.1)
    protrusion = 2.2 - (head_with_washer - P.IDLER_PLATE_Y0)  # 2.2 = 原本頭在 y 89 時
    assert protrusion >= 2.1 - 1e-9
    assert head_without > head_with_washer
    assert P.IDLER_PLATE_T - P.TENS_CHANNEL_DEPTH == pytest.approx(5.4)


def test_tensioner_pressures():
    """手算（估計）：M4 頭不壓長槽之後 300 N 夾緊 12.9 MPa（加 Ø9 墊圈 6.2），原本 30；
    最壞 150 N 全部算在 M3 上：凹槽後壁 5.4、螺帽槽 8.8、M3 頭壓前牆 10.2 MPa（短時間，最壞情況才有）。"""
    p = L.tensioner_pressures(150.0)
    assert p["head_on_block"] == pytest.approx(12.9, abs=0.1)
    assert p["head_on_washer"] == pytest.approx(6.2, abs=0.1)
    assert p["pocket_wall"] == pytest.approx(5.4, abs=0.1)
    assert p["nut_on_block"] == pytest.approx(8.8, abs=0.1)
    assert p["screw_head_on_wall"] == pytest.approx(10.2, abs=0.1)
    assert max(L.tensioner_pressures(70.0)[k] for k in ("pocket_wall", "nut_on_block", "screw_head_on_wall")) < L.PLA_LONG_OK_MPA
