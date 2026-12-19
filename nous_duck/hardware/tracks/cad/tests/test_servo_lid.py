"""舵機座「重量不靠螺絲」（2026-12-16 採用，取代 #227 的外側加螺絲版）。

使用者在整合線問（整合線轉述）：「你評估一下，這樣鴨子的重量分攤，是不是都靠這兩顆螺絲？」
整合線問要維持採用的版本、還是試做重量壓在實心塑膠上的版本，使用者回答：「試做不靠螺絲版」。

沿革：中間試做過兩版前後端牆長擋唇、蓋子推進去卡住（`9137510`；「擋唇加厚再看」後的 `c23a3a0`，在
`claude/duck-j-tracks-servo-pod-solid-top` 分支，沿革）。換成使用者後來提的做法（整合線轉述），之後使用者「直接採用」：
「你試試看，加高最接近舵機輪軸這側的這面牆，做出溝槽．讓上蓋斜插進去後，再鎖上螺絲．這種做法怎樣？」

這裡檢查：出軸那面擋板加高、往外加厚的部分離驅動鏈輪和履帶至少 3 mm；溝的形狀（平頂＋45° 導角、兩端封住）；
蓋子斜插的整段路（放下、推進、放平）除了壓條壓在舵機上，不撞到任何零件；舵機照樣從上面放；
受力是手算估計（槓桿＋梁公式，**不是應力分析**），數字寫在 cad/README.md，這裡核對同一套算法。
前兩版和 #227 的數字照它們當時的測試抄下來對照（`PREV`）。
"""

import json

import numpy as np
import pytest
import trimesh
from manifold3d import CrossSection

from tracks_cad import params as P
from tracks_cad.build import OUT_DIR
from tracks_cad.geom import box, cyl, to_trimesh, union_all
from tracks_cad.parts import (
    assembly_solids,
    beam_end_y,
    cap_rib_depth,
    cap_ribs,
    cap_tilt_pivot,
    cap_tilted,
    cap_tongue_box,
    face_groove_x,
    face_roof_z,
    face_top_z,
    face_y,
    ledge_inserts,
    plug_slot,
    pod_box,
    pod_xc,
    roof_contact_y,
    servo_box,
    servo_boxes,
)

#: 新長出來的部分和其他零件至少要留的距離（和 #227 一樣）。
MIN_CLEAR = 3.0
#: 沿革（擋唇兩版試做、#227）的手算數字（照它們當時的測試抄的），對照用。
PREV = {
    "lip_9137510": {"contact_mpa": 0.44, "lip_root_mpa": 1.3},
    "lip_c23a3a0": {"contact_mpa": 0.14, "lip_root_mpa": 0.07, "wall_tension_mpa": 0.09},
    "pr227": {"screw_each_n": 7.0, "screw_preload_each_n": (9.0, 16.0)},
}


@pytest.fixture(scope="module")
def placed(parts):
    return assembly_solids(list(parts.values()), kit="legless")


def _min_dist(a, b, margin=25.0) -> float:
    """a 的表面取樣點到 b 的最近距離（只看 b 外框加 margin 以內的點；都在外面就回 inf）。"""
    ta = to_trimesh(a)
    pts = np.vstack([ta.vertices, ta.sample(30000, seed=0)])
    tb = to_trimesh(b)
    lo, hi = tb.bounds
    sel = pts[np.all((pts >= lo - margin) & (pts <= hi + margin), axis=1)]
    if not len(sel):
        return np.inf
    _, d, _ = trimesh.proximity.closest_point(tb, sel)
    return float(d.min())


def _inside(m, x, y, z, h=0.01) -> bool:
    return (m ^ box(x - h, x + h, y - h, y + h, z - h, z + h)).volume() > 1e-7


def _is_hole(m, x, y, z, r):
    return (m.slice(z) ^ CrossSection.circle(r, 32).translate([x, y])).area() < 1e-3


def _signed_area(poly) -> float:
    p = np.asarray(poly)
    return 0.5 * float(np.dot(p[:, 0], np.roll(p[:, 1], -1)) - np.dot(p[:, 1], np.roll(p[:, 0], -1)))


# ---------------------------------------------------------------- 擋板和溝的幾何
def test_face_wall_dimensions():
    """擋板加高到 z 58.1：45° 斜面從 z 48 長到 51.5（往外加厚到 y 100.05），溝在 z 51.5～55.1、深 2.5，
    溝後面留 2.5、溝上面的擋唇 3。"""
    yi, yo = face_y()
    assert (yi, yo) == pytest.approx((95.05, 96.55))
    assert P.FACE_BACK_Y == pytest.approx(100.05)
    assert face_roof_z() == pytest.approx(55.1) and face_top_z() == pytest.approx(58.1)
    assert P.FACE_BACK_Y - (yi + P.FACE_GROOVE_D) == pytest.approx(2.5)
    # 加高前（#227、c23a3a0 的擋板）只到舵機座頂 z 36.83；c23a3a0 的擋唇頂 47.53
    assert face_top_z() - pod_box()[5] == pytest.approx(21.27, abs=0.01)


def test_face_wall_thickened():
    """使用者（整合線轉述）：「把那面牆加厚啊！！」擋板原本 y 95.05～96.55（1.5 mm，比舵盤凸出的 1.95 還薄），
    整面（舵機座底到頂）往外加厚到 y 98.2（3.15 mm），離驅動鏈輪輪體側面（y 99.7）1.5；凸台（Ø24）周圍挖半徑 13.5 的讓位。
    為什麼溝還是在 z 51.5 以上：溝深 2.5＋背牆 2.5 要 5 mm，加厚後擋板在輪體側面那一帶也只有 3.15；
    要到擋邊頂（z 46.8）以上，用 45° 斜面再往外加厚到 y 100.05 才夠。"""
    yi, yo = face_y()
    assert yo - yi == pytest.approx(P.POD_FACE_T) and P.POD_FACE_T < P.HORN_PROUD
    assert P.FACE_THICK_Y == pytest.approx(98.2) and P.FACE_THICK_Y - yi == pytest.approx(3.15)
    assert P.WHEEL_Y0 - P.FACE_THICK_Y == pytest.approx(P.FACE_ROT_CLEAR)
    assert P.FACE_BOSS_RELIEF_R == pytest.approx(13.5)
    assert P.FACE_THICK_Y - yi < P.FACE_GROOVE_D + 2.5
    flange_top = P.WHEEL_Z + P.FLANGE_R
    assert flange_top == pytest.approx(46.84, abs=0.01)
    # 45° 斜面那條線（通過 y 96.55、z 48）離擋邊頂角（y 99.7、z 46.84）≥ 3
    d = abs((P.WHEEL_Y0 - yo) - (flange_top - P.FACE_FLARE_Z)) / np.sqrt(2)
    assert d >= MIN_CLEAR


@pytest.mark.parametrize("x", [None, -145.0, -110.0])
def test_groove_section(parts, x):
    """溝的剖面（在幾個 x 探）：溝裡是空的、溝頂靠溝底那 1.5 mm 是平的、溝口 45° 導角、上面擋唇和後面背牆是實心。"""
    pod = parts["servo_pod_left"].solid
    x = pod_xc() if x is None else x
    yi = face_y()[0]
    yb = yi + P.FACE_GROOVE_D
    z0, zr = P.FACE_GROOVE_Z0, face_roof_z()
    assert not _inside(pod, x, yi + 1.0, (z0 + zr) / 2)  # 溝裡
    assert not _inside(pod, x, yb - 0.1, z0 + 0.1)
    assert _inside(pod, x, yb + 0.2, (z0 + zr) / 2)  # 背牆
    assert _inside(pod, x, yb - 0.5, zr + 0.05) and not _inside(pod, x, yb - 0.5, zr - 0.05)  # 平頂
    assert _inside(pod, x, yb - P.FACE_ROOF_FLAT + 0.1, zr + 0.05)
    # 導角：溝口往裡 0.5 的地方，溝頂在 zr + 0.5 左右
    assert not _inside(pod, x, yi + 0.5, zr + 0.4) and _inside(pod, x, yi + 0.5, zr + 0.65)
    assert _inside(pod, x, yi + 0.5, face_top_z() - 0.5)  # 擋唇
    assert not _inside(pod, x, yi - 0.5, z0 - 0.5)  # 擋板內面以內（舵機槽上方）是空的


def test_groove_closed_at_both_ends(parts):
    """溝兩端各留 1.5 mm 的牆，不通到前後端：蓋子前後也被擋住。"""
    pod = parts["servo_pod_left"].solid
    x0, x1, *_ = pod_box()
    xa, xb = face_groove_x()
    assert (xa - x0, x1 - xb) == pytest.approx((P.FACE_GROOVE_END, P.FACE_GROOVE_END))
    z = (P.FACE_GROOVE_Z0 + face_roof_z()) / 2
    y = face_y()[0] + 1.0
    assert _inside(pod, x0 + 0.75, y, z) and _inside(pod, x1 - 0.75, y, z)
    assert not _inside(pod, xa + 0.5, y, z) and not _inside(pod, xb - 0.5, y, z)


def test_tongue_in_groove(parts):
    """放平鎖好時：舌片吃進溝 2.2 mm（尖端離溝底 0.3），頂離溝頂 0.1、底離溝底 0.5，兩端離溝端 0.3；
    舌片頂和溝頂平的那段重疊 1.2 mm（受力面）。"""
    t = cap_tongue_box()
    yi = face_y()[0]
    yb = yi + P.FACE_GROOVE_D
    assert t[3] - yi == pytest.approx(2.2) and yb - t[3] == pytest.approx(0.3)
    assert face_roof_z() - t[5] == pytest.approx(0.1) and t[4] - P.FACE_GROOVE_Z0 == pytest.approx(0.5)
    xa, xb = face_groove_x()
    assert (t[0] - xa, xb - t[1]) == pytest.approx((0.3, 0.3))
    assert t[3] - (yb - P.FACE_ROOF_FLAT) == pytest.approx(1.2)
    cap, pod = parts["servo_cap"].solid, parts["servo_pod_left"].solid
    assert (cap ^ pod).volume() < 1e-6
    assert _inside(cap, pod_xc(), t[3] - 0.1, t[5] - 0.1)


# ---------------------------------------------------------------- 間隙
def _thick(pod):
    """擋板整面加厚的那層（y 96.55～98.2）。"""
    return pod ^ box(-400, 400, pod_box()[3] + 0.01, P.FACE_THICK_Y + 0.001, -50, 200)


def _flare(pod):
    """45° 斜面、背牆（y 98.2 以外）。"""
    return pod ^ box(-400, 400, P.FACE_THICK_Y + 0.01, 400, -50, 200)


def _sprocket_parts(placed):
    """驅動鏈輪分成凸台（y 99.7 以內）和輪體（y 99.7 以外：側面、擋邊、齒）。"""
    sp = placed["drive_sprocket"][0]
    return sp ^ box(-400, 400, 0, P.WHEEL_Y0 - 0.01, -50, 200), sp ^ box(-400, 400, P.WHEEL_Y0 - 0.01, 400, -50, 200)


def _raised(pod):
    """舵機座頂以上新長出來的部分。"""
    return pod ^ box(-400, 400, -400, 400, pod_box()[5] + 0.01, 200)


def test_thickened_wall_clears_sprocket_and_belt(placed):
    """加厚那層（y 96.55～98.2）：離轉動的凸台 1.50（讓位半徑 13.5、凸台 12）、離輪體側面 1.50、離履帶 4.0。
    舵機座原本的擋板（#227 就有）離凸台 0.52（Ø25 孔、凸台 Ø24），沒變。"""
    pod = placed["servo_pod_left"][0]
    boss, wheel = _sprocket_parts(placed)
    thick = _thick(pod)
    assert _min_dist(thick, boss) == pytest.approx(P.FACE_ROT_CLEAR, abs=0.03)
    assert _min_dist(thick, wheel) == pytest.approx(P.FACE_ROT_CLEAR, abs=0.03)
    assert _min_dist(thick, placed["track_belt"][0]) == pytest.approx(4.0, abs=0.05)
    assert _min_dist(pod, boss) == pytest.approx(0.52, abs=0.05)


def test_flare_clears_sprocket_and_belt(placed):
    """45° 斜面、背牆（y 98.2 以外，在擋邊頂上方）：離驅動鏈輪輪體 3.17、離履帶 3.75，都 ≥ 3。"""
    pod = placed["servo_pod_left"][0]
    _, wheel = _sprocket_parts(placed)
    flare = _flare(pod)
    assert _min_dist(flare, wheel) == pytest.approx(3.17, abs=0.05)
    assert _min_dist(flare, placed["track_belt"][0]) == pytest.approx(3.75, abs=0.05)


@pytest.mark.parametrize("key", ["chassis", "saddle_legless", "hip_bracket", "idler_sprocket"])
def test_raised_part_clears_others(placed, key):
    """舵機座頂以上新長出來的部分，離底盤、支撐座、骨盆架、導輪至少 3 mm（離支撐座約 45 mm）。"""
    new = _raised(placed["servo_pod_left"][0])
    for other in placed[key]:
        assert _min_dist(new, other) >= MIN_CLEAR, key


def test_servo_case_drops_in_past_raised_wall(placed):
    """舵機外殼照樣從上面直直放進去（插好線）：加高的擋板在舵機槽外面，抬高 0～60 mm 都不碰舵機座。
    舵盤不在這個檢查裡：上游模型裝著舵盤的舵機直直放，#227 的擋板（加高前）就會在抬高 3～20 mm 時撞到舵盤，
    要先放舵機、再從 Ø25 孔裝舵盤（見 README）。加高不改變這件事。"""
    pod = placed["servo_pod_left"][0]
    s = servo_boxes()[0]
    for dz in (0.0, 2.0, 5.0, 10.0, 20.0, 30.0, 45.0, 60.0):
        assert (s.translate([0, 0, dz]) ^ pod).volume() < 1e-6, dz


def test_ribs_do_not_block_plug_slot():
    for r in cap_ribs():
        assert (box(*r) ^ plug_slot(P.LEDGE_Y0 - 1, servo_box()[2])).volume() < 1e-9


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


# ---------------------------------------------------------------- 斜插
def _rib():
    return union_all([box(*r) for r in cap_ribs()])


def _collisions(placed, th, dy=0.0, dz=0.0):
    """蓋子斜 th 度、沿 y 移 dy、往上 dz 時撞到的零件（壓條壓進舵機那塊是故意的，不算）。"""
    cap = cap_tilted(placed["servo_cap"][0], th, dy).translate([0, 0, dz])
    rib = cap_tilted(_rib(), th, dy).translate([0, 0, dz])
    out = []
    for key, ms in placed.items():
        if key == "servo_cap":
            continue
        for m in ms:
            if (cap ^ m).volume() > 1e-3:
                out.append(key)
    if ((cap - rib) ^ servo_boxes()[0]).volume() > 1e-3:
        out.append("servo")
    return out


@pytest.mark.parametrize("dz", [40.0, 10.0, 3.0, 0.0])
def test_tilt_step1_lower_tilted(placed, dz):
    """① 蓋子斜 8°（內側抬高）、往內偏 3 mm，從上面放下來：舌片尖端在擋板內面以內，不碰任何零件。"""
    assert _collisions(placed, P.CAP_TILT_DEG, -3.0, dz) == []


@pytest.mark.parametrize("dy", [-3.0, -2.0, -1.0, -0.5, 0.0])
def test_tilt_step2_push_tongue_in(placed, dy):
    """② 斜著往外推 3 mm，舌片插進溝。"""
    assert _collisions(placed, P.CAP_TILT_DEG, dy) == []


@pytest.mark.parametrize("th", [8.0, 6.0, 4.0, 2.0, 1.0, 0.5, 0.0])
def test_tilt_step3_lay_down(placed, th):
    """③ 以支點（舌片頂面、溝頂平段往內那條邊）把內側放平：夾塊從上面落到後梁頂面，只有壓條壓到舵機。"""
    assert _collisions(placed, th) == []


@pytest.mark.parametrize("th", [10.0, 12.0])
def test_tilt_has_margin(placed, th):
    """斜到 12° 推進去也不撞（量到 14° 也可以），手抖一點沒關係。"""
    assert _collisions(placed, th) == []
    assert _collisions(placed, th, -3.0) == []


def test_tilt_pivot_and_inner_rise():
    """支點在 y 96.05（溝頂平段往內的邊）、z 55.0；斜 8° 時夾塊底離後梁頂約 7 mm。"""
    py, pz = cap_tilt_pivot()
    assert (py, pz) == pytest.approx((96.05, 55.0))
    clamp_bottom = box(-142.0, -113.0, P.LEDGE_Y0, P.LEDGE_Y0 + 1.0, P.CHASSIS_Z1, P.CHASSIS_Z1 + 0.5)
    rise = cap_tilted(clamp_bottom, P.CAP_TILT_DEG).bounding_box()[2] - P.CHASSIS_Z1
    assert 6.0 < rise < 9.0


def test_rib_touches_servo_only_at_the_end():
    """壓條在放到剩約 1.1° 時才碰到舵機頂面：前面都懸空，放平前最後一段才壓，刮擦很少。"""
    s = servo_boxes()[0]
    assert (cap_tilted(_rib(), 1.5) ^ s).volume() < 1e-7
    assert (cap_tilted(_rib(), 0.5) ^ s).volume() > 1e-3
    z_contact = cap_tilted(_rib(), 1.1).bounding_box()[2]
    assert z_contact == pytest.approx(servo_box()[5], abs=0.02)


def test_ribs_press_servo_on_flat_face():
    """壓條底面比舵機頂面低 CAP_RIB_PRELOAD（0.1），只壓在舵機頂面平的那段（上游模型：x 出軸前 −7～+33、y 到出軸面往內 2.75）。"""
    sx0, sx1, sy0, sy1, sz0, sz1 = servo_box()
    assert cap_rib_depth() == pytest.approx(0.1)
    for x0, x1, y0, y1, z0, z1 in cap_ribs():
        assert z0 == pytest.approx(sz1 - P.CAP_RIB_PRELOAD)
        assert -7.0 <= x0 - P.X_DRIVE and x1 - P.X_DRIVE <= 33.0
        assert P.SERVO_TOP_Y - y1 >= 2.75 - 1e-9
        assert (x0 + x1) / 2 == pytest.approx(pod_xc())


def test_no_inserts_on_pod_top_only_clamp_holes_in_cap(parts):
    """舵機座頂沒有熱熔螺母、沒有螺絲柱；蓋子只有後梁夾緊那 2 個孔。"""
    pod, cap = parts["servo_pod_left"].solid, parts["servo_cap"].solid
    x0, x1, y0, _, _, z1 = pod_box()
    xc = pod_xc()
    for x in (xc - 21.0, xc + 21.0):  # #227 的內側螺絲柱
        assert (pod.slice(z1 - 1.0) ^ CrossSection.circle(4.0, 32).translate([x, y0 - 4.0])).area() < 1e-3
    holes = [p for p in cap.slice(P.CHASSIS_Z1 + 1.0).to_polygons() if _signed_area(p) < 0]
    assert len([p for p in holes if abs(_signed_area(p)) < 20.0]) == 2
    for x, y in ledge_inserts():
        assert _is_hole(cap, x, y, P.CHASSIS_Z1 + 1.0, P.M3_CLEAR / 2 - 0.1)


def test_cap_still_left_right_common(parts):
    """蓋子對舵機座 x 中心對稱（右邊用同一件轉 180°）。"""
    cap = parts["servo_cap"].solid
    flipped = cap.mirror([1, 0, 0]).translate([2 * pod_xc(), 0, 0])
    assert (cap ^ flipped).volume() == pytest.approx(cap.volume(), rel=1e-4)


def test_cap_prints_standing_on_clamp(parts):
    """蓋子立起來印（繞 x 轉 90°）：夾塊往內那端（y 40 的兩塊，約 2 × 9 × 11.3）貼床，舌片朝上，高 57.25 mm。"""
    p = parts["servo_cap"]
    assert p.print_angle_x() == 90.0
    m = p.printable()
    assert m.bounding_box()[5] == pytest.approx(57.25, abs=0.01)
    tm = to_trimesh(m)
    bed = (np.abs(tm.triangles_center[:, 2]) < 0.05) & (tm.face_normals[:, 2] < -0.99)
    assert tm.area_faces[bed].sum() == pytest.approx(204.1, abs=1.0)


# ---------------------------------------------------------------- 受力手算（估計，不是應力分析）
E_RANGE = (2000.0, 3500.0)  # 列印 PLA 的彈性模數（MPa）大概範圍，實際看填充、層向


def _f():
    st = json.loads((OUT_DIR / "parts.json").read_text())["legless"]["stability_estimate"]
    return st["total_kg"] * 9.81 * (P.X_IDLER - st["com_mm"][0]) / P.CENTER_DIST / 2


def _r_cap():
    """舵機當槓桿：力 f 在履帶中心往上推；蓋子在壓條外緣（y 91）往下壓（R_cap）、舵機座底板在舵機內側下緣往上頂。"""
    f = _f()
    y_top = P.CAP_RIB_Y[1]
    sy0 = servo_box()[2]
    return f + f * (P.TRACK_YC - y_top) / (y_top - sy0)


def _share():
    """蓋子當槓桿：壓條往上頂（y 89.5），溝頂（接觸帶中點 y 96.65）和後梁夾緊螺絲（y 47.875）往下拉住。
    螺絲分到 (溝頂 − 壓條) / (溝頂 − 螺絲)。"""
    yc, ys, yr = roof_contact_y(), ledge_inserts()[0][1], sum(P.CAP_RIB_Y) / 2
    return (yc - yr) / (yc - ys)


def test_lever_loads():
    """每個後輪約 7.6 N；蓋子要擋住約 13.9 N（壓條 y 88～91 和前兩版一樣）。"""
    assert _f() == pytest.approx(7.6, abs=0.1)
    assert _r_cap() == pytest.approx(13.9, abs=0.1)


def test_screw_share_static():
    """螺絲分到約 15%：靜態 13.9 N 裡，溝頂擋 11.9 N、2 顆 M3 × 20 合計約 2.0 N（每顆約 1 N）。
    #227 的外側 2 顆 M3 × 8 每顆約 7 N（加上預壓每顆多 9～16 N）；擋唇兩版試做（沿革）螺絲不受力。"""
    k = _share()
    r = _r_cap()
    assert roof_contact_y() == pytest.approx(96.65)
    assert k == pytest.approx(0.147, abs=0.002)
    assert k * r == pytest.approx(2.04, abs=0.05)
    assert (1 - k) * r == pytest.approx(11.87, abs=0.05)
    assert k * r / 2 < PREV["pr227"]["screw_each_n"] / 5


def _groove_len():
    xa, xb = face_groove_x()
    return xb - xa


def _roof_force():
    return (1 - _share()) * _r_cap()


def test_roof_contact_pressure():
    """舌片 → 溝頂：重疊 1.2 × 48.2 mm，靜態約 0.21 MPa（`9137510` 0.44、`c23a3a0` 0.14）。"""
    t = cap_tongue_box()
    area = 1.2 * (t[1] - t[0])
    p = _roof_force() / area
    assert area == pytest.approx(57.9, abs=0.1)
    assert p == pytest.approx(0.205, abs=0.005)
    assert PREV["lip_c23a3a0"]["contact_mpa"] < p < PREV["lip_9137510"]["contact_mpa"]


def test_lip_root():
    """溝上面的擋唇（水平 3 mm 板，從背牆懸出，力在 0.9 mm 外）：彎曲約 0.15 MPa、剪切約 0.08 MPa。
    擋唇是水平的，彎曲應力在層內（列印的強方向）。`9137510` 1.3、`c23a3a0` 0.07。"""
    w, length = _roof_force(), _groove_len()
    arm = face_y()[0] + P.FACE_GROOVE_D - roof_contact_y()
    assert arm == pytest.approx(0.9)
    assert 6 * w * arm / (length * P.FACE_LIP_T**2) == pytest.approx(0.146, abs=0.005)
    assert w / (length * P.FACE_LIP_T) == pytest.approx(0.081, abs=0.005)


def _backing_per_n():
    """溝後面的背牆（2.5 mm 厚、溝高 3.6）：擋唇被往上頂，背牆受拉＋彎（偏心 2.15），**跨層**。回傳每 N 溝頂力的應力、厚、偏心。"""
    yb = face_y()[0] + P.FACE_GROOVE_D
    t = P.FACE_BACK_Y - yb
    e = (yb + P.FACE_BACK_Y) / 2 - roof_contact_y()
    length = _groove_len()
    return 1 / (length * t) + 6 * e / (length * t**2), t, e


def test_backing_across_layers():
    """背牆跨層：靜態約 0.60 MPa。溝底一開始放在 z 50.5（背牆 1.5 mm、偏心 1.65）算到 1.23 MPa，所以抬高 1 mm。
    `c23a3a0` 的端牆跨層拉約 0.09 MPa。這是這一版最弱的地方（跨層、而且彎曲為主）。"""
    per_n, t, e = _backing_per_n()
    assert (t, e) == pytest.approx((2.5, 2.15))
    assert per_n * _roof_force() == pytest.approx(0.60, abs=0.02)
    length, w = _groove_len(), _roof_force()
    thin = w / (length * 1.5) + 6 * w * 1.65 / (length * 1.5**2)
    assert thin == pytest.approx(1.23, abs=0.02)


def _section_props(cs):
    """CrossSection（x、y 平面）的面積、y 形心、對形心沿 x 軸的慣性矩（多邊形公式）。"""
    a = cy = iyy = 0.0
    for poly in cs.to_polygons():
        p = np.asarray(poly)
        x, y = p[:, 0], p[:, 1]
        xn, yn = np.roll(x, -1), np.roll(y, -1)
        c = x * yn - xn * y
        a += c.sum() / 2
        cy += ((y + yn) * c).sum() / 6
        iyy += ((y**2 + y * yn + yn**2) * c).sum() / 12
    cy /= a
    return a, cy, iyy - a * cy**2


def test_face_wall_carries_load_across_layers(parts):
    """這一版新多出來的受力：溝頂的力要經出軸那面擋板往下拉回舵機座本體，**跨層**。
    加厚前（1.5 mm）：舵盤孔那一層剩約 27 mm 長、40 mm²，力線偏出擋板中心 0.85，拉＋彎約 1.3 MPa（窄條、偏保守）。
    加厚後（3.15 mm，凸台周圍讓位）：那一層 81 mm²，形心幾乎就在力線上，約 0.15 MPa；舵機座頂以上 163 mm²、約 0.07 MPa。
    前兩版擋唇的力走端牆和實心塊，不經過這面擋板。"""
    pod = parts["servo_pod_left"].solid
    yi, yo = face_y()
    w = _roof_force()
    yc = roof_contact_y()
    out = []
    for z in (P.WHEEL_Z, pod_box()[5] + 3.0):
        cs = pod.slice(z) ^ CrossSection.square([200.0, P.FACE_THICK_Y - yi + 0.02]).translate([-250.0, yi - 0.01])
        a, cy, i = _section_props(cs)
        c = max(cy - yi, P.FACE_THICK_Y - cy)
        out.append((a, w / a + w * abs(yc - cy) * c / i))
    assert out[0] == pytest.approx((81.4, 0.15), abs=(0.1))
    assert out[1] == pytest.approx((163.2, 0.07), abs=0.1)
    # 加厚前（1.5 mm）照當時的算法
    thin = pod.slice(P.WHEEL_Z) ^ CrossSection.square([200.0, yo - yi]).translate([-250.0, yi])
    length = thin.area() / (yo - yi)
    e = yc - (yi + yo) / 2
    assert w / thin.area() + 6 * w * e / (length * (yo - yi) ** 2) == pytest.approx(1.29, abs=0.02)


def test_tongue_and_cap_plate_across_layers():
    """蓋子立起來印，所以舌片根部和蓋板沿 y 的彎都是跨層：
    舌片（3 mm，從外緣懸出 1.8 到接觸帶中點）約 0.30 MPa；蓋板在斜撐開始的地方（y 78.1，全寬 51.8、4.5 厚，
    彎矩 = 螺絲力 × 到螺絲的距離）約 0.35 MPa。"""
    t = cap_tongue_box()
    w = _roof_force()
    arm = roof_contact_y() - t[2]
    assert arm == pytest.approx(1.8)
    assert 6 * w * arm / ((t[1] - t[0]) * P.CAP_TONGUE_T**2) == pytest.approx(0.295, abs=0.01)
    zt = pod_box()[5] + P.CAP_T
    y_gusset = t[2] - P.CAP_FLANGE_T - (t[5] - zt) - 0.1
    assert y_gusset == pytest.approx(78.08, abs=0.01)
    m = _share() * _r_cap() * (y_gusset - ledge_inserts()[0][1])
    x0, x1, *_ = pod_box()
    assert 6 * m / ((x1 - x0) * P.CAP_T**2) == pytest.approx(0.35, abs=0.02)


def _compliance(e_mod):
    """壓條那點每 N 往上移多少（mm/N）：蓋板沿 y 當簡支梁（螺絲～溝頂，取夾塊那麼寬 29 mm、4.5 厚，忽略外緣斜撐，偏軟）
    ＋溝張開（背牆彎＋拉、擋唇懸臂），換算到壓條。"""
    yc, ys, yr = roof_contact_y(), ledge_inserts()[0][1], sum(P.CAP_RIB_Y) / 2
    a, span = yc - yr, yc - ys
    b = span - a
    plate = a**2 * b**2 / (3 * e_mod * (29.0 * P.CAP_T**3 / 12) * span)
    _, t, e = _backing_per_n()
    h = P.FACE_GROOVE_H
    arm = face_y()[0] + P.FACE_GROOVE_D - yc
    unit = e**2 * h * 12 / (e_mod * t**3) + h / (e_mod * t) + arm**3 * 12 / (3 * e_mod * P.FACE_LIP_T**3)
    groove = unit / _groove_len() * (b / span) ** 2
    return plate + groove


def test_rib_preload_estimate():
    """壓條名目多壓 0.1；舌片頂和溝頂還有 0.1 間隙，蓋子外緣被頂上去收掉間隙時，壓條那裡跟著抬約 0.083～0.085
    （以螺絲或夾塊外緣為支點），名目只剩約 0.015～0.017 mm → 夾緊力約 10～21 N。
    列印誤差只要多 0.1 mm，就變成約 78～139 N：背牆跨層 3.3～6.0 MPa、螺絲合計 11～20 N。
    所以這一版的夾緊力不能靠圖面決定，要試配（見 README）。"""
    yc, ys, yr = roof_contact_y(), ledge_inserts()[0][1], sum(P.CAP_RIB_Y) / 2
    left = [P.CAP_RIB_PRELOAD - P.CAP_TONGUE_TOP_CLEAR * (yr - y0) / (yc - y0) for y0 in (ys, beam_end_y())]
    assert left == pytest.approx([0.0147, 0.0174], abs=0.001)
    c = [_compliance(e) for e in E_RANGE]
    assert c == pytest.approx([1.48e-3, 8.47e-4], rel=0.02)
    nominal = (left[0] / c[0], left[1] / c[1])
    assert nominal == pytest.approx((9.9, 20.6), abs=0.5)
    worst = ((left[0] + 0.1) / c[0], (left[1] + 0.1) / c[1])
    assert worst == pytest.approx((77.5, 138.7), abs=1.5)
    per_n, *_ = _backing_per_n()
    k = _share()
    assert [per_n * (1 - k) * f for f in worst] == pytest.approx([3.34, 5.98], abs=0.1)
    assert [k * f for f in worst] == pytest.approx([11.4, 20.3], abs=0.3)


def test_wall_top_height():
    """擋板頂 z 58.1：比履帶頂（z 48.3）高 9.8；舵機座列印高度 49.6（#227、c23a3a0 是 28.3、39.0）。"""
    belt_top = P.WHEEL_Z + P.R_P + P.BELT_T / 2
    assert face_top_z() - belt_top == pytest.approx(9.76, abs=0.01)
    assert face_top_z() - pod_box()[4] == pytest.approx(49.59, abs=0.01)
