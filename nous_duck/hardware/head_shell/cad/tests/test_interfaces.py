"""和上游零件的介面：沿用的底板、側擺舵機座要裝得回去。"""

import numpy as np
import pytest

from head_cad import params as P
from head_cad.upstream import load, sheet_holes


def _round_holes(m, z, near, rad=6.0):
    out = []
    for poly in m.slice(z).to_polygons():
        c = np.asarray(poly)
        ctr = c.mean(0)
        r = np.linalg.norm(c - ctr, axis=1)
        if np.linalg.norm(ctr - np.asarray(near)) < rad and r.std() < 0.35:
            out.append(2 * r.mean())
    return out


def test_bottom_bosses_match_sheet_holes():
    """新頭殼底部 8 個螺柱，對準上游底板的 8 個 Ø3.2 孔（和上游頭殼一樣）。"""
    holes = sorted((round(x, 1), round(y, 1)) for x, y, d in sheet_holes() if abs(d - 3.2) < 0.1)
    assert holes == sorted((round(x, 1), round(y, 1)) for x, y in P.BOTTOM_BOSSES)


@pytest.mark.parametrize("xy", P.BOTTOM_BOSSES)
def test_bottom_boss_holes_like_upstream(solids, xy):
    body = solids["head_body"]
    for z, d in ((115.0, P.BOSS_HOLE_BIG_D), (122.0, P.BOSS_HOLE_D)):
        assert any(abs(h - d) < 0.1 for h in _round_holes(body, z, xy)), f"{xy} 在 z={z} 沒有 Ø{d} 孔"
        assert any(abs(h - d) < 0.1 for h in _round_holes(load("head"), z, xy)), "上游頭殼在同位置應該也有同樣的孔"


@pytest.mark.parametrize("xy", P.ROLL_MOUNT_HOLES)
def test_roll_mount_hanger_copied_from_upstream(solids, xy):
    """吊住側擺舵機座的 4 個螺柱，孔徑與高度和上游頭殼一樣（直接複製上游那一塊）。"""
    body, up = solids["head_body"], load("head")
    for z in (161.0, 163.0, 165.5):
        assert sorted(round(h, 1) for h in _round_holes(body, z, xy, 3)) == sorted(round(h, 1) for h in _round_holes(up, z, xy, 3))


def test_sheet_and_roll_mount_fit(solids):
    for name in ("head_bot_sheet", "head_roll_mount"):
        for key, s in solids.items():
            assert (s ^ load(name)).volume() < 0.5, f"{key} 撞到上游 {name}"


def test_sheet_sits_inside_the_lip(solids):
    """底板放在外殼下緣裡面：底板外框在外殼外框裡，且外殼包到底板下緣。"""
    bx = np.array(solids["head_body"].bounding_box())
    sx = np.array(load("head_bot_sheet").bounding_box())
    assert bx[2] == pytest.approx(sx[2], abs=0.05)
    assert bx[1] < sx[1] and bx[4] > sx[4]
