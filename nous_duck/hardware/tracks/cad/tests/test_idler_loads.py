"""導輪手算（tracks_cad/idler_loads.py）的數字：README 引用的值都在這裡核對。全部是手算估計。"""

from __future__ import annotations

import pytest

from tracks_cad import idler_loads as L


def test_belt_center_and_lever():
    assert L.BELT_CENTER_Z == pytest.approx(17.5)
    assert L.bolt_lever_mm() == pytest.approx(20.2)


def test_bearing_shares():
    c = L.bearing_centers()
    old = L.bearing_shares(*c["v2 989b9d4（放不進去的舊版）"])
    first = L.bearing_shares(*c["d93547e（第一版修正）"])
    now = L.bearing_shares(*c["現在（第二版）"])
    assert old == pytest.approx((1.8, -0.8))  # 兩顆都在履帶中心外側，互相較勁
    assert first == pytest.approx((0.934, 0.066), abs=0.001)
    assert now == pytest.approx((0.353, 0.647), abs=0.001)  # 兩顆跨在履帶中心兩邊、同方向
    assert c["現在（第二版）"][1] - c["現在（第二版）"][0] == pytest.approx(20.1)


def test_tube_stress_and_creep():
    assert L.ring_area(6.0) == pytest.approx(13.06, abs=0.01)
    assert L.ring_area(5.8) == pytest.approx(11.21, abs=0.01)
    assert L.ring_area(9.5) == pytest.approx(55.68, abs=0.01)
    assert L.ring_area(11.5) == pytest.approx(88.66, abs=0.01)
    seg = L.stack_segments()
    assert sum(l for l, _ in seg["現在（第二版）"]) == pytest.approx(4.7 + 15.1)
    creep = {k: L.stack_creep_mm(v, 300.0) for k, v in seg.items()}
    assert creep["v2 989b9d4"] == pytest.approx(0.50, abs=0.01)
    assert creep["d93547e"] == pytest.approx(0.45, abs=0.01)
    assert creep["現在（第二版）"] == pytest.approx(0.16, abs=0.01)
    assert L.bolt_stretch_mm(300.0) == pytest.approx(0.009, abs=0.001)


def test_bolt_bending():
    s, d, a = L.bolt_bending(70.0)
    assert s == pytest.approx(465, abs=1)
    assert d == pytest.approx(0.20, abs=0.01)
    assert a == pytest.approx(0.85, abs=0.01)
    s4, d4, _ = L.bolt_bending(70.0, 4.0)
    assert s4 == pytest.approx(225, abs=1)
    assert d4 == pytest.approx(0.077, abs=0.001)


def test_half_thread_bolt_alternative():
    """建議（不是必要）：半牙 M4 × 45。光桿離頭 21.5（l_s，推算），內側軸承、導輪板外側面都在光桿上；
    外側軸承、螺帽在完整螺紋上（螺紋從離頭 25 開始），螺帽鎖得下去。"""
    assert L.HALF_THREAD_LS == pytest.approx(21.5)
    assert L.HALF_THREAD_LG == pytest.approx(25.0)
    from tracks_cad import params as P
    from tracks_cad.parts import idler_bearings_z, idler_nut_z

    (i0, i1), _ = idler_bearings_z()
    n0, n1 = idler_nut_z()
    head = P.IDLER_PLATE_Y0
    on = lambda z: P.WHEEL_Y0 + z - head  # 區域 z → 離頭多遠
    assert P.IDLER_PLATE_Y1 - head == pytest.approx(8.0)  # 導輪板外側面在光桿上
    assert on(i1) < L.HALF_THREAD_LS  # 內側軸承整顆在光桿上
    assert on(n0) == pytest.approx(37.8, abs=0.01) and on(n1) == pytest.approx(42.8, abs=0.01)
    assert on(n0) - L.HALF_THREAD_LG >= 10  # 螺帽坐的地方離螺紋起點還有 10 mm 以上
    assert on(n0 - P.BEARING_W) > L.HALF_THREAD_LG  # 外側軸承（螺帽前 5 mm）在完整螺紋上
    s = L.half_thread_bolt_stress(70.0)
    assert s["root_shank"] == pytest.approx(225, abs=1)
    assert s["thread_start"] == pytest.approx(205, abs=1)
    assert s["max"] == s["root_shank"]
    assert L.half_thread_bolt_stress(150.0)["max"] == pytest.approx(482, abs=1)


def test_pla_gives_first():
    """2026-12-17 第二輪（使用者：「PLA應該會先凹陷吧？」）：照手算，先讓的是 PLA，不是螺栓。
    1. 螺栓頭壓在長槽兩邊那兩小塊（約 9.9 mm²）：夾緊 300 N 就 30 MPa（長時間上限約 10），用力鎖 1000 N 超過短時間降伏。
    2. 潛變後夾緊力約剩 1/3，沿長槽的摩擦 2μN 擋不住一般 70 N → 往後滑、履帶變鬆。
    3. 外側法蘭在 F 約 14 N 就開始翹邊；夾緊力最多擋約 115 N（300 N 夾緊）、鬆掉後約 36 N，超過才輪到螺栓自己扛。"""
    A, I, x = L.contact(L.HEAD_D, slot=True)
    assert A == pytest.approx(9.85, abs=0.05)
    assert 300 / A > 3 * L.PLA_LONG_OK_MPA
    assert 1000 / A > L.PLA_YIELD_SHORT_MPA[1]
    assert L.contact(L.P.SPACER_BODY_D, slot=True)[0] == pytest.approx(54.5, abs=0.1)
    keep = L.clamp_retained_fraction(A)
    assert 0.25 < keep < 0.4
    relaxed = 300 * keep
    assert L.friction_capacity(300, 0.3) == pytest.approx(180)
    assert max(L.friction_capacity(relaxed, mu) for mu in L.FRICTION_MU) < L.LOAD_CASES_N["一般"] + 10
    t = L.tilt(70, 300, (A, I, x))
    assert t["lift_F"] == pytest.approx(14.1, abs=0.2)
    assert t["couple_F"] == pytest.approx(114.7, abs=0.3)
    assert t["head_edge_at_couple"] > L.PLA_YIELD_SHORT_MPA[0]
    assert L.tilt(70, relaxed, (A, I, x))["couple_F"] < L.LOAD_CASES_N["一般"]
    # 垂直方向壓槽壁很小
    assert L.slot_wall_pressure(L.VERTICAL_CASES_N["最壞"]) < 2


def test_head_seat_options():
    """螺栓頭底下的長槽被填起來（長槽填塊）、接觸面回到整圈，或墊 M4 平墊圈 Ø9：300 N 的平均面壓 12.9、6.2 MPa。"""
    full = L.contact(L.HEAD_D, slot=False)[0]
    washer = L.contact(L.WASHER_D, slot=False)[0]
    assert 300 / full == pytest.approx(12.9, abs=0.1)
    assert 300 / washer == pytest.approx(6.2, abs=0.1)


