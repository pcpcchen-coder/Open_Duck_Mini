"""裝起來對不對：履帶齒數、充電座相容、零件彼此不打架、和坐在車上的鴨子不干涉。

坐車版 2026-12-12 由使用者決定放掉：這裡的「坐在車上的鴨子」檢查只剩支撐座、舵機座等，底盤不再保證相容。
"""

import itertools
import math

import numpy as np
import pytest
import trimesh

from tracks_cad import params as P
from tracks_cad.geom import to_trimesh
from tracks_cad.belly import saddle_top, underside
from tracks_cad.parts import assembly_solids, cap_rib_press, cap_rib_press_volume, pod_box, saddle_top_z, servo_box, servo_boxes


#: 2026-12-12 使用者決定放掉坐車版之後，不再檢查和坐車版鴨子間隙的零件。
#: 底盤：前梁加寬後碰到坐車版的腳。履帶：同一天縮窄（使用者選「中縮 269 mm」）後，履帶往內 20 mm，
#: 坐車版的腳（|y| 約 102～105、z 20～45）落在履帶上。
SIT_DROPPED_KEYS = ("chassis", "track_belt")


@pytest.fixture(scope="module")
def placed(parts):
    return assembly_solids(list(parts.values()))


# ---------------------------------------------------------------- 履帶
def test_belt_teeth_integer_and_ring_fits():
    n = P.belt_teeth()
    assert n == pytest.approx(round(n), abs=1e-9)
    assert P.CENTER_DIST % 4 == 0
    # 節線＝履帶中性面：鏈輪 18 齒剛好一圈
    assert 2 * math.pi * P.R_P == pytest.approx(P.SPROCKET_TEETH * P.PITCH)


def test_belt_touches_floor_and_wheels_do_not(placed):
    belt_z0 = min(m.bounding_box()[2] for m in placed["track_belt"])
    assert belt_z0 == pytest.approx(0.0, abs=0.05)
    for key in ("drive_sprocket", "idler_sprocket"):
        assert min(m.bounding_box()[2] for m in placed[key]) >= 1.0


def test_body_ground_clearance(placed):
    for key in ("servo_pod_left", "servo_pod_right", "servo_cap", "chassis", "saddle"):
        for m in placed[key]:
            assert m.bounding_box()[2] >= P.GROUND_CLEAR, key


def test_frame_stays_inside_track_loop_width(placed):
    """車架都在履帶內側，不會被履帶刮到。

    例外（2026-12-16 採用的舵機座斜插版）：出軸那面擋板在 z 48 以上往外加厚到 y 100.05，伸到鏈輪擋邊（y 99.7 起）上方。
    那部分要整段高過擋邊頂（z 46.84）＋1、不到履帶內緣（BELT_Y0）；離鏈輪、履帶的 3 mm 間隙在 test_servo_lid.py 量。"""
    from tracks_cad.geom import box

    flange_top = P.WHEEL_Z + P.FLANGE_R
    for key in ("servo_pod_left", "servo_pod_right", "servo_cap", "chassis", "saddle"):
        for m in placed[key]:
            inner = m ^ box(-1000, 1000, -(P.WHEEL_Y0 - 1.0), P.WHEEL_Y0 - 1.0, -100, 1000)
            out = m - inner
            if out.is_empty():
                continue
            assert key.startswith("servo_pod"), key
            x0, y0, z0, x1, y1, z1 = out.bounding_box()
            assert z0 > flange_top + 1.0, key
            assert max(abs(y0), abs(y1)) < P.BELT_Y0, key


# ---------------------------------------------------------------- 充電座
def test_dock_face_matches_param(duck):
    assert duck.dock_face_x == pytest.approx(P.DOCK_FACE_X, abs=0.5)


def test_rear_clears_dock_plinth(placed, duck):
    rear = min(m.bounding_box()[0] for ms in placed.values() for m in ms)
    plinth = duck.dock_face_x - P.DOCK_PLINTH_BEHIND + P.DOCK_HARD_STOP
    assert rear >= plinth + P.DOCK_REAR_CLEAR


def test_width_fits_between_dock_arms(placed):
    half = max(max(abs(m.bounding_box()[1]), abs(m.bounding_box()[4])) for ms in placed.values() for m in ms)
    assert half <= P.DOCK_ARM_INNER_Y - P.DOCK_SIDE_CLEAR


def test_lift_within_dock_cradle_adjust():
    assert 0 < P.LIFT <= 15.0


# ---------------------------------------------------------------- 零件彼此
def test_servo_sits_in_pod(placed):
    pod = placed["servo_pod_left"][0]
    s = servo_boxes()[0]
    assert (pod ^ s).volume() < 1e-3
    x0, x1, y0, y1, z0, z1 = servo_box()
    px0, px1, py0, py1, pz0, pz1 = pod_box()
    assert px0 < x0 and x1 < px1 and py0 < y0 and y1 < py1 and pz0 < z0
    # 舵盤外表面比擋板外側高，鏈輪凸台不會碰到擋板
    assert P.HORN_FACE_Y > py1


def test_no_part_overlaps(placed):
    solids = [(k, i, m) for k, ms in placed.items() for i, m in enumerate(ms)]
    solids += [("servo", i, m) for i, m in enumerate(servo_boxes())]
    for (ka, ia, a), (kb, ib, b) in itertools.combinations(solids, 2):
        v = (a ^ b).volume()
        if {ka, kb} == {"servo_cap", "servo"} and ia == ib:
            # 蓋子壓條故意壓進舵機頂面 CAP_RIB_PRELOAD（0.1 mm）：重疊只能是壓條那一塊（2026-12-16 斜插版：一條沿 x 的壓條）
            assert cap_rib_press(ia).volume() == pytest.approx(cap_rib_press_volume(), rel=1e-6)
            assert ((a ^ b) - cap_rib_press(ia)).volume() < 0.5, f"{ka}[{ia}] 和 {kb}[{ib}] 除了壓條還有重疊"
            continue
        assert v < 0.5, f"{ka}[{ia}] 和 {kb}[{ib}] 重疊 {v:.2f} mm³"


# ---------------------------------------------------------------- 鴨子
@pytest.fixture(scope="module")
def duck_tris(duck):
    """抬高 LIFT 之後、z < 160 的鴨子三角形（車只會碰到這一段），形狀 (N, 3, 3)。"""
    tris = []
    for _, _, tm in duck.meshes(P.LIFT):
        t = np.asarray(tm.vertices)[np.asarray(tm.faces)]
        tris.append(t[t[:, :, 2].min(axis=1) < 160])
    return np.vstack(tris)


def test_feet_off_floor(duck):
    assert duck.vertices(P.LIFT)[:, 2].min() == pytest.approx(P.LIFT, abs=1e-6)


def test_saddle_meets_flat_belly(duck):
    v = duck.vertices(P.LIFT)
    inside = (v[:, 0] >= P.BELLY_FLAT_X0) & (v[:, 0] <= P.BELLY_FLAT_X1) & (np.abs(v[:, 1]) <= P.BELLY_FLAT_HALF_W)
    belly = v[inside][:, 2].min()
    assert belly == pytest.approx(P.BELLY_FLAT_Z + P.LIFT, abs=0.2)
    assert belly - saddle_top_z() == pytest.approx(P.VELCRO_T, abs=0.2)


def test_saddle_top_follows_belly_without_poking_in():
    """支撐座頂面（節點之間線性內插）處處在肚子下方至少 VELCRO_T；前段平面正好差 VELCRO_T。"""
    from scipy.interpolate import RegularGridInterpolator

    xs, ys, H = underside()
    xn, yn, T = saddle_top()
    f = RegularGridInterpolator((xn, yn), T)
    mi = (xs >= xn[0]) & (xs <= xn[-1])
    mj = (ys >= yn[0]) & (ys <= yn[-1])
    X, Y = np.meshgrid(xs[mi], ys[mj], indexing="ij")
    top = f(np.column_stack([X.ravel(), Y.ravel()])).reshape(X.shape)
    gap = H[np.ix_(mi, mj)] - top
    assert np.isfinite(gap).all()
    assert gap.min() >= P.VELCRO_T - 1e-6
    flat = (X >= P.BELLY_FLAT_X0) & (X <= P.BELLY_FLAT_X1) & (np.abs(Y) <= P.BELLY_FLAT_HALF_W - 3)
    # 肚子底面有幾個螺絲孔（x −30、−10，y ±10），孔的位置間隙大，所以用比例
    assert (gap[flat] <= P.VELCRO_T + 0.2).mean() >= 0.95
    # 後段跟著肚子往上翹：頂面和肚子的間隙不超過魔鬼氈＋1 mm（貼得住）
    assert (gap <= P.VELCRO_T + 1.0).mean() >= 0.95


def test_duck_stays_on_saddle(result):
    """鴨子對支撐座（不算魔鬼氈）：前後、左右都要有餘裕；質心前後偏 20 mm 也要過。"""
    s = result.summary["seat_stability_estimate"]
    assert s["rear_tip_deg"] >= 35 and s["rear_tip_deg_com_shift_20mm"] >= 25
    assert s["front_tip_deg"] >= 35 and s["front_tip_deg_com_shift_20mm"] >= 25
    assert s["side_tip_deg"] >= 24
    # 支撐面要包住質心的投影，而且前後至少各 40 mm
    assert s["rear_margin_mm"] >= 40 and s["front_margin_mm"] >= 40


def _surface_points(m, n=3000, seed=0):
    tm = to_trimesh(m)
    pts, _ = trimesh.sample.sample_surface_even(tm, n, seed=seed)
    return np.vstack([pts, tm.vertices])


def test_cart_clears_duck(placed, duck_tris):
    """車的每個零件（支撐座頂面除外）離鴨子至少 DUCK_CLEAR。

    先用外框篩出零件附近的鴨子三角形（外框外的三角形一定比 DUCK_CLEAR 遠），再算表面取樣點到它們的最近距離。

    2026-12-12 使用者決定放掉坐車版（整合線轉述「放掉坐車版」）：底盤前梁加寬後會碰到坐車版的腳，
    現行底盤不再保證和坐車版相容，所以底盤不算在這裡（SIT_DROPPED_KEYS）。同一天縮窄後履帶也碰到坐車版的腳，
    一起排除。其他零件照舊檢查。
    """
    lo_t, hi_t = duck_tris.min(axis=1), duck_tris.max(axis=1)
    worst = {}
    for key, ms in list(placed.items()) + [("servo", servo_boxes())]:
        if key in SIT_DROPPED_KEYS:
            continue
        for m in ms:
            x0, y0, z0, x1, y1, z1 = m.bounding_box()
            lo, hi = np.array([x0, y0, z0]) - P.DUCK_CLEAR - 1, np.array([x1, y1, z1]) + P.DUCK_CLEAR + 1
            near = duck_tris[np.all((hi_t >= lo) & (lo_t <= hi), axis=1)]
            if not len(near):
                continue
            pts = _surface_points(m)
            if key == "saddle":
                # 頂面（含後段往上翹的部分）由 test_saddle_top_follows_belly_without_poking_in 檢查
                pts = pts[pts[:, 2] < saddle_top_z() - 1.0]
            local = trimesh.Trimesh(vertices=near.reshape(-1, 3), faces=np.arange(len(near) * 3).reshape(-1, 3), process=False)
            _, d, _ = trimesh.proximity.closest_point(local, pts)
            worst[key] = min(worst.get(key, np.inf), d.min())
    print({k: round(v, 1) for k, v in worst.items()})
    bad = {k: round(v, 2) for k, v in worst.items() if v < P.DUCK_CLEAR}
    assert not bad, f"離鴨子太近（mm）：{bad}"
    # 會靠近鴨子的零件（支撐座側面）一定有算到
    assert "saddle" in worst


def test_duck_not_inside_cart(placed, duck):
    """反過來：鴨子的頂點不在任何零件裡面（抓「鴨子的面穿過零件」的情況）。底盤不算，理由同上。"""
    v = duck.vertices(P.LIFT)
    v = v[v[:, 2] < 200]
    for key, ms in placed.items():
        if key in SIT_DROPPED_KEYS:
            continue
        for m in ms:
            tm = to_trimesh(m)
            lo, hi = tm.bounds
            sel = v[np.all((v >= lo - 1) & (v <= hi + 1), axis=1)]
            if len(sel):
                assert not tm.contains(sel).any(), key


# ---------------------------------------------------------------- 估計
def test_stability_estimate(result):
    s = result.summary["stability_estimate"]
    assert s["tip_front_deg"] >= 25 and s["tip_rear_deg"] >= 25
    assert s["tip_side_deg_track_center"] >= 30
