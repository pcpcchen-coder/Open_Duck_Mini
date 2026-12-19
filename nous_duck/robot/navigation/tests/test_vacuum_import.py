"""掃地機房間圖匯入（duck_nav/vacuum_import.py）。全部用合成的 fixture；驗證層級：單元測試。"""

import json
import math
from pathlib import Path

import pytest

from duck_nav.chassis import load_chassis
from duck_nav.mapfile import parse_map
from duck_nav.planner import CostMap, plan_path
from duck_nav.vacuum_import import ImportError_, Transform, convert, describe_source, main

FX = Path(__file__).parent / "fixtures"
SRC = json.loads((FX / "vacuum_space.synthetic.json").read_text(encoding="utf-8"))
CFG = json.loads((FX / "vacuum_import.synthetic.config.json").read_text(encoding="utf-8"))


def test_fixture_is_marked_synthetic():
    assert SRC["synthetic"] is True and CFG["synthetic"] is True


def test_converts_to_valid_duckmap_with_codes_only():
    doc = convert(SRC, CFG)
    m = parse_map(doc)
    assert m.synthetic and doc["no_stairs"] is True and m.tags == {} and m.dock is None
    assert set(m.rooms) == {"room_a", "room_b", "room_c"}
    # 來源的房間 id 與名稱不寫進輸出
    text = json.dumps(doc)
    for s in ("src_a", "fixture_a", "fixture_b", "fixture_c"):
        assert s not in text
    # 公釐 → 公尺、Y 翻轉
    assert m.rooms["room_a"].rect == pytest.approx((0.0, 0.0, 4.0, 3.0))
    assert m.rooms["room_c"].rect == pytest.approx((3.1, 3.1, 6.0, 6.0))
    assert m.places["start"].x == 0.6 and m.places["start"].yaw == 0.0


def test_doors_connect_right_rooms_with_axis_and_open_cells():
    m = parse_map(convert(SRC, CFG))
    d = {tuple(sorted(x.between)): x for x in m.doors.values()}
    ab, bc = d[("room_a", "room_b")], d[("room_b", "room_c")]
    assert ab.axis == "x" and bc.axis == "y"
    assert ab.width_m == pytest.approx(0.8) and ab.center == pytest.approx((1.5, 3.05))
    for door in (ab, bc):
        assert not m.grid.occupied(*door.center)
    # 牆（兩個地板之間 0.1 m）在門口以外是占據
    assert m.grid.occupied(0.5, 3.05) and m.grid.occupied(3.05, 3.5)


def test_unknown_rects_become_no_go_by_default():
    m = parse_map(convert(SRC, CFG))
    assert [z.kind for z in m.zones.values()] == ["no_go"]
    assert m.zone_at(5.6, 5.6) is not None
    m2 = parse_map(convert(SRC, {**CFG, "unknown_as_no_go": False}))
    assert m2.zones == {}


def test_l_shaped_room_place_is_on_free_floor():
    m = parse_map(convert(SRC, CFG))
    p = m.places["room_c"]
    assert not m.grid.occupied(p.x, p.y) and m.zone_at(p.x, p.y) is None
    assert not (p.x > 4.6 and p.y > 4.6)  # 不在 L 形缺掉的那一角


def test_planner_finds_path_from_start_to_room_through_doors():
    m = parse_map(convert(SRC, CFG))
    cm = CostMap(m, load_chassis("tracks_legless").nav_config().planner)
    s, g = m.places["start"], m.places["room_c_door"]
    plan = plan_path(cm, (s.x, s.y), (g.x, g.y))
    assert len(plan.points) >= 2
    length = sum(math.dist(a, b) for a, b in zip(plan.points, plan.points[1:]))
    assert 5.0 < length < 12.0


def test_without_flip_y_config_points_fall_outside_and_it_says_so():
    with pytest.raises(ImportError_):
        convert(SRC, {**CFG, "transform": {**CFG["transform"], "flip_y": False}})


def test_rotate_and_translate():
    tf = Transform(scale=0.001, flip_y=True, rotate_deg=90.0, translate_m=(10.0, 0.0))
    p = tf.apply([[1000.0, -2000.0]])[0]  # 翻 Y → (1, 2)；轉 90° → (−2, 1)；平移 → (8, 1)
    assert p == pytest.approx((8.0, 1.0))
    cfg = {**CFG, "transform": {"flip_y": True, "rotate_deg": 90, "translate_m": [7.0, 0.0]}, "places": [], "start": None}
    m = parse_map(convert(SRC, cfg))
    assert m.rooms["room_a"].rect == pytest.approx((4.0, 0.0, 7.0, 4.0))


def test_door_touching_one_room_is_rejected():
    bad = {**SRC, "doors": SRC["doors"] + [{"pos": [100, -100], "width_est": 800}]}
    with pytest.raises(ImportError_, match="第 3 扇門"):
        convert(bad, CFG)


def test_bad_room_code_and_unknown_source_id_rejected():
    with pytest.raises(ImportError_):
        convert(SRC, {**CFG, "room_ids": {**CFG["room_ids"], "src_a": "Room A"}})
    with pytest.raises(ImportError_):
        convert(SRC, {**CFG, "room_ids": {**CFG["room_ids"], "nope": "room_x"}})


def test_missing_door_width_lists_keys_not_values():
    bad = {**SRC, "doors": [{"pos": [1500, -3050], "w": 800}]}
    with pytest.raises(ImportError_, match="width") as e:
        convert(bad, CFG)
    assert "1500" not in str(e.value)


def test_describe_has_counts_but_no_coordinates_or_names():
    d = describe_source(SRC)
    assert d["rooms"] == 3 and d["doors"] == 2 and d["unknown_rects"] == 1
    text = json.dumps(d)
    assert "1500" not in text and "fixture_a" not in text and "src_a" not in text


def test_cli_writes_file(tmp_path, capsys):
    out = tmp_path / "m.duckmap.json"
    assert main([str(FX / "vacuum_space.synthetic.json"), str(FX / "vacuum_import.synthetic.config.json"), str(out)]) == 0
    parse_map(json.loads(out.read_text(encoding="utf-8")))
    assert main([str(FX / "vacuum_space.synthetic.json"), "--describe"]) == 0
