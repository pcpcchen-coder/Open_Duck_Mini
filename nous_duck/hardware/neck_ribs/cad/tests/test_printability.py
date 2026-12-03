"""封閉實體、單一連通、放得進列印範圍；repo 裡的 STL 與摘要和程式一致。"""

import json

import numpy as np
import pytest
import trimesh

from neck_cad import params as P
from neck_cad.build import OUT_DIR, SUFFIX
from neck_cad.geom import to_trimesh


def test_closed_one_piece_fits_bed(result):
    for p in result.parts:
        pm = p.printable()
        tm = to_trimesh(pm)
        assert tm.is_watertight and tm.is_volume, p.key
        assert len(pm.decompose()) == 1, p.key
        x0, y0, z0, x1, y1, z1 = pm.bounding_box()
        assert max(x1 - x0, y1 - y0, z1 - z0) <= P.BED - 10, p.key


def test_committed_stl_matches_generator(result):
    for p in result.parts:
        path = OUT_DIR / f"{p.key}{SUFFIX}.stl"
        assert path.exists(), f"缺少 {path}，請執行 python -m neck_cad"
        committed = trimesh.load(path, force="mesh")
        fresh = p.printable()
        assert committed.volume == pytest.approx(fresh.volume(), rel=1e-4), p.key
        assert np.allclose(committed.bounds.flatten(), np.array(fresh.bounding_box()).reshape(2, 3).flatten(), atol=1e-3), p.key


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
        assert abs(a - b) <= 0.2, f"{path}: {a} vs {b}"
    else:
        assert a == b, path


def test_committed_summary_matches_generator(result):
    committed = json.loads((OUT_DIR / "parts.json").read_text(encoding="utf-8"))
    _close(committed, json.loads(json.dumps(result.summary, ensure_ascii=False)))
