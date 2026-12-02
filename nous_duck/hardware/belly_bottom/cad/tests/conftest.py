import sys
from pathlib import Path

import pytest

CAD_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CAD_DIR))

from belly_cad.build import build  # noqa: E402
from belly_cad.variant import VARIANTS, widen  # noqa: E402

_CACHE = {}


@pytest.fixture(scope="session", params=list(VARIANTS), ids=lambda s: s or "base")
def result(request):
    if request.param not in _CACHE:
        _CACHE[request.param] = build(request.param)
    r = _CACHE[request.param]
    with widen(r.widen):
        yield r


@pytest.fixture(scope="session")
def body(result):
    return result.parts[0].solid
