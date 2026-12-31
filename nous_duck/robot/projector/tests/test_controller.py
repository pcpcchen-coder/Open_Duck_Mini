"""狀態機：假的時間、假的畫面、假的 HDMI 與電源。"""
import logging
import os
import signal
import time

import pytest
from duck_projector import controller as C
from duck_projector.controller import Projector
from duck_projector.output import FbScreen, MockHdmi, MockScreen, ScreenError
from duck_projector.power import MockPower, NoPower
from duck_projector.settings import Settings
from duck_projector.stage import InlineStage, ProcessStage

CARD = {"kind": "card", "title": "晚餐", "lines": ["機密內容"]}
TEST = {"kind": "test"}
ON = Settings(enabled=True)


@pytest.fixture(autouse=True)
def no_drawing(monkeypatch):
    """狀態機的測試不需要真的畫，也不需要字型。"""
    monkeypatch.setattr("duck_projector.stage.compose", lambda c, s, size: (c.kind, s.rotation))
    monkeypatch.setattr(C, "font_problem", lambda: None)
    monkeypatch.setattr(C, "check_text", lambda c: None)


class Slow(InlineStage):
    """畫圖要等 `finish()` 才好。"""

    def __init__(self, screen):
        super().__init__(screen)
        self.wait = True

    def poll(self):
        return None if self.wait else super().poll()


class Rig:
    def __init__(self, settings=ON, power=None, stage=None):
        self.now, self.events = 100.0, []
        self.screen, self.hdmi, self.power = MockScreen(), MockHdmi(), power or MockPower()
        self.stage = (stage or InlineStage)(self.screen)
        self.p = Projector(self.stage, self.hdmi, self.power, settings, lambda *a: self.events.append(a), lambda: self.now)

    def run(self, s, dt=0.5):
        end = self.now + s
        while self.now < end:
            self.now += dt
            self.p.step()

    def names(self):
        return [(n, rid, reason) for _, n, rid, reason, _ in self.events]


def test_normal_flow_waits_for_warmup_then_holds_then_turns_off():
    r = Rig()
    reply = r.p.show(CARD, "r1")
    assert reply.ok and reply.expect_s == 50 and r.power.on and r.screen.on and r.screen.shown == 0
    assert r.p.view() == {"ready": True, "on": True, "kind": None, "request_id": None, "power_off_failed": False,
                          "hdmi": "connected", "power": "on", "mock": True}
    r.run(9)
    assert r.screen.shown == 0 and not r.events
    r.run(2)
    assert r.screen.shown == 1 and r.p.view()["kind"] == "card"
    assert r.events == [("nous", "show_result", "r1", None, {"ok": True, "kind": "card", "mock": True, "hdmi": "connected", "power": "on"})]
    r.run(58)
    assert r.p.view()["on"]
    r.run(4)
    assert not r.power.on and not r.screen.on and r.p.view()["kind"] is None
    assert r.names()[1:] == [("show_ended", "r1", "hold")]


def test_new_content_replaces_without_warming_up_again():
    r = Rig()
    r.p.show(CARD, "r1")
    r.run(12)
    assert r.p.show(TEST, "r2").expect_s == 30
    r.run(1)
    assert r.screen.last[0] == "test" and r.names() == [("show_result", "r1", None), ("show_result", "r2", None)]
    r.run(59)
    assert r.p.view()["on"]  # 停留時間從新的那張重算


def test_every_accepted_show_gets_exactly_one_result():
    r = Rig()
    for i in range(3):
        assert r.p.show(TEST, f"r{i}").ok
    r.run(12)
    r.p.show(TEST, "r3")
    r.p.off()
    r.p.off()
    assert r.names() == [("show_result", "r0", "superseded"), ("show_result", "r1", "superseded"), ("show_result", "r2", None),
                         ("show_result", "r3", "cancelled"), ("show_ended", "r2", "requested")]


def test_replaced_while_still_drawing_shows_the_new_one():
    r = Rig(stage=Slow)
    r.p.show(CARD, "r1")
    r.run(11)
    r.p.show(TEST, "r2")
    r.stage.wait = False
    r.run(2)
    assert r.screen.last[0] == "test" and r.names() == [("show_result", "r1", "superseded"), ("show_result", "r2", None)]


def test_off_while_warming_up():
    r = Rig()
    r.p.show(CARD, "r1")
    r.p.off()
    assert r.names() == [("show_result", "r1", "cancelled")] and not r.power.on and r.screen.shown == 0


@pytest.mark.parametrize("hold,max_on,after,on", [(0, 0, 5000, True), (0, 100, 101, False), (0, 100, 95, True)])
def test_limits_are_optional(hold, max_on, after, on):
    r = Rig(Settings(enabled=True, hold_s=hold, max_on_s=max_on))
    r.p.show(TEST, "r1")
    r.run(after)
    assert r.p.view()["on"] is on
    if not on:
        assert r.names()[-1] == ("show_ended", "r1", "max_on")


def test_refusals_say_the_real_reason(monkeypatch):
    r = Rig(Settings(), power=NoPower())
    assert r.p.show(TEST).cause == "projector_disabled" and r.p.hello() is None
    r.p.configure(ON)
    for state, cause in (("disconnected", "hdmi_disconnected"), ("unknown", "hdmi_unknown")):
        r.hdmi.state = state
        assert r.p.show(TEST).cause == cause == r.p.view()["reason"] and r.p.hello()["status"] == "unsupported"
    r.hdmi.state = "connected"
    assert r.p.show({"kind": "card"}).cause == "bad_content"
    monkeypatch.setattr(C, "font_problem", lambda: "font_missing")
    assert r.p.show(TEST).cause == "font_missing"
    monkeypatch.setattr(C, "font_problem", lambda: None)
    monkeypatch.setattr(r.screen, "available", lambda: False)
    assert r.p.show(TEST).cause == "screen_unavailable"
    r.p.close()
    assert r.p.show(TEST).cause == "projector_closed"
    assert not r.events and not r.screen.on


def test_unpowered_projector_may_be_undetected_until_warm():
    r = Rig()
    r.hdmi.state = "disconnected"
    assert r.p.show(TEST, "r1").ok and r.p.show(TEST, "r2").ok
    r.now += 5
    r.hdmi.state = "connected"
    r.run(7)
    assert r.names()[-1] == ("show_result", "r2", None)


def test_still_undetected_after_warmup_is_a_failure():
    r = Rig()
    r.hdmi.state = "disconnected"
    r.p.show(TEST, "r1")
    r.run(19)
    assert not r.events and r.power.on
    r.run(2)
    assert r.names() == [("show_result", "r1", "hdmi_disconnected")] and not r.power.on
    assert r.p.last_error == "hdmi_disconnected"


def test_no_framebuffer_without_hdmi_is_reported_as_unplugged(monkeypatch):
    r = Rig(power=NoPower())
    monkeypatch.setattr(r.screen, "available", lambda: False)
    r.hdmi.state = "disconnected"
    assert r.p.show(TEST).cause == "hdmi_disconnected" == r.p.view()["reason"]


@pytest.mark.parametrize("appears", [5, 15])  # 暖機中，或暖機完還在等的時候
def test_power_key_goes_out_before_the_framebuffer_exists(monkeypatch, appears):
    """關著的投影機可能不被偵測到，那時沒有畫面記憶體：先開機，等它出現再畫。"""
    r = Rig()
    there = []
    monkeypatch.setattr(r.screen, "available", lambda: bool(there))
    r.hdmi.state = "disconnected"
    assert r.p.show(TEST, "r1").ok and r.power.on and not r.screen.on
    r.run(appears)
    r.hdmi.state = "connected"
    assert r.p.show(TEST, "r2").ok  # 剛接上，畫面記憶體還沒好
    there.append(1)
    r.run(1)
    assert r.screen.on, "一出現就先變黑"
    r.run(6)
    assert r.names() == [("show_result", "r1", "superseded"), ("show_result", "r2", None)]


def test_connected_but_no_framebuffer_ever(monkeypatch):
    r = Rig()
    monkeypatch.setattr(r.screen, "available", lambda: False)
    assert r.p.show(TEST).cause == "screen_unavailable" and not r.power.on
    r.hdmi.state = "disconnected"
    r.p.show(TEST, "r1")
    r.hdmi.state = "connected"
    r.run(21)
    assert r.names() == [("show_result", "r1", "screen_unavailable")] and not r.power.on and not r.p.view()["on"]


def test_unplugged_while_showing_but_a_blip_is_ignored():
    r = Rig()
    r.p.show(TEST, "r1")
    r.run(12)
    r.hdmi.state = "disconnected"
    r.run(1)
    r.hdmi.state = "connected"
    r.run(3)
    assert r.p.view()["on"]
    r.hdmi.state = "disconnected"
    r.run(3)
    assert r.names()[-1] == ("show_ended", "r1", "hdmi_disconnected") and not r.power.on


def test_power_failures():
    r = Rig()
    r.power.fail = True
    assert r.p.show(TEST, "r1").ok and not r.events  # ack 先走，結果在下一次 step
    r.p.step()
    assert r.names() == [("show_result", "r1", "power_failed")] and not r.p.view()["on"]
    r = Rig()
    r.p.show(TEST, "r1")
    r.run(12)
    r.power.fail = True
    r.p.off()
    assert r.events[-1][4] == {"power_off_failed": True} and r.p.last_error == "power_off_failed"
    assert r.p.view()["power_off_failed"] and not r.p.view()["on"]
    r.power.fail = False
    r.p.show(TEST, "r2")
    assert not r.p.view()["power_off_failed"]


def test_screen_failures(monkeypatch):
    def boom(*a):
        raise ScreenError("screen_write_failed", "x")

    r = Rig()
    monkeypatch.setattr(r.screen, "show", boom)
    r.p.show(TEST, "r1")
    r.run(12)
    assert r.names() == [("show_result", "r1", "screen_write_failed")] and not r.power.on
    r = Rig()
    monkeypatch.setattr(r.screen, "start", boom)
    r.p.show(TEST, "r1")
    r.p.step()
    assert r.names() == [("show_result", "r1", "screen_write_failed")] and not r.power.on


def test_failed_replacement_turns_everything_off(monkeypatch):
    r = Rig()
    r.p.show(CARD, "r1")
    r.run(12)
    r.p.show(TEST, "r2")
    v = r.p.view()
    assert (v["kind"], v["request_id"]) == ("card", "r1")  # 新的還沒好，正在顯示的還是舊的

    def boom(*a):
        raise ScreenError("screen_write_failed", "x")

    monkeypatch.setattr(r.screen, "show", boom)
    r.run(2)
    assert r.names()[1:] == [("show_result", "r2", "screen_write_failed"), ("show_ended", "r1", "screen_failed")]
    v = r.p.view()
    assert (v["on"], v["kind"], v["request_id"]) == (False, None, None)


def test_off_says_whether_there_was_anything_to_turn_off():
    r = Rig()
    assert r.p.off() is False
    r.p.show(TEST, "r1")
    assert r.p.off() is True and r.p.off() is False


def test_drawing_too_long_times_out():
    r = Rig(stage=Slow)
    r.p.show(TEST, "r1")
    r.run(30)
    assert r.names() == [("show_result", "r1", "timeout")] and not r.power.on


def test_tuning_redraws_without_a_second_result_and_disabling_turns_off():
    r = Rig()
    r.p.show(TEST, None, "local")
    r.run(12)
    r.p.configure(Settings(enabled=True, rotation=90))
    r.run(1)
    assert r.screen.last == ("test", 90) and r.screen.shown == 2 and len(r.events) == 1
    r.p.configure(Settings(enabled=True, rotation=90, hold_s=30))
    r.run(1)
    assert r.screen.shown == 2  # 只改時間不重畫
    r.p.configure(Settings())
    assert [e[:2] + (e[3],) for e in r.events] == [("local", "show_result", None), ("local", "show_ended", "disabled")] and not r.power.on


def test_no_power_control_is_reported_as_unknown():
    r = Rig(power=NoPower())
    r.p.show(TEST, "r1")
    r.run(12)
    assert r.p.view()["power"] == "unknown" == r.events[0][4]["power"]


def test_log_has_no_content(caplog):
    caplog.set_level(logging.DEBUG)
    r = Rig()
    r.p.show(CARD, "r1")
    r.run(80)
    r.p.show({"kind": "card", "title": "機密內容" * 9})
    assert "投影：card，大小 6" in caplog.text and "機密" not in caplog.text and "晚餐" not in caplog.text


def test_render_error_reports_only_the_type(monkeypatch, caplog):
    def bad(*a):
        raise ValueError("機密內容")

    monkeypatch.setattr("duck_projector.stage.compose", bad)
    r = Rig()
    r.p.show(CARD, "r1")
    r.run(12)
    assert r.names() == [("show_result", "r1", "render_failed")] and "機密" not in caplog.text and "ValueError" in caplog.text


# ---- 真的子行程（畫面是假的畫面記憶體檔案） ----
W, H = 64, 48


def fake_ioctl(fd, req, arg):
    import struct

    v = [0] * 40
    v[0], v[1], v[6], v[8] = W, H, 32, 16
    return struct.pack("40I", *v)


@pytest.fixture
def fb_file(tmp_path):
    (tmp_path / "stride").write_text(str(W * 4))
    dev = tmp_path / "fb0"
    dev.write_bytes(b"\xee" * W * H * 4)
    return dev, ProcessStage(FbScreen, str(dev), str(tmp_path), fake_ioctl)


def picture():
    import base64

    from duck_projector.content import parse
    from duck_projector.preview import sample_jpeg

    return parse({"kind": "image", "jpeg_b64": base64.b64encode(sample_jpeg()).decode()})


def wait_result(stage, s=20):
    end = time.monotonic() + s
    while time.monotonic() < end:
        r = stage.poll()
        if r is not None:
            return r
        time.sleep(0.02)
    raise AssertionError("子行程沒有回報")


def lit(dev):
    return any(dev.read_bytes())


def test_child_process_draws_and_goes_black(fb_file):
    dev, stage = fb_file
    stage.start()
    stage.draw(picture(), ON)
    assert wait_result(stage) == "" and lit(dev)
    stage.stop()
    stage.stop()
    assert not lit(dev)


@pytest.mark.parametrize("sig", (signal.SIGKILL, signal.SIGTERM))
def test_child_killed_is_noticed_and_the_picture_does_not_stay(fb_file, sig):
    dev, stage = fb_file
    stage.start()
    stage.draw(picture(), ON)
    assert wait_result(stage) == ""
    os.kill(stage._proc.pid, sig)
    stage._proc.join(5)
    assert wait_result(stage) == "screen_write_failed"
    stage.stop()
    assert not lit(dev)


def test_child_reports_a_screen_that_cannot_open(tmp_path):
    stage = ProcessStage(FbScreen, str(tmp_path / "nope"), str(tmp_path), fake_ioctl)
    assert not stage.available()
    stage.start()
    stage.draw(picture(), ON)
    assert wait_result(stage) == "screen_unavailable"
    stage.stop()


KILLED_PARENT = """
import os, signal, sys
sys.path[:0] = [{root!r}, {tests!r}]
from duck_projector.output import FbScreen
from duck_projector.stage import ProcessStage
from test_controller import ON, fake_ioctl, picture, wait_result
if __name__ == "__main__":
    s = ProcessStage(FbScreen, {dev!r}, {sysfs!r}, fake_ioctl)
    s.start()
    s.draw(picture(), ON)
    assert wait_result(s) == ""
    assert any(open({dev!r}, "rb").read())
    print("lit", flush=True)
    os.kill(os.getpid(), signal.SIGKILL)
"""


def test_picture_goes_away_when_the_parent_is_killed(fb_file, tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    dev, _ = fb_file
    tests = Path(__file__).resolve().parent
    script = tmp_path / "parent.py"
    script.write_text(KILLED_PARENT.format(root=str(tests.parent), tests=str(tests), dev=str(dev), sysfs=str(tmp_path)))
    out = subprocess.run([sys.executable, str(script)], stdout=subprocess.PIPE, timeout=60)
    assert out.returncode == -signal.SIGKILL and out.stdout == b"lit\n"
    end = time.monotonic() + 10
    while lit(dev) and time.monotonic() < end:
        time.sleep(0.05)
    assert not lit(dev)


def test_low_battery_turns_off_and_refuses_until_it_recovers():
    r = Rig()
    r.p.show(CARD, "r1")
    r.run(12)
    r.p.set_low_battery(True)
    assert not r.power.on and not r.screen.on and r.names()[-1] == ("show_ended", "r1", "low_battery")
    assert r.p.show(CARD, "r2").cause == "low_battery" and r.p.view()["reason"] == "low_battery"
    r.p.set_low_battery(False)
    assert r.p.show(CARD, "r3").ok
    r.p.set_low_battery(True)  # 暖機中：從沒顯示過，只有 show_result
    assert r.names()[-1] == ("show_result", "r3", "low_battery") and not r.power.on


def test_framebuffer_that_appears_late_with_a_real_child(tmp_path):
    """真的子行程：檔案在暖機中才出現，之後照常畫、照常變黑。"""
    (tmp_path / "stride").write_text(str(W * 4))
    dev, hdmi, power, events = tmp_path / "fb0", MockHdmi("disconnected"), MockPower(), []
    p = Projector(ProcessStage(FbScreen, str(dev), str(tmp_path), fake_ioctl), hdmi, power,
                  Settings(enabled=True, warmup_s=0.3), lambda *a: events.append(a))
    try:
        assert p.show(TEST, "r1").ok and power.on
        p.step()
        dev.write_bytes(b"\xee" * W * H * 4)
        hdmi.state = "connected"
        end = time.monotonic() + 20
        while not events and time.monotonic() < end:
            p.step()
            time.sleep(0.02)
        assert [e[1:4] for e in events] == [("show_result", "r1", None)] and lit(dev)
    finally:
        p.close()
    assert not lit(dev) and not power.on
