"""左側投影機艙（選配）。幾何層級：沒有列印、沒有實機；投影機尺寸是賣場標示。"""

import json

import pytest
import trimesh

from dome_shell_cad import params as P
from dome_shell_cad import projector as J
from dome_shell_cad.deps import BC, BP, cyl


@pytest.fixture(scope="module")
def pj():
    return json.loads(json.dumps(J.run(), ensure_ascii=False))


def test_everything_fits_and_light_is_clear(pj):
    assert pj["overlaps_mm3"] == {}
    assert pj["light_blocked_mm3"] == {}


def test_overlap_check_can_fail(monkeypatch):
    """投影機厚 3 mm 就塞不下：檢查要抓得到。"""
    monkeypatch.setattr(J, "PJ_T", J.PJ_T + 3)
    assert any("projector_pod" in k for k in J.fit())


def test_single_pieces():
    for p in J.print_parts():
        assert p.solid.status().name == "NoError" and len(p.solid.decompose()) == 1, p.key


def test_pod_is_carried_by_the_rail():
    """三顆艙螺絲：艙是通孔、螺絲頭底下有料、鎖架的螺母孔外圈有料，艙坐在螺母柱上。"""
    pod, rail = J.pod(), J.rail()
    for t in J.TUBES:
        x, z = J.at(*t)
        pin = cyl("y", (x, 0, z), 1.5, J.BOSS_Y - BP.INSERT_DEPTH + 0.1, 200)
        assert (pin ^ pod).volume() < 0.01 and (pin ^ rail).volume() < 0.01
        seat = cyl("y", (x, 0, z), 3.3, J.BOSS_Y + 0.2, J.BOSS_Y + J.TUBE_SEAT_T - 0.2) - cyl("y", (x, 0, z), 1.8, 0, 200)
        assert (seat ^ pod).volume() > 0.95 * seat.volume()
        ring = cyl("y", (x, 0, z), 4.5, J.BOSS_Y - 5.5, J.BOSS_Y - 0.1) - cyl("y", (x, 0, z), 2.1, 0, 200)
        assert (ring ^ rail).volume() > 0.95 * ring.volume()


def test_shell_screws_line_up():
    for x, z, ys, ye in J.seats():
        pin = cyl("y", (x, 0, z), 1.5, ye - BP.INSERT_DEPTH + 0.1, 150)
        assert (pin ^ J.side_shell()).volume() < 0.01 and (pin ^ J.rail()).volume() < 0.01
        seat = cyl("y", (x, 0, z), 5.0, ye + 0.1, ye + 1.4) - cyl("y", (x, 0, z), 1.8, 0, 200)
        assert (seat ^ J.side_shell()).volume() > 0.95 * seat.volume(), (x, z)
        ring = cyl("y", (x, 0, z), 4.5, ye - 5.5, ye - 0.1) - cyl("y", (x, 0, z), 2.1, 0, 200)
        assert (ring ^ J.rail()).volume() > 0.95 * ring.volume(), (x, z)


def test_same_hip_screws_as_original_rail():
    """舌片和原本的鎖架一樣，骨盆架腳的螺絲與起子都過得去。"""
    top = BP.HIP_FOOT_TOP_Z
    for x in BP.FOOT_X:
        assert (cyl("z", (x, BP.FOOT_Y, 0), 1.5, top - 1, top + 60) ^ J.rail()).volume() < 0.01
        assert (cyl("z", (x, BP.FOOT_Y, 0), 3.0, top + BP.TONGUE_T + 0.1, top + 100) ^ J.rail()).volume() < 0.01
        ring = cyl("z", (x, BP.FOOT_Y, 0), 3.0, top + 0.2, top + BP.TONGUE_T - 0.2) - cyl("z", (x, BP.FOOT_Y, 0), 1.8, 0, 300)
        assert (ring ^ J.rail()).volume() > 0.95 * ring.volume()


def test_head_and_dock(pj):
    h = pj["head_clearance"]
    assert h["poses"] == 875 and min(h["range_min_mm"], h["rest_min_mm"]) >= P.CLEAR_POSE
    d = pj["dock"]
    assert d["hits_on_the_way_in"] == [] and d["pod_outer_y_mm"] < d["tracks_half_width_mm"]


def test_camera_does_not_see_the_pod():
    """移動看路時，艙不能進到鏡頭視角。"""
    import math

    from box_shell_cad.deps import hp
    from head_cad.parts import lens_centers

    H, h, pts = hp(), BC.head_pose(), BC.sample(J.pod(), 4.0)
    x0 = H.FRONT_X + H.PANEL_T + H.CAM_LENS_PROTRUDE
    ta, tb = (math.tan(math.radians(f / 2 + H.FOV_MARGIN)) for f in (H.CAM_HFOV, H.CAM_VFOV))
    for name, pose in BC.POSES.items():
        if name.startswith("rest"):
            continue
        for yaw in BC.YAWS:
            h.set(pose, yaw)
            q = h.to_head(pts)
            for y, z in lens_centers():
                f = q[:, 0] - x0
                assert not ((f > 0.5) & (abs(q[:, 1] - y) < ta * f) & (abs(q[:, 2] - z) < tb * f)).any(), (name, yaw)


def test_tipping_cost_is_bounded(pj):
    w = pj["weight"]["main"]
    assert w["tip_left_deg"] < w["tip_right_deg"]  # 重量在左邊
    assert w["tip_left_deg"] >= 29 and w["tip_front_deg"] >= 29


def test_files_match_code(pj):
    assert json.loads((J.OUT / "envelope.json").read_text(encoding="utf-8")) == pj
    want = {p.key: p for p in J.print_parts()}
    files = {f.stem: f for f in (J.OUT / "stl").glob("*.stl")}
    assert set(files) == set(want)
    for k, f in files.items():
        t = trimesh.load(f)
        assert t.is_watertight, k
        assert t.volume == pytest.approx(want[k].printable().volume(), rel=1e-3), k
        assert max(t.extents) <= P.BED - 10, k
