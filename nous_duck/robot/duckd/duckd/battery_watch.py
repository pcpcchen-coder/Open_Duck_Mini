"""快沒電預警（舵機電池，2026-12-05）：用過濾後的電壓判斷，有遲滯與持續時間。

純邏輯，時間由呼叫端傳入，可以單元測試。只看舵機匯流排電壓（各顆中位數，`BodyReading.voltage_v`）；
Pi 的電源沒有電量偵測。

- **過濾**：最近 `WINDOW_S` 秒讀值的中位數。舵機出力時的瞬間壓降只占少數讀值，不會拉低中位數。
- **預警（warn）**：過濾值連續 `SUSTAIN_S` 秒低於門檻才成立；要連續 `SUSTAIN_S` 秒回到「門檻＋`HYSTERESIS_V`」以上才解除。
- **低電壓（critical）**：duckd 已經因低電壓擋下動作（`low_voltage`，安全門檻 `refuse_v`，預設 6.6 V，設定頁
  `power.refuse_volt` 可調）。
  解除條件同上，但門檻是安全門檻＋遲滯。
- **沒有讀值時**（頭放鬆、放開匯流排）：計時暫停，不會**新觸發**；已經成立的等級保留到再讀到恢復為止
  （電池放著不會自己回升，除非在充電；放鬆後沒負載電壓會回升一點，下一次讀到就可能解除）。
"""
from __future__ import annotations

import statistics
from collections import deque

from .limits import VOLT_REFUSE_V

#: 中位數過濾的時間窗（秒）
WINDOW_S = 10.0
#: 至少要有幾筆讀值，過濾值才算數
MIN_SAMPLES = 3
#: 低於門檻要持續多久才成立、回到門檻＋遲滯以上要持續多久才解除（秒）
SUSTAIN_S = 30.0
#: 遲滯（V）
HYSTERESIS_V = 0.15
#: 預設預警門檻（V）與設定頁可調範圍。根據見 ADR-0012 補充（2026-12-05）
WARN_DEFAULT_V = 7.2
WARN_RANGE_V = (6.8, 7.8)
#: 讀值超過這麼久沒更新，就當作「沒有讀值」（秒）
STALE_S = 5.0

LEVELS = ("ok", "warn", "critical")


class _Latch:
    """低於 `line` 持續 SUSTAIN_S 成立；高於 line＋遲滯持續 SUSTAIN_S 解除。"""

    def __init__(self) -> None:
        self.on = False
        self._since: float | None = None  # 開始符合「要翻轉」條件的時間

    def update(self, now: float, v: float, line: float) -> None:
        flip = (v >= line + HYSTERESIS_V) if self.on else (v < line)
        if not flip:
            self._since = None
            return
        if self._since is None:
            self._since = now
        if now - self._since >= SUSTAIN_S:
            self.on, self._since = not self.on, None

    def pause(self) -> None:
        self._since = None


class BatteryWatch:
    def __init__(self, warn_v: float = WARN_DEFAULT_V) -> None:
        self.warn_v = warn_v
        self.refuse_v = VOLT_REFUSE_V  # 安全門檻；core 套用設定時和身體後端一起改
        self._samples: deque[tuple[float, float]] = deque()
        self._warn = _Latch()
        self._critical = _Latch()
        self._fault = False
        self.filtered_v: float | None = None
        self.last_reading_at: float | None = None

    def set_warn_v(self, v: float) -> float:
        self.warn_v = min(max(float(v), WARN_RANGE_V[0]), WARN_RANGE_V[1])
        return self.warn_v

    def update(self, now: float, voltage_v: float | None, low_voltage_fault: bool = False) -> str:
        """每一拍呼叫一次。`low_voltage_fault`：duckd 這一拍因低電壓擋下動作（舵機控制器連續讀到低於安全門檻）。"""
        if voltage_v is not None and voltage_v > 0:
            self._samples.append((now, float(voltage_v)))
            self.last_reading_at = now
        while self._samples and now - self._samples[0][0] > WINDOW_S:
            self._samples.popleft()
        if low_voltage_fault:  # 已經由舵機控制器確認過（連續讀到低），直接成立
            self._critical.on, self._fault = True, True
        fresh = self.last_reading_at is not None and now - self.last_reading_at <= STALE_S
        if fresh and len(self._samples) >= MIN_SAMPLES:
            self.filtered_v = statistics.median(v for _, v in self._samples)
            self._warn.update(now, self.filtered_v, self.warn_v)
            if not low_voltage_fault:
                self._critical.update(now, self.filtered_v, self.refuse_v)
        else:
            self._warn.pause()
            self._critical.pause()
        return self.level

    @property
    def level(self) -> str:
        if self._critical.on:
            return "critical"
        return "warn" if self._warn.on else "ok"

    def status(self, now: float) -> dict:
        return {
            "level": self.level,
            "warn_v": self.warn_v,
            "refuse_v": self.refuse_v,
            "filtered_v": None if self.filtered_v is None else round(self.filtered_v, 2),
            "reading_age_s": None if self.last_reading_at is None else round(now - self.last_reading_at, 1),
        }


class BatteryNotifier:
    """什麼時候要告訴 Nous 變嚴重了（duck-link 事件 `battery_low`）：ok→warn、ok→critical、warn→critical 各一次。

    - duckd 啟動後，開始有過濾值的頭 `WINDOW_S` 秒用來定基準；那時就已經低於門檻：當成已知，不送
      （重啟不重複通知；現況在 `state.battery.alert_level`）。
    - 降回來不送；要回到門檻＋遲滯以上，之後再變低才會再送。
    """

    def __init__(self) -> None:
        self.known: str | None = None  # 已經知道的等級；None＝還沒定基準
        self._first_at: float | None = None

    @staticmethod
    def _below(w: BatteryWatch, margin: float = 0.0) -> str:
        if w.filtered_v < w.refuse_v + margin:
            return "critical"
        return "warn" if w.filtered_v < w.warn_v + margin else "ok"

    def step(self, now: float, w: BatteryWatch, level: str) -> str | None:
        """每一拍在 `BatteryWatch.update` 之後呼叫。回傳要通知的等級，或 None。"""
        if self.known is None:
            if w.filtered_v is None:
                return None
            if self._first_at is None:
                self._first_at = now
            if now - self._first_at >= WINDOW_S:
                self.known = max(level, self._below(w), key=LEVELS.index)
            return None
        if LEVELS.index(level) > LEVELS.index(self.known):
            self.known = level
            return level
        if LEVELS.index(level) < LEVELS.index(self.known):
            self.known = min(self.known, max(level, self._below(w, HYSTERESIS_V), key=LEVELS.index), key=LEVELS.index)
        return None
