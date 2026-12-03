"""腿與頭的動作不會因為改裝而多撞（上游 MJCF，網格；驗證層級＝幾何）。

比較「上游底殼＋原位胸板」和「新底殼＋往前移 10 mm 的胸板」：新的只能在上游本來就會撞的姿勢撞，
或在 README §2 寫明的極端姿勢（腳往前收到肚子前面）撞。
"""

import itertools

import numpy as np
import pytest

from belly_cad import kinematics as K
from belly_cad import params as P
from belly_cad.upstream import load

LEG_GRID = {"hip_yaw": 13, "hip_roll": 5, "hip_pitch": 5, "knee": 5}
HEAD_GRID = {"neck_pitch": 7, "head_pitch": 7, "head_yaw": 7}


def _new_hits(body, bodies_of, grids):
    dk = K.duck()
    old = load("body_middle_bottom") + load("body_front")
    new = body + load("body_front").translate([P.FRONT_EXTEND_MM, 0, 0])
    extra = new - old
    lo, hi = np.array(extra.bounding_box()).reshape(2, 3)
    hits = []
    try:
        for tag, (root, joints) in bodies_of.items():
            bodies = dk.subtree(root)
            ranges = [np.degrees(np.linspace(*dk.m.jnt_range[dk.m.joint(j).id], n)) for j, n in zip(joints, grids)]
            for vals in itertools.product(*ranges):
                dk.set_pose(dict(zip(joints, vals)))
                for name, v, f in dk.meshes(bodies):
                    if (v.max(0) < lo - 1).any() or (v.min(0) > hi + 1).any():
                        continue
                    g = K.solid(v, f)
                    if (g ^ new).volume() > 0.5 and (g ^ old).volume() < 0.5:
                        hits.append((tag, name, dict(zip([j.split("_", 1)[-1] if tag != "head" else j for j in joints], [round(a, 1) for a in vals]))))
    finally:
        dk.set_pose()
    return hits


@pytest.fixture(scope="module")
def leg_hits(body):
    legs = {s: (h, [f"{s}_{j}" for j in LEG_GRID]) for s, h in K.HIP.items()}
    return _new_hits(body, legs, list(LEG_GRID.values()))


def test_legs_only_extreme_folded_poses(leg_hits):
    """多撞的只有：髖部轉向 ≥ 15° 且膝蓋彎 ≥ 45°（腳往前收到肚子／胸板前面）。一般走路的角度不會撞。"""
    for side, name, q in leg_hits:
        assert abs(q["hip_yaw"]) >= 14.9 and abs(q["knee"]) >= 44.9, (side, name, q)


def test_head_no_new_collision(body):
    hits = _new_hits(body, {"head": ("neck_pitch_assembly", list(HEAD_GRID))}, list(HEAD_GRID.values()))
    assert hits == [], hits[:5]


def test_static_parts_clear(body):
    """站姿下，新底殼不碰軀幹上其他零件（上游網格；胸板另外檢查，因為它往前移了）。"""
    dk = K.duck()
    dk.set_pose()
    legs = set().union(*(dk.subtree(h) for h in K.HIP.values()), dk.subtree("neck_pitch_assembly"))
    extra = body - load("body_middle_bottom")
    for name, v, f in dk.meshes(set(range(dk.m.nbody)) - legs):
        if name in ("body_middle_bottom", "body_front"):
            continue
        assert (K.solid(v, f) ^ extra).volume() < 0.05, name
