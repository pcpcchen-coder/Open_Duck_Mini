"""可以在設定頁調的電壓門檻（使用者 2027-01-01 要求；ADR-0019 補充）。單位 V，都看舵機電池。

| 設定 | 用在哪裡 | 看哪個電壓 |
|---|---|---|
| `power.voice_start_volt` | 用說的短距離移動，出發前（`voice_move`） | 過濾後（10 秒中位數） |
| `power.nav_start_volt` | 用說的出發、委託單（`voice_mission`、`errand_launch`），以及控制台點地圖（經 `head-pose rise` 回覆的 `start_min_v`） | 過濾後 |
| `power.drive_stop_volt` | 行駛中停車（`tracks.TrackDrive`，值存在那裡） | 驅動舵機自己回報的，連續兩筆 |
| `power.refuse_volt` | 安全門檻：不接新動作、頭放下（`head_real`、`battery_watch`） | 頭部各顆中位數，連續低 |

預設值就是原本寫死的數字。範圍由 `duck_settings.schema` 檢查過，這裡再夾一次。
電池快放光時關機的門檻 `power.auto_off_volt` 在 `auto_off`。
不能調的照舊：< 6.0 V 自動緊急停止（舵機控制台的核心）、履帶舵機自己的 6.6 V 鎖住、Pi 欠壓停車。
"""
from __future__ import annotations

import math

from .limits import VOLT_REFUSE_V

VOICE_START_KEY = "power.voice_start_volt"
NAV_START_KEY = "power.nav_start_volt"
DRIVE_STOP_KEY = "power.drive_stop_volt"
REFUSE_KEY = "power.refuse_volt"

#: 出發前至少要多少。上限：快充飽、頭出力中約讀到 8.0～8.1 V，設得更高就永遠不能出發。下限和預警線相同。兩端都是自訂
START_RANGE_V = (6.8, 8.0)
#: 安全門檻。下限 6.4（自訂）：比 6.0 V 自動斷扭力高 0.4 V，來得及慢慢把頭放下
#: （2027-01-01 實機一出力約掉 0.3 V，讀值一格 0.1 V）。上限 7.2（自訂）：再高，平常用到一半頭就會放下
REFUSE_RANGE_V = (6.4, 7.2)


def volts(v, lo_hi: tuple[float, float], default: float) -> float:
    """設定值 → 夾在範圍內；沒有、型別不對、不是有限的數字就用預設。"""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return default
    return round(min(max(float(v), lo_hi[0]), lo_hi[1]), 2)


class VoltLimits:
    def __init__(self, voice_start_v: float, nav_start_v: float) -> None:
        self._defaults = (voice_start_v, nav_start_v)
        self.voice_start_v, self.nav_start_v = voice_start_v, nav_start_v
        self.refuse_v = VOLT_REFUSE_V

    def configure(self, values: dict) -> None:
        self.voice_start_v = volts(values.get(VOICE_START_KEY), START_RANGE_V, self._defaults[0])
        self.nav_start_v = volts(values.get(NAV_START_KEY), START_RANGE_V, self._defaults[1])
        self.refuse_v = volts(values.get(REFUSE_KEY), REFUSE_RANGE_V, VOLT_REFUSE_V)

    def inactive(self, warn_v: float, drive_stop_v: float | None) -> dict[str, str]:
        """設得比安全門檻低、所以不會起作用的項目與原因。`drive_stop_v` 是 None＝沒有開履帶。"""
        r, out = self.refuse_v, {}
        first = f"比安全門檻 {r:g} V 低，安全門檻會先擋"
        if self.voice_start_v < r:
            out[VOICE_START_KEY] = first
        if self.nav_start_v < r:
            out[NAV_START_KEY] = first
        if drive_stop_v is None:
            out[DRIVE_STOP_KEY] = "duckd 沒有開履帶（--tracks）"
        elif drive_stop_v < r:
            out[DRIVE_STOP_KEY] = first
        if warn_v <= r:
            out["eyes.low_battery_warn_v"] = f"沒有比安全門檻 {r:g} V 高：不會先預警，到了就直接停下動作、放下頭"
        return out
