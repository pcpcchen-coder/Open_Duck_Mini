"""腿擺動不會因為補強而多撞（上游 MJCF，網格；驗證層級＝幾何）。

上游本身在髖部轉向（hip_yaw）大角度時，roll_to_pitch 支架就會碰到原本的側板，所以比較的是
「新加的料有沒有讓原本不撞的姿勢變成會撞」。
"""

import itertools

import numpy as np
import pytest

from belly_cad import kinematics as K
from belly_cad.upstream import load

GRID = {"hip_yaw": 13, "hip_roll": 5, "hip_pitch": 4, "knee": 3}


def _new_hits(body):
    dk = K.duck()
    up = load("body_middle_bottom")
    extra = body - up
    lo, hi = np.array(extra.bounding_box()).reshape(2, 3)
    hits = []
    try:
        for side, hip in K.HIP.items():
            bodies = dk.subtree(hip)
            joints = [f"{side}_{j}" for j in GRID]
            ranges = [np.degrees(np.linspace(*dk.m.jnt_range[dk.m.joint(j).id], n)) for j, n in zip(joints, GRID.values())]
            for vals in itertools.product(*ranges):
                dk.set_pose(dict(zip(joints, vals)))
                for name, v, f in dk.meshes(bodies):
                    if (v.max(0) < lo - 1).any() or (v.min(0) > hi + 1).any():
                        continue
                    g = K.solid(v, f)
                    if (g ^ extra).volume() > 0.5 and (g ^ up).volume() < 0.5:
                        hits.append((side, name, [round(a, 1) for a in vals]))
    finally:
        dk.set_pose()
    return hits


@pytest.fixture(scope="module")
def hits(body):
    return _new_hits(body)


def test_main_version_no_new_leg_collision(result, hits):
    if result.widen:
        pytest.skip("加寬版另外檢查")
    assert hits == [], hits[:5]


def test_wide3_only_costs_large_hip_yaw(result, hits):
    """加寬 3 mm 版：只有髖部往外轉 ≥ 20° 時會多撞（README §2 寫明）。"""
    if not result.widen:
        pytest.skip("只有加寬版")
    assert hits, "預期加寬版會在大角度轉向時多撞；如果不撞了，README 要改"
    for side, name, vals in hits:
        assert abs(vals[0]) >= 19.9, (side, name, vals)


def test_static_parts_clear(body):
    """站姿下，補強不碰軀幹上其他零件（上游網格）。"""
    dk = K.duck()
    dk.set_pose()
    legs = set().union(*(dk.subtree(h) for h in K.HIP.values()), dk.subtree("neck_pitch_assembly"))
    extra = body - load("body_middle_bottom")
    for name, v, f in dk.meshes(set(range(dk.m.nbody)) - legs):
        if name == "body_middle_bottom":
            continue
        assert (K.solid(v, f) ^ extra).volume() < 0.05, name
