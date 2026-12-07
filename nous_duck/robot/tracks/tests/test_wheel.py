"""輪模式：速度編碼、換算、回讀解碼、進出輪模式的寫入順序與讀回、位置展開。

注意：模擬舵機和 wheel.py 用同一套速度單位與方向位元的假設，這裡通過不代表實機單位正確。
"""
import pytest

from duck_tracks import wheel
from duck_tracks.sim import SimClock, SimLink, SimServo
from duck_tracks.sts import INST_READ, INST_WRITE, Bus
from duck_tracks.wheel import (
    ADDR_GOAL_POS,
    ADDR_GOAL_SPEED,
    ADDR_LOCK,
    ADDR_MODE,
    ADDR_TORQUE,
    MODE_POSITION,
    MODE_WHEEL,
    Unwrapper,
    WheelModeError,
)


# 編碼與換算 -----------------------------------------------------------------


@pytest.mark.parametrize("steps,raw", [(0, 0), (1000, 1000), (-1000, 0x8000 | 1000), (3400, 3400), (-1, 0x8001)])
def test_speed_sign_magnitude(steps, raw):
    assert wheel.steps_to_reg(steps) == raw
    assert wheel.reg_to_steps(raw) == steps


def test_speed_reg_saturates_instead_of_overflowing():
    assert wheel.steps_to_reg(10**6) == 0x7FFF
    assert wheel.steps_to_reg(-(10**6)) == 0xFFFF


def test_encode_signed_rejects_out_of_range():
    with pytest.raises(ValueError):
        wheel.encode_signed(0x8000)


def test_rpm_conversion():
    assert wheel.rpm_to_steps(60) == pytest.approx(4096)
    assert wheel.steps_to_rpm(3400) == pytest.approx(49.8, abs=0.05)
    assert wheel.steps_to_rpm(wheel.rpm_to_steps(-12.5)) == pytest.approx(-12.5)


def test_clamp_default_limit():
    assert wheel.clamp_steps(5000) == wheel.DEFAULT_MAX_STEPS == 3400
    assert wheel.clamp_steps(-5000) == -3400
    assert wheel.clamp_steps(1200) == 1200


def test_decode_load_current_status():
    assert wheel.decode_load_pct(500) == 50.0
    assert wheel.decode_load_pct(0x400 | 250) == -25.0
    assert wheel.decode_current_ma(100) == pytest.approx(650.0)
    assert wheel.decode_current_ma(0x8000 | 100) == pytest.approx(-650.0)
    assert wheel.decode_status(0) == []
    assert wheel.decode_status(4 | 32) == ["過熱", "過載"]


def test_parse_telemetry_block():
    data = bytearray(wheel.TELEMETRY_LEN)

    def put16(addr, v):
        i = addr - wheel.TELEMETRY_ADDR
        data[i], data[i + 1] = v & 0xFF, v >> 8

    put16(wheel.ADDR_PRESENT_POS, 4000)
    put16(wheel.ADDR_PRESENT_SPEED, 0x8000 | 1200)
    put16(wheel.ADDR_PRESENT_LOAD, 0x400 | 300)
    data[wheel.ADDR_VOLTAGE - wheel.TELEMETRY_ADDR] = 73
    data[wheel.ADDR_TEMP - wheel.TELEMETRY_ADDR] = 41
    data[wheel.ADDR_STATUS - wheel.TELEMETRY_ADDR] = 8
    put16(wheel.ADDR_CURRENT, 200)
    t = wheel.parse_telemetry(40, bytes(data))
    assert t.position_raw == 4000
    assert t.speed_steps == -1200
    assert t.load_pct == -30.0
    assert t.voltage_v == pytest.approx(7.3)
    assert t.temp_c == 41
    assert t.status_text == ["電流"]
    assert t.current_ma == pytest.approx(1300.0)
    assert wheel.TELEMETRY_LEN == 15  # 56–70


# 進出輪模式 -----------------------------------------------------------------


def _bus(*servos):
    link = SimLink(list(servos), clock=SimClock())
    return Bus(link, timeout=0.001), link


def _writes(link, sid):
    return [(addr, data) for s, instr, addr, data in link.log if s == sid and instr == INST_WRITE]


def test_enter_wheel_mode_order_and_readback():
    s = SimServo(40, mode=MODE_POSITION)
    s.mem[ADDR_TORQUE] = 1
    bus, link = _bus(s)
    ch = wheel.enter_wheel_mode(bus, 40)
    assert (ch.previous_mode, ch.new_mode, ch.lock, ch.torque) == (0, 1, 1, 0)
    # 寫入順序：速度 0 → 扭力關 → 解鎖 → 模式 1 → 上鎖
    assert _writes(link, 40) == [
        (ADDR_GOAL_SPEED, b"\x00\x00"),
        (ADDR_TORQUE, b"\x00"),
        (ADDR_LOCK, b"\x00"),
        (ADDR_MODE, b"\x01"),
        (ADDR_LOCK, b"\x01"),
    ]
    # 第一個動作是先讀原本的模式；最後有讀回
    first = link.log[0]
    assert first[1] == INST_READ and first[2] == ADDR_MODE
    assert any(instr == INST_READ and addr == ADDR_MODE for _, instr, addr, _ in link.log[-3:])


def test_wheel_mode_survives_power_cycle_only_when_unlocked():
    s = SimServo(40)
    bus, link = _bus(s)
    wheel.enter_wheel_mode(bus, 40)
    link.power_cycle()
    assert wheel.read_mode(bus, 40) == MODE_WHEEL
    # 對照：沒有解鎖就寫模式，斷電後會回到原本的值（模擬器對 lock 的理解，未在實機核對）
    s2 = SimServo(41)
    bus2, link2 = _bus(s2)
    bus2.write_u8(41, ADDR_MODE, MODE_WHEEL)
    link2.power_cycle()
    assert wheel.read_mode(bus2, 41) == MODE_POSITION


class _StubbornServo(SimServo):
    """模式寫不進去的舵機：用來確認失敗時不會假裝成功。"""

    def write(self, addr, data):
        if addr == ADDR_MODE:
            return
        super().write(addr, data)


def test_enter_wheel_mode_reports_readback_mismatch():
    bus, _ = _bus(_StubbornServo(40))
    with pytest.raises(WheelModeError, match="讀回 0"):
        wheel.enter_wheel_mode(bus, 40)


def test_enter_wheel_mode_reports_no_reply():
    s = SimServo(40)
    s.no_reply = True
    bus, _ = _bus(s)
    with pytest.raises(WheelModeError, match="通訊失敗"):
        wheel.enter_wheel_mode(bus, 40)


def test_exit_wheel_mode_restores_position_mode_and_goal():
    s = SimServo(40, mode=MODE_WHEEL, pos=1234)
    bus, link = _bus(s)
    ch = wheel.exit_wheel_mode(bus, 40)
    assert (ch.previous_mode, ch.new_mode) == (1, 0)
    assert bus.read_u16(40, ADDR_GOAL_POS) == 1234
    assert bus.read_u8(40, ADDR_TORQUE) == 0
    assert [a for a, _ in _writes(link, 40)][:5] == [ADDR_GOAL_SPEED, ADDR_TORQUE, ADDR_LOCK, ADDR_MODE, ADDR_LOCK]


def test_write_speeds_individual_and_sync():
    bus, link = _bus(SimServo(40), SimServo(41))
    regs = wheel.write_speeds(bus, {40: 1000, 41: -5000})
    assert regs == {40: 1000, 41: 0x8000 | 3400}  # 右邊被夾到上限
    wheel.write_speeds(bus, {40: -10, 41: 10}, sync=True)
    assert bus.read_u16(40, ADDR_GOAL_SPEED) == 0x800A
    assert bus.read_u16(41, ADDR_GOAL_SPEED) == 10


def test_write_speeds_one_failure_still_writes_other():
    dead = SimServo(40)
    dead.no_reply = True
    bus, link = _bus(dead, SimServo(41))
    with pytest.raises(wheel.BusError, match="ID 40"):
        wheel.write_speeds(bus, {40: 100, 41: 200})
    assert bus.read_u16(41, ADDR_GOAL_SPEED) == 200


# 位置展開 -------------------------------------------------------------------


def test_unwrapper_forward_and_backward_across_zero():
    u = Unwrapper()
    assert u.update(4000) == 0
    assert u.update(100) == 196  # 4000 → 4096(=0) → 100
    assert u.update(4000) == 0  # 倒回去
    assert u.update(3000) == -1000
    assert not u.last_ambiguous


def test_unwrapper_flags_large_jumps():
    u = Unwrapper()
    u.update(0)
    u.update(1500)
    assert u.last_ambiguous


def test_unwrapper_many_turns():
    u = Unwrapper()
    pos = 0
    u.update(pos)  # 第一筆只當起點
    for _ in range(100):
        pos += 170  # 3400 steps/s × 0.05 s
        u.update(pos % 4096)
    assert u.total == 17000
