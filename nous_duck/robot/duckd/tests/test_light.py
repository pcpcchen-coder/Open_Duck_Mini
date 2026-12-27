"""鴨子燈（light.py）。GPIO 是假的（mock）：驗證邏輯，不驗證硬體。"""
import argparse
import re
import sys
import types

import pytest

from conftest import REPO, make_harness
from duckd import ctl, light as L
from duckd.localctl import handle


class FakePin:
    """記下每次寫入；可以設成打不開、寫不進去、回讀固定。"""

    mock = False
    made: list["FakePin"] = []
    fail_open = fail_write = False
    stuck: bool | None = None

    def __init__(self, pin):
        if type(self).fail_open:
            raise OSError("busy")
        self.pin, self.level, self.writes, self.closed = pin, False, [], False
        type(self).made.append(self)

    def write(self, on):
        if type(self).fail_write:
            raise OSError("io")
        self.writes.append(on)
        self.level = on

    def read(self):
        return self.level if type(self).stuck is None else type(self).stuck

    def close(self):
        self.closed = True


@pytest.fixture
def pin():
    cls = type("P", (FakePin,), {"made": []})
    return cls


def test_starts_off_and_switches_with_readback(pin):
    li = L.Light(backend=pin)
    assert li.open() and pin.made[0].pin == 16
    assert (li.view()["on"], li.view()["status"], li.view()["reason"]) == (False, "degraded", L.UNVERIFIED)
    assert li.set(True) is True and li.view()["on"] is True
    assert li.set(True) is True  # 重複送一樣的可以
    assert li.set(False) is False and li.view()["on"] is False
    assert len(pin.made) == 1


def test_reason_warns_about_heat_and_fits_the_protocol():
    assert "temperature not measured" in L.UNVERIFIED and len(L.UNVERIFIED) <= 120


def test_close_turns_off_and_refuses_later_commands(pin):
    li = L.Light(backend=pin)
    li.set(True)
    li.close()
    assert pin.made[0].writes[-1] is False and pin.made[0].closed
    with pytest.raises(L.LightError) as e:
        li.set(True)
    assert e.value.cause == "light_closed" and len(pin.made) == 1


def test_open_failure_is_reported_and_retried(pin):
    pin.fail_open = True
    li = L.Light(backend=pin)
    assert li.open() is False
    v = li.view()
    assert (v["on"], v["status"]) == (None, "unsupported") and "打不開" in v["reason"]
    pin.fail_open = False
    assert li.set(True) is True and li.view()["problem"] is None


def test_write_failure_and_mismatch_are_not_success(pin):
    li = L.Light(backend=pin)
    li.open()
    pin.fail_write = True
    with pytest.raises(L.LightError) as e:
        li.set(True)
    assert e.value.cause == "light_write_failed" and pin.made[0].closed
    pin.fail_write, pin.stuck = False, False
    with pytest.raises(L.LightError) as e:
        li.set(True)
    assert e.value.cause == "light_readback_mismatch" and li.view()["on"] is False


@pytest.mark.parametrize("n", [2, 3, 5, 6, 7, 8, 9, 10, 11, 26, 28, -1])
def test_pins_already_wired_to_something_are_never_opened(pin, n):
    assert L.Light(n, pin).open() is False and pin.made == []


def test_args():
    def parse(*a):
        p = argparse.ArgumentParser()
        L.add_args(p)
        return L.from_args(p.parse_args(a))

    assert parse() is None
    li = parse("--light", "gpio")
    assert (li.pin, li.backend, li.mock) == (16, L.GpiodPin, False)
    li = parse("--light", "mock", "--light-pin", "25")
    assert li.open() and li.set(True) and (li.pin, li.view()["status"]) == (25, "mock")


def test_local_command_and_status(pin):
    h = make_harness()
    assert handle(h.core, None, {"cmd": "light", "on": True})["cause"] == "light_disabled"
    assert handle(h.core, None, {"cmd": "status"})["light"] is None
    h.core.light = L.Light(backend=pin)
    h.core.light.open()
    r = handle(h.core, None, {"cmd": "light", "on": True})
    assert r["ok"] and r["light"]["on"] is True
    assert handle(h.core, None, {"cmd": "status"})["light"]["on"] is True
    assert handle(h.core, None, {"cmd": "light"})["light"]["on"] is True  # 只看狀態，不改
    assert handle(h.core, None, {"cmd": "light", "on": 1})["cause"] == "invalid"
    pin.stuck = True
    r = handle(h.core, None, {"cmd": "light", "on": False})
    assert (r["ok"], r["cause"]) == (False, "light_readback_mismatch")


def test_stop_and_estop_leave_the_light_alone(pin):
    h = make_harness()
    h.core.light = L.Light(backend=pin)
    h.core.light.set(True)
    h.open()
    h.cmd("stop")
    h.core.local_estop("test", h.t)
    h.run(1.0)
    assert h.core.light.view()["on"] is True and pin.made[0].writes == [True]


def last(h, kind):
    return [m for m in h.sent if m["type"] == kind][-1]


def test_without_the_light_nothing_is_added_to_messages():
    h = make_harness()
    h.open()
    h.run(1.2)
    assert h.sent and all("light" not in m for m in h.sent)
    a = h.cmd("light", {"on": True})
    assert (a["status"], a["reason"], a["cause"]) == ("rejected", "unsupported", "light_disabled")


def test_nous_switches_the_light(pin):
    h = make_harness()
    h.core.light = L.Light(backend=pin)
    h.core.light.open()
    h.open()
    assert last(h, "hello")["light"] == {"status": "degraded", "reason": L.UNVERIFIED}
    for on in (True, True, False):
        a = h.cmd("light", {"on": on})
        assert a["status"] == "accepted" and a["applied"] == {"on": on} and "cause" not in a
        h.run(0.1)
        assert last(h, "state")["light"] == {"on": on, "mock": False}
    a = h.cmd("light", {"on": True, "duration_s": 5})
    assert (a["status"], a["reason"]) == ("rejected", "invalid") and h.core.light.view()["on"] is False


def test_local_switch_shows_in_the_next_state(pin):
    h = make_harness()
    h.core.light = L.Light(backend=pin)
    h.core.light.open()
    h.open()
    h.run(0.1)
    handle(h.core, None, {"cmd": "light", "on": True})
    h.run(1.2)
    assert last(h, "state")["light"]["on"] is True


def test_failures_to_nous_are_not_success(pin):
    h = make_harness()
    h.core.light = L.Light(backend=pin)
    h.core.light.open()
    h.open()
    pin.stuck = False
    a = h.cmd("light", {"on": True})
    assert (a["reason"], a["cause"]) == ("hardware_fault", "light_readback_mismatch") and "applied" not in a
    pin.stuck, pin.fail_write = None, True
    a = h.cmd("light", {"on": True})
    assert (a["reason"], a["cause"]) == ("hardware_fault", "light_write_failed")
    h.run(1.2)
    assert last(h, "state")["light"] == {"on": None, "mock": False}  # 不知道就是 null
    assert last(h, "hello")["light"]["status"] == "unsupported"  # 變了就重送 hello
    pin.fail_open = True
    assert h.cmd("light", {"on": True})["cause"] == "light_open_failed"
    pin.fail_open = pin.fail_write = False
    assert h.cmd("light", {"on": True})["applied"] == {"on": True}
    h.run(1.2)
    assert last(h, "hello")["light"]["status"] == "degraded"
    h.core.light.close()
    a = h.cmd("light", {"on": True})
    assert (a["reason"], a["cause"]) == ("unsupported", "light_closed")


def test_disconnect_keeps_the_light_and_mock_is_labelled():
    h = make_harness()
    h.core.light = L.Light(backend=L.MockPin)
    h.core.light.open()
    h.open()
    assert last(h, "hello")["light"]["status"] == "mock"
    h.cmd("light", {"on": True})
    h.core.on_close(h.t)
    h.heartbeats = False
    h.run(3.0)
    assert h.core.light.view()["on"] is True
    h.open()
    h.run(0.1)
    assert last(h, "state")["light"] == {"on": True, "mock": True}


@pytest.mark.parametrize("cmd,fields", [("light-on", {"on": True}), ("light-off", {"on": False}), ("light-status", {})])
def test_ctl(monkeypatch, capsys, cmd, fields):
    got = []
    monkeypatch.setattr(ctl, "request", lambda c, s, **f: got.append((c, f)) or {"ok": True})
    monkeypatch.setattr(sys, "argv", ["duckd-ctl", cmd])
    assert ctl.main() == 0 and got == [("light", fields)]


def test_off_after_exit(pin, capsys):
    """服務結束後跑的指令：接 duckd 的全部參數；沒有 --light gpio 就不碰 GPIO。"""
    assert L.main(["off", "--tracks", "--voice-port", "8765"], pin) == 0 and pin.made == []
    assert L.main(["off", "--light", "mock"], pin) == 0 and pin.made == []
    assert L.main(["off", "--tracks", "--light", "gpio", "--light-pin", "25"], pin) == 0
    assert pin.made[0].pin == 25 and set(pin.made[0].writes) == {False} and pin.made[0].closed
    pin.fail_open = True
    assert L.main(["off", "--light", "gpio"], pin) == 1 and "關不掉" in capsys.readouterr().err


def test_service_unit_turns_the_light_off_after_exit():
    text = (REPO / "nous_duck/robot/deploy/pi4/deploy_duckd.sh").read_text()
    assert re.search(r"^ExecStopPost=-\S+/python -m duckd\.light off \$EXTRA \\\$DUCKD_TEST_ARGS$", text, re.M)
    start = re.search(r"^ExecStart=.*-m duckd (.*)$", text, re.M).group(1)
    assert start.endswith(r"$EXTRA \$DUCKD_TEST_ARGS")  # 兩邊看到的燈參數要一樣


def test_gpiod_backend_calls(monkeypatch):
    """真的後端對 gpiod 2.x 的呼叫（gpiod 是假的）：用線名找晶片，要求時就是低電位。"""
    calls = []

    class Req:
        v = "lo"

        def set_value(self, p, v):
            self.v = v

        def get_value(self, p):
            return self.v

        def release(self):
            calls.append("release")

    class Chip:
        def __init__(self, path):
            if path != "/dev/gpiochip0":
                raise OSError

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return None

        def line_offset_from_id(self, name):
            assert name == "GPIO16"
            return 16

    def request_lines(path, consumer, config):
        calls.append((path, consumer, config))
        return Req()

    line = types.ModuleType("gpiod.line")
    line.Direction = types.SimpleNamespace(OUTPUT="out")
    line.Value = types.SimpleNamespace(ACTIVE="hi", INACTIVE="lo")
    mod = types.ModuleType("gpiod")
    mod.Chip, mod.request_lines, mod.line = Chip, request_lines, line
    mod.LineSettings = lambda direction, output_value: (direction, output_value)
    monkeypatch.setitem(sys.modules, "gpiod", mod)
    monkeypatch.setitem(sys.modules, "gpiod.line", line)
    li = L.Light()
    assert li.open() and calls == [("/dev/gpiochip0", "duck-light", {16: ("out", "lo")})]
    assert li.set(True) and li.set(False) is False
    li.close()
    assert calls[-1] == "release"
