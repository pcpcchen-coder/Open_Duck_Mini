"""眼睛狀態環、鏡頭視野不被外殼擋住。"""

import math

import numpy as np
import pytest
from manifold3d import Manifold, OpType

from head_cad import mocks
from head_cad import params as P
from head_cad.geom import to_trimesh
from head_cad.parts import eye_centers, lens_centers

PX = 0.135  # mm／px（有效區 Ø32.4 / 240 px）
RING_PX = 7


@pytest.fixture(scope="module")
def blockers(solids):
    allm = list(solids.values()) + [mocks.mic()]
    return to_trimesh(Manifold.batch_boolean(allm, OpType.Add))


def _first_hits(mesh, origins, dirs):
    locs, idx, _ = mesh.ray.intersects_location(origins, dirs, multiple_hits=False)
    return idx


def test_eye_hole_bigger_than_active_area():
    assert P.EYE_HOLE_D >= P.EYE_ACTIVE_D + 1.0


@pytest.mark.parametrize("view_deg", [0.0, 15.0, P.EYE_VIEW_DEG])
def test_status_ring_fully_visible(blockers, view_deg):
    """狀態環（有效區最外圈 7 px）每一點，從正前方與斜看都沒有被擋。"""
    r_out = P.EYE_ACTIVE_D / 2
    r_in = r_out - RING_PX * PX
    origins, dirs = [], []
    for y0, z0 in eye_centers():
        for k in range(72):
            a = 2 * math.pi * k / 72
            for r in (r_in, (r_in + r_out) / 2, r_out):
                o = np.array([P.FRONT_X + 0.01, y0 + r * math.cos(a), z0 + r * math.sin(a)])
                # 斜看：視線往外偏向這一點所在的方向（最容易被孔壁擋）
                d = np.array([math.cos(math.radians(view_deg)), math.sin(math.radians(view_deg)) * math.cos(a), math.sin(math.radians(view_deg)) * math.sin(a)])
                origins.append(o)
                dirs.append(d)
    hit = _first_hits(blockers, np.array(origins), np.array(dirs))
    assert len(hit) == 0, f"{len(hit)} 條視線被擋（斜看 {view_deg}°）"


def test_camera_fov_is_clear(blockers):
    """兩個鏡頭（前緣保守地放在前面板外面）水平 ±(65/2+5)°、垂直 ±(39.4/2+5)° 內沒有東西。"""
    h = math.radians(P.CAM_HFOV / 2 + P.FOV_MARGIN)
    v = math.radians(P.CAM_VFOV / 2 + P.FOV_MARGIN)
    origins, dirs = [], []
    for y0, z0 in lens_centers():
        for ah in np.linspace(-h, h, 25):
            for av in np.linspace(-v, v, 15):
                d = np.array([1.0, math.tan(ah), math.tan(av)])
                origins.append([P.FRONT_X + P.PANEL_T + 0.01, y0, z0])
                dirs.append(d / np.linalg.norm(d))
    hit = _first_hits(blockers, np.array(origins), np.array(dirs))
    assert len(hit) == 0


def test_mic_behind_lenses():
    assert P.MIC_X + P.MIC_D / 2 < P.FRONT_X
