"""包絡與代價的門檻。幾何層級：沒有列印、沒有實機。"""

import json

import pytest

from box_shell_cad import check as C
from box_shell_cad import params as P
from box_shell_cad import shape as S


def test_not_bigger_than_the_whole_duck(r):
    assert r["sizes"]["whole_after_lwh_mm"] == r["sizes"]["whole_before_lwh_mm"]


def test_shapes_are_single_solid_pieces():
    for k, m in {**S.body_parts(), **S.optional_parts(), "visor": S.visor()}.items():
        assert m.status().name == "NoError", k
        assert len(m.decompose()) == 1, k


def test_left_right_symmetric():
    assert S.side_pod(1).volume() == pytest.approx(S.side_pod(-1).volume(), rel=1e-4)


def test_head_never_touches_cover(r):
    for name, v in r["head_clearance"].items():
        assert v["min_mm"] >= P.CLEAR_POSE, name
    scan = r["head_range_scan"]
    assert scan["hits_cover"] == 0 and scan["min_mm"] >= P.CLEAR_POSE


def test_gap_function_detects_a_hit():
    """檢查本身要抓得到碰撞：側箱裡面的點是負的，遠處的點回傳上限。"""
    import numpy as np

    assert C.gap_to_cover(np.array([[-40.0, 90.0, 150.0]])) < 0
    assert C.gap_to_cover(np.array([[300.0, 0.0, 400.0]])) == 40.0


def test_shoulder_is_needed():
    """拿掉斜肩就會被低頭＋側傾的頭碰到（證明掃描有涵蓋最壞姿勢）。"""
    import numpy as np

    h = C.head_pose()
    h.set({"neck_pitch": -8, "head_pitch": -30}, 0, 28)
    w = h.to_cart(C.head_points())
    in_box = (np.abs(w[:, 1]) > 58) & (np.abs(w[:, 1]) < 95) & (w[:, 0] < 40) & (w[:, 0] > -100) & (w[:, 2] < P.BOX_Z1 - 10)
    assert in_box.any()


def test_neck_moment_within_budget(r):
    n = r["neck"]
    assert n["h1_increase_pct"] <= n["budget_pct"]
    assert n["h2_increase_pct"] > n["budget_pct"]


def test_does_not_make_tipping_worse(r):
    for case in ("main", "worst_extra_in_head"):
        now, new = r["stability"][case]["now"], r["stability"][case]["body_h1"]
        assert new["com_mm"][2] <= now["com_mm"][2]
        for k in ("tip_front_deg", "tip_rear_deg", "tip_side_deg_track_center"):
            assert new[k] >= now[k] - 0.1, (case, k)


def test_camera_and_eyes_clear(r):
    assert set(r["camera_view_points_blocked"].values()) == {0}
    assert r["eye_view"]["side_margin_mm"] > 0 and r["eye_view"]["bottom_margin_mm"] > 0


def test_dock(r):
    d = r["dock"]
    assert d["hits_on_the_way_in"] == []
    assert min(d["gap_docked_mm"].values()) >= P.CLEAR_DOCK
    assert P.BOX_HALF_W + P.ARM_T < d["tracks_half_width_mm"]  # 連側飾都比履帶窄


def test_dock_is_placed_right():
    """V 形座要在觸片高度附近（車座標 z 約 203），不然上一個測試沒有意義。"""
    from dock_cad.dock_parts import build_all
    from dock_cad.duck import load_duck

    dz = float(load_duck().print_to_dock([[0.0, 0.0, 0.0]])[0][2])
    b = next(p for p in build_all(dz) if p.key == "dock_cradle").solid.bounding_box()
    assert b[2] < 203 < b[5]


def test_own_clearance(r):
    for k, v in r["own_clearance"].items():
        assert v["overlap_mm3"] == 0.0, k
        assert v["gap_mm"] >= 1.9, k


def test_json_matches_code(r):
    assert json.loads(C.OUT.read_text(encoding="utf-8")) == json.loads(json.dumps(r, ensure_ascii=False))
