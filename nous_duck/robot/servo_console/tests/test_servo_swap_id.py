"""tools/servo_swap_id.py：封包、檢查與互換順序（假匯流排，**不是實機**）。"""
import importlib.util
from pathlib import Path

import pytest

_p = Path(__file__).resolve().parents[1] / "tools" / "servo_swap_id.py"
_spec = importlib.util.spec_from_file_location("servo_swap_id", _p)
ssi = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ssi)
ssi.time.sleep = lambda s: None


class FakeServos:
    """模擬 Feetech 匯流排：每顆舵機有 ID、扭力、鎖；只在鎖打開時接受改 ID。"""

    def __init__(self, ids, torque=(), err=0):
        self.err = err
        self.s = {i: {"torque": int(i in torque), "lock": 1, "uid": i} for i in ids}
        self.out = b""
        self.writes = []

    def reset_input_buffer(self):
        self.out = b""

    def _reply(self, sid, params=b""):
        body = [sid, len(params) + 2, self.err, *params]
        self.out = bytes([0xFF, 0xFF, *body, ssi.checksum(body)])

    def write(self, pkt):
        assert pkt[:2] == b"\xff\xff" and ssi.checksum(list(pkt[2:-1])) == pkt[-1]
        sid, _, instr, *params = pkt[2:-1]
        sv = self.s.get(sid)
        if sv is None:
            self.out = b""
            return
        if instr == ssi.PING:
            self._reply(sid)
        elif instr == ssi.READ:
            addr = params[0]
            self._reply(sid, bytes([sv["torque"] if addr == ssi.ADDR_TORQUE else 0]))
        elif instr == ssi.WRITE:
            addr, val = params
            self.writes.append((sid, addr, val))
            if addr == ssi.ADDR_LOCK:
                sv["lock"] = val
                self._reply(sid)
            elif addr == ssi.ADDR_ID:
                self._reply(sid)
                if sv["lock"] == 0:
                    self.s[val] = self.s.pop(sid)

    def read(self, n):
        return self.out[:n]


def test_packet_matches_feetech_format():
    assert ssi.packet(1, ssi.PING) == bytes([0xFF, 0xFF, 1, 2, 1, 0xFB])
    assert ssi.packet(13, ssi.WRITE, [5, 99]) == bytes([0xFF, 0xFF, 13, 4, 3, 5, 99, (~(13 + 4 + 3 + 5 + 99)) & 0xFF])


def test_swap_exchanges_physical_servos():
    f = FakeServos([13, 31, 30])
    bus = ssi.Bus(f)
    assert ssi.check(bus, 13, 31) == []
    ssi.swap(bus, 13, 31, log=lambda m: None)
    assert f.s[13]["uid"] == 31 and f.s[31]["uid"] == 13 and 99 not in f.s and f.s[30]["uid"] == 30
    assert all(sv["lock"] == 1 for sv in f.s.values())


def test_voltage_flag_is_not_a_write_error_but_others_are():
    f = FakeServos([13, 31, 30], err=0x01)  # 電池高於 8.0 V 上限：實機 2026-12-10 每個回應都帶這個位元
    ssi.swap(ssi.Bus(f), 13, 31, log=lambda m: None)
    assert f.s[13]["uid"] == 31 and f.s[31]["uid"] == 13
    g = FakeServos([13, 31], err=0x20)  # 過載
    with pytest.raises(ssi.BusError):
        ssi.change_id(ssi.Bus(g), 13, 99)


def test_check_refuses_torque_on_missing_and_busy_temp():
    f = FakeServos([13, 31, 99], torque=[31])
    probs = ssi.check(ssi.Bus(f), 13, 31)
    assert any("扭力開著" in p for p in probs) and any("99" in p for p in probs)
    assert any("沒有回應" in p for p in ssi.check(ssi.Bus(FakeServos([13])), 13, 31))


def test_change_id_refuses_existing_target():
    f = FakeServos([13, 31])
    with pytest.raises(ssi.BusError):
        ssi.change_id(ssi.Bus(f), 13, 31)
    assert f.writes == []
