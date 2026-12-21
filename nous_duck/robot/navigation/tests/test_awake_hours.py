"""回到家抬不抬頭：讀 ADR-0031 的醒著時段設定（`head.awake_start`／`head.awake_end`）。

導航不 import duck_settings／duckd，照同樣的規則用標準函式庫讀 settings.json；讀不到用預設 06:00～23:00；
Pi 沒對時（不知道幾點）當成休息時段（不抬）。單元測試，設定檔是臨時資料夾裡的 fixture。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from duck_nav import runner as R

SCHEMA = Path(__file__).resolve().parents[2] / "settings" / "duck_settings" / "schema.py"


def _write(d: Path, values: dict | None, raw: str | None = None) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    (d / "settings.json").write_text(raw if raw is not None else json.dumps({"schema_version": 1, "values": values}),
                                     encoding="utf-8")
    return d


def test_defaults_match_settings_schema():
    """預設值和設定頁的 schema 一致（只讀原始碼對字串，不 import）。"""
    src = SCHEMA.read_text(encoding="utf-8")
    for key, default in zip(R.AWAKE_KEYS, R.AWAKE_DEFAULT):
        m = re.search(r'Setting\("' + re.escape(key) + r'"[^)]*?"time",\s*"(\d\d:\d\d)"', src)
        assert m and m.group(1) == default, key


def test_missing_file_uses_default(tmp_path):
    assert R.awake_window(tmp_path / "nope") == {"start": 360, "end": 1380, "source": "default"}


def test_reads_settings(tmp_path):
    d = _write(tmp_path / "s", {"head.awake_start": "07:30", "head.awake_end": "22:15"})
    assert R.awake_window(d) == {"start": 450, "end": 1335, "source": "settings"}


def test_partial_and_bad_values_fall_back_per_key(tmp_path):
    d = _write(tmp_path / "s", {"head.awake_start": "25:00", "head.awake_end": "21:00"})
    assert R.awake_window(d) == {"start": 360, "end": 1260, "source": "settings"}


@pytest.mark.parametrize("raw", ["{not json", "[]", json.dumps({"values": "x"})])
def test_broken_file_uses_default(tmp_path, raw):
    assert R.awake_window(_write(tmp_path / "s", None, raw))["source"] == "default"


def test_env_var_dir(tmp_path, monkeypatch):
    d = _write(tmp_path / "env", {"head.awake_start": "08:00"})
    monkeypatch.setenv("DUCK_SETTINGS_DIR", str(d))
    assert R.awake_window()["start"] == 480


@pytest.mark.parametrize("minute,awake", [(5 * 60 + 59, False), (6 * 60, True), (22 * 60 + 59, True), (23 * 60, False)])
def test_default_window_edges(tmp_path, minute, awake):
    assert R.home_rise("auto", minute=minute, settings_dir=tmp_path) is awake


def test_cross_midnight_and_empty_window(tmp_path):
    night_owl = _write(tmp_path / "a", {"head.awake_start": "20:00", "head.awake_end": "02:00"})
    assert R.home_rise("auto", minute=60, settings_dir=night_owl) is True
    assert R.home_rise("auto", minute=12 * 60, settings_dir=night_owl) is False
    never = _write(tmp_path / "b", {"head.awake_start": "09:00", "head.awake_end": "09:00"})
    assert R.home_rise("auto", minute=12 * 60, settings_dir=never) is False  # 兩個一樣＝沒有醒著時段


@pytest.mark.parametrize("synced", [False, None])
def test_unsynced_clock_is_rest(tmp_path, synced):
    """不知道現在幾點（沒對時或問不到）：當成休息時段，回到家不抬頭。"""
    assert R.home_rise("auto", settings_dir=tmp_path, synced=lambda: synced) is False


def test_synced_clock_uses_local_time(tmp_path, monkeypatch):
    import time as _t

    monkeypatch.setattr(R.time, "localtime", lambda *a: _t.struct_time((2026, 12, 21, 14, 30, 0, 0, 355, 0)))
    assert R.home_rise("auto", settings_dir=tmp_path, synced=lambda: True) is True
    monkeypatch.setattr(R.time, "localtime", lambda *a: _t.struct_time((2026, 12, 21, 23, 30, 0, 0, 355, 0)))
    assert R.home_rise("auto", settings_dir=tmp_path, synced=lambda: True) is False


def test_yes_no_ignore_clock(tmp_path):
    assert R.home_rise("yes", settings_dir=tmp_path, synced=lambda: None) is True
    assert R.home_rise("no", settings_dir=tmp_path, synced=lambda: True) is False
