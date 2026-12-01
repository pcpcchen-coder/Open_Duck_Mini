"""零件之間、零件和元件示意、上游零件、側擺時頭內支架掃過的範圍，都不能互相穿過。"""

import itertools

import pytest
from manifold3d import Manifold, OpType

import numpy as np

from head_cad import kinematics as K
from head_cad import params as P
from head_cad.geom import box
from head_cad import mocks
from head_cad.upstream import load

TOL = 0.5  # mm³：布林運算的數值誤差


@pytest.fixture(scope="module")
def sweep():
    hulls = [Manifold.hull_points(v.tolist()) for v in K.roll_sweep_hulls(5.0)]
    return Manifold.batch_boolean(hulls, OpType.Add)


@pytest.fixture(scope="module")
def mock_parts():
    return mocks.all_mocks()


def test_printed_parts_do_not_overlap(solids):
    for a, b in itertools.combinations(solids, 2):
        assert (solids[a] ^ solids[b]).volume() < TOL, f"{a} 和 {b} 重疊"


def test_parts_leave_room_for_components(solids, mock_parts):
    for a, sa in solids.items():
        for b, mb in mock_parts.items():
            assert (sa ^ mb).volume() < TOL, f"{a} 擋到元件 {b}"


def test_components_do_not_overlap(mock_parts):
    for a, b in itertools.combinations(mock_parts, 2):
        assert (mock_parts[a] ^ mock_parts[b]).volume() < TOL, f"{a} 和 {b} 重疊"


def test_roll_sweep_is_clear(solids, mock_parts, sweep):
    """head_roll ±30° 時，頭內的 head_yaw_to_roll 支架（凸包，保守）不能碰到任何新零件或元件。
    軸承座本來就套在支架後端的軸上（凸包一定會重疊），所以扣掉，另外用實際網格檢查（下一個測試）。"""
    for k, s in {**solids, **mock_parts}.items():
        if k == "head_body":
            s = s - _seat_zone()
        assert (s ^ sweep).volume() < TOL, f"側擺時支架會撞到 {k}"


def _seat_zone():
    cx0, cx1, cy0, cy1 = P.ROLL_SEAT_COL
    return box(cx0 - 0.6, cx1 + 0.6, cy0 - 0.6, cy1 + 0.6, P.ROLL_SEAT_COPY[4] - 1, P.ROOF_IN + 1)


def test_roll_bracket_mesh_clears_bearing_seat(solids):
    """側擺 ±30°（每 5°），支架的實際網格不碰軸承座（和上游頭殼一樣）。"""
    from manifold3d import Mesh

    dk = K.duck()
    seat = solids["head_body"] ^ _seat_zone()
    lo, hi = P.JOINT_RANGES_DEG["head_roll"]
    try:
        for deg in np.arange(lo, hi + 1e-9, 5.0):
            dk.set_pose({"head_roll": float(deg)})
            for gi in dk.mesh_geoms(("neck_yaw_assembly",)):
                v, f = dk.geom_world(gi)
                m = Manifold(Mesh(vert_properties=np.asarray(dk.world_to_head(v), np.float32), tri_verts=np.asarray(f, np.uint32)))
                assert (m ^ seat).volume() < TOL, f"側擺 {deg}° 支架碰到軸承座"
    finally:
        dk.set_pose()


def test_components_clear_upstream_parts(mock_parts):
    for k, m in mock_parts.items():
        for name in ("head_bot_sheet", "head_roll_mount"):
            assert (m ^ load(name)).volume() < TOL, f"{k} 撞到 {name}"
