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
