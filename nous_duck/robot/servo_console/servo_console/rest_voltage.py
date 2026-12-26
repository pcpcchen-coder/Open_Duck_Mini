"""頭放鬆、沒有程式握著舵機匯流排時，控制台自己讀一次電池電壓（2026-12-26）。

duckd 把頭放鬆後會關掉序列埠，整個休息時段就沒有人讀電壓，歷史會空白好幾個小時。這裡補上：
打開序列埠 → 讀頭部幾顆的「目前電壓」→ 馬上關掉。**只讀**：不寫任何暫存器，不開關扭力，不動頭與履帶。

不和 duckd 搶：
- duckd 說它握著（出力、停放）或借出去了，就不開。
- 開之前、開之後各掃一次誰開著序列埠；有別人就一個封包都不送，直接關掉。
- duckd 接手前也會掃，看到控制台開著就不接手、30 秒後再試。所以序列埠要開得越短越好，也只在一格紀錄沒有別的讀值時才開。
"""
from __future__ import annotations

import statistics
import time
from typing import Callable

#: 讀不到時隔這麼久再試（秒）
RETRY_S = 20.0
READS = 3


def duckd_holds(status: dict | None) -> str | None:
    """duckd 自己說匯流排有人用的原因；沒人用、連不上 duckd 都是 None（連不上時靠掃描序列埠判斷）。"""
    s = status or {}
    if s.get("bus_lent"):
        return "匯流排借出去了"
    if s.get("engaged") or s.get("parked"):
        return "duckd 握著匯流排，但沒有給現在的電壓"
    return None


class RestVoltage:
    def __init__(self, bus_factory: Callable[[], object], ids: list[int], port_users: Callable[[], list[tuple[int, str]]] = lambda: [],
                 clock: Callable[[], float] = time.monotonic):
        self.bus_factory = bus_factory
        self.ids = list(ids)
        self.port_users = port_users
        self.clock = clock
        self._next_try = 0.0
        #: 最近一次讀不到的原因；讀到了是 None
        self.why: str | None = None

    def read(self, status: dict | None) -> float | None:
        """呼叫端要拿著 `Controller.lock`，而且確定控制台自己沒有連線。"""
        now = self.clock()
        if now < self._next_try:
            return None
        self._next_try = now + RETRY_S
        self.why = duckd_holds(status) or self._occupied()
        if self.why:
            return None
        bus = self.bus_factory()
        try:
            bus.open()
            self.why = self._occupied()
            if self.why:
                return None
            volts = [v for _ in range(READS) for v in bus.read_voltage(self.ids) if v > 0]
        except Exception as exc:  # noqa: BLE001 序列埠不在、舵機沒電、封包壞掉
            self.why = f"舵機沒有回應（舵機電源有開嗎？）：{str(exc)[:120]}"
            return None
        finally:
            bus.close()
        if not volts:
            self.why = "舵機回報的電壓是 0"
            return None
        self._next_try = 0.0
        return statistics.median(volts)

    def _occupied(self) -> str | None:
        return "序列埠正被其他程式使用" if self.port_users() else None
