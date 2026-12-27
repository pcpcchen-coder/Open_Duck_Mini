"""「沒人在場」的總開關與前提檢查（ADR-0035 §10.2～§10.4）。判斷只在 duckd，設定頁只顯示。

三件事：
1. **會擋的前提**（傾角停車、行駛中欠壓停車、停止句、紙箱停車）看 `verifications.json` 的紀錄：要使用者在場做完、
   確認結果後才寫（寫入工具還沒做，所以現在一定不成立）。紀錄帶相關參數的**指紋**與測試版次，和現在的不同就失效。
   讀不到紀錄、算不出現在的指紋，都當成沒成立。
2. **5 趟計數**：照房間累計連續順利的趟數，和路線（地圖檔，含充電座位置）綁在一起；不順利就歸零。
3. **總開關**：預設關。打開時有一項會擋的沒成立就拒絕。重啟後先當關著，重查過才沿用；沒成立就關掉、記原因，不會自己再打開。

驗證層級：單元測試（合成紀錄），沒有任何一項在實機上驗過。
"""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Callable

from .errands import ErrandError, Store, _int

log = logging.getLogger("duckd.errand_gate")

VERIFICATIONS_FILE = "verifications.json"
SMOOTH_RUNS_NEEDED = 5
#: 重啟後等即時狀態（IMU 開機要幾秒）最多多久，過了還讀不到就關掉
BOOT_GRACE_S = 30.0
#: 每個房間留幾筆：算過的（按過或自動歸零的）與還沒回答的分開留，免得一種把另一種擠掉
KEEP_RUNS = 10

#: 會擋的前提 → 測試版次。**改了停車的程式邏輯，由改的人把版次加一**，舊紀錄就失效（§10.4）
BLOCKING = {"tilt_stop": 1, "under_voltage_stop": 1, "stop_phrase": 1, "box_stop": 1}
#: 沒成立只提醒、不擋的
ADVISORY = ("mac_notice", "route_and_undock")
#: duckd 自己把總開關關掉的停車原因（§10.3）：傾角停車、輪子轉不動
AUTO_OFF_REASONS = ("tilt", "tilt_unknown", "drive_mismatch")

OK, NOT_OK, UNREADABLE = "ok", "not_ok", "unreadable"


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


class FileDigest:
    """檔案內容的指紋；檔案沒變就不重讀。讀不到回 None。"""

    def __init__(self, path: Path):
        self.path, self._key, self._value = Path(path), None, None

    def __call__(self) -> str | None:
        try:
            st = self.path.stat()
            key = (st.st_mtime_ns, st.st_size)
            if key != self._key:
                self._value, self._key = hashlib.sha256(self.path.read_bytes()).hexdigest()[:16], key
        except OSError:
            self._key = self._value = None
        return self._value


class Gate:
    """`fingerprints`：每一項 → 回傳 {參數名: 值} 或 None（不知道）的函式。`live`：每一項 → 回 None（可以）或原因代碼的函式。
    `route`：目前路線的指紋（地圖檔），None＝不知道。都在背景執行緒呼叫，不在控制迴圈裡。"""

    def __init__(self, store: Store, directory: Path, fingerprints: dict[str, Callable[[], dict | None]],
                 live: dict[str, Callable[[], str | None]] | None = None, route: Callable[[], str | None] = lambda: None):
        self.store = store
        self.records_path = Path(directory) / VERIFICATIONS_FILE
        self.fingerprints, self.live, self.route = fingerprints, live or {}, route
        #: 重啟後重查過了沒；沒查過一律當關著
        self.checked = not store.doc["switch"]["enabled"]
        self._boot_at: float | None = None
        #: 已經在記憶體裡關掉、但還沒寫進檔案（磁碟寫不進去）：service 每圈再試
        self.off_unsaved = False

    # ------------------------------------------------------------ 前提
    def _records(self) -> dict | None:
        """紀錄檔；None＝檔案在但讀不到或壞了。沒有檔案＝還沒有任何紀錄。"""
        try:
            doc = json.loads(self.records_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            return None
        recs = doc.get("records") if isinstance(doc, dict) and doc.get("format") == 1 else None
        return recs if isinstance(recs, dict) else None

    def _blocking_item(self, name: str, records: dict | None) -> dict:
        def item(status, reason=None, at=None):
            return {"id": name, "status": status, "blocks": "switch", "reason": reason, "confirmed_at_ms": at}

        if records is None:
            return item(UNREADABLE, "records_unreadable")
        rec = records.get(name)
        if rec is None:
            return item(NOT_OK, "not_verified")
        if not isinstance(rec, dict) or not _int(rec.get("confirmed_at_ms")) or not isinstance(rec.get("fingerprint"), dict) \
                or rec.get("passed") is not True:
            return item(UNREADABLE, "record_invalid")
        at = rec["confirmed_at_ms"]
        if rec.get("test_version") != BLOCKING[name]:
            return item(NOT_OK, "test_version_changed", at)
        try:
            now_fp = self.fingerprints[name]() if name in self.fingerprints else None
        except Exception:  # noqa: BLE001 算不出指紋不能讓判斷變成通過
            log.exception("算不出 %s 的參數指紋", name)
            now_fp = None
        if not now_fp:
            return item(UNREADABLE, "parameters_unknown", at)
        if rec["fingerprint"] != {k: digest(v) for k, v in now_fp.items()}:
            return item(NOT_OK, "parameters_changed", at)
        if name in self.live:
            try:
                why = self.live[name]()
            except Exception:  # noqa: BLE001
                log.exception("讀不到 %s 的即時狀態", name)
                why = "live_state_unknown"
            if why is not None:
                return item(UNREADABLE, why, at)
        return item(OK, None, at)

    def prerequisites(self) -> list[dict]:
        records = self._records()
        out = [self._blocking_item(n, records) for n in BLOCKING]
        # duckd 還沒有辦法知道 Mac 通知能不能用（要協定 PR）；去程誤差與出座是每一趟出發前算的
        out += [{"id": "mac_notice", "status": UNREADABLE, "blocks": None, "reason": "not_reported", "confirmed_at_ms": None},
                {"id": "route_and_undock", "status": UNREADABLE, "blocks": None, "reason": "checked_each_trip", "confirmed_at_ms": None}]
        return out

    def rooms(self, places) -> list[dict]:
        """每個房間走順了幾趟；沒走完的房間，預約只提醒（`blocks: "room"`）。"""
        return [{"place": p, "smooth_runs": min(n := self.streak(p), SMOOTH_RUNS_NEEDED), "needed": SMOOTH_RUNS_NEEDED,
                 "status": OK if n >= SMOOTH_RUNS_NEEDED else NOT_OK, "blocks": "room", "last_run": self.last_run(p)} for p in places]

    # ------------------------------------------------------------ 5 趟
    def streak(self, place: str) -> int:
        """現在這條路線上，連續順利幾趟。路線不知道就是 0。"""
        route = self.route()
        if route is None:
            return 0
        n = 0
        for r in self.store.doc["runs"]:
            bad = not r["completed"] or r["verdict"] == "not_smooth"
            if r["place"] != place or not (r["route"] == route or (bad and r["route"] is None)):
                continue  # 不順利、又不知道是哪條路線：當成這一條（往嚴的方向）
            if bad:
                n = 0
            elif r["verdict"] == "smooth" and r["attended"]:
                n += 1
        return n

    def room_ready(self, place: str) -> bool:
        return self.streak(place) >= SMOOTH_RUNS_NEEDED

    def record_run(self, run_id: str, place: str, completed: bool, attended: bool, now_ms: int, route: str | None,
                   docked: bool | None = None, went: bool = True, speed_mps: float | None = None) -> None:
        """一趟結束。`completed=False`（失敗、被叫停、傾角或欠壓停車）直接歸零，之後不能改成順利。
        `route` 是**出發當下**的指紋；同一個 ID 只記一次。`docked`：開著回程時，這趟有沒有確認接上充電座；None＝沒有要回座。
        `went=False`：鴨子本來就在那裡，沒有走去程。這一趟不能按「順利」，不算進連續 5 趟（要從充電座走過去才算），也不歸零。
        `speed_mps`：去程的導航速度，**純紀錄**：改了速度不用重走 5 趟（整合線 2026-12-27）。導航沒回報就不記。"""
        if any(r["id"] == run_id for r in self.store.doc["runs"]):
            return
        run = {"id": run_id, "place": place, "completed": bool(completed), "attended": bool(attended), "verdict": None,
               "route": route, "ended_at_ms": now_ms, **({} if docked is None else {"docked": docked}), **({} if went else {"went": False}),
               **({} if speed_mps is None else {"speed_mps": speed_mps})}

        def change(d):
            runs = [*d["runs"], run]
            keep: set[str] = set()
            for decided in (True, False):
                same = [r for r in runs if r["place"] == place and (not r["completed"] or r["verdict"] is not None) == decided]
                keep |= {r["id"] for r in same[-KEEP_RUNS:]}
            d["runs"] = [r for r in runs if r["place"] != place or r["id"] in keep]

        self.store.commit(change)

    def set_verdict(self, run_id, smooth: bool) -> dict:
        """在場的人按「順利／不順利」。沒跑過的 ID 不收；重複按同一個答案不變。
        已經回答過的只能改那個房間最近一趟；沒跑完的不能按順利。"""
        runs = self.store.doc["runs"]
        run = next((r for r in runs if r["id"] == run_id), None)
        if run is None:
            raise ErrandError("run_unknown", "no such run")
        verdict = "smooth" if smooth else "not_smooth"
        if smooth and not run["completed"]:
            raise ErrandError("run_not_completed", "the run did not finish")
        if smooth and not run["attended"]:
            raise ErrandError("run_unattended", "nobody was watching this run")
        if smooth and run.get("went") is False:
            raise ErrandError("run_did_not_drive", "the duck was already there and did not drive")
        if run["verdict"] != verdict:
            last = [r for r in runs if r["place"] == run["place"]][-1]
            if run["verdict"] is not None and last["id"] != run_id:
                raise ErrandError("run_not_latest", "only the latest run of a room can be changed")
            self.store.commit(lambda d: next(r for r in d["runs"] if r["id"] == run_id).update(verdict=verdict))
        return {"place": run["place"], "smooth_runs": min(self.streak(run["place"]), SMOOTH_RUNS_NEEDED)}

    def last_run(self, place: str) -> dict | None:
        """那個房間最近一趟與它的回答（只有這一趟的回答還能改）。`can_smooth`＝`set_verdict` 收不收「順利」。"""
        r = next((r for r in reversed(self.store.doc["runs"]) if r["place"] == place), None)
        return r and {**{k: r[k] for k in ("id", "ended_at_ms", "completed", "attended", "verdict")},
                      "can_smooth": r["completed"] and r["attended"] and r.get("went") is not False}

    def last_docked(self) -> bool:
        """現在這條路線上，最近一次要回座的那一趟真的確認接上了。沒有紀錄、路線不知道都是 False。"""
        route = self.route()
        r = next((r for r in reversed(self.store.doc["runs"]) if "docked" in r and r["route"] == route), None)
        return route is not None and r is not None and r["docked"] is True

    def unanswered(self) -> list[dict]:
        return [{"id": r["id"], "place": r["place"], "ended_at_ms": r["ended_at_ms"]} for r in self.store.doc["runs"]
                if r["completed"] and r["attended"] and r["verdict"] is None and r.get("went") is not False]

    # ------------------------------------------------------------ 總開關
    @property
    def enabled(self) -> bool:
        """現在能不能算開著。重啟後還沒重查過就是 False。"""
        return self.checked and self.store.problem != "store_unreadable" and self.store.doc["switch"]["enabled"]

    def switch_view(self) -> dict:
        sw = self.store.doc["switch"]
        return {"enabled": self.enabled, "checking": sw["enabled"] and not self.checked,
                "changed_at_ms": sw["changed_at_ms"], "reason": sw.get("reason")}

    def _set(self, enabled: bool, reason: str | None, now_ms: int) -> None:
        def change(d):
            last = d["switch"]["changed_at_ms"]
            # Nous 用「和上次不同」判斷要不要通知，所以同一毫秒也要給不同的值
            d["switch"] = {"enabled": enabled, "changed_at_ms": now_ms if now_ms != last else last + 1, "reason": reason}

        self.store.commit(change)
        self.checked, self.off_unsaved = True, False

    def turn_on(self, now_ms: int) -> dict:
        items = self.prerequisites()
        failed = [i for i in items if i["blocks"] == "switch" and i["status"] != OK]
        if failed:
            raise ErrandError("prerequisites_not_met", "some prerequisites are not met", failed=failed)
        if not self.store.doc["switch"]["enabled"]:
            self._set(True, None, now_ms)
        self.checked = True
        return {**self.switch_view(), "warnings": [i for i in items if i["status"] != OK]}

    def turn_off(self, reason: str, now_ms: int) -> dict:
        """關掉永遠可以，不檢查。寫不進檔案時也先在記憶體裡關掉，再把錯誤丟出去。
        上次沒存好的，再關一次會重試寫檔，還是寫不進去就照樣丟錯誤。"""
        if self.store.doc["switch"]["enabled"]:
            try:
                self._set(False, reason, now_ms)
            except ErrandError:
                self.store.doc["switch"] = {"enabled": False, "changed_at_ms": now_ms, "reason": reason}
                self.checked = self.off_unsaved = True
                raise
            log.warning("沒人在場的總開關關掉：%s", reason)
        else:
            self.flush()
        return self.switch_view()

    def flush(self) -> None:
        if self.off_unsaved:
            self.store.commit(lambda d: None)
            self.off_unsaved = False

    def recheck(self, now_ms: int) -> dict | None:
        """重查會擋的項目；有一項沒成立就關掉。回第一個沒過的項目，None＝都成立。"""
        bad = next((i for i in self.prerequisites() if i["blocks"] == "switch" and i["status"] != OK), None)
        if bad is not None:
            self.checked = True  # 查過了：結果是關
            self.turn_off(f"prerequisite_{bad['id']}", now_ms)
        return bad

    def boot_step(self, now: float, now_ms: int) -> None:
        """重啟後的重查：都成立才沿用；即時狀態一時讀不到就等一下，等不到就關掉。"""
        if self.checked:
            return
        if self._boot_at is None:
            self._boot_at = now
        bad = [i for i in self.prerequisites() if i["blocks"] == "switch" and i["status"] != OK]
        if not bad:
            self.checked = True
            log.warning("重啟後重查過前提：沒人在場的總開關沿用「開」")
        elif any(i["reason"] in ("records_unreadable", "record_invalid") or i["status"] == NOT_OK for i in bad) \
                or now - self._boot_at >= BOOT_GRACE_S:
            self.recheck(now_ms)
