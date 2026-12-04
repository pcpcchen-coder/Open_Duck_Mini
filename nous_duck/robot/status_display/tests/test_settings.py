"""設定：內建預設和設定頁 schema 一致；讀得到設定檔的值；回報給設定頁；讀不到 duck_settings 時照常用預設。"""
import json
import sys

from duck_settings import schema

from duck_status_display.scheduler import DEFAULTS
from duck_status_display.settings_in import SERVICE, SettingsIn


def test_defaults_match_settings_schema():
    mine = {k: s.default for k, s in schema.BY_KEY.items() if k.startswith("status_display.")}
    assert mine == DEFAULTS
    for k in DEFAULTS:
        assert schema.BY_KEY[k].consumer == SERVICE and schema.BY_KEY[k].writable, k
    assert schema.BY_KEY["status_display.while_moving"].choices == (("off", "熄屏"), ("notice", "送一張「走路中」畫面"))


def test_reads_values_and_reports_applied(tmp_path):
    (tmp_path / "settings.json").write_text(json.dumps({"schema_version": 1, "revision": 3, "values": {
        "status_display.brightness": 70, "status_display.show_ip": False, "status_display.dwell_s": 99}}))
    s = SettingsIn(tmp_path)
    assert s.values["status_display.brightness"] == 70 and s.values["status_display.show_ip"] is False
    assert s.values["status_display.dwell_s"] == 8  # 超出範圍的值不用，退回預設
    s.report(alerts=["狀態螢幕沒有回應：測試"])
    rep = json.loads((tmp_path / "applied" / f"{SERVICE}.json").read_text())
    assert rep["values"]["status_display.brightness"] == 70 and rep["alerts"] == ["狀態螢幕沒有回應：測試"]
    assert not s.poll()
    (tmp_path / "settings.json").write_text(json.dumps({"schema_version": 1, "revision": 4, "values": {"status_display.enabled": False}}))
    assert s.poll() and s.values["status_display.enabled"] is False


def test_without_duck_settings_uses_defaults(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "duck_settings", None)
    monkeypatch.setitem(sys.modules, "duck_settings.reader", None)
    monkeypatch.setitem(sys.modules, "duck_settings.schema", None)
    s = SettingsIn(tmp_path)
    assert s.values == DEFAULTS and "預設" in s.note and not s.poll()
    s.report()  # 不會丟例外
