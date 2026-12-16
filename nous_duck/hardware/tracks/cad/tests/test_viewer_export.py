"""舵機控制台拆腿履帶版 3D 用的擺放資料（`stl/legless_assembly.json`）：和程式一致、套到 STL 上和 `placed()` 一樣。"""

import json

import numpy as np
import pytest
import trimesh

from tracks_cad.build import OUT_DIR
from tracks_cad.geom import to_trimesh
from tracks_cad.viewer_export import OUT_NAME, export


@pytest.fixture(scope="module")
def fresh(result):
    return export(result.parts)


@pytest.fixture(scope="module")
def committed():
    path = OUT_DIR / OUT_NAME
    assert path.exists(), f"缺少 {path}，請執行 python -m tracks_cad"
    return json.loads(path.read_text(encoding="utf-8"))


def _close(a, b, path="", tol=1e-3):
    if isinstance(a, dict):
        assert a.keys() == b.keys(), path
        for k in a:
            _close(a[k], b[k], f"{path}.{k}", tol)
    elif isinstance(a, list):
        assert len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b)):
            _close(x, y, f"{path}[{i}]", tol)
    elif isinstance(a, (int, float)) and not isinstance(a, bool):
        assert abs(a - b) <= tol, f"{path}: {a} vs {b}"
    else:
        assert a == b, path


def test_committed_matches_generator(committed, fresh):
    _close(committed, json.loads(json.dumps(fresh, ensure_ascii=False)))


def test_matrices_reproduce_placed_parts(committed, parts):
    """repo 裡的列印方向 STL 套上矩陣，要和 parts.py 擺到車上的實體重合（左右各一個的零件兩個都比）。

    比的是幾何，不只外框：STL 每個頂點到 `placed()` 表面的距離都要 < 0.01 mm。2026-12-16 以前只比外框，
    繞 x 轉 180° 的件外框剛好不變，所以沒抓到舵機蓋、驅動鏈輪上下顛倒、內外對調（差到 10～12 mm）。
    """
    for entry in committed["parts"]:
        mesh = trimesh.load(OUT_DIR / entry["stl"], force="mesh")
        placed = parts[entry["key"]].placed()
        assert len(placed) == len(entry["matrices"]), entry["key"]
        for flat, solid in zip(entry["matrices"], placed):
            m = np.array(flat).reshape(4, 4)
            r = m[:3, :3]
            assert np.allclose(r.T @ r, np.eye(3), atol=1e-5), entry["key"]
            pts = mesh.vertices @ r.T + m[:3, 3]
            want = np.array(solid.bounding_box()).reshape(2, 3)
            assert np.allclose([pts.min(0), pts.max(0)], want, atol=1e-2), entry["key"]
            sample = pts[:: max(1, len(pts) // 3000)]
            _, d, _ = trimesh.proximity.closest_point(to_trimesh(solid), sample)
            assert d.max() < 1e-2, f"{entry['key']}：STL 套矩陣後離 placed() 最遠 {d.max():.2f} mm"


def test_servo_cap_features_in_place(committed, parts):
    """不對稱的特徵核對：舵機蓋的夾塊在內側、往下到後梁頂面 z 30；蓋板在舵機座頂上面。"""
    from tracks_cad import params as P
    from tracks_cad.parts import pod_box

    mesh = trimesh.load(OUT_DIR / "servo_cap.stl", force="mesh")
    entry = next(e for e in committed["parts"] if e["key"] == "servo_cap")
    m = np.array(entry["matrices"][0]).reshape(4, 4)  # 左邊
    pts = mesh.vertices @ m[:3, :3].T + m[:3, 3]
    z1 = pod_box()[5]
    low = pts[pts[:, 2] < z1 - 1.0]  # 夾塊（只有它伸到舵機座頂以下）
    assert len(low) and low[:, 2].min() == pytest.approx(P.CHASSIS_Z1, abs=1e-2)
    assert low[:, 1].max() < pod_box()[2]  # 在舵機座內牆以內（靠車子中心）
    assert pts[:, 2].max() > z1 + 1.0
    # 2026-12-16 斜插版（採用）：蓋子立起來印（繞 x 轉 90°）。舌片在外側最高、伸進擋板的溝
    from tracks_cad.parts import cap_tongue_box

    t = cap_tongue_box()
    assert pts[:, 1].max() == pytest.approx(t[3], abs=1e-2)
    assert pts[:, 2].max() == pytest.approx(t[5], abs=1e-2)


def test_hip_roll_anchors_symmetric(committed):
    left, right = committed["hip_roll"]["left"]["anchor_mm"], committed["hip_roll"]["right"]["anchor_mm"]
    assert left[0] == pytest.approx(right[0]) and left[2] == pytest.approx(right[2])
    assert left[1] == pytest.approx(-right[1]) and left[1] > 0
    assert committed["cut_bodies"] == ["left_roll_to_pitch_assembly", "right_roll_to_pitch_assembly"]
    assert "設計 v0" in committed["status"]
