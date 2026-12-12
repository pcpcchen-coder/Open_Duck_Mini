"""縮窄（2026-12-12 使用者選「中縮 269 mm」，整合線轉述）：舵機座、鏈輪、履帶、導輪板每邊往內 20 mm。

這裡檢查縮窄後的寬度、間隙和翻倒角；骨盆架三顆螺絲、充電座、X1C、夾塊與後梁的檢查在原本的測試檔裡（照舊要過）。
評估與三個方案見 ../narrow-options.md。數字都是 CAD 幾何與估計，沒有實機。
"""

import numpy as np
import pytest
import trimesh

from tracks_cad import params as P
from tracks_cad.geom import to_trimesh
from tracks_cad.parts import assembly_solids, cap_bosses


@pytest.fixture(scope="module")
def placed(parts):
    return assembly_solids(list(parts.values()), kit="legless")


def _min_dist(a, b, margin=25.0) -> float:
    """a 的表面取樣點到 b 的最近距離（只看 b 外框加 margin 以內的點；都在外面就回 inf）。"""
    best = np.inf
    for ma in a:
        ta = to_trimesh(ma)
        pts = np.vstack([ta.vertices, ta.sample(20000, seed=0)])
        for mb in b:
            tb = to_trimesh(mb)
            lo, hi = tb.bounds
            sel = pts[np.all((pts >= lo - margin) & (pts <= hi + margin), axis=1)]
            if len(sel):
                _, d, _ = trimesh.proximity.closest_point(tb, sel)
                best = min(best, float(d.min()))
    return best


def test_width_is_middle_option(result):
    """外寬 = 鏈輪外側擋邊 × 2；使用者選的中縮是 269 mm（每邊 −20）。"""
    lay = result.summary["layout"]
    assert P.NARROW_DY == 20.0
    assert lay["overall_width_mm"] == pytest.approx(2 * P.WHEEL_Y1, abs=0.05)
    assert lay["overall_width_mm"] == pytest.approx(269.4, abs=0.05)
    assert lay["track_gauge_B_mm"] == pytest.approx(234.4, abs=0.05)


def test_belt_clear_of_saddle_block(placed):
    """履帶（上段）離拆腿版支撐座的加寬段（|y| 76，從 z 30 起）至少 15 mm：手指、線材、灰塵的空間。
    2026-12-12 支撐座整塊加寬後重算：26.2 mm（以前到翼板 |y| 82 是 20.6 mm）。"""
    d = _min_dist(placed["track_belt"], placed["saddle_legless"])
    assert d >= 15.0, d


def test_saddle_clear_of_servo_cap(placed):
    """縮窄後舵機蓋的夾塊離支撐座後端最近（約 5 mm）：至少 3 mm，裝的時候不會卡。"""
    d = _min_dist(placed["servo_cap"], placed["saddle_legless"])
    assert d >= 3.0, d


def test_bracket_far_from_moving_parts(placed):
    """骨盆架離履帶、鏈輪、舵機座、舵機蓋都超過 25 mm（縮窄不碰骨盆架）。"""
    for key in ("track_belt", "drive_sprocket", "idler_sprocket", "servo_pod_left", "servo_pod_right", "servo_cap"):
        assert _min_dist(placed[key], placed["hip_bracket"]) == np.inf, key


def test_rear_pad_clears_cap_bosses():
    """後梁中段（|y| ≤ REAR_PAD_HALF_W）讓開舵機蓋的螺絲柱（半徑 4.5），留至少 5 mm。"""
    for _, y in cap_bosses():
        assert abs(y) - 4.5 - P.REAR_PAD_HALF_W >= 5.0
    assert P.REAR_PAD_HALF_W >= P.SADDLE_HALF_W


def test_side_tip_still_above_threshold(parts_json_legless):
    """左右翻倒角（以履帶中心為支點）四種重量情況都 ≥ 30°；整合線要求掉到 30° 以下要停下來回報。"""
    for name, sc in parts_json_legless["mass_scenarios"].items():
        if isinstance(sc, dict) and "tip_side_deg_track_center" in sc:
            assert sc["tip_side_deg_track_center"] >= 30.0, name


@pytest.fixture(scope="module")
def parts_json_legless(result):
    return result.summary["legless"]


#: 從車底下鎖骨盆架第三顆螺絲時，把車抬高用的兩疊墊塊（車座標，x0, x1, 半寬）。
#: 前面那疊墊在前梁底下（要放進兩個導輪中間）；後面那疊墊在後梁中間，要放進兩邊舵機座的擱板中間
#: （擱板從 |y| = LEDGE_Y0 起、底面比梁低）。
LIFT_BLOCKS = {"front": (25.0, 60.0, 90.0), "rear": (-138.0, -97.0, 35.0)}  # 前：寬 ≤ 180、前後 ≤ 35；後：寬 ≤ 70、前後 ≤ 40
#: 墊塊高度：底下那顆用長臂 L 形扳手時要 ≥ 120 mm（算式在 test_legless.test_hip_under_screw_l_key_procedure）。
LIFT_BLOCK_H = 120.0


@pytest.mark.parametrize("name", list(LIFT_BLOCKS))
def test_lift_blocks_fit_and_touch_chassis(placed, name):
    """組裝說明寫的墊塊（前：寬 ≤ 180、前後 ≤ 35；後：寬 ≤ 70、前後 ≤ 40；高 120 mm）放得進去：墊塊範圍（梁底面以下）沒有零件，頂面有底盤可以頂。"""
    from manifold3d import Manifold

    x0, x1, hw = LIFT_BLOCKS[name]
    block = Manifold.cube([x1 - x0, 2 * hw, LIFT_BLOCK_H]).translate([x0, -hw, P.CHASSIS_Z0 - LIFT_BLOCK_H - 0.05])
    for key, ms in placed.items():
        for m in ms:
            assert (m ^ block).volume() < 1e-6, (name, key)
    top = Manifold.cube([x1 - x0, 2 * hw, 1.0]).translate([x0, -hw, P.CHASSIS_Z0])
    touch = sum((m ^ top).volume() for m in placed["chassis"])
    assert touch >= 0.5 * (x1 - x0) * 2 * hw * 1.0 * 0.5, (name, touch)
