"""燈座與電阻座的幾何測試。數字都是計算值，不代表列印或實機結果。"""

import json

import numpy as np
import pytest

from light_mount_cad import check as C
from light_mount_cad import params as P
from light_mount_cad import parts as L
from light_mount_cad.deps import BC, to_trimesh


def test_nothing_overlaps_cart_or_either_cover(r):
    assert r["clearance"]["overlap_mm3"] == {}


def test_covers_are_really_checked():
    """兩種外殼的前面那片都要在檢查清單裡，不能只查箱型。"""
    s = C.surroundings()
    assert {"箱型_front_skirt", "圓頂_belly", "圓頂_side_shell_left"} <= set(s)
    assert s["圓頂_belly"][0].bounding_box()[3] == pytest.approx(91.6, abs=0.1)


def test_gap_to_dome_belly(r):
    g = r["clearance"]["belly_gap_by_part_mm"]
    assert g["led"] >= 5.0 and g["board"] >= 5.0 and g["sink"] >= 10.0
    assert min(g.values()) >= 1.9


def test_cover_front_piece_can_be_fitted_with_lamp_on(r):
    assert r["shell_install_hits"] == {"箱型_front_skirt": [], "圓頂_belly": []}


def test_check_catches_a_lamp_that_is_too_high():
    """燈抬高 12 mm、往前 10 mm 就會撞到圓肚：確認檢查真的抓得到。"""
    belly = C.surroundings()["圓頂_belly"]
    assert C._volume(C.assembly().translate([10, 0, 12]), belly) > 10


def test_hot_parts_keep_away_from_printed_parts(r):
    c, s = r["clearance"], r["resistor_seat"]
    assert c["hot_to_mount_mm"] >= P.KEEP
    assert c["hot_to_deck_mm"] >= 3.9  # 平台在下方，不到 10；README 有寫
    assert s["resistor_to_print_mm"] >= P.KEEP and s["solder_to_print_mm"] >= P.KEEP
    assert s["wall_above_resistor_mm"] >= 10.0 and s["overlap_mm3"] == 0


def test_only_standoffs_touch_the_mount():
    m = L.mount()
    for k, x in L.lamp().items():
        g = float(m.min_gap(x, 50.0))
        assert (g < 0.01) if k == "standoffs" else (g >= 9.0), (k, g)


def test_idler_bolt_space_stays_open(r):
    b = r["bolt_access"]
    assert b["in_bolt_space_mm3"] == 0
    assert b["lowest_z"] > b["chassis_bottom_z"]


def test_lamp_sits_behind_track_deck_and_cheeks(r):
    b = r["bumping"]
    assert b["led_behind_track_mm"] > 20 and b["led_behind_deck_mm"] > 10 and b["led_behind_cheek_mm"] > 5


def test_camera_sees_lamp_only_at_rest(r):
    for name, c in r["camera"].items():
        if name.startswith("rest"):  # 已知的代價，README §6 有寫；不再跳過
            assert c["points_in_view"] > 0 and 15 <= c["off_lens_axis_deg"] <= 18, name
            continue
        assert c["points_in_view"] == 0, name
        assert c["off_lens_axis_deg"] > 45, name


def test_head_never_gets_close(r):
    assert min(r["head_gap_mm"].values()) > 50


def test_dock_path_is_clear(r):
    for k in ("lamp", "wire"):
        assert r["dock"][k]["hits_on_the_way_in"] == []
        assert r["dock"][k]["gap_docked_mm"] > 40


def test_wire_stays_off_the_track(r):
    assert r["wiring"]["gap_to_track_mm"] > 15


def test_floor_light(r):
    c = r["beam"]["covers"]
    assert c["箱型外殼"]["blocked_by_cover_pct"] == 0
    assert c["圓頂外殼"]["blocked_by_cover_pct"] <= 15
    assert all(v["floor_pct"] >= 35 for v in c.values())


def test_locating_stops_meet_the_deck_edge():
    """往前推 0.1 mm 就頂到平台後緣，所以裝不到比設計更靠近圓肚的地方。"""
    ch = BC.cart_solids()["chassis"]
    assert C._volume(L.mount(), ch) == 0
    assert C._volume(L.mount().translate([0.3, 0, 0]), ch) > 5


def test_other_two_places_against_the_dome():
    """README §5：A 離圓頂圈 39 mm；B 整個在圓肚的範圍裡。"""
    import sys

    sys.path.insert(0, str(C.ROOT / "calc"))
    import positions as Q
    from dome_shell_cad.shape import crown

    from light_mount_cad.deps import DX

    gap = min(float(m.min_gap(crown(), 60.0)) for m in Q.lamp("A").values())
    assert round(gap) == 39
    belly = DX.placed()["belly"].bounding_box()
    for m in Q.lamp("B").values():
        q = m.bounding_box()
        assert q[3] < belly[3] and belly[2] < q[2] and q[5] < belly[5]


def test_tip_angles_barely_change(r):
    a, b = r["stability_worst"]["now"], r["stability_worst"]["with_lamp"]
    assert a["tip_front_deg"] - b["tip_front_deg"] <= 0.2


@pytest.mark.parametrize("part", L.print_parts(), ids=lambda p: p.key)
def test_printable_and_stl_matches(part, r):
    import trimesh

    m = part.printable()
    t = to_trimesh(m)
    assert t.is_watertight and len(m.decompose()) == 1
    assert max(r["printing"][part.key]["size_mm"]) < 256
    f = trimesh.load(C.STL / f"{part.key}.stl")
    assert f.is_watertight
    assert np.allclose(f.bounds, t.bounds, atol=0.02) and f.volume == pytest.approx(t.volume, rel=1e-3)


def test_mount_prints_without_bridges(r):
    assert r["printing"]["light_mount"]["bridged_mm2"] == 0


def test_masses(r):
    assert r["mass"]["on_deck_g"] == pytest.approx(BC.grams(L.mount()) + sum(P.G_LAMP.values()), abs=0.1)


def test_envelope_is_up_to_date(r):
    assert json.loads(C.OUT.read_text(encoding="utf-8")) == json.loads(json.dumps(r, ensure_ascii=False))


def test_readme_quotes_current_numbers(r):
    """README §6 引用的數字要和算出來的一樣。"""
    text = (C.ROOT / "README.md").read_text(encoding="utf-8")
    g, b, f = r["clearance"]["belly_gap_by_part_mm"], r["bumping"], r["further_back_mm"]
    for s in (
        f"燈珠離地 {b['led_z']:.0f} mm",
        f"比履帶前端縮進 {b['led_behind_track_mm']:.0f} mm",
        f"離圓肚 {g['plug']} mm，護片 {g['燈座']} mm，燈珠 {g['led']} mm",
        f"擋掉約 {f['0']['blocked_by_belly_pct']}% 的光",
        f"會變成 {f['4']['led_gap_mm']} mm，但被擋掉的光從 {f['0']['blocked_by_belly_pct']}% 增加到 {f['4']['blocked_by_belly_pct']}%",
        f"地面分到約 {r['beam']['covers']['不裝外殼']['floor_pct']}%",
        f"離充電座 {r['dock']['lamp']['gap_docked_mm']:.0f} mm，線離 {r['dock']['wire']['gap_docked_mm']:.0f} mm",
        f"正前方 {r['camera']['nav_look']['off_lens_axis_deg']}°",
        f"燈板下緣離平台只有 {r['clearance']['hot_to_deck_mm']:.0f} mm",
        f"離列印件 {r['resistor_seat']['resistor_to_print_mm']} mm，底下的焊點離 {r['resistor_seat']['solder_to_print_mm']} mm",
        f"線離履帶約 {r['wiring']['gap_to_track_mm']:.0f} mm",
        f"最多再熱約 {r['trapped_heat_dome']['rise_c_if_no_vent']:.0f} °C",
    ):
        assert s in text, s
