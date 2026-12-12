"""支撐座怎麼接在 H 形底板上（2026-12-12 使用者要求）。

使用者（整合線轉述，逐字）：「幫我把底版 H 的三個棍子都加寬！至少讓中間那個大方塊能接上前後橫向面的支撐！不要只靠中間的螺絲．」
後來追加（逐字）：「後方跟舵機兩側都只靠兩根螺絲太弱了，要讓舵機盒有上下的面可以夾住Ｈ骨架（現在只有下方面），這樣受力才多些！另外，都幫我上骨勒，加強支撐力．」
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


# ---------------------------------------------------------------- 舵機座上下夾住後梁（2026-12-12）
from tracks_cad.geom import box as _box  # noqa: E402
from tracks_cad.parts import beam_end_y, clamp_x, ledge_inserts, pod_box, pod_xc  # noqa: E402


def _contact_area(upper, lower, z):
    return (upper.slice(z + 0.05) ^ lower.slice(z - 0.05)).area()


def test_rear_beam_clamped_top_and_bottom(parts):
    """後梁兩端：下面壓在舵機座擱板上、上面被舵機蓋的夾塊壓住，兩面都有接觸面積。"""
    ch = parts["chassis"].solid
    pod = parts["servo_pod_left"].solid
    cap = parts["servo_cap"].solid  # 車座標（左邊）
    # 只看左邊的後梁端
    left = _box(-200, 0, 40, 200, -50, 100)
    bottom = _contact_area(ch ^ left, pod, P.CHASSIS_Z0)
    top = _contact_area(cap, ch ^ left, P.CHASSIS_Z1)
    print({"bottom_mm2": round(bottom), "top_mm2": round(top)})
    # 每邊約 29 × 15.5 mm，扣掉螺絲孔、接頭槽、出線缺口；目前下 330、上 260 mm²
    assert bottom >= 200 and top >= 200


def test_clamp_fits_beam_with_zero_gap():
    """夾塊底面＝後梁頂面、擱板頂面＝後梁底面：上下夾住，沒有間隙也不重疊。"""
    assert P.LEDGE_TOP_Z == P.CHASSIS_Z0
    x0, x1 = clamp_x()
    assert P.REAR_BEAM_X0 <= x0 < x1 <= P.REAR_BEAM_X1
    assert beam_end_y() < pod_box()[2]  # 夾塊和後梁端都不碰舵機座內側牆


def test_clamp_screws_line_up_and_reach_insert(parts):
    ch, pod, cap = parts["chassis"].solid, parts["servo_pod_left"].solid, parts["servo_cap"].solid
    head_z = P.CHASSIS_Z1 + P.CLAMP_UNDER_HEAD
    tip_z = head_z - P.CLAMP_SCREW_L
    for x, y in ledge_inserts():
        # 蓋子：通孔＋沉頭（從上面放得進螺絲頭）
        assert _is_hole(cap, x, y, P.CHASSIS_Z1 + 1.0, P.M3_CLEAR / 2 - 0.1)
        assert _is_hole(cap, x, y, head_z + 1.0, P.M3_HEAD_D / 2 - 0.1)
        assert _has_ring(cap, x, y, P.CHASSIS_Z1 + 1.0, P.M3_HEAD_D / 2 + 0.3, P.M3_HEAD_D / 2 + 1.0)
        # 後梁：通孔
        assert _is_hole(ch, x, y, (P.CHASSIS_Z0 + P.CHASSIS_Z1) / 2, P.M3_CLEAR / 2 - 0.1)
        # 擱板：熱熔螺母孔，螺絲尖端落在孔裡（吃進 ≥ 3 mm、不頂到底）
        assert _is_hole(pod, x, y, P.LEDGE_TOP_Z - 1.0, P.INSERT_D / 2 - 0.1)
        assert P.LEDGE_TOP_Z - P.INSERT_DEPTH < tip_z <= P.LEDGE_TOP_Z - 3.0


def test_cap_still_left_right_common(parts):
    """蓋子對舵機座 x 中心對稱：右邊用同一件轉 180°（＝鏡像 y），不用另外印一件。"""
    cap = parts["servo_cap"].solid
    flipped = cap.mirror([1, 0, 0]).translate([2 * pod_xc(), 0, 0])
    assert (cap ^ flipped).volume() == pytest.approx(cap.volume(), rel=1e-4)


def test_ribs_present_and_idler_bolt_path_clear(parts):
    ch = parts["chassis"].solid
    # 前後梁頂面上方有肋
    for x in (P.REAR_RIB_X, P.FRONT_RIB_X):
        assert (ch ^ _box(x - 1, x + 1, -20, 20, P.CHASSIS_Z1 + 1, P.CHASSIS_Z1 + P.RIB_H - 1)).volume() > 0
    # 導輪板兩端有三角撐（板內側 1～2 mm、z 32～34 這一小塊在兩個三角撐裡都是實心）
    for s in (1, -1):
        for xa, xb in ((P.FRONT_BEAM_X0 + 1, P.FRONT_BEAM_X1 - 1), P.IDLER_FRONT_GUSSET_X):
            ya, yb = sorted((s * (P.IDLER_PLATE_Y0 - 2), s * (P.IDLER_PLATE_Y0 - 1)))
            probe = _box(xa, xb, ya, yb, 32, 34)
            assert (ch ^ probe).volume() == pytest.approx(probe.volume(), rel=1e-6)
    # 導輪螺栓頭跟著長槽移動的範圍（M4 頭約 Ø8.1、高 4）和六角扳手從內側沿 y 伸進來的路徑都是空的
    x_lo = P.X_IDLER - P.IDLER_ADJUST - 4.1
    x_hi = P.X_IDLER + P.IDLER_ADJUST + 4.1
    for s in (1, -1):
        keep = _box(x_lo, x_hi, s * (P.IDLER_PLATE_Y0 - 4.5), s * P.IDLER_PLATE_Y0, P.WHEEL_Z - 4.1, P.WHEEL_Z + 4.1)
        assert (ch ^ keep).volume() < 1e-6
    reach = _box(P.X_IDLER - P.IDLER_ADJUST, P.X_IDLER + P.IDLER_ADJUST, -P.IDLER_PLATE_Y0 + 0.1, P.IDLER_PLATE_Y0 - 0.1, P.WHEEL_Z - 2, P.WHEEL_Z + 2)
    assert (ch ^ reach).volume() < 1e-6


# ---------------------------------------------------------------- 螺絲長度（2026-12-12 核對）
def _check_tip(name, head_z, length, part_top_z, hole_depth, down=True):
    """螺絲頭坐在 head_z、長 length；尖端要吃進熱熔螺母 ≥ 3 mm，而且離孔底 ≥ 0.5 mm。"""
    tip = head_z - length if down else head_z + length
    engage = (part_top_z - tip) if down else (tip - part_top_z)
    assert engage >= 3.0, f"{name}：只吃進 {engage:.1f} mm"
    assert engage <= hole_depth - 0.5, f"{name}：尖端頂到孔底（吃進 {engage:.1f}、孔深 {hole_depth}）"


def test_screw_lengths_fit_insert_holes():
    from tracks_cad.parts import pod_box

    z1 = pod_box()[5]
    # 支撐座：從底盤底面往上鎖，頭坐在沉頭底（z0 + 3）
    _check_tip("支撐座", P.CHASSIS_Z0 + 3.0, P.SADDLE_SCREW_L, P.CHASSIS_Z1, P.SADDLE_INSERT_HOLE_DEPTH, down=False)
    # 後梁夾緊：從蓋子夾塊的沉頭往下鎖進擱板
    _check_tip("後梁夾緊", P.CHASSIS_Z1 + P.CLAMP_UNDER_HEAD, P.CLAMP_SCREW_L, P.LEDGE_TOP_Z, P.INSERT_DEPTH)
    # 舵機蓋：頭在蓋板頂，鎖進舵機座頂的螺絲柱
    _check_tip("舵機蓋", z1 + P.CAP_T, P.CAP_SCREW_L, z1, P.INSERT_DEPTH)
    # 骨盆架的腳：頭在腳頂，鎖進翼板
    _check_tip("骨盆架腳", P.WING_Z1 + P.HIP_FOOT_T, P.HIP_FOOT_SCREW_L, P.WING_Z1, P.INSERT_DEPTH)
