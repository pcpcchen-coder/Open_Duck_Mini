import sys
from pathlib import Path

import pytest

CAD_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CAD_DIR))

from box_cad.build import build  # noqa: E402


from box_cad.variant import VARIANTS, rear_shift  # noqa: E402

_CACHE = {}


@pytest.fixture(scope="session", params=list(VARIANTS), ids=lambda s: s or "base")
def result(request):
    if request.param not in _CACHE:
        _CACHE[request.param] = build(request.param)
    r = _CACHE[request.param]
    with rear_shift(r.shift, r.gap):  # 測試裡呼叫 parts 的函式時，用同一個版本的參數
        yield r


@pytest.fixture(scope="session")
def solids(result):
    return {p.key: p.solid for p in result.parts}
