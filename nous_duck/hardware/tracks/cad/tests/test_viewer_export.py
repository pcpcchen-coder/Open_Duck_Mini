"""舵機控制台拆腿履帶版 3D 用的擺放資料（`stl/legless_assembly.json`）：和程式一致、套到 STL 上和 `placed()` 一樣。"""

import json

import numpy as np
import pytest
import trimesh

from tracks_cad.build import OUT_DIR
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
    """repo 裡的列印方向 STL 套上矩陣，外框要和 parts.py 擺到車上的一樣（左右各一個的零件兩個都比）。"""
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


def test_hip_roll_anchors_symmetric(committed):
    left, right = committed["hip_roll"]["left"]["anchor_mm"], committed["hip_roll"]["right"]["anchor_mm"]
    assert left[0] == pytest.approx(right[0]) and left[2] == pytest.approx(right[2])
    assert left[1] == pytest.approx(-right[1]) and left[1] > 0
    assert committed["cut_bodies"] == ["left_roll_to_pitch_assembly", "right_roll_to_pitch_assembly"]
    assert "設計 v0" in committed["status"]
