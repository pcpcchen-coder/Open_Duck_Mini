"""委託單 ↔ duck-link（ADR-0035；對照表在 `protocol/README.md` 的「duckd 存檔怎麼轉成協定」）。

- 指令 `errand_list`／`errand_create`／`errand_cancel`／`errand_notice`／`errand_unattended_off`。
  **沒有「出發」，也沒有「打開總開關」**：schema 沒有這些指令，這裡也沒有對應的處理。
- 事件 `errand_changed`／`errand_unattended_changed`，只送給 `hello` 帶了 `errands` 的 Nous；斷線時不補送。

核心（拿著 core.lock）只把指令排進佇列，實際處理在委託單自己的執行緒：寫檔要 fsync，不能卡住控制迴圈；
委託單的鎖順序是 `service.lock` → `core.lock`，所以核心也不能反過來呼叫 service。

驗證層級：單元測試（假 Nous、合成地點），沒有上 Pi。
"""
from __future__ import annotations

import json
import logging
import re
from collections import deque

from .arbiter import Decision
from .errands import ENDED, MAX_PENDING, ErrandError

log = logging.getLogger("duckd.errand_link")

NAME_RE = re.compile(r"^[a-z0-9_]{1,48}$")
#: errand_list 的單子最多佔幾 bytes：協定一框上限 64 KiB，留一點給外框
LIST_BUDGET = 60_000
#: 還沒處理的指令最多排幾個
MAX_QUEUED = 32

#: duckd 的代碼 → (reason, 要不要帶同名的 cause)。沒列到的是 internal、不帶 cause：不猜原因
REFUSALS = {
    "errand_duplicate": ("not_allowed", True), "errand_full": ("not_allowed", True), "errand_clock_unsynced": ("not_allowed", True),
    "errand_too_far": ("out_of_range", True), "errand_past": ("out_of_range", True),
    "errand_unknown": ("unknown_name", True), "errand_closed": ("unknown_name", True), "unknown_place": ("unknown_name", False),
    "invalid_time": ("invalid", False), "invalid": ("invalid", False),
    "places_off": ("unsupported", True), "places_loading": ("internal", True), "map_unreadable": ("internal", True),
    "store_unreadable": ("internal", True), "store_write_failed": ("internal", True),
}


def errand_wire(e: dict) -> dict:
    """存檔的一張單子 → 協定的 errand。"""
    out = {"errand_id": e["id"], **{k: e[k] for k in ("kind", "place", "due_at_ms", "source")},
           "state": e["result"] if e["state"] == ENDED else e["state"]}
    if "notice_accepted" in e:
        out["notice_accepted"] = e["notice_accepted"]
    reason = e.get("reason")
    if e["state"] == ENDED and e["result"] != "completed" and isinstance(reason, str) and NAME_RE.match(reason):
        out["reason"] = reason
    return out


def unattended_wire(switch: dict, event: bool = False) -> dict:
    """`Gate.switch_view()` → 協定的 unattended。`reason` 只放在事件裡。"""
    out = {"enabled": switch["enabled"], "changed_at_ms": switch["changed_at_ms"]}
    reason = switch.get("reason")
    if event and isinstance(reason, str) and NAME_RE.match(reason):
        out["reason"] = reason
    return out


def list_wire(errands: list[dict], switch: dict, budget: int = LIST_BUDGET) -> dict:
    """還沒結束的全部列出；已結束的從最近的開始，放得下幾張算幾張。"""
    out = [errand_wire(e) for e in errands if e["state"] != ENDED]
    used = sum(_size(w) for w in out)
    for e in sorted((e for e in errands if e["state"] == ENDED), key=lambda e: -e["ended_at_ms"]):
        w = errand_wire(e)
        used += _size(w)
        if used > budget:
            break
        out.append(w)
    return {"errands": out, "unattended": unattended_wire(switch)}


def _size(w: dict) -> int:
    return len(json.dumps(w, ensure_ascii=False, separators=(",", ":")).encode()) + 1


def refusal(exc: ErrandError) -> tuple[Decision, dict | None]:
    reason, named = REFUSALS.get(exc.code, ("internal", False))
    data = {"errand_id": exc.extra["errand_id"]} if exc.code == "errand_duplicate" else None
    return Decision(False, reason, exc.detail[:200], cause=exc.code if named else None), data


class ErrandLink:
    """`submit` 在 core.lock 裡呼叫；其他都在委託單的執行緒（`changed` 也可能在本機介面的執行緒，拿著 service.lock）。"""

    def __init__(self, core, service):
        self.core, self.service = core, service
        self._queue: deque[tuple[str, dict, str, float]] = deque()
        self._rids: set[str] = set()
        self._seen = self._snapshot()
        service.link = self

    def hello(self) -> dict:
        return {"max": MAX_PENDING}

    # ------------------------------------------------------------ 指令
    def submit(self, action: str, params: dict, ttl_ms: int, rid: str) -> Decision | None:
        """None＝排進去了，ack 之後送。"""
        if rid in self._rids:
            return None  # 同一個 request_id 還在處理：等那一個 ack
        if len(self._queue) >= MAX_QUEUED:
            return Decision(False, "internal", "too many errand commands waiting")
        self._rids.add(rid)
        self._queue.append((action, params, rid, self.service.clock() + ttl_ms / 1000.0))
        self.service.wake()
        return None

    def drain(self) -> None:
        while self._queue:
            action, params, rid, deadline = self._queue.popleft()
            # 同一段 service.lock 裡組內容並排進送出佇列：別的執行緒的事件插不進來，ack 不會比先送的事件舊
            with self.service.lock:
                data = None
                # 過期的不做。取消與關總開關只會讓鴨子不動，晚了也照做
                if action not in ("errand_cancel", "errand_unattended_off") and self.service.clock() > deadline:
                    d = Decision(False, "expired")
                else:
                    try:
                        d, data = Decision(True), self.service.nous(action, params)
                    except ErrandError as exc:
                        d, data = refusal(exc)
                    except Exception:  # noqa: BLE001 出錯也要回恰好一個 ack
                        log.exception("處理 %s 失敗", action)
                        d = Decision(False, "internal")
                with self.core.lock:
                    self._rids.discard(rid)
                    self.core.late_ack(rid, d, data)

    # ------------------------------------------------------------ 事件
    def _snapshot(self) -> tuple[dict, dict]:
        return {e["id"]: errand_wire(e) for e in self.service.book.all()}, unattended_wire(self.service.gate.switch_view(), event=True)

    def changed(self) -> None:
        """和上次比，把有變的送出去。每次指令、每一圈之後都呼叫；不丟例外。"""
        try:
            (old, old_sw), (new, sw) = self._seen, self._snapshot()
            self._seen = new, sw  # 先記下：送不出去也不重複送，Nous 重連會用 errand_list 補齊
            events = [("errand_changed", w) for i, w in new.items() if old.get(i) != w]
            if any(old_sw[k] != sw[k] for k in ("enabled", "changed_at_ms")):
                events.append(("errand_unattended_changed", sw))
            if events:
                self.core.errand_events(events)
        except Exception:  # noqa: BLE001 通知出錯不能擋住排程與停車
            log.exception("委託單的變動送不出去")
