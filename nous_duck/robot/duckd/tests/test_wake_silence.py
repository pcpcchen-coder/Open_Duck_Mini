"""喚醒後等你開口的時間（設定頁 audio.wake_silence_s → hello.wake_silence_s，2026-12-04）。

對手是測試自己組的訊息（假的 Nous，mock）；身體是 MockBody（mock）。只到單元測試層級。
"""
from conftest import make_harness


def hellos(h):
    return [m for m in h.sent if m["type"] == "hello"]


def nous_hello(h, **extra):
    h.raw({"type": "hello", "role": "nous", "software": "test-nous", "mock": True, **extra})


def test_hello_carries_default_and_reports_applied_value():
    h = make_harness()
    assert hellos(h)[0]["wake_silence_s"] == 10
    assert h.core.settings_applied()["audio.wake_silence_s"] == 10


def test_change_resends_hello_within_a_second_and_clamps():
    h = make_harness()
    n = len(hellos(h))
    assert h.core.apply_settings({"audio.wake_silence_s": 25})["audio.wake_silence_s"] == 25
    h.run(1.2)
    assert len(hellos(h)) == n + 1 and hellos(h)[-1]["wake_silence_s"] == 25
    h.run(1.2)
    assert len(hellos(h)) == n + 1  # 沒變就不重送
    assert h.core.apply_settings({"audio.wake_silence_s": 600})["audio.wake_silence_s"] == 60
    assert h.core.apply_settings({"audio.wake_silence_s": True})["audio.wake_silence_s"] == 60  # bool 不算數字


def test_effective_only_when_nous_reports_the_same_value():
    h = make_harness()
    h.core.apply_settings({"audio.wake_silence_s": 30})
    assert "還沒收到 Nous 的 hello" in h.core.settings_inactive()["audio.wake_silence_s"]
    nous_hello(h)  # 沒帶 wake_silence_s＝舊版 Nous
    assert "舊版" in h.core.settings_inactive()["audio.wake_silence_s"]
    nous_hello(h, wake_silence_s=10)
    assert "Nous 回報現在用 10 秒" in h.core.settings_inactive()["audio.wake_silence_s"]
    nous_hello(h, wake_silence_s=30)
    assert "audio.wake_silence_s" not in h.core.settings_inactive()


def test_not_connected_is_reported_honestly():
    h = make_harness(connect=False)
    assert "Nous 沒有連上" in h.core.settings_inactive()["audio.wake_silence_s"]
