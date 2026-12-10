"""鴨掌的幾何測試。驗證層級：單元測試（幾何），沒有列印、沒有實機。"""

import itertools
import json

import numpy as np
import pytest
import trimesh

from duck_feet_cad import build as B
from duck_feet_cad import feet as F


# --------------------------------------------------------------------------- 上游幾何核對
def _hole_size(mesh: trimesh.Trimesh, x: float, y: float, z: float):
    s = mesh.section(plane_origin=[0, 0, z], plane_normal=[0, 0, 1])
    for e in s.discrete:
        c = e.mean(0)
        if abs(c[0] - x) < 1 and abs(c[1] - y) < 1:
            return float((e.max(0) - e.min(0))[:2].max())
    return None


@pytest.mark.parametrize("xy", F.SCREW_XY)
def test_upstream_screw_holes(xy):
    """上游 foot_side 的螺絲孔：Ø3.5 穿孔、Ø6.5 沉頭（z 35.5 以上）；foot_top 導孔 Ø2（z 8.5～24.5）。"""
    g = F.foot_geom()
    side, top = g.meshes["foot_side"], g.meshes["foot_top"]
    assert _hole_size(side, *xy, 33.0) == pytest.approx(F.SCREW_HOLE_D, abs=0.1)
    assert _hole_size(side, *xy, 38.0) == pytest.approx(F.CBORE_D, abs=0.1)
    assert _hole_size(side, *xy, 35.0) == pytest.approx(F.SCREW_HOLE_D, abs=0.1)
    assert _hole_size(side, *xy, 36.0) == pytest.approx(F.CBORE_D, abs=0.1)
    for z in (9.0, 16.0, 24.0):
        assert _hole_size(top, *xy, z) == pytest.approx(2.0, abs=0.1)
    assert top.contains([[xy[0], xy[1], 8.0]])[0]  # 導孔底是實心
    assert side.bounds[1][2] == pytest.approx(F.FOOT_SIDE_Z1, abs=0.05)
    assert top.bounds[0][2] == pytest.approx(F.FOOT_TOP_Z0, abs=0.05)


def test_upstream_sole():
    g = F.foot_geom()
    assert g.sole_bottom_y == pytest.approx(-38.82, abs=0.05)
    assert g.toe_x == pytest.approx(64.34, abs=0.05)
    assert 2 * g.half_width == pytest.approx(40.7, abs=0.2)


# --------------------------------------------------------------------------- 零件本身
@pytest.mark.parametrize("side", ["left", "right"])
def test_single_watertight_body(webs, side):
    m = webs[side]
    assert len(m.decompose()) == 1
    assert m.genus() == 2  # 兩個螺絲孔
    assert F.to_trimesh(m).is_watertight


@pytest.mark.parametrize("side", ["left", "right"])
def test_does_not_intersect_foot(webs, side):
    """零件和上游腳掌四個零件都不重疊。"""
    for name, t in F.foot_geom().meshes.items():
        inter = (webs[side] ^ F.from_trimesh(t)).volume()
        assert inter < 1.0, f"{name} 重疊 {inter:.2f} mm³"


@pytest.mark.parametrize("side", ["left", "right"])
def test_slides_on_from_screw_side(webs, side):
    """裝得上去：零件從 +z（foot_side 那面）沿螺絲方向橫推，從 60 mm 外一路推到定位都不碰腳掌。"""
    foot = [F.from_trimesh(t) for t in F.foot_geom().meshes.values()]
    for dz in np.arange(0.0, 60.0, 1.5):
        moved = webs[side].translate([0.0, 0.0, float(dz)])
        for f in foot:
            assert (moved ^ f).volume() < 1.0, f"推到離定位 {dz} mm 時卡住"


@pytest.mark.parametrize("side", ["left", "right"])
def test_clearance_to_foot(webs, side):
    """表面離腳掌至少 0.15 mm（凸台在沉頭孔裡，單邊間隙 0.2 mm；其他地方 0.4 mm）。"""
    part = F.to_trimesh(webs[side])
    pts, _ = trimesh.sample.sample_surface_even(part, 20000, seed=1)
    for name, t in F.foot_geom().meshes.items():
        _, d, _ = trimesh.proximity.closest_point(t, pts)
        inside = t.contains(pts)
        assert not inside.any(), name
        assert d.min() > 0.15, f"{name} 最近 {d.min():.3f} mm"


@pytest.mark.parametrize("side", ["left", "right"])
def test_web_above_floor(webs, side):
    """最低點比鞋底高 6 mm：站著時蹼不碰地（模擬：走路碰地 < 4 %）。"""
    g = F.foot_geom()
    lo = webs[side].bounding_box()[1]
    assert lo - g.sole_bottom_y == pytest.approx(F.WEB_LIFT, abs=0.01)


@pytest.mark.parametrize("side,sign", [("left", -1), ("right", 1)])
def test_web_extent(webs, side, sign):
    """蹼伸出腳尖約 38 mm、往外約 14 mm（和模擬的 web 一樣）。"""
    g = F.foot_geom()
    bb = webs[side].bounding_box()
    assert bb[3] - g.toe_x == pytest.approx(38, abs=1)
    out_edge = bb[2] if sign < 0 else bb[5]
    assert abs(out_edge - g.z_center) - g.half_width == pytest.approx(14, abs=1)


def test_left_right_mirror(webs):
    """左右只差蹼往哪邊張：以鞋底中心為鏡面，蹼（腳尖前面）的部分對稱。"""
    g = F.foot_geom()
    cut = F.box(g.toe_x + 4, 300, -100, 100, -200, 200)
    left = F.to_trimesh(webs["left"] ^ cut)
    right = F.to_trimesh(webs["right"] ^ cut)
    mirrored = left.copy()
    mirrored.vertices[:, 2] = 2 * g.z_center - mirrored.vertices[:, 2]
    assert abs(mirrored.volume) == pytest.approx(right.volume, rel=1e-3)
    assert np.allclose(np.sort(mirrored.bounds, axis=0), np.sort(right.bounds, axis=0), atol=0.05)


@pytest.mark.parametrize("side", ["left", "right"])
def test_bosses_in_counterbores(webs, variant, side):
    """凸台中心對準上游螺絲孔，伸進沉頭孔、不碰孔底；螺絲孔穿通。"""
    part = F.to_trimesh(webs[side])
    for x, y in F.SCREW_XY:
        assert part.contains([[x + F.BOSS_D / 2 - 0.3, y, F.BOSS_Z0 + 0.5]])[0]
        assert not part.contains([[x, y, F.BOSS_Z0 + 2]])[0]  # 中間是螺絲孔
        assert not part.contains([[x, y, F.side_z1(variant) - 0.5]])[0]
        assert F.BOSS_Z0 > F.CBORE_Z0
    assert F.BOSS_D < F.CBORE_D


@pytest.mark.parametrize("side", ["left", "right"])
def test_washer_seat_flat(webs, variant, side):
    """螺絲頭（TPU 版加外徑 8 mm 墊圈）壓的那圈都在側板上（側板外面是平的）。"""
    part = F.to_trimesh(webs[side])
    z = F.side_z1(variant) - 0.2
    ang = np.linspace(0, 2 * np.pi, 24, endpoint=False)
    for x, y in F.SCREW_XY:
        for r in (2.2, 3.0, 4.0):
            pts = np.c_[x + r * np.cos(ang), y + r * np.sin(ang), np.full_like(ang, z)]
            assert part.contains(pts).all(), f"螺絲 x={x} 半徑 {r} 有一圈不在側板上"


@pytest.mark.parametrize("name, lo_mm, hi_mm", [("petg", 28.2, 36.2), ("tpu", 29.9, 37.9)])
def test_screw_length(name, lo_mm, hi_mm):
    """螺絲頭（TPU 版含 0.5 mm 墊圈）下到螺尖：咬進導孔至少 8 mm、不超過導孔底。"""
    v = F.VARIANTS[name]
    lo, hi = F.screw_length_range(v)
    assert lo == pytest.approx(lo_mm, abs=0.1)
    assert hi == pytest.approx(hi_mm, abs=0.1)
    assert lo < v.recommended_screw_mm < hi


def test_wall_thickness_strap(webs, variant):
    """側板 2.4 mm（TPU 版 3.6 mm）、蹼 4 mm。"""
    part = F.to_trimesh(webs["left"])
    zb = F.SIDE_Z0
    for x in (-20.0, 0.0, 20.0):
        ray = part.ray.intersects_location([[x, -25.0, 60.0]], [[0, 0, -1]])[0]
        zs = sorted(ray[:, 2], reverse=True)
        assert zs[0] - zs[1] == pytest.approx(variant.strap_wall, abs=0.05)
        assert zs[1] == pytest.approx(zb, abs=0.05)
    y0 = F.foot_geom().sole_bottom_y + F.WEB_LIFT
    ray = part.ray.intersects_location([[85.0, -60.0, F.foot_geom().z_center - 15.0]], [[0, 1, 0]])[0]  # 兩條肋之間
    ys = sorted(ray[:, 1])
    assert ys[0] == pytest.approx(y0, abs=0.05)
    assert ys[1] - ys[0] == pytest.approx(F.WEB_T, abs=0.05)


# --------------------------------------------------------------------------- 列印與輸出檔
@pytest.mark.parametrize("side", ["left", "right"])
def test_print_orientation(webs, side):
    """蹼的底面貼床：床上的平面夠大，放得進 X1C（256³）。"""
    p = F.to_trimesh(F.print_orientation(webs[side]))
    lo, hi = p.bounds
    assert lo[2] == pytest.approx(0, abs=1e-6)
    assert (hi - lo).max() < 256 - 20
    down = p.face_normals[:, 2] < -0.99
    zmax = np.abs(p.vertices[p.faces][:, :, 2]).max(axis=1)
    assert p.area_faces[down & (zmax < 1e-4)].sum() > 1500  # 蹼的底面
    # 側板與罩子的下緣只比床高 BOTTOM_EPS（切片時在第一層）
    assert p.area_faces[down & (zmax < F.BOTTOM_EPS + 1e-4)].sum() > 1500 + 300


@pytest.mark.parametrize("side", ["left", "right"])
def test_stl_matches_code(webs, variant, side):
    stl = trimesh.load(B.STL_DIR / B.stl_name(side, variant))
    code = F.to_trimesh(F.print_orientation(webs[side]))
    assert stl.is_watertight
    assert stl.volume == pytest.approx(code.volume, rel=1e-3)
    assert np.allclose(stl.bounds, code.bounds, atol=0.01)


def test_parts_json_and_hulls_match_code():
    data = json.loads((B.STL_DIR / "parts.json").read_text(encoding="utf-8"))
    fresh = B.build(write=False)
    assert data == fresh
    sim = json.loads((B.STL_DIR / "sim_meshes.json").read_text(encoding="utf-8"))
    fresh_sim = json.loads(json.dumps(B.sim_meshes()))
    # 浮點數在不同平台（CI 的 Linux 和本機 macOS）最後幾位會不同，凸包的頂點組合也可能不同，
    # 所以照幾何比：質量、質心、慣量用容差，凸包與網格比體積和外框。
    assert sim["note"] == fresh_sim["note"]
    for (name, v), s in itertools.product(F.VARIANTS.items(), ("left", "right")):
        d, f = sim["variants"][name]["sides"][s], fresh_sim["variants"][name]["sides"][s]
        assert d["mass_kg"] == f["mass_kg"]
        assert np.allclose(d["com_m"], f["com_m"], atol=2e-6)
        assert np.allclose(d["inertia_com_kgm2"], f["inertia_com_kgm2"], rtol=1e-3, atol=1e-10)
        for hd, hf in zip(d["hulls"], f["hulls"], strict=True):
            a, b = trimesh.convex.convex_hull(np.asarray(hd)), trimesh.convex.convex_hull(np.asarray(hf))
            assert a.volume == pytest.approx(b.volume, rel=1e-3)
            assert np.allclose(a.bounds, b.bounds, atol=2e-6)
        vd = trimesh.Trimesh(d["visual"]["vertices"], d["visual"]["faces"], process=False)
        vf = trimesh.Trimesh(f["visual"]["vertices"], f["visual"]["faces"], process=False)
        assert abs(vd.volume) == pytest.approx(abs(vf.volume), rel=1e-4)
        assert np.allclose(vd.bounds, vf.bounds, atol=2e-6)
        assert len(d["hulls"]) == 3
        lo_y = min(np.asarray(h)[:, 1].min() for h in d["hulls"]) * 1000
        assert lo_y - F.foot_geom().sole_bottom_y == pytest.approx(F.WEB_LIFT, abs=0.01)
        assert 0.01 < d["mass_kg"] < 0.03
        vis = trimesh.Trimesh(d["visual"]["vertices"], d["visual"]["faces"])
        assert abs(vis.volume) * 1e9 == pytest.approx(F.build_web(s, v).volume(), rel=1e-3)


@pytest.mark.parametrize("side", ["left", "right"])
def test_overhangs_only_inside_toe_cap(webs, variant, side):
    """列印方向下的懸空面（離垂直超過 45°、不在床上）只有腳尖罩裡面的頂和螺絲孔附近，總共不超過 8 cm²。

    TPU 版不開支撐：腳尖罩裡面連比 47° 平的懸空都沒有（內頂是 50° 斜屋頂），剩下的只在螺絲孔附近。
    """
    m = webs[side]
    lo = np.asarray(m.bounding_box()[:3])
    p = F.to_trimesh(F.print_orientation(m))
    zmin = p.vertices[p.faces][:, :, 2].min(axis=1)
    sel = (p.face_normals[:, 2] < -np.cos(np.radians(45))) & (zmin > 0.3)
    assert p.area_faces[sel].sum() < 800
    body_x = p.triangles_center[sel][:, 0] + lo[0]  # 列印方向的 x 和腳的 x 只差平移
    near_screw = np.min([np.abs(body_x - x) for x, _ in F.SCREW_XY], axis=0) < F.BOSS_D
    assert np.all((body_x > F.HOOD_X0 - 0.5) | near_screw)
    if variant is F.TPU:
        steep = (p.face_normals[:, 2] < -np.cos(np.radians(47))) & (zmin > 0.3)
        hood_x = p.triangles_center[steep][:, 0] + lo[0]
        assert p.area_faces[steep][hood_x > F.HOOD_X0 - 0.5].sum() < 0.5
        assert p.area_faces[sel].sum() < 150
