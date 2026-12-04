"""硬體輸出：I2C 上的 SH1106／SSD1306（luma.oled）。只有這個檔案會碰匯流排（ADR-0025 §2.3、§2.9）。

- 匯流排由我們自己開（`smbus2.SMBus`）再交給 luma：luma 遇到「別人開的」匯流排會改成每筆最多 32 個資料位元組
  （luma.core 2.5.1 `interface/serial.py` 的非自己管理模式）。`PacedBus` 再檢查一次長度，並讓每筆之間至少空 `gap_s`，
  同一條匯流排上的 IMU 才有空檔。
- 螢幕沒接、沒回應：不丟例外、不一直重試、不一直寫 log。退避 5 → 10 → 20 → 40 → 60 秒才再試一次；
  探測只用一筆「位址＋寫」（SMBus quick write），不送資料。
- 不讀螢幕、不做匯流排解卡。
"""
from __future__ import annotations

import logging
import time
from typing import Callable

from PIL import Image

log = logging.getLogger("duck_status_display")

MAX_BLOCK = 32
GAP_S = 0.002
BACKOFF_S = (5.0, 10.0, 20.0, 40.0, 60.0)


class BlockTooLong(ValueError):
    """有程式想送超過 32 位元組的一筆（不應該發生：luma 的非自己管理模式最多 32）。"""


class PacedBus:
    """包住 smbus2.SMBus：每筆最多 32 位元組、每筆之間至少空 gap_s。統計每筆長度給測試與 log 用。"""

    def __init__(self, bus, gap_s: float = GAP_S, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self._bus, self.gap_s, self.clock, self.sleep = bus, gap_s, clock, sleep
        self._last_end = -1e9
        self.transactions = 0
        self.data_bytes = 0
        self.max_block = 0

    def _pace(self) -> None:
        wait = self._last_end + self.gap_s - self.clock()
        if wait > 0:
            self.sleep(wait)

    def _done(self, n: int) -> None:
        self._last_end = self.clock()
        self.transactions += 1
        self.data_bytes += n
        self.max_block = max(self.max_block, n)

    def write_i2c_block_data(self, addr: int, register: int, data) -> None:
        data = list(data)
        if len(data) > MAX_BLOCK:
            raise BlockTooLong(f"一筆 {len(data)} 位元組 > {MAX_BLOCK}")
        self._pace()
        try:
            self._bus.write_i2c_block_data(addr, register, data)
        finally:
            self._done(len(data))

    def write_quick(self, addr: int) -> None:
        self._pace()
        try:
            self._bus.write_quick(addr)
        finally:
            self._done(0)

    def close(self) -> None:
        try:
            self._bus.close()
        except OSError:
            pass


def _open_smbus(bus_no: int):
    import smbus2

    return smbus2.SMBus(bus_no)


def _make_device(driver: str, bus: PacedBus, address: int, rotate: int):
    from luma.core.interface.serial import i2c
    from luma.oled.device import sh1106, ssd1306

    cls = {"sh1106": sh1106, "ssd1306": ssd1306}[driver]
    dev = cls(i2c(bus=bus, address=address), width=128, height=64, rotate=rotate)
    dev.persist = True  # 結束時不要讓 luma 自己清畫面（那又是一整張）；我們自己送「關顯示」
    return dev


class Oled:
    """螢幕的狀態：absent（沒接或沒回應）→ ready（初始化好了）。`show()`／`off()` 都不丟例外，失敗就回 False。"""

    def __init__(self, bus_no: int, address: int = 0x3C, driver: str = "sh1106", rotate: int = 0,
                 open_bus: Callable[[int], object] = _open_smbus, make_device=_make_device,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        if driver not in ("sh1106", "ssd1306"):
            raise ValueError(f"不支援的晶片 {driver!r}（sh1106 或 ssd1306）")
        self.bus_no, self.address, self.driver, self.rotate = bus_no, address, driver, rotate
        self.open_bus, self.make_device, self.clock, self.sleep = open_bus, make_device, clock, sleep
        self.bus: PacedBus | None = None
        self.dev = None
        self.state = "absent"
        self.problem = ""  # 給 log 與設定頁看的原因
        self._fails = 0
        self._retry_at = -1e9
        self._image: bytes | None = None  # 螢幕上現在的畫面（避免重送）
        self._contrast: int | None = None
        self._lit = False

    # ------------------------------------------------------------ 內部
    def _fail(self, why: str) -> None:
        if why != self.problem or self.state != "absent":
            log.warning("狀態螢幕：%s；%g 秒後再試", why, BACKOFF_S[min(self._fails, len(BACKOFF_S) - 1)])
        self.problem = why
        self._retry_at = self.clock() + BACKOFF_S[min(self._fails, len(BACKOFF_S) - 1)]
        self._fails += 1
        self.state = "absent"
        self.dev = None
        self._image = None
        self._contrast = None
        self._lit = False
        if self.bus is not None:
            self.bus.close()
            self.bus = None

    def _ensure(self) -> bool:
        if self.state == "ready":
            return True
        if self.clock() < self._retry_at:
            return False
        try:
            if self.bus is None:
                self.bus = PacedBus(self.open_bus(self.bus_no), clock=self.clock, sleep=self.sleep)
            self.bus.write_quick(self.address)
        except FileNotFoundError:
            self._fail(f"沒有 /dev/i2c-{self.bus_no}（config.txt 還沒開這條 I2C？）")
            return False
        except PermissionError:
            self._fail(f"沒有權限開 /dev/i2c-{self.bus_no}（使用者不在 i2c 群組？）")
            return False
        except OSError as exc:
            self._fail(f"I2C {self.bus_no} 位址 0x{self.address:02X} 沒有回應（{exc.strerror or exc}）")
            return False
        try:
            self.dev = self.make_device(self.driver, self.bus, self.address, self.rotate // 90)
        except Exception as exc:  # luma 的 DeviceNotFoundError 等
            self._fail(f"初始化失敗（{exc}）")
            return False
        if self.problem:
            log.info("狀態螢幕：I2C %d 位址 0x%02X 回應了（%s），重新初始化", self.bus_no, self.address, self.driver)
        self.state, self.problem, self._fails = "ready", "", 0
        self._lit = True  # luma 初始化最後會開顯示（畫面是全黑）
        self._image = bytes(128 * 64 // 8)
        return True

    # ------------------------------------------------------------ 對外
    def show(self, image: Image.Image, contrast: int) -> bool:
        """畫一張圖。和螢幕上現在的一樣就不送。回傳螢幕是不是好的。"""
        if not self._ensure():
            return False
        try:
            if contrast != self._contrast:
                self.dev.contrast(contrast)
                self._contrast = contrast
            data = image.tobytes()
            if data != self._image:
                self.dev.display(image)
                self._image = data
            if not self._lit:
                self.dev.show()
                self._lit = True
            return True
        except Exception as exc:
            self._fail(f"寫入失敗（{exc}）")
            return False

    def off(self) -> bool:
        """熄屏：只送一筆「關顯示」。螢幕沒接或已經熄了就什麼都不送（不探測、不重試）。"""
        if self.state != "ready" or not self._lit:
            return self.state == "ready"
        try:
            self.dev.hide()
            self._lit = False
            return True
        except Exception as exc:
            self._fail(f"關顯示失敗（{exc}）")
            return False

    def raw_off(self) -> bool:
        """不初始化、只送一筆「關顯示」（0xAE，兩種晶片相同）。給服務停止後的 ExecStopPost 用。"""
        try:
            bus = PacedBus(self.open_bus(self.bus_no), clock=self.clock, sleep=self.sleep)
        except OSError:
            return False
        try:
            bus.write_i2c_block_data(self.address, 0x00, [0xAE])
            return True
        except OSError:
            return False
        finally:
            bus.close()

    def close(self) -> None:
        if self.bus is not None:
            self.bus.close()
            self.bus = None
        self.dev = None
        self.state = "absent"
