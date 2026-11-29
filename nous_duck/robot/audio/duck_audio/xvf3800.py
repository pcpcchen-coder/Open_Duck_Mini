"""reSpeaker XVF3800 的 USB 控制介面（只用標準函式庫：Linux usbfs ioctl，不需要 pyusb／libusb）。

協定照 Seeed 官方 `python_control/xvf_host.py`（respeaker/reSpeaker_XVF3800_USB_4MIC_ARRAY，master，2026-11-29 讀）：
vendor 控制傳輸，bRequest 0，wValue＝cmdid（讀取時 | 0x80），wIndex＝resid；讀取回應的第一個位元組是狀態
（0＝成功，64＝晶片還在忙、要重讀）。

這裡只放鴨子用得到的幾個指令：

- `VERSION`（resid 48, cmdid 0, 3 個 uint8）：韌體版本，順便確認控制介面活著。
- `BOOT_STATUS`（48, 5）：韌體從哪裡開機。
- `REBOOT`（48, 7, 寫 1 個 uint8）：重開晶片。裝置會從 USB 掉線再重新列舉（ALSA 卡會消失再出現），
  所有參數回到預設（鴨子沒有存任何自訂參數）。Seeed 論壇對「主機重開後 XVF3800 卡住」給的解法就是開機時送這個。

權限：裝置節點 `/dev/bus/usb/BBB/DDD` 在 Pi 上是 `root:plugdev 0660`，duck 帳號在 plugdev 群組，不需要 sudo。
這個模組不讀、不寫任何音訊。
"""

from __future__ import annotations

import ctypes
import errno
import fcntl
import os
import time
from dataclasses import dataclass
from pathlib import Path

VENDOR_ID = "2886"
PRODUCT_ID = "001a"
SYSFS_USB = Path("/sys/bus/usb/devices")

APPLICATION_RESID = 48
CMD_VERSION = 0
CMD_BOOT_STATUS = 5
CMD_REBOOT = 7

_STATUS_OK = 0
_STATUS_RETRY = 64

# bmRequestType：vendor、device
_REQ_OUT = 0x40
_REQ_IN = 0xC0


class XvfError(RuntimeError):
    pass


class _CtrlTransfer(ctypes.Structure):
    """`struct usbdevfs_ctrltransfer`（linux/usbdevice_fs.h）；ctypes 自己處理 64 位元的對齊。"""

    _fields_ = [
        ("bRequestType", ctypes.c_uint8),
        ("bRequest", ctypes.c_uint8),
        ("wValue", ctypes.c_uint16),
        ("wIndex", ctypes.c_uint16),
        ("wLength", ctypes.c_uint16),
        ("timeout", ctypes.c_uint32),  # 毫秒
        ("data", ctypes.c_void_p),
    ]


def _iowr(type_char: str, nr: int, size: int) -> int:
    return (3 << 30) | (size << 16) | (ord(type_char) << 8) | nr


USBDEVFS_CONTROL = _iowr("U", 0, ctypes.sizeof(_CtrlTransfer))


@dataclass(frozen=True)
class UsbDevice:
    sysfs: Path
    bus: int
    dev: int

    @property
    def node(self) -> Path:
        return Path(f"/dev/bus/usb/{self.bus:03d}/{self.dev:03d}")

    @property
    def port(self) -> str:
        """例如 `1-1.2`（哪個 hub 的哪個埠）。"""
        return self.sysfs.name


def find_device(sysfs: Path = SYSFS_USB) -> UsbDevice | None:
    """在 sysfs 找 XVF3800；沒插就回 None。"""
    try:
        entries = sorted(sysfs.iterdir())
    except OSError:
        return None
    for p in entries:
        try:
            if (p / "idVendor").read_text().strip() == VENDOR_ID and (p / "idProduct").read_text().strip() == PRODUCT_ID:
                return UsbDevice(p, int((p / "busnum").read_text()), int((p / "devnum").read_text()))
        except (OSError, ValueError):
            continue
    return None


class Xvf3800:
    """開著裝置節點送控制指令。用完 `close()`（或 with）。"""

    def __init__(self, device: UsbDevice | None = None, timeout_ms: int = 1000) -> None:
        self.device = device or find_device()
        if self.device is None:
            raise XvfError("找不到 XVF3800（USB 2886:001a 沒有插上）")
        self.timeout_ms = timeout_ms
        try:
            self._fd = os.open(self.device.node, os.O_RDWR)
        except OSError as e:
            raise XvfError(f"開不了 {self.device.node}：{e.strerror}（帳號要在 plugdev 群組）") from e

    def __enter__(self) -> "Xvf3800":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        if self._fd >= 0:
            os.close(self._fd)
            self._fd = -1

    def _transfer(self, request_type: int, value: int, index: int, buf: ctypes.Array) -> int:
        ct = _CtrlTransfer(request_type, 0, value, index, len(buf), self.timeout_ms, ctypes.cast(buf, ctypes.c_void_p))
        try:
            return fcntl.ioctl(self._fd, USBDEVFS_CONTROL, ct)
        except OSError as e:
            raise XvfError(f"USB 控制傳輸失敗（resid {index} cmd {value & 0x7F}）：{errno.errorcode.get(e.errno, e.errno)}") from e

    def read(self, resid: int, cmdid: int, length: int, attempts: int = 100) -> bytes:
        buf = (ctypes.c_uint8 * (length + 1))()
        for _ in range(attempts):
            n = self._transfer(_REQ_IN, 0x80 | cmdid, resid, buf)
            data = bytes(buf)[: max(n, 0)]
            if not data:
                raise XvfError("控制介面沒有回應內容")
            if data[0] == _STATUS_OK:
                return data[1:]
            if data[0] != _STATUS_RETRY:
                raise XvfError(f"控制介面回了不認得的狀態 {data[0]}")
            time.sleep(0.01)
        raise XvfError("控制介面一直回「忙」")

    def write(self, resid: int, cmdid: int, payload: bytes) -> None:
        buf = (ctypes.c_uint8 * len(payload)).from_buffer_copy(payload)
        self._transfer(_REQ_OUT, cmdid, resid, buf)

    def version(self) -> tuple[int, int, int]:
        v = self.read(APPLICATION_RESID, CMD_VERSION, 3)
        return v[0], v[1], v[2]

    def boot_status(self) -> str:
        return self.read(APPLICATION_RESID, CMD_BOOT_STATUS, 3).split(b"\0", 1)[0].decode("ascii", "replace")

    def reboot(self) -> None:
        """重開晶片。之後裝置會掉線再重新列舉；呼叫端要等 `wait_for_device()`。"""
        try:
            self.write(APPLICATION_RESID, CMD_REBOOT, b"\x01")
        except XvfError as e:
            # 晶片可能在回覆控制傳輸之前就重開了；掉線類的錯誤當作「已送出」，由呼叫端看它有沒有重新出現
            if not any(code in str(e) for code in ("EPIPE", "ENODEV", "EPROTO", "ESHUTDOWN", "ETIMEDOUT")):
                raise


def wait_for_device(old: UsbDevice | None, timeout_s: float = 15.0, sysfs: Path = SYSFS_USB, sleep=time.sleep) -> UsbDevice | None:
    """等 XVF3800 重新列舉（裝置編號換新）。逾時回 None。"""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        d = find_device(sysfs)
        if d is not None and (old is None or d.dev != old.dev):
            return d
        sleep(0.25)
    return None


def capture_packet_interval_us(card: str = "Array") -> int | None:
    """`/proc/asound/<card>/stream0` 裡收音端點的封包間隔（µs）。正常是 500；卡住的那幾次都是 125。"""
    try:
        text = Path(f"/proc/asound/{card}/stream0").read_text()
    except OSError:
        return None
    return parse_capture_interval(text)


def parse_capture_interval(text: str) -> int | None:
    section = text.split("Capture:", 1)
    if len(section) < 2:
        return None
    for line in section[1].splitlines():
        line = line.strip()
        if line.startswith("Data packet interval:"):
            try:
                return int(line.split(":", 1)[1].split()[0])
            except (ValueError, IndexError):
                return None
    return None


def main() -> int:  # pragma: no cover - 在 Pi 上手動用
    import argparse

    ap = argparse.ArgumentParser(description="XVF3800 控制介面（唯讀查詢；--reboot 會讓麥克風從 USB 掉線再回來）")
    ap.add_argument("--reboot", action="store_true", help="重開晶片並等它重新列舉")
    args = ap.parse_args()
    dev = find_device()
    if dev is None:
        print("找不到 XVF3800")
        return 1
    print(f"裝置 {dev.port}（bus {dev.bus} dev {dev.dev}）；收音封包間隔 {capture_packet_interval_us()} µs")
    with Xvf3800(dev) as x:
        print("韌體版本", ".".join(map(str, x.version())), "；開機來源", x.boot_status())
        if args.reboot:
            t0 = time.monotonic()
            x.reboot()
    if args.reboot:
        new = wait_for_device(dev)
        if new is None:
            print("15 秒內沒有重新出現")
            return 2
        time.sleep(1.0)
        print(f"{time.monotonic() - t0:.1f} 秒後重新列舉：{new.port}（dev {new.dev}）；收音封包間隔 {capture_packet_interval_us()} µs")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
