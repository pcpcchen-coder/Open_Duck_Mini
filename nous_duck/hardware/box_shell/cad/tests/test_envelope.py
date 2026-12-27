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
        assert len(m.decompose()) == 1, k  # 一體，沒有飄著的碎塊


def test_left_right_symmetric():
    assert S.body_parts()["side_pod_left"].volume() == pytest.approx(S.body_parts()["side_pod_right"].volume(), rel=1e-4)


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
    from dock_cad import params as DP

    # V 形座可以上下調，三個高度都要掃到（之前鍵名寫錯，只掃了中間高度）
    assert d["cradle_heights_scanned_mm"] == [-DP.CRADLE_ADJUST, 0, DP.CRADLE_ADJUST]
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


def test_goes_together(r):
    a = r["assembly"]
    assert a["pod_slide_in_hits"] == [] and a["rail_overlap_mm3"] == {}


def test_parts_do_not_overlap():
    ps = list(S.body_parts().items())
    for i, (ka, a) in enumerate(ps):
        for kb, b in ps[i + 1 :]:
            assert (a ^ b).volume() < 0.5, (ka, kb)


def test_screws_line_up():
    """每顆螺絲的軸線上，兩件零件都是通的，而且熱熔螺母孔底有料。"""
    from box_shell_cad.deps import cyl

    p = S.body_parts()
    for x in P.FOOT_X:
        for z in P.ARM_SCREW_Z:
            pin = cyl("y", (x, 0, z), 1.5, P.ARM_END_Y - P.INSERT_DEPTH + 0.1, 105)
            assert (pin ^ p["side_pod_left"]).volume() < 0.01 and (pin ^ p["rail_left"]).volume() < 0.01
        # 骨盆架腳的螺絲：鎖架上是通孔，和骨盆架的孔同軸
        pin = cyl("z", (x, P.FOOT_Y, 0), 1.5, P.HIP_FOOT_TOP_Z - 7, P.HIP_FOOT_TOP_Z + 40)
        hip = [m for m in C.cart_solids()["hip_bracket"] if m.bounding_box()[1] > 0][0]
        assert (pin ^ p["rail_left"]).volume() < 0.01 and (pin ^ hip).volume() < 0.01
        # 螺絲頭與起子（Ø6）從正上方伸得進去
        head = cyl("z", (x, P.FOOT_Y, 0), 3.0, P.HIP_FOOT_TOP_Z + P.TONGUE_T + 0.1, P.HIP_FOOT_TOP_Z + 100)
        assert (head ^ p["rail_left"]).volume() < 0.01 and (head ^ hip).volume() < 0.5
    for y, z in P.SKIRT_SCREW:
        pin = cyl("x", (0, y, z), 1.5, P.BOX_X1 - P.WALL - P.INSERT_DEPTH + 0.1, 50)
        assert (pin ^ p["side_pod_left"]).volume() < 0.01 and (pin ^ p["front_skirt"]).volume() < 0.01


def test_printable(r):
    for k, v in r["printing"].items():
        assert max(v["size_mm"]) <= P.BED - 10, k
        if not k.startswith("rail"):  # 鎖架的舌片尖端允許一點支撐
            assert v["bridged_mm2"] <= 220, k


def test_stl_matches_code():
    import trimesh

    from box_shell_cad.parts import print_parts

    want = {p.key: p for p in print_parts()}
    files = {f.stem: f for f in C.STL.glob("*.stl")}
    assert set(files) == set(want)
    for k, f in files.items():
        t = trimesh.load(f)
        assert t.is_watertight, k
        assert t.volume == pytest.approx(want[k].printable().volume(), rel=1e-3), k


def test_optional_trim():
    """側飾貼著側箱但不重疊；2 個孔對得上，側箱外皮沒有打穿。"""
    from box_shell_cad.deps import cyl

    pod, trims = S.body_parts()["side_pod_left"], S.optional_parts()
    trim = trims["side_trim_left"]
    assert (pod ^ trim).volume() < 0.01
    assert trim.volume() == pytest.approx(trims["side_trim_right"].volume(), rel=1e-4)
    assert all(len(m.decompose()) == 1 for m in trims.values())
    skin = P.BOX_HALF_W - P.TRIM_SKIN
    for x, z in P.TRIM_SCREW:
        assert (cyl("y", (x, 0, z), 1.5, 90, skin - 0.01) ^ pod).volume() < 0.01
        plug = cyl("y", (x, 0, z), 1.5, skin, P.BOX_HALF_W)
        assert (plug ^ pod).volume() == pytest.approx(plug.volume(), rel=0.01)
        assert (cyl("y", (x, 0, z), 1.5, P.BOX_HALF_W, P.BOX_HALF_W + P.INSERT_DEPTH - 0.1) ^ trim).volume() < 0.01
    for ms in C.cart_solids().values():
        assert all((m ^ t).volume() < 0.01 for m in ms for t in trims.values())
