"""記憶的開關（設定頁 memory.use／memory.write → hello.memory，2027-01-01）。

對手是測試自己組的訊息（假的 Nous，mock）；身體是 MockBody（mock）。只到單元測試層級：真的 Nous 還沒有這一段。
"""
import pytest
from conftest import make_harness

USE, WRITE = "memory.use", "memory.write"


def hellos(h):
    return [m for m in h.sent if m["type"] == "hello"]


def nous_hello(h, **extra):
    h.raw({"type": "hello", "role": "nous", "software": "test-nous", "mock": True, **extra})


def test_on_by_default_and_sent_in_hello():
    h = make_harness()
    assert hellos(h)[0]["memory"] == {"use": True, "write": True}
    applied = h.core.settings_applied()
    assert applied[USE] is True and applied[WRITE] is True


def test_change_resends_hello_within_a_second():
    h = make_harness()
    n = len(hellos(h))
    assert h.core.apply_settings({USE: False})[USE] is False
    h.run(1.2)
    assert len(hellos(h)) == n + 1 and hellos(h)[-1]["memory"] == {"use": False, "write": True}
    h.run(1.2)
    assert len(hellos(h)) == n + 1  # 沒變就不重送
    h.core.apply_settings({USE: "on", WRITE: None})  # 型別不對：維持原本的
    assert h.core.memory == {"use": False, "write": True}


def test_reconnect_carries_the_setting():
    h = make_harness(connect=False)
    h.core.apply_settings({WRITE: False})
    assert "Nous 沒有連上" in h.core.settings_inactive()[WRITE] and "「關」" in h.core.settings_inactive()[WRITE]
    assert h.open()[0]["memory"] == {"use": True, "write": False}


def test_off_counts_only_when_nous_reports_it():
    h = make_harness()
    h.core.apply_settings({USE: False, WRITE: False})
    assert "還沒收到 Nous 的 hello" in h.core.settings_inactive()[USE]
    nous_hello(h)  # 沒帶 memory＝舊版 Nous：關了也沒用，要照實說
    assert "舊版" in h.core.settings_inactive()[USE] and "不會有作用" in h.core.settings_inactive()[USE]
    nous_hello(h, memory={"use": True, "write": True, "status": "ready"})
    assert "Nous 回報現在是「開」" in h.core.settings_inactive()[USE]
    nous_hello(h, memory={"use": False, "write": False, "status": "no_layer"})  # 關著就是生效，能不能用不重要
    assert not {USE, WRITE} & set(h.core.settings_inactive())


@pytest.mark.parametrize("status, why", [
    ("no_layer", "還沒有記憶功能"), ("route_off", "NOUS_DUCK_MEMORY=off"), ("not_setup", "還沒設定"), ("disabled", "總開關關著"),
    ("no_account", "還沒登入"), ("no_consent", "還沒同意"), ("route_disabled", "語音路徑"), ("unavailable", "打不開"), ("added_later", "沒有說明原因"), (None, "沒有說明原因"),
])
def test_on_but_not_usable_says_why(status, why):
    h = make_harness()
    nous_hello(h, memory={"use": True, "write": True, **({"status": status} if status else {})})
    inactive = h.core.settings_inactive()
    assert why in inactive[USE] and why in inactive[WRITE]


def test_ready_is_effective_and_write_follows_use():
    h = make_harness()
    nous_hello(h, memory={"use": True, "write": True, "status": "ready"})
    assert not {USE, WRITE} & set(h.core.settings_inactive())
    h.core.apply_settings({USE: False})
    nous_hello(h, memory={"use": False, "write": True, "status": "ready"})
    inactive = h.core.settings_inactive()
    assert USE not in inactive and "「在鴨子旁邊使用記憶」關著" in inactive[WRITE]
