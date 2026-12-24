"""充電座插座的報告（duck-link `dock_power`）→ 充電狀態、事件、給導航的原始報告（ADR-0033 §4.2、§10）。

插座報告是測試自己送的（mock），沒有真的 Nous、中控或插座。履帶是真的 TrackDrive 接模擬匯流排（mock）；身體是 MockBody。
**不代表真的有沒有接上充電**，沒有 Pi、沒有實機。
"""
import ast
import json
import re
from pathlib import Path

import pytest
from conftest import PROTOCOL, make_harness
from test_tracks import DRIVE_IDS
from test_voice_mission import Rig as MissionRig
from test_voice_move import Rig as TrackRig

import duckd
from duckd.dock_plug import DockPlug
from duckd.localctl import handle

DRAW = {"state": "drawing", "watts": 13.0, "plug_on": True, "reading_age_s": 1.0, "evidence_age_s": 2.0, "source": "lan",
        "valid_s": 90}
IDLE = {**DRAW, "state": "idle", "watts": 0.0}


def report(h, params=DRAW, **over):
    a = h.cmd("dock_power", {**params, **over})
    assert a["status"] == "accepted", a


def battery(h):
    """現在會送出的 state（順便驗 schema）。"""
    msg = PROTOCOL.make("state", **h.core.state_fields())
    assert not PROTOCOL.errors(msg), PROTOCOL.errors(msg)
    return msg["battery"]


def names(h):
    return [e["event"] for e in h.events() if e["event"].startswith("charging")]


def charging(h, **over):
    """靜止夠久之後報 drawing → 充電中。"""
    h.run(8)
    report(h, **over)
    h.run(0.1)
    assert battery(h)["charging"] is True


# ------------------------------------------------------------ 1、2：狀態與事件
def test_drawing_then_idle_sends_one_event_each(h):
    assert battery(h)["charging"] is None and battery(h)["charging_why"] == "not_supported"
    assert battery(h)["charging_source"] is None and battery(h)["dock_power"] is None
    charging(h)
    report(h)
    h.run(1)
    b = battery(h)
    assert b["charging_why"] is None and b["charging_source"] == "dock_plug" and b["charging_age_s"] == pytest.approx(2.0, abs=0.1)
    assert b["dock_power"]["watts"] == 13.0 and "reading_age_s" not in b["dock_power"]
    assert h.core.awake_view(h.t)["docked_charging"] is True
    report(h, IDLE)
    h.run(0.1)
    assert battery(h)["charging"] is False and h.core.awake_view(h.t)["docked_charging"] is False
    assert names(h) == ["charging_started", "charging_stopped"]
    assert h.events("charging_started")[0]["data"] == {"signal": "dock_plug", "watts": 13.0, "mock": True}
    assert h.events("charging_stopped")[0]["data"]["watts"] == 0.0


def test_unknown_in_between_neither_repeats_started_nor_loses_stopped(h):
    unknown = {"state": "unknown", "why": "stale"}
    charging(h)
    for p in (unknown, DRAW, unknown, IDLE, unknown, IDLE):
        report(h, p)
        h.run(0.1)
    assert names(h) == ["charging_started", "charging_stopped"]
    report(h)
    h.run(0.1)
    assert names(h) == ["charging_started", "charging_stopped", "charging_started"]


def test_after_a_restart_nothing_counts_as_sent(h):
    h.run(8)
    report(h, IDLE)
    h.run(0.1)
    assert battery(h)["charging"] is False and names(h) == []  # 沒送過開始，就不送停止
    report(h)
    h.run(0.1)
    assert names(h) == ["charging_started"]


def test_plug_switched_off_is_not_charging(h):
    charging(h)
    report(h, IDLE, state="plug_off", plug_on=False)
    h.run(0.1)
    assert battery(h)["charging"] is False


@pytest.mark.parametrize("params,why", [
    ({"state": "unknown", "why": "stale"}, "plug_unknown"),
    ({**DRAW, "state": "foreign_load", "watts": 42.0}, "foreign_load"),
    ({**DRAW, "reading_age_s": 91.0, "evidence_age_s": 95.0}, "plug_unknown"),
])
def test_not_knowing_is_null_and_never_says_stopped(h, params, why):
    charging(h)
    report(h, params)
    h.run(0.1)
    assert battery(h)["charging"] is None and battery(h)["charging_why"] == why
    assert names(h) == ["charging_started"]


def test_a_reading_gets_too_old_by_itself(h):
    charging(h, valid_s=10)
    h.run(10)
    assert battery(h)["charging"] is None and battery(h)["charging_why"] == "plug_unknown"


def test_no_report_for_30s_expires(h):
    charging(h)
    h.run(29)
    assert battery(h)["charging"] is True
    h.run(1.5)
    assert battery(h)["charging"] is None and battery(h)["charging_why"] == "expired" and names(h) == ["charging_started"]


def test_link_loss_expires_and_reconnect_restores(h):
    charging(h)
    h.core.on_close(h.t)
    h.heartbeats = False
    h.run(0.1)
    assert battery(h)["charging"] is None and battery(h)["charging_why"] == "expired"
    h.open()
    h.run(0.1)
    assert battery(h)["charging"] is True


# ------------------------------------------------------------ 3、13：定位矛盾、剛啟動
def test_drawing_far_from_the_dock_is_a_contradiction():
    """duckd 目前沒有定位來源（state.location 是 null），規則只在這一層測。"""
    d = DockPlug()
    kw = {"connected": True, "last_motion_t": None, "bus_lent": False, "in_mission": False}
    d.step(0.0, **kw)
    d.receive(DRAW, 20.0)
    assert d.step(20.0, dock_distance_m=1.2, **kw) is None and (d.charging, d.why) == (None, "away_from_dock")
    assert d.step(20.1, dock_distance_m=0.8, **kw) == "charging_started"


def test_right_after_start_an_old_drawing_does_not_count():
    h = make_harness()
    report(h, evidence_age_s=40.0)
    h.run(20)
    assert battery(h)["charging"] is None and battery(h)["charging_why"] == "await_reading"  # 依據在啟動之前
    report(h, evidence_age_s=10.0)
    h.run(0.1)
    assert battery(h)["charging"] is True


@pytest.mark.parametrize("evidence", [None, 0.5])  # 沒帶、比 reading_age_s 還新（送錯了）
def test_drawing_without_usable_evidence_waits(h, evidence):
    h.run(20)
    p = {k: v for k, v in DRAW.items() if k != "evidence_age_s"}
    report(h, p if evidence is None else {**p, "evidence_age_s": evidence})
    h.run(0.1)
    assert battery(h)["charging"] is None and battery(h)["charging_why"] == "await_reading"


# ------------------------------------------------------------ 5：Pi 供電旗標
def test_pi_power_flags_and_unreadable(h):
    pw = h.core.state_fields()["pi_power"]
    assert pw.pop("source") == "none" and pw.pop("supply") == "unknown" and set(pw.values()) == {None}
    battery(h)
    h.core.read_throttled = lambda: 0x50000
    h.core.pi_supply = "shared_servo_battery"
    pw = h.core.state_fields()["pi_power"]
    assert (pw["undervoltage_now"], pw["undervoltage_since_boot"]) == (False, True)
    assert (pw["throttled_now"], pw["throttled_since_boot"]) == (False, True)
    assert pw["raw"] == "0x50000" and pw["source"] == "vcgencmd" and pw["supply"] == "shared_servo_battery"
    battery(h)


def test_servo_side_battery_fields(h):
    h.run(1)
    b = battery(h)
    assert b["voltage_v"] == 8.0 and b["alert_level"] == "ok" and b["warn_v"] == 7.2 and b["refuse_v"] == 6.6
    assert b["reading_age_s"] == pytest.approx(0, abs=0.1)
    h.body.release()
    h.run(3)
    b = battery(h)
    assert "voltage_v" not in b and b["source"] == "none" and b["reading_age_s"] >= 2


# ------------------------------------------------------------ 7：任何模式都收
def _paused(h):
    h.cmd("stop")


def _estop(h):
    h.core.local_estop("test", h.t)


def _controller(h):
    h.core.arbiter.controller_until = h.t + 60
    assert h.cmd("look", {"head_yaw": 0.1})["reason"] == "controller_active"


def _parked(h):
    h.core.begin_release(h.t)
    h.run(5)
    assert h.core.parked


@pytest.mark.parametrize("setup", [_paused, _estop, _controller, _parked])
def test_accepted_in_every_mode_without_taking_control(h, setup):
    setup(h)
    h.run(0.1)
    h.heartbeats = False
    h.run(1.0)
    before = (h.core.state_fields()["control_source"], h.arbiter.lease_ok, h.core._mode())
    report(h)
    assert (h.core.state_fields()["control_source"], h.arbiter.lease_ok, h.core._mode()) == before
    for _ in range(4):  # 只送插座報告、不送心跳：租約照樣到期
        h.run(0.5)
        report(h)
    assert not h.arbiter.lease_ok


@pytest.mark.rest_guard
def test_accepted_in_the_rest_period(h):
    report(h)


def test_handled_too_late_is_expired(h):
    h.core.on_text(json.dumps({"protocol_version": "0.1", "sent_at_ms": 1, "type": "command", "request_id": "req_late_0001",
                               "action": "dock_power", "ttl_ms": 1000, "params": DRAW}), h.t, received_at=h.t - 2)
    assert h.core._acks["req_late_0001"]["reason"] == "expired" and h.core.dock.report is None


def test_hello_announces_it(h):
    assert [m for m in h.sent if m["type"] == "hello"][0]["dock_power"] is True


# ------------------------------------------------------------ 8：任務中
def test_mission_never_shows_charging_but_navigation_sees_the_report():
    r = MissionRig()
    r.start_mission()
    r.run(10)
    report(r.h)
    r.run(0.1)
    assert battery(r.h)["charging"] is None and battery(r.h)["charging_why"] == "in_mission" and names(r.h) == []
    v = r.core.dock.report_view(r.h.t)
    assert v["usable"] is True and v["state"] == "drawing" and v["watts"] == 13.0
    # 導航自己送的充電事件不轉（只由 duckd 送），docked 照轉
    r.procs[-1].say(type="event", event="charging_started", data={"signal": "mock"})
    r.procs[-1].say(type="event", event="docked", data={})
    r.run(0.1)
    assert names(r.h) == [] and len(r.h.events("docked")) == 1
    r.core.missions._finish(r.h.t, ok=True, reason=None, data={})
    report(r.h)
    r.run(0.1)
    assert battery(r.h)["charging"] is True and names(r.h) == ["charging_started"]


# ------------------------------------------------------------ 9：drive-status.dock_power
def _status(r):
    return handle(r.core, None, {"cmd": "drive-status"}, now=r.h.t)["dock_power"]


def test_drive_status_report(tmp_path):
    r = TrackRig(tmp_path)
    assert _status(r) is None
    report(r.h)
    v = _status(r)
    assert set(DRAW) < set(v) and v["usable"] is True and v["usable_why"] is None
    assert (v["received_age_s"], v["age_s"], v["oldest_age_s"]) == (0.0, 1.0, 2.0)
    r.run(3)
    v = _status(r)
    assert v["received_age_s"] == pytest.approx(3, abs=0.05) and v["age_s"] == pytest.approx(4, abs=0.05)
    assert v["oldest_age_s"] == pytest.approx(5, abs=0.05) and v["reading_age_s"] == 1.0
    report(r.h, reading_age_s=88.0, evidence_age_s=89.0)
    r.run(3)
    assert (_status(r)["usable"], _status(r)["usable_why"]) == (False, "reading_expired")
    report(r.h, {"state": "unknown", "why": "plug_offline"})
    v = _status(r)
    assert v["usable_why"] == "plug_unknown" and v["why"] == "plug_offline" and v["age_s"] is None
    r.run(31)
    assert _status(r)["usable_why"] == "report_expired"
    r.core.on_close(r.h.t)
    r.run(0.1)
    assert _status(r)["usable_why"] == "disconnected" and _status(r)["state"] == "unknown"  # 報告留著


@pytest.mark.parametrize("over", [{}, {"evidence_age_s": 0.5}])
def test_drive_status_without_evidence_is_null_not_zero(tmp_path, over):
    r = TrackRig(tmp_path)
    report(r.h, {**{k: v for k, v in DRAW.items() if k != "evidence_age_s"}, **over})
    v = _status(r)
    assert v["oldest_age_s"] is None and v["usable"] is True and v["age_s"] == 1.0


# ------------------------------------------------------------ 11、12：動過之後
def _assert_left_the_dock(r, seen):
    """動的時候與停下後都沒有再說在充電；停下後在等新的讀值。"""
    assert True not in seen and names(r.h) == ["charging_started"]
    assert battery(r.h)["charging"] is None and battery(r.h)["charging_why"] == "await_reading"


def test_voice_move_off_the_dock_does_not_restart_charging(tmp_path):
    r = TrackRig(tmp_path)
    charging(r.h)
    r.converse().go({"distance_m": 0.3})
    seen = []
    for _ in range(60):
        r.run(0.2)
        report(r.h, evidence_age_s=10.0)  # 舊的 drawing 一直在報
        seen.append(battery(r.h)["charging"])
    assert r.done()["data"]["result"] == "done"
    _assert_left_the_dock(r, seen)
    report(r.h, IDLE)
    r.run(0.1)
    assert battery(r.h)["charging"] is False
    assert names(r.h) == ["charging_started", "charging_stopped"]  # true → null → false 也要收得到結束


def test_joystick_off_the_dock_then_still_with_torque_on(tmp_path):
    r = TrackRig(tmp_path)
    charging(r.h)
    assert r.tracks.start(r.h.t)["ok"]
    seen = []
    for _ in range(10):
        assert r.tracks.command(0.05, 0, 0, 0.5, r.h.t)["ok"]
        r.run(0.1)
        report(r.h)
        seen.append(battery(r.h)["charging"])
        assert battery(r.h)["charging_why"] == "await_reading"  # 人在開，不是任務
    for _ in range(4):  # 停住：履帶一直開著、持續收到 0 速度
        assert r.tracks.command(0, 0, 0, 0.5, r.h.t)["ok"]
        r.run(0.4)
    report(r.h, evidence_age_s=5.0)
    r.run(0.02)
    _assert_left_the_dock(r, seen[1:])
    for _ in range(15):
        assert r.tracks.command(0, 0, 0, 0.5, r.h.t)["ok"]
        r.run(0.4)
    report(r.h)  # 兩筆都在停下之後
    r.run(0.1)
    assert r.tracks.state == "ready" and any(r.bus.torque[i] for i in DRIVE_IDS)
    assert battery(r.h)["charging"] is True and names(r.h) == ["charging_started"]  # 沒看到停過，不重送


def test_bus_lent_for_calibration_counts_as_moving(h):
    """借出去的時候輪子可能被轉動，duckd 不會知道；收回之後也要等新的讀值。"""
    charging(h)
    h.core.bus_lent = {"holder": "test", "pid": 1, "since": h.t, "was_engaged": False, "kind": "gait"}
    h.run(8)
    report(h)
    h.run(0.1)
    assert battery(h)["charging"] is None and battery(h)["charging_why"] == "await_reading"
    h.core.bus_lent = None
    report(h)
    h.run(4)
    assert battery(h)["charging"] is None
    h.run(5)
    report(h)
    h.run(0.1)
    assert battery(h)["charging"] is True


# ------------------------------------------------------------ 4：安全隔離
def test_charging_does_not_relax_low_voltage_or_overheat(h):
    charging(h)
    for block in (("low_battery", "6.5 V"), ("overheat", "60 °C")):
        h.body.block = block
        h.run(0.1)
        assert battery(h)["charging"] is True
        assert h.cmd("look", {"head_yaw": 0.1})["reason"] == block[0]
    h.body.block = None
    h.body.voltage_v = 6.9
    for _ in range(9):
        report(h)
        h.run(5)
    b = battery(h)
    assert b["charging"] is True and b["alert_level"] == "warn"


def test_charging_does_not_relax_the_track_low_voltage_stop(tmp_path, monkeypatch):
    r = TrackRig(tmp_path)
    report(r.h)
    monkeypatch.setattr(r.core.dock, "_judge", lambda *a: (True, None))  # 就算（不該發生的）一直說在充電
    assert r.tracks.start(r.h.t)["ok"]
    r.tracks.low_v_stop_v = 99.0
    for _ in range(15):
        r.tracks.command(0.05, 0, 0, 0.5, r.h.t)
        r.run(0.1)
    assert battery(r.h)["charging"] is True
    assert r.tracks.state == "off" and r.tracks.last_stop["cause"] == "low_voltage"


@pytest.mark.parametrize("name", ["battery_watch", "limits", "tracks", "fall", "arbiter", "head_real"])
def test_safety_modules_never_mention_the_charging_signal(name):
    tree = ast.parse((Path(duckd.__file__).parent / f"{name}.py").read_text())
    used = {getattr(n, f) for n in ast.walk(tree) for f in ("id", "attr", "arg", "name", "module")
            if isinstance(getattr(n, f, None), str)}
    used |= {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and len(n.value) < 40}
    assert not [u for u in used if re.search(r"charging|dock_power|dock_plug", u)]
