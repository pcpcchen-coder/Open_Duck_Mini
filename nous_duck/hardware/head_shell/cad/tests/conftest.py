import sys
from pathlib import Path

import pytest

CAD_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CAD_DIR))

from head_cad.build import build  # noqa: E402


@pytest.fixture(scope="session")
def result():
    return build()


@pytest.fixture(scope="session")
def solids(result):
    """頭殼座標的全部列印件（數量 > 1 的插件各自放到實際位置）。"""
    from head_cad.parts import build_eye_clamp, build_mic_pad, eye_centers, mic_pad_xy

    out = {p.key: p.solid for p in result.parts}
    ry, rz = eye_centers()[1]
    out["eye_clamp_2"] = build_eye_clamp(ry, rz)
    for i, (x, y) in enumerate(mic_pad_xy()[1:], start=2):
        out[f"mic_pad_{i}"] = build_mic_pad(x, y)
    return out
