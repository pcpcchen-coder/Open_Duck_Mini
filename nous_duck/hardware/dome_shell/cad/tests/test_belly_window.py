"""開燈窗的圓肚（選配）。幾何層級：沒有列印、沒有實機；燈的外形是假設。"""

import json

import pytest
import trimesh

from dome_shell_cad import belly_window as W
from dome_shell_cad import params as P
from dome_shell_cad import parts as PT
from dome_shell_cad import shape as S
from dome_shell_cad.deps import Manifold, cyl


def test_single_piece_inside_the_original_outline():
    """外形沒有超出原本的圓肚，所以頭、履帶、充電座的檢查結果照樣適用。"""
    m = W.belly()
    assert m.status().name == "NoError" and len(m.decompose()) == 1
    assert (m - S.belly_solid()).volume() < 0.01


def test_window_is_open_with_solid_wall_around_it():
    m = W.belly()
    assert (W.window() ^ m).volume() < 0.01
    wall = S.belly_solid() - S.belly_solid(P.WALL)
    ring = (W.window(2.0) - W.window()) ^ wall
    assert ring.volume() > 50
    assert (ring ^ m).volume() > 0.99 * ring.volume()


def test_ring_check_can_fail():
    """最內側的斜孔沒拿掉，窗邊就會缺一塊：檢查要抓得到。"""
    m = PT.belly() - W.window()
    ring = (W.window(2.0) - W.window()) ^ (S.belly_solid() - S.belly_solid(P.WALL))
    assert (ring ^ m).volume() < 0.99 * ring.volume()


def test_screws_unchanged():
    """螺絲孔、深孔和螺絲頭底下的料都和原本的圓肚一樣。"""
    a, b = PT.belly(), W.belly()
    for y, z in P.BELLY_SCREW:
        for s in (1, -1):
            zone = cyl("x", (0, s * y, z), P.BELLY_TUBE_D / 2 + 1, P.SIDE_X1 - 1, 200)
            assert ((a ^ zone) - (b ^ zone)).volume() + ((b ^ zone) - (a ^ zone)).volume() < 0.01


def test_lamp_fits_and_belly_pulls_off():
    r = W.run()
    assert r["lamp_overlap_mm3"] == 0 and r["pull_off_hits_mm"] == []
    assert r["lamp_gap_mm"]["led"] >= 10 and r["lamp_gap_mm"]["board"] >= 10
    hull = Manifold.batch_hull([W.lamp()["led"], W.lamp()["led"].translate([60, 0, 0])])
    assert (hull ^ W.belly()).volume() < 0.01  # 正前方的光沒有被擋


def test_files_match_code():
    stl = trimesh.load(W.OUT / "stl" / "belly_window.stl")
    m = W.print_part().printable()
    b = m.bounding_box()
    assert stl.is_watertight and stl.volume == pytest.approx(m.volume(), rel=1e-3)
    assert stl.extents == pytest.approx([b[i + 3] - b[i] for i in range(3)], abs=0.05)
    assert stl.bounds[0][2] == pytest.approx(0, abs=0.01)
    assert json.loads((W.OUT / "envelope.json").read_text(encoding="utf-8")) == W.run()
