"""舵機座「重量不靠螺絲」（2026-12-16 試做，還沒定案；v2 上的現行版仍是 #227 的外側加螺絲版）。

使用者在整合線問（整合線轉述）：「你評估一下，這樣鴨子的重量分攤，是不是都靠這兩顆螺絲？」
整合線問要維持採用的版本、還是試做重量壓在實心塑膠上的版本，使用者回答：「試做不靠螺絲版」。

做法：前後端牆在外側那段長高成擋唇，蓋子往內偏 LID_SLIDE 放下、再往外推，兩側舌片滑進擋唇下面的溝。
這裡檢查：溝往內開口、往外封住；推的整段路上蓋子不撞到任何零件；推到底舌片整段在擋唇下面；
壓條在擋唇那段、壓在舵機頂面平的那段；舵機座頂沒有熱熔螺母、蓋子只有後梁夾緊那 2 個孔；
新長出來的擋唇和柱子離鏈輪、履帶、底盤、支撐座都至少 3 mm；受力是手算估計（槓桿＋梁公式，不是應力分析），
數字寫在 cad/README.md，這裡核對同一套算法。#227 的數字照 v2 上 test_servo_cap.py 的算法抄下來對照。

同一天稍晚「擋唇加厚再看」（整合線問「舵機座要用哪一版？」，使用者回答：「擋唇加厚再看」，整合線轉述）：
擋唇在溝口厚 6 mm（加厚前 2）、溝深 4 mm、舌片吃進 3.5（加厚前 1.8）、長 14 mm（加厚前 9）；溝頂和舌片頂面都是 45° 斜面；
擋唇後面是實心塊（取代圓柱）。加厚前的數字在 BEFORE，用來對照。
"""

import json

import numpy as np
import pytest
import trimesh
from manifold3d import CrossSection

from tracks_cad import params as P
from tracks_cad.build import OUT_DIR
from tracks_cad.geom import box, cyl, to_trimesh
from tracks_cad.parts import (
    assembly_solids,
    cap_ribs,
    ledge_inserts,
    lid_tongue_x,
    lip_blocks,
    lip_groove_profile,
    lip_top_z,
    lip_tongue_profile,
    lip_wall_faces,
    plug_slot,
    pod_box,
    pod_xc,
    servo_box,
)

#: 新長出來的部分和其他零件至少要留的距離（和 #227 一樣）。
MIN_CLEAR = 3.0
#: 加厚前（`9137510`）的擋唇尺寸，手算對照用。
BEFORE = {"groove_d": 2.0, "engage": 1.8, "lip_t": 2.0, "lip_len": 9.0, "slide": 10.0}


@pytest.fixture(scope="module")
def placed(parts):
    return assembly_solids(list(parts.values()), kit="legless")


def _min_dist(a, b, margin=25.0) -> float:
    """a 的表面取樣點到 b 的最近距離（只看 b 外框加 margin 以內的點；都在外面就回 inf）。"""
    best = np.inf
    ta = to_trimesh(a)
    pts = np.vstack([ta.vertices, ta.sample(20000, seed=0)])
    tb = to_trimesh(b)
    lo, hi = tb.bounds
    sel = pts[np.all((pts >= lo - margin) & (pts <= hi + margin), axis=1)]
    if len(sel):
        _, d, _ = trimesh.proximity.closest_point(tb, sel)
        best = float(d.min())
    return best


def _is_hole(m, x, y, z, r):
    return (m.slice(z) ^ CrossSection.circle(r, 32).translate([x, y])).area() < 1e-3


def _new_pod_parts(pod):
    """舵機座新長出來的部分：舵機座頂以上（擋唇）＋舵機座 x 範圍以外（實心塊）。"""
    x0, x1, _, _, _, z1 = pod_box()
    return (pod ^ box(-400, 400, -400, 400, z1 + 0.01, 200)) + (pod ^ box(-400, x0, -400, 400, -50, 200)) + (pod ^ box(x1, 400, -400, 400, -50, 200))


def _inside(m, x, y, z, h=0.01) -> bool:
    return (m ^ box(x - h, x + h, y - h, y + h, z - h, z + h)).volume() > 1e-7


# ---------------------------------------------------------------- 幾何
def test_lips_symmetric_and_outboard():
    """擋唇、溝、實心塊對舵機座 x 中心對稱（蓋子才能左右共用），在受力那一側：溝的範圍包住壓條。"""
    (a0, a1, ay0, ay1, *_), (b0, b1, by0, by1, *_) = lip_blocks()
    assert (a0 + b1) / 2 == pytest.approx(pod_xc()) and (a1 + b0) / 2 == pytest.approx(pod_xc())
    assert (ay0, ay1) == (by0, by1) == P.LIP_Y
    xa, xb = lip_wall_faces()
    assert (xa + xb) / 2 == pytest.approx(pod_xc())
    tx0, tx1 = lid_tongue_x()
    assert (tx0 + tx1) / 2 == pytest.approx(pod_xc())
    for r in cap_ribs():
        assert P.LIP_Y[0] <= r[2] and r[3] <= P.LIP_Y[1]


def test_lip_dimensions():
    """擋唇加厚後的尺寸：溝口那裡擋唇厚 6、溝深 4（舌片吃進 3.5）、長 14；推 15 mm（擋唇長＋1）。"""
    z1 = pod_box()[5]
    assert lip_top_z() - (z1 + P.CAP_T + P.LIP_CLEAR) == pytest.approx(6.0)
    assert P.LIP_GROOVE_D == 4.0 and P.LIP_TONGUE_D == 3.5
    assert P.LIP_Y[1] - P.LIP_Y[0] == pytest.approx(14.0)
    assert P.LID_SLIDE == pytest.approx(P.LIP_Y[1] - P.LIP_Y[0] + 1.0)
    # 擋唇頂不高過履帶頂（上限的理由，見 README）
    assert lip_top_z() <= P.WHEEL_Z + P.R_P + P.BELT_T / 2
    # 舌片尖端還有 1 mm 厚
    assert P.CAP_T - P.LIP_TONGUE_D == pytest.approx(1.0)


@pytest.mark.parametrize("u", [0.3, 1.0, 2.0, 3.0, 3.4])
def test_groove_and_tongue_45deg(parts, u):
    """溝頂、舌片頂面都是 45°：在溝口往裡 u 的地方，溝頂高 CAP_T＋LIP_CLEAR−u、舌片頂高 CAP_T−u（舵機座頂起算）。前後兩道都查。"""
    pod, cap = parts["servo_pod_left"].solid, parts["servo_cap"].solid
    z1 = pod_box()[5]
    y = sum(P.LIP_Y) / 2
    for xi, sgn in zip(lip_wall_faces(), (-1.0, 1.0)):
        x = xi + sgn * u
        roof, top = z1 + P.CAP_T + P.LIP_CLEAR - u, z1 + P.CAP_T - u
        assert _inside(pod, x, y, roof + 0.1) and not _inside(pod, x, y, roof - 0.1)
        assert _inside(cap, x, y, top - 0.1) and not _inside(cap, x, y, top + 0.1)


def test_groove_open_inward_closed_outward(parts):
    """溝：往內那端開口（有 LIP_RAMP_H 的導入斜坡），往外那端封住（蓋子推到底就停）；溝上面是擋唇（實心）。"""
    pod = parts["servo_pod_left"].solid
    z1 = pod_box()[5]
    u = 1.0
    zg = z1 + P.CAP_T - u - 0.5  # 溝裡（舌片頂面以下）
    zl = lip_top_z() - 1.0  # 擋唇裡
    for xi, sgn in zip(lip_wall_faces(), (-1.0, 1.0)):
        x = xi + sgn * u
        for y in np.linspace(P.LIP_Y[0] + 0.5, P.LIP_Y[1] - 0.5, 6):
            assert not _inside(pod, x, y, zg), ("溝裡要是空的", y)
            assert _inside(pod, x, y, zl), ("擋唇要是實心", y)
        assert _inside(pod, x, P.LIP_Y[1] + 0.5, zg)  # 往外那端封住
        assert not _inside(pod, x, P.LIP_Y[0] - 0.5, zg) and not _inside(pod, x, P.LIP_Y[0] - 0.5, zl)
        # 導入斜坡：擋唇往內那端，溝頂比正常高 LIP_RAMP_H；往外 LIP_RAMP_L 以後回到正常
        roof = z1 + P.CAP_T + P.LIP_CLEAR - u
        assert not _inside(pod, x, P.LIP_Y[0] + 0.2, roof + P.LIP_RAMP_H * 0.8)
        assert _inside(pod, x, P.LIP_Y[0] + P.LIP_RAMP_L + 0.5, roof + 0.1)


def test_tongues_engaged_under_lips(parts):
    """推到底：俯視時舌片在擋唇下面的面積，每邊約 3.5 × 13.8 mm（加厚前 1.8 × 8.8）。"""
    pod, cap = parts["servo_pod_left"].solid, parts["servo_cap"].solid
    lip_plan = pod.slice(lip_top_z() - 0.5)
    tongue_plan = cap.slice(pod_box()[5] + 0.5)
    engaged = (lip_plan ^ tongue_plan).area()
    each = P.LIP_TONGUE_D * (P.LIP_Y[1] - P.LIP_CLEAR - P.LIP_Y[0])
    assert engaged == pytest.approx(2 * each, rel=0.02)
    assert each / (BEFORE["engage"] * (BEFORE["lip_len"] - 0.2)) > 3.0


@pytest.mark.parametrize("s", list(np.linspace(0.0, P.LID_SLIDE, 6)))
def test_lid_slides_in_without_collision(placed, s):
    """蓋子從往內偏 LID_SLIDE 的位置一路推到底：除了壓條壓在舵機上，不撞到任何零件（左邊算，右邊鏡像）。"""
    cap = placed["servo_cap"][0].translate([0, -s, 0])
    rib = union_ribs().translate([0, -s, 0])
    for key, ms in placed.items():
        if key == "servo_cap":
            continue
        for m in ms:
            assert (cap ^ m).volume() < 1e-3, (key, s)
    from tracks_cad.parts import servo_boxes

    assert ((cap - rib) ^ servo_boxes()[0]).volume() < 1e-3


def union_ribs():
    from tracks_cad.geom import union_all

    return union_all([box(*r) for r in cap_ribs()])


def test_lid_drops_in_at_start_position(placed):
    """往內偏 LID_SLIDE 的位置，蓋子可以從上面直直放下來、拿起來（舌片不在擋唇下面），
    路上不撞到任何零件（支撐座、底盤都裝著）：換舵機不用拆支撐座。"""
    cap = placed["servo_cap"][0].translate([0, -P.LID_SLIDE, 0])
    for h in (0.5, 2.0, 5.0, 10.0, 20.0, 40.0, 60.0):
        lifted = cap.translate([0, 0, h])
        for key, ms in placed.items():
            if key == "servo_cap":
                continue
            for m in ms:
                assert (lifted ^ m).volume() < 1e-3, (key, h)


def test_ribs_press_servo_on_flat_face():
    """壓條底面比舵機頂面低 0.2 mm，在舵機槽裡面、只壓在舵機頂面平的那段（上游模型：x 出軸前 −7～+33、y 到出軸面往內 2.75）。"""
    sx0, sx1, sy0, sy1, sz0, sz1 = servo_box()
    c = P.SERVO_CLEAR
    for x0, x1, y0, y1, z0, z1 in cap_ribs():
        assert z0 == pytest.approx(sz1 - P.CAP_RIB_PRELOAD)
        assert z1 - z0 == pytest.approx(c + P.CAP_RIB_PRELOAD)  # 壓條高 0.5 mm
        assert -7.0 <= x0 - P.X_DRIVE and x1 - P.X_DRIVE <= 33.0
        assert P.SERVO_TOP_Y - y1 >= 2.75 - 1e-9
        assert (x0 + x1) / 2 == pytest.approx(pod_xc())


def test_ribs_do_not_block_plug_slot():
    for r in cap_ribs():
        assert (box(*r) ^ plug_slot(P.LEDGE_Y0 - 1, servo_box()[2])).volume() < 1e-9


def test_no_inserts_on_pod_top_only_clamp_holes_in_cap(parts):
    """舵機座頂沒有熱熔螺母（#227 的 4 個拿掉；擋唇後面的實心塊沒有孔、內側柱子拿掉）；蓋子只有後梁夾緊那 2 個孔。"""
    pod, cap = parts["servo_pod_left"].solid, parts["servo_cap"].solid
    x0, x1, y0, _, _, z1 = pod_box()
    for b in lip_blocks():
        assert not _is_hole(pod, (b[0] + b[1]) / 2, (b[2] + b[3]) / 2, z1 - 1.0, 0.5)
    xc = pod_xc()
    for x in (xc - 21.0, xc + 21.0):  # #227 的內側螺絲柱
        assert (pod.slice(z1 - 1.0) ^ CrossSection.circle(4.0, 32).translate([x, y0 - 4.0])).area() < 1e-3
    holes = [p for p in cap.slice(P.CHASSIS_Z1 + 1.0).to_polygons() if _signed_area(p) < 0]
    small = [p for p in holes if abs(_signed_area(p)) < 20.0]
    assert len(small) == 2
    for x, y in ledge_inserts():
        assert _is_hole(cap, x, y, P.CHASSIS_Z1 + 1.0, P.M3_CLEAR / 2 - 0.1)


def _signed_area(poly) -> float:
    p = np.asarray(poly)
    return 0.5 * float(np.dot(p[:, 0], np.roll(p[:, 1], -1)) - np.dot(p[:, 1], np.roll(p[:, 0], -1)))


def test_pod_and_cap_still_left_right_common(parts):
    """舵機座左右鏡像、蓋子對 x 中心對稱（右邊用同一件轉 180°）。"""
    cap = parts["servo_cap"].solid
    flipped = cap.mirror([1, 0, 0]).translate([2 * pod_xc(), 0, 0])
    assert (cap ^ flipped).volume() == pytest.approx(cap.volume(), rel=1e-4)


@pytest.mark.parametrize("key", ["drive_sprocket", "track_belt", "chassis", "saddle_legless", "hip_bracket", "idler_sprocket"])
def test_new_parts_clear_of_others(placed, key):
    """新長出來的部分（擋唇、實心塊）離其他零件至少 3 mm。左邊算（右邊是鏡像）。"""
    new = _new_pod_parts(placed["servo_pod_left"][0])
    for other in placed[key]:
        assert _min_dist(new, other) >= MIN_CLEAR, key


def test_block_gap_to_sprocket_boss():
    """實心塊（從舵機座底長上來）外緣到驅動鏈輪凸台（y = HORN_FACE_Y 起）3.2 mm（和 #227 的柱子一樣）。"""
    assert P.HORN_FACE_Y - lip_blocks()[0][3] == pytest.approx(3.2, abs=0.01)


def test_ground_clearance_unchanged(placed):
    """舵機座、蓋子底下沒有螺絲頭；最低點和 #227 一樣（z 8.51，門檻 GROUND_CLEAR 8）。"""
    for key in ("servo_pod_left", "servo_pod_right", "servo_cap"):
        for m in placed[key]:
            assert m.bounding_box()[2] >= P.GROUND_CLEAR
    assert pod_box()[4] == pytest.approx(8.51, abs=0.01)


def test_clamp_screws_reachable_from_above(placed):
    """後梁夾緊兩顆螺絲正上方：頭（Ø6.5）以上、半徑 6 mm（細握把起子）一路到 z 120，沒有零件擋住。"""
    zt = pod_box()[5] + P.CAP_T
    for x, y in ledge_inserts():
        for s in (1, -1):
            reach = cyl("z", (x, s * y, 0), 6.0, zt + 0.05, 120.0, 32)
            for key, ms in placed.items():
                for m in ms:
                    assert (m ^ reach).volume() < 1e-6, key


# ---------------------------------------------------------------- 受力手算（估計，不是應力分析）
E_RANGE = (2000.0, 3500.0)  # 列印 PLA 的彈性模數（MPa）大概範圍，實際看填充、層向


def _f():
    st = json.loads((OUT_DIR / "parts.json").read_text())["legless"]["stability_estimate"]
    return st["total_kg"] * 9.81 * (P.X_IDLER - st["com_mm"][0]) / P.CENTER_DIST / 2


def _lever(y_top):
    """舵機當槓桿：力 f 在履帶中心往上推；蓋子在 y_top 往下壓（R_cap）、舵機座底板在舵機內側下緣往上頂（R_floor）。"""
    f = _f()
    sy0 = servo_box()[2]
    r_floor = f * (P.TRACK_YC - y_top) / (y_top - sy0)
    return f, f + r_floor, r_floor


def test_lever_loads():
    """#227 的算法（蓋子壓在舵機外側上緣 y 94.75）R_cap 12.4 N；壓條實際停在 y 91（兩個版本都是），用 91 算是 13.8 N。
    R_floor：舵機內側下緣壓在舵機座底板。底板和舵機座一體，所以這一點兩個版本都不經過螺絲；
    整合線提的「舵機從下面放、底蓋只管抬車」的版本，這個力會落在底蓋和它的螺絲上（見 README）。"""
    f, r_cap_227, _ = _lever(servo_box()[3])
    assert f == pytest.approx(7.6, abs=0.1)
    assert r_cap_227 == pytest.approx(12.4, abs=0.1)
    _, r_cap, r_floor = _lever(P.CAP_RIB_Y[1])
    assert r_cap == pytest.approx(13.8, abs=0.1)
    assert r_floor == pytest.approx(6.2, abs=0.1)


def _w():
    return _lever(P.CAP_RIB_Y[1])[1] / 2  # 每邊擋唇的垂直力


def _contact_len():
    """舌片和擋唇沿 y 重疊的長度。"""
    return P.LIP_Y[1] - P.LIP_CLEAR - P.LIP_Y[0]


def test_contact_pressures():
    """每個接觸面的平均面壓（MPa，靜態）。

    - 舵機頂面 → 壓條：0.12（沒變）。
    - 舌片 → 擋唇：45° 斜面，法向力 = 垂直力 × √2，斜面寬 3.5 × √2：約 0.14（加厚前平面 1.8 × 8.8：0.44）。
    """
    w = _w()
    rib = cap_ribs()[0]
    p_rib = 2 * w / ((rib[1] - rib[0]) * (rib[3] - rib[2]))
    p_lip = w * np.sqrt(2) / (P.LIP_TONGUE_D * np.sqrt(2) * _contact_len())
    p_before = w / (BEFORE["engage"] * (BEFORE["lip_len"] - 0.2))
    assert p_rib == pytest.approx(0.125, abs=0.005)
    assert p_lip == pytest.approx(0.14, abs=0.01)
    assert p_before == pytest.approx(0.44, abs=0.01)


def test_lip_root_estimate():
    """擋唇根部（溝最裡面那個垂直面：高 = 擋唇頂到溝底最低的溝頂、長 14）：垂直力在舌片接觸面的中點，
    力臂 = 溝深 − 舌片吃進的一半。彎曲約 0.07 MPa、剪切約 0.05 MPa（加厚前 2 mm 平板：1.3、0.38）。"""
    w = _w()
    z1 = pod_box()[5]
    h = lip_top_z() - (z1 + P.CAP_T + P.LIP_CLEAR - P.LIP_GROOVE_D)
    length = P.LIP_Y[1] - P.LIP_Y[0]
    arm = P.LIP_GROOVE_D - P.LIP_TONGUE_D / 2
    sigma = w * arm / (length * h**2 / 6)
    tau = w / (length * h)
    assert h == pytest.approx(10.0)
    assert sigma == pytest.approx(0.067, abs=0.005)
    assert tau == pytest.approx(0.05, abs=0.005)
    # 加厚前
    arm0 = 0.2 + BEFORE["engage"] / 2
    s0 = w * arm0 / (BEFORE["lip_len"] * BEFORE["lip_t"] ** 2 / 6)
    assert s0 == pytest.approx(1.3, abs=0.1)
    assert w / (BEFORE["lip_len"] * BEFORE["lip_t"]) == pytest.approx(0.38, abs=0.02)


def test_tongue_root_estimate():
    """現在最薄的受力斷面是舌片（蓋子那側）：在溝口厚 4.5、往裡越來越薄。
    溝口那個斷面：力在接觸面中點（往裡 1.75），約 0.25 MPa；往裡 2 mm（厚 2.5）只剩外面那段的力，約 0.15 MPa。"""
    w = _w()
    length = _contact_len()
    d = P.LIP_TONGUE_D
    s_mouth = w * d / 2 / (length * P.CAP_T**2 / 6)
    frac = (d - 2.0) / d
    s_2 = w * frac * (d - 2.0) / 2 / (length * (P.CAP_T - 2.0) ** 2 / 6)
    assert s_mouth == pytest.approx(0.26, abs=0.02)
    assert s_2 == pytest.approx(0.15, abs=0.02)


def test_wedge_pushes_walls_out():
    """45° 斜面：每邊擋唇除了往上被頂，也被往外推（和垂直力一樣大，約 6.9 N）。實心塊在舵機座頂那層（9.5 × 14）
    當懸臂，力臂到接觸面中點約 2.95 mm：彎曲約 0.1 MPa。蓋子沿 x 被兩邊擠壓，約 6.9 N。"""
    w = _w()
    arm = P.CAP_T + P.LIP_CLEAR - P.LIP_TONGUE_D / 2
    t = P.POD_WALL + P.LIP_BLOCK_OUT
    sigma = w * arm / ((P.LIP_Y[1] - P.LIP_Y[0]) * t**2 / 6)
    assert sigma == pytest.approx(0.1, abs=0.01)


def test_wall_tension_across_layers(parts):
    """擋唇把蓋子往上頂的力拉回舵機座：溝那幾層（最細）的斷面是溝後面的實心塊，每邊約 77 mm² 以上，
    R_cap / 2 拉著，跨層的拉應力約 0.09 MPa（加厚前 63 mm²、0.11）。列印 PLA 層間拉伸強度一般估 10 MPa 以上（沒有查實測值）。"""
    pod = parts["servo_pod_left"].solid
    x0, x1, _, _, _, z1 = pod_box()
    w = _w()
    worst = np.inf
    for dz in (0.3, 1.0, 2.0, 3.0, 4.0):
        cs = pod.slice(z1 + dz)
        for xa in (x0 - 10.0, x1 - P.POD_WALL):
            area = (cs ^ CrossSection.square([13.0, P.LIP_Y[1] - P.LIP_Y[0] + 3.0]).translate([xa, P.LIP_Y[0] - 1.5])).area()
            worst = min(worst, area)
    assert worst > 75.0
    assert w / worst < 0.1


def _strip(t, b):
    return b * t**3 / 12


#: 蓋子窄條模型的寬度：三個版本都取 9 mm（加厚前擋唇的長度），只為了互相比較；忽略整片蓋板一起受力，偏保守。
STRIP_B = 9.0


def _span():
    """蓋子兩端支點的距離：擋唇接觸面中點（溝口往裡 LIP_TONGUE_D / 2）。"""
    xa, xb = lip_wall_faces()
    return (xb - xa) + P.LIP_TONGUE_D


def test_cap_bending_same_strip_model_all_versions():
    """蓋子沿 x 彎（窄條梁，寬 9 mm）：

    - 加厚後：跨 49.3 mm、4.5 mm 厚：0.09～0.15 mm。
    - 加厚前：跨 47.8 mm：0.08～0.14 mm（擋唇加厚不是為了這個，蓋子幾乎一樣）。
    - #227：跨 55.8 mm、3 mm 厚、力在 ±12 mm 兩點：0.54～0.94 mm。
      #227 自己的手算（README）只算了沿 y 的彎（0.015～0.026 mm），沒算這個方向；都要等試配才知道真的多少。
    """
    r_cap = 2 * _w()
    x0, x1, *_ = pod_box()
    i_new = _strip(P.CAP_T, STRIP_B)
    span = _span()
    new = [5 * r_cap * span**3 / (384 * e * i_new) for e in E_RANGE]
    assert span == pytest.approx(49.3, abs=0.05)
    assert new[0] == pytest.approx(0.15, abs=0.01) and new[1] == pytest.approx(0.09, abs=0.01)
    span0 = (x1 - x0) - 2 * (P.POD_WALL - BEFORE["groove_d"] / 2)
    before = [5 * r_cap * span0**3 / (384 * e * i_new) for e in E_RANGE]
    assert span0 == pytest.approx(47.8, abs=0.05)
    assert before[0] == pytest.approx(0.14, abs=0.01) and before[1] == pytest.approx(0.08, abs=0.01)
    m = r_cap / 4 * (span - P.CAP_RIB_HALF_L)
    assert m / (STRIP_B * P.CAP_T**2 / 6) == pytest.approx(3.5, abs=0.1)
    # #227（數字照 v2 上的幾何：外側柱子在端牆外 2 mm、蓋板 3 mm、壓條在 x 中心 ±12）
    span_227 = (x1 - x0) + 2 * 2.0
    a = span_227 / 2 - 12.0
    i_227 = _strip(3.0, 9.0)
    old = [(r_cap / 2) * a * (3 * span_227**2 - 4 * a**2) / (24 * e * i_227) for e in E_RANGE]
    assert old[0] == pytest.approx(0.94, abs=0.02) and old[1] == pytest.approx(0.54, abs=0.02)


def _preload(span):
    return [384 * e * _strip(P.CAP_T, STRIP_B) * P.CAP_RIB_PRELOAD / (5 * span**3) for e in E_RANGE]


def test_rib_preload_estimate():
    """壓條多壓 0.2 mm 的夾緊力（同一個窄條模型）：約 18～31 N（加厚前 19～34），比靜態把舵機往上頂的 13.8 N 大，
    所以車放在地上時舵機不會把蓋子再頂起來；夾緊力的反作用也落在擋唇（壓條在擋唇那段），不經過後梁夾緊螺絲。"""
    pre = _preload(_span())
    assert pre[0] == pytest.approx(17.5, abs=0.5) and pre[1] == pytest.approx(30.6, abs=0.5)
    assert pre[0] > 2 * _w()


def test_slide_force_estimate():
    """推進去的力（摩擦係數取 0.3）：蓋子在兩個面上滑——壓條在舵機頂面（法向力＝夾緊力），
    舌片在擋唇下面（45° 斜面，法向力合計＝夾緊力 × √2）。約 13～22 N。

    加厚前（平面）是 0.3 × 2 × 夾緊力，約 12～20 N。之前報的 6～10 N 只算了一個面，少算了一半。
    """
    pre = _preload(_span())
    push = [0.3 * (1 + np.sqrt(2)) * p for p in pre]
    assert push[0] == pytest.approx(12.7, abs=0.3) and push[1] == pytest.approx(22.2, abs=0.4)
    x0, x1, *_ = pod_box()
    pre0 = _preload((x1 - x0) - 2 * (P.POD_WALL - BEFORE["groove_d"] / 2))
    push0 = [0.3 * 2 * p for p in pre0]
    assert push0[0] == pytest.approx(11.5, abs=0.3) and push0[1] == pytest.approx(20.2, abs=0.4)


def test_lip_top_height():
    """擋唇頂 z 47.5：比履帶頂（z 48.3）低。"""
    assert lip_top_z() == pytest.approx(pod_box()[5] + P.CAP_T + P.LIP_CLEAR + P.LIP_T)
    assert lip_top_z() == pytest.approx(47.53, abs=0.01)
