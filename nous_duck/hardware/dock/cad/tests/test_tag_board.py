"""標籤立板：列印性、不撞充電座與鴨子、螺絲對得上、標籤位置與列印檔、重心。全部是幾何計算，沒有實機。"""

import json

import numpy as np
import pytest
import trimesh

from dock_cad import params as P
from dock_cad import tag_board as B
from dock_cad import tag_sheet as TS
from dock_cad.build import estimate_grams
from dock_cad.duck import load_duck
from dock_cad.geom import cyl, to_trimesh, union_all
from dock_cad.tag import detect_id, tag_bits

PARTS = {p.key: p for p in B.build_board()}


@pytest.mark.parametrize("key", PARTS)
def test_part_prints_without_support(key):
    m = PARTS[key].printable()
    tm = to_trimesh(m)
    assert tm.is_watertight and len(m.decompose()) == 1
    assert max(tm.extents) <= B.BED + 1e-6
    # 朝下的面：貼床，或是小孔的孔頂（水平孔最大 Ø7）。大片懸空要抓出來
    down = (tm.face_normals[:, 2] < -0.72) & (tm.triangles_center[:, 2] > 0.05)
    assert tm.area_faces[down].sum() < 420, tm.area_faces[down].sum()
    for i in np.flatnonzero(down):
        tri = tm.triangles[i]
        assert min(np.ptp(tri[:, 0]), np.ptp(tri[:, 1])) < 7.0


@pytest.mark.parametrize("name", [f"{k}.stl" for k in PARTS])
def test_committed_stl_matches_generator(name):
    got = trimesh.load(B.BOARD_DIR / name, force="mesh")
    want = PARTS[name[:-4]].printable()
    assert got.volume == pytest.approx(want.volume(), rel=1e-4)
    assert np.allclose(got.bounds.flatten(), want.bounding_box(), atol=1e-3)


def test_committed_summary_matches():
    assert json.loads((B.BOARD_DIR / "parts.json").read_text(encoding="utf-8")) == json.loads(json.dumps(B.summary(list(PARTS.values()))))


def test_nothing_overlaps(result):
    solids = B.assembled()
    for i, a in enumerate(solids):
        for b in solids[:i]:
            assert (a ^ b).volume() < 1.0
        for p in result.parts:
            assert (a ^ p.solid).volume() < 1.0, p.key


def test_sleeve_sits_on_the_arm_and_hugs_the_backrest(result):
    s = PARTS["tag_sleeve_left"].solid
    arm = next(p.solid for p in result.parts if p.key == "dock_arm_left")
    assert (s.translate([0, 0, -1]) ^ arm).volume() > 100  # 往下 1 mm 就坐到側翼
    mid = next(p.solid for p in result.parts if p.key == "dock_backrest_mid")
    for d in ([2, 0, 0], [-2, 0, 0], [0, -2, 0]):
        assert (s.translate(d) ^ mid).volume() > 50, d  # 前後、往內都被擋住


def test_screws_reach_the_inserts():
    """每顆螺絲沿軸線：穿過的那件是 Ø3.4、螺帽那件是 Ø4.0，兩個孔同心。"""
    s, lo, up, pa, sp, ti, br = (PARTS[k].solid for k in ("tag_sleeve_left", "tag_post_lower", "tag_post_upper_left", "tag_panel_left", "tag_splice", "tag_tie", "tag_brace"))
    rear, yc = P.BACK_REAR_X - B.FIT - B.LIP, (B.Y0 + B.Y1) / 2
    joints = [("y", (B.XC, 0, z), a, b, B.Y1, 1) for zs, a, b in ((B.lap_screws(B.LOWER_Z[0]), lo, s), (B.lap_screws(B.UPPER_Z[0]), lo, up)) for z in zs]
    joints += [("x", (0, (B.Y0 + B.Y2) / 2, z), up, pa, B.FACE_X - B.PAD, -1) for z in B.PANEL_SCREW_Z]
    joints += [("x", (0, B.SPLICE_Y, z), sp, pa, B.FACE_X - B.PAD, -1) for z in B.SPLICE_Z]
    joints += [("x", (0, yc, z), ti, s, rear, -1) for z in (B.TIE_Z - 8, B.TIE_Z + 8)]
    joints += [("x", (0, yc, z), br, s, rear, -1) for z in B.BRACE_SCREW_Z]
    for axis, c, through, insert, at, side in joints:
        out, into = sorted((at, at + side * 3.9)), sorted((at, at - side * 6.0))
        assert (cyl(axis, c, 1.5, *out) ^ through).volume() < 0.1
        assert (cyl(axis, c, 1.9, *into) ^ insert).volume() < 0.1
        assert (cyl(axis, c, 3.0, *out) ^ through).volume() > 40  # 螺絲頭有東西壓
        assert (cyl(axis, c, 3.0, *into) ^ insert).volume() > 60  # 螺帽有肉可以咬
    assert B.SCREWS["M3×16"] == 2 * (4 + 2 + 2) and B.SCREWS["M3×8"] == 4 + 4


def test_duck_never_reaches_the_board():
    """鴨子坐好（上游 home 站姿）時，離立板任何一件都至少 40 mm，而且最高點比面板下緣低。"""
    pts = np.vstack([p.vertices for p in load_duck().parts])
    assert pts[:, 2].max() < B.PANEL_Z[0] - 100
    near = pts[(pts[:, 0] < 60) & (pts[:, 2] > 60)][::3]
    _, dist, _ = trimesh.proximity.closest_point(to_trimesh(union_all(B.assembled())), near)
    assert dist.min() > 40


def _tip(solids, rear_x):
    g = np.array([estimate_grams(s.volume(), s.surface_area()) for s in solids])
    c = (g[:, None] * np.array([to_trimesh(s).center_mass for s in solids])).sum(0) / g.sum()
    return np.degrees(np.arctan2(c[0] - rear_x, c[2]))


def test_brace_keeps_it_from_tipping_back(result):
    dock, board = [p.solid for p in result.parts], B.assembled()
    foot = min(s.bounding_box()[0] for s in board)
    assert _tip(dock + board, P.BACK_REAR_X) < 12  # 沒有後撐腳會很容易往後倒
    assert _tip(dock + board, foot) > _tip(dock, P.BACK_REAR_X)  # 有的話，比原本沒有立板時還不容易倒


def test_tags_are_where_the_map_says():
    """紙四角落在面板的對位溝、面板平面就是標籤面；間距與高度是 README 寫的數字。"""
    assert B.TAGS == {100: -150.0, 101: 150.0} and B.TAG_BLACK == 150.0
    x0, y0, z0, x1, y1, z1 = PARTS["tag_panel_left"].solid.bounding_box()
    h = B.TAG_PAPER / 2
    assert x1 == pytest.approx(B.FACE_X) and y0 > 0 and y1 > 150 + h and z0 < B.TAG_Z - h and z1 > B.TAG_Z + h


@pytest.mark.parametrize("i", B.TAGS)
def test_sheet_is_real_size_and_reads_back(i):
    assert detect_id(tag_bits(i)) == [i]
    pdf = (B.BOARD_DIR / "dock_tags_100_101_A4.pdf").read_bytes().decode("latin-1")
    s = TS.tag_stream(i, B.TAG_BLACK)
    assert s in pdf and TS.ruler_stream(B.TAG_BLACK) in pdf and "/PrintScaling /None" in pdf
    r = np.array([[float(v) for v in ln.split()[:4]] for ln in s.splitlines() if ln.endswith(" re")])
    assert r[:, 0].min() + B.TAG_BLACK == pytest.approx((r[:, 0] + r[:, 2]).max(), abs=1e-3)
    assert r[:, 1].min() + B.TAG_BLACK == pytest.approx((r[:, 1] + r[:, 3]).max(), abs=1e-3)
