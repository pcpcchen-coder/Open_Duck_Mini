"""HDMI 那一端：有沒有裝置（`SysfsHdmi`）、把畫面寫進畫面記憶體（`FbScreen`），以及標明模擬的假後端。

**讀得回來的只有**畫面記憶體的內容與 HDMI 偵測；光有沒有照到地上不知道。偵測到裝置也不代表它開著。
`/dev/fb0` 平常可能不在：核心要偵測到 HDMI 才建立（讀原始碼的推論；還沒在 Pi 上看過它出現，ADR-0040 §4.1）。
"""
from __future__ import annotations

import logging
import os
import struct
from pathlib import Path

log = logging.getLogger("duck_projector")

CONNECTED, DISCONNECTED, UNKNOWN = "connected", "disconnected", "unknown"
FBIOGET_VSCREENINFO, FBIOBLANK = 0x4600, 0x4611
BLANK_ON, BLANK_POWERDOWN = 0, 4


class ScreenError(Exception):
    """`cause`：screen_unavailable（打不開）或 screen_write_failed（寫入失敗、讀回來不一樣）。"""

    def __init__(self, cause: str, detail: str):
        super().__init__(detail)
        self.cause, self.detail = cause, detail


def rgb565(img) -> bytes:
    """RGB → 16 位元（低位元組在前）。Pillow 13 沒有現成的編碼器，用查表與相加組出來。"""
    from PIL import Image, ImageChops

    r, g, b = img.split()
    low = ImageChops.add(g.point([(v & 0x1C) << 3 for v in range(256)]), b.point([v >> 3 for v in range(256)]))
    high = ImageChops.add(r.point([v & 0xF8 for v in range(256)]), g.point([v >> 5 for v in range(256)]))
    return Image.merge("LA", (low, high)).tobytes()


class SysfsHdmi:
    mock = False

    def __init__(self, root: str | Path = "/sys/class/drm"):
        self.root = Path(root)

    def status(self) -> str:
        """任何一個 HDMI 接頭有裝置就是 connected；讀不到任何接頭是 unknown。"""
        seen = set()
        for f in sorted(self.root.glob("card*-HDMI-*/status")):
            try:
                seen.add(f.read_text().strip())
            except OSError:
                continue
        return CONNECTED if CONNECTED in seen else DISCONNECTED if DISCONNECTED in seen else UNKNOWN


class MockHdmi:
    """假的 HDMI（mock）：由測試或開發者決定有沒有接。"""

    mock = True

    def __init__(self, state: str = CONNECTED):
        self.state = state

    def status(self) -> str:
        return self.state


class FbScreen:
    """Linux 的畫面記憶體。`start` 打開並輸出全黑，`show` 寫一張並讀回核對，`stop` 變黑、停訊號、放開。"""

    mock = False

    def __init__(self, dev: str = "/dev/fb0", sysfs: str = "/sys/class/graphics/fb0", ioctl=None):
        self.dev, self.sysfs = dev, Path(sysfs)
        self._ioctl = ioctl
        self._fd: int | None = None
        self.size = (0, 0)

    def available(self) -> bool:
        return os.access(self.dev, os.R_OK | os.W_OK)

    def _call(self, req: int, arg):
        if self._ioctl is None:
            import fcntl

            self._ioctl = fcntl.ioctl
        return self._ioctl(self._fd, req, arg)

    def start(self) -> None:
        if self._fd is not None:
            return
        try:
            self._fd = os.open(self.dev, os.O_RDWR)
            v = struct.unpack("40I", self._call(FBIOGET_VSCREENINFO, bytes(160)))
            w, h, xoff, yoff, bpp, red = v[0], v[1], v[4], v[5], v[6], v[8]
            self._stride = int((self.sysfs / "stride").read_text())
        except (OSError, ValueError, struct.error) as exc:
            self._release()
            raise ScreenError("screen_unavailable", f"{self.dev} 打不開：{exc.__class__.__name__}") from exc
        # 32 位元看紅色在哪一端；16 位元是 RGB565。其他格式不猜
        self._mode = {(32, 16): "BGRX", (32, 0): "RGBX", (16, 11): "RGB565"}.get((bpp, red))
        self._row = w * bpp // 8
        if not w or not h or self._mode is None or self._stride < self._row:
            self._release()
            raise ScreenError("screen_unavailable", f"不認得的畫面格式：{w}x{h} {bpp} 位元、紅色位移 {red}")
        self.size = (w, h)
        self._start = yoff * self._stride + xoff * bpp // 8
        try:
            self._black()
            self._call(FBIOBLANK, BLANK_ON)
        except (OSError, ScreenError) as exc:
            self._release()
            raise ScreenError("screen_unavailable", f"畫面打不開：{exc.__class__.__name__}") from exc

    def _black(self) -> None:
        self._write(bytes(self._row * self.size[1]))

    def _io(self, fn, n: int, offset: int) -> None:
        done = 0
        while done < n:
            k = fn(done, offset + done)
            if k <= 0:
                raise OSError("short transfer")
            done += k

    def _write(self, data: bytes) -> None:
        view = memoryview(data)
        chunks = [(0, len(data))] if self._stride == self._row else [(y * self._row, self._row) for y in range(self.size[1])]
        for pos, n in chunks:
            part = view[pos : pos + n]
            self._io(lambda d, off, p=part: os.pwrite(self._fd, p[d:], off), n, self._start + pos // self._row * self._stride)

    def _read(self) -> bytes:
        out = bytearray()
        for y in range(self.size[1]):
            row = bytearray()

            def one(done, off, row=row):
                b = os.pread(self._fd, self._row - done, off)
                row.extend(b)
                return len(b)

            self._io(one, self._row, self._start + y * self._stride)
            out += row
        return bytes(out)

    def show(self, img) -> None:
        if self._fd is None:
            raise ScreenError("screen_write_failed", "畫面還沒打開")
        data = rgb565(img) if self._mode == "RGB565" else img.tobytes("raw", self._mode)
        try:
            self._write(data)
            back = self._read()
        except OSError as exc:
            raise ScreenError("screen_write_failed", f"寫入或讀回失敗：{exc.__class__.__name__}") from exc
        if self._mode.endswith("X"):  # 第四個位元組沒有用到，不一定讀得回原值
            data, back = bytearray(data), bytearray(back)
            data[3::4] = back[3::4] = bytes(len(data) // 4)
        if data != back:
            raise ScreenError("screen_write_failed", "讀回來的畫面和寫進去的不一樣")

    def stop(self) -> None:
        if self._fd is None:
            return
        try:
            self._black()
            self._call(FBIOBLANK, BLANK_POWERDOWN)
        except OSError as exc:
            log.error("投影畫面關不乾淨：%s", exc.__class__.__name__)
        finally:
            self._release()

    def _release(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None


class MockScreen:
    """假的畫面（mock）：只記在記憶體。"""

    mock = True

    def __init__(self, size=(1280, 720)):
        self.size, self.on, self.last, self.shown = size, False, None, 0

    def available(self) -> bool:
        return True

    def start(self) -> None:
        self.on = True

    def show(self, img) -> None:
        self.last, self.shown = img, self.shown + 1

    def stop(self) -> None:
        self.on, self.last = False, None
