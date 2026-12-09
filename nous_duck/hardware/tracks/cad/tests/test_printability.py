"""每個零件：封閉實體、單一連通、放得進 X1C 列印範圍；repo 裡的 STL 與摘要和程式一致。"""

import json

import numpy as np
import pytest
import trimesh

from tracks_cad import params as P
from tracks_cad.build import OUT_DIR
from tracks_cad.geom import to_trimesh

KEYS = [
    "track_belt",
    "drive_sprocket",
    "idler_sprocket",
    "idler_spacer",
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
    assert len(pm.decompose()) == 1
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
