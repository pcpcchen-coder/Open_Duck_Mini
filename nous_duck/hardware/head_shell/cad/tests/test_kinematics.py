"""用上游 MJCF 檢查：座標換算、線束餘長、休息姿勢與點頭範圍不撞機身。"""

import json

import numpy as np
import pytest
import trimesh
from manifold3d import Manifold, OpType

from head_cad import kinematics as K
from head_cad import mocks
from head_cad import params as P
from head_cad.build import OUT_DIR
from head_cad.upstream import default_repo_root, load


@pytest.fixture(scope="module")
def dk():
    return K.duck()


def test_print_frame_matches_mujoco(dk):
    """print/head.stl 用我們的換算放到世界座標，要和 MuJoCo 自己算的 head 網格完全重合。"""
    dk.set_pose()
    w = dk.head_to_world(trimesh.load(default_repo_root() / "print" / "head.stl").vertices)
    gi = next(g for g in dk.mesh_geoms(("head_assembly",)) if dk.m.mesh(dk.m.geom_dataid[g]).name == "head")
    v, _ = dk.geom_world(gi)
    assert np.allclose(w.min(0), v.min(0), atol=0.05) and np.allclose(w.max(0), v.max(0), atol=0.05)


def test_rest_pose_drops_head_forward(dk):
    """休息姿勢（脖子 −68°、頭 −36°）在 MuJoCo 裡是頭往前下垂，和 A 線看到的方向一致。"""
    dk.set_pose()
    a = dk.head_to_world(np.array([[20.0, 0, 140]]))[0]
    dk.set_pose(P.REST_POSE_DEG)
    b = dk.head_to_world(np.array([[20.0, 0, 140]]))[0]
    dk.set_pose()
    assert b[0] - a[0] > 50 and a[2] - b[2] > 50


def test_harness_slack_recorded():
    s = K.harness_slack()
    assert s["poses"] >= 80
    assert s["slack_mm"] >= P.HARNESS_EXTRA
    rec = json.loads((OUT_DIR / "parts.json").read_text(encoding="utf-8"))["harness"]
    assert rec["worst_pose"] == s["worst_pose"] and abs(rec["slack_mm"] - s["slack_mm"]) <= 0.5


def _overlap_with_body(dk, head_parts, pose):
    skip = dk.body_and_descendants("head_assembly") | {dk.m.body("neck_yaw_assembly").id}
    dk.set_pose(pose)
    total = 0.0
    for gi in range(dk.m.ngeom):
        if dk.m.geom_type[gi] != dk.mj.mjtGeom.mjGEOM_MESH or dk.m.geom_bodyid[gi] in skip:
            continue
        v, _ = dk.geom_world(gi)
        total += (Manifold.hull_points(dk.world_to_head(v).tolist()) ^ head_parts).volume()
    dk.set_pose()
    return total


@pytest.fixture(scope="module")
def new_head(solids):
    return Manifold.batch_boolean(list(solids.values()) + [mocks.mic()], OpType.Add)


@pytest.mark.parametrize("pose", [P.REST_POSE_DEG, {"neck_pitch": -66.2, "head_pitch": -33.0}])
def test_rest_pose_clear_of_body(dk, new_head, pose):
    """休息姿勢頭殼不碰機身（機身網格取凸包，保守）：休息時靠的是頸部機構，不是外殼亂碰。"""
    assert _overlap_with_body(dk, new_head, pose) < 0.5


@pytest.mark.parametrize("roll", [-30.0, -15.0, 15.0, 30.0])
def test_rest_pose_with_roll_not_worse_than_upstream(dk, new_head, roll):
    """休息姿勢再加側擺：原版頭殼在 ±30° 也會碰到機身前緣（凸包），新頭殼只要求原版不碰時也不碰。"""
    pose = dict(P.REST_POSE_DEG, head_roll=roll)
    if _overlap_with_body(dk, load("head"), pose) < 0.5:
        assert _overlap_with_body(dk, new_head, pose) < 0.5


@pytest.mark.parametrize("neck", [-20.0, 0.0, 65.0])
@pytest.mark.parametrize("head", [-45.0, 0.0, 45.0])
def test_not_worse_than_upstream_head(dk, new_head, neck, head):
    """點頭範圍內：原版頭殼不撞的姿勢，新頭殼也不能撞。"""
    pose = {"neck_pitch": neck, "head_pitch": head}
    if _overlap_with_body(dk, load("head"), pose) < 0.5:
        assert _overlap_with_body(dk, new_head, pose) < 0.5
