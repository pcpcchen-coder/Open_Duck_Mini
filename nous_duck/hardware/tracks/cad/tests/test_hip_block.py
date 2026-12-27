"""假髖塊（方案 B，設計草案）：封閉、放得進列印範圍、和上游零件與骨盆架不干涉、裝得進去、舊舵機拿得出來。只有幾何，沒有實機。"""

import json

import numpy as np
import pytest
import trimesh

from tracks_cad import hip_block as B
from tracks_cad import params as P
from tracks_cad.build import OUT_DIR
from tracks_cad.duck import default_repo_root, load_duck
from tracks_cad.geom import box, cyl, from_trimesh, to_trimesh
from tracks_cad.parts import build_hip_bracket_left

EPS = 0.01  # mm³
TRUNK, HIP = "trunk_assembly", "hip_roll_assembly"


@pytest.fixture(scope="module")
def solids():
    out = {}
    for p in load_duck(legless=True).parts:
        if p.body in (TRUNK, HIP) and p.vertices[:, 1].max() > 15:  # 左邊與中間的
            tm = trimesh.Trimesh(p.vertices, p.faces, process=True)
            tm.merge_vertices(digits_vertex=4)
            out.setdefault((p.body, p.name), []).append(from_trimesh(tm))
    return out


@pytest.fixture(scope="module")
def belly():
    """使用者裝的補強版底殼。列印座標 → 車座標的位移由上游底殼對出來（見 test_belly_offset）。"""
    tm = trimesh.load(default_repo_root() / "nous_duck/hardware/belly_bottom/stl/body_middle_bottom_strong_hrib.stl", force="mesh")
    tm.apply_translation([-19.0, 0.0, 231.7])
    return from_trimesh(tm)


@pytest.fixture(scope="module")
def around(solids, belly):
    return {
        "trunk_top": solids[TRUNK, "trunk_top"][0],
        "trunk_bottom": solids[TRUNK, "trunk_bottom"][0],
        "roll_bearing": solids[TRUNK, "roll_bearing"][0],
        "belly": belly,
        "belly_upstream": solids[TRUNK, "body_middle_bottom"][0],
        "body_front": solids[TRUNK, "body_front"][0],
    }


def hits(m, others):
    return {k: round((m ^ o).volume(), 2) for k, o in others.items() if (m ^ o).volume() > EPS}


def test_belly_offset(around):
    up = trimesh.load(default_repo_root() / "print/body_middle_bottom.stl", force="mesh")
    up.apply_translation([-19.0, 0.0, 231.7])
    assert np.allclose(up.bounds.flatten(), around["belly_upstream"].bounding_box(), atol=0.05)


@pytest.mark.parametrize("key", ["hip_block", "hip_block_pin"])
def test_closed_and_committed(key):
    m = B.printables()[key]
    tm = to_trimesh(m)
    assert tm.is_watertight and tm.is_volume and len(m.decompose()) == 1
    b = m.bounding_box()
    assert b[2] == pytest.approx(0, abs=1e-6)
    assert max(b[3] - b[0], b[4] - b[1], b[5] - b[2]) <= P.BED - P.BED_MARGIN
    old = trimesh.load(OUT_DIR / f"{key}.stl", force="mesh")
    assert old.volume == pytest.approx(m.volume(), rel=1e-4)
    assert np.allclose(old.bounds.flatten(), b, atol=1e-3)


def test_summary_committed():
    assert json.loads((OUT_DIR / "hip_block.json").read_text(encoding="utf-8")) == json.loads(json.dumps(B.summary()))


def test_same_stl_fits_right_side():
    """對 y = 35 對稱，所以搬到右邊等於鏡射：左右印同一個 STL。"""
    for m in (B.block_left(), B.pin_left()):
        assert (B.right(m) ^ m.mirror([0, 1, 0])).volume() == pytest.approx(m.volume(), rel=1e-5)


def test_in_place(around):
    block, pin, bracket = B.block_left(), B.pin_left(), build_hip_bracket_left()
    assert not hits(block, {**around, "pin": pin, "bracket": bracket})
    assert not hits(pin, around)
    # 卡在口袋裡，不是鬆鬆地放著：上下游隙不到 0.4 mm、內側離牆 0.2
    assert 0.05 < block.min_gap(around["trunk_top"], 5) < 0.25
    for dz in (0.3, -0.3):
        assert hits(block.translate([0, 0, dz]), {"t": around["trunk_top"]})
    assert hits(block.translate([0, -0.4, 0]), {"t": around["trunk_top"]})
    # 定位銷：軸承內徑留一點、凸肋兩側共 0.4
    assert 0.02 < pin.min_gap(around["roll_bearing"], 5) < 0.15
    assert hits(block.translate([0.3, 0, 0]), {"pin": pin}) and hits(block.translate([-0.3, 0, 0]), {"pin": pin})


def test_assembly_paths(around):
    """定位銷由上往下放；假髖塊從側面推進去；最後骨盆架也從外側推進去。底殼裝著也推得進去，但上蓋要先拆。"""
    block, pin, bracket = B.block_left(), B.pin_left(), build_hip_bracket_left()
    for d in range(0, 50):
        assert not hits(pin.translate([0, 0, d]), around), d
    for d in range(0, 80):
        assert not hits(block.translate([0, d, 0]), {**around, "pin": pin}), d
        assert not hits(bracket.translate([0, d, 0]), {**around, "block": block}), d


def test_top_cover_must_be_off(solids):
    """上蓋（body_middle_top）裝著時，假髖塊放定位不碰、但推不進去：步驟要先拆上蓋。"""
    cover, block = {"c": solids[TRUNK, "body_middle_top"][0]}, B.block_left()
    assert not hits(block, cover)
    assert hits(block.translate([0, 10, 0]), cover)


def test_bracket_seats_on_bosses():
    """骨盆架的 8 個孔對到 8 個螺母孔；凸台坐進夾板凹槽，離槽底 0.1。"""
    block, bracket = B.block_left(), build_hip_bracket_left()
    assert block.min_gap(bracket, 5) == pytest.approx(B.BOSS_GAP, abs=0.03)
    f, r = B.boss_faces()
    for y, z in B.horn_holes():
        for x0, x1 in ((f - 8.0, P.HIP_PLATE_FRONT_X[1] + 3), (P.HIP_PLATE_REAR_X[0] - 3, r + 8.0)):
            screw = cyl("x", (0, y, z), 1.45, x0, x1, 24)
            assert (screw ^ block).volume() < EPS and (screw ^ bracket).volume() < EPS
    # 螺母孔四周至少還有 1.5 mm 的料（孔口錐面除外）
    for y, z in B.horn_holes():
        for a, b in ((f - 6.5, f - 2.5), (r + 2.5, r + 6.5)):
            ring = cyl("x", (0, y, z), B.INSERT_D / 2 + 1.5, a, b, 32) - cyl("x", (0, y, z), B.INSERT_D / 2, a - 1, b + 1, 32)
            assert (ring - block).volume() < 0.03 * ring.volume()


def test_trunk_screw_holes_line_up(around):
    """自攻螺絲的孔和 trunk_top 的 Ø2.5 孔同軸：Ø2.3 的桿穿過上片不碰、並且落在導孔上。"""
    top, block = around["trunk_top"], B.block_left()
    for s in (1, -1):
        for x in B.TOP_SCREW_X:
            c = (x, B.YC + s * B.SCREW_DY, 0)
            assert (cyl("z", c, 1.15, 246, 256, 24) ^ top).volume() < EPS
            assert (cyl("z", c, B.PILOT_D / 2 - 0.05, B.TOP_Z[1] - 8, B.TOP_Z[1], 24) ^ block).volume() < EPS
        for x in B.BOTTOM_SCREW_X:
            c = (x, B.YC + s * B.SCREW_DY, 0)
            assert (cyl("z", c, 1.15, 205, 216, 24) ^ top).volume() < EPS


def test_neck_is_not_a_thin_link():
    """上下段之間的頸（穿過 trunk_top 下片缺口）：截面至少 500 mm²。"""
    z = (B.COL_Z[1] + B.TOP_Z[0]) / 2
    assert (B.block_left() ^ box(-100, 50, 0, 80, z, z + 0.1)).volume() / 0.1 > 500


def test_prints_without_support():
    """朝下、比 45° 平的面只有三種：貼床的、Ø4 與 Ø1.8 橫孔的孔頂、凸台只懸出 1.45 mm 的底緣。"""
    pin = to_trimesh(B.printables()["hip_block_pin"])
    flat = (pin.face_normals[:, 2] < -0.75) & (pin.triangles_center[:, 2] > 0.05)
    assert pin.area_faces[flat].sum() < 1.0
    tm = to_trimesh(B.block_left())  # 貼床的是 y 最小那一面
    c = tm.triangles_center
    down = (tm.face_normals[:, 1] < -0.75) & (c[:, 1] > B.Y0 + 0.05)
    in_hole = np.zeros(len(c), bool)
    for y, z in B.horn_holes():
        in_hole |= np.hypot(c[:, 1] - y, c[:, 2] - z) < B.INSERT_D / 2 + 0.05
    for x in (*B.TOP_SCREW_X, *B.BOTTOM_SCREW_X):
        for sgn in (1, -1):
            in_hole |= np.hypot(c[:, 0] - x, c[:, 1] - B.YC - sgn * B.SCREW_DY) < B.PILOT_D / 2 + 0.05
    boss = (c[:, 0] > B.COL_X[1]) | (c[:, 0] < B.COL_X[0])
    assert tm.area_faces[down & ~in_hole & ~boss].sum() < 1.0


# ---------------------------------------------------------------- 舊舵機拿得出來嗎（hip-block.md 的步驟靠這個）
def _servos(solids):
    yaw = [max(v, key=lambda m: m.bounding_box()[4]) for (b, n), v in solids.items() if b == TRUNK and ("wj-" in n or "palonier" in n)]
    low = [m for (b, n), v in solids.items() if b == HIP and n != "roll_motor_bottom" for m in v]
    return yaw, low


def _overlap(m, others):
    return sum((m ^ o).volume() for o in others)


def test_old_servos_slide_out_forward_without_belly(solids, around):
    """底殼與上蓋拿掉後，yaw 舵機＋roll_motor_top＋roll 舵機整串往前抽 70 mm：上板、下板、U 形座都不用動。

    上游組裝說明就是這樣裝進去的（docs/assembly_guide.md「Assemble the hips」）。"""
    yaw, low = _servos(solids)
    still = [around["trunk_top"], around["trunk_bottom"], solids[HIP, "roll_motor_bottom"][0]]
    base = sum(_overlap(m, still) for m in (*yaw, *low))  # 上游模型本來就有的貼合重疊
    assert base < 20
    for x in range(0, 71, 2):
        assert sum(_overlap(m.translate([x, 0, 0]), still) for m in (*yaw, *low)) <= base + 0.5, x


def test_old_servos_blocked_by_belly(solids, around):
    """底殼裝著時抽不出來：髖 roll 舵機往前 20 mm 就撞到底殼前緣。"""
    _, low = _servos(solids)
    assert _overlap(low[0], [around["belly"]]) < EPS
    assert sum(_overlap(m.translate([20, 0, 0]), [around["belly"]]) for m in low) > 100


def test_belly_drops_straight_down(solids, belly):
    """骨盆架卸下後，底殼直直往下拿就會離開，不碰軀幹裡的東西（兩側舵機不用先拆）。"""
    rest = [m for (b, n), v in solids.items() if n not in ("body_middle_bottom",) for m in v]
    base = _overlap(belly, rest)
    for z in range(0, 91, 5):
        assert _overlap(belly.translate([0, 0, -z]), rest) <= base + 1.0, z


def test_old_seat_lifts_out(solids, around):
    """舵機抽掉後，roll_motor_bottom 往上 8 mm 離開軸承，再往前拿。"""
    seat = solids[HIP, "roll_motor_bottom"][0]
    fixed = {k: around[k] for k in ("trunk_top", "trunk_bottom", "roll_bearing")}
    for x, z in [*((0, z) for z in range(0, 9)), *((x, 8) for x in range(0, 61, 5))]:
        assert not hits(seat.translate([x, 0, z]), fixed), (x, z)
