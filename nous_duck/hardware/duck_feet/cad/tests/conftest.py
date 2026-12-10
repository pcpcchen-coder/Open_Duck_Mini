import sys
from pathlib import Path

import pytest

CAD_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CAD_DIR))

from duck_feet_cad import feet as F  # noqa: E402


@pytest.fixture(scope="session", params=["petg", "tpu"])
def variant(request):
    return F.VARIANTS[request.param]


@pytest.fixture(scope="session")
def webs(variant):
    return {s: F.build_web(s, variant) for s in ("left", "right")}
