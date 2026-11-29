"""麥克風卡住時的恢復規則（純邏輯；時間是假的）。情境來自 2026-11-27／28／29 三次「開機後麥克風沒有聲音」。"""

from duck_audio import mic_health as mh
from duck_audio.mic_health import MicHealth


def frames(h, t0, seconds, step=0.02):
    changed = False
    t = t0
    while t < t0 + seconds:
        changed |= h.on_frame(t)
        t += step
    return t, changed


def test_normal_start_never_raises_an_alert():
    h = MicHealth()
    assert h.before_open(0.0, True, 500) == "open"
    assert h.state == "starting" and h.alert is None
    t, changed = frames(h, 0.1, mh.HEALTHY_AFTER_S + 0.1)
    assert changed and h.state == "ok" and h.alert is None and h.reboots_total == 0


def test_known_bad_firmware_mode_reboots_before_opening():
    """11-29：開機後收音封包間隔 125 µs（正常 500）→ 不必等卡住，直接重開晶片。"""
    h = MicHealth()
    assert h.before_open(0.0, True, 125) == "reboot"
    assert h.state == "recovering" and "125" in h.alert
    assert h.before_open(3.0, True, 500) == "open"  # 重開後正常
    t, _ = frames(h, 3.1, mh.HEALTHY_AFTER_S + 0.1)
    assert h.state == "ok" and h.alert is None and h.reboots == 0 and h.reboots_total == 1


def test_stall_reopens_first_then_reboots():
    h = MicHealth()
    h.before_open(0.0, True, 500)
    assert h.on_stall(3.0, "3 秒內只收到 60 bytes") == "reopen"
    assert h.state == "recovering" and "60 bytes" in h.alert
    assert h.before_open(3.1, True, 500) == "open"
    assert h.on_stall(6.1, "3 秒內只收到 0 bytes") == "reboot"
    assert h.reboots == 1


def test_gives_up_after_quick_reboots_and_says_so_then_retries_slowly():
    h = MicHealth()
    t = 0.0
    for i in range(mh.MAX_QUICK_REBOOTS):
        assert h.before_open(t, True, 125) == "reboot"
        t += 5
    assert h.before_open(t, True, 125) == "wait"
    assert h.state == "silent" and "拔插" in h.alert
    assert h.before_open(t + 60, True, 125) == "wait"  # 不會一直讓 USB 掉線
    assert h.before_open(t + mh.SLOW_RETRY_S + 1, True, 125) == "reboot"  # 很久以後再試一次


def test_silent_state_clears_only_after_steady_data():
    h = MicHealth()
    for i in range(mh.MAX_QUICK_REBOOTS + 1):
        h.before_open(i * 5.0, True, 125)
    assert h.state == "silent"
    h.before_open(1000.0, True, 500)
    assert h.on_frame(1000.0) is False and h.state == "silent"  # 一框不算
    frames(h, 1000.0, mh.HEALTHY_AFTER_S + 0.1)
    assert h.state == "ok" and h.reboots == 0


def test_partial_data_then_stall_resets_the_healthy_timer():
    h = MicHealth()
    h.before_open(0.0, True, 500)
    frames(h, 0.0, 2.0)
    h.on_stall(5.0, "卡住")
    h.before_open(5.1, True, 500)
    frames(h, 5.1, 2.0)
    assert h.state == "recovering"  # 2 秒的資料不夠


def test_absent_device_is_reported_and_nothing_is_rebooted():
    h = MicHealth()
    assert h.before_open(0.0, False, None) == "wait"
    assert h.state == "absent" and "沒有插上" in h.alert and h.reboots_total == 0
    assert h.before_open(10.0, True, 500) == "open" and h.state == "starting"


def test_not_an_xvf_device_opens_normally():
    h = MicHealth()
    assert h.before_open(0.0, None, None) == "open"


def test_disabled_clears_alert():
    h = MicHealth()
    h.before_open(0.0, True, 125)
    h.disabled(1.0)
    assert h.state == "off" and h.alert is None


def test_reboot_failure_is_reported():
    h = MicHealth()
    h.before_open(0.0, True, 125)
    h.on_reboot_failed(1.0, "開不了 /dev/bus/usb/001/003")
    assert "重開麥克風失敗" in h.alert
