"""加強版鎖架。幾何層級：沒有列印、沒有實機。"""

import json

import pytest
import trimesh

from dome_shell_cad import params as P
from dome_shell_cad import projector as J
from dome_shell_cad import strong_rails as T
from dome_shell_cad.deps import BP, BX, box, cyl


@pytest.fixture(scope="module")
def r():
    return json.loads(json.dumps(T.run(), ensure_ascii=False))


def test_no_overlap_and_everything_goes_in(r):
    assert r["overlaps_mm3"] == {} and r["drop_in_hits"] == [] and r["shell_slide_in_hits"] == []
    assert set(r["body_points_inside"].values()) == {0}


def test_checks_can_fail(monkeypatch):
    """抬得不夠高就掛不進去；鉤子往下 1 mm 就會壓進骨盆架：檢查要抓得到。"""
    monkeypatch.setattr(T, "LIFT", 5.0)
    assert T.drop_in()
    low = T.rail_left().translate([0, 0, -1])
    assert sum((low ^ m).volume() for m in T.obstacles()["hip_bracket"]) > 100


def test_body_check_can_fail():
    """機身側牆的下緣在 z 218：放一塊料進去要抓得到。"""
    assert T.body_hits(box(-40, 4, 50, 58, 216, 224)) > 0


def test_carried_by_bracket_and_saddle(r):
    b = r["bearing_area_mm2"]
    assert b["strong_on_hip_bracket"] > 5 * b["old_on_hip_bracket"]
    assert b["strong_on_saddle_legless"] > 100


def test_lip_catches_when_pulled_out():
    """往外拉 1 mm，內側的鉤子就頂到骨盆架。"""
    out = T.rail_left().translate([0, 1.0, 0]) ^ box(*T.LIP_X, 50, 72, T.LIP_Z0, T.BRACKET_TOP_Z)
    assert sum((out ^ m).volume() for m in T.obstacles()["hip_bracket"]) > 50


@pytest.mark.parametrize("strong, old", [(T.rail_left, BX.rail_left), (T.rail_left_projector, J.rail)])
def test_only_adds_to_the_old_rail(strong, old):
    """原本的螺絲孔都在：只加東西，不拿掉（投影機版前緣收 1.1 mm 例外），孔沒有被填掉。"""
    lost = old().trim_by_plane([-1, 0, 0], -T.PROJECTOR_X1) - strong()
    assert lost.volume() < 0.5
    m = strong()
    for x in BP.FOOT_X:
        assert (cyl("z", (x, BP.FOOT_Y, 0), 1.5, 130, 142) ^ m).volume() < 0.01
    seats = [(x, z, BP.ARM_END_Y) for x in BP.FOOT_X for z in BP.ARM_SCREW_Z] if old is BX.rail_left else [(x, z, ye) for x, z, _, ye in J.seats()]
    for x, z, ye in seats:
        assert (cyl("y", (x, 0, z), 1.5, ye - BP.INSERT_DEPTH + 0.1, ye + 5) ^ m).volume() < 0.01


@pytest.mark.parametrize("rail", [T.rail_left, T.rail_left_projector])
def test_driver_reaches_the_tongue_screws(rail):
    """螺絲頭與起子（Ø6.4）從正上方到得了兩個舌片，沒有被鉤子擋住。"""
    for x in BP.FOOT_X:
        assert (cyl("z", (x, BP.FOOT_Y, 0), 3.2, BP.HIP_FOOT_TOP_Z + BP.TONGUE_T + 0.1, 260) ^ rail()).volume() < 0.01


def test_cross_bar_screws_line_up():
    """M3 沉頭 × 8：橫桿是通孔、鎖架耳朵的螺母孔對得上、孔外圈有料。"""
    x1 = T.FRONT_EAR_X[1]
    for y in T.BAR_SCREW_Y:
        head = T.BAR_END_X[1]
        assert (cyl("x", (0, y, T.BAR_SCREW_Z), 1.5, head - 8, head + 1) ^ (T.rail_left() + T.cross_bar())).volume() < 0.01
        ring = cyl("x", (0, y, T.BAR_SCREW_Z), 4.5, x1 - 5.9, x1 - 0.1) - cyl("x", (0, y, T.BAR_SCREW_Z), 2.1, 0, 200)
        assert (ring ^ T.rail_left()).volume() > 0.95 * ring.volume()
    assert T.cross_bar().bounding_box()[3] < P.SIDE_X1 - 2


def test_files_match_code(r):
    assert {f.stem for f in (T.OUT / "stl").glob("*.stl")} == {p.key for p in T.print_parts()}
    for p in T.print_parts():
        m = p.printable()
        b = m.bounding_box()
        assert m.status().name == "NoError" and len(m.decompose()) == 1, p.key
        stl = trimesh.load(T.OUT / "stl" / f"{p.key}.stl")
        assert stl.is_watertight and stl.volume == pytest.approx(m.volume(), rel=1e-3)
        assert stl.extents == pytest.approx([b[i + 3] - b[i] for i in range(3)], abs=0.05)
        assert max(stl.extents) < P.BED
    assert json.loads((T.OUT / "envelope.json").read_text(encoding="utf-8")) == r
