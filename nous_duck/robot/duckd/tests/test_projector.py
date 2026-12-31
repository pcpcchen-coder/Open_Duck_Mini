"""地面投影接進 duckd（projector.py）：ack、事件、狀態、本機指令、設定、結束。驗證層級：單元測試。

畫面、HDMI、電源都是假的，不需要 Pillow（CI 的這個 job 沒有裝）。畫圖與狀態機本身在 `robot/projector/tests`。
"""
import argparse
import threading
import time
from dataclasses import replace

import pytest

from conftest import make_harness
from duckd import projector as P
from duckd.localctl import handle

P.ensure_sibling_packages()
from duck_projector import controller, ir  # noqa: E402
from duck_projector.output import CONNECTED, DISCONNECTED, MockHdmi  # noqa: E402
from duck_projector.power import MockPower, NoPower  # noqa: E402

ON = {"projector.enabled": True, "projector.warmup_s": 0, "projector.hold_s": 60}
CARD = {"kind": "card", "title": "SECRET-TITLE", "lines": ["SECRET-LINE"]}


class FakeStage:
    mock = True

    def __init__(self):
        self.result, self.drawn, self.stops, self.ok = "", [], 0, True

    def available(self):
        return self.ok

    def start(self):
        pass

    def draw(self, content, settings):
        self.drawn.append((content, settings))

    def poll(self):
        return self.result

    def stop(self):
        self.stops += 1


class Rig:
    def __init__(self, power=None, values=ON, connect=True):
        self.h = make_harness(connect=False)
        self.stage, self.hdmi, self.power = FakeStage(), MockHdmi(), power or NoPower()
        clock = lambda: self.h.t  # noqa: E731
        self.svc = P.ProjectorService(controller.Projector(self.stage, self.hdmi, self.power, clock=clock), self.h.core, clock)
        self.h.core.projector = self.svc
        self.h.core.apply_settings(values)
        self.turn()
        if connect:
            self.h.open()

    def turn(self, n=1):
        for _ in range(n):
            self.svc.turn()

    def send(self, action, params=None, rid="req_projector1", ttl_ms=3000):
        """回傳馬上送出的訊息（ack 還在排隊時是空的）。"""
        return self.h.raw({"type": "command", "request_id": rid, "action": action, "ttl_ms": ttl_ms, **({"params": params} if params else {})})

    def go(self, action, params=None, rid="req_projector1", turns=2, **kw):
        n = len(self.h.sent)
        assert self.send(action, params, rid, **kw) == []
        self.turn(turns)
        self.h.run(0.06)
        return self.h.sent[n:]


def pick(msgs, type_, **match):
    return [m for m in msgs if m["type"] == type_ and all(m.get(k) == v for k, v in match.items())]


@pytest.fixture(autouse=True)
def fonts(monkeypatch):
    monkeypatch.setattr(controller, "font_problem", lambda: None)
    monkeypatch.setattr(controller, "check_text", lambda c: None)


@pytest.fixture
def rig():
    return Rig()


def test_without_the_flag_nothing_changes():
    h = make_harness()
    assert all("projector" not in m for m in h.sent)
    for action, params in (("show", CARD), ("show_off", None)):
        a = h.cmd(action, params)
        assert (a["status"], a["reason"], a["cause"]) == ("rejected", "unsupported", "projector_disabled")
    assert handle(h.core, None, {"cmd": "projector", "action": "test"})["cause"] == "projector_disabled"
    assert handle(h.core, None, {"cmd": "status"})["projector"] is None
    # 設定頁：值照樣回報，但寫明沒有效果
    assert h.core.apply_settings(ON)["projector.enabled"] is True
    assert "--projector" in h.core.settings_inactive()["projector.enabled"]


def test_flag_on_but_master_switch_off():
    r = Rig(values={})
    assert "projector" not in pick(r.h.sent, "hello")[-1]
    assert "projector" not in r.h.core.state_fields()
    a, = pick(r.go("show", CARD), "ack")
    assert (a["reason"], a["cause"]) == ("unsupported", "projector_disabled")
    assert r.stage.drawn == []


def test_show_then_off(rig):
    hello = pick(rig.h.sent, "hello")[-1]["projector"]
    assert hello["status"] == "mock" and "card" in hello["kinds"]
    out = rig.go("show", CARD)
    kinds = [m["type"] if m["type"] != "event" else m["event"] for m in out if m["type"] in ("ack", "event")]
    assert kinds == ["ack", "show_result"]  # ack 一定在結果前面
    a, = pick(out, "ack")
    assert a["status"] == "accepted" and a["applied"]["expect_s"] > 0
    ev, = pick(out, "event", event="show_result")
    assert ev["request_id"] == "req_projector1" and ev["data"]["ok"] is True
    st = rig.h.last_state()["projector"]
    assert (st["on"], st["kind"], st["request_id"]) == (True, "card", "req_projector1")

    out = rig.go("show_off", rid="req_projector2")
    a, = pick(out, "ack")
    assert a["status"] == "accepted" and "applied" not in a
    assert pick(out, "event", event="show_ended")[0]["reason"] == "requested"
    assert rig.h.last_state()["projector"]["on"] is False  # 不用等下一次定時的 state
    a, = pick(rig.go("show_off", rid="req_projector3"), "ack")
    assert a["applied"] == {"on": False}
    assert "SECRET" not in str(rig.h.sent)


def test_rejections_carry_no_content(rig, caplog):
    out = rig.go("show", {"kind": "card", "title": "SECRET" * 20})
    a, = pick(out, "ack")
    assert (a["reason"], a["cause"]) == ("invalid", "too_long") and "title" in a["detail"]
    assert "SECRET" not in str(out) and "SECRET" not in caplog.text
    rig.hdmi.state = DISCONNECTED
    a, = pick(rig.go("show", CARD, rid="req_projector2"), "ack")
    assert (a["reason"], a["cause"]) == ("hardware_fault", "hdmi_disconnected")
    rig.hdmi.state, rig.stage.ok = "connected", False
    a, = pick(rig.go("show", CARD, rid="req_projector3"), "ack")
    assert (a["reason"], a["cause"]) == ("hardware_fault", "screen_unavailable")
    assert not [m for m in pick(rig.h.sent, "event") if m["event"].startswith("show_")]


def test_expired_while_waiting(rig):
    rig.send("show", CARD, ttl_ms=500)
    rig.h.run(1.0)
    rig.turn()
    assert [m["reason"] for m in pick(rig.h.run(0.04), "ack")] == ["expired"]
    assert rig.stage.drawn == []


def test_same_request_twice_runs_once(rig):
    rig.send("show", CARD)
    rig.send("show", CARD)
    rig.turn(3)
    assert len(pick(rig.h.run(0.04), "ack")) == 1 and len(rig.stage.drawn) == 1
    assert pick(rig.send("show", CARD), "ack")  # 做完之後再送：拿到原本的 ack
    rig.turn(2)
    assert len(rig.stage.drawn) == 1


def test_a_crash_still_acks_without_leaking(rig, monkeypatch, caplog):
    def boom(*a):
        raise RuntimeError("SECRET-TITLE")

    monkeypatch.setattr(rig.svc.projector, "show", boom)
    a, = pick(rig.go("show", CARD), "ack")
    assert a["reason"] == "internal" and "RuntimeError" in caplog.text and "SECRET" not in caplog.text


def test_disconnect_drops_events_and_state_tells_later(rig):
    rig.send("show", CARD)
    rig.h.core.on_close(rig.h.t)
    rig.turn(2)
    n = len(rig.h.sent)
    rig.h.open()
    rig.h.run(0.04)
    assert pick(rig.h.sent[n:], "event") == []
    assert rig.h.last_state()["projector"]["request_id"] == "req_projector1"  # 還在投
    assert pick(rig.send("show", CARD), "ack")[0]["status"] == "accepted"  # 重送拿得到 ack


def test_power_failure_is_visible():
    r = Rig(power=MockPower())
    r.go("show", CARD)
    r.power.fail = True
    ended, = pick(r.go("show_off", rid="req_projector2"), "event", event="show_ended")
    assert ended["data"] == {"power_off_failed": True}
    assert r.h.last_state()["projector"]["power_off_failed"] is True
    assert r.svc.view()["last_error_text"] == P.WHY["power_off_failed"]


def test_stop_estop_and_disconnect_leave_it_alone(rig):
    rig.go("show", CARD)
    rig.h.cmd("stop")
    rig.h.core.local_estop("test", rig.h.t)
    rig.h.core.on_close(rig.h.t)
    rig.h.run(1.0)
    rig.turn(3)
    assert rig.svc.view()["on"] is True and rig.stage.stops == 0


def test_settings_apply_live(rig):
    rig.go("show", CARD)
    applied = rig.h.core.apply_settings({**ON, "projector.rotation": "90", "projector.scale": 50.0})
    assert applied["projector.rotation"] == "90" and applied["projector.scale"] == 50.0
    rig.turn(2)
    assert (rig.stage.drawn[-1][1].rotation, rig.stage.drawn[-1][1].scale) == (90, 50.0)
    # 不合格：維持原本的，回報的也是原本的
    assert rig.h.core.apply_settings({**ON, "projector.scale": 999})["projector.scale"] == 50.0
    # 關掉總開關：畫面關掉，hello 重送、不再帶 projector
    rig.h.core.apply_settings({**ON, "projector.enabled": False})
    rig.turn(2)
    out = rig.h.run(1.2)
    assert pick(out, "event", event="show_ended")[0]["reason"] == "disabled"
    assert "projector" not in pick(out, "hello")[-1] and "projector" not in rig.h.last_state()


def test_reason_reaches_the_settings_page(rig):
    assert "projector.enabled" not in rig.h.core.settings_inactive()
    rig.hdmi.state = DISCONNECTED
    rig.turn()
    assert "HDMI" in rig.h.core.settings_inactive()["projector.enabled"]


def test_local_test_picture(rig):
    rig.svc.start()
    try:
        r = handle(rig.h.core, None, {"cmd": "projector", "action": "test"})
        assert r["ok"] and r["projector"]["on"] is True
        end = time.monotonic() + 5
        while rig.svc.view()["phase"] != "showing" and time.monotonic() < end:
            time.sleep(0.02)
        v = handle(rig.h.core, None, {"cmd": "status"})["projector"]
        assert (v["kind"], v["request_id"], v["phase"]) == ("test", None, "showing")
        r = handle(rig.h.core, None, {"cmd": "projector", "action": "off"})
        assert (r["ok"], r["was_on"], r["projector"]["on"]) == (True, True, False)
        assert handle(rig.h.core, None, {"cmd": "projector", "action": "off"})["was_on"] is False
        assert handle(rig.h.core, None, {"cmd": "projector", "action": "x"})["cause"] == "invalid"
        assert handle(rig.h.core, None, {"cmd": "projector"})["ok"]
        rig.hdmi.state = DISCONNECTED
        r = handle(rig.h.core, None, {"cmd": "projector", "action": "test"})
        assert (r["ok"], r["cause"], r["error"]) == (False, "hdmi_disconnected", P.WHY["hdmi_disconnected"])
    finally:
        rig.svc.close()
    assert pick(rig.h.run(0.1), "event") == []  # 本機投的不送給 Nous
    r = handle(rig.h.core, None, {"cmd": "projector", "action": "test"})
    assert (r["ok"], r["cause"]) == (False, "projector_closed")


def test_waiting_locally_gives_up_and_does_not_run_later(rig):
    r = rig.svc.local("test", timeout=0.01)
    assert (r["ok"], r["cause"]) == (False, "timeout")
    rig.turn(3)
    assert rig.stage.drawn == []


def test_slow_stop_does_not_hold_the_core_lock(rig):
    gate = threading.Event()
    rig.go("show", CARD)
    rig.stage.stop = lambda: gate.wait(5)
    rig.svc.start()
    try:
        rig.send("show_off", rid="req_projector2")
        time.sleep(0.4)
        t = time.monotonic()
        out = rig.h.run(0.1)
        assert time.monotonic() - t < 1.0
        assert pick(out, "ack", request_id="req_projector2")  # 不用等關完
    finally:
        gate.set()
        rig.svc.close()


def test_close_turns_it_off_and_answers_what_is_left(rig):
    rig.go("show", CARD)
    rig.svc.start()
    rig.svc.begin_close()
    rig.svc.close()
    assert rig.stage.stops == 1
    a = rig.h.cmd("show", CARD, rid="req_projector2")
    assert (a["reason"], a["cause"]) == ("unsupported", "projector_closed")


def test_drain_answers_queued_commands(rig):
    rig.send("show", CARD)
    rig.svc.projector.close()
    rig.svc._drain()
    a, = pick(rig.h.run(0.04), "ack")
    assert a["cause"] == "projector_closed"


def test_reasons_cover_every_cause_in_the_protocol():
    from conftest import REPO

    text = (REPO / "nous_duck/protocol/README.md").read_text(encoding="utf-8")
    rows = [r.split("`") for r in text.split("把畫面投影在地面上（2026")[1].split("**事件**")[0].splitlines() if r.startswith("| `")]
    table = {r[3]: r[1] for r in rows if r[1] in ("unsupported", "low_battery", "hardware_fault", "invalid")}
    assert {k: v for k, v in table.items() if v != "invalid"} == P.REASONS
    assert set(P.REASONS) <= set(P.WHY)


def test_args(monkeypatch):
    def parse(*a):
        p = argparse.ArgumentParser()
        P.add_args(p)
        return P.from_args(p.parse_args(a), make_harness().core)

    assert parse() is None
    assert parse("--projector", "mock").view()["mock"] is True
    v = parse("--projector", "fb")
    assert v.view()["mock"] is False and v.view()["enabled"] is False
    assert v.projector.power.controls is False  # 預設不管電源


# ---------------------------------------------------------------- 紅外線遙控（duck_projector/ir.py；時間與失敗在那邊測）
def test_ir_power_button_and_settings():
    sender = ir.MockSender()
    r = Rig(power=ir.IrPower(sender, controller.Settings()))
    ask = lambda: handle(r.h.core, None, {"cmd": "projector", "action": "ir-power"})  # noqa: E731
    r.svc.start()
    try:
        out = ask()
        assert out["cause"] == "ir_disabled" and out["projector"]["ir"] is False
        r.h.core.apply_settings({**ON, "projector.power": "ir", "projector.ir_code": "1d"})
        out = ask()
        assert out["ok"] and sender.sent == [(0x02, 0x1D)] and out["projector"]["ir"] and out["projector"]["on"] is False
        out = ask()
        assert out["cause"] == "ir_busy" and "等幾秒" in out["error"] and len(sender.sent) == 1
    finally:
        r.svc.close()


def test_flag_picks_the_sender():
    p = argparse.ArgumentParser()
    P.add_args(p)
    core = make_harness(connect=False).core
    for kind, cls, other in (("mock", ir.MockSender, MockPower), ("fb", ir.LircSender, NoPower)):
        power = P.from_args(p.parse_args(["--projector", kind]), core).projector.power
        assert isinstance(power.sender, cls) and type(power.other) is other and power.settings.power == "none"


def test_low_battery_from_the_control_loop_turns_it_off():
    """從舵機電壓一路走到投影關掉：7.0 V 低於預警線（7.2 V）連續 30 秒。"""
    r = Rig(power=MockPower())
    body = r.h.core.body
    read, volts = body.read, [8.0]
    body.read = lambda *a, **k: replace(read(*a, **k), voltage_v=volts[0])
    r.h.run(15)
    r.go("show", CARD)
    assert r.svc.view()["phase"] == "showing"
    volts[0] = 7.0
    r.h.run(20)
    r.turn(2)
    assert r.svc.view()["on"], "還沒連續 30 秒，瞬間壓降不關"
    n = len(r.h.sent)
    r.h.run(25)
    r.turn(2)
    r.h.run(0.06)
    assert not r.svc.view()["on"] and not r.power.on
    assert pick(r.h.sent[n:], "event", event="show_ended")[0]["reason"] == "low_battery"
    ack = pick(r.go("show", CARD, "req_projector2"), "ack")[0]
    assert (ack["status"], ack["reason"], ack["cause"]) == ("rejected", "low_battery", "low_battery")
    volts[0] = 8.0
    r.h.run(45)
    assert pick(r.go("show", CARD, "req_projector3"), "ack")[0]["status"] == "accepted"
