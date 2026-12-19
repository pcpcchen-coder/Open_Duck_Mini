"""導輪長槽填塊（2026-12-18 採用；底盤已經印了，不改 chassis.stl）。

使用者（整合線轉述）：「我不覺得螺絲會彎誒...那個螺絲孔...PLA應該會先凹陷吧？」、「已經印了, 那個螺絲孔要想想怎樣好」。
前後兩塊 PLA 把 M4 前後的長槽填滿：履帶拉力經後面那塊壓在長槽後端（純受壓），M4 頭底下的長槽被填起來。
這裡核對：每個位置兩塊都不碰底盤、不碰螺栓、把長槽填滿；深度和導輪板一樣；M4 頭的接觸面變大；
底盤 STL 沒改；列印那一組的大小。全部是 CAD 幾何和手算，沒有實物、沒有切片。
"""

import math
from pathlib import Path

import pytest

from tracks_cad import idler_loads as L
from tracks_cad import params as P
from tracks_cad.geom import box, cyl
from tracks_cad.parts import build_chassis, build_slot_filler_set, slot_filler_pair

STL = Path(__file__).resolve().parents[2] / "stl"


@pytest.fixture(scope="module")
def chassis():
    return build_chassis()


@pytest.mark.parametrize("xb", P.FILLER_POSITIONS)
def test_fillers_fit_slot_and_bolt(chassis, xb):
    rear, front = slot_filler_pair(xb)
    shank = cyl("y", (xb, 0, P.WHEEL_Z), 1.975, P.IDLER_PLATE_Y0 - 5, P.IDLER_PLATE_Y1 + 5, 48)
    for m in (rear, front):
        assert (chassis ^ m).volume() == pytest.approx(0.0, abs=1e-6)
        assert (shank ^ m).volume() == pytest.approx(0.0, abs=1e-6)
        _, y0, _, _, y1, _ = m.bounding_box()
        assert (y0, y1) == pytest.approx((P.IDLER_PLATE_Y0, P.IDLER_PLATE_Y1))  # 兩面和導輪板齊平
    # 長槽（導輪板裡面）被填塊和螺栓填掉 ≥ 85 %（實測約 89 %；剩下的是上下各 0.1、螺栓周圍的間隙、削掉的尖角）
    void = box(69.0, 83.0, P.IDLER_PLATE_Y0 + 0.01, P.IDLER_PLATE_Y1 - 0.01, P.WHEEL_Z - 3, P.WHEEL_Z + 3) - chassis
    assert ((rear + front + shank) ^ void).volume() / void.volume() >= 0.85
    # 中線上的厚度：後面那塊 xb − 72、前面那塊 80 − xb；外形最長 = 厚度 + R 2.1 − 削掉的 1.5（卡尺量得到）
    assert rear.bounding_box()[3] - rear.bounding_box()[0] == pytest.approx(xb - 72 + P.FILLER_R - 1.5, abs=0.02)
    assert front.bounding_box()[3] - front.bounding_box()[0] == pytest.approx(80 - xb + P.FILLER_R - 1.5, abs=0.02)


def test_head_contact_restored(chassis):
    """M4 頭（Ø7）在導輪板內側面上的接觸面：長槽空著約 9.9 mm²，填了以後 ≥ 20 mm²（扣掉間隙）。"""
    xb = P.X_IDLER
    rear, front = slot_filler_pair(xb)
    y = P.IDLER_PLATE_Y0
    ring = cyl("y", (xb, 0, P.WHEEL_Z), 3.5, y, y + 0.2, 96) - cyl("y", (xb, 0, P.WHEEL_Z), P.M4_CLEAR / 2, y - 1, y + 1, 48)
    plate_only = (chassis ^ ring).volume() / 0.2
    filled = ((chassis + rear + front) ^ ring).volume() / 0.2
    assert plate_only == pytest.approx(L.contact(L.HEAD_D, slot=True)[0], rel=0.03)
    assert filled >= 20.0


def test_set_layout():
    """一組 14 塊（7 個位置 × 前後），站著印、高 8，放得進一小塊列印板。"""
    s = build_slot_filler_set()
    assert len(s.decompose()) == 2 * len(P.FILLER_POSITIONS)
    x0, y0, z0, x1, y1, z1 = s.bounding_box()
    assert z1 - z0 == pytest.approx(P.IDLER_PLATE_T)
    assert x1 - x0 < 30 and y1 - y0 < 60


#: 使用者已經印好的底盤：v2 commit 28733c2（#230 合併後）的 stl/chassis.stl，大小和 SHA-256。
#: 比對檔案內容、不靠 git，CI 的淺層 checkout 也能跑。真的要改底盤時這兩個常數也要改，改之前先確認使用者要不要重印。
PRINTED_CHASSIS_BYTES = 143284
PRINTED_CHASSIS_SHA256 = "de9aa757d3e5a5c20656d7d1b9afa71057997a5b8be58dae0fa891d0bce8f6cf"


def test_chassis_not_changed():
    """底盤已經印了（使用者 2026-12-17：「已經印了」，整合線轉述）：chassis.stl 要和印好的那版（28733c2）位元相同，長槽填塊不碰它。"""
    import hashlib

    data = (STL / "chassis.stl").read_bytes()
    assert len(data) == PRINTED_CHASSIS_BYTES
    assert hashlib.sha256(data).hexdigest() == PRINTED_CHASSIS_SHA256


def test_filler_hand_calcs():
    """手算（估計）：履帶拉力壓長槽後端 一般 2.1、最壞 4.5 MPa；M4 頭 300 N 12.9 MPa（原本 30）。
    彎矩：夾緊 300 N 時一般情況夾緊的兩個面就擋得住；夾緊力潛變到約 93 N 後，一般情況填塊邊緣約 22 MPa（長時間會慢慢歪），
    最壞 150 N 約 70 MPa（超過短時間降伏，填塊邊緣會被壓凹）。"""
    c = L.filler_capture(70, 300)
    assert c["slot_end"] == pytest.approx(2.1, abs=0.05)
    assert c["head"] == pytest.approx(12.9, abs=0.1)
    assert c["tilt_p"] == pytest.approx(c["shank"])  # 夾緊擋得住彎矩，只剩平均面壓
    relaxed = 300 * L.clamp_retained_fraction(L.contact(L.HEAD_D, slot=True)[0])
    assert L.filler_capture(70, relaxed)["tilt_p"] == pytest.approx(21.7, abs=0.5)
    assert L.filler_capture(150, relaxed)["tilt_p"] > L.PLA_YIELD_SHORT_MPA[1]
    assert L.filler_capture(150, 300)["slot_end"] < L.PLA_LONG_OK_MPA
    assert not math.isnan(c["tilt_p"])
