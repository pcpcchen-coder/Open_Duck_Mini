"""圓頂外殼的包絡、代價與零件門檻。幾何層級：沒有列印、沒有實機。"""

import json

import numpy as np
import pytest
import trimesh

from dome_shell_cad import check as C
from dome_shell_cad import params as P
from dome_shell_cad import shape as S
from dome_shell_cad.deps import BC, BP, BX, box, cyl, hp


def test_not_bigger_than_the_whole_duck(r):
    assert r["sizes"]["whole_after_lwh_mm"] == r["sizes"]["whole_before_lwh_mm"]


def test_parts_are_single_solid_pieces():
    for k, m in {**S.body_parts(), "crown": S.crown()}.items():
        assert m.status().name == "NoError", k
        assert len(m.decompose()) == 1, k


def test_same_mounts_as_box_shell():
    """和箱型外殼能互換：同一對鎖架、同樣的側面與前面螺絲孔，兩邊都要通。"""
    ours, theirs = S.body_parts(), BX.placed()
    # 用的就是箱型外殼 STL 檔裡的那一對鎖架
    for s in ("left", "right"):
        part = next(p for p in BX.print_parts() if p.key == f"rail_{s}")
        stl = trimesh.load(BC.STL / f"rail_{s}.stl")
        assert ours[f"rail_{s}"].volume() == pytest.approx(stl.volume, rel=1e-3)
        assert np.allclose(stl.extents, np.ptp(np.asarray(part.printable().bounding_box()).reshape(2, 3), axis=0), atol=0.05)
    # 側殼真的坐在鎖架四個臂端上：往內推 0.2 mm，每個臂端都會壓到
    pushed = ours["side_shell_left"].translate([0, -0.2, 0])
    for x in BP.FOOT_X:
        for z in BP.ARM_SCREW_Z:
            end = pushed ^ ours["rail_left"] ^ box(x - 6, x + 6, 90, 110, z - 6, z + 6)
            assert end.volume() > 0.2 * 50, (x, z)
    for x in BP.FOOT_X:
        for z in BP.ARM_SCREW_Z:
            pin = cyl("y", (x, 0, z), 1.5, BP.ARM_END_Y - BP.INSERT_DEPTH + 0.1, 112)
            assert (pin ^ ours["side_shell_left"]).volume() < 0.01 and (pin ^ theirs["side_pod_left"]).volume() < 0.01
            # 螺絲頭底下有料：沉座到鎖架臂端 3.4 mm，和箱型側箱一樣
            seat = cyl("y", (x, 0, z), 5.5, BP.ARM_END_Y + 0.1, BP.ARM_END_Y + 1.4) - cyl("y", (x, 0, z), 1.8, 90, 120)
            assert (seat ^ ours["side_shell_left"]).volume() > 0.97 * seat.volume()
    for y, z in BP.SKIRT_SCREW:
        pin = cyl("x", (0, y, z), 1.5, P.SIDE_X1 - P.WALL - BP.INSERT_DEPTH + 0.1, 100)
        assert (pin ^ ours["side_shell_left"]).volume() < 0.01 and (pin ^ ours["belly"]).volume() < 0.01
        # 起子從正前方伸得進去
        assert (cyl("x", (0, y, z), 3.5, P.SIDE_X1 + P.BELLY_SEAT_T + 0.1, 120) ^ ours["belly"]).volume() < 0.01


def test_head_never_touches_cover(r):
    for name, v in r["head_clearance"].items():
        assert v["min_mm"] >= P.CLEAR_POSE, name
    s = r["head_range_scan"]
    assert s["poses"] == 875 and s["hits_cover"] == 0 and s["min_mm"] >= P.CLEAR_POSE


def test_gap_function_detects_a_hit():
    assert C.gap_to_cover(np.array([[-18.0, 95.0, 150.0]])) < 0
    assert C.gap_to_cover(np.array([[80.0, 0.0, 100.0]])) < 0
    assert C.gap_to_cover(np.array([[300.0, 0.0, 400.0]])) == 40.0


def test_simplified_envelope_covers_the_real_parts():
    """碰撞檢查用的簡化外形，和真的零件差不到 0.3 mm。"""
    env = S.envelope()
    ps = S.body_parts()
    real = ps["side_shell_left"] + ps["side_shell_right"] + ps["belly"]
    pts = np.asarray(real.to_mesh().vert_properties)[:, :3]
    tm = C.to_trimesh(env)
    _, d, _ = trimesh.proximity.closest_point(tm, pts)
    outside = d[~tm.contains(pts)]
    assert outside.max(initial=0) < 0.3


def test_neck_moment_within_budget(r):
    n = r["neck"]
    assert n["crown_increase_pct"] <= n["budget_pct"] < n["full_dome_increase_pct"]
    # 每個要出力的姿勢，都不能超過「現在最吃力的姿勢＋預算」
    held = [v["neck_pitch"]["crown"] for k, v in n["poses"].items() if k != "rest"]
    assert max(held) <= n["poses"]["nav_look"]["neck_pitch"]["now_nm"] * (1 + P.HEAD_MOMENT_BUDGET)


def test_body_fixed_dome_does_not_fit_the_dock(r):
    b = r["body_fixed_dome"]
    assert b["width_mm"] > b["dock_inner_width_mm"]


def test_tipping_barely_changes(r):
    for case in ("main", "worst_extra_in_head"):
        now, new = r["stability"][case]["now"], r["stability"][case]["body_crown"]
        assert new["com_mm"][2] <= now["com_mm"][2]
        for k in ("tip_front_deg", "tip_rear_deg", "tip_side_deg_track_center"):
            assert new[k] >= now[k] - 0.3, (case, k)


def test_camera_mic_and_eyes_clear(r):
    assert set(r["camera_view_points_blocked"].values()) == {0}
    m = r["mic_and_eyes"]
    assert m["crown_top_below_mic_top_mm"] >= 2 and m["crown_to_mic_gap_mm"] >= 3
    assert m["eye_to_tab_mm"] > 5 and m["crown_head_overlap_mm3"] == 0


def test_crown_uses_existing_screws():
    from head_cad.parts import front_screw_y, rear_screw_y

    H = hp()
    for y, z, x in ((front_screw_y(), H.PANEL_SCREW_Z[1], H.FRONT_X + H.PANEL_T), (rear_screw_y(), H.HATCH_SCREW_Z[1], H.REAR_X - H.HATCH_T)):
        for s in (1, -1):
            pin = cyl("x", (0, s * y, z), 1.5, x - 6, x + 6)
            assert (pin ^ S.crown()).volume() < 0.01
            # 鎖耳要真的在：貼著頭那一面，孔的外圈是實心的
            a, b = sorted((x + np.sign(x) * 0.05, x + np.sign(x) * 0.25))
            ring = cyl("x", (0, s * y, z), 4.2, a, b) - cyl("x", (0, s * y, z), 1.9, a - 1, b + 1)
            assert (ring ^ S.crown()).volume() > 0.97 * ring.volume(), (x, s)
            assert all((pin ^ BC.head_solids()[k]).volume() < 0.01 for k in ("head_front_panel", "head_rear_hatch"))


def test_dock(r):
    d = r["dock"]
    assert d["hits_on_the_way_in"] == []
    assert min(d["gap_docked_mm"].values()) >= P.CLEAR_DOCK


def test_own_clearance(r):
    for k, v in r["own_clearance"].items():
        assert v["overlap_mm3"] == 0.0 and v["gap_mm"] >= 1.9, k


def test_goes_together(r):
    assert r["assembly"] == {"side_slide_in_hits": [], "belly_slide_in_hits": []}
    ps = list(S.body_parts().items())
    for i, (ka, a) in enumerate(ps):
        for kb, b in ps[i + 1 :]:
            assert (a ^ b).volume() < 0.5, (ka, kb)


def test_printable(r):
    for k, v in r["printing"].items():
        assert max(v["size_mm"]) <= P.BED - 10, k
        if k != "crown":  # 圓頂圈本來就要支撐
            assert v["bridged_mm2"] <= 420 and v["bridged_worst_layer_mm2"] <= 100, k


def test_crown_print_direction(r):
    """圓頂圈要支撐：懸空面積有上限，而且比反過來放少；內圈整圈貼著平台。"""
    from dome_shell_cad.parts import print_parts, unsupported_mm2

    m = next(p for p in print_parts() if p.key == "crown").printable()
    flipped = m.rotate([180, 0, 0])
    flipped = flipped.translate([0, 0, -flipped.bounding_box()[2]])
    now = r["printing"]["crown"]["bridged_mm2"]
    assert 0 < now <= P.CROWN_UNSUPPORTED_MAX < unsupported_mm2(flipped)[0]
    # 第一層：至少有一整圈 0.8 mm 寬
    assert m.slice(0.1).area() > 2 * np.pi * P.CROWN_R * 0.8


def test_belly_stays_behind_the_tracks(r):
    f = r["front_reach"]
    assert f["behind_track_front_mm"] > 5
    assert f["further_forward_than_box_shell_mm"] == pytest.approx(f["belly_front_x_mm"] - f["box_shell_skirt_front_x_mm"], abs=0.11)


def test_json_matches_code(r):
    assert json.loads(C.OUT.read_text(encoding="utf-8")) == json.loads(json.dumps(r, ensure_ascii=False))


def test_stl_matches_code():
    from dome_shell_cad.parts import print_parts

    want = {p.key: p for p in print_parts()}
    files = {f.stem: f for f in C.STL.glob("*.stl")}
    assert set(files) == set(want)
    for k, f in files.items():
        t = trimesh.load(f)
        assert t.is_watertight, k
        assert t.volume == pytest.approx(want[k].printable().volume(), rel=1e-3), k
