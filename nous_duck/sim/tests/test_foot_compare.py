"""腳掌加大（鴨掌）模擬的測試。驗證層級：模擬。"""

import mujoco
import numpy as np
import pytest

pytest.importorskip("onnxruntime")

from walk_sim import foot_compare as fc
from walk_sim.measure import run_segment
from walk_sim.model import ModelOptions, build_model
from walk_sim.sim import SimOptions, WalkSim


def test_upstream_sole_shape():
    """上游鞋底：外形約 102 × 41 mm，四周是斜邊，真正平的底面只有約 89 × 21 mm。"""
    s = fc.sole()
    x0, x1 = s.x_range
    assert x1 - x0 == pytest.approx(102, abs=1.5)
    assert 2 * s.half_width == pytest.approx(41, abs=1.5)
    cx = s.contact_xv[:, 0]
    assert cx.max() - cx.min() == pytest.approx(89, abs=2)
    assert 2 * np.abs(s.contact_xv[:, 1]).max() == pytest.approx(21, abs=2)
    assert x1 > 0 > x0  # 腳尖在 +x


def test_plate_shapes():
    s = fc.sole()
    x0, x1 = s.x_range
    web = fc.plate_outline("web")
    assert web[:, 0].max() - x1 == pytest.approx(38, abs=0.5)  # 伸出腳尖 38 mm
    assert web[:, 1].max() - s.half_width == pytest.approx(14, abs=0.5)  # 往外 14 mm
    assert -web[:, 1].min() - s.half_width == pytest.approx(2, abs=0.5)  # 往內只多 2 mm
    big = fc.plate_outline("big")
    assert big[:, 0].max() - big[:, 0].min() == pytest.approx(1.3 * (x1 - x0), rel=0.01)
    for shape in ("web", "flat", "big"):
        assert 0 < fc.plate_mass_g(shape) < 20


def test_orig_is_baseline_model():
    a = build_model(ModelOptions())
    b = build_model(fc.foot_options(fc.FEET[0]))
    assert a.ngeom == b.ngeom
    assert np.allclose(a.body_mass, b.body_mass)


@pytest.mark.parametrize("foot", [f for f in fc.FEET if f.shape not in (None, *fc.PART_SHAPES)], ids=lambda f: f.name)
def test_plate_added_on_both_feet(foot):
    base = build_model(ModelOptions())
    m = build_model(fc.foot_options(foot))
    add = fc.plate_mass_g(foot.shape) / 1000.0
    for side, body in fc.FOOT_BODIES.items():
        g = m.geom(f"{side}_foot_plate")
        assert m.geom_contype[g.id] == 1
        assert m.geom_bodyid[g.id] == m.body(body).id
        assert m.body_mass[m.body(body).id] == pytest.approx(base.body_mass[base.body(body).id] + add, abs=1e-6)


def test_plate_bottom_on_sole_plane():
    """站穩後，貼地的擴充板底面和原鞋底一樣高；抬高 6 mm 的不碰地。"""
    for foot, touches in ((fc.FEET[1], True), (fc.FEETS["web_up6"], False)):
        sim = WalkSim(SimOptions(model=fc.foot_options(foot)))
        run_segment(sim, [0, 0, 0], 2.0)
        scan = fc.ContactScan(sim.m)
        for _ in range(50):
            sim.step()
            scan.update(sim.d)
        assert (scan.plate_touch > 0) == touches, foot.name


def test_left_right_mirror():
    m = build_model(fc.foot_options(fc.FEET[1]))
    sim = WalkSim(SimOptions(model=fc.foot_options(fc.FEET[1])), model=m)
    d = sim.d
    pl = d.geom_xpos[m.geom("left_foot_plate").id]
    pr = d.geom_xpos[m.geom("right_foot_plate").id]
    sl = d.geom_xpos[m.geom("left_foot_bottom_tpu").id]
    sr = d.geom_xpos[m.geom("right_foot_bottom_tpu").id]
    # 蹼在腳尖前面、往外張：左腳往 +y、右腳往 −y。
    assert pl[0] > sl[0] + 0.02 and pr[0] > sr[0] + 0.02
    assert pl[1] > sl[1] and pr[1] < sr[1]


@pytest.mark.slow
def test_quick_run_structure():
    out = fc.run_all(quick=True, workers=2)
    assert out["simulated"] is True
    names = {(r["foot"], r["profile"]) for r in out["results"]}
    assert names == {("orig", "new_nominal"), ("web", "new_nominal")}
    for r in out["results"]:
        assert not r["stand"]["fallen"]
        assert len(r["push_standing"]) == 4


@pytest.mark.parametrize("shape", list(fc.PART_SHAPES))
def test_part_from_cad(shape):
    """實際的鴨掌零件（hardware/duck_feet 的輸出）：質量合進腳、碰撞凸包最低點比鞋底高 6 mm。"""
    base = build_model(ModelOptions())
    m = build_model(fc.foot_options(fc.FEETS[shape]))
    for side, body in fc.FOOT_BODIES.items():
        d = fc.part_data(fc.PART_SHAPES[shape])[side]
        assert 0.01 < d["mass_kg"] < 0.03
        assert m.body_mass[m.body(body).id] == pytest.approx(base.body_mass[base.body(body).id] + d["mass_kg"], abs=1e-6)
        lo = min(np.asarray(h)[:, 1].min() for h in d["hulls"]) * 1000
        assert lo - fc.sole().bottom_y == pytest.approx(6.0, abs=0.05)
        assert m.geom(f"{side}_foot_part_visual").contype == 0


@pytest.mark.parametrize("shape", list(fc.PART_SHAPES))
def test_part_clear_of_leg_while_walking(shape):
    """走路、轉彎、側移時，小腿（踝舵機、連桿）離鴨掌零件的碰撞凸包至少 5 mm。"""
    opts = fc.foot_options(fc.FEETS[shape])
    m = build_model(opts)
    worst = 1.0
    for side, root in (("left", "left_roll_to_pitch_assembly"), ("right", "right_roll_to_pitch_assembly")):
        foot = m.body(fc.FOOT_BODIES[side]).id
        rid = m.body(root).id

        def in_leg(b):
            while b not in (0, rid):
                b = m.body_parentid[b]
            return b == rid

        leg = [g for g in range(m.ngeom) if in_leg(m.geom_bodyid[g]) and m.geom_bodyid[g] != foot and m.geom_type[g] == mujoco.mjtGeom.mjGEOM_MESH]
        part = [g for g in range(m.ngeom) if m.geom_bodyid[g] == foot and m.geom(g).name.startswith(f"{side}_foot_plate")]
        assert len(part) == 3 and leg
        for cmd in ([0.15, 0, 0], [-0.15, 0, 0], [0, 0, 1.0], [0, 0.2, 0]):
            sim = WalkSim(SimOptions(model=opts), model=m)
            run_segment(sim, [0, 0, 0], 1.0)
            for _ in range(150):
                sim.step(cmd)
                for a in part:
                    for b in leg:
                        worst = min(worst, mujoco.mj_geomDistance(m, sim.d, a, b, 0.05, None))
    assert worst > 0.005, f"最近 {worst * 1000:.1f} mm"
