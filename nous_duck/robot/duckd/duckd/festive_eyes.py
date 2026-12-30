"""節慶圖示的時機：節日前兩天到當天，待機時不定時插播幾秒（使用者 2026-12-30 要求）。

- 哪一天是什麼節日由 `duck_eyes.festive` 的表決定；日期用 Pi 的本地日期。沒有對時就不顯示（呼叫端把它當成不能顯示）。
- 不能顯示的那一刻立刻讓開，重新排下一次；不會補播。圖示排在警示與指定表情下面（`EyesOutput._current`）。
- 間隔與長度是我們自己訂的，不是使用者的決定，也沒有做成設定項。

只決定眼睛畫什麼：不出聲、不動頭、不動履帶，也不送任何事件給 Nous。
"""
from __future__ import annotations

import random

GAP_S = (60.0, 180.0)  # 上一次結束（或開始待機）到下一次，隨機
SHOW_S = 5.0  # 每次顯示多久


class FestiveEyes:
    def __init__(self, rng: random.Random | None = None):
        self.enabled = True  # 設定頁 eyes.festive
        self.rng = rng or random.Random()
        self.festival: str | None = None  # 今天在哪個節日的範圍（不管現在能不能顯示）
        self.showing = False
        self._next: float | None = None
        self._until = 0.0

    def step(self, now: float, festival: str | None, idle: bool) -> str | None:
        """每圈一次。`festival`：今天的節日代號；`idle`：現在是不是可以顯示的待機。回傳要顯示的節日，或 None。"""
        if festival != self.festival:  # 換日或換節日：正在播的也停，不會把圖換成另一個節日的
            self.festival, self._next, self.showing = festival, None, False
        if not (self.enabled and idle and festival is not None):
            self._next, self.showing = None, False
            return None
        if self.showing and now >= self._until:
            self.showing, self._next = False, None
        if self._next is None:
            self._next = now + self.rng.uniform(*GAP_S)
        if not self.showing and now >= self._next:
            self.showing, self._until = True, now + SHOW_S
        return festival if self.showing else None

    def view(self) -> dict:
        return {"enabled": self.enabled, "festival": self.festival, "showing": self.showing}
