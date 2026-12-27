"""委託單的排程與本機介面（ADR-0035 §3.3.1、§3.3.2、§3.5）。

**現在還不會讓鴨子出發**：出發流程（`errand_launch.py`）與叫人的程式（`errand_call.py`）預設都不建立，正式音檔也還沒有；
會擋的前提也沒有任何實機紀錄，總開關打不開。時間到了只會把單子記成「只提醒」。

執行緒：自己一條，不在控制迴圈裡，因為寫檔要 fsync，SD 卡慢的時候會卡住控制迴圈。
鎖的順序固定是 `self.lock` → `core.lock`；**拿著 core.lock 時不要呼叫這裡**。

時間到了怎麼判斷（每一圈重算，不排計時器）：
1. Pi 沒對時：什麼都不判斷。
2. 超過時間窗：記成錯過，不補跑。
3. 總開關關著、或那個房間還沒走順 5 趟：只提醒。
4. Nous 沒連上、前一張還在跑、重啟後還在重查：在時間窗內等。
5. 重查會擋的前提；沒成立就關掉總開關、只提醒。
6. 進「準備中」；準備好了再查一次 2～5，把「用過了」寫進檔案，寫成功才出發。

驗證層級：單元測試（假時鐘、假 launcher、暫存資料夾），沒有上 Pi。
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Callable, Protocol

from . import awake
from .errand_gate import AUTO_OFF_REASONS, FileDigest, Gate
from .errand_launch import HERE, Caller, ErrandLauncher, LaunchConfig
from .errand_link import ErrandLink, errand_wire, list_wire, unattended_wire
from .errands import (ACTIVE, ENDED, MAX_AHEAD_MS, MAX_PENDING, PREPARING, RUNNING, VOID_REASONS, WINDOW_MS, Book,
                      ErrandError, Store, local_due_ms)

log = logging.getLogger("duckd.errand_service")

STEP_S = 0.5
SYNC_CHECK_EVERY_S = 30.0
PURGE_EVERY_S = 3600.0


class Launcher(Protocol):
    """出發的那一段（`errand_launch.ErrandLauncher`）：抬頭、身體檢查、路線檢查、開導航、叫人、回程。一次最多一張。"""
    #: 有沒有可能出發（只給頁面看）；有沒有打開回程
    available: bool
    returns_home: bool

    def can_begin(self, errand: dict) -> str | None:
        """None＝可以開始準備；`busy`＝等一下再問；其他代碼＝這張不出發。不能有動作。"""

    def begin(self, errand: dict) -> None:
        """開始準備（抬頭、檢查），**還不能讓輪子動**。"""

    def depart(self, errand: dict) -> None:
        """「用過了」已經寫進檔案，可以出發。"""

    def stop(self, errand_id: str, cause: str) -> None:
        """停在原地（準備中就放棄準備）。可以重複呼叫。"""

    def poll(self, errand_id: str) -> dict:
        """{"phase": "preparing"|"ready"|"running"|"ended", "ok": bool, "reason": str, "cause": str, "outcome": dict}"""

    def close(self) -> None:
        """duckd 要結束：確認子行程都收掉了。會等，不能拿著 core.lock 呼叫。"""


class CoreProbes:
    """從 duckd 核心讀狀態。每次只短暫拿 core.lock。"""

    def __init__(self, core):
        self.core = core

    def clock_synced(self) -> bool | None:
        return awake.clock_synced()

    def nous_connected(self) -> bool:
        with self.core.lock:
            return bool(self.core.connected and self.core.arbiter.lease_ok)

    def present(self) -> bool:
        """有沒有人在鴨子旁邊、用本機喚醒詞開始對話（和 `go_to` 同一個檢查）。"""
        with self.core.lock:
            return self.core.missions._presence_code(time.monotonic()) is None

    def places(self) -> list[str]:
        p = self.core.places
        with self.core.lock:
            if not p.enabled:
                raise ErrandError("places_off", "duckd started without --nav-places")
            key = p._key()
            if key is None:
                raise ErrandError("map_unreadable", "the map file is missing or invalid")
            if p.cache is None or p.cache[0] != key:
                p.load(key)
                raise ErrandError("places_loading", "the place list is being read, try again")
            return [x["id"] for x in p.cache[1]["places"]]

    # ---- 會擋的前提：現在的參數與即時狀態
    def tilt_parameters(self) -> dict | None:
        from . import imu_mount, tracks  # noqa: PLC0415

        t = self.core.tracks
        if t is None:
            return None
        return {"stop_deg": t.tilt_stop_deg, "clear_margin_deg": tracks.TILT_CLEAR_MARGIN_DEG, "confirm_s": tracks.TILT_CONFIRM_S,
                "hold_s": tracks.TILT_HOLD_S, "clear_s": tracks.TILT_CLEAR_S, "lost_s": tracks.TILT_LOST_S,
                "mount": list(imu_mount.BODY_FROM_CHIP), "drive": repr(t.cfg)}

    def tilt_live(self) -> str | None:
        with self.core.lock:
            t = self.core.tracks
            return "tilt_unknown" if t is None or t.tilt_source is None or t.tilt_source() is None else None

    def under_voltage_parameters(self) -> dict | None:
        from .pi_power import UNDER_VOLTAGE  # noqa: PLC0415

        t = self.core.tracks
        return None if t is None else {"flag": UNDER_VOLTAGE, "limits": repr(t.core.limits), "drive": repr(t.cfg)}

    def under_voltage_live(self) -> str | None:
        return "pi_power_unknown" if self.core.read_throttled() is None else None


class ErrandService:
    def __init__(self, book: Book, gate: Gate, probes, launcher: Launcher | None = None,
                 wall_ms: Callable[[], int] = lambda: int(time.time() * 1000), clock: Callable[[], float] = time.monotonic):
        self.book, self.gate, self.probes, self.launcher = book, gate, probes, launcher
        self.wall_ms, self.clock = wall_ms, clock
        self.lock = threading.RLock()
        self._waiting: dict[str, str] = {}  # 單號 → 時間窗內在等什麼
        self._stopping: dict[str, tuple[str, str]] = {}  # 執行中要求停下的單子 → (結果, 原因)
        #: 要結束、但寫檔失敗的單子 → (結果, 原因, outcome, 這一趟的紀錄或 None)：每圈再試，期間不會出發
        self._abort: dict[str, tuple] = {}
        self._routes: dict[str, str | None] = {}  # 出發當下的路線指紋
        self._synced: bool | None = None
        self._synced_at = self._purged_at = float("-inf")
        self._started = False
        self.link: ErrandLink | None = None  # duck-link 那一端（ErrandLink 建立時自己接上）
        self._stop, self._wake = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------ 執行緒
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="duckd-errands", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        next_step = time.monotonic() + STEP_S
        while True:
            self._wake.wait(max(0.0, next_step - time.monotonic()))
            self._wake.clear()
            if self._stop.is_set():
                return
            try:
                if self.link is not None:
                    self.link.drain()
                if time.monotonic() < next_step:
                    continue  # 被指令叫醒的，還沒到下一圈
                next_step = time.monotonic() + STEP_S
                self.step()
            except ErrandError as exc:  # 檔案寫不進去：內容沒變，下一圈再試
                log.error("委託單這一圈沒做完：%s", exc.code)
            except Exception:  # noqa: BLE001 排程出錯不能帶倒 duckd；沒寫檔就不會出發
                log.exception("委託單排程出錯")

    def wake(self) -> None:
        """有 duck-link 指令在排隊：不用等下一圈。"""
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        with self.lock:
            cur = self.book.current()
            if cur is not None and self.launcher is not None:
                self.launcher.stop(cur["id"], "duckd_stopping")
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        if self.launcher is not None:
            self.launcher.close()

    # ------------------------------------------------------------ 每圈
    def _clock_ok(self, now: float) -> bool:
        if now - self._synced_at >= SYNC_CHECK_EVERY_S:
            self._synced, self._synced_at = self.probes.clock_synced(), now
        return self._synced is True

    def _changed(self) -> None:
        if self.link is not None:
            self.link.changed()

    def step(self) -> None:
        with self.lock:
            if self._stop.is_set():
                return  # duckd 要結束了，不再出發
            try:
                self._step()
            finally:  # 這一圈做到一半出錯，已經改變的還是要告訴 Nous
                self._changed()

    def _step(self) -> None:
        now, now_ms = self.clock(), self.wall_ms()
        self._recover_once(now_ms)
        try:  # 上次沒寫成功的先補；還是寫不進去也要往下走，執行中的單子不能沒人看
            for eid, (result, reason, outcome, run) in list(self._abort.items()):
                self._write_end(eid, result, reason, now_ms, outcome, run)
                del self._abort[eid]
            self.gate.flush()
        except ErrandError as exc:
            log.error("委託單補寫檔案失敗：%s", exc.code)
        self.gate.boot_step(now, now_ms)
        self._follow_current(now_ms)
        if not self._clock_ok(now):
            return  # 不知道幾點：不出發，也不判斷錯過
        for e in self.book.all():
            if e["state"] == ACTIVE and e["due_at_ms"] <= now_ms and e["id"] not in self._abort:
                self._due(e, now_ms)
        if now - self._purged_at >= PURGE_EVERY_S:
            self.book.purge(now_ms)
            self._purged_at = now

    def _recover_once(self, now_ms: int) -> None:
        if not self._started:
            self._recover(now_ms)
            self._started = True

    def _recover(self, now_ms: int) -> None:
        for e in self.book.all():  # 先記再結束：寫到一半失敗，下一圈會整個重做
            if e["state"] == RUNNING and e["used"]:  # 已經出發過：這一趟不算順利
                self.gate.record_run(e["id"], e["place"], False, bool(e.get("attended")), now_ms, self.gate.route())
        for e in self.book.close_interrupted(now_ms):
            log.warning("委託單 %s：上次還沒跑完 duckd 就停了，結束，不重跑", e["id"])

    def _write_end(self, eid: str, result: str, reason: str | None, now_ms: int, outcome: dict | None, run: tuple | None) -> None:
        """先記這一趟、再結束單子：中間斷掉時單子還沒結束，重開後 `_recover` 會補記。兩個都可以重做。"""
        if run is not None:
            self.gate.record_run(*run)
        self.book.end(eid, result, reason, now_ms, outcome)

    def _finish(self, eid: str, result: str, reason: str | None, now_ms: int, outcome: dict | None = None,
                run: tuple | None = None) -> None:
        self._waiting.pop(eid, None)
        self._stopping.pop(eid, None)
        try:
            self._write_end(eid, result, reason, now_ms, outcome, run)
        except ErrandError:
            self._abort[eid] = (result, reason, outcome, run)
            raise
        log.info("委託單 %s：結束（%s%s）", eid, result, f"，{reason}" if reason else "")

    def _hold_code(self, e: dict, now_ms: int) -> tuple[str, str] | None:
        """這張現在能不能走：None＝可以；("wait", 原因)＝時間窗內再等；(結果, 原因)＝就這樣結束。"""
        if e.get("attended"):  # 「現在去叫」：不看總開關與 5 趟；人還在不在、連線都由出發流程一直查到出發
            return None
        if now_ms > e["due_at_ms"] + WINDOW_MS:
            return "missed", self._waiting.get(e["id"], "window_passed")
        if self.gate.switch_view()["checking"]:
            return "wait", "switch_checking"
        if not self.gate.enabled:
            return "reminded", "unattended_off"
        if not self.gate.room_ready(e["place"]):
            return "reminded", "room_not_ready"
        if not self.probes.nous_connected():
            return "wait", "nous_disconnected"
        return None

    def _due(self, e: dict, now_ms: int) -> None:
        eid = e["id"]
        hold = self._hold_code(e, now_ms)
        if hold is None and self.book.current() is not None:
            hold = ("wait", "busy")
        if hold is None:
            bad = self.gate.recheck(now_ms)
            if bad is not None:
                hold = ("reminded", "prerequisites_not_met")
            elif self.launcher is None:
                hold = ("failed", "departure_not_available")
            elif (code := self.launcher.can_begin(e)) is not None:
                hold = ("wait", code) if code == "busy" else ("failed", code)
        if hold is None:
            self.book.start_preparing(eid)
            self.launcher.begin(e)
        elif hold[0] == "wait":
            if self._waiting.get(eid) != hold[1]:
                log.info("委託單 %s：時間到了，先等（%s）", eid, hold[1])
            self._waiting[eid] = hold[1]
        else:
            self._finish(eid, *hold, now_ms)

    def _follow_current(self, now_ms: int) -> None:
        e = self.book.current()
        if e is None or self.launcher is None or e["id"] in self._abort:
            return
        eid = e["id"]
        st = self.launcher.poll(eid)
        if e["state"] == PREPARING:
            if st["phase"] == "ended":
                self._finish(eid, "failed", st.get("reason") or "prepare_failed", now_ms)
                return
            hold = self._hold_code(e, now_ms)
            if hold is None and not self._clock_ok(self.clock()):
                hold = ("wait", "clock_unsynced")
            if hold is None and st["phase"] == "ready" and not e.get("attended") and self.gate.recheck(now_ms) is not None:
                hold = ("reminded", "prerequisites_not_met")
            if hold is not None:
                if hold[0] == "wait":
                    self._waiting[eid] = hold[1]
                    return
                self.launcher.stop(eid, hold[1])
                self._finish(eid, *hold, now_ms)
                return
            if st["phase"] != "ready":
                return
            route = self.gate.route()
            try:
                e = self.book.start_running(eid)  # 先寫「用過了」
            except ErrandError as exc:
                self.launcher.stop(eid, exc.code)
                self._abort[eid] = ("failed", exc.code, None, None)
                raise
            self._routes[eid] = route
            log.warning("委託單 %s：出發", eid)
            self.launcher.depart(e)
            return
        if st["phase"] != "ended":
            if not self.gate.enabled and not e.get("attended") and eid not in self._stopping:
                self._stopping[eid] = ("cancelled", "unattended_off")
                self.launcher.stop(eid, "unattended_off")
            return
        ok, codes = bool(st.get("ok")), [c for c in (st.get("cause"), st.get("reason")) if c]
        code = codes[0] if codes else None
        stopped, outcome = self._stopping.get(eid), st.get("outcome")
        returned = (outcome or {}).get("returned")
        docked = returned == "docked" if self.launcher.returns_home and returned is not None else None
        run = (eid, e["place"], ok and stopped is None, bool(e.get("attended")), now_ms, self._routes.pop(eid, None), docked,
               (outcome or {}).get("go") != HERE, (outcome or {}).get("speed_mps"))
        # 安全相關的先處理：寫檔失敗也不能漏掉關總開關
        auto_off = next((c for c in codes if c in AUTO_OFF_REASONS), None)
        try:
            if auto_off is not None:
                self.gate.turn_off(f"stopped_{auto_off}", now_ms)
        finally:
            if any(c in VOID_REASONS for c in codes):
                self._finish(eid, "voided", next(c for c in codes if c in VOID_REASONS), now_ms, outcome, run)
            elif stopped is not None:
                self._finish(eid, *stopped, now_ms, outcome, run)
            else:
                self._finish(eid, "completed" if ok else "failed", code, now_ms, outcome, run)

    # ------------------------------------------------------------ 本機介面（設定頁）
    def handle(self, cmd: str, req: dict) -> dict:
        """`errand-*` 指令。失敗回 {"ok": False, "code", "error", …}。單子來源由入口決定，請求不能自己說是語音。"""
        fn = {"errand-list": self._list, "errand-create": self._create, "errand-update": self._update,
              "errand-cancel": self._cancel, "errand-switch": self._switch, "errand-run-verdict": self._verdict}.get(cmd)
        if fn is None:
            return {"ok": False, "code": "unknown_command", "error": f"unknown cmd {cmd!r}"}
        with self.lock:
            try:
                if cmd != "errand-list":  # 清單照回，靠 store_problem 說讀不到
                    self.book.store.require_readable()
                return {"ok": True, **fn(req)}
            except ErrandError as exc:
                return {"ok": False, "code": exc.code, "error": exc.detail, **exc.extra}
            finally:
                self._changed()

    # ------------------------------------------------------------ duck-link（errand_link.py）
    def nous(self, action: str, params: dict) -> dict | None:
        """Nous 送來的指令；回 ack 的 data，拒絕丟 ErrandError。在場檢查在核心做過了。"""
        with self.lock:
            try:
                self.book.store.require_readable()
                if action == "errand_list":
                    return list_wire(self.book.all(), self.gate.switch_view())
                if action == "errand_create":
                    now_ms = self._need_clock()
                    e = self.book.create(params["place"], params["due_at_ms"], "voice", now_ms, self.probes.places())
                    return {"errand": errand_wire(e)}
                if action == "errand_cancel":
                    return {"errand": errand_wire(self._cancel({"id": params["errand_id"]})["errand"])}
                if action == "errand_notice":
                    self.book.set_notice_accepted(params["errand_id"])
                    return None
                if action == "errand_unattended_off":
                    return {"unattended": unattended_wire(self._off("nous"))}
                raise ErrandError("unknown_command", f"no such errand action: {action}")
            finally:
                self._changed()

    def start_now(self, place: str) -> dict:
        """「現在去叫」：有人在鴨子旁邊當場說的（ADR-0035 §10.1 階段一）。這一趟記成有人在場，可以算進 5 趟。

        **還沒有對外的入口**：duck-link 沒有這個指令，設定頁也不能用（在場的人要用說的）。等協定加了指令再接。"""
        with self.lock:
            try:
                self.book.store.require_readable()
                now_ms = self._need_clock()
                self._recover_once(now_ms)  # 先結束上次沒跑完的，新的這張才不會被當成舊的
                if not self.probes.present():
                    raise ErrandError("not_present", "needs a conversation started at the duck")
                if self.launcher is None:
                    raise ErrandError("departure_not_available", "the departure flow is not enabled")
                if self.book.current() is not None or self._abort:
                    raise ErrandError("busy", "another errand is in progress")
                code = self.launcher.can_begin({"place": place, "attended": True})
                if code is not None:
                    raise ErrandError(code, "cannot depart now")
                e = self.book.start_now(place, now_ms, self.probes.places())
                self.launcher.begin(e)
                return e
            finally:
                self._changed()

    def _need_clock(self) -> int:
        if not self._clock_ok(self.clock()):
            raise ErrandError("errand_clock_unsynced", "the duck does not know what time it is yet")
        return self.wall_ms()

    def _booked(self, e: dict) -> dict:
        near = self.book.near(e)
        return {"errand": e, "warnings": [{"code": "may_miss", "errand_ids": near}] if near else []}

    def _create(self, req: dict) -> dict:
        now_ms = self._need_clock()
        due = local_due_ms(req.get("date"), req.get("time"))
        return self._booked(self.book.create(req.get("place"), due, "settings_page", now_ms, self.probes.places()))

    def _update(self, req: dict) -> dict:
        now_ms = self._need_clock()
        due = local_due_ms(req.get("date"), req.get("time"))
        e = self.book.replace(req.get("id"), req.get("place"), due, now_ms, self.probes.places())
        self._waiting.pop(req.get("id"), None)
        return {**self._booked(e), "replaced_id": req.get("id")}

    def _cancel(self, req: dict) -> dict:
        """取消不看時鐘、不看開關。已經取消過的再取消也算成功；出發了就停在原地。"""
        e = self.book.get(req.get("id"))
        if e["state"] == ENDED:
            if e["result"] == "cancelled":
                return {"errand": e}
            raise ErrandError("errand_closed", "the errand has ended", errand=e)
        if e["state"] == RUNNING:
            self._stopping[e["id"]] = ("cancelled", "cancelled")
            if self.launcher is not None:
                self.launcher.stop(e["id"], "cancelled")
            return {"errand": e, "stopping": True}
        if e["state"] == PREPARING and self.launcher is not None:
            self.launcher.stop(e["id"], "cancelled")
        self._finish(e["id"], "cancelled", "cancelled", self.wall_ms())
        return {"errand": self.book.get(e["id"])}

    def _switch(self, req: dict) -> dict:
        want = req.get("enabled")
        if not isinstance(want, bool):
            raise ErrandError("invalid", "enabled must be true or false")
        if want:
            return {"switch": self.gate.turn_on(self.wall_ms())}
        return {"switch": self._off("settings_page")}

    def _off(self, reason: str) -> dict:
        try:
            return self.gate.turn_off(reason, self.wall_ms())
        finally:  # 寫檔失敗也照樣停車
            self._stop_running("unattended_off")

    def _stop_running(self, cause: str) -> None:
        e = self.book.current()
        if e is not None and e["state"] == RUNNING and self.launcher is not None and e["id"] not in self._stopping:
            self._stopping[e["id"]] = ("cancelled", cause)
            self.launcher.stop(e["id"], cause)

    def _verdict(self, req: dict) -> dict:
        if not isinstance(req.get("smooth"), bool):
            raise ErrandError("invalid", "smooth must be true or false")
        return self.gate.set_verdict(req.get("run_id"), req["smooth"])

    def _list(self, _req: dict) -> dict:
        try:
            places, places_error = self.probes.places(), None
        except ErrandError as exc:
            places, places_error = [], exc.code
        return {"errands": [{**e, **({"waiting_for": self._waiting[e["id"]]} if e["id"] in self._waiting else {})} for e in self.book.all()],
                "places": places, "places_error": places_error, "clock_synced": self._clock_ok(self.clock()),
                "switch": self.gate.switch_view(), "prerequisites": self.gate.prerequisites(), "rooms": self.gate.rooms(places),
                "unanswered_runs": self.gate.unanswered(), "store_problem": self.book.store.problem,
                "departure_available": self.launcher is not None and self.launcher.available,
                # 回程有打開，而且這條路線上最近一次真的確認接上了，才說會自己回座。有一趟還沒存好時不知道，不說會
                "returns_to_dock": self.launcher is not None and self.launcher.returns_home and not self._abort and self.gate.last_docked(),
                "limits": {"max_pending": MAX_PENDING, "max_ahead_ms": MAX_AHEAD_MS, "window_ms": WINDOW_MS}}


def build(core, directory: Path, map_path: Path, launch: LaunchConfig | None = None, caller: Caller | None = None) -> ErrandService:
    """接上 duckd。`launch` 是 None 就沒有出發流程；`caller` 是 None 就沒有叫人的程式，一律不出發。
    停止句與紙箱停車的參數 duckd 拿不到（在 duck-voice、感知與導航那邊），先當成不知道＝不成立。"""
    probes = CoreProbes(core)
    store = Store(directory)
    gate = Gate(store, directory,
                {"tilt_stop": probes.tilt_parameters, "under_voltage_stop": probes.under_voltage_parameters},
                {"tilt_stop": probes.tilt_live, "under_voltage_stop": probes.under_voltage_live},
                FileDigest(map_path))
    launcher = None if launch is None else ErrandLauncher(core, launch, caller)
    service = ErrandService(Book(store), gate, probes, launcher)
    core.errand_link = ErrandLink(core, service)
    return service
