"""硬體輸出（假匯流排，mock）：每筆 ≤ 32 位元組、每筆之間 ≥ 2 ms、畫面沒變不送、走路時不碰匯流排、
螢幕沒接時安靜退避。luma.oled 是真的（SH1106、SSD1306 兩種），只有 smbus2 換成假的。"""
import logging

import pytest
from PIL import Image

from duck_status_display import output, render
from duck_status_display.output import BACKOFF_S, MAX_BLOCK, Oled, PacedBus
from duck_status_display.render import Screen

from conftest import FakeClock, FakeSMBus


def _oled(driver="sh1106", absent=False):
    c = FakeClock()
    buses = []

    def open_bus(n):
        b = FakeSMBus(absent=absent, clock=c)
        buses.append(b)
        return b

    o = Oled(3, 0x3C, driver, 0, open_bus=open_bus, clock=c, sleep=c.sleep)
    return o, c, buses


def _img(text="電源"):
    return render.render(Screen(text, ("舵機 7.9V 正常", "", "Pi供電 正常"), right="1/4"))


@pytest.mark.parametrize("driver,per_frame", [("sh1106", 40), ("ssd1306", 33)])
def test_every_transaction_is_short_and_spaced(driver, per_frame):
    o, c, buses = _oled(driver)
    assert o.show(_img(), 102)
    bus = buses[0]
    blocks = [e for e in bus.log if e[1] == "block"]
    assert max(len(e[4]) for e in blocks) <= MAX_BLOCK
    times = [e[0] for e in bus.log]
    assert all(b - a >= output.GAP_S - 1e-9 for a, b in zip(times, times[1:]))
    n0 = len(bus.log)
    assert o.show(_img("溫度"), 102)
    frame = bus.log[n0:]
    assert len(frame) == per_frame  # SH1106：8 頁 ×（1 指令＋4 資料）；SSD1306：1 指令＋32 資料
    assert sum(len(e[4]) for e in frame if e[3] == 0x40) == 1024


def test_same_image_is_not_resent_and_contrast_only_when_changed():
    o, c, buses = _oled()
    o.show(_img(), 102)
    n = len(buses[0].log)
    o.show(_img(), 102)
    assert len(buses[0].log) == n
    o.show(_img(), 13)
    assert buses[0].log[n:] and all(e[3] == 0x00 for e in buses[0].log[n:])  # 只有指令（對比）


def test_off_sends_one_command_and_nothing_more():
    o, c, buses = _oled()
    o.show(_img(), 102)
    n = len(buses[0].log)
    assert o.off()
    assert buses[0].log[n:] == [(buses[0].log[n][0], "block", 0x3C, 0x00, [0xAE])]
    for _ in range(10):
        o.off()
    assert len(buses[0].log) == n + 1
    o.show(_img(), 102)  # 再亮：送「開顯示」（畫面沒變不重送）
    assert buses[0].log[-1][4] == [0xAF]


def test_absent_display_backs_off_quietly(caplog):
    caplog.set_level(logging.INFO, "duck_status_display")
    o, c, buses = _oled(absent=True)
    tries = []
    for _ in range(400):
        before = sum(len(b.log) for b in buses)
        if not o.show(_img(), 102):
            pass
        tries.append(len(buses))
        c.t += 1.0
    # 每次嘗試開一次匯流排；只有位址探測，沒有送任何資料
    opened_at = [i for i, (a, b) in enumerate(zip([0] + tries, tries)) if b > a]
    gaps = [b - a for a, b in zip(opened_at, opened_at[1:])]
    assert gaps[:5] == [5, 10, 20, 40, 60] and set(gaps[4:]) == {60}
    assert all(b.log == [] for b in buses)
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1 and "沒有回應" in warnings[0].getMessage()
    assert "沒有回應" in o.problem


def test_off_while_absent_touches_nothing():
    o, c, buses = _oled(absent=True)
    for _ in range(20):
        o.off()
        c.t += 10
    assert buses == []  # 熄屏時不探測、不開匯流排


def test_display_comes_back():
    o, c, buses = _oled(absent=True)
    assert not o.show(_img(), 102)
    for b in buses:
        b.absent = False
    c.t += BACKOFF_S[0]
    o.open_bus = lambda n: FakeSMBus(clock=c)
    assert o.show(_img(), 102) and o.state == "ready" and o.problem == ""


def test_missing_device_node_says_so():
    def open_bus(n):
        raise FileNotFoundError(2, "No such file", f"/dev/i2c-{n}")

    o = Oled(3, open_bus=open_bus, clock=FakeClock())
    assert not o.show(_img(), 102)
    assert "/dev/i2c-3" in o.problem and "config.txt" in o.problem


def test_write_error_mid_frame_marks_absent():
    o, c, buses = _oled()
    o.show(_img(), 102)
    buses[0].absent = True
    assert not o.show(_img("溫度"), 102)
    assert o.state == "absent" and buses[0].closed


def test_paced_bus_rejects_long_blocks():
    c = FakeClock()
    pb = PacedBus(FakeSMBus(clock=c), clock=c, sleep=c.sleep)
    with pytest.raises(output.BlockTooLong):
        pb.write_i2c_block_data(0x3C, 0x40, [0] * 33)
    pb.write_i2c_block_data(0x3C, 0x40, [0] * 32)
    assert pb.max_block == 32


def test_raw_off_is_a_single_command_without_init():
    c = FakeClock()
    bus = FakeSMBus(clock=c)
    o = Oled(1, open_bus=lambda n: bus, clock=c, sleep=c.sleep)
    assert o.raw_off()
    assert [e[1:] for e in bus.log] == [("block", 0x3C, 0x00, [0xAE])] and bus.closed
    o2 = Oled(1, open_bus=lambda n: FakeSMBus(absent=True), clock=c, sleep=c.sleep)
    assert o2.raw_off() is False


def test_rotate_180_is_passed_to_luma():
    seen = {}

    def make(driver, bus, address, rotate):
        seen["rotate"] = rotate
        return output._make_device(driver, bus, address, rotate)

    c = FakeClock()
    o = Oled(1, rotate=180, open_bus=lambda n: FakeSMBus(clock=c), make_device=make, clock=c, sleep=c.sleep)
    assert o.show(_img(), 102) and seen["rotate"] == 2


def test_unknown_driver_rejected():
    with pytest.raises(ValueError):
        Oled(1, driver="ssd1351")
