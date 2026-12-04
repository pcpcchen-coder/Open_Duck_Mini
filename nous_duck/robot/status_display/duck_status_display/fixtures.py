"""**fixture（假資料）**：離線渲染與測試用的幾種典型狀況。不是實機讀到的數字。

duckd 的回覆照 `duckd/localctl.py` 的 `status`／`walk-status` 格式（2026-12-04 的 v2）；IP 用文件專用網段 192.0.2.x（RFC 5737）。
"""
from __future__ import annotations

import copy

from .sources import Snapshot

WALL = 1796400000.0  # 固定時間，畫面才穩定（位移 0）

_ENGAGED = {
    "ok": True, "connected": True, "engaged": True,
    "state": {"mock": False, "mode": "idle", "faults": [], "presence": "listening",
              "battery": {"voltage_v": 7.9, "source": "servo_bus", "charging": None},
              "temperature_c": {"servo_max": 41, "cpu": 52.3}},
    "hold_watch": {"state": "active"}, "bus_lent": None,
}
_WALK_IDLE = {"ok": True, "state": "idle"}
_PI_OK = {"cpu_temp_c": 52.3, "throttled": {"known": True, "value": 0, "undervolt_now": False, "undervolt_ever": False,
                                             "throttle_now": False, "throttle_ever": False},
          "wifi": {"iface": "wlan0", "level_dbm": -55}, "ip": "192.0.2.53"}


def _snap(duckd=_ENGAGED, walk=_WALK_IDLE, **pi) -> Snapshot:
    values = {**copy.deepcopy(_PI_OK), **pi}
    return Snapshot(wall=WALL, duckd=copy.deepcopy(duckd), walk=copy.deepcopy(walk), **values)


def _relaxed() -> dict:
    d = copy.deepcopy(_ENGAGED)
    d["engaged"] = False
    d["state"]["battery"] = {"source": "none", "charging": None}
    d["state"]["temperature_c"] = {"cpu": 48.0}
    d["state"]["presence"] = "idle"
    d["hold_watch"] = {"state": "relaxed"}
    return d


def _low_voltage() -> dict:
    d = copy.deepcopy(_ENGAGED)
    d["state"]["battery"]["voltage_v"] = 6.4
    d["state"]["temperature_c"]["servo_max"] = 58
    return d


def _estop() -> dict:
    d = copy.deepcopy(_ENGAGED)
    d["state"]["mode"] = "estop"
    d["state"]["faults"] = ["servo_comm", "estop_latched"]
    return d


def _walking() -> dict:
    """走路中：匯流排借給步態 host，duckd 沒有舵機讀值（ADR-0022 §2.1）。"""
    d = _relaxed()
    d["bus_lent"] = {"holder": "步態 host", "pid": 0, "kind": "gait"}
    d["hold_watch"] = {"state": "off"}
    return d


def snapshots() -> dict[str, Snapshot]:
    """名稱 → Snapshot。"""
    return {
        "normal": _snap(),
        "head_relaxed": _snap(duckd=_relaxed()),
        "duckd_down": Snapshot(wall=WALL, duckd=None, walk=None, duckd_down_s=45.0, **copy.deepcopy(_PI_OK)),
        "low_voltage": _snap(duckd=_low_voltage()),
        "estop": _snap(duckd=_estop()),
        "pi_undervolt": _snap(cpu_temp_c=81.0, throttled={"known": True, "value": 0x50005, "undervolt_now": True,
                                                            "undervolt_ever": True, "throttle_now": True, "throttle_ever": True}),
        "walking": _snap(duckd=_walking(), walk={"ok": True, "state": "walking"}),
        "no_wifi_no_throttle_info": _snap(duckd=_relaxed(), wifi=None, ip=None, throttled={"known": False}),
    }
