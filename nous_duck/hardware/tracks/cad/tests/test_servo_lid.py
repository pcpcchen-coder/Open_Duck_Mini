"""舵機座「重量不靠螺絲」（2026-12-16 試做，還沒定案；v2 上的現行版仍是 #227 的外側加螺絲版）。

使用者在整合線問（整合線轉述）：「你評估一下，這樣鴨子的重量分攤，是不是都靠這兩顆螺絲？」
整合線問要維持採用的版本、還是試做重量壓在實心塑膠上的版本，使用者回答：「試做不靠螺絲版」。

做法：前後端牆在外側那段長高成擋唇，蓋子往內偏 LID_SLIDE 放下、再往外推，兩側舌片滑進擋唇下面的溝。
這裡檢查：溝往內開口、往外封住；推的整段路上蓋子不撞到任何零件；推到底舌片整段在擋唇下面；
壓條在擋唇那段、壓在舵機頂面平的那段；舵機座頂沒有熱熔螺母、蓋子只有後梁夾緊那 2 個孔；
新長出來的擋唇和柱子離鏈輪、履帶、底盤、支撐座都至少 3 mm；受力是手算估計（槓桿＋梁公式，不是應力分析），
數字寫在 cad/README.md，這裡核對同一套算法。#227 的數字照 v2 上 test_servo_cap.py 的算法抄下來對照。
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
    lip_grooves,
    lip_posts,
    lip_top_z,
    plug_slot,
    pod_box,
    pod_xc,
    servo_box,
)

#: 新長出來的部分和其他零件至少要留的距離（和 #227 一樣）。
MIN_CLEAR = 3.0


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
    """舵機座新長出來的部分：舵機座頂以上（擋唇）＋舵機座 x 範圍以外（柱子）。"""
    x0, x1, _, _, _, z1 = pod_box()
    return (pod ^ box(-400, 400, -400, 400, z1 + 0.01, 200)) + (pod ^ box(-400, x0, -400, 400, -50, 200)) + (pod ^ box(x1, 400, -400, 400, -50, 200))


# ---------------------------------------------------------------- 幾何
def test_lips_symmetric_and_outboard():
    """擋唇（溝）和柱子對舵機座 x 中心對稱（蓋子才能左右共用），在受力那一側：溝的範圍包住壓條。"""
    (xa, ya), (xb, yb) = lip_posts()
    assert ya == yb == P.LIP_POST_Y
    assert (xa + xb) / 2 == pytest.approx(pod_xc(), abs=1e-9)
    g0, g1 = lip_grooves()
    assert (g0[0] + g1[1]) / 2 == pytest.approx(pod_xc(), abs=1e-9)
    assert P.LIP_Y == pytest.approx((P.LIP_POST_Y - P.LIP_POST_R, P.LIP_POST_Y + P.LIP_POST_R))
    for r in cap_ribs():
        assert P.LIP_Y[0] <= r[2] and r[3] <= P.LIP_Y[1]


def test_groove_open_inward_closed_outward(parts):
    """溝：往內那端開口（舌片從這裡滑進來）、往外那端封住（蓋子推到底就停）；溝上面是擋唇（實心）。"""
    pod = parts["servo_pod_left"].solid
    z1 = pod_box()[5]
    zg = z1 + P.CAP_T / 2
    zl = z1 + P.CAP_T + P.LIP_CLEAR + P.LIP_T / 2
    for g in lip_grooves():
        xm = (g[0] + g[1]) / 2
        probe_xy = CrossSection.square([0.6, 0.6]).translate([xm - 0.3, 0])
        for y in np.linspace(P.LIP_Y[0] + 0.5, P.LIP_Y[1] - 0.5, 5):
            p = probe_xy.translate([0, y - 0.3])
            assert (pod.slice(zg) ^ p).area() < 1e-6, ("溝裡要是空的", y)
            assert (pod.slice(zl) ^ p).area() == pytest.approx(0.36, rel=1e-3), ("擋唇要是實心", y)
        # 往外那端封住
        p = probe_xy.translate([0, P.LIP_Y[1] + 0.5])
        assert (pod.slice(zg) ^ p).area() == pytest.approx(0.36, rel=1e-3)
        # 往內那端（擋唇前）上面沒有東西擋住舌片
        p = probe_xy.translate([0, P.LIP_Y[0] - 1.0])
        assert (pod.slice(zg) ^ p).area() < 1e-6 and (pod.slice(zl) ^ p).area() < 1e-6


def test_tongues_engaged_under_lips(parts):
    """推到底：兩側舌片在擋唇正下方的面積（俯視）每邊 ≥ 1.8 × 9 mm 扣掉間隙。"""
    pod, cap = parts["servo_pod_left"].solid, parts["servo_cap"].solid
    z1 = pod_box()[5]
    lip_plan = pod.slice(z1 + P.CAP_T + P.LIP_CLEAR + P.LIP_T / 2)
    tongue_plan = cap.slice(z1 + P.CAP_T / 2)
    engaged = (lip_plan ^ tongue_plan).area()
    each = (P.LIP_GROOVE_D - P.LIP_CLEAR) * (P.LIP_Y[1] - P.LIP_Y[0] - P.LIP_CLEAR)
    assert engaged == pytest.approx(2 * each, rel=0.02)
    tx0, tx1 = lid_tongue_x()
    assert (tx0 + tx1) / 2 == pytest.approx(pod_xc())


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
    """舵機座頂沒有熱熔螺母（#227 的 4 個拿掉；外側柱子是實心、內側柱子拿掉）；蓋子只有後梁夾緊那 2 個孔。"""
    pod, cap = parts["servo_pod_left"].solid, parts["servo_cap"].solid
    x0, x1, y0, _, _, z1 = pod_box()
    for x, y in lip_posts():
        assert not _is_hole(pod, x, y, z1 - 1.0, 0.5)
    xc = pod_xc()
    for x in (xc - 21.0, xc + 21.0):  # #227 的內側螺絲柱
        assert (pod.slice(z1 - 1.0) ^ CrossSection.circle(P.LIP_POST_R - 0.5, 32).translate([x, y0 - 4.0])).area() < 1e-3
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
    """新長出來的部分（擋唇、柱子）離其他零件至少 3 mm。左邊算（右邊是鏡像）。"""
    new = _new_pod_parts(placed["servo_pod_left"][0])
    for other in placed[key]:
        assert _min_dist(new, other) >= MIN_CLEAR, key


def test_post_gap_to_sprocket_boss():
    """柱子外緣到驅動鏈輪凸台（y = HORN_FACE_Y 起）3.2 mm（和 #227 一樣）。"""
    assert P.HORN_FACE_Y - (P.LIP_POST_Y + P.LIP_POST_R) == pytest.approx(3.2, abs=0.01)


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


def test_contact_pressures():
    """每個接觸面的平均面壓（MPa，靜態）：都在 0.5 MPa 以下。"""
    f, r_cap, r_floor = _lever(P.CAP_RIB_Y[1])
    rib = cap_ribs()[0]
    rib_area = (rib[1] - rib[0]) * (rib[3] - rib[2])
    engage = (P.LIP_GROOVE_D - P.LIP_CLEAR) * (P.LIP_Y[1] - P.LIP_Y[0] - P.LIP_CLEAR)
    p_rib = r_cap / rib_area  # 舵機頂面 → 壓條
    p_lip = r_cap / 2 / engage  # 舌片 → 擋唇（每邊）
    assert p_rib == pytest.approx(0.125, abs=0.005)
    assert p_lip == pytest.approx(0.44, abs=0.01)
    assert max(p_rib, p_lip) < 0.5


def test_lip_root_estimate():
    """擋唇（2 mm 厚、9 mm 長的懸出 2 mm）根部：彎曲約 1.3 MPa、剪切約 0.4 MPa。PLA 拉伸強度約 40～60 MPa（層間更低）。"""
    _, r_cap, _ = _lever(P.CAP_RIB_Y[1])
    w = r_cap / 2
    length = P.LIP_Y[1] - P.LIP_Y[0]
    arm = P.LIP_CLEAR + (P.LIP_GROOVE_D - P.LIP_CLEAR) / 2
    sigma = w * arm / (length * P.LIP_T**2 / 6)
    tau = w / (length * P.LIP_T)
    assert sigma == pytest.approx(1.3, abs=0.1)
    assert tau == pytest.approx(0.38, abs=0.02)


def test_wall_tension_across_layers(parts):
    """擋唇把蓋子往上頂的力拉回舵機座：溝那一段（最細）的斷面是 1 mm 端牆加柱子，每邊約 63 mm²，
    R_cap / 2 拉著，跨層的拉應力約 0.11 MPa。列印 PLA 層間拉伸強度一般估 10 MPa 以上（沒有查實測值）。"""
    pod = parts["servo_pod_left"].solid
    x0, x1, _, _, _, z1 = pod_box()
    _, r_cap, _ = _lever(P.CAP_RIB_Y[1])
    for z in (z1 - 0.5, z1 + P.CAP_T / 2):
        cs = pod.slice(z)
        for xa in (x0 - 10.0, x1 - P.POD_WALL):
            area = (cs ^ CrossSection.square([13.0, 12.0]).translate([xa, P.LIP_Y[0] - 1.5])).area()
            assert area > 60.0, (z, xa, area)
            assert r_cap / 2 / area < 0.12


def _strip(t, b):
    return b * t**3 / 12


def test_cap_bending_same_strip_model_both_versions():
    """蓋子沿 x 彎（受力那一段當窄條梁，寬 9 mm，忽略整片蓋板一起受力，所以偏保守）。

    - 這次：兩端是擋唇（溝的中間，跨 47.8 mm），蓋板 4.5 mm，力沿 37 mm 長的壓條分布：0.08～0.14 mm。
    - #227：兩端是外側柱子（跨 55.8 mm），蓋板 3 mm，力在兩條壓條（離中心 ±12）：0.54～0.94 mm。
      #227 自己的手算（README）只算了沿 y 的彎（0.015～0.026 mm），沒算這個方向；兩個都要等試配才知道真的多少。
    """
    _, r_cap, _ = _lever(P.CAP_RIB_Y[1])
    x0, x1, *_ = pod_box()
    b = P.LIP_Y[1] - P.LIP_Y[0]
    span = (x1 - x0) - 2 * (P.POD_WALL - P.LIP_GROOVE_D / 2)
    i_new = _strip(P.CAP_T, b)
    new = [5 * r_cap * span**3 / (384 * e * i_new) for e in E_RANGE]
    assert span == pytest.approx(47.8, abs=0.05)
    assert new[0] == pytest.approx(0.14, abs=0.01) and new[1] == pytest.approx(0.08, abs=0.01)
    m = r_cap / 4 * (span - P.CAP_RIB_HALF_L)
    assert m / (b * P.CAP_T**2 / 6) == pytest.approx(3.3, abs=0.1)
    # #227（數字照 v2 上的幾何：外側柱子在端牆外 2 mm、蓋板 3 mm、壓條在 x 中心 ±12）
    span_227 = (x1 - x0) + 2 * 2.0
    a = span_227 / 2 - 12.0
    i_227 = _strip(3.0, 9.0)
    old = [(r_cap / 2) * a * (3 * span_227**2 - 4 * a**2) / (24 * e * i_227) for e in E_RANGE]
    assert old[0] == pytest.approx(0.94, abs=0.02) and old[1] == pytest.approx(0.54, abs=0.02)
    assert old[1] / new[0] > 3


def test_rib_preload_estimate():
    """壓條多壓 0.2 mm 的夾緊力（同一個窄條模型）：約 19～34 N，比靜態把舵機往上頂的 13.8 N 大，
    所以車放在地上時舵機不會把蓋子再頂起來；夾緊力的反作用也落在擋唇（壓條在擋唇那段），不經過後梁夾緊螺絲。"""
    _, r_cap, _ = _lever(P.CAP_RIB_Y[1])
    x0, x1, *_ = pod_box()
    b = P.LIP_Y[1] - P.LIP_Y[0]
    span = (x1 - x0) - 2 * (P.POD_WALL - P.LIP_GROOVE_D / 2)
    i_new = _strip(P.CAP_T, b)
    pre = [384 * e * i_new * P.CAP_RIB_PRELOAD / (5 * span**3) for e in E_RANGE]
    assert pre[0] == pytest.approx(19.2, abs=0.5) and pre[1] == pytest.approx(33.6, abs=0.5)
    assert pre[0] > r_cap


def test_slide_force_estimate():
    """推進去的力：夾緊力 × 摩擦係數（PLA 對外殼約 0.3）約 6～10 N，手推得動。"""
    x0, x1, *_ = pod_box()
    b = P.LIP_Y[1] - P.LIP_Y[0]
    span = (x1 - x0) - 2 * (P.POD_WALL - P.LIP_GROOVE_D / 2)
    pre = [384 * e * _strip(P.CAP_T, b) * P.CAP_RIB_PRELOAD / (5 * span**3) for e in E_RANGE]
    push = [0.3 * p for p in pre]
    assert push[0] == pytest.approx(5.8, abs=0.3) and push[1] == pytest.approx(10.1, abs=0.3)


def test_lip_top_height():
    assert lip_top_z() == pytest.approx(pod_box()[5] + 6.7)
