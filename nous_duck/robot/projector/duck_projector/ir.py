"""紅外線遙控碼與送出（ADR-0040 §5）。送出用 Linux 內建的 `/dev/lirc*`，不用另外裝套件。

紅外線是單向的：送出成功只代表 Pi 送了，**不代表投影機收到**。
驗證層級：單元測試（假的裝置與 ioctl）。沒有接過發射器，遙控碼沒有用使用者的投影機試過。
"""
from __future__ import annotations

import glob
import os
import time
from array import array

from .power import NoPower, PowerError

CARRIER_HZ = 38_000
DUTY_PERCENT = 33
GAP_S = 1.5  # 兩個鍵至少隔多久。下面第一個專案實測可用的值，我們沒有量過
FLUSH_S = 10.0  # 自訂：duckd 結束時，最多等多久把還沒送的關機鍵送完
#: YG300 有好幾家在做，網路上查到兩組碼，都是 NEC：（位址, 命令）。
#: a8＝實測過三台 YG300 的專案（github.com/dattasaurabh82/pi_pico_komorebi_bokeh_stick，projector_ir/profiles）
#: 1d＝Flipper-IRDB 的 Projectors/Artlii/Artlii_YG300.ir（CC0）
CODES = {
    "a8": {"power": (0x00, 0xA8), "source": (0x00, 0x97), "up": (0x00, 0x95), "ok": (0x00, 0x9E)},
    "1d": {"power": (0x02, 0x1D), "source": (0x02, 0x1F), "up": (0x02, 0x09), "ok": (0x02, 0x0B)},
}
HDMI_KEYS = ("source", "up", "ok")  # 從第一個訊號源切到 HDMI（上面第一個專案的實測順序）

# include/uapi/linux/lirc.h
_GET_FEATURES, _SET_SEND_MODE, _SET_SEND_CARRIER, _SET_SEND_DUTY = 0x80046900, 0x40046911, 0x40046913, 0x40046915
_PULSE, _CAN_SET_CARRIER, _CAN_SET_DUTY = 0x2, 0x100, 0x200


def nec(address: int, command: int) -> list[int]:
    """NEC 一個鍵的亮、暗長度（微秒），從亮開始、以亮結束。低位元先送，後面跟著反相檢查碼。"""
    out = [9000, 4500]
    for byte in (address, address ^ 0xFF, command, command ^ 0xFF):
        for bit in range(8):
            out += [560, 1690 if byte >> bit & 1 else 560]
    return [*out, 560]


class LircSender:
    """第一個能送的 `/dev/lirc*`（接收頭也是 lirc 裝置，要跳過）。每次送才打開。"""

    mock = False

    def __init__(self, pattern: str = "/dev/lirc*", ioctl=None):
        self.pattern, self._ioctl = pattern, ioctl

    def send(self, address: int, command: int) -> None:
        denied = False
        for path in sorted(glob.glob(self.pattern)):
            try:
                fd = os.open(path, os.O_RDWR | os.O_CLOEXEC)
            except OSError as exc:
                denied = denied or isinstance(exc, PermissionError)
                continue
            try:
                if self._send(fd, nec(address, command)):
                    return
            except OSError as exc:
                raise PowerError("ir_send_failed") from exc
            finally:
                os.close(fd)
        raise PowerError("ir_denied" if denied else "ir_missing")

    def _send(self, fd: int, pulses: list[int]) -> bool:
        call = self._ioctl
        if call is None:
            from fcntl import ioctl as call  # noqa: PLC0415 只有 Unix 有
        buf = array("I", [0])
        call(fd, _GET_FEATURES, buf, True)
        can = buf[0]
        if not can & _PULSE:
            return False
        for allowed, request, value in ((True, _SET_SEND_MODE, _PULSE), (can & _CAN_SET_CARRIER, _SET_SEND_CARRIER, CARRIER_HZ),
                                        (can & _CAN_SET_DUTY, _SET_SEND_DUTY, DUTY_PERCENT)):
            if allowed:
                call(fd, request, array("I", [value]), True)
        data = array("I", pulses).tobytes()
        if os.write(fd, data) != len(data):
            raise OSError("short write")
        return True


class MockSender:
    """假的發射器（mock）：只記下送了什麼。"""

    mock = True

    def __init__(self):
        self.sent: list[tuple[int, int]] = []
        self.error: str | None = None

    def send(self, address: int, command: int) -> None:
        if self.error:
            raise PowerError(self.error)
        self.sent.append((address, command))


class IrPower(NoPower):
    """設定是 `ir` 時用紅外線遙控，否則交給 `other`。

    遙控器的開和關是**同一個鍵**，也讀不到投影機的狀態，所以只能記「我以為它開著嗎」。
    漏收一次就會反過來，要用 `press` 或原本的遙控器補一次。

    每個鍵都等兩件事：離上一個鍵 `GAP_S`，離上一次開或關 `ir_boot_s`（投影機正在開關機時收不到鍵）。
    時間從**實際送出**算，所以執行緒被卡住時不會把好幾個鍵擠在一起。
    """

    def __init__(self, sender, settings, other=None, clock=time.monotonic, sleep=time.sleep):
        self.sender, self.settings, self.other = sender, settings, other or NoPower()
        self.clock, self.sleep = clock, sleep
        self._on = False  # 我以為的
        self._queue: list[tuple[str, tuple[int, int]]] = []  # (on／key／off／off_last, 遙控碼)
        self._last = self._changed = float("-inf")  # 上一個鍵、上一次開或關

    @property
    def _ir(self) -> bool:
        return self.settings.power == "ir"

    @property
    def controls(self) -> bool:
        return self._ir or self._planned() or self.other.controls

    @property
    def mock(self) -> bool:
        return bool(self.other.mock or self._ir and self.sender.mock)

    def configure(self, settings) -> None:
        self.settings = settings

    def set(self, on: bool) -> None:
        if on and self._ir:
            if not self._planned():
                self._add("on", "power")
                for key in HDMI_KEYS if self.settings.ir_hdmi_keys else ():
                    self._add("key", key)
        elif on:
            self.other.set(True)
        else:
            self._turn_off()
            self.other.set(False)
        self.step()

    def _turn_off(self) -> None:
        kinds = [k for k, _ in self._queue]
        # 還沒送的開機鍵和它後面的不送了；切訊號源的鍵也不用再送
        self._queue = [e for e in self._queue[:kinds.index("on") if "on" in kinds else None] if e[0] != "key"]
        if self._planned():
            presses = self.settings.ir_off_presses
            for i in range(presses):
                self._add("off_last" if i == presses - 1 else "off", "power")

    def step(self) -> None:
        while self._queue and self.clock() >= self._due(self._last, self._changed):
            kind, code = self._queue[0]
            try:
                self.sender.send(*code)
            except PowerError:
                self._queue.clear()
                raise
            self._queue.pop(0)
            self._last = self.clock()
            if kind in ("on", "off_last"):
                self._on, self._changed = kind == "on", self._last

    def press(self) -> None:
        """只送一次電源鍵，不改「我以為它開著嗎」：試遙控碼，或把反過來的狀態調回來。"""
        if not self._ir:
            raise PowerError("ir_disabled")
        if self._queue or self.clock() < self._due(self._last, self._changed):
            raise PowerError("ir_busy")
        self.sender.send(*self._code("power"))
        self._last = self._changed = self.clock()

    def ready_in(self, warmup_s: float) -> float:
        now = t = self.clock()
        last, changed, on_at = self._last, self._changed, None
        for kind, _ in self._queue:
            t = max(t, self._due(last, changed))
            last = t
            if kind in ("on", "off_last"):
                changed = t
                on_at = t if kind == "on" else None
        start = on_at if on_at is not None else now
        return max(start + warmup_s, last + GAP_S if self._queue else now) - now

    def flush(self) -> None:
        end = self.clock() + FLUSH_S
        while self._queue:
            wait = self._due(self._last, self._changed) - self.clock()
            if self.clock() + wait > end:  # 等不到了：還是送，總比確定沒關好
                self._changed = float("-inf")
                wait = self._due(self._last, self._changed) - self.clock()
            if wait > 0:
                self.sleep(wait)
            self.step()

    def read(self) -> bool | None:
        return None if self._ir or self._planned() else self.other.read()

    def _planned(self) -> bool:
        """排著的都送完之後，我以為它開著嗎。"""
        states = [k == "on" for k, _ in self._queue if k in ("on", "off_last")]
        return states[-1] if states else self._on

    def _due(self, last: float, changed: float) -> float:
        return max(last + GAP_S, changed + self.settings.ir_boot_s)

    def _code(self, key: str) -> tuple[int, int]:
        return CODES[self.settings.ir_code][key]

    def _add(self, kind: str, key: str) -> None:
        self._queue.append((kind, self._code(key)))
