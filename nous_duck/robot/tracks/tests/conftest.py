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


@pytest.fixture(autouse=True)
def _no_machine_calibration(tmp_path, monkeypatch):
    """測試不讀這台機器的 ~/duck/tracks_calibration.json：預設指到一個不存在的檔（＝未校正）。"""
    from duck_tracks import calibration

    monkeypatch.setattr(calibration, "DEFAULT_PATH", tmp_path / "no_tracks_calibration.json")


@pytest.fixture(autouse=True)
def _no_machine_imu_calibration(tmp_path, monkeypatch):
    """測試不讀這台機器的 ~/duck/imu_calibration.json：預設指到一個不存在的檔（＝未校正、係數 1.0）。"""
    from duck_tracks import imu_calibration

    monkeypatch.setattr(imu_calibration, "DEFAULT_PATH", tmp_path / "no_imu_calibration.json")
