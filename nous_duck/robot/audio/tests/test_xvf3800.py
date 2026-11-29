"""XVF3800 控制介面：只測不需要硬體的部分（解析、sysfs 找裝置、ioctl 結構）。真的送指令在 Pi 上驗過，見
`docs/validation/mic-stuck-2026-11-29.md`。"""

import ctypes
import sys

import pytest

from duck_audio import xvf3800

BAD = """Seeed Studio reSpeaker XVF3800 4-Mic Array at usb-0000:01:00.0-1.2, high speed : USB Audio

Playback:
  Status: Stop
  Interface 1
    Altset 1
    Format: S16_LE
    Channels: 2
    Endpoint: 0x01 (1 OUT) (SYNC)
    Rates: 16000
    Data packet interval: 125 us

Capture:
  Status: Running
    Interface = 2
    Altset = 1
    Packet Size = 12
    Momentary freq = 16000 Hz (0x2.0000)
  Interface 2
    Altset 1
    Format: S16_LE
    Channels: 2
    Endpoint: 0x81 (1 IN) (SYNC)
    Rates: 16000
    Data packet interval: 125 us
"""


def test_parse_capture_interval_reads_the_capture_section():
    assert xvf3800.parse_capture_interval(BAD) == 125
    good = BAD.replace("Capture:", "Capture:").rsplit("125 us", 1)[0] + "500 us\n"
    assert xvf3800.parse_capture_interval(good) == 500
    assert xvf3800.parse_capture_interval("Playback:\n  Data packet interval: 125 us\n") is None
    assert xvf3800.parse_capture_interval("") is None


def make_dev(root, name, vid, pid, bus, dev):
    d = root / name
    d.mkdir()
    for f, v in (("idVendor", vid), ("idProduct", pid), ("busnum", bus), ("devnum", dev)):
        (d / f).write_text(f"{v}\n")


def test_find_device_in_sysfs(tmp_path):
    make_dev(tmp_path, "1-1", "2109", "3431", 1, 2)
    make_dev(tmp_path, "1-1.4", "1a86", "55d3", 1, 5)
    assert xvf3800.find_device(tmp_path) is None
    make_dev(tmp_path, "1-1.2", "2886", "001a", 1, 6)
    d = xvf3800.find_device(tmp_path)
    assert d.port == "1-1.2" and str(d.node) == "/dev/bus/usb/001/006"
    assert xvf3800.find_device(tmp_path / "missing") is None


def test_wait_for_device_needs_a_new_device_number(tmp_path):
    make_dev(tmp_path, "1-1.2", "2886", "001a", 1, 3)
    old = xvf3800.find_device(tmp_path)
    assert xvf3800.wait_for_device(old, timeout_s=0.05, sysfs=tmp_path, sleep=lambda s: None) is None  # 還是舊的
    (tmp_path / "1-1.2" / "devnum").write_text("7\n")
    assert xvf3800.wait_for_device(old, timeout_s=1, sysfs=tmp_path).dev == 7


@pytest.mark.skipif(ctypes.sizeof(ctypes.c_void_p) != 8, reason="64 位元的結構大小")
def test_ioctl_struct_matches_linux_usbdevfs_ctrltransfer():
    # struct usbdevfs_ctrltransfer 在 64 位元：8 bytes 欄位＋4 bytes timeout＋4 bytes 對齊＋8 bytes 指標
    assert ctypes.sizeof(xvf3800._CtrlTransfer) == 24
    assert xvf3800.USBDEVFS_CONTROL == 0xC0185500


def test_missing_device_is_a_clear_error(monkeypatch):
    monkeypatch.setattr(xvf3800, "find_device", lambda sysfs=None: None)
    with pytest.raises(xvf3800.XvfError, match="沒有插上"):
        xvf3800.Xvf3800()
