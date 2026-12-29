"""每次對話最長多久（設定頁 audio.max_call_min → hello.max_call_s，2026-12-29）。

對手是測試自己組的訊息（假的 Nous，mock）；身體是 MockBody（mock）。只到單元測試層級，沒有真的通話。
"""
import pytest
from conftest import make_harness
from test_wake_silence import hellos, nous_hello

from duckd.localctl import handle

KEY = "audio.max_call_min"


def test_default_is_ten_minutes_and_sent_in_seconds():
    h = make_harness()
    assert hellos(h)[0]["max_call_s"] == 600
    assert h.core.settings_applied()[KEY] == 10


def test_change_resends_hello_within_a_second():
    h = make_harness()
    n = len(hellos(h))
    assert h.core.apply_settings({KEY: 45})[KEY] == 45
    h.run(1.2)
    assert len(hellos(h)) == n + 1 and hellos(h)[-1]["max_call_s"] == 2700
    h.run(1.2)
    assert len(hellos(h)) == n + 1  # 沒變就不重送


@pytest.mark.parametrize("bad", [9, 61, 600, 12.5, "30", True, None, float("nan")])
def test_bad_values_are_ignored_not_clamped(bad):
    h = make_harness()
    h.core.apply_settings({KEY: 30})
    assert h.core.apply_settings({KEY: bad})[KEY] == 30


def test_a_file_without_the_setting_keeps_the_value(caplog):
    h = make_harness()
    h.core.apply_settings({KEY: 30})
    assert h.core.apply_settings({})[KEY] == 30 and "max_call_min" not in caplog.text


def test_effective_only_when_nous_reports_the_same_value():
    h = make_harness()
    h.core.apply_settings({KEY: 30})
    assert "還沒收到 Nous 的 hello" in h.core.settings_inactive()[KEY]
    nous_hello(h)  # 沒帶 max_call_s＝舊版 Nous
    assert "舊版" in h.core.settings_inactive()[KEY]
    nous_hello(h, max_call_s=600)
    assert "Nous 回報現在用 10 分鐘" in h.core.settings_inactive()[KEY]
    nous_hello(h, max_call_s=1800)
    assert KEY not in h.core.settings_inactive()
    assert handle(h.core, None, {"cmd": "status"}, now=h.t)["max_call_s"] == {"sent": 1800, "nous": 1800}


def test_invalid_report_from_nous_is_not_taken_as_applied():
    h = make_harness()
    nous_hello(h, max_call_s=630)  # 不是 60 的倍數：整則 hello 不合格，不採用
    assert KEY in h.core.settings_inactive() and h.core.peer is None


def test_not_connected_is_reported_honestly():
    h = make_harness(connect=False)
    assert "Nous 沒有連上" in h.core.settings_inactive()[KEY]
