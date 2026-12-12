"""支撐座怎麼接在 H 形底板上（2026-12-12 使用者要求）。

使用者：「底版 H 的三個棍子都加寬，至少讓中間那個大方塊能接上前後橫向面的支撐，不要只靠中間的螺絲。」
這裡檢查：
- 兩種支撐座（坐車版、拆腿版）的底面，前後兩端都實際壓在橫梁上（有接觸面積）；
- 螺絲分在後梁、中脊、前梁，不是全部在中脊；
- 每顆螺絲的孔上下對得上：底盤有通孔、支撐座底面有熱熔螺母孔，孔四周都有肉；
- 三根梁比加寬前寬。
"""

import numpy as np
import pytest
from manifold3d import CrossSection

from tracks_cad import params as P
from tracks_cad.parts import saddle_screws

#: 加寬前（2026-12-12 之前）的尺寸，mm。
OLD_REAR_BEAM_W = 30.0  # x −142～−112
OLD_SPINE_W = 40.0  # ±20
OLD_FRONT_BEAM_W = 22.0  # x 40～62

#: 支撐座每一端壓在橫梁上的接觸面積至少要有：寬 72 mm 的支撐座壓上 12 mm（扣掉螺絲孔）。
MIN_END_CONTACT_MM2 = 12.0 * 2 * P.SADDLE_HALF_W


def _section(m, z):
    return m.slice(z)


def _clip_x(cs: CrossSection, x0: float, x1: float) -> CrossSection:
    return cs ^ CrossSection.square([x1 - x0, 400.0]).translate([x0, -200.0])


@pytest.fixture(scope="module")
def contact(parts):
    """支撐座底面（z 30 上方一點）和底盤頂面（z 30 下方一點）重疊的區域，每種支撐座一個。"""
    top = _section(parts["chassis"].solid, P.CHASSIS_Z1 - 0.05)
    return {key: top ^ _section(parts[key].solid, P.CHASSIS_Z1 + 0.05) for key in ("saddle", "saddle_legless")}


@pytest.mark.parametrize("key", ["saddle", "saddle_legless"])
def test_saddle_rests_on_rear_and_front_beams(contact, key):
    c = contact[key]
    rear = _clip_x(c, -400.0, P.REAR_PAD_X1).area()
    front = _clip_x(c, P.FRONT_PAD_X0, 400.0).area()
    print(key, {"rear_mm2": round(rear), "front_mm2": round(front), "total_mm2": round(c.area())})
    assert rear >= MIN_END_CONTACT_MM2, f"支撐座後端壓在後梁上的面積只有 {rear:.0f} mm²"
    assert front >= MIN_END_CONTACT_MM2, f"支撐座前端壓在前梁上的面積只有 {front:.0f} mm²"


def test_saddle_ends_reach_the_cross_beams():
    """支撐座的前後兩端各壓在橫梁的承載墊上至少 10 mm。"""
    assert P.REAR_PAD_X1 - P.SADDLE_X0 >= 10.0
    assert P.SADDLE_X1 - P.FRONT_PAD_X0 >= 10.0
    # 承載墊要和全寬的橫梁連在一起（不是另外一塊）
    assert P.REAR_PAD_X1 > P.REAR_BEAM_X1 and P.FRONT_PAD_X0 < P.FRONT_BEAM_X0
    # 承載墊至少和支撐座一樣寬
    assert P.REAR_PAD_HALF_W >= P.SADDLE_HALF_W and P.FRONT_PAD_HALF_W >= P.SADDLE_HALF_W


def test_screws_spread_over_rear_spine_and_front():
    xs = [x for x, _ in saddle_screws()]
    rear = [x for x in xs if x <= P.REAR_PAD_X1]
    front = [x for x in xs if x >= P.FRONT_PAD_X0]
    middle = [x for x in xs if P.REAR_PAD_X1 < x < P.FRONT_PAD_X0]
    assert len(rear) >= 2 and len(front) >= 2, "前後橫梁上各要至少 2 顆螺絲"
    assert len(middle) <= len(xs) - 4
    # 螺絲都在支撐座底面範圍內，離邊至少 6 mm
    for x, y in saddle_screws():
        assert P.SADDLE_X0 + 6 <= x <= P.SADDLE_X1 - 6
        assert abs(y) <= P.SADDLE_HALF_W - 6


def _has_ring(m, x, y, z, r_in, r_out, n=16):
    """(x, y) 四周 r_in～r_out 的環在高度 z 都是實心（每個角度取一點）。"""
    cs = m.slice(z)
    pts = []
    for k in range(n):
        a = 2 * np.pi * k / n
        for r in (r_in, r_out):
            pts.append((x + r * np.cos(a), y + r * np.sin(a)))
    probe = CrossSection.batch_boolean(
        [CrossSection.circle(0.2, 8).translate(p) for p in pts], _add()
    )
    return abs((cs ^ probe).area() - probe.area()) < 1e-3


def _add():
    from manifold3d import OpType

    return OpType.Add


def _is_hole(m, x, y, z, r):
    """(x, y) 半徑 r 以內在高度 z 是空的。"""
    return (m.slice(z) ^ CrossSection.circle(r, 32).translate([x, y])).area() < 1e-3


@pytest.mark.parametrize("key", ["saddle", "saddle_legless"])
def test_screw_holes_line_up(parts, key):
    ch, sd = parts["chassis"].solid, parts[key].solid
    z_mid_chassis = (P.CHASSIS_Z0 + 3 + P.CHASSIS_Z1) / 2  # 沉頭以上的通孔段
    z_insert = P.CHASSIS_Z1 + P.INSERT_DEPTH / 2
    for x, y in saddle_screws():
        # 底盤：通孔（M3 過得去）、孔四周有肉
        assert _is_hole(ch, x, y, z_mid_chassis, P.M3_CLEAR / 2 - 0.1), (x, y)
        assert _has_ring(ch, x, y, z_mid_chassis, P.M3_HEAD_D / 2 + 0.5, P.M3_HEAD_D / 2 + 3.0), (x, y)
        # 沉頭：M3 頭從底下放得進去
        assert _is_hole(ch, x, y, P.CHASSIS_Z0 + 1.0, P.M3_HEAD_D / 2 - 0.1), (x, y)
        # 支撐座：熱熔螺母孔、孔四周有肉
        assert _is_hole(sd, x, y, z_insert, P.INSERT_D / 2 - 0.1), (x, y)
        assert _has_ring(sd, x, y, z_insert, P.INSERT_D / 2 + 1.0, P.INSERT_D / 2 + 4.0), (x, y)


def test_beams_are_wider_than_before():
    assert P.REAR_PAD_X1 - P.REAR_BEAM_X0 > OLD_REAR_BEAM_W
    assert 2 * P.SPINE_HALF_W > OLD_SPINE_W
    assert P.FRONT_BEAM_X1 - P.FRONT_BEAM_X0 > OLD_FRONT_BEAM_W
    # 中脊至少和支撐座一樣寬：支撐座整個底面都坐在 H 上
    assert P.SPINE_HALF_W >= P.SADDLE_HALF_W


def test_front_beam_clears_idler_bolt_head():
    """導輪的 M4 螺栓頭在導輪板內側，跟著長槽前後移；前梁要讓開（M4 六角頭對角約 8.1 mm）。"""
    head_r = 8.1 / 2
    assert P.FRONT_BEAM_X1 <= P.X_IDLER - P.IDLER_ADJUST - head_r - 3.0
