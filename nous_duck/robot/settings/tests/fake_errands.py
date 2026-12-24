"""假的「叫人起床」委託單（**mock**）：回覆的格式照 A 線的 `duckd/errand_service.py`，給設定頁的測試用。

不是 duckd、不會動、不會出發、時間到了也不會做任何事。判斷是簡化的，只為了讓頁面走過每一種回覆。
地點代號是合成的。格式有沒有跟真的一樣，由 `test_errand.py` 的契約測試比對（duckd 有 errand_service 時）。
"""
from __future__ import annotations

import datetime as dt
import secrets

NEEDED = 5
BLOCKING = ("tilt_stop", "under_voltage_stop", "stop_phrase", "box_stop")


class No(Exception):
    def __init__(self, code: str, detail: str, **extra):
        self.reply = {"ok": False, "code": code, "error": detail, **extra}


class FakeErrands:
    def __init__(self):
        self.synced, self.can_depart, self.store_problem, self.save_fails = True, True, None, False
        self.places = {"room_a": NEEDED, "room_b": 2}
        self.errands: list[dict] = []
        self.runs: list[dict] = []
        self.sw = {"enabled": False, "checking": False, "changed_at_ms": 0, "reason": None}
        self.verified: set[str] = {"box_stop"}

    @staticmethod
    def now() -> int:
        return int(dt.datetime.now().timestamp() * 1000)

    # ---- 測試用的擺設
    def pass_blockers(self) -> None:
        self.verified = set(BLOCKING)

    def add_run(self, place: str, completed: bool = True, attended: bool = True) -> str:
        run = {"id": "e_" + secrets.token_hex(6), "place": place, "ended_at_ms": self.now(), "completed": completed, "attended": attended, "smooth": None,
               "base": self.places[place]}
        if not completed:
            self.places[place] = 0
        self.runs.append(run)
        return run["id"]

    def duckd_turns_off(self) -> None:
        self.sw = {"enabled": False, "checking": False, "changed_at_ms": self.now(), "reason": "stopped_tilt"}

    def set_store_problem(self, problem=None) -> None:
        self.store_problem = problem

    def set_save_fails(self, fails: bool) -> None:
        self.save_fails = fails

    # ---- 回答
    def _prerequisites(self) -> list[dict]:
        out = [{"id": n, "status": "ok" if n in self.verified else "not_ok", "blocks": "switch",
                "reason": None if n in self.verified else "not_verified", "confirmed_at_ms": self.now() if n in self.verified else None} for n in BLOCKING]
        return out + [{"id": "mac_notice", "status": "unreadable", "blocks": None, "reason": "not_reported", "confirmed_at_ms": None},
                      {"id": "route_and_undock", "status": "unreadable", "blocks": None, "reason": "checked_each_trip", "confirmed_at_ms": None}]

    def _last_run(self, place: str) -> dict | None:
        r = next((r for r in reversed(self.runs) if r["place"] == place), None)
        return r and {"id": r["id"], "ended_at_ms": r["ended_at_ms"], "completed": r["completed"], "attended": r["attended"],
                      "verdict": {None: None, True: "smooth", False: "not_smooth"}[r["smooth"]], "can_smooth": r["completed"] and r["attended"]}

    def _list(self, _req) -> dict:
        return {"mock": True, "errands": sorted(self.errands, key=lambda e: e["due_at_ms"]), "places": list(self.places), "places_error": None,
                "clock_synced": self.synced, "switch": self.sw, "prerequisites": self._prerequisites(),
                "rooms": [{"place": p, "smooth_runs": min(n, NEEDED), "needed": NEEDED, "status": "ok" if n >= NEEDED else "not_ok", "blocks": "room",
                           "last_run": self._last_run(p)}
                          for p, n in self.places.items()],
                "unanswered_runs": [{k: r[k] for k in ("id", "place", "ended_at_ms")} for r in self.runs if r["completed"] and r["attended"] and r["smooth"] is None],
                "store_problem": self.store_problem, "departure_available": self.can_depart, "returns_to_dock": False,
                "limits": {"max_pending": 50, "max_ahead_ms": 30 * 86400_000, "window_ms": 600_000}}

    def _create(self, req, skip=None) -> dict:
        if not self.synced:
            raise No("errand_clock_unsynced", "the duck does not know what time it is yet")
        try:
            due = int(dt.datetime.strptime(f"{req['date']} {req['time']}", "%Y-%m-%d %H:%M").timestamp() * 1000)
        except ValueError:
            raise No("invalid_time", "no such date or time") from None
        if req["place"] not in self.places:
            raise No("unknown_place", "not a place on the map")
        if due <= self.now():
            raise No("errand_past", "the time has already passed")
        if due - self.now() > 30 * 86400_000:
            raise No("errand_too_far", "more than 30 days ahead")
        live = [e for e in self.errands if e["state"] == "active" and e["id"] != skip]
        for e in live:
            if (e["place"], e["due_at_ms"]) == (req["place"], due):
                raise No("errand_duplicate", "same place and minute already booked", errand_id=e["id"])
        new = {"id": "e_" + secrets.token_hex(6), "kind": "wake", "place": req["place"], "due_at_ms": due, "source": "settings_page",
               "state": "active", "used": False, "created_at_ms": self.now(), "notice_accepted": False}
        self.errands.append(new)
        near = [e["id"] for e in live if abs(e["due_at_ms"] - due) < 600_000]
        return {"errand": new, "warnings": [{"code": "may_miss", "errand_ids": near}] if near else []}

    def _get(self, req) -> dict:
        e = next((e for e in self.errands if e["id"] == req.get("id")), None)
        if e is None:
            raise No("errand_unknown", "no such errand")
        return e

    def _end(self, e, result, reason) -> None:
        e.update(state="ended", result=result, reason=reason, ended_at_ms=self.now())

    def _update(self, req) -> dict:
        old = self._get(req)
        if old["state"] != "active":
            raise No("errand_closed", "only a waiting errand can be changed")
        r = self._create(req, skip=old["id"])
        self._end(old, "voided", "replaced")
        return {**r, "replaced_id": old["id"]}

    def _cancel(self, req) -> dict:
        e = self._get(req)
        if e["state"] == "ended" and e["result"] != "cancelled":
            raise No("errand_closed", "the errand has ended")
        if e["state"] != "ended" and self.save_fails:
            raise No("store_write_failed", "could not write the errand file")
        if e["state"] != "ended":
            self._end(e, "cancelled", "cancelled")
        return {"errand": e}

    def _switch(self, req) -> dict:
        failed = [c for c in self._prerequisites() if c["blocks"] and c["status"] != "ok"]
        if req["enabled"] and failed:
            raise No("prerequisites_not_met", "some prerequisites are not met", failed=failed)
        self.sw = {"enabled": req["enabled"], "checking": False, "changed_at_ms": self.now(), "reason": None if req["enabled"] else "settings_page"}
        if self.save_fails:  # 真的 duckd 關掉時先在記憶體裡關
            raise No("store_write_failed", "could not write the errand file")
        return {"switch": self.sw}

    def _verdict(self, req) -> dict:
        r = next((r for r in self.runs if r["id"] == req["run_id"]), None)
        if r is None:
            raise No("run_unknown", "no such run")
        if req["smooth"] and not r["completed"]:
            raise No("run_not_completed", "the run did not finish")
        if req["smooth"] and not r["attended"]:
            raise No("run_unattended", "nobody was watching this run")
        if r["smooth"] is not None and r is not [x for x in self.runs if x["place"] == r["place"]][-1]:
            raise No("run_not_latest", "only the latest run of a room can be changed")
        r["smooth"] = req["smooth"]
        self.places[r["place"]] = r["base"] + 1 if req["smooth"] else 0
        return {"place": r["place"], "smooth_runs": min(self.places[r["place"]], NEEDED)}

    def handle(self, cmd: str, req: dict) -> dict:
        fn = {"errand-list": self._list, "errand-create": self._create, "errand-update": self._update, "errand-cancel": self._cancel,
              "errand-switch": self._switch, "errand-run-verdict": self._verdict}.get(cmd)
        try:
            return {"ok": True, **fn(req)} if fn else {"ok": False, "code": "unknown_command", "error": f"unknown cmd {cmd!r}"}
        except No as no:
            return no.reply
