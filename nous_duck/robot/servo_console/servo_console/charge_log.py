"""有沒有在充電、充了多少（控制台「電力」分頁）：每分鐘一筆充電座插座的功率，存在 Pi 本機。

資料來源是 duckd `status` 的 `state.battery`（ADR-0033）：Nous 讀那顆智慧插座，約每 10 秒把功率送給鴨子。
這裡只讀 duckd，不連中控、不碰插座。一併記下當時的電池電壓（voltage_log 用的同一個讀值），才看得出充電前後差多少。

「充了多少」有兩個數字，不換算百分比：
- **插座送出的電（Wh，推算）**：量到的功率（十幾到幾十秒一筆）乘上時間，不是電表讀數，頁面標「推算」。只算在供電（`drawing`）的時候。是牆上那一端，包含變壓器與充電板的損耗，
  **不等於充進電池的電**。
- **電池電壓（量到的）**：開始與結束（或現在）各一個。充電中的電壓會比拔掉後高一點。

誠實規則：
- 讀不到插座（Nous 斷線、讀值過期）就不記，那段時間不算進 Wh，並回報少了幾秒（`gap_s`）。讀不到不等於沒在充。
- 開始或結束那一刻沒有讀值，`start_seen`／`end_seen` 是 false：真正的開始或結束時間不知道。
- 頭放鬆時每 3 分鐘才有一筆電壓；附近 `NEAR_S` 內沒有電壓就是 null，不借更遠的數字。
- **只給人看，任何安全判斷都不讀這裡**。

驗證層級：單元測試（假的插座報告）。門檻（幾 W 算在供電）由 Nous 決定，暫定。
"""
from __future__ import annotations

import json
import math
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from .minute_log import KEEP_DAYS, MinuteLog, merge_charging, num
from .voltage_log import charging_from_duckd

#: duckd 這麼久沒收到 Nous 的報告就當不知道（和 duckd dock_plug.REPORT_EXPIRE_S 相同）
REPORT_EXPIRE_S = 30.0
#: 兩次取樣最多算這麼久。取樣約每秒一次，中間卡住時不把整段空白都當成在供電
MAX_STEP_S = 5.0
#: 停了不超過這麼久又開始供電，算同一次充電（暫定）
JOIN_S = 600
#: 開始／結束前後這麼久以內的電壓才拿來比（暫定）
NEAR_S = 600
MAX_SESSIONS = 100


def _battery(status: dict | None) -> dict:
    state = (status or {}).get("state")
    b = state.get("battery") if isinstance(state, dict) else None
    return b if isinstance(b, dict) else {}


def plug_from_duckd(status: dict | None) -> dict | None:
    """現在能用的插座讀值 {w, on}；沒收到、過期、讀不懂都是 None。`on`＝在供電給充電座。"""
    b = _battery(status)
    r = b.get("dock_power")
    if not isinstance(r, dict) or r.get("state") in (None, "unknown"):
        return None
    got, age, valid = num(r.get("received_age_s")), num(b.get("charging_age_s")), num(r.get("valid_s"))
    if got is None or got > REPORT_EXPIRE_S or age is None or valid is None or age > valid:
        return None
    w = 0.0 if r["state"] == "plug_off" else num(r.get("watts"))
    return None if w is None or w < 0 else {"w": w, "on": r["state"] == "drawing"}


def charge_now(status: dict | None) -> dict:
    """頁面上「現在」那一塊：duckd 的判斷原樣給，加上插座讀值能不能用。"""
    b = _battery(status)
    r = b.get("dock_power") if isinstance(b.get("dock_power"), dict) else {}
    usable = plug_from_duckd(status) is not None
    return {"duckd": status is not None, "charging": charging_from_duckd(status), "why": b.get("charging_why"),
            "usable": usable, "plug": r.get("state"), "watts": num(r.get("watts")) if usable else None,
            "age_s": num(b.get("charging_age_s"))}


def _segments(rows: list[dict]) -> list[dict]:
    """一天的紀錄 → 「在供電」與「沒在供電」交替的幾段。一天通常只有幾段，90 天也不會大。"""
    out: list[dict] = []
    for r in sorted(rows, key=lambda r: r["t"]):
        on = r["on"] > 0
        if not out or out[-1]["on"] != on or r["t"] - out[-1]["b"] > JOIN_S:
            out.append({"on": on, "a": r["t"], "b": r["t"], "wh": 0.0, "hi": 0.0, "seen": 0.0, "first": None, "last": None})
        g = out[-1]
        g["b"] = r["t"] + 60
        g["wh"] += r["wh"]
        g["hi"] = max(g["hi"], r["hi"])
        g["seen"] += r["s"]
        if num(r.get("v")) is not None:
            g["last"] = (r["t"], r["v"])
            g["first"] = g["first"] or g["last"]
    return out


def _near(t: float, *candidates: tuple[float, float] | None) -> float | None:
    return next((c[1] for c in candidates if c is not None and abs(c[0] - t) <= NEAR_S), None)


def _sessions(segments: list[dict], now: float) -> list[dict]:
    """把相隔不久的供電段接成一次充電，舊的在前。"""
    groups: list[tuple[int, int]] = []  # segments 的索引（頭、尾），兩端都是在供電的段
    for i, g in enumerate(segments):
        if not g["on"]:
            continue
        if groups and g["a"] - segments[groups[-1][1]]["b"] <= JOIN_S:
            groups[-1] = (groups[-1][0], i)
        else:
            groups.append((i, i))
    out = []
    for i, j in groups:
        part = segments[i:j + 1]
        a, b = part[0]["a"], min(part[-1]["b"], now)
        before = segments[i - 1] if i and a - segments[i - 1]["b"] <= JOIN_S else None
        after = segments[j + 1] if j + 1 < len(segments) and segments[j + 1]["a"] - b <= JOIN_S else None
        v0 = _near(a, before and before["last"], part[0]["first"])
        v1 = _near(b, next((g["last"] for g in reversed(part) if g["on"] and g["last"]), None), after and after["first"])
        gap = max(0.0, b - a - sum(g["seen"] for g in part))
        out.append({"start": a, "end": b, "wh": round(sum(g["wh"] for g in part), 2), "max_w": max(g["hi"] for g in part),
                    "v_start": v0, "v_end": v1, "ongoing": after is None and now - b <= 120,
                    "start_seen": before is not None, "end_seen": after is not None, "gap_s": round(gap)})
    return out


class ChargeLog(MinuteLog):
    what = "充電紀錄"

    def __init__(self, directory: Path | str, clock: Callable[[], float] = time.time, mock: bool = False,
                 mono: Callable[[], float] = time.monotonic):
        super().__init__(directory, clock, mock)
        self.mono = mono  # 算經過多久用單調時鐘：Pi 對時會讓系統時鐘跳
        self._last: float | None = None
        self._seg_cache: dict[str, tuple[tuple[int, int], list[dict]]] = {}

    @staticmethod
    def merge(rows: list[dict], t: int) -> dict:
        s = sum(r["s"] for r in rows)
        volts = [r["v"] for r in rows if num(r.get("v")) is not None]
        return {"t": t, "w": round(sum(r["w"] * r["s"] for r in rows) / s, 2), "hi": max(r["hi"] for r in rows), "s": round(s, 1),
                "on": round(sum(r["on"] for r in rows), 1), "wh": round(sum(r["wh"] for r in rows), 5),
                "v": round(sum(volts) / len(volts), 3) if volts else None, "chg": merge_charging(rows)}

    @staticmethod
    def valid(r: dict) -> bool:
        return all((v := num(r.get(k))) is not None and v >= 0 for k in ("w", "hi", "s", "on", "wh")) and r["s"] > 0

    def add(self, status: dict | None, volts: float | None = None) -> None:
        """約每秒呼叫一次。`status` 是 duckd 的狀態，`volts` 是現在的電池電壓（沒有就 None）。"""
        now, last = self.mono(), self._last
        self._last = now
        p = plug_from_duckd(status)
        dt = 0.0 if last is None else min(max(0.0, now - last), MAX_STEP_S)
        self._push(None if p is None or dt == 0 else {
            "w": p["w"], "hi": round(p["w"], 1), "s": dt, "on": dt if p["on"] else 0.0, "wh": p["w"] * dt / 3600 if p["on"] else 0.0,
            "v": num(volts), "chg": charging_from_duckd(status)})

    def _day_segments(self, name: str) -> list[dict]:
        if self._fresh(name, self._seg_cache):
            return self._seg_cache[name][1]
        got = self._read(name)
        if got is None:
            return []
        self._seg_cache[name] = (got[0], _segments(got[1]))
        time.sleep(0.002)  # 讓控制迴圈（同一個行程）有機會跑
        return self._seg_cache[name][1]

    def view(self, name: str) -> dict:
        """頁面要的一段：功率（分格）、每一次充電、每天的 Wh。"""
        size, start, now, rows = self._window(name)
        today = datetime.fromtimestamp(now).date()
        # 往前多讀一天：範圍開始時正在充的那一次才有真正的開始時間
        first = (datetime.fromtimestamp(start).date() - timedelta(days=1)).isoformat()
        with self._read_lock:
            names = self._files()
            for gone in set(self._seg_cache) - set(names):  # 過期刪掉的檔案
                del self._seg_cache[gone]
            files = [f for f in names if first <= f[:10] <= today.isoformat()]
            segments = [g for f in files for g in self._day_segments(f)]
        cur = self._current()
        if cur:
            segments = segments + _segments([cur])
        days: dict[str, float] = {}
        for g in segments:
            k = datetime.fromtimestamp(g["a"]).date().isoformat()
            if g["b"] > start:
                days[k] = days.get(k, 0.0) + g["wh"]
        sessions = [s for s in _sessions(segments, now) if s["end"] > start]
        return {"range": name, "from": round(start), "to": round(now), "bin_s": size, "keep_days": KEEP_DAYS, "error": self.error,
                "mock": self.mock, "rows": self._bin([r for r in rows if start <= r["t"] <= now], size),
                "sessions": sessions[::-1][:MAX_SESSIONS], "days": [{"day": d, "wh": round(w, 2)} for d, w in sorted(days.items())]}


def write_mock_charges(directory: Path, days: int = 30, now: float | None = None) -> None:
    """**模擬的充電紀錄（mock）**，給電腦上預覽用：時段和 `voltage_log.write_mock_history` 一樣，每晚 21 點充到 1 點。不是量到的資料。"""
    end = int((time.time() if now is None else now) // 60) * 60
    for back in range(days, -1, -1):
        day = datetime.fromtimestamp(end).date() - timedelta(days=back)
        midnight = int(datetime(day.year, day.month, day.day).timestamp())
        lines = []
        for m in range(0, 1440):
            t, h = midnight + m * 60, m / 60
            if t >= end:
                break
            on = h >= 21 or h < 1
            since = (h - 21) % 24
            w = round(12.5 - 1.5 * since + 0.3 * math.sin(m + back), 2) if on else 0.0
            v = None if 1 <= h < 7 or 13 <= h < 14 else round(7.35 + 0.95 * min(1.0, since / 3) if on else 8.25 - 0.9 * (h - 7) / 14, 3)
            lines.append(json.dumps({"t": t, "w": w, "hi": w, "s": 60.0, "on": 60.0 if on else 0.0, "wh": round(w / 60, 5), "v": v, "chg": on},
                                    separators=(",", ":")))
        if lines:
            (directory / f"{day.isoformat()}.jsonl").write_text("\n".join(lines) + "\n")
