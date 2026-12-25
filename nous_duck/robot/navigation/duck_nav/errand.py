"""叫人起床的導航端（ADR-0035 批 5）：把一趟任務的結果分成 duckd 用得到的代碼。純函式。

duckd 跑兩次 `tapgo run --errand`：去一次、回一次；中間在哪裡叫人看 `call`，叫幾次、聽回答、要不要回去都是 duckd 的事。
沒給 `--errand` 時完全不用這個模組。驗證層級：單元測試＋假 duckd＋平面模擬，沒有上 Pi、沒有實機。
"""

from __future__ import annotations

import math

from .geometry import point_in_rect
from .planner import topo_route

#: 無人模式固定的速度（ADR-0035 §4.1）：不能調快，也不能調慢（走慢不確定度長得更快）
SPEED = 0.06
TURN_RATE = 0.29
#: 停在目的地房間的門口這麼近（m，離門中心）才在門口叫。門前站位 0.5 m，前面有箱子時會再退一點
AT_DOOR_M = 0.95
#: 離房間邊界要有這麼多才說「已經在房間裡」：位置不確定度的 2 倍，至少 0.10 m（假設值）
IN_ROOM_SIGMAS, IN_ROOM_MIN_M = 2.0, 0.10
#: 被人停下：不叫、不回去
HUMAN_STOP = ("local_voice", "operator_preempted", "console_override", "console_gone")
CODES = {
    "go": ("arrived", "room_reached", "door_closed", "room_unreachable", "not_reached", "not_started", "stopped"),
    "return": ("docked", "dock_unconfirmed", "return_failed", "not_started", "stopped"),
}


def _goal_room(duck_map, goal_xy):
    """目標點在哪一間：照地點自己記的房間；沒有記的，只能落在一間的外接長方形裡。分不清是 None。"""
    named = {p.room for p in duck_map.places.values() if math.hypot(p.x - goal_xy[0], p.y - goal_xy[1]) < 0.01}
    rooms = [r for r in duck_map.rooms.values() if (r.id in named if named else point_in_rect(*goal_xy, r.rect))]
    return rooms[0] if len(rooms) == 1 else None


def room_door(duck_map, pose, goal_xy):
    """站在目的地房間門外：回傳那扇門；已經在房間裡、還隔著別的門、離門太遠都是 None。

    房間重疊時同 `in_goal_room`：目標或人在的地方分不清是哪一間就是 None，免得在別間的門口叫人。"""
    goal = None if pose is None else _goal_room(duck_map, goal_xy)
    inside = [] if goal is None else [r.id for r in duck_map.rooms.values() if point_in_rect(pose.x, pose.y, r.rect)]
    if len(inside) != 1 or inside[0] == goal.id:
        return None
    here, goal = inside[0], goal.id
    route = topo_route(duck_map, here, goal) or []
    if len(route) != 1:
        return None
    d = route[0]
    return d if math.hypot(pose.x - d.center[0], pose.y - d.center[1]) <= AT_DOOR_M else None


def in_goal_room(duck_map, pose, goal_xy, sigma: float) -> bool:
    """確定已經在目的地房間裡（把位置不確定度算進去）。靠近門口、靠牆而不確定的都不算。

    地圖只有每個房間的外接長方形，L 形的房間會和別間重疊（`vacuum_import`）。所以人在的地方要離**別間**的長方形也夠遠。
    分不清就不算，免得在別的房間叫人。"""
    goal = None if pose is None else _goal_room(duck_map, goal_xy)
    if goal is None:
        return False
    keep, (x0, y0, x1, y1) = max(IN_ROOM_SIGMAS * sigma, IN_ROOM_MIN_M), goal.rect
    return (min(pose.x - x0, x1 - pose.x, pose.y - y0, y1 - pose.y) >= keep
            and not any(point_in_rect(pose.x, pose.y, r.rect, keep) for r in duck_map.rooms.values() if r is not goal))


def _cannot_enter(reason, cause, data) -> bool:
    """因為「過不去」或「看不清楚」停下（不是安全、硬體、定位的原因）。"""
    if reason == "door_closed":
        return True
    if reason == "blocked":  # 履帶卡住也是 blocked，那不是門的事
        return cause in (None, "front_obstacle") and data.get("detail") != "gait_did_not_start"
    # 頭停放、放鬆（data.blocked）是頭不能用，不是門口看不清楚
    return reason == "lost" and cause == "vision_unavailable" and not data.get("blocked")


def summarize(leg: str, *, started: bool, ok: bool, reason=None, cause=None, data: dict | None = None,
              duck_map=None, pose=None, trusted: bool = False, goal_xy=None, near: str | None = None, sigma: float = math.inf) -> dict:
    """一趟的結果 → `{leg, code, call, door, near}`。`trusted`：停下時的位置還可信（不確定度在上限內）；`sigma`：那時的位置不確定度（m）。"""
    data = data or {}
    out = {"leg": leg, "code": None, "call": "none", "door": None, "near": near if trusted else None}
    if cause in HUMAN_STOP:
        out["code"] = "stopped"
    elif not started:
        out["code"] = "not_started"
    elif leg == "return":
        unconfirmed = reason == "dock_failed" and data.get("reached_contact") is True
        out["code"] = "docked" if ok else "dock_unconfirmed" if unconfirmed else "return_failed"
    elif ok:
        out.update(code="arrived", call="inside")
    elif reason == "blocked" and trusted and _cannot_enter(reason, cause, data) and in_goal_room(duck_map, pose, goal_xy, sigma):
        out.update(code="room_reached", call="inside")  # 進了房間，被擋在目標前：就地叫（使用者 2026-12-25）
    else:
        door = room_door(duck_map, pose, goal_xy) if trusted and _cannot_enter(reason, cause, data) else None
        if door is None:
            out["code"] = "not_reached"
        else:
            view = data.get("door_view") or {}
            # `above`：抬頭看到門口上方是通的（預設不看）。只能用來否定「門關著」
            closed = reason == "door_closed" and view.get("face") == "flat" and view.get("above") != "open"
            out.update(code="door_closed" if closed else "room_unreachable", call="at_door", door=door.id)
    return out
