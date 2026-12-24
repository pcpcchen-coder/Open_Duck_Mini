"""委託單給設定頁看的樣子（E 線提案，2026-12-24）：代碼 → 回覆的 `reason`／`cause` 與中文說明。

規則只有一條：`reason`／`cause` 是代碼（和 duck-link 同一組），`detail`／`error`／`label`／`effect` 是給人看的中文。
中文裡不放姓名、座標、地圖路徑。沒有列到的代碼就照代碼顯示，不猜意思。
"""
from __future__ import annotations

import time

from .errands import ENDED, ErrandError

#: 拒絕：代碼 → (reason, 有沒有 cause, 中文)。reason 用 duck-link 的 `$defs/reason`
ERRORS = {
    "errand_duplicate": ("not_allowed", True, "同一個地點、同一分鐘已經有一張預約"),
    "errand_full": ("not_allowed", True, "預約滿了，要先取消幾張"),
    "errand_clock_unsynced": ("not_allowed", True, "鴨子還不知道現在幾點，等一下再設"),
    "errand_too_far": ("out_of_range", True, "太久以後了，最遠只能設 30 天內"),
    "errand_past": ("out_of_range", True, "那個時間已經過了"),
    "errand_unknown": ("unknown_name", True, "找不到那張預約"),
    "errand_closed": ("unknown_name", True, "那張預約已經結束，或正在執行，不能改"),
    "unknown_place": ("unknown_name", False, "地圖上沒有這個地點"),
    "invalid": ("invalid", False, "指令的內容不對"),
    "invalid_time": ("invalid", False, "日期或時間的格式不對"),
    "blocked": ("not_allowed", True, "還有會擋的前提沒成立，不能打開"),
    "needs_ack": ("not_allowed", True, "有沒成立的項目還沒看過後果"),
    "run_unknown": ("unknown_name", True, "找不到那一趟"),
    "run_not_completed": ("not_allowed", True, "那一趟沒有走完，不能算順利"),
    "run_unattended": ("not_allowed", True, "那一趟沒有人在場看，不能算順利"),
    "run_not_latest": ("not_allowed", True, "只能改那個房間最近的一趟"),
    "places_off": ("unsupported", True, "鴨子沒有打開地點清單"),
    "places_loading": ("internal", True, "鴨子正在讀地圖上的地點，等一下再試"),
    "map_unreadable": ("internal", True, "鴨子讀不到地圖"),
    "store_unreadable": ("internal", True, "鴨子讀不到預約檔案，先不收預約也不出發"),
    "store_write_failed": ("internal", True, "鴨子寫不進檔案，可能是空間滿了"),
}

#: 結束或等待的原因、總開關關掉的原因、前提沒成立的原因
DETAILS = {
    "unattended_off": "「沒人在場」的總開關關著，只提醒", "room_not_ready": "這個房間還沒連續走順 5 趟，只提醒",
    "prerequisites_not_met": "出發前重查，有前提不成立，只提醒", "departure_not_available": "這一版還不會自己出發，只提醒",
    "nous_disconnected": "鴨子連不上 Nous", "busy": "前一趟還沒結束", "switch_checking": "鴨子剛重開，還在重查前提",
    "clock_unsynced": "鴨子還沒對時", "window_passed": "過了預定時間 10 分鐘，不補跑",
    "duckd_restarted": "鴨子的程式中途重開，不重跑", "replaced": "改成另一張了", "cancelled": "取消了",
    "store_write_failed": "寫不進檔案，沒有出發", "low_voltage": "電壓太低", "estop": "緊急停止中",
    "tilt": "車身傾斜，停車了", "tilt_unknown": "讀不到傾角", "drive_mismatch": "履帶卡住或沒出力",
    "settings_page": "在設定頁關掉的",
    "stopped_tilt": "途中車身傾斜，自動關掉", "stopped_tilt_unknown": "途中讀不到傾角，自動關掉",
    "stopped_drive_mismatch": "途中履帶卡住，自動關掉",
    "not_verified": "還沒有在鴨子上做過驗證", "records_unreadable": "驗證紀錄讀不到", "record_invalid": "驗證紀錄的內容不對",
    "test_version_changed": "停車的程式改過，要重新驗證", "parameters_changed": "相關參數改過，要重新驗證",
    "parameters_unknown": "鴨子還讀不到這一項的參數", "live_state_unknown": "讀不到現在的狀態",
    "pi_power_unknown": "讀不到 Pi 的供電狀態", "not_reported": "鴨子還不知道 Mac 通知能不能用",
    "checked_each_trip": "每一趟出發前才會檢查", "stays_in_room": "叫完會留在房間，要有人帶它回去",
}

#: 前提：代號 → (名稱, 沒成立時的後果)
CHECKS = {
    "tilt_stop": ("傾斜停車已校正", "不知道翻倒時會不會停車"),
    "under_voltage_stop": ("行駛中供電不足會停車", "不知道供電掉下去時會不會停車"),
    "stop_phrase": ("停止句聽得到", "家人喊停時可能不會停"),
    "box_stop": ("前面有箱子會停", "可能撞到前面的東西"),
    "mac_notice": ("Mac 會跳通知", "鴨子半路停下時，你可能收不到通知"),
    "route_and_undock": ("走得到，也出得了充電座", "可能到時間才發現走不到而不出發"),
}
_STATUS = {"ok": "ok", "not_ok": "failed", "unreadable": "unknown"}


def detail(code: str | None) -> str | None:
    if code is None:
        return None
    if code.startswith("prerequisite_"):
        name = CHECKS.get(code.removeprefix("prerequisite_"))
        return f"「{name[0]}」不成立，自動關掉" if name else code
    return DETAILS.get(code, code)


def error(exc: ErrandError) -> dict:
    reason, has_cause, text = ERRORS.get(exc.code, ("internal", True, exc.detail))
    return {"ok": False, "error": text, "reason": reason, **({"cause": exc.code} if has_cause else {}), **exc.extra}


def _reason(code: str | None) -> dict:
    return {} if code is None else {"reason": code, "detail": detail(code)}


def local_text(ms: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ms / 1000))


def errand(e: dict, on_due: str, waiting: str | None = None) -> dict:
    out = {k: e[k] for k in ("id", "kind", "place", "due_at_ms", "state", "source")}
    out["due_local"] = local_text(e["due_at_ms"])
    if "notice_accepted" in e:
        out["notice_accepted"] = e["notice_accepted"]
    if e["state"] == ENDED:
        out.update(outcome=e["result"], ended_at_ms=e["ended_at_ms"], **_reason(e.get("reason")))
    else:
        out.update(on_due=on_due, **_reason(waiting))
    return out


def check(item: dict) -> dict:
    label, effect = CHECKS[item["id"]]
    return {"id": item["id"], "label": label, "effect": effect, "state": _STATUS[item["status"]],
            "blocks": item["blocks"] == "switch", "checked_at_ms": item["confirmed_at_ms"], **_reason(item["reason"])}


def unattended(switch: dict, items: list[dict]) -> dict:
    return {"enabled": switch["enabled"], "checking": switch["checking"], "changed_at_ms": switch["changed_at_ms"],
            **_reason(switch["reason"]), "checks": [check(i) for i in items]}


def trip(r: dict, latest: bool) -> dict:
    return {"id": r["id"], "place": r["place"], "ended_at_ms": r["ended_at_ms"], "outcome": "completed" if r["completed"] else "failed",
            "answer": r["verdict"], "can_smooth": r["completed"] and r["attended"], "can_change": latest or r["verdict"] is None,
            **_reason(r.get("reason"))}
