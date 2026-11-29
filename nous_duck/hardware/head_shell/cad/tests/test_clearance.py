"""零件之間、零件和元件示意、上游零件、側擺時頭內支架掃過的範圍，都不能互相穿過。"""

import itertools

import pytest
from manifold3d import Manifold, OpType

from head_cad import kinematics as K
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
    """head_roll ±30° 時，頭內的 head_yaw_to_roll 支架（凸包，保守）不能碰到任何新零件或元件。"""
    for k, s in {**solids, **mock_parts}.items():
        assert (s ^ sweep).volume() < TOL, f"側擺時支架會撞到 {k}"


def test_components_clear_upstream_parts(mock_parts):
    for k, m in mock_parts.items():
        for name in ("head_bot_sheet", "head_roll_mount"):
            assert (m ^ load(name)).volume() < TOL, f"{k} 撞到 {name}"
