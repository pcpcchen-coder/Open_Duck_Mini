import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from duck_tracks import sim  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_shared_sim():
    """每個測試都用一組新的模擬舵機（CLI 在同一個行程裡共用 shared_link）。"""
    sim.reset_shared()
    yield
    sim.reset_shared()
