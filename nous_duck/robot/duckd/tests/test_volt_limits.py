"""設定頁的四個電壓門檻（使用者 2027-01-01；ADR-0019 補充）：預設不變、即時生效、範圍、彼此的關係。

驗證層級：單元測試（模擬匯流排、假陀螺儀、假 duck-voice，都是 mock）。沒有實機。
"""
import json
import sys

import pytest
from conftest import REPO, make_harness
from test_head_real import make_body
from test_tracks_low_voltage import feed_voltages
from test_voice_move import Rig

from duckd import localctl
from duckd.auto_off import AutoOff
from duckd.battery_watch import SUSTAIN_S, BatteryWatch
from duckd.settings_in import SettingsInput
from duckd.volt_limits import DRIVE_STOP_KEY, NAV_START_KEY, REFUSE_KEY, VOICE_START_KEY

sys.path.insert(0, str(REPO / "nous_duck" / "robot" / "settings"))
from duck_settings.store import Store  # noqa: E402

WARN = "eyes.low_battery_warn_v"
MOVE = {"distance_m": 0.1}


@pytest.fixture
def r(tmp_path):
    return Rig(tmp_path)


def test_defaults_are_the_old_numbers_and_bad_values_fall_back(r):
    want = {VOICE_START_KEY: 7.2, NAV_START_KEY: 7.8, DRIVE_STOP_KEY: 7.3, REFUSE_KEY: 6.6}
    got = lambda: {k: r.core.settings_applied()[k] for k in want}  # noqa: E731
    assert got() == want
    r.core.apply_settings({VOICE_START_KEY: "7", NAV_START_KEY: True, REFUSE_KEY: float("nan"), DRIVE_STOP_KEY: float("inf")})
    assert got() == want


def test_out_of_range_is_clamped_again_in_duckd(r):
    r.core.apply_settings({VOICE_START_KEY: 1, NAV_START_KEY: 99, DRIVE_STOP_KEY: 1, REFUSE_KEY: 1})
    a = r.core.settings_applied()
    assert [a[k] for k in (VOICE_START_KEY, NAV_START_KEY, DRIVE_STOP_KEY, REFUSE_KEY)] == [6.8, 8.0, 6.8, 6.4]


def test_start_thresholds_are_separate_and_take_effect_at_once(r):
    r.converse()
    r.core.battery.filtered_v = 7.05
    now = r.h.t
    refused = lambda: r.core.drive_moves._refuse(MOVE, now)  # noqa: E731
    assert refused().cause == "low_voltage" and r.core.missions._body_code(now) == "low_voltage"
    assert r.core.drive_moves._blocked_code(now) == "low_voltage"
    r.core.apply_settings({VOICE_START_KEY: 7.0})
    assert refused() is None and r.core.drive_moves._blocked_code(now) is None
    assert r.core.missions._body_code(now) == "low_voltage"  # 導航與委託單是另一項
    r.core.apply_settings({VOICE_START_KEY: 7.0, NAV_START_KEY: 7.0})
    assert r.core.missions._body_code(now) is None


def test_drive_stop_changes_while_moving(r):
    """2027-01-01 實機：7.2 V 時轉到一半停車。門檻改成 7.0 就走得完；低於 7.0 照樣停。"""
    r.converse()
    r.core.apply_settings({DRIVE_STOP_KEY: 7.0})
    feed_voltages(r.bus, [7.2] * 8)
    r.go({"turn_deg": 30})
    r.run(6)
    assert r.done()["data"]["result"] == "done"
    r.send({"turn_deg": 90}, rid="req_move_00002")
    r.run(0.5)
    r.core.apply_settings({DRIVE_STOP_KEY: 7.3})  # 正在轉的時候改
    feed_voltages(r.bus, [7.2] * 8)
    r.run(2)
    assert r.done("req_move_00002")["reason"] == "low_voltage" and r.tracks.low_v_trip["threshold_v"] == 7.3


def test_console_gets_the_navigation_threshold_from_rise(r):
    r.core.apply_settings({NAV_START_KEY: 7.0})
    assert localctl.handle(r.core, None, {"cmd": "rise"})["start_min_v"] == 7.0


def test_refuse_threshold_reaches_the_head_and_the_battery_watch(tmp_path):
    body, bus, clock = make_body(tmp_path)
    h = make_harness(body=body)

    def run(seconds):
        for i in range(round(seconds / 0.02)):
            clock.t = h.t
            if i % 25 == 0:
                h.heartbeat()
            h.tick()
            h.t += 0.02

    bus.voltage = 6.9
    run(1.7)
    assert "reason" not in h.cmd("look", {"head_yaw": 0.0})  # 預設 6.6：6.9 V 照動
    h.core.apply_settings({REFUSE_KEY: 7.0})
    run(0.2)
    assert h.cmd("look", {"head_yaw": 0.1})["reason"] == "low_battery"
    b = h.core.battery.status(h.t)
    assert b["refuse_v"] == 7.0 and b["level"] == "critical"
    h.core.apply_settings({REFUSE_KEY: 6.4})
    bus.voltage = 5.9  # 6.0 V 自動緊急停止不能調
    run(1.7)
    assert h.last_state()["mode"] == "estop"


def test_critical_clears_by_itself_after_the_threshold_is_lowered():
    w = BatteryWatch(6.8)
    w.refuse_v = 7.0
    t = 0.0
    while t < SUSTAIN_S + 5:
        w.update(t, 6.9)
        t += 0.5
    assert w.level == "critical"
    w.refuse_v = 6.6
    while t < 2 * SUSTAIN_S + 15:
        w.update(t, 6.9)
        t += 0.5
    assert w.level == "ok"


def test_page_says_which_thresholds_have_no_effect(r):
    r.core.auto_off = AutoOff(lambda: None)  # 假的關機指令
    no = lambda: {k: v for k, v in r.core.settings_inactive().items() if k.startswith("power.") or k == WARN}  # noqa: E731
    assert no() == {}
    r.core.apply_settings({VOICE_START_KEY: 7.0, NAV_START_KEY: 7.0, DRIVE_STOP_KEY: 7.0, WARN: 7.0})
    assert no() == {}  # 使用者的設定：三項 7.0、安全門檻 6.6
    r.core.apply_settings({VOICE_START_KEY: 7.0, NAV_START_KEY: 7.0, DRIVE_STOP_KEY: 6.8, WARN: 7.0, REFUSE_KEY: 7.0})
    assert set(no()) == {DRIVE_STOP_KEY, WARN}  # 一樣高：出發與停車照樣有作用，預警沒有
    r.core.tracks = None
    assert "沒有開履帶" in no()[DRIVE_STOP_KEY]


def test_start_argument_is_used_only_until_the_page_saves_a_value(r, tmp_path):
    d = tmp_path / "settings"
    si = SettingsInput(d, drive_stop_arg=7.5)
    assert si.poll(r.core, force=True) and r.tracks.low_v_stop_v == 7.5
    store = Store(d)
    store.apply({DRIVE_STOP_KEY: 7.0, VOICE_START_KEY: 7.0}, "web")
    assert si.poll(r.core) and r.tracks.low_v_stop_v == 7.0
    rep = json.loads((d / "applied" / "duckd.json").read_text())["values"]
    assert (rep[DRIVE_STOP_KEY], rep[VOICE_START_KEY], rep[REFUSE_KEY]) == (7.0, 7.0, 6.6)
    (d / "settings.json").write_text("{broken")  # 檔案壞了：回到原本的預設，不是啟動參數
    assert si.poll(r.core) and r.tracks.low_v_stop_v == 7.3 and r.core.volts.voice_start_v == 7.2
