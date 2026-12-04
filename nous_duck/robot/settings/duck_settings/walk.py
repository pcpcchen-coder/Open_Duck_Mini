"""操作頁的走路控制（「按住才走、放開就停」，ADR-0022 §2.4）：設定頁伺服器這一端。

設定頁只是把按鈕轉給 duckd 的本機控制介面（和試播同一條路）。這裡**不**替前端續送：
按住期間是頁面每 0.1 s 送一次 `walk_hold`，duckd 每筆只管 0.3 s；頁面停了，鴨子就在 0.3 s 內停。

- 頁面只能送三個方向的名稱（`BUTTONS`），速度由這裡換算。區網內的人沒辦法經這一頁要求後退、側移或更快。
  步態 host 自己還有上限（前進 0.15、側移 0、轉向 0.6；`gait_host_main.gait_limits`），這裡只是第一道。
- 每一次「按」都記進變更紀錄（和試播一樣：時間、來源 IP、結果），但按住期間的續送不逐筆記：
  按下時記一筆（開始或被拒），放開時記一筆（按了多久、送了幾筆）。
- 開始、繼續、暫停、結束都各記一筆。緊急停止走設定頁頂端的「緊急停止」（`estop_all`，已經會記）。

驗證層級：單元測試、對假 duckd 的無頭瀏覽器（`tests/fake_duckd_moves.py`）。沒有連過真的步態 host。
"""
from __future__ import annotations

import threading
import time

from . import status
from .store import SaveError

#: 第一次試走只有這三顆（整合線 2026-12-04）。不要後退、不要側移。
BUTTONS = {
    "forward": {"label": "前進", "vx": 0.15, "vy": 0.0, "yaw": 0.0},
    "left": {"label": "左轉", "vx": 0.0, "vy": 0.0, "yaw": 0.6},
    "right": {"label": "右轉", "vx": 0.0, "vy": 0.0, "yaw": -0.6},
}
#: 按住時頁面多久送一次、duckd 每筆管多久（duckd 的 HOLD_TTL_MS）。只是給頁面顯示與檢查用，duckd 那邊才算數。
HOLD_PERIOD_S = 0.1
HOLD_TTL_S = 0.3
#: 按住、放開要快：duckd 慢到這個程度，頁面就當作失敗、停止送
FAST_TIMEOUT_S = 0.5
#: 開始走路要等 duckd 檢查條件（讀 vcgencmd 等）
START_TIMEOUT_S = 5.0
#: duckd 回報的狀態（state）裡，頁面看得懂的
STATES = ("idle", "preparing", "launching", "walking", "finishing", "reclaiming", "failed")
#: 步態狀態裡給人看的欄位（照 A 線的 status；沒有的欄位就不顯示）
GAIT_KEYS = ("paused", "want_pause", "velocity", "lease_ok", "fallen", "falling", "estop", "tilt_deg", "rel_tilt_deg",
             "tilt_stop", "feet", "touchdowns", "both_off_max_s", "leg_target_fault", "rejected", "last_reject", "finishing", "imu")
#: 規劃中的來源也列出來，頁面才能照實顯示「現在誰在控制」（ADR-0022 §2.4、§2.7）
OWNER_LABEL = {"operator_page": "操作頁（按住才走）", "local_cli": "本機指令（duckd-ctl）", "mission": "導航任務（規劃中）",
               "duck_link": "Nous（規劃中）"}
SIMPLE = {"walk_resume": "walk-resume", "walk_pause": "walk-pause", "walk_stop": "walk-stop"}
ACTIONS = ("walk_start", "walk_hold", "walk_release", *SIMPLE)


def _old_duckd(reply: dict) -> bool:
    return reply.get("code") == "unknown_cmd" or "unknown cmd" in str(reply.get("error", ""))


def _clean(v, n: int = 200) -> str:
    return str(v)[:n]


def status_view(reply: dict | None) -> dict:
    """duckd 的 walk-status → 頁面要的樣子。duckd 不在、舊版、沒用 --legs 啟動，各自照實說。"""
    base = {"buttons": [{"id": k, **v} for k, v in BUTTONS.items()], "hold_period_s": HOLD_PERIOD_S, "hold_ttl_s": HOLD_TTL_S,
            "owner_labels": OWNER_LABEL}
    if reply is None:
        return {**base, "reachable": False, "supported": False, "why": "duckd 沒在跑（或連不上它的本機控制介面）：不能走路"}
    if not reply.get("ok"):
        why = _clean(reply.get("error") or "沒有說明原因")
        if _old_duckd(reply):
            why = "執行中的 duckd 還沒有走路交接的功能（舊版，要 ADR-0022 那一版）"
        return {**base, "reachable": True, "supported": False, "why": why}
    gait = reply.get("gait") if isinstance(reply.get("gait"), dict) else None
    return {
        **base, "reachable": True, "supported": True,
        "state": reply.get("state") if reply.get("state") in STATES else "unknown",
        "reason": _clean(reply.get("reason") or ""), "since": reply.get("since"), "suspended": bool(reply.get("suspended")),
        "fake": bool(reply.get("fake")), "owner": reply.get("owner"),
        "preempted": reply.get("preempted") if isinstance(reply.get("preempted"), list) else [],
        "gait": {k: gait.get(k) for k in GAIT_KEYS if k in gait} if gait else None,
        "result": reply.get("result") if isinstance(reply.get("result"), dict) else None,
        "events": reply.get("events")[-10:] if isinstance(reply.get("events"), list) else [],
    }


class WalkControl:
    """設定頁的走路按鈕。`log(event, client, target, result, detail, **extra)` 寫變更紀錄（SettingsApp._log_try）。"""

    def __init__(self, sockets, log, clock=time.monotonic):
        self.sockets, self.log, self.clock = sockets, log, clock
        self._lock = threading.Lock()
        self.press: dict | None = None  # 現在這一次「按」：{id, dir, client, t0, n, failed}

    def _ask(self, req: dict, timeout: float) -> dict | None:
        return status.duckd_request(req, self.sockets, timeout=timeout)

    def status(self) -> dict:
        return status_view(self._ask({"cmd": "walk-status"}, 2.0))

    def command(self, action: str, body: dict, client: str) -> dict:
        if action == "walk_start":
            return self._start(body, client)
        if action == "walk_hold":
            return self._hold(body, client)
        if action == "walk_release":
            return self._release(body, client)
        return self._simple(action, client)

    # ------------------------------------------------------------------ 開始、繼續、暫停、結束
    def _start(self, body: dict, client: str) -> dict:
        suspended = body.get("suspended")
        if not isinstance(suspended, bool):
            raise SaveError({"_": "suspended 要是 true（架高，腳不著地）或 false（著地）"})
        if body.get("confirmed") is not True:
            # 頁面一定先跳確認框；沒帶就是別的程式直接打 API
            self.log("walk_start", client, {"suspended": suspended}, "rejected", "沒有經過確認")
            raise SaveError({"_": "開始走路要先在頁面上確認（人在旁邊、會軟 1 秒、著地要扶著）"})
        reply = self._ask({"cmd": "walk-start", "suspended": suspended}, START_TIMEOUT_S)
        target = {"suspended": suspended}
        if reply is None:
            self.log("walk_start", client, target, "unavailable", "duckd 沒在跑")
            raise SaveError({"_": "duckd 沒在跑（或連不上它的本機控制介面），沒有開始；腿不會動"}, code="unavailable")
        if not reply.get("ok"):
            why = "執行中的 duckd 還沒有走路交接的功能（舊版）" if _old_duckd(reply) else _clean(reply.get("error") or "沒有說明原因")
            self.log("walk_start", client, target, "rejected", why)
            raise SaveError({"_": f"duckd 沒有開始走路：{why}"}, code="try_failed")
        self.log("walk_start", client, target, "started", _clean(reply.get("state") or ""))
        return {"state": reply.get("state"), "suspended": suspended}

    def _simple(self, action: str, client: str) -> dict:
        reply = self._ask({"cmd": SIMPLE[action]}, FAST_TIMEOUT_S if action == "walk_pause" else 2.0)
        if reply is None:
            self.log(action, client, None, "unavailable", "duckd 沒在跑")
            raise SaveError({"_": "duckd 沒在跑（或連不上它的本機控制介面）：沒有送到"}, code="unavailable")
        if not reply.get("ok"):
            why = "執行中的 duckd 還沒有走路交接的功能（舊版）" if _old_duckd(reply) else _clean(reply.get("error") or "沒有說明原因")
            self.log(action, client, None, "failed", why)
            raise SaveError({"_": f"duckd 沒有照做：{why}"}, code="try_failed")
        self.log(action, client, None, "ok", _clean(reply.get("state") or ""))
        return {"state": reply.get("state")}

    # ------------------------------------------------------------------ 按住、放開
    def _press_id(self, body: dict) -> str:
        pid = body.get("press")
        if not isinstance(pid, str) or not 1 <= len(pid) <= 40 or not pid.replace("-", "").replace("_", "").isalnum():
            raise SaveError({"_": "press 要是 1～40 字的英數代號（頁面每按一次換一個）"})
        return pid

    def _hold(self, body: dict, client: str) -> dict:
        d = body.get("dir")
        if d not in BUTTONS:
            # 只有三個方向；後退、側移、自訂速度一律不收（不送到 duckd）
            raise SaveError({"_": f"不認得的方向 {d!r}；這一頁只有：" + "、".join(b["label"] for b in BUTTONS.values())})
        pid = self._press_id(body)
        b = BUTTONS[d]
        now = self.clock()
        with self._lock:
            p = self.press
            first = p is None or p["id"] != pid
            if first:
                if p is not None and not p.get("logged_end"):
                    self._log_end(p, now, "換下一次按（上一次沒有收到放開）")
                p = self.press = {"id": pid, "dir": d, "client": client, "t0": now, "n": 0, "failed": None, "logged_end": False}
            elif p["dir"] != d or p.get("logged_end"):
                raise SaveError({"_": "這一次按已經結束，或方向變了：放開再重按"}, code="try_failed")
        reply = self._ask({"cmd": "walk-hold", "vx": b["vx"], "vy": b["vy"], "yaw": b["yaw"]}, FAST_TIMEOUT_S)
        target = {"dir": d, "press": pid}
        if reply is None or not reply.get("ok"):
            why = ("duckd 沒在跑或沒有及時回應" if reply is None else
                   "執行中的 duckd 還沒有走路交接的功能（舊版）" if _old_duckd(reply) else _clean(reply.get("error") or "沒有說明原因"))
            with self._lock:
                if self.press is p and p["failed"] is None:
                    p["failed"] = why
                    self.log("walk_hold", client, target, "rejected" if first else "failed", why,
                             **({"owner": _clean(reply.get("owner"), 40)} if reply and reply.get("owner") else {}))
            err = SaveError({"_": f"沒有走：{why}"}, code="unavailable" if reply is None else "try_failed")
            err.extra = {"owner": reply.get("owner")} if reply and reply.get("owner") else {}
            raise err
        with self._lock:
            p["n"] += 1
            if first:
                self.log("walk_hold", client, target, "started", b["label"])
        return {"sent": True, "dir": d, "ttl_s": HOLD_TTL_S}

    def _release(self, body: dict, client: str) -> dict:
        """放開：一定送給 duckd（任何來源的停都接受），即使這一次按已經失敗或 press 對不上。"""
        why = body.get("why") if isinstance(body.get("why"), str) else ""
        reply = self._ask({"cmd": "walk-release"}, FAST_TIMEOUT_S)
        now = self.clock()
        ok = bool(reply and reply.get("ok"))
        with self._lock:
            p = self.press
            if p is not None and not p.get("logged_end") and body.get("press") in (None, p["id"]):
                self._log_end(p, now, _clean(why, 40), ok=ok, reply=reply)
        if reply is None:
            raise SaveError({"_": "duckd 沒在跑或沒有及時回應：放開沒有送到（duckd 每筆只管 0.3 s，沒有續送就會自己停）"},
                            code="unavailable")
        if not ok:
            # 不在走路狀態時 duckd 回 ok:false；這時本來就沒在走，照實回報
            return {"released": False, "detail": _clean(reply.get("error") or "")}
        return {"released": True}

    def _log_end(self, p: dict, now: float, why: str, ok: bool | None = None, reply: dict | None = None) -> None:
        p["logged_end"] = True
        result = "released" if ok else ("failed" if ok is False else "abandoned")
        detail = why
        if ok is False and reply is not None:
            detail = (why + "；" if why else "") + _clean(reply.get("error") or "", 120)
        elif ok is False:
            detail = (why + "；" if why else "") + "duckd 沒有回應"
        self.log("walk_release", p["client"], {"dir": p["dir"], "press": p["id"]}, result, detail,
                 held_s=round(now - p["t0"], 2), holds=p["n"], **({"hold_failed": p["failed"]} if p["failed"] else {}))
