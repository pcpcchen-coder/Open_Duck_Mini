"""頭放鬆、沒有程式握著舵機匯流排時，控制台自己讀一次電池電壓（2026-12-26）。

duckd 把頭放鬆後會關掉序列埠，整個休息時段就沒有人讀電壓，歷史會空白好幾個小時。這裡補上：
打開序列埠 → 讀頭部幾顆的「目前電壓」一次 → 馬上關掉。**只讀**：不 ping、不寫任何暫存器，不開關扭力，不動頭與履帶。
讀值進歷史紀錄，來源標 `rest`，也交給 duckd（2027-01-02）：休息時要不要通知快沒電、要不要關機由 duckd 判斷，這裡不判斷。

不和 duckd 搶（A 線 2026-12-26 看過做法）：
- 先載入 pypot、掃一次誰開著序列埠，再**當場問 duckd**（它接手時拿著鎖，回覆就會是接手後的狀態），確定沒人用才開。
  逾時或回覆壞掉就不讀；duckd 根本沒在跑時靠掃描，沒人開著才讀。對話中、快到自動抬頭的時間也不讀。
- 整分附近不讀（voltage_log.REST_SECONDS）：自動抬頭、休息、預約都在整分觸發。
- 關掉後再掃一次；看到別人開著，這筆就不要。
- 序列埠開過一次，不管有沒有讀到，都等下一格再試。
- duckd 接手前也會掃，看到控制台開著就不接手、30 秒後再試。這是剩下的代價，所以開著的時間要短。
"""
from __future__ import annotations

import statistics
import time
from datetime import datetime
from typing import Callable

from .handoff import NOT_RUNNING

#: 沒開序列埠就放棄時（有人在用、問不到 duckd），隔這麼久再看（秒）
RETRY_S = 20.0
#: 開了序列埠卻沒讀到時，隔這麼久才能再開（秒）＝一格紀錄的長度
REOPEN_S = 180.0
#: duckd 自動抬頭的時間前後這麼久不讀（秒）
AWAKE_GUARD_S = 60.0
QUIET = ("idle", "sleeping")


def blocked_by_duckd(status: dict | None, wall: float) -> str | None:
    """依 duckd 當場的回覆，現在不能讀的原因；可以讀是 None。"""
    if status == NOT_RUNNING:
        return None
    if not isinstance(status, dict) or not status.get("ok"):
        return "問不到 duckd，不知道有沒有人在用匯流排"
    if status.get("bus_lent"):
        return "匯流排借出去了"
    if status.get("engaged") is not False or status.get("parked") is not False:
        return "duckd 握著匯流排，但沒有給現在的電壓"
    if (status.get("state") or {}).get("presence") not in QUIET:
        return "鴨子正在對話，等它結束"
    awake = status.get("awake") or {}
    left = (awake.get("all_day") or {}).get("break_remaining_s")
    if left and left < AWAKE_GUARD_S / 2:
        return "鴨子快要抬頭了"
    try:
        h, m = map(int, awake["window"][0].split(":"))
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return None  # 舊版 duckd 沒有醒著時段
    now = datetime.fromtimestamp(wall)
    apart = abs(now.hour * 3600 + now.minute * 60 + now.second - h * 3600 - m * 60)
    return "鴨子快要抬頭了" if min(apart, 86_400 - apart) <= AWAKE_GUARD_S else None


class RestVoltage:
    def __init__(self, bus_factory: Callable[[], object], ids: list[int], ask_duckd: Callable[[], dict | None],
                 port_users: Callable[[], list[tuple[int, str]]] = lambda: [],
                 clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 tell_duckd: Callable[[float], object] | None = None):
        self.bus_factory = bus_factory
        self.ids = list(ids)
        self.ask_duckd = ask_duckd
        self.port_users = port_users
        self.clock = clock
        self.wall = wall
        #: 把讀值交給 duckd；模擬匯流排一定是 None（假的電壓不能讓真的 Pi 關機）
        self.tell_duckd = tell_duckd
        self._next_try = float("-inf")
        #: 最近一次讀不到的原因；讀到了是 None
        self.why: str | None = None

    def read(self) -> float | None:
        """呼叫端要拿著 `Controller.lock`，而且確定控制台自己沒有連線。"""
        now = self.clock()
        if now < self._next_try:
            return None
        self._next_try = now + RETRY_S
        bus = self.bus_factory()
        try:
            bus.preload()
        except Exception as exc:  # noqa: BLE001
            self.why = f"載入舵機函式庫失敗：{str(exc)[:120]}"
            return None
        self.why = self._occupied() or blocked_by_duckd(self.ask_duckd(), self.wall())
        if self.why:
            return None
        self._next_try = now + REOPEN_S
        try:
            bus.open()
            volts = [v for v in bus.read_voltage(self.ids) if v > 0]
        except Exception as exc:  # noqa: BLE001 序列埠不在、舵機沒電、封包壞掉
            self.why = f"舵機沒有回應（舵機電源有開嗎？）：{str(exc)[:120]}"
            return None
        finally:
            bus.close()
        self.why = self._occupied() or (None if volts else "舵機回報的電壓是 0")
        if self.why:
            return None
        self._next_try = now  # 讀到了：什麼時候再讀由紀錄的下一格決定
        return statistics.median(volts)

    def _occupied(self) -> str | None:
        return "序列埠正被其他程式使用" if self.port_users() else None
