"""「叫人起床」的預約與「沒人在場」總開關（ADR-0035 §3.3、§10.4）：設定頁伺服器這一端。

設定頁只是把按鈕轉給 duckd 的本機控制介面（`errand-*`，和試播、走路同一條路）。這裡**不**存單子、不算時間到了沒、
不判斷能不能出發、也不判斷總開關能不能開：全部由 duckd 回答。這裡只做三件顯示的事：

- 把 duckd 的代碼換成中文說明；不認得的代碼照原文顯示，不猜。
- 把 epoch 毫秒換成鴨子的當地時間（設定服務和 duckd 在同一台 Pi 上），不用手機的時區。
- 打開總開關前，有「可以開但沒成立」的項目還沒給使用者看過後果，就先不送（ADR-0035 §10.4「再按一次才開」）。

其他規則：
- 每次都向 duckd 要清單。duckd 沒在跑就說讀不到，不拿舊的清單出來。
- 建立、修改、取消、開關、「順利／不順利」每一次都記進變更紀錄（時間、來源 IP、結果），只記單號、地點代號與時間。
- 送出後沒有收到回覆時，說「不知道有沒有成功」，不說失敗，也不自動重送。

介面照 `robot/duckd/duckd/errand_service.py`，格式有沒有走樣由 `test_errand.py` 的契約測試比對。
驗證層級：單元測試、對假 duckd 的無頭瀏覽器（`tests/fake_errands.py`）；沒有上 Pi。
"""
from __future__ import annotations

import math
import re
import time

from . import status
from .store import SaveError

TIMEOUT_S = 3.0
#: 同 duckd 的 PLACE_RE：地點代號只有這些字，自由文字（姓名、備註）送不出去也進不了紀錄（ADR-0035 §3.2）
_PLACE = re.compile(r"[a-z0-9_]{1,48}")
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
ACTIONS = ("errand_create", "errand_replace", "errand_cancel", "errand_unattended", "errand_trip_answer")
CMDS = {"errand_create": "errand-create", "errand_replace": "errand-update", "errand_cancel": "errand-cancel",
        "errand_unattended": "errand-switch", "errand_trip_answer": "errand-run-verdict"}
OLD_DUCKD = "執行中的 duckd 還沒有預約功能（要 ADR-0035 那一版）"

#: duckd 拒絕的代碼 → 給人看的話
CODES = {
    "errands_off": "duckd 啟動時沒有打開預約功能（--errands）",
    "errand_duplicate": "同一個地點、同一分鐘已經有一張預約", "errand_full": "還沒結束的預約已經滿了，要先取消幾張",
    "errand_clock_unsynced": "鴨子還沒對時，不知道現在幾點，等一下再設", "errand_too_far": "太久以後的還不能設",
    "errand_past": "這個時間已經過了", "errand_unknown": "沒有這張預約", "errand_closed": "這張預約已經開始或結束了",
    "unknown_place": "地圖上沒有這個地點", "invalid_time": "日期或時間不對",
    "places_off": "duckd 啟動時沒有打開地點清單（--nav-places）", "map_unreadable": "讀不到地圖檔", "places_loading": "地點清單還在讀，等一下再試",
    "prerequisites_not_met": "打不開，還有前提沒成立", "store_unreadable": "預約的檔案讀不到，鴨子不會出發", "store_write_failed": "寫不進檔案，內容沒有改變",
    "run_unknown": "沒有這一趟的紀錄", "run_not_completed": "這一趟沒有跑完，不能算順利", "run_unattended": "這一趟沒有人看著，不能算順利",
    "run_not_latest": "已經回答過的，只能改那個房間最近一趟",
}
#: 關總開關、取消時的 store_write_failed：duckd 已經照做（關掉並停車；那張不出發），每一圈會自己再試著寫檔
NOT_SAVED = {
    "errand_unattended": "已經關了，但沒存進檔案。鴨子會自己再試；存好之前如果重新啟動，查過前提後可能又變回開著",
    "errand_cancel": "這張不會出發了，但取消還沒存進檔案。鴨子會自己再試；存好之前如果重新啟動，這張可能又變回有效",
}
#: 單子的結束原因、等待原因、總開關關掉的原因、前提沒成立的原因
REASONS = {
    "replaced": "改成新的一張", "cancelled": "取消", "unattended_off": "「沒人在場」關著", "room_not_ready": "這個房間還沒走順", "window_passed": "過了時間窗",
    "prerequisites_not_met": "前提沒成立", "departure_not_available": "鴨子還不會自己出發", "duckd_restarted": "跑到一半 duckd 重新啟動",
    "nous_disconnected": "Nous 沒連上", "switch_checking": "重新啟動後還在重查前提", "busy": "前一張還在跑", "clock_unsynced": "鴨子還沒對時",
    "tilt": "傾斜停車", "tilt_unknown": "讀不到傾角", "drive_mismatch": "輪子轉得和命令不合", "settings_page": "在設定頁關掉", "nous": "從 Nous 關掉",
    "records_unreadable": "驗證紀錄檔讀不到", "not_verified": "還沒有實機驗證紀錄", "record_invalid": "驗證紀錄格式不對",
    "test_version_changed": "停車程式改過了，要重新驗證", "parameters_changed": "參數改過了，要重新驗證", "parameters_unknown": "讀不到現在的參數",
    "live_state_unknown": "讀不到現在的狀態", "pi_power_unknown": "讀不到 Pi 供電狀態", "not_reported": "鴨子現在不知道", "checked_each_trip": "每一趟出發前才算",
}
#: 前提的名稱與「沒成立也打開」的後果。會不會擋以 duckd 的回報為準，不看這張表
CHECKS = {
    "tilt_stop": ("傾角停車", "翻倒時不一定會停"), "under_voltage_stop": ("行駛中電壓不足會停", "電壓不足時不一定會停"),
    "stop_phrase": ("行駛中喊停會停", "家人喊停時不一定會停"), "box_stop": ("看到紙箱會停", "前面有東西時不一定會停"),
    "mac_notice": ("Mac 通知", "鴨子半路停下時，Mac 可能不會跳出通知"),
    "route_and_undock": ("路線誤差與離開充電座", "現在不知道會不會過；每一趟出發前才算，沒過那一趟就不出發"),
}
BAD_REPLY = {"reachable": True, "supported": False, "why": "讀不到：duckd 的回覆格式不對。"}
_CHECK_STATE = {"ok": "ok", "not_ok": "failed", "unreadable": "unknown"}


def _text(v, n: int = 200) -> str:
    return "" if v is None else str(v)[:n]


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _dicts(v) -> list[dict]:
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _local(ms) -> str:
    """epoch 毫秒 → 鴨子的當地時間；沒有或 0（從來沒有過）回空字串。"""
    if not _num(ms):
        return ""
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(ms / 1000))
    except (ValueError, OverflowError, OSError):
        return ""


def reason_text(code) -> str:
    code = _text(code, 80)
    if code.startswith("prerequisite_"):
        return f"「{check_name(code[13:])}」不再成立，鴨子自己關掉"
    if code.startswith("stopped_"):
        return f"{REASONS.get(code[8:], code[8:])}，鴨子自己關掉"
    return REASONS.get(code, code)


def check_name(cid: str) -> str:
    return CHECKS[cid][0] if cid in CHECKS else cid


def _why(reply: dict) -> str:
    if "unknown cmd" in str(reply.get("error") or "") and reply.get("code") in (None, "unknown_command"):
        return OLD_DUCKD
    why = CODES.get(_text(reply.get("code"), 48)) or _text(reply.get("error")) or _text(reply.get("code")) or "沒有說明原因"
    names = [check_name(_text(c.get("id"), 64)) for c in _dicts(reply.get("failed"))]
    return why + ("：" + "、".join(names) if names else "")


def errand_view(e: dict, on_due: str = "") -> dict:
    return {"id": _text(e.get("id"), 64), "kind": _text(e.get("kind"), 48), "place": _text(e.get("place"), 48), "due_local": _local(e.get("due_at_ms")),
            "state": _text(e.get("state"), 48), "result": _text(e.get("result"), 48), "source": _text(e.get("source"), 48),
            "reason": reason_text(e.get("reason")), "waiting_for": reason_text(e.get("waiting_for")), "on_due": on_due,
            # 沒帶＝不用通知（用說的建立的），不能當成「沒送到」
            "notice_accepted": e["notice_accepted"] if isinstance(e.get("notice_accepted"), bool) else None}


def last_run_view(r) -> dict | None:
    """那個房間最近一趟（duckd 的 rooms[].last_run）；沒跑過、沒帶或格式不對是 None。"""
    if not isinstance(r, dict) or not isinstance(r.get("id"), str):
        return None
    return {"id": _text(r["id"], 64), "ended_local": _local(r.get("ended_at_ms")), "completed": r.get("completed") is True,
            "attended": r.get("attended") is True, "verdict": None if r.get("verdict") is None else _text(r["verdict"], 48),
            "can_smooth": r.get("can_smooth") is True}


def switch_view(sw, prerequisites) -> dict | None:
    if not isinstance(sw, dict) or not isinstance(sw.get("enabled"), bool):
        return None  # 讀不到：頁面顯示讀不到，不能當成關
    checks = []
    for c in _dicts(prerequisites):
        cid = _text(c.get("id"), 64)
        checks.append({"id": cid, "label": check_name(cid), "effect": CHECKS[cid][1] if cid in CHECKS else "",
                       # 不認得的狀態、沒說會不會擋：都往保守的那邊算
                       "state": _CHECK_STATE.get(_text(c.get("status"), 48), "unknown"), "blocks": c.get("blocks", "switch") == "switch",
                       "reason": reason_text(c.get("reason")), "checked_local": _local(c.get("confirmed_at_ms"))})
    return {"enabled": sw["enabled"], "checking": sw.get("checking") is True, "changed_local": _local(sw.get("changed_at_ms")),
            "reason": reason_text(sw.get("reason")), "checks": checks}


def status_view(reply: dict | None) -> dict:
    """duckd 的 errand-list → 頁面要的樣子；回覆的格式不對就說讀不到，不能讓頁面以為是連不上或沒有預約。"""
    try:
        return _status_view(reply)
    except (TypeError, ValueError, AttributeError, KeyError):
        return dict(BAD_REPLY)


def _status_view(reply: dict | None) -> dict:
    """duckd 不在、舊版、檔案讀不到，各自照實說；不留上一次的清單。"""
    if reply is None:
        return {"reachable": False, "supported": False, "why": "讀不到：duckd 沒在跑（或連不上它的本機控制介面）。這時鴨子不會出發。"}
    if not reply.get("ok"):
        return {"reachable": True, "supported": False, "why": _why(reply)}
    if reply.get("store_problem") == "store_unreadable":  # 這時 duckd 給的清單是空的，不代表沒有預約
        return {"reachable": True, "supported": False, "why": "讀不到：" + CODES["store_unreadable"] + "。"}
    errands = reply.get("errands")
    if not isinstance(errands, list) or not all(isinstance(e, dict) and isinstance(e.get("id"), str) for e in errands):
        return dict(BAD_REPLY)  # 少列一張預約，比說讀不到更糟
    sw = switch_view(reply.get("switch"), reply.get("prerequisites"))
    can_depart = reply.get("departure_available") is True
    rooms = {_text(r.get("place"), 48): r for r in _dicts(reply.get("rooms"))}

    def on_due(place: str) -> str:
        """照 duckd 現在回報的三件事說：開關、那個房間走順了沒、出發功能有沒有。只給人看，到時候怎麼做由 duckd 再判斷。"""
        if sw is None:
            return "unknown"
        return "depart" if sw["enabled"] and can_depart and rooms.get(place, {}).get("status") == "ok" else "remind"

    limits = reply.get("limits") if isinstance(reply.get("limits"), dict) else {}
    places = [_text(p, 48) for p in reply.get("places") or [] if isinstance(p, str)] if isinstance(reply.get("places"), list) else []
    err = reply.get("places_error")
    return {
        "reachable": True, "supported": True, "mock": reply.get("mock") is True, "now_local": _local(time.time() * 1000),
        "clock_synced": reply.get("clock_synced") is True, "can_depart": can_depart, "returns_to_dock": reply.get("returns_to_dock") is True,
        "store_reset": reply.get("store_problem") == "store_reset", "max": _num(limits.get("max_pending")),
        "places": [{"id": p, "streak": _num(rooms.get(p, {}).get("smooth_runs")), "needed": _num(rooms.get(p, {}).get("needed")), "on_due": on_due(p),
                    "last_run": last_run_view(rooms.get(p, {}).get("last_run"))} for p in places],
        "places_error": CODES.get(_text(err), _text(err)),
        "errands": [errand_view(e, on_due(_text(e.get("place"), 48))) for e in errands],
        "unattended": sw,
        "unanswered": [{"id": _text(r.get("id"), 64), "place": _text(r.get("place"), 48), "ended_local": _local(r.get("ended_at_ms"))}
                       for r in _dicts(reply.get("unanswered_runs"))],
    }


class ErrandControl:
    """預約頁的按鈕。`log(event, client, target, result, detail, **extra)` 寫變更紀錄（SettingsApp._log_try）。"""

    def __init__(self, sockets, log):
        self.sockets, self.log = sockets, log

    def _ask(self, req: dict) -> dict | None:
        return status.duckd_request(req, self.sockets, timeout=TIMEOUT_S)

    def status(self) -> dict:
        return status_view(self._ask({"cmd": "errand-list"}))

    def command(self, action: str, body: dict, client: str) -> dict:
        if action in ("errand_create", "errand_replace"):
            req = self._when_where(body)
            if action == "errand_replace":
                req["id"] = _id(body.get("id"), "id")
            r = self._send(action, req, client)
            near = any(w.get("code") == "may_miss" for w in _dicts(r.get("warnings")))
            other = [_text(w.get("code")) for w in _dicts(r.get("warnings")) if w.get("code") != "may_miss"]
            return {"errand": errand_view(r["errand"]) if isinstance(r.get("errand"), dict) else None,
                    "warnings": (["和另一張預約太近，後面那張可能會錯過"] if near else []) + other}
        if action == "errand_cancel":
            r = self._send(action, {"id": _id(body.get("id"), "id")}, client)
            return {"stopping": r.get("stopping") is True, "warning": "" if r.get("ok") else NOT_SAVED[action]}
        if action == "errand_unattended":
            return self._switch(body, client)
        if not isinstance(body.get("smooth"), bool):
            raise SaveError({"_": "smooth 要是 true（順利）或 false（不順利）"})
        r = self._send(action, {"run_id": _id(body.get("run_id"), "run_id"), "smooth": body["smooth"]}, client)
        return {"place": _text(r.get("place"), 48), "streak": _num(r.get("smooth_runs"))}

    def _switch(self, body: dict, client: str) -> dict:
        on = body.get("enabled")
        if not isinstance(on, bool):
            raise SaveError({"_": "enabled 要是 true 或 false"})
        if on:
            ack = body.get("acknowledged", [])
            if not isinstance(ack, list) or not all(isinstance(a, str) for a in ack):
                raise SaveError({"_": "acknowledged 要是前提代號的清單"})
            now = self.status()
            sw = now.get("unattended")
            if sw is None:  # 不知道有哪些項目沒成立，就沒辦法先給使用者看後果：不送
                why = now.get("why") or "讀不到「沒人在場」開關的狀態"
                self.log("errand_unattended", client, {"enabled": True}, "not_sent", why)
                raise SaveError({"_": f"沒有打開：{why}"}, code="unavailable")
            bad = [c for c in sw["checks"] if c["state"] != "ok"]
            # 有會擋的就直接送，讓 duckd 拒絕並說原因；只剩可以開的，要先看過後果
            if bad and not any(c["blocks"] for c in bad) and any(c["id"] not in ack for c in bad):
                err = SaveError({"_": "有項目沒成立，請先看後果，再按一次打開"}, code="try_failed")
                err.extra = {"cause": "needs_ack", "unattended": sw}
                raise err
        r = self._send("errand_unattended", {"enabled": on}, client)
        return {"enabled": on, "warning": "" if r.get("ok") else NOT_SAVED["errand_unattended"]}

    @staticmethod
    def _when_where(body: dict) -> dict:
        """只看寫法。有沒有這個地點、時間能不能用，由 duckd 判斷。"""
        place, date, clock = body.get("place"), body.get("date"), body.get("time")
        if not isinstance(place, str) or not _PLACE.fullmatch(place):
            raise SaveError({"_": "請從清單裡選一個地點"})
        if not (isinstance(date, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date) and isinstance(clock, str) and re.fullmatch(r"[0-9]{2}:[0-9]{2}", clock)):
            raise SaveError({"_": "請選日期和時間"})
        return {"place": place, "date": date, "time": clock}

    def _send(self, action: str, req: dict, client: str) -> dict:
        reply = self._ask({"cmd": CMDS[action], **req})
        if reply is None:
            self.log(action, client, req, "unknown", "沒有收到 duckd 的回覆")
            raise SaveError({"_": "沒有收到 duckd 的回覆，不知道有沒有成功。請看頁面上的實際狀態；讀不到時表示 duckd 沒在跑。"}, code="unavailable")
        if not reply.get("ok"):
            why, code = _why(reply), _text(reply.get("code"), 48)
            if code == "store_write_failed" and action in NOT_SAVED and not req.get("enabled"):
                self.log(action, client, req, "not_saved", NOT_SAVED[action], cause=code)
                return reply  # 已經照做了，不能說成 duckd 沒有接受
            self.log(action, client, req, "rejected", why, cause=code or None)
            err = SaveError({"_": why}, code="try_failed")
            err.extra = {"cause": code}
            raise err
        new = reply.get("errand") if isinstance(reply.get("errand"), dict) else {}
        self.log(action, client, req, "ok", errand=_text(new.get("id"), 64) or None)
        return reply


def _id(v, name: str) -> str:
    if not isinstance(v, str) or not _ID.fullmatch(v):
        raise SaveError({"_": f"{name} 不是合格的代號"})
    return v
