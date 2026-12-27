"""導航的巡航速度：讀設定、夾在硬上限內，再分成「巡航」與「慢速」兩段。

每次出發前讀一次，走到一半改設定不會變速，下一趟才生效。讀不到、沒寫、格式不對都用 0.06 m/s。
出座、最後 30 cm、座前對位、進座、退出、原地轉不跟著變快（`NavConfig.cruise_mps`）。
點地圖、用說的出發、回充電座、叫人起床與手動 `runner` 都用這一個設定。
上限的算法與模擬見 README「移動速度」。**沒有實機**：實機導航只跑過 0.06 m/s。
"""

from __future__ import annotations

import json
from pathlib import Path

#: 設定頁的項目（E 線的 schema）：整數，公分／秒
SPEED_KEY = "motion.nav_speed_cm_s"
DEFAULT_SPEED = 0.06
#: 程式寫死的範圍：設定檔寫超過也夾在這裡。0.10＝底盤設定檔的前進指令；太慢時 `drive_check`（≥ 0.03）抓不到卡住
SPEED_MIN, SPEED_MAX = 0.04, 0.10


def read_speed(settings_dir: Path | None = None) -> float:
    """設定的巡航速度（m/s），一定在 `SPEED_MIN`～`SPEED_MAX`。"""
    from .runner import settings_dir_default  # 延後 import：runner 也用這個模組

    try:
        doc = json.loads((Path(settings_dir) if settings_dir else settings_dir_default()).joinpath("settings.json")
                         .read_text(encoding="utf-8"))
        v = doc["values"][SPEED_KEY]
        if isinstance(v, bool) or not isinstance(v, int):
            return DEFAULT_SPEED
    except (OSError, ValueError, KeyError, TypeError):
        return DEFAULT_SPEED
    return min(max(v, round(100 * SPEED_MIN)), round(100 * SPEED_MAX)) / 100


def nav_speeds(v: float) -> dict:
    """給 `stage1_navigator` 的參數：比慢速快的部分只放進巡航。"""
    return {"speed": min(v, DEFAULT_SPEED), **({"cruise_mps": v} if v > DEFAULT_SPEED else {})}
