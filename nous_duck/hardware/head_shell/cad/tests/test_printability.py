"""每個零件都是封閉實體、放得進列印範圍，而且 repo 裡的 STL 和程式產生的一致。"""

import numpy as np
import pytest
import trimesh

from head_cad import params as P
from head_cad.build import OUT_DIR
from head_cad.geom import to_trimesh

PART_KEYS = ["head_body", "head_front_panel", "head_rear_hatch", "eye_clamp", "cam_clamp", "mic_pad", "spk_cradle"]


def test_part_list(result):
    assert [p.key for p in result.parts] == PART_KEYS


@pytest.mark.parametrize("key", PART_KEYS)
def test_part_is_closed_solid_and_fits_bed(result, key):
    part = next(p for p in result.parts if p.key == key)
    assert part.solid.status().name == "NoError"
    pm = part.printable()
    tm = to_trimesh(pm)
    assert tm.is_watertight and tm.is_volume
    x0, y0, z0, x1, y1, z1 = pm.bounding_box()
    assert z0 == pytest.approx(0.0, abs=1e-6)
    for size in (x1 - x0, y1 - y0, z1 - z0):
        assert size <= P.BED - 10, f"{key} 超過列印範圍：{size:.1f} mm"


@pytest.mark.parametrize("key", PART_KEYS)
def test_part_is_one_piece(result, key):
    part = next(p for p in result.parts if p.key == key)
    assert len(part.solid.decompose()) == 1, f"{key} 有浮空的碎塊"


def test_tpu_parts_are_tpu(result):
    mats = {p.key: p.material for p in result.parts}
    assert {k for k, v in mats.items() if v == "TPU"} == {"eye_clamp", "cam_clamp", "mic_pad", "spk_cradle"}


@pytest.mark.parametrize("key", PART_KEYS)
def test_committed_stl_matches_generator(result, key):
    """repo 裡的 STL 要跟程式重新產生的一樣（改了參數卻忘了重新輸出，會在這裡抓到）。"""
    path = OUT_DIR / f"{key}.stl"
    assert path.exists(), f"缺少 {path}，請執行 python -m head_cad"
    committed = trimesh.load(path, force="mesh")
    fresh = next(p for p in result.parts if p.key == key).printable()
    assert committed.volume == pytest.approx(fresh.volume(), rel=1e-4)
    assert np.allclose(committed.bounds.flatten(), np.array(fresh.bounding_box()).reshape(2, 3).flatten(), atol=1e-3)


def _close(a, b, path="") -> None:
    """數字允許 ±1（四捨五入到整數或 0.1 的值在不同平台可能差一位）；其他要完全一樣。"""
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
    import json

    committed = json.loads((OUT_DIR / "parts.json").read_text(encoding="utf-8"))
    _close(committed, json.loads(json.dumps(result.summary, ensure_ascii=False)))


def test_side_ribs_present(result):
    """側牆內側有肋條（2026-11-30 平牆試印被折斷）：每條肋在牆內側往內至少 RIB_DEPTH_BOT。"""
    from head_cad.parts import _side_wall_at

    body = next(p for p in result.parts if p.key == "head_body").solid
    for x in P.RIB_XS:
        for side in (1, -1):
            pt, _, n = _side_wall_at(x, side)
            probe = pt + n * (P.RIB_DEPTH_BOT * 0.5)
            from head_cad.geom import box

            z = (P.SHEET_Z1 + P.ROOF_IN) / 2
            cube = box(probe[0] - 0.3, probe[0] + 0.3, probe[1] - 0.3, probe[1] + 0.3, z - 0.3, z + 0.3)
            assert (body ^ cube).volume() > 0.1, f"x={x} side={side} 沒有肋條"
