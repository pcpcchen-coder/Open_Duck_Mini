"""決定這一刻螢幕要做什麼：熄屏，或畫哪一個畫面、用多亮。純邏輯，時間由外面給（ADR-0025 §2.3、§2.4、§2.7）。

優先順序（由高到低）：
1. 設定關掉 → 熄屏
2. 走路中或交接中（或有會讀 IMU 的程式）→ 熄屏（預設），或「走路中」畫面（`while_moving = notice`）
3. 有異常 → 插播（夜間也亮，用最暗）
4. 夜間 → 熄屏（預設）、最暗或照常
5. 閒置太久 → 熄屏
6. 輪播 4 頁
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from . import model
from . import texts as T
from .render import Screen
from .sources import Snapshot

#: 設定的預設值（和設定頁 schema 的 `status_display.*` 相同；tests/test_settings.py 核對）
DEFAULTS = {
    "status_display.enabled": True,
    "status_display.brightness": 40,
    "status_display.dwell_s": 8,
    "status_display.night_mode": "off",
    "status_display.night_start": "23:00",
    "status_display.night_end": "07:00",
    "status_display.idle_off_min": 15,
    "status_display.show_ip": True,
    "status_display.while_moving": "off",
}
#: 夜間「最暗」與插播在夜間用的亮度（SH1106／SSD1306 的對比值 0～255）
DIM_CONTRAST = 1


@dataclass(frozen=True)
class Decision:
    screen: Screen | None  # None＝熄屏
    contrast: int = 0
    why: str = ""  # 給 log 與設定頁看：rotate／alert／moving／night／idle／disabled


def contrast_of(percent: float) -> int:
    return max(1, min(255, round(255 * float(percent) / 100)))


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def in_night(wall: float, start: str, end: str, localtime=time.localtime) -> bool:
    lt = localtime(wall)
    now, a, b = lt.tm_hour * 60 + lt.tm_min, _minutes(start), _minutes(end)
    if a == b:
        return False
    return a <= now < b if a < b else (now >= a or now < b)


class Scheduler:
    def __init__(self, clock=time.monotonic, localtime=time.localtime):
        self.clock, self.localtime = clock, localtime
        self._t0 = clock()
        self._active_at = self._t0  # 最近一次「有事」的時間（閒置熄屏用）
        self._last_sig: tuple | None = None
        self.last: Decision | None = None

    def poke(self) -> None:
        """有事（服務啟動、設定改了）：閒置計時重來。"""
        self._active_at = self.clock()

    def _activity(self, s: Snapshot, alerts: list[model.Alert]) -> None:
        """對話中、Nous 連線改變、走路狀態改變、有異常：都算「有事」。"""
        d = s.duckd or {}
        presence = (d.get("state") or {}).get("presence")
        sig = (presence, d.get("connected"), model.walk_state(s), tuple(a.key for a in alerts))
        if sig != self._last_sig or presence not in (None, "idle", "sleeping") or alerts:
            self._active_at = self.clock()
        self._last_sig = sig

    def decide(self, s: Snapshot, cfg: dict) -> Decision:
        now = self.clock()
        alerts = model.alerts(s)
        self._activity(s, alerts)
        night = in_night(s.wall, cfg["status_display.night_start"], cfg["status_display.night_end"], self.localtime)
        normal = contrast_of(cfg["status_display.brightness"])
        if not cfg["status_display.enabled"]:
            d = Decision(None, why="disabled")
        elif model.moving(s):
            if cfg["status_display.while_moving"] == "notice":
                d = Decision(Screen(T.MOVING_TITLE, T.MOVING_LINES + ("",)), DIM_CONTRAST if night else normal, "moving")
            else:
                d = Decision(None, why="moving")
        elif alerts:
            level = "bad" if any(a.level == "bad" for a in alerts) else "warn"
            d = Decision(Screen(T.ALERT_TITLE[level], tuple(model.alert_lines(alerts)), inverted=True),
                         DIM_CONTRAST if night else normal, "alert")
        elif night and cfg["status_display.night_mode"] == "off":
            d = Decision(None, why="night")
        elif cfg["status_display.idle_off_min"] > 0 and now - self._active_at >= cfg["status_display.idle_off_min"] * 60:
            d = Decision(None, why="idle")
        else:
            dwell = max(1.0, float(cfg["status_display.dwell_s"]))
            i = int((now - self._t0) // dwell) % len(model.PAGES)
            page = model.PAGES[i]
            screen = Screen(T.PAGE_TITLES[page], tuple(model.page_lines(page, s, cfg["status_display.show_ip"])),
                            right=f"{i + 1}/{len(model.PAGES)}")
            dim = night and cfg["status_display.night_mode"] == "dim"
            d = Decision(screen, DIM_CONTRAST if dim else normal, "rotate")
        self.last = d
        return d
