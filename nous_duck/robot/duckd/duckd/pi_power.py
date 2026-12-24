"""Pi 供電／降頻旗標的背景讀取（`vcgencmd get_throttled`）。

讀一次要開子行程，慢的時候可能卡到逾時（2 s）。控制迴圈不能等它，所以由背景執行緒每 `PERIOD_S` 讀一次，
其他地方只看快取（`value()`，不會等）。快取超過 `STALE_S` 沒更新就回 None（不知道）：出發前的檢查把不知道當成不能出發。

`value()` 是韌體的原始旗標；低 4 位是「現在」：0x1 欠壓、0x2 頻率上限、0x4 降頻、0x8 溫度上限。
驗證層級：單元測試（假的讀取函式，mock），沒有上 Pi。
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from .walk_session import read_throttled

log = logging.getLogger("duckd.pi_power")

PERIOD_S = 1.0
#: 讀取本身最多 2 s（read_throttled 的逾時）加一次週期，再留一點餘裕
STALE_S = 5.0
UNDER_VOLTAGE = 0x1


class PiPowerWatch:
    def __init__(self, read: Callable[[], int | None] = read_throttled, *, period_s: float = PERIOD_S,
                 clock: Callable[[], float] = time.monotonic):
        self._read, self._period, self._clock = read, period_s, clock
        self._last: tuple[int, float] | None = None  # (旗標, 讀到的時間)；整組換掉，讀的人不用鎖
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.failures = 0  # 開機以來讀失敗幾次
        self._failing = False

    def poll(self) -> None:
        """讀一次（背景執行緒呼叫）。讀不到就不更新，讓快取自己變舊。"""
        try:
            v = self._read()
        except Exception:  # noqa: BLE001 - 讀取失敗不能讓背景執行緒死掉
            log.exception("讀 Pi 供電旗標失敗")
            v = None
        if v is None:
            self.failures += 1
            if not self._failing:
                log.warning("讀不到 Pi 供電旗標（vcgencmd get_throttled）")
            self._failing = True
            return
        self._failing = False
        old = self._last
        self._last = (v, self._clock())
        if old is None or old[0] != v:
            (log.warning if v & 0xF else log.info)("Pi 供電旗標 throttled=0x%x", v)

    def value(self) -> int | None:
        """最近的旗標；沒讀到過或太舊回 None。不會等。"""
        last = self._last
        return None if last is None or self._clock() - last[1] > STALE_S else last[0]

    def view(self) -> dict:
        last, v = self._last, self.value()
        text = "不知道" if v is None else "欠壓" if v & UNDER_VOLTAGE else "正常" if not v & 0xF else "沒有欠壓，但在降頻或過熱"
        return {"label": f"Pi 供電：{text}", "throttled": v, "under_voltage": None if v is None else bool(v & UNDER_VOLTAGE),
                "age_s": None if last is None else round(self._clock() - last[1], 1), "failures": self.failures}

    def start(self) -> None:
        def run() -> None:
            while not self._stop.is_set():
                self.poll()
                self._stop.wait(self._period)

        self._thread = threading.Thread(target=run, name="duckd-pi-power", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
