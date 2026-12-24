"""電池電壓的長期歷史（控制台「電力」分頁）：每分鐘一筆，存在 Pi 本機，重開機也還在。

記的是舵機那顆電池的電壓，有兩個來源，每筆都標：
- `duckd`：平常（對話、開車）duckd 握著匯流排，用它的 `battery_alert.filtered_v`（最近 10 秒各顆中位數的中位數）。
- `bus`：調校模式控制台自己讀的各顆中位數。

誠實規則：
- **讀不到就不記**。頭放鬆時 duckd 不讀電壓，`filtered_v` 會停在舊值，所以看 `reading_age_s`；那段時間在圖上是空白，不補線。
- Pi 4 量不到自己的 5 V 輸入電壓，只記那一分鐘有幾秒欠壓旗標是亮的。Pi 用另一顆電池時，那顆完全沒有紀錄。
- 有沒有在充電照 duckd 的判斷記，不知道就是 null，不寫成「沒在充」。
- **只給人看，任何安全判斷都不讀這裡**。

檔案：`<資料夾>/YYYY-MM-DD.jsonl`（本機日期），一行一分鐘，每天約 100 多 KB，留 `KEEP_DAYS` 天。
時間用系統時鐘。Pi 4 沒有電池時鐘，剛開機、還沒對時前記下的時間可能不準。
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

log = logging.getLogger("servo_console.voltage_log")

KEEP_DAYS = 90
#: duckd 的電壓超過這麼久沒更新就不是現在的值（和 duckd battery_watch.STALE_S 相同）
STALE_S = 5.0
UNDER_VOLTAGE = 0x1
#: 頁面能選的範圍：名稱 → (總秒數, 一格幾秒)。每個範圍最多約 500 格
RANGES = {"24h": (86_400, 180), "7d": (7 * 86_400, 1_200), "30d": (30 * 86_400, 5_400), "90d": (90 * 86_400, 16_200)}
_FILE = re.compile(r"^\d{4}-\d{2}-\d{2}\.jsonl$")


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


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
    v, age = _num(ba.get("filtered_v")), _num(ba.get("reading_age_s"))
    if v is None or v <= 0 or age is None or age > STALE_S:
        return None
    return {"v": v, "src": "duckd", "chg": charging_from_duckd(status)}


def _merge(rows: list[dict], t: int) -> dict:
    """幾筆併成一筆：最低取最低、最高取最高、平均照筆數加權。"""
    n = sum(r["n"] for r in rows)
    chg = [r.get("chg") for r in rows]
    src = {r.get("src") for r in rows}
    return {
        "t": t, "v": round(sum(r["v"] * r["n"] for r in rows) / n, 3),
        "lo": min(r["lo"] for r in rows), "hi": max(r["hi"] for r in rows), "n": n,
        "src": src.pop() if len(src) == 1 else "mixed",
        # 有一筆在充就標在充；全部都說沒在充才是 false
        "chg": True if True in chg else False if all(c is False for c in chg) else None,
        "uv": sum(r.get("uv") or 0 for r in rows),
    }


def _bin(rows: list[dict], size: int) -> list[dict]:
    groups: dict[int, list[dict]] = {}
    for r in rows:
        groups.setdefault(int(r["t"] // size) * size, []).append(r)
    return [_merge(groups[t], t) for t in sorted(groups)]


def _days(rows: list[dict]) -> list[dict]:
    """每天（本機日期）的最低、最高、有沒有充電紀錄。用細的紀錄算，不用圖上跨日的大格子。"""
    out: dict[str, dict] = {}
    for r in sorted(rows, key=lambda r: r["t"]):
        k = datetime.fromtimestamp(r["t"]).date().isoformat()
        d = out.setdefault(k, {"day": k, "lo": r["lo"], "hi": r["hi"], "charged": False})
        d.update(lo=min(d["lo"], r["lo"]), hi=max(d["hi"], r["hi"]), charged=d["charged"] or r.get("chg") is True)
    return list(out.values())


def _parse(line: str) -> dict | None:
    """讀不懂的行（例如斷電時只寫了一半）略過，檔案裡照樣留著。"""
    try:
        r = json.loads(line)
    except ValueError:
        return None
    if not isinstance(r, dict) or any(_num(r.get(k)) is None for k in ("t", "v", "lo", "hi", "n")) or r["n"] < 1:
        return None
    return r


class VoltageLog:
    def __init__(self, directory: Path | str, clock: Callable[[], float] = time.time, mock: bool = False):
        self.dir = Path(directory)
        self.mock = mock  # 模擬的電壓：頁面要標
        self.clock = clock
        self._lock = threading.Lock()  # 目前這一分鐘與寫檔
        self._read_lock = threading.Lock()  # 一次只讀一份，免得好幾個頁面同時佔 CPU
        self._minute: int | None = None
        self._samples: list[dict] = []
        self._pruned_on: str | None = None
        self._cache: dict[str, tuple[tuple[int, int], list[dict]]] = {}
        #: 寫入失敗的原因（磁碟滿、沒有權限）；頁面要顯示，不能看起來像正常在記
        self.error: str | None = None

    # ------------------------------------------------------------ 記
    def add(self, reading: dict | None, throttled: int | None = None) -> None:
        """每秒呼叫一次。`reading` 是 None 時這一秒沒有電壓，只會讓上一分鐘的紀錄寫出去。"""
        with self._lock:
            minute = int(self.clock() // 60) * 60
            if self._minute is not None and minute != self._minute:
                self._write()
            self._minute = minute
            v = _num((reading or {}).get("v"))
            if v is not None and v > 0:
                self._samples.append({"v": v, "lo": round(v, 2), "hi": round(v, 2), "n": 1, "src": reading.get("src"),
                                      "chg": reading.get("chg"), "uv": 1 if throttled is not None and throttled & UNDER_VOLTAGE else 0})

    def flush(self) -> None:
        """停止服務時把還沒滿一分鐘的寫出去。"""
        with self._lock:
            self._write()

    def _write(self) -> None:
        rows, minute = self._samples, self._minute
        self._samples = []
        if not rows or minute is None:
            return
        day = datetime.fromtimestamp(minute).date().isoformat()
        path = self.dir / f"{day}.jsonl"
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            with path.open("a+b") as f:
                # 上次斷電只寫了一半（沒有換行）：先換行，不要黏在壞掉的那行後面
                if f.tell() > 0:
                    f.seek(-1, 2)
                    if f.read(1) != b"\n":
                        f.write(b"\n")
                f.write((json.dumps(_merge(rows, minute), separators=(",", ":")) + "\n").encode())
        except OSError as exc:
            if self.error is None:
                log.warning("電壓歷史寫不進去：%s", exc)
            self.error = f"寫不進去：{exc.strerror or exc}"
            return
        self.error = None
        if self._pruned_on != day:
            self._pruned_on = day
            self._prune(date.fromisoformat(day))

    def _prune(self, today: date) -> None:
        """刪掉超過保留天數的檔案；只碰自己命名格式的檔案。時鐘不準（日期在未來的檔案）不刪。"""
        oldest = (today - timedelta(days=KEEP_DAYS)).isoformat()
        for name in self._files():
            if name[:10] < oldest:
                try:
                    (self.dir / name).unlink()
                    self._cache.pop(name, None)
                except OSError as exc:
                    log.warning("電壓歷史：刪不掉過期的 %s：%s", name, exc)

    def _files(self) -> list[str]:
        try:
            return sorted(p.name for p in self.dir.iterdir() if _FILE.match(p.name))
        except OSError:
            return []

    # ------------------------------------------------------------ 看
    def _day(self, name: str, size: int) -> list[dict]:
        """一天的紀錄。長範圍用併成 10 分鐘的版本，檔案沒變就不重讀。"""
        path = self.dir / name
        try:
            st = path.stat()
            key = (st.st_mtime_ns, st.st_size)
            if size >= 600 and name in self._cache and self._cache[name][0] == key:
                return self._cache[name][1]
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            log.warning("電壓歷史：讀不到 %s：%s", name, exc)
            return []
        rows = [r for line in text.splitlines() if (r := _parse(line)) is not None]
        if size < 600:
            return rows
        rows = _bin(rows, 600)
        self._cache[name] = (key, rows)
        time.sleep(0.002)  # 讓控制迴圈（同一個行程）有機會跑
        return rows

    def view(self, name: str) -> dict:
        """頁面要的一段歷史。`rows` 只有有讀值的格子，中間缺的就是那段時間沒有讀值。"""
        span, size = RANGES[name]
        now = self.clock()
        start = now - span
        first, last = datetime.fromtimestamp(start).date().isoformat(), datetime.fromtimestamp(now).date().isoformat()
        with self._read_lock:
            rows = [r for f in self._files() if first <= f[:10] <= last for r in self._day(f, size)]
        with self._lock:
            if self._samples and self._minute is not None:
                rows.append(_merge(self._samples, self._minute))  # 還沒寫出去的這一分鐘
        inside = [r for r in rows if start <= r["t"] <= now]
        latest = max((r for r in rows if r["t"] <= now), key=lambda r: r["t"], default=None)
        return {"range": name, "from": round(start), "to": round(now), "bin_s": size, "keep_days": KEEP_DAYS, "error": self.error, "mock": self.mock,
                "latest": latest, "days": _days(inside), "rows": _bin(inside, size)}


def write_mock_history(directory: Path, days: int = 30, now: float | None = None) -> None:
    """**模擬的歷史（mock）**，給電腦上預覽用：每天放電約 14 小時、休息時沒有讀值、晚上充電。不是量到的資料。"""
    end = int((time.time() if now is None else now) // 60) * 60
    for back in range(days, -1, -1):
        day = datetime.fromtimestamp(end).date() - timedelta(days=back)
        midnight = int(datetime(day.year, day.month, day.day).timestamp())
        lines = []
        for m in range(0, 1440):
            t, h = midnight + m * 60, m / 60
            if t >= end or 1 <= h < 7 or 13 <= h < 14:  # 頭放鬆、沒有讀值的時段
                continue
            charging = h >= 21 or h < 1
            v = 7.35 + 0.95 * min(1.0, ((h - 21) % 24) / 3) if charging else 8.25 - 0.9 * (h - 7) / 14
            v += 0.03 * math.sin(m * 1.7 + back)
            lines.append(json.dumps({"t": t, "v": round(v, 3), "lo": round(v - (0.05 if charging else 0.18), 2), "hi": round(v + 0.04, 2),
                                     "n": 60, "src": "duckd", "chg": charging, "uv": 0}, separators=(",", ":")))
        if lines:
            (directory / f"{day.isoformat()}.jsonl").write_text("\n".join(lines) + "\n")
