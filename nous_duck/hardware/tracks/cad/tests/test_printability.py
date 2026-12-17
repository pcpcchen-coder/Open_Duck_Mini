"""每個零件：封閉實體、單一連通、放得進 X1C 列印範圍；repo 裡的 STL 與摘要和程式一致。"""

import json

import numpy as np
import pytest
import trimesh

from tracks_cad import params as P
from tracks_cad.build import OUT_DIR
from tracks_cad.geom import to_trimesh
from tracks_cad.parts import front_deck_bridge

KEYS = [
    "track_belt",
    "drive_sprocket",
    "idler_sprocket",
    "idler_spacer",
    "idler_mid_spacer",
    "idler_tensioner_left",
    "idler_tensioner_right",
    "servo_pod_left",
    "servo_pod_right",
    "servo_cap",
    "chassis",
    "saddle",
    "saddle_legless",
    "hip_bracket",
]


def test_part_list(result):
    assert [p.key for p in result.parts] == KEYS


@pytest.mark.parametrize("key", KEYS)
def test_closed_one_piece_fits_bed(parts, key):
    pm = parts[key].printable()
    tm = to_trimesh(pm)
    assert tm.is_watertight and tm.is_volume
    # 一個實體；拆腿版支撐座另外有 10 個封閉空腔（負體積的殼，在實體裡面），其他零件沒有
    comps = pm.decompose()
    assert sum(1 for c in comps if c.volume() > 0) == 1
    assert sum(1 for c in comps if c.volume() < 0) == (10 if key == "saddle_legless" else 0)
    x0, y0, z0, x1, y1, z1 = pm.bounding_box()
    assert z0 == pytest.approx(0.0, abs=1e-6)
    assert max(x1 - x0, y1 - y0, z1 - z0) <= P.BED - P.BED_MARGIN


@pytest.mark.parametrize("key", KEYS)
def test_committed_stl_matches_generator(parts, key):
    path = OUT_DIR / f"{key}.stl"
    assert path.exists(), f"缺少 {path}，請執行 python -m tracks_cad"
    committed = trimesh.load(path, force="mesh")
    fresh = parts[key].printable()
    assert committed.volume == pytest.approx(fresh.volume(), rel=1e-4)
    assert np.allclose(committed.bounds.flatten(), np.array(fresh.bounding_box()).reshape(2, 3).flatten(), atol=1e-3)


def _close(a, b, path=""):
    if isinstance(a, dict):
        assert a.keys() == b.keys(), path
        for k in a:
            _close(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list):
        assert len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b)):
            _close(x, y, f"{path}[{i}]")
    elif isinstance(a, (int, float)) and not isinstance(a, bool):
        assert abs(a - b) <= 1.0, f"{path}: {a} vs {b}"
    else:
        assert a == b, path


def test_committed_summary_matches_generator(result):
    committed = json.loads((OUT_DIR / "parts.json").read_text(encoding="utf-8"))
    _close(committed, json.loads(json.dumps(result.summary, ensure_ascii=False)))


#: 列印方向下「比 45° 還平、朝下、不在列印板上」的面積上限（mm²）。這些零件都標「不用支撐」：
#: 剩下的懸空只能是小孔的頂（熱熔螺母孔、M4 長槽、沉頭）、鏈輪齒槽上的擋邊（每段約 2.8 mm 寬），
#: 以及驅動鏈輪腹板的 Ø30 橋接。v0 的底盤主體離列印板 8 mm（約 12300 mm²）、支撐座內部挖空的頂與側窗
#: （約 9600 mm²）、驅動鏈輪凸台朝下時的外圈（約 1500 mm²）都會被這個測試擋下來。
OVERHANG_BUDGET_MM2 = {
    "track_belt": 1.0,
    "drive_sprocket": 1100.0,
    "idler_sprocket": 420.0,
    "idler_spacer": 1.0,
    "idler_mid_spacer": 1.0,
    # 導輪張緊滑塊（2026-12-17 第二輪試做）：墊圈凹槽 Ø9.4 上面那圈（頭的凹槽 Ø7.6 以外，約 24）、
    # M3 橫孔和螺帽槽的頂（小孔，不用支撐），量到 69.2
    "idler_tensioner_left": 80.0,
    "idler_tensioner_right": 80.0,
    # 舵機座：沿革：2026-12-16 中間試做的擋唇兩版，平頂的溝（2 mm 懸空）量到 65.4、45° 溝頂量到 29.4。
    # 現行（同一天採用的斜插版）是出軸那面擋板開溝：溝頂靠溝底那 1.5 mm 是平的懸空
    # （1.5 × 48.8 ≈ 73.2，短懸空、不用支撐；溝口那段是 45° 導角），量到 102.7。同一天「把那面牆加厚」後，
    # 凸台周圍讓位（半徑 13.5、從原本擋板懸出 1.65 mm）的圓弧頂約 35，量到 137.7
    "servo_pod_left": 145.0,
    "servo_pod_right": 145.0,
    # 舵機蓋：2026-12-12 起翻過來印，兩個夾緊螺絲 Ø6.5 沉頭的頂各約 24。2026-12-16 斜插版（採用）改成立起來印
    # （夾塊那端貼床、舌片朝上）：出線缺口頂是 11 mm 的橋（49.5）、壓條朝下的小台階（37 × 0.4 ≈ 14.8）、
    # 兩個夾緊螺絲孔變成橫孔（孔頂合計約 96），量到 160.3
    "servo_cap": 170.0,
    # 底盤：M4 長槽的頂約 183＋支撐座螺絲的 Ø6.5 沉頭頂每顆約 24（2026-12-12 從 4 顆變 6 顆，約 96 → 145）。
    # 2026-12-13 車頭平台在長槽上方那段的底面（22 × 178 mm 的橋）不算在這裡，另外由 test_front_deck.py 檢查它兩端都有架住；
    # 扣掉橋量到 326.9。2026-12-17 第二輪試做：導輪板內側淺槽的頂（2.6 mm 深、21.6 mm 長，兩端和外側都接著，
    # 短懸空）和前牆的 M3 橫孔頂，量到 401.0
    "chassis": 420.0,
    # 支撐座：底面 Ø4 熱熔螺母孔的頂每個約 12.6（2026-12-12 從 4 個變 6 個，約 50 → 75）
    "saddle": 90.0,
    # 拆腿版：#213 為了翼板耳片的水平孔調到 120；耳片拿掉、第三顆改成垂直孔（2026-12-12）後回到 90
    # 2026-12-12 支撐座整塊加寬、裡面空心：空腔頂是 50° 斜屋頂，不算懸空；多的是第三顆螺絲管子的
    # Ø7 孔頂（環形，每邊約 29）兩個，約 75 → 135。2026-12-13 管子拿掉，量到 74.9（底面 6 個熱熔螺母孔的頂）
    "saddle_legless": 90.0,
    # 骨盆架：舵盤孔、沉頭的頂。2026-12-12 第三顆螺絲直接鎖進立柱底面：列印時（立柱外側面朝下）
    # 螺母孔 Ø4 × 6 和上面的讓位孔 Ø3.4 × 8 是橫孔，孔頂合計約 12（約 260 → 272），小孔不用支撐。
    # 同一天底座加寬、前後兩隻腳的螺絲頭沉頭槽 Ø7 穿過斜撐（列印時也是橫孔），孔頂再約 39（約 272 → 311）
    # 2026-12-13 第三顆拿掉（立柱底面的螺母孔和讓位孔沒了），量到 218.9（改之前實際是 248.4，上面的累計估得偏高）
    "hip_bracket": 240.0,
}


@pytest.mark.parametrize("key", KEYS)
def test_overhangs_need_no_support(parts, key):
    tm = to_trimesh(parts[key].printable())
    c, nz, a = tm.triangles_center, tm.face_normals[:, 2], tm.area_faces
    on_bed = (np.abs(c[:, 2]) < 0.05) & (nz < -0.99)
    over = (nz < -np.cos(np.radians(45))) & ~on_bed
    if key == "chassis":
        over &= ~deck_bridge_faces(parts[key], tm)
    assert a[over].sum() <= OVERHANG_BUDGET_MM2[key]


def deck_bridge_faces(part, tm):
    """底盤列印方向裡，車頭平台在長槽上方那段的底面（水平、朝下、整個三角形都在橋的範圍裡）。"""
    x0, _, z0, x1, _, _ = part.solid.bounding_box()
    bx0, bx1 = front_deck_bridge()
    tri = tm.triangles + np.array([(x0 + x1) / 2, 0.0, z0])  # 轉回車座標（底盤不翻面，只平移）
    return (
        (tm.face_normals[:, 2] < -0.99)
        & np.all(np.abs(tri[:, :, 2] - P.FRONT_DECK_Z0) < 0.01, axis=1)
        & np.all((tri[:, :, 0] >= bx0 - 0.01) & (tri[:, :, 0] <= bx1 + 0.01), axis=1)
        & np.all(np.abs(tri[:, :, 1]) <= P.IDLER_PLATE_Y0 + 0.01, axis=1)
    )


def test_drive_sprocket_web_bridge_is_the_only_big_overhang(parts):
    """驅動鏈輪翻過來印：最大的懸空是腹板在中空處的橋（直徑 2 × RIM_IN_R），不是外圈的懸臂。"""
    tm = to_trimesh(parts["drive_sprocket"].printable())
    c, nz = tm.triangles_center, tm.face_normals[:, 2]
    big = (nz < -0.99) & (c[:, 2] > 0.05)
    r = np.hypot(c[big, 0], c[big, 1])
    zs = c[big, 2]
    web = np.isclose(zs, zs.min(), atol=0.05)
    assert r[web].max() <= P.RIM_IN_R + 0.01
