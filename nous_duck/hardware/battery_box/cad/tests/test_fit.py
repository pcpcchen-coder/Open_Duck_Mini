"""Pi 4、電池讓得開；電池匣抽得出來；鎖機身的螺絲位置和上游一樣、起子伸得進去。"""

import numpy as np
import pytest
import trimesh

from box_cad import mocks
from box_cad import params as P
from box_cad.geom import box, cyl
from box_cad.parts import half_width, tool_channels
from box_cad.upstream_check import upstream_screw_holes


def test_parts_do_not_overlap(solids):
    keys = list(solids)
    for i, a in enumerate(keys):
        for b in keys[i + 1 :]:
            assert (solids[a] ^ solids[b]).volume() < 0.5, f"{a} 和 {b} 重疊"


@pytest.mark.parametrize("mock", ["pi4", "batteries"])
def test_components_fit(solids, mock):
    m = mocks.all_mocks()[mock]
    for k, s in solids.items():
        assert (s ^ m).volume() < 0.5, f"{k} 擋到 {mock}"


def test_sled_slides_out_the_top(solids):
    """拿掉頂蓋，電池匣連電池一路往上抽 110 mm 都不卡到電池盒。"""
    sled = solids["battery_sled"] + mocks.holders_and_cells()
    for dz in np.arange(0.0, 110.0, 5.0):
        assert (sled.translate([0, 0, float(dz)]) ^ solids["battery_box"]).volume() < 0.5, f"抽到 {dz} mm 時卡住"


def test_flare_narrow_bottom_wide_top(solids):
    """下窄上寬：底部和上游一樣寬，Pi 那段每側多 5 mm。"""
    body = solids["battery_box"]
    x0, y0, z0, x1, y1, z1 = body.bounding_box()
    assert y1 == pytest.approx(P.HALF_W_TOP, abs=0.05)
    low = body ^ box(-200, 0, -200, 200, P.Z_BOTTOM - 1, P.Z_BOTTOM + 0.5)
    assert low.bounding_box()[4] <= P.HALF_W_BOTTOM + 0.1
    assert half_width(P.PI_Z0) - P.WALL >= P.PI_HALF_W


def test_screws_match_upstream():
    holes = upstream_screw_holes()
    assert sorted(holes) == sorted((round(y, 1), round(z, 1)) for y, z in P.UPSTREAM_SCREWS)
    assert len(P.SCREWS) == 4  # 使用者 2026-11-30：只留下面 4 顆


@pytest.mark.parametrize("yz", P.SCREWS)
def test_screw_boss_and_tool_access(solids, yz):
    y, z = yz
    body = solids["battery_box"]
    # 螺柱有料、中間有 Ø3.5 孔
    ring = cyl("x", (0, y, z), P.BOSS_D / 2 - 0.3, P.FRONT_X - 1.0, P.FRONT_X - 0.2) - cyl("x", (0, y, z), P.SCREW_HOLE_D / 2 + 0.3, -300, 0)
    assert (body ^ ring).volume() > 0.5 * ring.volume()
    assert (body ^ cyl("x", (0, y, z), P.SCREW_HOLE_D / 2 - 0.05, P.FRONT_X - 3, P.FRONT_X)).volume() < 0.01
    # 起子從殼外沿螺絲軸伸到螺絲頭，一路沒有東西（電池匣拿出來時）
    path = cyl("x", (0, y, z), P.TOOL_D / 2 - 0.2, -300, P.FRONT_X - P.BOSS_LEN - 0.1)
    path += cyl("x", (0, y, z), P.SCREW_HEAD_D / 2 - 0.1, -300, P.FRONT_X - P.BOSS_LEN + P.SCREW_HEAD_DEPTH - 0.1)
    assert (body ^ path).volume() < 0.5


def test_dropped_screws():
    """上游 (±45, 17.41) 在 Pi 4 的範圍裡；(±29.41, 33) 使用者決定不用。只留下面 4 顆。"""
    dropped = [s for s in P.UPSTREAM_SCREWS if s not in P.SCREWS]
    assert len(dropped) == 4
    for y, z in P.SCREWS:
        assert z < P.PI_Z0


@pytest.mark.parametrize("side", [1, -1])
def test_buttress_ties_bosses_to_wall_and_floor(solids, side):
    """兩顆螺柱之間、螺柱到側牆、螺柱到底，都是實心連在一起。"""
    from box_cad.parts import half_width

    body = solids["battery_box"]
    x = P.FRONT_X - P.BOSS_LEN / 2
    y_mid = side * (45.0 + half_width(-40.0)) / 2
    for z in (-75.0, -42.0, -20.0):
        probe = box(x - 0.5, x + 0.5, y_mid - 0.5, y_mid + 0.5, z - 0.5, z + 0.5)
        assert (body ^ probe).volume() > 0.5, f"z={z} 沒有連起來"


def test_gap_version_open_above_buttress(result, solids):
    """第三版：靠 Pi 那一側（鎖合面往後 15 mm），在補強塊以上沒有任何料（兩側、頂都透空）；以下照常連著。"""
    if not result.gap:
        pytest.skip("只有 _gap15 版本有透空間隙")
    body = solids["battery_box"]
    x0, x1 = P.FRONT_X - P.GAP_OPEN_MM + 0.1, P.FRONT_X - 0.1
    above = box(x0, x1, -100, 100, P.BUTTRESS_TOP_Z + 0.1, 100)
    assert (body ^ above).volume() < 0.01
    below = box(x0, x1, -100, 100, P.Z_BOTTOM - 1, P.BUTTRESS_TOP_Z - 0.1)
    assert (body ^ below).volume() > 100.0


@pytest.mark.parametrize("side", [1, -1])
def test_side_ribs_run_from_buttress_to_rear(solids, side):
    """補強塊的側面肋（2026-12-01）：每顆鎖孔高度，沿側牆內面從補強塊沿直段、45° 斜段一路往後到隔板；肋的上下是空的（不粗）。"""
    from box_cad.parts import half_width

    body = solids["battery_box"]
    for _, z in [s for s in P.SCREWS if s[0] * side > 0]:
        y_in = side * (half_width(z) - P.WALL - P.SIDE_RIB_D / 2)
        for x in (P.FRONT_X - P.BOSS_LEN - 3.0, P.FRONT_X - P.BOSS_LEN - 10.0):
            probe = box(x - 0.5, x + 0.5, y_in - 0.5, y_in + 0.5, z - 0.5, z + 0.5)
            assert (body ^ probe).volume() > 0.9, f"x={x} z={z} 沒有側肋"
            gap = box(x - 0.5, x + 0.5, y_in - 0.5, y_in + 0.5, z + P.SIDE_RIB_T / 2 + 1, z + P.SIDE_RIB_T / 2 + 3)
            assert (body ^ gap).volume() < 0.01, "肋太粗"
        # 斜段：沿 45° 牆內面、隔板外側
        yt = side * (P.SLED_HALF_W + P.SLOT_CLEAR + P.PARTITION_T - P.GROOVE_DEPTH + 2.0)
        xt = abs(yt) - (P.DOCK_V_C - P.DOCK_MARGIN) + P.WALL * 2**0.5 + 1.2
        probe = box(xt - 0.3, xt + 0.3, yt - 0.3, yt + 0.3, z - 0.5, z + 0.5)
        assert (body ^ probe).volume() > 0.1, f"z={z} 斜段沒有側肋"
