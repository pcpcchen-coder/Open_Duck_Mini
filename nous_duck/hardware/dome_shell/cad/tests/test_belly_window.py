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


def test_nothing_overlaps_and_slides_in():
    r = W.run()
    assert r["overlap_mm3"] == 0 and r["slide_in_hits"] == []
    g = r["hot_gap_mm"]
    assert min(v for k, v in g.items() if not k.startswith("plug")) >= 10  # 發熱的東西離 PLA
    assert g["plug_to_belly"] >= 6
    hull = Manifold.batch_hull([W.lamp()["led"], W.lamp()["led"].translate([60, 0, 0])])
    assert (hull ^ W.belly()).volume() < 0.01  # 正前方的光沒有被擋


def test_overlap_check_can_fail(monkeypatch):
    """柱子往中間移到散熱片旁，檢查要抓得到。"""
    monkeypatch.setattr(W, "POST_Y", 8.0)
    monkeypatch.setattr(W, "POST_Z0", 95.0)
    monkeypatch.setattr(W, "POST_D", 14.0)
    assert sum((x ^ W.posts()).volume() for x in W.lamp().values()) > 1


def test_seat_screws_line_up():
    """M3 沉頭 × 8 從後面鎖：平板是通孔、柱子的螺母孔對得上、孔外圈與孔底有料。"""
    belly, seat = W.belly(), W.seat()
    x0 = W.SEAT_X1 - W.SEAT_T
    for s in (1, -1):
        y, z = s * W.POST_Y, W.POST_SCREW_Z
        assert (cyl("x", (0, y, z), 1.5, x0 - 1, x0 + 8) ^ (belly + seat)).volume() < 0.01
        ring = cyl("x", (0, y, z), 4.5, W.SEAT_X1 + 0.1, W.SEAT_X1 + 6) - cyl("x", (0, y, z), 2.1, 0, 200)
        assert (ring ^ belly).volume() > 0.95 * ring.volume()
        floor = cyl("x", (0, y, z), 2.0, W.SEAT_X1 + 6.2, W.SEAT_X1 + W.POST_D - 0.1)
        assert (floor ^ belly).volume() > 0.99 * floor.volume()


def test_lamp_holes_are_adjustable():
    """燈的螺絲孔左右各可調，孔位估錯幾 mm 還鎖得上。"""
    for z in W.HOLE_Z:
        for d in (-W.SLOT_Y_ADJ, 0, W.SLOT_Y_ADJ):
            pin = cyl("x", (0, W.HOLE_Y + d, z), 1.5, W.SEAT_X1 - W.SEAT_T - 1, W.SEAT_X1 + 1)
            assert (pin ^ W.seat()).volume() < 0.01


def test_files_match_code():
    assert {f.stem for f in (W.OUT / "stl").glob("*.stl")} == {p.key for p in W.print_parts()}
    for p in W.print_parts():
        stl = trimesh.load(W.OUT / "stl" / f"{p.key}.stl")
        m = p.printable()
        b = m.bounding_box()
        assert len(m.decompose()) == 1
        assert stl.is_watertight and stl.volume == pytest.approx(m.volume(), rel=1e-3)
        assert stl.extents == pytest.approx([b[i + 3] - b[i] for i in range(3)], abs=0.05)
        assert stl.bounds[0][2] == pytest.approx(0, abs=0.01)
    assert json.loads((W.OUT / "envelope.json").read_text(encoding="utf-8")) == W.run()
