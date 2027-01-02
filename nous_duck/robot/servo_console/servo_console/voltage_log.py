"""電池電壓的長期歷史（控制台「電力」分頁）：每 3 分鐘一筆，存在 Pi 本機，重開機也還在。

記的是舵機那顆電池的電壓，有三個來源，每筆都標：
- `duckd`：平常（對話、開車）duckd 握著匯流排，用它的 `battery_alert.filtered_v`（最近 10 秒各顆中位數的中位數）。
- `bus`：調校模式控制台自己讀的各顆中位數。
- `rest`：頭放鬆、沒有人握著匯流排時，控制台每格自己讀一次（rest_voltage.py，只讀）。沒有負載，會比出力時略高。

誠實規則：
- **讀不到就不記**（舵機沒電、控制台沒在跑）。頭放鬆時 duckd 的 `filtered_v` 會停在舊值，所以看 `reading_age_s`。空白不補線。
- Pi 4 量不到自己的 5 V 輸入電壓，只記那一格有幾秒欠壓旗標是亮的（每秒看一次，和有沒有讀到電壓無關）。整格都沒有電壓就沒有那一筆。Pi 用另一顆電池時，那顆完全沒有紀錄。
- 有沒有在充電照 duckd 的判斷記，不知道就是 null，不寫成「沒在充」。
- **只給人看，任何安全判斷都不讀這裡**（頭放鬆時的讀值另外直接交給 duckd，不經過這份紀錄）。

檔案：`<資料夾>/YYYY-MM-DD.jsonl`（本機日期），一行 3 分鐘（2026-12-26 以前的是一分鐘一行，照樣讀得懂），每天約 40 KB，留 `KEEP_DAYS` 天。
時間用系統時鐘。Pi 4 沒有電池時鐘，剛開機、還沒對時前記下的時間可能不準。
"""
from __future__ import annotations

import json
import math
import time
from datetime import datetime, timedelta
from pathlib import Path

from .minute_log import KEEP_DAYS, RANGES, MinuteLog, day_of, merge_charging, num  # noqa: F401  RANGES 給 server 與測試用

#: duckd 的電壓超過這麼久沒更新就不是現在的值（和 duckd battery_watch.STALE_S 相同）
STALE_S = 5.0
#: 控制台自己讀電壓只在每分鐘的這幾秒（避開整分：自動抬頭、休息、預約都在整分觸發）
REST_SECONDS = (25, 45)
UNDER_VOLTAGE = 0x1


def charging_from_duckd(status: dict | None) -> bool | None:
    """duckd 判斷的充電狀態；不知道、連不上、舊版沒有這個欄位都是 None。"""
    state = (status or {}).get("state")
    battery = state.get("battery") if isinstance(state, dict) else None
    chg = battery.get("charging") if isinstance(battery, dict) else None
    return chg if isinstance(chg, bool) else None


def reading_from_duckd(status: dict | None) -> dict | None:
    """duckd `status` 回覆 → {v, src, chg}；沒有現在的電壓回 None。"""
    ba = (status or {}).get("battery_alert")
    if not isinstance(ba, dict):
        return None
    v, age = num(ba.get("filtered_v")), num(ba.get("reading_age_s"))
    if v is None or v <= 0 or age is None or age > STALE_S:
        return None
    return {"v": v, "src": "duckd", "chg": charging_from_duckd(status)}


def _days(rows: list[dict]) -> list[dict]:
    """每天（本機日期）的最低、最高、有沒有充電紀錄。用細的紀錄算，不用圖上跨日的大格子。"""
    out: dict[str, dict] = {}
    for r in sorted(rows, key=lambda r: r["t"]):
        k = day_of(r["t"])
        d = out.setdefault(k, {"day": k, "lo": r["lo"], "hi": r["hi"], "charged": False})
        d.update(lo=min(d["lo"], r["lo"]), hi=max(d["hi"], r["hi"]), charged=d["charged"] or r.get("chg") is True)
    return list(out.values())


class VoltageLog(MinuteLog):
    what = "電壓歷史"
    step_s = 180
    #: 現在讀不到電壓的原因（頁面顯示）；有讀值是 None
    why: str | None = None

    def missing(self) -> bool:
        """這一格還沒有任何電壓，而且現在離整分夠遠，可以自己讀。平常 duckd 一秒內就有讀值。"""
        if not REST_SECONDS[0] <= self.clock() % 60 <= REST_SECONDS[1]:
            return False
        slot = self._slot()
        with self._lock:
            return not (self._minute == slot and any(s["n"] for s in self._samples))

    @staticmethod
    def merge(rows: list[dict], t: int) -> dict | None:
        """幾筆併成一筆：最低取最低、最高取最高、平均照筆數加權。`n` 是 0 的只有欠壓旗標、沒有電壓。"""
        uv = sum(r.get("uv") or 0 for r in rows)
        rows = [r for r in rows if r["n"]]
        if not rows:
            return None
        n = sum(r["n"] for r in rows)
        src = {r.get("src") for r in rows}
        return {
            "t": t, "v": round(sum(r["v"] * r["n"] for r in rows) / n, 3),
            "lo": min(r["lo"] for r in rows), "hi": max(r["hi"] for r in rows), "n": n,
            "src": src.pop() if len(src) == 1 else "mixed",
            "chg": merge_charging(rows),
            "uv": uv,
        }

    @staticmethod
    def valid(r: dict) -> bool:
        return all(num(r.get(k)) is not None for k in ("v", "lo", "hi", "n")) and r["n"] >= 1

    def add(self, reading: dict | None, throttled: int | None = None) -> None:
        """每秒呼叫一次。`reading` 是 None 時這一秒沒有電壓。"""
        v = num((reading or {}).get("v"))
        uv = 1 if throttled is not None and throttled & UNDER_VOLTAGE else 0
        if v is None or v <= 0:
            self._push({"n": 0, "uv": 1} if uv else None)
            return
        self._push({"v": v, "lo": round(v, 2), "hi": round(v, 2), "n": 1, "src": reading.get("src"), "chg": reading.get("chg"), "uv": uv})

    def view(self, name: str) -> dict:
        """頁面要的一段歷史。`rows` 只有有讀值的格子，中間缺的就是那段時間沒有讀值。"""
        size, start, now, rows = self._window(name)
        inside = [r for r in rows if start <= r["t"] <= now]
        latest = max((r for r in rows if r["t"] <= now), key=lambda r: r["t"], default=None)
        return {"range": name, "from": round(start), "to": round(now), "bin_s": size, "keep_days": KEEP_DAYS, "error": self.error, "why": self.why, "step_s": self.step_s, "mock": self.mock,
                "latest": latest, "days": _days(inside), "rows": self._bin(inside, size)}


def write_mock_history(directory: Path, days: int = 30, now: float | None = None) -> None:
    """**模擬的歷史（mock）**，給電腦上預覽用：每天放電約 14 小時、中午關機一小時、晚上充電。不是量到的資料。"""
    end = int((time.time() if now is None else now) // 60) * 60
    for back in range(days, -1, -1):
        day = datetime.fromtimestamp(end).date() - timedelta(days=back)
        midnight = int(datetime(day.year, day.month, day.day).timestamp())
        lines = []
        for m in range(0, 1440, 3):
            t, h = midnight + m * 60, m / 60
            if t >= end or 13 <= h < 14:  # 關機、沒有讀值的時段
                continue
            charging = h >= 21 or h < 1
            v = 7.35 + 0.95 * min(1.0, ((h - 21) % 24) / 3) if charging else 8.25 - 0.9 * (h - 7) / 14
            v += 0.03 * math.sin(m * 1.7 + back)
            lines.append(json.dumps({"t": t, "v": round(v, 3), "lo": round(v - (0.05 if charging else 0.18), 2), "hi": round(v + 0.04, 2),
                                     "n": 1 if 1 <= h < 7 else 180, "src": "rest" if 1 <= h < 7 else "duckd", "chg": charging, "uv": 0}, separators=(",", ":")))
        if lines:
            (directory / f"{day.isoformat()}.jsonl").write_text("\n".join(lines) + "\n")
