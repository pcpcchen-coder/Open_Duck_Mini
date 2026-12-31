"""紅外線開關投影機：編碼、送出、按鍵的時間與狀態。假的發射器、假的時間、假的 ioctl；沒有接過硬體。"""
from array import array
from dataclasses import replace

import pytest
from duck_projector import controller as C
from duck_projector import ir
from duck_projector.controller import Projector
from duck_projector.output import MockHdmi, MockScreen
from duck_projector.power import MockPower, PowerError
from duck_projector.settings import CHOICES, Settings
from duck_projector.stage import InlineStage

IR = Settings(enabled=True, power="ir", warmup_s=10, hold_s=60)
POWER, SOURCE, UP, OK = ((0x00, c) for c in (0xA8, 0x97, 0x95, 0x9E))


@pytest.fixture(autouse=True)
def no_drawing(monkeypatch):
    monkeypatch.setattr("duck_projector.stage.compose", lambda c, s, size: c.kind)
    monkeypatch.setattr(C, "font_problem", lambda: None)
    monkeypatch.setattr(C, "check_text", lambda c: None)


class Rig:
    """`self.sent`：[(第幾秒, 遙控碼)]。"""

    def __init__(self, settings=IR, other=None):
        self.now, self.sent, self.events = 0.0, [], []
        self.sender, self.hdmi, self.screen = ir.MockSender(), MockHdmi(), MockScreen()
        send = self.sender.send
        self.sender.send = lambda *code: (send(*code), self.sent.append((round(self.now, 1), code)))
        self.power = ir.IrPower(self.sender, settings, other, lambda: self.now, self.sleep)
        self.p = Projector(InlineStage(self.screen), self.hdmi, self.power, settings, lambda *a: self.events.append(a), lambda: self.now)

    def sleep(self, s):
        self.now += s

    def run(self, s, dt=0.5):
        end = self.now + s
        while self.now < end:
            self.now += dt
            self.p.step()

    def show(self):
        return self.p.show({"kind": "test"}, "r1")

    def codes(self):
        return [c for _, c in self.sent]

    def times(self):
        return [t for t, _ in self.sent]


# ---------------------------------------------------------------- 編碼與裝置
def test_nec_frame_decodes_back_and_has_the_right_length():
    for codes in ir.CODES.values():
        for address, command in codes.values():
            f = ir.nec(address, command)
            assert len(f) == 67 and f[:2] == [9000, 4500] and f[-1] == 560  # 奇數個：核心只收以亮結束的
            assert set(f[2::2]) == {560}
            bits = [space > 1000 for space in f[3:-1:2]]
            got = [sum(b << i for i, b in enumerate(bits[n:n + 8])) for n in range(0, 32, 8)]
            assert got == [address, address ^ 0xFF, command, command ^ 0xFF]
            assert 67_000 < sum(f) < 69_000  # 兩兩反相，所以每個鍵一樣長


def test_code_sets_match_the_settings_choices():
    assert set(ir.CODES) == set(CHOICES["ir_code"])
    assert all({"power", *ir.HDMI_KEYS} == set(c) for c in ir.CODES.values())


class FakeIoctl:
    def __init__(self, features):
        self.features, self.calls = list(features), []

    def __call__(self, fd, request, buf, mutate):
        if request == ir._GET_FEATURES:
            buf[0] = self.features.pop(0)
        else:
            self.calls.append((request, buf[0]))


def test_lirc_skips_receivers_and_writes_pulses(tmp_path):
    for n in "01":
        (tmp_path / f"lirc{n}").write_bytes(b"")
    fake = FakeIoctl([0x40000, 0x302])  # 第一個只能收，第二個能送
    ir.LircSender(str(tmp_path / "lirc*"), fake).send(0x00, 0xA8)
    assert (tmp_path / "lirc0").read_bytes() == b""
    assert list(array("I", (tmp_path / "lirc1").read_bytes())) == ir.nec(0x00, 0xA8)
    assert fake.calls == [(ir._SET_SEND_MODE, 2), (ir._SET_SEND_CARRIER, 38000), (ir._SET_SEND_DUTY, 33)]


def test_lirc_errors_have_their_own_codes(tmp_path):
    with pytest.raises(PowerError, match="ir_missing"):
        ir.LircSender(str(tmp_path / "none*")).send(0, 0xA8)
    dev = tmp_path / "lirc0"
    dev.write_bytes(b"")
    with pytest.raises(PowerError, match="ir_missing"):  # 只有接收頭
        ir.LircSender(str(dev), FakeIoctl([0x40000])).send(0, 0xA8)

    def broken(*a):
        raise OSError("io")
    with pytest.raises(PowerError, match="ir_send_failed"):
        ir.LircSender(str(dev), broken).send(0, 0xA8)


def test_lirc_permission_denied(tmp_path, monkeypatch):
    (tmp_path / "lirc0").write_bytes(b"")

    def deny(*a):
        raise PermissionError
    monkeypatch.setattr(ir.os, "open", deny)
    with pytest.raises(PowerError, match="ir_denied"):
        ir.LircSender(str(tmp_path / "lirc*")).send(0, 0xA8)


# ---------------------------------------------------------------- 開、關
def test_power_key_on_and_off_and_state_stays_unknown():
    r = Rig()
    assert r.show().ok and r.sent == [(0.0, POWER)] and r.p.view()["power"] == "unknown"
    r.run(12)
    assert r.p.state == "showing" and r.events[0][4]["power"] == "unknown"
    r.p.off()
    assert r.codes() == [POWER, POWER] and not r.screen.on
    r.run(60)
    assert len(r.sent) == 2


def test_two_presses_to_switch_off():
    r = Rig(replace(IR, ir_off_presses=2))
    r.show()
    r.run(12)
    r.p.off()
    r.run(5)
    assert r.codes() == [POWER] * 3 and r.times()[2] - r.times()[1] >= ir.GAP_S


def test_hdmi_keys_are_sent_before_the_picture():
    r = Rig(replace(IR, ir_hdmi_keys=True))
    assert r.show().expect_s == 52.5  # 8＋1.5＋1.5＋1.5 比暖機 10 秒久，再加等畫面最多 10 秒、畫圖最多 30 秒
    while r.p.state == "warming":
        r.run(0.5)
    assert r.codes() == [POWER, SOURCE, UP, OK] and r.times() == [0, 8, 9.5, 11] and r.now >= 12.5


def test_other_code_set():
    r = Rig(replace(IR, ir_code="1d", ir_hdmi_keys=True))
    r.show()
    r.run(13)
    assert r.codes() == [(2, 0x1D), (2, 0x1F), (2, 0x09), (2, 0x0B)]


def test_off_while_booting_waits_until_keys_are_heard():
    """剛按開機就要求關：太早按會漏收，投影機就一直開著。"""
    r = Rig(replace(IR, ir_hdmi_keys=True))
    r.show()
    r.run(1)
    r.p.off()
    assert not r.screen.on and r.codes() == [POWER]
    r.run(10)
    assert r.codes() == [POWER, POWER] and r.times()[1] >= 8  # 訊號源的鍵不送了


def test_on_again_right_after_off_waits_and_starts_warmup_from_the_real_press():
    r = Rig()
    r.show()
    r.run(12)
    r.p.off()
    off_at = r.times()[-1]
    assert r.show().expect_s == 58  # 等 8 秒才按得到＋暖機 10＋等畫面 10＋畫圖 30
    r.run(8)
    assert r.times()[-1] >= off_at + 8 and len(r.sent) == 3
    r.run(9)
    assert r.p.state == "warming"
    r.run(3)
    assert r.p.state == "showing"


def test_off_cancels_an_on_that_was_never_sent():
    r = Rig()
    r.show()
    r.run(12)
    r.p.off()
    r.show()
    r.run(1)
    r.p.off()
    r.run(30)
    assert len(r.sent) == 2  # 開、關各一次；沒送出去的開機不用再關


def test_a_stuck_thread_does_not_squeeze_keys_together():
    r = Rig(replace(IR, ir_hdmi_keys=True))
    r.show()
    r.now += 60  # 執行緒卡了一分鐘
    for _ in range(20):
        r.p.step()
        r.now += 0.5
    assert all(b - a >= ir.GAP_S for a, b in zip(r.times(), r.times()[1:]))


def test_close_waits_and_sends_the_off_key():
    r = Rig()
    r.show()
    r.run(1)
    r.p.close()
    assert r.codes() == [POWER, POWER] and r.times()[1] == 8
    r = Rig(replace(IR, ir_boot_s=15))
    r.show()
    r.p.close()
    assert len(r.sent) == 2 and r.now <= ir.FLUSH_S  # 等不了那麼久也還是送


# ---------------------------------------------------------------- 失敗
def test_no_transmitter_fails_with_power_failed():
    r = Rig()
    r.sender.error = "ir_missing"
    assert r.show().ok
    r.run(1)
    assert r.p.state == "off" and [e[3] for e in r.events] == ["power_failed"] and not r.p.power_off_failed  # 沒送出去就沒有要關的


def test_failure_after_the_picture_went_off_is_still_reported():
    r = Rig(replace(IR, ir_off_presses=2))
    r.show()
    r.run(12)
    r.p.off()
    r.sender.error = "ir_send_failed"
    r.run(3)
    assert r.p.view()["power_off_failed"] and r.p.last_error == "power_off_failed"


def test_failure_in_the_middle_of_hdmi_keys():
    r = Rig(replace(IR, ir_hdmi_keys=True))
    r.show()
    r.sender.error = "ir_send_failed"
    r.run(9)
    assert r.p.state == "off" and r.events[0][3] == "power_failed" and r.p.power_off_failed  # 開機鍵送了，關不掉


# ---------------------------------------------------------------- 反過來的時候、換設定
def test_press_resyncs_without_changing_what_the_duck_believes():
    r = Rig()
    r.show()
    r.run(12)  # 假設開機鍵漏收了
    assert r.p.press_power() is None and r.p.state == "showing"
    assert r.p.press_power() == "ir_busy"
    r.run(9)
    r.p.off()
    assert r.codes() == [POWER] * 3


def test_press_needs_the_switch_and_ir_mode():
    assert Rig(replace(IR, enabled=False)).p.press_power() == "projector_disabled"
    assert Rig(replace(IR, power="none")).p.press_power() == "ir_disabled"
    r = Rig()
    r.sender.error = "ir_missing"
    assert r.p.press_power() == "ir_missing"
    r.p.close()
    assert r.p.press_power() == "projector_closed"


def test_leaving_ir_mode_while_on_still_switches_off():
    r = Rig()
    r.show()
    r.run(12)
    r.p.configure(replace(IR, power="none"))
    r.p.off()
    assert r.codes() == [POWER, POWER]
    r.run(10)
    r.show()
    r.run(12)
    assert len(r.sent) == 2


def test_mode_none_leaves_it_to_the_other_backend():
    other = MockPower()
    r = Rig(replace(IR, power="none"), other)
    r.show()
    assert other.on and r.sent == [] and r.p.view()["power"] == "on"
    r.p.off()
    assert not other.on and r.sent == []


def test_ir_does_not_need_hdmi_before_switching_on():
    """待機中的投影機可能偵測不到：先開機，暖機完再看。"""
    r = Rig()
    r.hdmi.state = "disconnected"
    assert r.p.blocked() is None
    r.power.configure(replace(IR, power="none"))
    assert r.p.blocked() == "hdmi_disconnected"


def test_settings_reject_bad_values():
    for bad in ({"power": "gpio"}, {"ir_code": "xx"}, {"ir_off_presses": 3}, {"ir_boot_s": 1}, {"ir_hdmi_keys": 1}):
        with pytest.raises(ValueError):
            replace(IR, **bad)
