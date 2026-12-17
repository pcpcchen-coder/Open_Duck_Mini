"""車頭平台（2026-12-13 使用者：「再來鴨子的前輪！在鎖固孔的上方，幫我用水平面連接起來（連接兩個輪子），
讓鴨子前輪是一個平台連接著」）。

檢查：平台真的橫跨兩片導輪板、頂面和導輪板頂齊、實在地接在前梁和前牆上；導輪 M4 螺栓頭跟著長槽移動的範圍、
螺栓從內側裝進去和六角扳手的空間都還空著；列印時懸空的只有兩端架住的短橋；車寬、車長不變。
數字都是 CAD 幾何，沒有做應力計算，也沒有實際切片或列印。
"""

import math

import numpy as np
import pytest

from tracks_cad import params as P
from tracks_cad.geom import box, to_trimesh
from tracks_cad.parts import assembly_solids, front_deck_bridge

#: M4 內六角螺栓頭（ISO 4762：頭徑 7、頭高 4）
M4_HEAD_D, M4_HEAD_H = 7.0, 4.0


@pytest.fixture(scope="module")
def chassis(parts):
    return parts["chassis"].solid


def _fill(m, x0, x1, y0, y1, z0, z1) -> float:
    """box 裡被 m 佔掉的比例（1 = 實心、0 = 全空）。"""
    b = box(x0, x1, y0, y1, z0, z1)
    return (m ^ b).volume() / b.volume()


def test_deck_spans_both_idler_plates_flush_with_top(chassis):
    """平台頂面 z 40（和導輪板頂齊），從前梁的肋到導輪板前端，左右整片接進兩片導輪板。"""
    assert P.FRONT_DECK_Z1 == P.IDLER_PLATE_Z1
    yi = P.IDLER_PLATE_Y1  # 連導輪板本身一起：從左邊導輪板外側到右邊外側是一整片
    assert _fill(chassis, P.FRONT_DECK_X0 + 0.01, P.IDLER_PLATE_X1 - 0.01, -yi + 0.01, yi - 0.01, P.FRONT_DECK_Z0 + 0.01, P.FRONT_DECK_Z1 - 0.01) == pytest.approx(1.0)
    # 頂面上面什麼都沒有（平的）
    assert _fill(chassis, P.FRONT_DECK_X0, P.IDLER_PLATE_X1, -yi, yi, P.FRONT_DECK_Z1 + 0.01, P.FRONT_DECK_Z1 + 5) == pytest.approx(0.0, abs=1e-9)


def test_deck_is_carried_by_beam_and_front_wall(chassis):
    """平台不是懸臂：後段整塊坐在前梁上（x 49～64 從前梁頂填實到平台頂），前端由整片橫跨左右的前牆撐到底。"""
    yi = P.IDLER_PLATE_Y0
    assert _fill(chassis, P.FRONT_DECK_X0 + 0.01, P.FRONT_BEAM_X1 - 0.01, -yi, yi, P.CHASSIS_Z0 + 0.01, P.FRONT_DECK_Z1 - 0.01) == pytest.approx(1.0)
    fx0, fx1 = P.IDLER_FRONT_GUSSET_X
    # 前牆是整片實心，只有導輪張緊的兩個 M3 穿孔（2026-12-17 第二輪試做）
    wall = box(fx0 + 0.01, fx1 - 0.01, -yi, yi, P.IDLER_PLATE_Z0 + 0.01, P.FRONT_DECK_Z1 - 0.01)
    holes = 2 * math.pi * (P.M3_CLEAR / 2) ** 2 * (fx1 - fx0 - 0.02)
    assert (chassis ^ wall).volume() == pytest.approx(wall.volume() - holes, rel=2e-4)


def test_idler_bolt_head_and_tension_travel_clear(chassis):
    """M4 螺栓由內往外穿，頭在導輪板內側、跟著長槽在 x 72～80（± IDLER_ADJUST）移動：頭掃過的範圍沒有東西。"""
    r = M4_HEAD_D / 2
    for s in (1, -1):
        ya, yb = sorted((s * (P.IDLER_PLATE_Y0 - M4_HEAD_H), s * P.IDLER_PLATE_Y0))
        assert _fill(chassis, P.X_IDLER - P.IDLER_ADJUST - r, P.X_IDLER + P.IDLER_ADJUST + r, ya, yb, P.WHEEL_Z - r, P.WHEEL_Z + r) == pytest.approx(0.0, abs=1e-9)


def test_bolt_and_hex_key_space_under_deck(chassis):
    """平台底下（前梁端面到前牆、兩片導輪板之間、地面以上到平台底）整個是空的、底部開口：
    螺栓（M4 × 45）可以從底部伸進去轉平再往外穿；六角扳手短邊插進螺栓頭、長邊從底部開口伸出去轉。"""
    bx0, bx1 = front_deck_bridge()
    yi = P.IDLER_PLATE_Y0
    assert _fill(chassis, bx0 + 0.01, bx1 - 0.01, -yi + 0.01, yi - 0.01, P.CHASSIS_Z0 - 5, P.FRONT_DECK_Z0 - 0.01) == pytest.approx(0.0, abs=1e-9)
    # 螺栓躺平時要的長度（頭高＋螺桿）放得進兩片導輪板之間
    assert 2 * yi > M4_HEAD_H + 45.0
    # 頭的前後到前梁端面、前牆至少留 2 mm（扳手轉的時候不刮到）
    r = M4_HEAD_D / 2
    assert (P.X_IDLER - P.IDLER_ADJUST - r) - bx0 >= 2.0
    assert bx1 - (P.X_IDLER + P.IDLER_ADJUST + r) >= 2.0
    # 頭頂到平台底至少 5 mm
    assert P.FRONT_DECK_Z0 - (P.WHEEL_Z + r) >= 5.0


def test_only_overhang_is_short_bridge(parts):
    """列印照舊底面朝下：平台懸空的只有長槽上方那段底面，是前後兩端都架住的橋（前梁端面、前牆），跨距 22 mm。"""
    from test_printability import deck_bridge_faces

    p = parts["chassis"]
    tm = to_trimesh(p.printable())
    bridge = deck_bridge_faces(p, tm)
    bx0, bx1 = front_deck_bridge()
    assert bx1 - bx0 == pytest.approx(22.0)
    # 橋是一整片 22 × 178 的矩形（左右也接在導輪板上）
    assert tm.area_faces[bridge].sum() == pytest.approx((bx1 - bx0) * 2 * P.IDLER_PLATE_Y0, rel=1e-3)


def test_width_and_length_unchanged(parts):
    """車寬、車長不變：平台和前牆都在兩片導輪板之間、導輪板前端以內，所以 C 線寬度相關的數值不用改。"""
    x0, y0, _, x1, y1, z1 = parts["chassis"].solid.bounding_box()
    assert (x0, x1) == pytest.approx((P.REAR_BEAM_X0, P.IDLER_PLATE_X1))
    assert (y0, y1) == pytest.approx((-P.IDLER_PLATE_Y1, P.IDLER_PLATE_Y1))
    assert z1 == pytest.approx(P.FRONT_DECK_Z1)


def test_deck_clear_of_idler_and_belt(parts):
    """平台在導輪板內側（|y| ≤ 89），導輪、間隔管、履帶都在導輪板外側（|y| ≥ 97）。"""
    placed = assembly_solids(list(parts.values()), kit="legless")
    deck = box(P.FRONT_DECK_X0, P.IDLER_PLATE_X1, -P.IDLER_PLATE_Y0, P.IDLER_PLATE_Y0, P.CHASSIS_Z0, P.FRONT_DECK_Z1)
    for key in ("idler_sprocket", "idler_spacer", "track_belt", "drive_sprocket"):
        for m in placed[key]:
            assert (m ^ deck).volume() == pytest.approx(0.0, abs=1e-6), key
            if key != "drive_sprocket":  # 驅動鏈輪在車尾，舵盤凸台會到 |y| 96.7，和平台差 150 mm 以上
                lo = np.min(np.abs([m.bounding_box()[1], m.bounding_box()[4]]))
                assert lo >= P.IDLER_PLATE_Y1 - 0.01, key
