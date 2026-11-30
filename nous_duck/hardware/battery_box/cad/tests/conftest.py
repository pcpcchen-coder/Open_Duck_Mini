import sys
from pathlib import Path

import pytest

CAD_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CAD_DIR))

from box_cad.build import build  # noqa: E402


@pytest.fixture(scope="session")
def result():
    return build()


@pytest.fixture(scope="session")
def solids(result):
    return {p.key: p.solid for p in result.parts}
