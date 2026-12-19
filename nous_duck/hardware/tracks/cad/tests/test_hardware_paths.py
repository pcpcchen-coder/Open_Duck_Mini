"""零件印好之後，要放進去的五金都有一條從外面直直進到定位的路（開口直徑 ≥ 五金的外徑）。

2026-12-17 起加的：導輪的兩顆 624ZZ 之前被夾在 Ø9.5 和 Ø10.5 兩個開口之間，從哪一面都放不進去
（設計錯誤，使用者問「非傳動輪那邊 承軸 要怎放進去啊？」才發現，整合線轉述）。這裡把「放得進去」寫成測試：
- 導輪：內側軸承從靠車身那面、外側軸承從外側面，各有 Ø13 的直路到定位；中間的肩兩端各擋一顆軸承的外圈
  （導輪被往車身、往外推時都有肩，不是只靠緊配）；螺帽從外側面放得進去；內圈夾緊路徑完整；M4 × 45 露出螺帽夠長；
  間隔管、中間管只用凸台碰內圈，粗的部分不碰轉動的導輪和防塵蓋（同一天第二版：內側軸承移到靠車身那面、管子加粗）。
- 舵盤：舵機放進舵機座後，Ø20 的舵盤從擋板外面經 Ø25 孔裝得上去。
- 驅動鏈輪：鎖舵盤的螺絲頭從外側的中空處伸得到沉頭。
其他五金（熱熔螺母、後梁夾緊、支撐座、骨盆架腳的螺絲、舵機本身）由 test_saddle_mount.py、test_servo_lid.py、
test_legless.py 檢查。
"""

from __future__ import annotations

import math

import pytest

from tracks_cad import params as P
from tracks_cad.geom import cyl
from tracks_cad.parts import (
    idler_bearings_z,
    idler_bolt_protrusion,
    idler_nut_z,
    build_mid_spacer,
    build_spacer,
    mid_spacer_length,
    pod_box,
    spacer_length,
    sprocket_screw_xy,
    wheel_width,
)

TOL = 0.02  # 直路的直徑只比五金小這麼多


def _empty(m, c) -> bool:
    return (m ^ c).volume() < 1e-3


def _full_ring(m, z0, z1, r0, r1) -> bool:
    """z0～z1、半徑 r0～r1 的一圈全是實心（肩）。"""
    ring = cyl("z", (0, 0, 0), r1, z0, z1, 96) - cyl("z", (0, 0, 0), r0, z0 - 1, z1 + 1, 96)
    return (m ^ ring).volume() == pytest.approx(ring.volume(), rel=0.02)


@pytest.fixture(scope="module")
def idler(parts):
    return parts["idler_sprocket"].solid


def test_idler_inner_bearing_goes_in_from_body_side(idler):
    """內側那顆：從靠車身那面（z = 0）直直壓進去，一路是 Ø13.1，壓到肩為止。"""
    (i0, i1), _ = idler_bearings_z()
    assert _empty(idler, cyl("z", (0, 0, 0), P.BEARING_D / 2 - TOL, -5, i1, 96))
    # 到肩就停：再往外一點就碰到肩
    assert not _empty(idler, cyl("z", (0, 0, 0), P.BEARING_D / 2 - TOL, i1, i1 + 0.2, 96))


def test_idler_outer_bearing_goes_in_from_outer_side(idler):
    """外側那顆：從外側面直直壓進去，一路是 Ø13.1，壓到肩為止。螺帽也在這段孔裡。"""
    _, (o0, o1) = idler_bearings_z()
    w = wheel_width()
    assert _empty(idler, cyl("z", (0, 0, 0), P.BEARING_D / 2 - TOL, o0, w + 5, 96))
    assert not _empty(idler, cyl("z", (0, 0, 0), P.BEARING_D / 2 - TOL, o0 - 0.2, o0, 96))


#: 624ZZ 外圈端面內緣（防塵蓋凹槽）的直徑：SKF 型錄同尺寸的 W 624-2RS1 約 11.35；624ZZ 沒查到、待實物量。
OUTER_RING_RECESS_D = 11.35
#: 內圈端面外緣：W 624-2RS1 軸肩直徑 da 最大 5.9。
INNER_RING_DA_MAX = 5.9


def test_idler_shoulder_stops_both_bearings_both_directions(idler):
    """兩顆軸承之間那一長段肩（Ø10.5～Ø13.1）兩端各頂一顆軸承的外圈：
    導輪被往車身推 → 肩的內端頂內側軸承；被往外推 → 肩的外端頂外側軸承。兩個方向都有肩，不是只靠緊配。
    肩的孔比外圈端面的內緣小，才頂得到外圈。"""
    (i0, i1), (o0, o1) = idler_bearings_z()
    assert o0 - i1 == pytest.approx(15.0)
    assert P.IDLER_SHOULDER_D <= OUTER_RING_RECESS_D - 0.8
    assert _full_ring(idler, i1 + 0.05, o0 - 0.05, P.IDLER_SHOULDER_D / 2 + 0.05, P.BEARING_D / 2 - 0.05)
    # 軸承座本身：外圈那段孔是 Ø13.1（比外徑大 BEARING_FIT）
    for z0, z1 in ((i0, i1), (o0, o1)):
        assert _empty(idler, cyl("z", (0, 0, 0), (P.BEARING_D + P.BEARING_FIT) / 2 - 0.01, z0 + 0.05, z1 - 0.05, 96))
        assert _full_ring(idler, z0 + 0.05, z1 - 0.05, (P.BEARING_D + P.BEARING_FIT) / 2 + 0.05, (P.BEARING_D + P.BEARING_FIT) / 2 + 1.5)


def test_idler_nut_goes_in_from_outer_side_and_socket_fits(idler):
    """螺帽（M4 防鬆，對邊 7、對角 8.08）從外側面放得進去，坐在外側軸承內圈上；7 mm 套筒（外徑約 10～11）也伸得到。"""
    n0, n1 = idler_nut_z()
    w = wheel_width()
    corner = P.NUT_AF / math.cos(math.radians(30))
    assert corner == pytest.approx(8.08, abs=0.01)
    assert _empty(idler, cyl("z", (0, 0, 0), 11.0 / 2, n0, w + 5, 96))
    assert n0 == pytest.approx(idler_bearings_z()[1][1] + P.IDLER_MID_PLAY)


def test_idler_clamp_path_complete():
    """內圈夾緊路徑：導輪板外側面 → 間隔管 → 內側軸承內圈 → 中間管 → 外側軸承內圈 → 螺帽，中間沒有缺口。
    中間管比肩長 0.1：外側軸承的外圈離肩 0.1（導輪的軸向間隙），肩底面列印下垂 0.1 以內不會把兩顆軸承撐開。
    兩根管子的長度用 STL 的實際高度核對。"""
    (i0, i1), (o0, o1) = idler_bearings_z()
    y = P.IDLER_PLATE_Y1 + spacer_length()
    assert y == pytest.approx(P.WHEEL_Y0 + i0)
    y += P.BEARING_W
    y += mid_spacer_length()
    assert mid_spacer_length() == pytest.approx(o0 - i1 + P.IDLER_MID_PLAY)
    y += P.BEARING_W
    assert y == pytest.approx(P.WHEEL_Y0 + idler_nut_z()[0])
    assert spacer_length() == pytest.approx(4.7)
    assert mid_spacer_length() == pytest.approx(15.1)
    for m, L in ((build_spacer(), spacer_length()), (build_mid_spacer(), mid_spacer_length())):
        bb = m.bounding_box()
        assert bb[5] - bb[2] == pytest.approx(L, abs=1e-6)


def _outside(m, r, z0, z1) -> bool:
    """m 在 z0～z1 之間半徑 r 以外沒有東西。"""
    shell = cyl("z", (0, 0, 0), 30, z0, z1, 96) - cyl("z", (0, 0, 0), r, z0 - 1, z1 + 1, 96)
    return _empty(m, shell)


def test_tubes_touch_only_inner_rings():
    """兩根管子碰軸承的那一端是 Ø5.8 的凸台、長 0.6：只碰內圈端面（W 624-2RS1 的 da 最大 5.9），
    粗的部分離軸承端面至少 0.6，碰不到防塵蓋和轉動的外圈。凸台外徑 > 螺栓孔，凸台是一圈實心。"""
    b = P.RING_BOSS_L
    assert P.SPACER_ID < P.RING_BOSS_D <= INNER_RING_DA_MAX
    sp, L = build_spacer(), spacer_length()
    assert _outside(sp, P.RING_BOSS_D / 2 + 0.01, L - b + 0.01, L + 1)
    mid, Lm = build_mid_spacer(), mid_spacer_length()
    for z0, z1 in ((-1, b - 0.01), (Lm - b + 0.01, Lm + 1)):
        assert _outside(mid, P.RING_BOSS_D / 2 + 0.01, z0, z1)


def test_tubes_clear_rotating_idler(idler):
    """管子不碰轉動的導輪：把管子放到裝好的位置、徑向放大 0.4 mm，和導輪沒有重疊。
    間隔管的粗段在導輪靠車身那面的 Ø13.1 孔口（z −2.7～1.4），中間管的粗段在 Ø10.5 的肩裡。"""
    (i0, i1), _ = idler_bearings_z()
    zs = i0 - spacer_length()  # 導輪板外側面（區域 z）
    assert zs == pytest.approx(P.IDLER_PLATE_Y1 - P.WHEEL_Y0)
    for m, z, d in ((build_spacer(), zs, P.SPACER_BODY_D), (build_mid_spacer(), i1, P.MID_BODY_D)):
        k = (d / 2 + 0.4) / (d / 2)
        assert _empty(idler, m.scale([k, k, 1]).translate([0, 0, z]))
    assert P.SPACER_BODY_D / 2 + 0.4 <= (P.BEARING_D + P.BEARING_FIT) / 2
    assert P.MID_BODY_D / 2 + 0.4 <= P.IDLER_SHOULDER_D / 2


def test_idler_bolt_long_enough():
    """M4 × 45（使用者已經買了）：頭在導輪板內側面，尾端露出防鬆螺帽 2.2 mm（約 3 牙；之前 0.3，不到半牙），
    尾端還在導輪外側面以內。"""
    p = idler_bolt_protrusion()
    assert p == pytest.approx(2.2, abs=0.01)
    assert p >= 0.7  # 至少 1 牙
    tail = P.IDLER_PLATE_Y0 + P.IDLER_BOLT_L
    assert tail < P.WHEEL_Y0 + wheel_width()


def test_horn_goes_on_through_pod_hole(parts):
    """舵機放進舵機座後，Ø20 的舵盤從擋板外面經 Ø25 孔裝上出軸：舵盤的位置到擋板外面一路沒有舵機座。"""
    pod = parts["servo_pod_left"].solid
    path = cyl("y", (P.X_DRIVE, 0, P.WHEEL_Z), P.HORN_D / 2 - TOL, P.SERVO_TOP_Y, pod_box()[3] + 10, 96)
    assert _empty(pod, path)


def test_sprocket_screw_heads_reach_counterbores(parts):
    """驅動鏈輪鎖舵盤的 4 顆螺絲：頭從外側（中空那面）伸進去，一路是 Ø6.5 的沉頭孔或中空，到沉頭底。"""
    sp = parts["drive_sprocket"].solid
    top = P.DRIVE_BOSS_T + wheel_width() + 5
    for x, y in sprocket_screw_xy():
        assert _empty(sp, cyl("z", (x, y, 0), P.SPROCKET_CBORE_D / 2 - 0.3, P.SPROCKET_CLAMP_T + 0.01, top, 48)), (x, y)


def test_saddle_screw_heads_reach_from_below(parts):
    """支撐座的 6 顆 M3：頭從底盤下方伸進 Ø6.5 沉頭，往下一路沒有底盤。"""
    from tracks_cad.parts import saddle_screws

    ch = parts["chassis"].solid
    for x, y in saddle_screws():
        path = cyl("z", (x, y, 0), P.M3_HEAD_D / 2 - 0.3, P.CHASSIS_Z0 - 20, P.CHASSIS_Z0 + 2.9, 48)
        assert _empty(ch, path), (x, y)


def test_hip_foot_screw_heads_reach_from_above(parts):
    """骨盆架腳的 M3：頭從正上方經沉頭槽坐到腳頂面，往上一路沒有骨盆架。"""
    from tracks_cad.parts import hip_foot_holes

    hb = parts["hip_bracket"].solid
    for x, y in hip_foot_holes():
        path = cyl("z", (x, y, 0), P.HIP_FOOT_CBORE_D / 2 - 0.3, P.HIP_MOUNT_Z1 + P.HIP_FOOT_T + 0.01, P.HIP_MOUNT_Z1 + 200, 48)
        assert _empty(hb, path), (x, y)
