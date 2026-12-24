"""快沒電預警（2026-12-05）：過濾後的舵機電壓、遲滯與持續時間；眼睛定時插播 low_battery，不打斷對話；音效提示。

身體是 MockBody（mock），電壓是測試直接設的數字，沒有真的放電。只到單元測試層級。
"""
import pytest
from conftest import make_harness

from duckd.body import MockBody
from duckd.battery_watch import HYSTERESIS_V, SUSTAIN_S, BatteryNotifier, BatteryWatch
from duckd.eyes_out import EyesOutput


class SpyEyes(EyesOutput):
    """真的眼睛渲染（不接螢幕），另外記下 duckd 叫了幾次插播。"""

    def __init__(self):
        super().__init__(None)
        self.alerts = []

    def show_alert(self, name, seconds):
        self.alerts.append((name, seconds))
        super().show_alert(name, seconds)


class FakeVoice:
    def __init__(self):
        self.cues = []

    def expression_sound(self, sound, expression, cause):
        self.cues.append((sound, expression, cause))
        return True

    def presence(self, state, now):
        pass


def feed(w, t0, seconds, v, step=0.5, fault=False):
    t = t0
    while t < t0 + seconds:
        w.update(t, v, fault)
        t += step
    return t


# ------------------------------------------------------------ BatteryWatch
def test_needs_sustained_low_filtered_voltage():
    w = BatteryWatch(7.2)
    t = feed(w, 0.0, 20.0, 7.9)
    t = feed(w, t, SUSTAIN_S - 5, 7.1)
    assert w.level == "ok"  # 還沒持續 30 秒（中位數窗 10 秒，換算後也還不到）
    t = feed(w, t, 20.0, 7.1)
    assert w.level == "warn"


def test_brief_sag_under_load_does_not_trigger():
    w = BatteryWatch(7.2)
    t = 0.0
    for _ in range(200):  # 每 10 筆有 3 筆是出力瞬間壓降到 6.9 V
        for v in (7.5, 6.9, 7.5, 7.5, 6.9, 7.5, 7.5, 6.9, 7.5, 7.5):
            w.update(t, v)
            t += 0.5
    assert w.level == "ok" and w.filtered_v == pytest.approx(7.5)


def test_hysteresis_and_sustain_to_clear():
    w = BatteryWatch(7.2)
    t = feed(w, 0.0, 60.0, 7.0)
    assert w.level == "warn"
    t = feed(w, t, 60.0, 7.25)  # 回到門檻以上但沒超過遲滯
    assert w.level == "warn"
    t = feed(w, t, 15.0, 7.2 + HYSTERESIS_V + 0.05)
    assert w.level == "warn"  # 還沒持續 30 秒
    feed(w, t, 60.0, 7.2 + HYSTERESIS_V + 0.05)
    assert w.level == "ok"


def test_low_voltage_fault_is_critical_at_once_and_latches_without_readings():
    w = BatteryWatch(7.2)
    feed(w, 0.0, 5.0, 6.5, fault=True)
    assert w.level == "critical"
    t = feed(w, 5.0, 600.0, None)  # 頭放下、放開匯流排：讀不到
    assert w.level == "critical" and w.status(t)["reading_age_s"] > 500


def test_no_readings_never_trigger():
    w = BatteryWatch(7.2)
    feed(w, 0.0, 600.0, None)
    assert w.level == "ok" and w.filtered_v is None


def test_warn_line_is_clamped_above_safety_line():
    w = BatteryWatch()
    assert w.set_warn_v(6.0) == 6.8 and w.set_warn_v(9.0) == 7.8


# ------------------------------------------------------------ duckd：眼睛插播與音效
def rig():
    eyes, voice = SpyEyes(), FakeVoice()
    h = make_harness(eyes=eyes, voice=voice)
    return h, eyes, voice


def test_warn_shows_periodically_and_cues_sound_once():
    h, eyes, voice = rig()
    h.body.voltage_v = 7.0
    h.run(45.0)
    assert h.core.battery.level == "warn"
    assert eyes.alerts and eyes.alerts[0] == ("low_battery", 5.0)
    n = len(eyes.alerts)
    h.run(125.0)
    assert len(eyes.alerts) == n + 2  # 每 60 秒一次
    assert voice.cues == [("battery_low", "low_battery", "low_battery")]  # 只有升級時提示；播不播由 duck-voice 決定


def test_warn_does_not_interrupt_conversation_and_yields_when_listening():
    h, eyes, voice = rig()
    h.body.voltage_v = 7.0
    h.run(45.0)
    assert eyes.alert == "low_battery"
    h.heartbeat()
    h.cmd("presence", {"state": "listening"})
    h.run(0.2)
    assert eyes.alert is None  # 開始聽了：馬上讓出來
    n = len(eyes.alerts)
    for _ in range(30):  # 對話中持續 150 秒
        h.heartbeat()
        h.cmd("presence", {"state": "thinking"})
        h.run(5.0)
    assert len(eyes.alerts) == n


def test_critical_shows_during_thinking_but_not_speaking():
    h, eyes, voice = rig()
    h.body.voltage_v = 6.5
    h.core.battery._critical.on = True  # 等同 duckd 已經因低電壓擋下動作（MockBody 不會回報 low_voltage）
    h.heartbeat()
    h.cmd("presence", {"state": "thinking"})
    h.run(0.2)
    assert eyes.alert == "low_battery"
    h.heartbeat()
    h.cmd("presence", {"state": "speaking"})
    h.run(0.2)
    assert eyes.alert is None


def test_switch_off_shows_nothing_and_back_to_ok_clears():
    h, eyes, voice = rig()
    h.core.apply_settings({"features.low_battery_alert": False})
    h.body.voltage_v = 7.0
    h.run(45.0)
    assert h.core.battery.level == "warn" and eyes.alerts == []
    h.core.apply_settings({"features.low_battery_alert": True})
    h.run(0.2)
    assert eyes.alert == "low_battery"
    h.body.voltage_v = 8.2  # 充電了
    h.run(45.0)
    assert h.core.battery.level == "ok" and eyes.alert is None


def test_settings_applied_and_inactive_reason():
    h, eyes, voice = rig()
    assert h.core.apply_settings({"eyes.low_battery_warn_v": 7.4})["eyes.low_battery_warn_v"] == 7.4
    assert h.core.apply_settings({"eyes.low_battery_warn_v": 6.0})["eyes.low_battery_warn_v"] == 6.8  # 不能低過 6.8
    h.core.apply_settings({"features.low_battery_alert": True})
    h.body.voltage_v = None
    h.run(1.0)
    assert "讀不到舵機電壓" in h.core.settings_inactive()["features.low_battery_alert"]


def test_eyes_alert_overrides_then_expires_back_to_what_was_shown():
    import time
    eyes = EyesOutput(None)
    eyes.set_base("neutral")
    eyes.express("happy", 30.0)
    eyes.show_alert("low_battery", 0.05)
    assert eyes.expression == "low_battery"  # 眼睛子行程的快照也用同一個 _current()
    time.sleep(0.1)
    assert eyes.expression == "happy" and eyes.alert is None  # 不永久蓋掉其他表情


# ------------------------------------------------------------ 通知 Nous：duck-link 事件 battery_low
def low_events(h):
    return [m for m in h.sent if m.get("type") == "event" and m.get("event") == "battery_low"]


def go(h, seconds, volts):
    h.body.voltage_v = volts
    for _ in range(round(seconds / 5)):
        if h.core.connected:
            h.heartbeat()
        h.run(5.0)


def test_event_once_per_escalation_with_honest_data():
    h = make_harness()
    go(h, 20, 7.9)
    go(h, 120, 7.0)
    (e,) = low_events(h)
    d = e["data"]
    assert (d["level"], d["voltage_v"], d["threshold_v"], d["source"]) == ("warn", 7.0, 7.2, "servo_bus")
    assert d["reading_age_s"] <= 5.0
    go(h, 120, 6.5)
    assert [x["data"]["level"] for x in low_events(h)] == ["warn", "critical"]
    assert low_events(h)[1]["data"]["threshold_v"] == 6.6


def test_event_again_only_after_real_recovery():
    h = make_harness()
    go(h, 20, 7.9)
    go(h, 60, 7.0)
    go(h, 60, 7.25)  # 沒超過遲滯，不算回升
    go(h, 60, 7.0)
    assert len(low_events(h)) == 1
    go(h, 90, 7.9)
    assert len(low_events(h)) == 1  # 回升不送
    go(h, 60, 7.0)
    assert len(low_events(h)) == 2


def test_no_event_when_already_low_at_startup_but_state_says_so():
    body = MockBody()
    body.voltage_v = 7.0
    h = make_harness(body=body)
    go(h, 120, 7.0)
    assert not low_events(h) and h.core.state_fields()["battery"]["alert_level"] == "warn"
    go(h, 60, 6.5)  # 之後更嚴重還是要說
    assert [x["data"]["level"] for x in low_events(h)] == ["critical"]


def test_event_while_disconnected_is_not_sent_late():
    h = make_harness(connect=False)
    go(h, 20, 7.9)
    go(h, 90, 7.0)
    assert h.core.battery.level == "warn"
    h.open()
    go(h, 30, 7.0)
    assert not low_events(h) and not any(m.get("event") == "battery_low" for m in h.core._backlog)


def test_notifier_low_voltage_fault_after_healthy_start_is_critical():
    w, n = BatteryWatch(7.2), BatteryNotifier()
    out, t = [], 0.0
    for v, fault in [(7.9, False)] * 40 + [(6.4, True)] * 3 + [(None, False)] * 100:
        out.append(n.step(t, w, w.update(t, v, fault)))
        t += 0.5
    assert [x for x in out if x] == ["critical"]
