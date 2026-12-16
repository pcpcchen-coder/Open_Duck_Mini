"""舵機蓋外側加螺絲、蓋板壓條（2026-12-15 試做，使用者 2026-12-16 採用：「採用」，整合線轉述）。

使用者試配舵機座後（整合線轉述）：「舵機在盒子裡 有一點晃，正常嗎？」
「這設計有問題！ 受力在外側 結果外側沒有螺絲？ 盒子蓋上後，鴨子壓上去之後，外側的上蓋沒有螺絲鎖固，要加強！」

這裡檢查：外側兩根柱子有熱熔螺母孔、蓋子有對應的通孔並且整片坐在柱子上；新長出來的部分離鏈輪、履帶、
底盤、支撐座都至少 3 mm；壓條名目上壓進舵機 0.2 mm、只壓在舵機側面平的那段；起子從上面伸得到外側螺絲；
受力是手算估計（槓桿＋梁公式，不是應力分析），數字寫在 cad/README.md，這裡核對同一套算法。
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
    cap_inner_bosses,
    cap_outer_bosses,
    cap_ribs,
    ledge_inserts,
    plug_slot,
    pod_box,
    pod_xc,
    servo_box,
)

#: 外側柱子、蓋子外側那塊和其他零件至少要留的距離。
MIN_CLEAR = 3.0


@pytest.fixture(scope="module")
def placed(parts):
    return assembly_solids(list(parts.values()), kit="legless")


def _outside_pod_x(m):
    """只留舵機座 x 範圍以外的部分（新長出來的外側柱子、蓋子蓋在柱子上那塊）。"""
    x0, x1, *_ = pod_box()
    return (m ^ box(-400, x0, -400, 400, -50, 200)) + (m ^ box(x1, 400, -400, 400, -50, 200))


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


def _ring_solid(m, x, y, z, r_in, r_out):
    ring = CrossSection.circle(r_out, 48).translate([x, y]) - CrossSection.circle(r_in, 48).translate([x, y])
    return (m.slice(z) ^ ring).area() == pytest.approx(ring.area(), rel=1e-3)


def test_outer_bosses_symmetric_and_outboard():
    """外側兩根柱子對舵機座 x 中心對稱（蓋子才能左右共用），而且比內側螺絲靠外側很多。"""
    (xa, ya), (xb, yb) = cap_outer_bosses()
    assert ya == yb == P.CAP_OUTER_BOSS_Y
    assert (xa + xb) / 2 == pytest.approx(pod_xc(), abs=1e-9)
    x0, x1, *_ = pod_box()
    assert xa < x0 and xb > x1  # 在前後端牆外側，不佔舵機槽
    sx0, sx1, sy0, sy1, *_ = servo_box()
    # 外側螺絲離舵機外側面（受力那邊）不到 6 mm；內側的在 43 mm 外
    assert sy1 - P.CAP_OUTER_BOSS_Y == pytest.approx(5.75)
    assert all(sy1 - y > 40 for _, y in cap_inner_bosses())


def test_outer_inserts_and_cap_holes(parts):
    """柱子頂有 M3 熱熔螺母孔（深 INSERT_DEPTH），四周至少 2 mm 實心（前端牆的舊出線口沒切到柱子）；
    蓋子在同一點有 M3 通孔，孔四周也是實心。"""
    pod, cap = parts["servo_pod_left"].solid, parts["servo_cap"].solid
    z1 = pod_box()[5]
    for x, y in cap_outer_bosses():
        for z in (z1 - 1.0, z1 - P.INSERT_DEPTH + 1.0):
            assert _is_hole(pod, x, y, z, P.INSERT_D / 2 - 0.1)
            assert _ring_solid(pod, x, y, z, P.INSERT_D / 2 + 0.1, P.CAP_BOSS_R - 0.5)
        # 孔底下是實心（熱熔螺母孔不是通孔）
        assert not _is_hole(pod, x, y, z1 - P.INSERT_DEPTH - 1.0, 0.5)
        zc = z1 + P.CAP_T / 2
        assert _is_hole(cap, x, y, zc, P.M3_CLEAR / 2 - 0.1)
        assert _ring_solid(cap, x, y, zc, P.M3_CLEAR / 2 + 0.1, P.CAP_BOSS_R - 0.5)


def test_outer_post_full_height_not_a_tab(parts):
    """外側柱子從舵機座底面一路長到頂面，整面接在端牆上（不是懸臂的小耳朵）。"""
    pod = parts["servo_pod_left"].solid
    x0, x1, _, _, z0, z1 = pod_box()
    r = P.CAP_BOSS_R
    for x, y in cap_outer_bosses():
        for z in np.linspace(z0 + 0.2, z1 - P.INSERT_DEPTH - 0.5, 6):
            assert not _is_hole(pod, x, y, z, 0.5)
            # 柱子到端牆之間整段實心
            xa, xb = (x, x0 + 0.5) if x < x0 else (x1 - 0.5, x)
            web = CrossSection.square([xb - xa, 2 * r - 1.0]).translate([xa, y - r + 0.5])
            assert (pod.slice(z) ^ web).area() == pytest.approx(web.area(), rel=1e-3)


def test_cap_outer_part_sits_on_posts(parts):
    """蓋子在舵機座 x 範圍以外的部分，底面整片都坐在柱子頂上（下面有柱子撐，不懸空）。"""
    pod, cap = parts["servo_pod_left"].solid, parts["servo_cap"].solid
    z1 = pod_box()[5]
    out_cap = _outside_pod_x(cap).slice(z1 + 0.05)
    out_pod = _outside_pod_x(pod).slice(z1 - 0.05)
    # 熱熔螺母孔（Ø4）裝好後是銅螺母，蓋子的 Ø3.4 孔邊坐在螺母上：算成有撐
    for x, y in cap_outer_bosses():
        out_pod = out_pod + CrossSection.circle(P.INSERT_D / 2 + 0.01, 48).translate([x, y])
    assert out_cap.area() > 50
    assert (out_cap - out_pod).area() < 0.5


@pytest.mark.parametrize("key", ["drive_sprocket", "track_belt", "chassis", "saddle_legless", "hip_bracket", "idler_sprocket"])
def test_new_parts_clear_of_others(placed, key):
    """新長出來的部分（外側柱子、蓋子蓋在柱子上那塊）離其他零件至少 3 mm。左邊算（右邊是鏡像）。"""
    new = [_outside_pod_x(placed["servo_pod_left"][0]), _outside_pod_x(placed["servo_cap"][0])]
    for n in new:
        for other in placed[key]:
            assert _min_dist(n, other) >= MIN_CLEAR, key


def test_outer_post_gap_to_sprocket_boss():
    """外側柱子外緣到驅動鏈輪凸台（y = HORN_FACE_Y 起）3.2 mm。"""
    assert P.HORN_FACE_Y - (P.CAP_OUTER_BOSS_Y + P.CAP_BOSS_R) == pytest.approx(3.2, abs=0.01)


def test_ribs_press_servo_on_flat_face():
    """壓條底面比舵機頂面低 0.2 mm（名目上壓進去），在舵機槽裡面、只壓在舵機側面平的那段。"""
    sx0, sx1, sy0, sy1, sz0, sz1 = servo_box()
    c = P.SERVO_CLEAR
    ribs = cap_ribs()
    assert len(ribs) == 2
    for x0, x1, y0, y1, z0, z1 in ribs:
        assert z0 == pytest.approx(sz1 - P.CAP_RIB_PRELOAD)
        assert z1 == pytest.approx(pod_box()[5])
        assert z1 - z0 == pytest.approx(c + P.CAP_RIB_PRELOAD)  # 壓條高 0.5 mm
        assert sx0 - c < x0 and x1 < sx1 + c and sy0 - c < y0 and y1 < sy1 + c
        # 上游模型：舵機側面在出軸前 −6～+29 mm、出軸面往內 3.75～29.75 mm 是平的（見 README）
        dx0, dx1 = x0 - P.X_DRIVE, x1 - P.X_DRIVE
        assert -6.0 <= dx0 and dx1 <= 29.0
        assert P.SERVO_TOP_Y - y1 >= 3.75 - 1e-9 and P.SERVO_TOP_Y - y0 <= 29.75 + 1e-9
    # 對舵機座 x 中心對稱（左右共用）
    xs = sorted((r[0] + r[1]) / 2 for r in ribs)
    assert (xs[0] + xs[1]) / 2 == pytest.approx(pod_xc())


def test_ribs_do_not_block_plug_slot():
    """壓條不擋住接頭槽（插好線的舵機照樣從上面放進去，蓋子最後才蓋）。"""
    for r in cap_ribs():
        assert (box(*r) ^ plug_slot(P.LEDGE_Y0 - 1, servo_box()[2])).volume() < 1e-9


def test_screwdriver_reaches_outer_screws(placed):
    """外側兩顆螺絲正上方：頭（Ø6.5）以上、半徑 6 mm（細握把起子）一路到 z 120，沒有任何零件擋住。"""
    zt = pod_box()[5] + P.CAP_T
    for x, y in cap_outer_bosses():
        for s in (1, -1):
            reach = cyl("z", (x, s * y, 0), 6.0, zt + 0.05, 120.0, 32)
            for key, ms in placed.items():
                for m in ms:
                    assert (m ^ reach).volume() < 1e-6, key


def test_outer_screw_length_same_as_inner():
    """外側也用 M3 × 8：蓋板 3 mm，吃進熱熔螺母 5 mm，離孔底 1 mm。"""
    engage = P.CAP_SCREW_L - P.CAP_T
    assert 3.0 <= engage <= P.INSERT_DEPTH - 0.5


# ---------------------------------------------------------------- 受力手算（估計，不是應力分析）
E_RANGE = (2000.0, 3500.0)  # 列印 PLA 的彈性模數（MPa）大概範圍，實際看填充、層向


def _loads():
    js = json.loads((OUT_DIR / "parts.json").read_text())
    st = js["legless"]["stability_estimate"]
    w = st["total_kg"] * 9.81
    share = (P.X_IDLER - st["com_mm"][0]) / P.CENTER_DIST
    f = w * share / 2  # 每個後輪（驅動輪）
    sx0, sx1, sy0, sy1, *_ = servo_box()
    # 舵機當槓桿：力在履帶中心（y = TRACK_YC），蓋子在舵機外側上緣壓住、舵機座底在內側下緣頂住
    r_floor = f * (P.TRACK_YC - sy1) / (sy1 - sy0)
    r_cap = f + r_floor
    return f, r_cap, sy1


def test_static_wheel_load_estimate():
    f, r_cap, _ = _loads()
    assert f == pytest.approx(7.6, abs=0.1)
    assert r_cap == pytest.approx(12.4, abs=0.1)


def test_cap_before_after_estimate():
    """改之前：蓋板從內側牆頂懸出去 36 mm；改之後：外側螺絲在受力點內側 5.75 mm。"""
    _, r_cap, y_load = _loads()
    x0, x1, y0, *_ = pod_box()
    b, t = x1 - x0, P.CAP_T
    inertia = b * t**3 / 12
    pivot = y0 + P.POD_WALL
    # 改之前：懸臂
    lc = y_load - pivot
    before = [r_cap * lc**3 / (3 * e * inertia) for e in E_RANGE]
    assert before[0] == pytest.approx(0.83, abs=0.01) and before[1] == pytest.approx(0.47, abs=0.01)
    stress_before = r_cap * lc * t / 2 / inertia
    assert stress_before == pytest.approx(5.7, abs=0.1)
    # 改之前的撬開力：4 顆內側螺絲（蓋子 2、後梁夾緊 2）以內側牆頂為支點
    yin = [y for _, y in cap_inner_bosses()] + [y for _, y in ledge_inserts()]
    pry = r_cap * lc / sum(pivot - y for y in yin)
    assert pry == pytest.approx(12.5, abs=0.1)
    # 改之後：兩點支撐（內側螺絲平均位置、外側螺絲）＋外伸 c
    c = y_load - P.CAP_OUTER_BOSS_Y
    a = P.CAP_OUTER_BOSS_Y - sum(yin) / len(yin)
    t_in = r_cap * c / a
    t_out = r_cap + t_in
    assert t_out / 2 == pytest.approx(7.1, abs=0.1)
    assert t_in / 4 == pytest.approx(0.45, abs=0.05)
    after = [r_cap * c**2 * (a + c) / (3 * e * inertia) for e in E_RANGE]
    assert after[0] == pytest.approx(0.026, abs=0.002) and after[1] == pytest.approx(0.015, abs=0.002)
    assert before[1] / after[1] > 25


def test_rib_clamp_estimate():
    """壓條多壓 0.2 mm 的夾緊力（蓋板沿 x 當四點彎曲的梁）：約 35～62 N，比靜態把舵機往上推的 12.4 N 大。"""
    _, r_cap, _ = _loads()
    t = P.CAP_T
    _, _, _, y1, *_ = pod_box()
    width = y1 - (min(y for _, y in cap_inner_bosses()) - P.CAP_BOSS_R)
    inertia = width * t**3 / 12
    span = (2 * 21.0 + 2 * (pod_xc() - cap_outer_bosses()[0][0])) / 2
    a = span / 2 - P.CAP_RIB_DX
    total = [2 * P.CAP_RIB_PRELOAD * 6 * e * inertia / (a**2 * (3 * span - 4 * a)) for e in E_RANGE]
    assert total[0] == pytest.approx(35.4, abs=0.5) and total[1] == pytest.approx(62.0, abs=0.5)
    assert total[0] > 2 * r_cap
