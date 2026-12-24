"""委託單（「去叫人起床」的預約，ADR-0035 §3）：本機存檔、檢查、狀態機。這個模組**不會讓鴨子動**。

- 單子只有 duckd 這一份。裡面只有單號、種類、地點 ID、時間、來源、狀態與結果代碼：**沒有姓名、稱呼、備註**。
- 狀態：active（有效）→ preparing（準備中）→ running（執行中）→ ended（結束，`result` 說怎麼結束的）。
- 每張只用一次：進 running 的那一刻 `used=True` 一起寫進檔案，**寫成功才准出發**（`start_running`）。
  程式重開時還在 preparing／running 的單子一律結束，不重跑。
- 每次變更都先寫檔、寫成功才算數；寫不進去就維持原本的內容，回 `store_write_failed`。

時間一律是 epoch 毫秒，由呼叫的人給（測試用假時鐘）。驗證層級：單元測試，沒有上 Pi。
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import secrets
from datetime import datetime
from pathlib import Path

log = logging.getLogger("duckd.errands")

KIND_WAKE = "wake"
SOURCES = ("settings_page", "voice")

#: 技術上的上限（ADR-0035 §3.3；數字是 C 線定的，沒有量測依據）
MAX_PENDING = 50
MAX_AHEAD_MS = 30 * 24 * 3600 * 1000
#: 時間窗：預定時間起這麼久之內才出發，過了算錯過、不補跑（§3.5）
WINDOW_MS = 10 * 60 * 1000
#: 結束的單子留多少（§15）：最近 50 筆，而且不超過 7 天
KEEP_ENDED = 50
KEEP_ENDED_MS = 7 * 24 * 3600 * 1000

ACTIVE, PREPARING, RUNNING, ENDED = "active", "preparing", "running", "ended"
STATES = (ACTIVE, PREPARING, RUNNING, ENDED)
#: 結束的方式。reminded＝時間到了只提醒、沒有出發（總開關關著，或那個房間還沒走順）
RESULTS = ("completed", "failed", "missed", "voided", "cancelled", "reminded")
#: 因為這些停下就直接作廢（§3.5）：扶正之後也不會自己再走，要使用者重新設
VOID_REASONS = ("tilt", "tilt_unknown")

ID_RE = re.compile(r"^e_[0-9a-f]{12}$")
PLACE_RE = re.compile(r"^[a-z0-9_]{1,48}$")
STATE_FILE = "state.json"
FORMAT = 1


class ErrandError(Exception):
    """拒絕的原因；`code` 對應 duck-link 的 cause（B 線協定筆記），`extra` 是附帶資料（例如已存在的單號）。"""

    def __init__(self, code: str, detail: str = "", **extra):
        super().__init__(detail or code)
        self.code, self.detail, self.extra = code, detail or code, extra


class StoreError(ErrandError):
    pass


def write_atomic(path: Path, doc: dict) -> None:
    """先寫暫存檔、fsync、再換名，最後 fsync 資料夾：斷電時不是舊的就是新的，不會是一半。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    dfd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _valid_errand(e) -> bool:
    return (isinstance(e, dict) and isinstance(e.get("id"), str) and bool(ID_RE.match(e["id"]))
            and e.get("kind") == KIND_WAKE and isinstance(e.get("place"), str) and bool(PLACE_RE.match(e["place"]))
            and _int(e.get("due_at_ms")) and _int(e.get("created_at_ms")) and e.get("source") in SOURCES
            and e.get("state") in STATES and isinstance(e.get("used"), bool)
            and (e["state"] != ENDED or (e.get("result") in RESULTS and _int(e.get("ended_at_ms")))))


class Store:
    """一個 JSON 檔：單子、總開關、走過的趟數。三樣放一起，換掉時一次換完。

    `problem`：None＝正常；`store_unreadable`＝檔案在但讀不到（權限、磁碟），這時不寫、不出發，免得蓋掉；
    `store_reset`＝內容壞了，原檔改名成 `state.json.bad`，從空的開始（沒有單子、總開關關著）。
    """

    def __init__(self, directory: Path, writer=write_atomic):
        self.path = Path(directory) / STATE_FILE
        self.writer = writer
        self.problem: str | None = None
        self.doc = self._load()

    @staticmethod
    def empty() -> dict:
        return {"format": FORMAT, "errands": [], "switch": {"enabled": False, "changed_at_ms": 0, "reason": None}, "runs": []}

    def _load(self) -> dict:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return self.empty()
        except (OSError, UnicodeDecodeError) as exc:
            if isinstance(exc, OSError):
                log.error("委託單檔案讀不到（%s）：不收新單、不出發", type(exc).__name__)
                self.problem = "store_unreadable"
                return self.empty()
            raw = ""
        try:
            return self._check(json.loads(raw))
        except (ValueError, KeyError, TypeError) as exc:
            bad = self.path.with_name(self.path.name + ".bad")
            log.error("委託單檔案內容壞了（%s）：改名留著，從空的開始，總開關關著", type(exc).__name__)
            try:
                os.replace(self.path, bad)
                self.problem = "store_reset"
            except OSError:
                self.problem = "store_unreadable"
            return self.empty()

    @staticmethod
    def _check(doc) -> dict:
        if not isinstance(doc, dict) or doc.get("format") != FORMAT:
            raise ValueError("format")
        sw = doc["switch"]
        if not isinstance(sw, dict) or not isinstance(sw.get("enabled"), bool) or not _int(sw.get("changed_at_ms")):
            raise ValueError("switch")
        if not isinstance(doc["errands"], list) or not all(_valid_errand(e) for e in doc["errands"]):
            raise ValueError("errands")
        if len({e["id"] for e in doc["errands"]}) != len(doc["errands"]):
            raise ValueError("duplicate id")
        if not isinstance(doc["runs"], list) or not all(_valid_run(r) for r in doc["runs"]):
            raise ValueError("runs")
        return doc

    def require_readable(self) -> None:
        """檔案讀不到時手上是空的，不代表沒有單子：不能拿它回答，也不能寫。"""
        if self.problem == "store_unreadable":
            raise StoreError("store_unreadable", "the errand file cannot be read")

    def commit(self, change):
        """`change(doc)` 改一份副本；寫檔成功才換上。回傳 change 的回傳值。"""
        self.require_readable()
        doc = copy.deepcopy(self.doc)
        out = change(doc)
        try:
            self.writer(self.path, doc)
        except OSError as exc:
            log.error("委託單寫不進檔案：%s", type(exc).__name__)
            raise StoreError("store_write_failed", "the errand file cannot be written") from exc
        self.doc = doc
        return out


def _valid_run(r) -> bool:
    return (isinstance(r, dict) and isinstance(r.get("id"), str) and isinstance(r.get("place"), str)
            and _int(r.get("ended_at_ms")) and isinstance(r.get("completed"), bool) and isinstance(r.get("attended"), bool)
            and r.get("verdict") in (None, "smooth", "not_smooth") and isinstance(r.get("route"), (str, type(None))))


def local_due_ms(date: str, hhmm: str) -> int:
    """設定頁送的「日期＋時分」（鴨子的本地時間）→ epoch 毫秒。格式不對丟 ErrandError('invalid_time')。"""
    if not (isinstance(date, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date)
            and isinstance(hhmm, str) and re.fullmatch(r"\d{2}:\d{2}", hhmm)):
        raise ErrandError("invalid_time", "date must be YYYY-MM-DD and time HH:MM")
    try:
        return int(datetime.strptime(f"{date} {hhmm}", "%Y-%m-%d %H:%M").timestamp() * 1000)
    except (ValueError, OverflowError, OSError) as exc:
        raise ErrandError("invalid_time", "no such date or time") from exc


class Book:
    """單子的操作。只管資料對不對，不管能不能出發（`errand_service.py`）。"""

    def __init__(self, store: Store, new_id=lambda: "e_" + secrets.token_hex(6)):
        self.store, self.new_id = store, new_id

    # ------------------------------------------------------------ 讀
    def all(self) -> list[dict]:
        return [dict(e) for e in sorted(self.store.doc["errands"], key=lambda e: (e["due_at_ms"], e["created_at_ms"], e["id"]))]

    def unfinished(self) -> list[dict]:
        """還沒結束的，包含執行中（上限與重複看這些，和 duck-link 的說法一致）。"""
        return [e for e in self.all() if e["state"] != ENDED]

    def pending(self) -> list[dict]:
        """還沒執行的。"""
        return [e for e in self.all() if e["state"] in (ACTIVE, PREPARING)]

    def current(self) -> dict | None:
        return next((e for e in self.all() if e["state"] in (PREPARING, RUNNING)), None)

    def get(self, eid) -> dict:
        for e in self.store.doc["errands"]:
            if e["id"] == eid:
                return dict(e)
        raise ErrandError("errand_unknown", "no such errand")

    # ------------------------------------------------------------ 建立、修改、取消
    def _check_new(self, place, due, now_ms: int, places, skip: str | None = None) -> None:
        if not _int(due):
            raise ErrandError("invalid_time", "due_at_ms must be an integer")
        if not isinstance(place, str) or place not in places:
            raise ErrandError("unknown_place", "not a place on the map")
        if due <= now_ms:
            raise ErrandError("errand_past", "the time has already passed")
        if due - now_ms > MAX_AHEAD_MS:
            raise ErrandError("errand_too_far", "more than 30 days ahead")
        others = [e for e in self.unfinished() if e["id"] != skip]
        for e in others:
            if e["place"] == place and e["due_at_ms"] // 60000 == due // 60000:
                raise ErrandError("errand_duplicate", "same place and minute already booked", errand_id=e["id"])
        if len(others) >= MAX_PENDING:
            raise ErrandError("errand_full", f"at most {MAX_PENDING} unfinished errands")

    def _new(self, place: str, due: int, source: str, now_ms: int) -> dict:
        if source not in SOURCES:
            raise ValueError(source)
        e = {"id": self.new_id(), "kind": KIND_WAKE, "place": place, "due_at_ms": due, "source": source,
             "state": ACTIVE, "used": False, "created_at_ms": now_ms}
        if source == "settings_page":
            e["notice_accepted"] = False  # Mac 接受通知了沒：只給頁面看，不影響出發（§3.3）
        return e

    def create(self, place, due_at_ms, source: str, now_ms: int, places) -> dict:
        self._check_new(place, due_at_ms, now_ms, places)
        e = self._new(place, due_at_ms, source, now_ms)
        self.store.commit(lambda d: d["errands"].append(e))
        return dict(e)

    def start_now(self, place, now_ms: int, places) -> dict:
        """「現在去叫」（有人在場）：直接是準備中，不排程。"""
        self._check_new(place, now_ms, now_ms - 1, places)
        e = {**self._new(place, now_ms, "voice", now_ms), "state": PREPARING, "attended": True}
        self.store.commit(lambda d: d["errands"].append(e))
        return dict(e)

    def replace(self, eid, place, due_at_ms, now_ms: int, places) -> dict:
        """修改＝作廢舊單、建立新單（新的單號），一次寫完：不會兩張都在，也不會兩張都不見。"""
        old = self.get(eid)
        if old["state"] != ACTIVE:
            raise ErrandError("errand_closed", "only a waiting errand can be changed")
        self._check_new(place, due_at_ms, now_ms, places, skip=eid)
        e = self._new(place, due_at_ms, "settings_page", now_ms)

        def change(d):
            _end(_find(d, eid), "voided", "replaced", now_ms)
            d["errands"].append(e)

        self.store.commit(change)
        return dict(e)

    def near(self, e: dict) -> list[str]:
        """時間差不到一個時間窗的其他待執行單子：後面那張可能會錯過（只提醒，不擋）。"""
        return [o["id"] for o in self.pending() if o["id"] != e["id"] and abs(o["due_at_ms"] - e["due_at_ms"]) < WINDOW_MS]

    def set_notice_accepted(self, eid) -> dict:
        e = self.get(eid)
        if e["state"] == ENDED:
            raise ErrandError("errand_closed", "the errand has ended")
        if e.get("notice_accepted") is False:
            self.store.commit(lambda d: _find(d, eid).update(notice_accepted=True))
        return self.get(eid)

    # ------------------------------------------------------------ 狀態
    def end(self, eid: str, result: str, reason: str | None, now_ms: int, outcome: dict | None = None) -> dict:
        """`outcome`：走到哪、叫了幾次、有沒有回座（errand_launch.py；只有代碼與 ID）。"""
        def change(d):
            e = _find(d, eid)
            _end(e, result, reason, now_ms)
            if outcome:
                e["outcome"] = outcome

        if self.get(eid)["state"] != ENDED:
            self.store.commit(change)
        return self.get(eid)

    def start_preparing(self, eid: str) -> dict:
        if self.get(eid)["state"] != ACTIVE:
            raise ErrandError("errand_closed", "not waiting")
        self.store.commit(lambda d: _find(d, eid).update(state=PREPARING))
        return self.get(eid)

    def start_running(self, eid: str) -> dict:
        """先把「用過了」寫進檔案。**這個方法回來之後才可以出發**；丟例外就不能出發。"""
        e = self.get(eid)
        if e["state"] != PREPARING or e["used"]:
            raise ErrandError("errand_closed", "not preparing or already used")
        self.store.commit(lambda d: _find(d, eid).update(state=RUNNING, used=True))
        return self.get(eid)

    def close_interrupted(self, now_ms: int) -> list[dict]:
        """程式重開：上次停在準備中或執行中的單子結束掉，不重跑。"""
        ids = [e["id"] for e in self.all() if e["state"] in (PREPARING, RUNNING)]
        if ids:
            self.store.commit(lambda d: [_end(_find(d, i), "failed", "duckd_restarted", now_ms) for i in ids])
        return [self.get(i) for i in ids]

    def purge(self, now_ms: int) -> int:
        ended = sorted((e for e in self.store.doc["errands"] if e["state"] == ENDED), key=lambda e: -e["ended_at_ms"])
        drop = {e["id"] for i, e in enumerate(ended) if i >= KEEP_ENDED or now_ms - e["ended_at_ms"] > KEEP_ENDED_MS}
        if drop:
            self.store.commit(lambda d: d.update(errands=[e for e in d["errands"] if e["id"] not in drop]))
        return len(drop)


def _find(doc: dict, eid: str) -> dict:
    return next(e for e in doc["errands"] if e["id"] == eid)


def _end(e: dict, result: str, reason: str | None, now_ms: int) -> None:
    if result not in RESULTS:
        raise ValueError(result)
    e.update(state=ENDED, result=result, reason=reason, ended_at_ms=now_ms)
