"""節日表：今天要不要在待機時顯示節慶圖示（使用者 2026-12-30 要求）。

- 只用日期判斷：不連網、不讀行事曆、不經過 Nous。日期由呼叫端給（duckd 用 Pi 的本地日期，沒對時就不問）。
- 「節日前兩天」＝從前兩天到節日當天，共三天。
- 農曆節日是**預先算好**的國曆日期（`LUNAR_DATES`），不在 Pi 上推算。表用完之後的年份沒有農曆節日，不猜。
  `tests/test_festive.py` 每次都用天文公式從頭推算一次來核對；和香港天文台公布的表、macOS 農曆的比對見
  `docs/validation/festive-eyes-2026-12-30.md`。

圖示的畫法在 `festive_icons.py`，兩眼參數在 `expressions.FESTIVE`。
"""

from __future__ import annotations

from datetime import date, timedelta

LEAD_DAYS = 2  # 使用者說的「節日前兩天」

#: 節日代號 → 中文名稱。圖示代號是 "festive_" 加節日代號
FESTIVALS: dict[str, str] = {
    "new_year": "元旦",
    "spring": "春節",
    "lantern": "元宵",
    "dragon_boat": "端午",
    "mid_autumn": "中秋",
    "halloween": "萬聖節",
    "christmas": "聖誕節",
}

#: 國曆固定日期的節日（月, 日）
SOLAR_DATES: dict[str, tuple[int, int]] = {"new_year": (1, 1), "halloween": (10, 31), "christmas": (12, 25)}

#: 農曆節日的國曆日期：正月初一、正月十五、五月初五、八月十五（東經 120 度的日期）
LUNAR_DATES: dict[int, dict[str, tuple[int, int]]] = {
    2026: {"spring": (2, 17), "lantern": (3, 3), "dragon_boat": (6, 19), "mid_autumn": (9, 25)},
    2027: {"spring": (2, 6), "lantern": (2, 20), "dragon_boat": (6, 9), "mid_autumn": (9, 15)},
    2028: {"spring": (1, 26), "lantern": (2, 9), "dragon_boat": (5, 28), "mid_autumn": (10, 3)},
    2029: {"spring": (2, 13), "lantern": (2, 27), "dragon_boat": (6, 16), "mid_autumn": (9, 22)},
    2030: {"spring": (2, 3), "lantern": (2, 17), "dragon_boat": (6, 5), "mid_autumn": (9, 12)},
    2031: {"spring": (1, 23), "lantern": (2, 6), "dragon_boat": (6, 24), "mid_autumn": (10, 1)},
    2032: {"spring": (2, 11), "lantern": (2, 25), "dragon_boat": (6, 12), "mid_autumn": (9, 19)},
    2033: {"spring": (1, 31), "lantern": (2, 14), "dragon_boat": (6, 1), "mid_autumn": (9, 8)},
    2034: {"spring": (2, 19), "lantern": (3, 5), "dragon_boat": (6, 20), "mid_autumn": (9, 27)},
    2035: {"spring": (2, 8), "lantern": (2, 22), "dragon_boat": (6, 10), "mid_autumn": (9, 16)},
}


def festival_date(festival: str, year: int) -> date | None:
    """這個節日在那一年的國曆日期；農曆節日超出表的範圍回 None。"""
    md = SOLAR_DATES.get(festival) or LUNAR_DATES.get(year, {}).get(festival)
    return None if md is None else date(year, *md)


def festival_on(today: date) -> str | None:
    """`today` 落在哪個節日的範圍（前 `LEAD_DAYS` 天到當天）；都不是就 None。元旦的前兩天在前一年，所以往後看。"""
    for ahead in range(LEAD_DAYS + 1):
        day = today + timedelta(days=ahead)
        for name in FESTIVALS:
            if festival_date(name, day.year) == day:
                return name
    return None


def icon_of(festival: str) -> str:
    return f"festive_{festival}"
