"""每 `step_s` 秒一行（預設一分鐘）的本機紀錄檔（`<資料夾>/YYYY-MM-DD.jsonl`，本機日期）：寫入、保留天數、分格與快取。

`voltage_log.VoltageLog`（電池電壓）與 `charge_log.ChargeLog`（充電座插座的功率）共用；一行有哪些欄位、
怎麼併成一筆，由子類別的 `merge`／`parse` 決定。只給人看，任何安全判斷都不讀。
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

log = logging.getLogger("servo_console.minute_log")

KEEP_DAYS = 90
#: 頁面能選的範圍：名稱 → (總秒數, 一格幾秒)。每個範圍最多約 500 格
RANGES = {"24h": (86_400, 180), "7d": (7 * 86_400, 1_200), "30d": (30 * 86_400, 5_400), "90d": (90 * 86_400, 16_200)}
_FILE = re.compile(r"^\d{4}-\d{2}-\d{2}\.jsonl$")


def num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def day_of(t: float) -> str:
    return datetime.fromtimestamp(t).date().isoformat()


def merge_charging(rows: list[dict]) -> bool | None:
    """有一筆在充就標在充；全部都說沒在充才是 false；其他是不知道。"""
    chg = [r.get("chg") for r in rows]
    return True if True in chg else False if all(c is False for c in chg) else None


class MinuteLog:
    """子類別要給 `what`（訊息裡的名稱）、`merge(rows, t)` 和 `parse(row)`（欄位不對回 False）。"""

    what = "紀錄"
    #: 一行幾秒；要能整除一天
    step_s = 60

    def __init__(self, directory: Path | str, clock: Callable[[], float] = time.time, mock: bool = False):
        self.dir = Path(directory)
        self.mock = mock  # 模擬的資料：頁面要標
        self.clock = clock
        self._lock = threading.Lock()  # 目前這一格與寫檔
        self._read_lock = threading.Lock()  # 一次只讀一份，免得好幾個頁面同時佔 CPU
        self._minute: int | None = None
        self._samples: list[dict] = []
        self._pruned_on: str | None = None
        self._cache: dict[str, tuple[tuple[int, int], list[dict]]] = {}
        #: 寫入失敗的原因（磁碟滿、沒有權限）；頁面要顯示，不能看起來像正常在記
        self.error: str | None = None

    @staticmethod
    def merge(rows: list[dict], t: int) -> dict | None:
        """併成一筆；None＝沒有值得記的。"""
        raise NotImplementedError

    @staticmethod
    def valid(row: dict) -> bool:
        raise NotImplementedError

    def _slot(self) -> int:
        return int(self.clock() // self.step_s) * self.step_s

    # ------------------------------------------------------------ 記
    def _push(self, sample: dict | None) -> None:
        """每秒呼叫一次。None＝這一秒沒有讀值，只會讓上一格的紀錄寫出去。"""
        with self._lock:
            minute = self._slot()
            if self._minute is not None and minute != self._minute:
                self._write()
            self._minute = minute
            if sample is not None:
                self._samples.append(sample)

    def flush(self) -> None:
        """停止服務時把還沒滿一格的寫出去。"""
        with self._lock:
            self._write()

    def _write(self) -> None:
        rows, minute = self._samples, self._minute
        self._samples = []
        row = self.merge(rows, minute) if rows and minute is not None else None
        if row is None:
            return
        day = day_of(minute)
        path = self.dir / f"{day}.jsonl"
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            with path.open("a+b") as f:
                # 上次斷電只寫了一半（沒有換行）：先換行，不要黏在壞掉的那行後面
                if f.tell() > 0:
                    f.seek(-1, 2)
                    if f.read(1) != b"\n":
                        f.write(b"\n")
                f.write((json.dumps(row, separators=(",", ":")) + "\n").encode())
        except OSError as exc:
            if self.error is None:
                log.warning("%s寫不進去：%s", self.what, exc)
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
                    log.warning("%s：刪不掉過期的 %s：%s", self.what, name, exc)

    def _files(self) -> list[str]:
        try:
            return sorted(p.name for p in self.dir.iterdir() if _FILE.match(p.name))
        except OSError:
            return []

    # ------------------------------------------------------------ 看
    def _parse(self, line: str) -> dict | None:
        """讀不懂的行（例如斷電時只寫了一半）略過，檔案裡照樣留著。"""
        try:
            r = json.loads(line)
        except ValueError:
            return None
        return r if isinstance(r, dict) and num(r.get("t")) is not None and self.valid(r) else None

    def _bin(self, rows: list[dict], size: int) -> list[dict]:
        groups: dict[int, list[dict]] = {}
        for r in rows:
            groups.setdefault(int(r["t"] // size) * size, []).append(r)
        return [self.merge(groups[t], t) for t in sorted(groups)]

    def _read(self, name: str) -> tuple[tuple[int, int], list[dict]] | None:
        path = self.dir / name
        try:
            st = path.stat()
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            log.warning("%s：讀不到 %s：%s", self.what, name, exc)
            return None
        return (st.st_mtime_ns, st.st_size), [r for line in text.splitlines() if (r := self._parse(line)) is not None]

    def _fresh(self, name: str, cache: dict) -> bool:
        """檔案和快取時一樣（沒有新的紀錄）。"""
        try:
            st = (self.dir / name).stat()
        except OSError:
            return False
        return name in cache and cache[name][0] == (st.st_mtime_ns, st.st_size)

    def _day(self, name: str, size: int) -> list[dict]:
        """一天的紀錄。長範圍用併成 10 分鐘的版本，檔案沒變就不重讀。"""
        if size >= 600 and self._fresh(name, self._cache):
            return self._cache[name][1]
        got = self._read(name)
        if got is None:
            return []
        key, rows = got
        if size < 600:
            return rows
        rows = self._bin(rows, 600)
        self._cache[name] = (key, rows)
        time.sleep(0.002)  # 讓控制迴圈（同一個行程）有機會跑
        return rows

    def _window(self, name: str) -> tuple[int, float, float, list[dict]]:
        """範圍名稱 → (一格幾秒, 開始, 現在, 碰到的那幾天的紀錄＋還沒寫出去的這一格)。"""
        span, size = RANGES[name]
        now = self.clock()
        first, last = day_of(now - span), day_of(now)
        with self._read_lock:
            rows = [r for f in self._files() if first <= f[:10] <= last for r in self._day(f, size)]
        cur = self._current()
        return size, now - span, now, rows + ([cur] if cur else [])

    def _current(self) -> dict | None:
        with self._lock:
            return self.merge(self._samples, self._minute) if self._samples and self._minute is not None else None
