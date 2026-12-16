"""拆腿版：骨盆架的孔位照上游、貼住舵盤；零件不打架、不碰鴨子；腳的螺絲從上面鎖得到；充電座相容；整車穩定。"""

import itertools

import numpy as np
import pytest
import trimesh

from tracks_cad import params as P
from tracks_cad.duck import load_duck, upstream_roll_to_pitch
from tracks_cad.geom import box, from_trimesh, to_trimesh
from tracks_cad.parts import (
    assembly_solids,
    build_hip_bracket_left,
    cap_rib_press,
    hip_axis_z,
    hip_bracket_right,
    hip_foot_holes,
    saddle_top_z,
    servo_boxes,
)

HIP_BODIES = ("hip_roll_assembly", "hip_roll_assembly_2")


@pytest.fixture(scope="module")
def legless():
    return load_duck(legless=True)


@pytest.fixture(scope="module")
def placed(parts):
    return assembly_solids(list(parts.values()), kit="legless")


@pytest.fixture(scope="module")
def upstream():
    v, f = upstream_roll_to_pitch()
    return trimesh.Trimesh(v, f, process=True)


# ---------------------------------------------------------------- 鴨子
def test_legless_duck(legless, duck):
    # 軀幹位置不變（充電座觸點面一樣）、只拿掉腿的下半段
    assert legless.dock_face_x == pytest.approx(duck.dock_face_x)
    assert 0.6 < legless.removed_kg < 0.83
    assert legless.mass_kg == pytest.approx(duck.mass_kg - legless.removed_kg, abs=1e-6)
    assert legless.vertices()[:, 2].min() == pytest.approx(P.BELLY_FLAT_Z, abs=0.1)
    for (anchor, axis), s in zip(legless.hip_roll_axes, (1, -1)):
        assert anchor[1] == pytest.approx(s * P.HIP_ROLL_Y, abs=0.01)
        assert anchor[2] == pytest.approx(P.HIP_ROLL_Z, abs=0.01)
        assert abs(axis[0]) == pytest.approx(1.0)


def test_lift_keeps_camera_height():
    """拆腿版不抬高：鏡頭和充電座都和雙足站著時一樣。"""
    assert P.LEGLESS_LIFT == 0.0


# ---------------------------------------------------------------- 骨盆架和上游一樣
def _holes(mesh: trimesh.Trimesh, x: float) -> list[tuple[float, float, float]]:
    import shapely

    sec = mesh.section(plane_origin=(x, 0, 0), plane_normal=(1, 0, 0))
    p2, _ = sec.to_2D(to_2D=np.array([[0, 1, 0, 0], [0, 0, 1, 0], [1, 0, 0, -x], [0, 0, 0, 1]], dtype=float))
    out = []
    for poly in p2.polygons_full:
        for ring in poly.interiors:
            h = shapely.geometry.Polygon(ring)
            if h.centroid.x < 50:  # 只看舵盤附近（上游的前片還一路伸到髖 pitch 舵機）
                out.append((h.centroid.x, h.centroid.y, (h.area / np.pi) ** 0.5))
    return sorted(out, key=lambda h: (round(h[0], 1), round(h[1], 1)))


@pytest.mark.parametrize("x", [2.5, -39.0])
def test_hip_bracket_holes_match_upstream(upstream, x):
    """在夾板中間切一刀（避開凹槽與沉頭孔）：孔的位置、大小和上游 left_roll_to_pitch 一樣。"""
    ours = _holes(to_trimesh(build_hip_bracket_left()), x)
    theirs = _holes(upstream, x)
    assert len(ours) == len(theirs) == 5
    for (ya, za, ra), (yb, zb, rb) in zip(ours, theirs):
        assert ya == pytest.approx(yb, abs=0.05) and za == pytest.approx(zb, abs=0.05)
        assert ra == pytest.approx(rb, abs=0.1)


def test_hip_bracket_plates_inside_upstream_envelope(upstream):
    """夾板（立柱以內）幾乎都在上游那一件的範圍內：上游裝得進去的地方，這件也裝得進去。差的是上游邊緣的倒角。"""
    # 骨盆架底座在支撐座頂面上（z 128.7～142.7），從根部斜面頂上面開始算
    plates = build_hip_bracket_left() ^ box(-50, 10, 20, P.HIP_POST_Y0, P.HIP_ROOT_Z1 + P.HIP_ROOT_CHAMFER + 1.0, 190)
    outside = (plates - from_trimesh(upstream)).volume()
    assert outside < 0.05 * plates.volume()


def test_hip_bracket_sits_on_horns(legless):
    """夾板內側面（凹槽外）就是上游夾板的位置；舵盤在凹槽裡；左右兩件對得上兩邊的舵盤。"""
    L = build_hip_bracket_left()
    R = hip_bracket_right(L)
    assert (R ^ L.mirror([0, 1, 0])).volume() == pytest.approx(L.volume(), rel=1e-6)  # 前後對稱，所以左右共用一件
    for part in legless.parts:
        if part.body in HIP_BODIES and "palonier" in part.name:
            v = part.vertices
            r = np.hypot(np.abs(v[:, 1]) - P.HIP_ROLL_Y, v[:, 2] - hip_axis_z())
            assert r.max() < P.HIP_POCKET_D / 2
            if part.name == "drive_palonier":
                assert v[:, 0].max() == pytest.approx(P.HIP_PLATE_FRONT_X[0], abs=0.1)
            else:
                assert v[:, 0].min() == pytest.approx(P.HIP_PLATE_REAR_X[1], abs=0.1)


# ---------------------------------------------------------------- 零件
def test_legless_part_set(placed):
    assert "saddle" not in placed and {"saddle_legless", "hip_bracket", "chassis", "track_belt"} <= set(placed)
    assert len(placed["hip_bracket"]) == 2


def test_legless_no_part_overlaps(placed):
    solids = [(k, i, m) for k, ms in placed.items() for i, m in enumerate(ms)]
    solids += [("servo", i, m) for i, m in enumerate(servo_boxes())]
    for (ka, ia, a), (kb, ib, b) in itertools.combinations(solids, 2):
        v = (a ^ b).volume()
        if {ka, kb} == {"servo_cap", "servo"} and ia == ib:
            # 蓋子壓條故意壓進舵機頂面 CAP_RIB_PRELOAD（0.1 mm；2026-12-16 斜插版：一條沿 x 的壓條）：重疊只能是壓條那一塊
            assert ((a ^ b) - cap_rib_press(ia)).volume() < 0.5, f"{ka}[{ia}] 和 {kb}[{ib}] 除了壓條還有重疊"
            continue
        assert v < 0.5, f"{ka}[{ia}] 和 {kb}[{ib}] 重疊 {v:.2f} mm³"


def test_bracket_feet_sit_on_platform(placed):
    saddle = placed["saddle_legless"][0]
    for b in placed["hip_bracket"]:
        assert b.bounding_box()[2] == pytest.approx(P.HIP_MOUNT_Z1, abs=1e-6)
        x0, y0, _, x1, y1, _ = b.bounding_box()
        contact = saddle ^ box(x0, x1, y0, y1, P.HIP_MOUNT_Z1 - 0.5, P.HIP_MOUNT_Z1)
        assert contact.volume() > 0.4 * 0.5 * 2 * P.HIP_FOOT_LEN * (P.HIP_POST_Y1 - P.HIP_POST_Y0)


def test_legless_ground_and_track_clearance(placed):
    for key in ("saddle_legless", "hip_bracket"):
        for m in placed[key]:
            x0, y0, z0, x1, y1, z1 = m.bounding_box()
            assert z0 >= P.GROUND_CLEAR, key
            assert max(abs(y0), abs(y1)) < P.WHEEL_Y0 - 1.0, key


# ---------------------------------------------------------------- 鴨子間隙
def _surface_points(m, n=4000, seed=0):
    tm = to_trimesh(m)
    pts, _ = trimesh.sample.sample_surface_even(tm, n, seed=seed)
    return np.vstack([pts, tm.vertices])


def test_legless_cart_clears_duck(placed, legless):
    """每個零件離鴨子至少 DUCK_CLEAR。例外：支撐座頂面（另外測）、骨盆架的夾板（由「在上游範圍內」那個測試管）。"""
    tris = np.vstack([np.asarray(tm.vertices)[np.asarray(tm.faces)] for _, _, tm in legless.meshes(P.LEGLESS_LIFT)])
    tris = tris[tris[:, :, 2].min(axis=1) < 200]
    lo_t, hi_t = tris.min(axis=1), tris.max(axis=1)
    worst = {}
    for key, ms in placed.items():
        for m in ms:
            x0, y0, z0, x1, y1, z1 = m.bounding_box()
            lo, hi = np.array([x0, y0, z0]) - P.DUCK_CLEAR - 1, np.array([x1, y1, z1]) + P.DUCK_CLEAR + 1
            near = tris[np.all((hi_t >= lo) & (lo_t <= hi), axis=1)]
            if not len(near):
                continue
            pts = _surface_points(m)
            if key == "saddle_legless":
                pts = pts[pts[:, 2] < saddle_top_z(legless=True) - 1.0]
            if key == "hip_bracket":
                # 夾板（y < 60、z 140 以上）由「在上游範圍內」那個測試管；加寬的底座（y 54～60、z 66 以下）要算
                pts = pts[(np.abs(pts[:, 1]) >= P.HIP_POST_Y0) | (pts[:, 2] < P.HIP_ROOT_Z1 + P.HIP_ROOT_CHAMFER + 1.0)]
            local = trimesh.Trimesh(vertices=near.reshape(-1, 3), faces=np.arange(len(near) * 3).reshape(-1, 3), process=False)
            _, d, _ = trimesh.proximity.closest_point(local, pts)
            worst[key] = min(worst.get(key, np.inf), d.min())
    print({k: round(v, 1) for k, v in worst.items()})
    bad = {k: round(v, 2) for k, v in worst.items() if v < P.DUCK_CLEAR}
    assert not bad, f"離鴨子太近（mm）：{bad}"
    assert "hip_bracket" in worst and "saddle_legless" in worst


def test_duck_not_inside_legless_parts(placed, legless):
    """鴨子的頂點不在零件裡面（骨盆架夾板旁邊的髖 roll 舵機除外：那一區和上游一樣）。"""
    for p in legless.parts:
        v = p.vertices + np.array([0, 0, P.LEGLESS_LIFT])
        v = v[v[:, 2] < 200]
        if not len(v):
            continue
        for key, ms in placed.items():
            if key == "hip_bracket" and p.body in HIP_BODIES:
                continue
            for m in ms:
                tm = to_trimesh(m)
                lo, hi = tm.bounds
                sel = v[np.all((v >= lo - 1) & (v <= hi + 1), axis=1)]
                if len(sel):
                    assert not tm.contains(sel).any(), (key, p.name)


def test_saddle_legless_follows_belly():
    from scipy.interpolate import RegularGridInterpolator

    from tracks_cad.belly import saddle_top, underside

    xs, ys, H = underside(legless=True)
    xn, yn, T = saddle_top(legless=True)
    f = RegularGridInterpolator((xn, yn), T)
    mi = (xs >= xn[0]) & (xs <= xn[-1])
    mj = (ys >= yn[0]) & (ys <= yn[-1])
    X, Y = np.meshgrid(xs[mi], ys[mj], indexing="ij")
    gap = H[np.ix_(mi, mj)] - f(np.column_stack([X.ravel(), Y.ravel()])).reshape(X.shape)
    assert gap.min() >= P.VELCRO_T - 1e-6
    assert (gap <= P.VELCRO_T + 1.0).mean() >= 0.95
    assert saddle_top_z(legless=True) == pytest.approx(P.BELLY_FLAT_Z - P.VELCRO_T)


def test_foot_screws_reachable_from_above(legless):
    """骨盆架腳上的 M3 從上面鎖：螺絲孔正上方（半徑 6 mm、往上 200 mm）沒有鴨子。

    腳在支撐座頂面上（腳頂 z 136.7）：再上面是頭（後腳離腳頂約 205 mm、前腳約 255 mm）。
    半徑 10 mm 以內，腳頂往上約 31 mm 就是鴨子的肚殼（y ≤ 55），所以起子握把要細（半徑 ≤ 6 mm 的精密起子），
    或用 L 形扳手從外側伸進來（以前鎖在翼板上時是約 117 mm）。
    """
    v = legless.vertices(P.LEGLESS_LIFT)
    top = P.HIP_MOUNT_Z1 + P.HIP_FOOT_T
    for hx, hy in hip_foot_holes():
        for s in (1, -1):
            r = np.hypot(v[:, 0] - hx, v[:, 1] - s * hy)
            assert not ((r < 6.0) & (v[:, 2] > top) & (v[:, 2] < top + 200.0)).any()
            assert not ((r < 10.0) & (v[:, 2] > top) & (v[:, 2] < top + 25.0)).any()


# ---------------------------------------------------------------- 充電座、穩定
def test_legless_dock_fit(placed, legless):
    rear = min(m.bounding_box()[0] for ms in placed.values() for m in ms)
    assert rear >= legless.dock_face_x - P.DOCK_PLINTH_BEHIND + P.DOCK_HARD_STOP + P.DOCK_REAR_CLEAR
    half = max(max(abs(m.bounding_box()[1]), abs(m.bounding_box()[4])) for ms in placed.values() for m in ms)
    assert half <= P.DOCK_ARM_INNER_Y - P.DOCK_SIDE_CLEAR


def test_legless_stability(result):
    s = result.summary["legless"]["stability_estimate"]
    assert s["tip_front_deg"] >= 25 and s["tip_rear_deg"] >= 25
    assert s["tip_side_deg_track_center"] >= 30
    assert s["decel_to_tip_forward_m_s2"] >= 4.0


# ---------------------------------------------------------------- 骨盆架螺絲（2026-12-13 起每邊 2 顆）
def _ybox(x0, x1, y0, y1, z0, z1):
    from manifold3d import Manifold

    return Manifold.cube([x1 - x0, y1 - y0, z1 - z0]).translate([x0, y0, z0])


def test_hip_bracket_two_screws_per_side():
    """每邊 2 顆（前後兩隻腳，由上往下）。2026-12-13 使用者：「底面的螺絲孔可以全部移除了！保留跟Ｈ支架的就好．」，
    從底下往上鎖的第三顆一起拿掉。兩顆都在加寬底座（y 54～72）的中線 y 63 上，對骨盆架中心前後對稱。"""
    from tracks_cad import parts as PT

    assert not hasattr(PT, "hip_under_screw")
    holes = hip_foot_holes()
    assert len(holes) == 2
    (xa, ya), (xb, yb) = holes
    assert ya == yb == P.HIP_SCREW_Y == pytest.approx((P.HIP_BASE_Y0 + P.HIP_POST_Y1) / 2)
    assert P.HIP_POST_Y0 - P.HIP_BASE_Y0 == pytest.approx(6.0)
    assert (xa + xb) / 2 == pytest.approx(PT.hip_xc())


def test_hip_base_widened_continuously():
    """加寬的 6 mm 沿 x 整條連續（後腳尾到前腳尖），和立柱一體；立柱根部加厚到 HIP_ROOT_Z1，
    上面是 45° 斜面接回立柱內側面（不是薄懸臂）。"""
    hip = build_hip_bracket_left()
    (xa, _), (xb, _) = hip_foot_holes()
    x0 = P.HIP_PLATE_REAR_X[0] - P.HIP_FOOT_LEN + 0.5
    x1 = P.HIP_PLATE_FRONT_X[1] + P.HIP_FOOT_LEN - 0.5
    yb = P.HIP_BASE_Y0
    # 底座 y 54～60、z 42～50：除了螺絲孔，整條是實心
    for x in np.arange(x0, x1, 2.0):
        if min(abs(x - xa), abs(x - xb)) < P.HIP_FOOT_CBORE_D / 2 + 0.5:
            continue
        assert _solid(hip, x - 0.4, x + 0.4, yb + 0.3, P.HIP_POST_Y0 - 0.3, P.HIP_MOUNT_Z1 + 0.3, P.HIP_MOUNT_Z1 + P.HIP_FOOT_T - 0.3), x
    # 立柱根部加厚：在立柱 x 範圍內，y 54～60 一路實心到 HIP_ROOT_Z1，斜面頂接到立柱
    rx0, fx1 = P.HIP_PLATE_REAR_X[0], P.HIP_PLATE_FRONT_X[1]
    assert _solid(hip, rx0 + 0.5, fx1 - 0.5, yb + 0.3, P.HIP_POST_Y0 + 0.5, P.HIP_MOUNT_Z1 + 0.3, P.HIP_ROOT_Z1 - 0.3)
    zc = P.HIP_ROOT_Z1 + P.HIP_ROOT_CHAMFER / 2
    assert _solid(hip, rx0 + 0.5, fx1 - 0.5, P.HIP_POST_Y0 - P.HIP_ROOT_CHAMFER / 2 + 1.0, P.HIP_POST_Y0 + 0.5, zc - 0.2, zc + 0.2)


def test_foot_screw_heads_seat_on_feet(placed):
    """前後兩隻腳的 M3 × 12：螺絲頭坐在腳頂面，頭的範圍往上沒有骨盆架、也沒有任何零件擋起子。
    （#215 之前斜撐蓋住螺絲頭，頭坐不到腳頂面，M3 × 12 碰不到螺母。）"""
    from manifold3d import Manifold

    hip = build_hip_bracket_left()
    top = P.HIP_MOUNT_Z1 + P.HIP_FOOT_T
    r = P.M3_HEAD_D / 2 - 0.25
    for hx, hy in hip_foot_holes():
        head = Manifold.cylinder(300.0, r, r, 32).translate([hx, hy, top + 0.05])
        assert (hip ^ head).volume() < 1e-6, hx
        assert _solid(hip, hx + P.M3_CLEAR / 2 + 0.3, hx + r, hy - 0.3, hy + 0.3, top - 1.0, top - 0.1)
        for s in (1, -1):
            col = Manifold.cylinder(250.0, r, r, 32).translate([hx, s * hy, top + 0.05])
            for key, ms in placed.items():
                for m in ms:
                    assert (m ^ col).volume() < 1e-6, (key, hx, s)


def test_hip_base_clear_of_saddle_body():
    """加寬到 y 54 的底座離支撐座中間那段（|y| ≤ SADDLE_HALF_W，比頂面高的地方，例如後段往上翹）至少 10 mm。"""
    assert P.HIP_BASE_Y0 - P.SADDLE_HALF_W >= 10.0


def _solid(m, x0, x1, y0, y1, z0, z1):
    probe = _ybox(x0, x1, y0, y1, z0, z1)
    return (m ^ probe).volume() == pytest.approx(probe.volume(), rel=1e-6)


def _empty(m, x0, x1, y0, y1, z0, z1):
    return (m ^ _ybox(x0, x1, y0, y1, z0, z1)).volume() < 1e-6


def test_no_screw_from_below(parts):
    """第三顆拿掉後：骨盆架立柱底面沒有熱熔螺母孔（立柱中間一路實心到腳頂），
    支撐座頂板在骨盆架中心底下也沒有穿孔（頂板 12 mm 實心）。"""
    from tracks_cad.parts import hip_xc

    sd = parts["saddle_legless"].solid
    hip = build_hip_bracket_left()
    x, y = hip_xc(), P.HIP_SCREW_Y
    assert _solid(hip, x - 3, x + 3, y - 3, y + 3, P.HIP_MOUNT_Z1 + 0.2, P.HIP_ROOT_Z1 - 0.2)
    for s in (1, -1):
        assert _solid(sd, x - 3, x + 3, s * y - 3, s * y + 3, P.HIP_MOUNT_Z0 + 0.2, P.HIP_MOUNT_Z1 - 0.2)


def _holes_in_slice(m, z):
    """在 z 切開，回傳每個孔（順時針的輪廓）的中心和面積。"""
    out = []
    for poly in m.slice(z).to_polygons():
        q = np.asarray(poly)
        a = 0.5 * float(np.dot(q[:, 0], np.roll(q[:, 1], -1)) - np.dot(q[:, 1], np.roll(q[:, 0], -1)))
        if a < 0:
            out.append((q[:, 0].mean(), q[:, 1].mean(), -a))
    return out


def test_saddle_bottom_only_h_plate_holes(parts):
    """支撐座（拆腿版）底面只有 6 個開孔，位置就是鎖 H 底板的 6 個熱熔螺母孔（saddle_screws）。
    在底板那一層的幾個高度切開數孔：每個孔的中心對得上一個鎖點、大小是熱熔螺母孔；
    往上到熱熔螺母孔頂之前不會多出別的孔（以前的第三顆螺絲管、Ø4 透氣孔都沒有了）。"""
    from tracks_cad.parts import saddle_screws

    sd = parts["saddle_legless"].solid
    screws = saddle_screws()
    assert len(screws) == 6
    a_ins = np.pi * (P.INSERT_D / 2) ** 2
    for z in (P.CHASSIS_Z1 + 0.2, P.CHASSIS_Z1 + 1.5, P.CHASSIS_Z1 + P.SADDLE_FLOOR_T - 0.2):
        holes = _holes_in_slice(sd, z)
        assert len(holes) == 6, (z, [(round(x, 1), round(y, 1)) for x, y, _ in holes])
        for x, y, a in holes:
            assert min(np.hypot(x - sx, y - sy) for sx, sy in screws) < 0.1, (z, x, y)
            assert a == pytest.approx(a_ins, rel=0.03), (z, a)
    # 整個零件：一個實體，加上 10 個封閉空腔（負體積的殼），沒有通到外面
    comps = sd.decompose()
    assert sum(1 for c in comps if c.volume() > 0) == 1
    assert sum(1 for c in comps if c.volume() < 0) == 10


def test_saddle_hollow_walls_and_ribs():
    """使用者：「我要整塊從下面實心上來，但是！！ 中間可以是整個空心的啊！！」
    - 外形：骨盆架那一段整塊從底部（z 30）到頂面加寬到 |y| 76，沒有懸出的檐（每個高度都到外緣）。
    - 空腔四周（前後左右、底、頂）至少 SHELL_WALL − 0.3 的壁；空腔真的有挖。
    - 骨盆架底座底下（y 54～72）頂板至少 12 mm，前後兩隻腳的螺母孔下面還有 ≥ 6 mm 實心。"""
    from tracks_cad.belly import heightfield_solid, saddle_top
    from tracks_cad.parts import build_saddle, saddle_cells, saddle_legless_outer, wing_x

    xn, yn, T = saddle_top(True)
    outer = saddle_legless_outer(heightfield_solid(xn, yn, T, P.CHASSIS_Z1))
    sd = build_saddle(legless=True)
    x0, x1 = wing_x()
    for z in (P.CHASSIS_Z1 + 1, 80.0, P.HIP_MOUNT_Z1 - 1):
        assert _solid(outer, x0 + 1, x1 - 1, P.PLATFORM_Y1 - 1.0, P.PLATFORM_Y1 - 0.3, z - 0.3, z + 0.3)
    d = P.SHELL_WALL - 0.3
    cells = saddle_cells()
    for c in cells:
        for t in ((d, 0, 0), (-d, 0, 0), (0, d, 0), (0, -d, 0), (0, 0, d), (0, 0, -d)):
            assert (c.translate(list(t)) - outer).volume() < 1e-3, (c.bounding_box(), t)
    assert outer.volume() - sd.volume() > 0.5 * sum(c.volume() for c in cells)
    for c in cells:
        bx0, by0, _, bx1, by1, _ = c.bounding_box()
        if by0 > 0:
            xm = (bx0 + bx1) / 2
            for yy in np.arange(P.HIP_BASE_Y0, P.HIP_POST_Y1, 2.0):
                if min(np.hypot(xm - hx, yy + 0.2 - hy) for hx, hy in hip_foot_holes()) < P.INSERT_D / 2 + 1.0:
                    continue  # 腳的螺母孔
                assert _solid(sd, xm - 0.3, xm + 0.3, yy, yy + 0.4, P.HIP_MOUNT_Z0 + 0.2, P.HIP_MOUNT_Z1 - 0.2), yy
    for hx, hy in hip_foot_holes():
        z_ins = P.HIP_MOUNT_Z1 - P.INSERT_DEPTH
        assert _solid(sd, hx - 0.3, hx + 0.3, hy - 0.3, hy + 0.3, z_ins - 6.0, z_ins - 0.2)


def test_saddle_top_clear_of_belly_and_hip_roll(legless):
    """支撐座加寬段的頂面（z 128.7）和鴨子：
    - 加寬段（39 ≤ |y| ≤ 76、加寬的 x 範圍）正上方，鴨子最低點離頂面 ≥ 10 mm（量到約 14：軀幹底 z 142.9）。
    - 髖 roll 舵機外殼（roll_motor_bottom）最低點離頂面 ≥ 15 mm（量到約 18）。"""
    from tracks_cad.parts import wing_x

    x0, x1 = wing_x()
    top = P.HIP_MOUNT_Z1
    lowest_band, lowest_roll = np.inf, np.inf
    for name, _, tm in legless.meshes(P.LEGLESS_LIFT):
        v = np.asarray(tm.vertices)
        band = v[(v[:, 0] > x0) & (v[:, 0] < x1) & (np.abs(v[:, 1]) >= P.SADDLE_HALF_W + 3) & (np.abs(v[:, 1]) <= P.PLATFORM_Y1)]
        if len(band):
            lowest_band = min(lowest_band, band[:, 2].min())
        if "roll_motor_bottom" in name:
            lowest_roll = min(lowest_roll, v[:, 2].min())
    print(round(lowest_band - top, 1), round(lowest_roll - top, 1))
    assert lowest_band - top >= 10.0
    assert np.isfinite(lowest_roll) and lowest_roll - top >= 15.0


def test_saddle_insert_bosses():
    """支撐座鎖底盤的 6 顆熱熔螺母：空腔裡有 r SADDLE_BOSS_R 的柱子，孔四周到孔頂上面 3 mm 都是實心；
    底板是封閉的（壓在梁上的接觸面在）。"""
    from tracks_cad.parts import build_saddle, saddle_screws

    sd = build_saddle(legless=True)
    z0 = P.CHASSIS_Z1
    zt = z0 + P.SADDLE_INSERT_HOLE_DEPTH
    r = P.SADDLE_BOSS_R - 0.5
    for sx, sy in saddle_screws():
        for dx, dy in ((r, 0), (-r, 0), (0, r), (0, -r)):
            assert _solid(sd, sx + dx - 0.3, sx + dx + 0.3, sy + dy - 0.3, sy + dy + 0.3, z0 + 0.2, zt + 2.5), (sx, sy)
        assert _solid(sd, sx - 1.5, sx + 1.5, sy - 1.5, sy + 1.5, zt + 0.2, zt + 2.8), (sx, sy)


def test_saddle_cells_roofs_and_closed():
    """每個空腔：頂是 CELL_ROOF_DEG 的斜屋頂（沒有朝下的平面，所以底面朝下印不用支撐）；
    2026-12-13 起空腔是封閉的：底板在空腔正下方是實心（以前的 Ø4 透氣孔拿掉）。"""
    from tracks_cad.geom import to_trimesh
    from tracks_cad.parts import build_saddle, saddle_cells

    assert P.CELL_ROOF_DEG >= 50.0
    sd = build_saddle(legless=True)
    cells = saddle_cells()
    assert len(cells) == 10
    for c in cells:
        tm = to_trimesh(c)
        nz = tm.face_normals[:, 2]
        up = nz > 1e-6
        # 空腔往上的面（零件上是朝下的天花板）都不比 CELL_ROOF_DEG 平
        assert nz[up].max() <= np.cos(np.radians(P.CELL_ROOF_DEG)) + 1e-6, c.bounding_box()
        bx0, by0, _, bx1, by1, _ = c.bounding_box()
        xm, ym = (bx0 + bx1) / 2, (by0 + by1) / 2
        assert _solid(sd, xm - 2.0, xm + 2.0, ym - 2.0, ym + 2.0, P.CHASSIS_Z1 + 0.05, P.CHASSIS_Z1 + P.SADDLE_FLOOR_T - 0.05)
