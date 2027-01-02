"""休息時的低電壓通知與自動關機（使用者 2027-01-02；ADR-0012 補充）。

身體、電壓、插座與關機指令都是假的（mock）：沒有真的放電，也沒有真的關機。
"""
import argparse
import subprocess
import threading

import pytest
from conftest import make_harness

from duckd import auto_off, localctl
from duckd.auto_off import BUSY_MAX_S, NOTICE_S, AutoOff
from duckd.battery_watch import BatteryNotifier, BatteryWatch

OFF, LINE, WARN = "power.auto_off", "power.auto_off_volt", "eyes.low_battery_warn_v"
#: 2027-01-01 23:18～02:21 的紀錄（休息、沒在充電，每 3 分鐘一筆）；docs/validation/rest-battery-drain-2027-01-01.md
NIGHT = [v for v, n in ((7.4, 1), (7.3, 4), (7.25, 2), (7.2, 3), (7.15, 1), (7.1, 2), (7.05, 1), (7.0, 5), (6.9, 4), (6.8, 3),
                        (6.75, 1), (6.7, 3), (6.65, 1), (6.6, 3), (6.5, 3), (6.4, 3), (6.3, 2), (6.2, 2), (6.15, 2), (6.1, 1),
                        (6.05, 1), (6.0, 2), (5.9, 1), (5.8, 2), (5.7, 1), (5.0, 2), (4.9, 1), (4.8, 1), (4.75, 1), (4.7, 1),
                        (4.5, 1), (4.4, 1)) for _ in range(n)]


class FakeVoice:
    def __init__(self):
        self.cues = []

    def expression_sound(self, sound, expression, cause):
        self.cues.append(sound)
        return True

    def presence(self, state, now):
        pass


class Rig:
    def __init__(self, engage=False, fail=None, **kw):
        self.calls, self.fail = [], fail
        self.h = make_harness(engage=engage, **kw)
        self.core = self.h.core
        self.core.auto_off = AutoOff(self._off)
        self.core.settings_input = None
        self.plug = None
        self.core.dock.step = lambda *a, **k: setattr(self.core.dock, "charging", self.plug)
        self.run(0.1)

    def _off(self):
        self.calls.append(self.h.t)
        return self.fail

    def run(self, seconds):
        """跳著走：每秒一圈，中途照樣送心跳。"""
        end = self.h.t + seconds
        while self.h.t < end - 1e-9:
            if self.h.heartbeats and self.core.connected:
                self.h.heartbeat()
            self.h.tick()
            self.h.t += min(0.5, max(end - self.h.t, 0.02))
        for t in threading.enumerate():
            if t.name == "duckd-auto-off":
                t.join(2)

    def read(self, v, then=180):
        r = localctl.handle(self.core, None, {"cmd": "rest-voltage", "v": v}, now=self.h.t)
        self.run(then)
        return r

    def events(self):
        return [e["data"] for e in self.h.events("battery_low")]


# ------------------------------------------------------------ state.battery
def test_state_carries_the_rest_reading_only_while_relaxed():
    r = Rig()
    keys = {"rest_voltage_v", "rest_reading_age_s"}
    assert not keys & set(r.core._battery_fields())  # 還沒讀過：省略，不是 null
    r.read(6.93, then=60)
    b = r.core._battery_fields()
    assert b["rest_voltage_v"] == 6.93 and 59 <= b["rest_reading_age_s"] <= 61
    assert b["source"] == "none" and "voltage_v" not in b
    r.run(900)
    assert r.core._battery_fields()["rest_reading_age_s"] > 900  # 太舊照實帶
    r.core.bus_lent = {"reason": "test"}
    assert not keys & set(r.core._battery_fields())
    r.core.bus_lent = None
    r.h.body.engage()
    r.run(1)
    b = r.core._battery_fields()
    assert not keys & set(b) and b["voltage_v"]


# ------------------------------------------------------------ 通知
def test_resting_low_voltage_warns_then_escalates():
    r = Rig()
    r.read(7.5)
    r.read(7.1)
    assert r.events() == []  # 一筆不算
    r.read(7.1)
    (e,) = r.events()
    assert (e["level"], e["voltage_v"], e["threshold_v"]) == ("warn", 7.1, 7.2) and e["reading_age_s"] <= 1
    r.read(6.5), r.read(6.5)
    assert [e["level"] for e in r.events()] == ["warn", "critical"]
    assert r.core.state_fields()["battery"]["alert_level"] == "critical" and r.calls == []


def test_the_night_of_2027_01_01_would_have_been_noticed_and_switched_off():
    assert len(NIGHT) == 62
    w, n, a, seen = BatteryWatch(7.0), BatteryNotifier(), AutoOff(lambda: None), []
    w.update(-20, 7.5)
    for t in range(-15, 62 * 180):
        if t >= 0 and t % 180 == 30:
            w.rest_update(t, NIGHT[t // 180])
            a.reading(t, NIGHT[t // 180])
        minute = (23 * 60 + 18 + t // 60) % 1440
        if level := n.step(t, w, w.update(t, None)):
            seen.append((level, divmod(minute, 60), w.rest_v))
        if a.step(t, resting=True, charging=False, talking=False):
            seen.append(("notice", divmod(minute, 60), w.rest_v))
        if a.issued:
            seen.append(("off", divmod(minute, 60), w.rest_v))
            break
    assert seen == [("warn", (0, 18), 6.9), ("critical", (1, 3), 6.5), ("notice", (1, 33), 6.15), ("off", (1, 34), 6.15)]


def test_plug_drawing_means_no_new_warning_and_no_power_off():
    r = Rig()
    r.read(7.5)
    r.plug = True
    for _ in range(4):
        r.read(6.0)
    assert r.events() == [] and r.calls == []
    r.plug = None  # 插座的資訊沒了：只看電壓
    r.run(1)
    r.read(6.0), r.read(6.0)
    assert len(r.calls) == 1 and r.events()[-1]["action"] == "power_off"


def test_resting_level_clears_only_with_a_real_margin():
    w = BatteryWatch(7.0)
    for i in range(2):
        w.rest_update(i * 180.0, 6.9)
    assert w.level == "warn"
    for i in range(2, 6):
        w.rest_update(i * 180.0, 7.4)  # 放鬆時讀到的比出力時高：還不算恢復
    assert w.level == "warn"
    for i in range(6, 8):
        w.rest_update(i * 180.0, 7.45, hold=True)
    assert w.level == "ok"


def test_head_comes_up_after_duckd_started_at_rest_with_a_low_battery():
    """duckd 在休息中啟動、第一筆就低於預警線，接著頭出力：過濾值還沒算出來，控制迴圈不能壞掉。"""
    r = Rig()
    r.read(7.0)
    assert r.core.battery.filtered_v is None
    r.h.body.engage()
    r.run(30)
    assert r.core.battery.filtered_v and not r.core.battery.resting


def test_readings_must_be_consecutive():
    w = BatteryWatch(7.0)
    w.rest_update(0, 6.9), w.rest_update(10, 6.9)  # 太近：同一次
    w.rest_update(700, 6.9)  # 隔太久：重新算
    w.rest_update(880, 7.1), w.rest_update(1060, 6.9)  # 中間有一筆不低
    assert w.level == "ok"
    w.rest_update(1240, 6.9)
    assert w.level == "warn"


def test_restart_while_already_low_does_not_repeat_the_warning():
    w, n = BatteryWatch(7.0), BatteryNotifier()
    out = []
    for t in range(0, 900):
        if t % 180 == 0:
            w.rest_update(t, 6.9)
        out.append(n.step(t, w, w.update(t, None)))
    assert w.level == "warn" and not any(out)


@pytest.mark.parametrize("period, sounds", [("rest", []), ("awake", ["battery_low"])])
def test_rest_period_shows_eyes_but_makes_no_sound(period, sounds):
    from duckd.eyes_out import EyesOutput

    voice = FakeVoice()
    r = Rig(eyes=EyesOutput(None), voice=voice)
    r.core.awake.period = lambda now: (period, "schedule")
    r.core.features["awake_head_up"] = False
    r.read(7.5)
    r.read(7.0), r.read(7.0)
    assert r.core.battery_alerts >= 1 and voice.cues == sounds


# ------------------------------------------------------------ 關機
def low(r):
    r.read(6.1)
    r.read(6.1, then=NOTICE_S / 2)
    assert r.events()[-1]["action"] == "power_off" and r.calls == []


def test_notice_comes_first_and_only_once():
    r = Rig()
    low(r)
    r.run(NOTICE_S)
    assert len(r.calls) == 1 and sum("action" in e for e in r.events()) == 1


@pytest.mark.parametrize("how", ["engage", "plug", "switch", "voltage"])
def test_cancelled_during_the_notice(how):
    r = Rig()
    low(r)
    if how == "engage":
        r.core.engage(r.h.t)
    elif how == "plug":
        r.plug = True
    elif how == "switch":
        r.core.apply_settings({OFF: False})
    else:
        r.read(6.5)
    r.run(NOTICE_S * 3)
    assert r.calls == [] and r.core.auto_off.view(r.h.t)["last_cancel"]


def test_waits_for_a_conversation_but_not_forever():
    r = Rig()
    low(r)
    r.core._set_presence = lambda *a: None
    r.core.presence.state = "listening"
    r.run(NOTICE_S)
    assert r.calls == []
    for _ in range(12):
        r.core.presence.state = "listening"
        r.run(BUSY_MAX_S / 10)
    assert len(r.calls) == 1


def test_sag_while_moving_or_engaged_never_counts():
    r = Rig(engage=True)
    r.h.body.voltage_v = 6.1
    assert r.read(6.1)["code"] == "not_resting"
    r.run(900)
    assert r.calls == [] and not any("action" in e for e in r.events())


def test_estop_keeps_the_bus_open_so_duckd_uses_its_own_reading():
    r = Rig(engage=True)
    r.h.body.voltage_v = 5.9
    r.core.local_estop("test", r.h.t)
    r.run(600)
    assert r.calls


def test_bus_lent_blocks():
    r = Rig()
    low(r)
    r.core.bus_lent = {"holder": "x", "pid": 1, "since": 0, "kind": "gait"}
    r.run(NOTICE_S * 2)
    assert r.calls == [] and r.read(6.0)["code"] == "not_resting"


def test_no_nous_connection_still_switches_off():
    r = Rig(connect=False)
    r.read(6.1), r.read(6.1)
    assert len(r.calls) == 1 and r.events() == []


def test_failed_power_off_is_reported_and_retried_without_repeating_the_notice():
    r = Rig(fail="not allowed")
    low(r)
    r.run(NOTICE_S)
    assert "not allowed" in r.core.settings_inactive()[OFF]
    for _ in range(4):
        r.read(6.1)
    assert len(r.calls) == 2 and sum("action" in e for e in r.events()) == 1


def test_without_permission_it_never_says_it_will_switch_off():
    r = Rig()
    for a in (AutoOff(), AutoOff(r._off, "a password is required")):
        r.core.auto_off = a
        for _ in range(4):
            r.read(6.0)
    assert r.calls == [] and not any("action" in e for e in r.events())
    assert "password" in r.core.settings_inactive()[OFF]


def test_settings_defaults_and_clamp():
    r = Rig()
    got = lambda: (r.core.settings_applied()[OFF], r.core.settings_applied()[LINE])  # noqa: E731
    assert got() == (True, 6.2)
    r.core.apply_settings({OFF: "no", LINE: float("nan")})
    assert got() == (True, 6.2)
    r.core.apply_settings({OFF: False, LINE: 7.0})
    assert got() == (False, 6.4) and "關著" in r.core.settings_inactive()[LINE]


@pytest.mark.parametrize("v", [None, True, "6.0", 0, 1.9, 11, float("nan")])
def test_bad_readings_are_refused(v):
    r = Rig()
    assert r.read(v, then=0.1)["code"] == "invalid" and r.core.battery.rest_v is None


def test_page_says_when_no_readings_arrive():
    r = Rig()
    r.run(300)
    assert OFF not in r.core.settings_inactive()
    r.run(400)
    assert "沒有收到電池電壓" in r.core.settings_inactive()[OFF]
    r.read(7.5, then=1)
    assert OFF not in r.core.settings_inactive()


def test_only_the_flag_can_really_switch_off(monkeypatch):
    ran = []

    def run(cmd, **kw):
        ran.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, "", "sudo: a password is required")

    monkeypatch.setattr(auto_off.subprocess, "run", run)
    p = argparse.ArgumentParser()
    auto_off.add_args(p)
    assert auto_off.from_args(p.parse_args([])).power_off is None and ran == []
    a = auto_off.from_args(p.parse_args(["--auto-off", "systemctl"]))
    assert ran == [auto_off.CHECK] and "-l" in auto_off.CHECK and "password" in a.unavailable()
