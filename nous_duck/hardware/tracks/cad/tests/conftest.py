import sys
from pathlib import Path

import pytest

CAD_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CAD_DIR))

from tracks_cad.build import build  # noqa: E402
from tracks_cad.duck import load_duck  # noqa: E402


@pytest.fixture(scope="session")
def result():
    return build()


@pytest.fixture(scope="session")
def parts(result):
    return {p.key: p for p in result.parts}


@pytest.fixture(scope="session")
def duck():
    return load_duck()
