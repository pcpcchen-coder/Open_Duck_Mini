"""協定層：封包、校驗碼、SYNC_WRITE、Bus 讀寫（模擬匯流排）。"""
import pytest

from duck_tracks.sim import SimClock, SimLink, SimServo
from duck_tracks.sts import (
    BROADCAST,
    INST_PING,
    INST_READ,
    INST_SYNC_WRITE,
    BadReply,
    Bus,
    build_packet,
    build_sync_write,
    checksum,
    parse_status,
)


def test_ping_packet_matches_servo_bench():
    # 和 servo_bench selftest 同一個已知封包
    assert build_packet(1, INST_PING) == bytes.fromhex("ffff010201fb")


def test_read_packet_checksum():
    pkt = build_packet(14, INST_READ, bytes([56, 2]))
    assert pkt[-1] == checksum(bytes([14, 4, 2, 56, 2]))


def test_sync_write_layout():
    pkt = build_sync_write(46, {40: bytes([0xE8, 0x03]), 41: bytes([0xE8, 0x83])})
    # ff ff fe 0a 83 | 46 02 | 40 e8 03 | 41 e8 83 | sum（長度＝8 個參數＋2）
    assert pkt[:5] == bytes([0xFF, 0xFF, BROADCAST, 10, INST_SYNC_WRITE])
    assert pkt[5:7] == bytes([46, 2])
    assert pkt[7:13] == bytes([40, 0xE8, 0x03, 41, 0xE8, 0x83])
    assert pkt[-1] == checksum(pkt[2:-1])


def test_sync_write_rejects_mixed_lengths():
    with pytest.raises(ValueError):
        build_sync_write(46, {40: b"\x00\x00", 41: b"\x00"})


def test_parse_status_bad_checksum_and_incomplete():
    with pytest.raises(BadReply):
        parse_status(bytearray.fromhex("ffff0e0200ee"), 14)  # 正確應為 ef
    assert parse_status(bytearray.fromhex("ffff0e"), 14) is None
    err, params, used = parse_status(bytearray.fromhex("ffff0e0200ef"), 14)
    assert (err, params, used) == (0, b"", 6)


def _bus(*ids, echo=False):
    link = SimLink([SimServo(i) for i in ids], clock=SimClock(), echo=echo)
    return Bus(link, timeout=0.001), link


def test_bus_read_write_roundtrip():
    bus, link = _bus(40)
    assert bus.ping(40)
    assert not bus.ping(41)
    assert bus.read_u16(40, 3) == 777  # 型號
    bus.write_u16(40, 46, 0x83E8)
    assert bus.read_u16(40, 46) == 0x83E8


def test_bus_handles_echo_board():
    bus, _ = _bus(40, echo=True)
    assert bus.read_u16(40, 3) == 777


def test_bus_sync_write_reaches_both():
    bus, link = _bus(40, 41)
    bus.sync_write(46, {40: bytes([0x10, 0x00]), 41: bytes([0x20, 0x80])})
    assert bus.read_u16(40, 46) == 0x0010
    assert bus.read_u16(41, 46) == 0x8020
    assert link.writes_to(46) == [(40, 0x0010), (41, 0x8020)]


def test_scan_finds_ids():
    bus, _ = _bus(40, 41)
    assert bus.scan(range(38, 44)) == [40, 41]
