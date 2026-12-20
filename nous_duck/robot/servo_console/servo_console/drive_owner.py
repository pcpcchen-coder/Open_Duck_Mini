"""開車擁有權（來源與優先序）：ADR-0028 §2.3 第 3 點、§5 第 1 項。

規則照 duckd/duckd/tracks.py 的 `TrackDrive`（A 線 #258，2026-12-20 合併；「人優先、導航讓」使用者 2026-12-20 確認）：
- `source`：operator（控制台、duckd-ctl）優先序 2 ＞ mission（導航）1；沒帶＝operator。
- 擁有權（租約）到指令期限＋`LEASE_GRACE_S`；轉向進行中一直屬於發起的來源。
- 低優先來源碰到高優先擁有者：drive-cmd／drive-turn／drive-stop 回 `{ok:false, reason:"preempted", owner}`，沒有效果。
- 高優先接手低優先：低優先的轉向以 `preempted` 結束。
- 緊急停止不看來源；operator 的停止一律有效。
- 人停車後的保留期（duckd #263）：operator 的 drive-stop 之後擁有權留在 operator 身上 `STOP_HOLD_S`（`hold: "stop"`），
  停穩關扭力時從那一刻重算；這段時間 mission 的 drive-start／drive-cmd／drive-turn 回 preempted，
  mission 收尾的 drive-stop 回 ok（不動保留期、不算被搶）。mission 的停止沒有保留期；緊急停止清掉擁有者。
  drive-start 也看擁有權；drive-cmd／drive-turn 先看擁有權再看 ready。`last_stop {source, why, t}` 記上一次停止。

目前**只有假 duckd（fake_duckd.py）用這份**；duckd 的 TrackDrive 是同樣規則的另一份實作。
兩份由 `tests/test_fake_duckd_matches_duckd.py` 的仲裁比對測試（同一串指令餵兩邊，比 ok／reason／owner／turn.result）
防止走偏。提案：A 線之後讓 TrackDrive 直接用這個類別，只留一份（要 A 線同意，J 線不改 duckd/）。
"""
from __future__ import annotations

SOURCES = {"operator": 2, "mission": 1}
DEFAULT_SOURCE = "operator"
#: 擁有權在指令期限之後再留這麼久（duckd/tracks.py 的 LEASE_GRACE_S）
LEASE_GRACE_S = 0.5
#: 人按停止之後擁有權再留在人身上這麼久（duckd/tracks.py 的 STOP_HOLD_S）
STOP_HOLD_S = 3.0


class DriveOwnership:
    """一台車的擁有權狀態。`core` 是 `TrackCore`（看轉向、被接手時結束轉向）。"""

    def __init__(self, core) -> None:
        self.core = core
        self.last_stop: dict | None = None  # {source, why, t}；drive-start 不清（和 duckd 一樣）
        self.reset()

    def reset(self) -> None:
        """drive-start 時重來（duckd 的 `_reset_session`）。"""
        self.owner: dict | None = None  # {source, since, until, turn_id, hold}
        self.preempted_count = 0
        self.last_preempted: dict | None = None

    def clear(self) -> None:
        """停止、緊急停止、關扭力：沒有擁有者。"""
        self.owner = None

    @staticmethod
    def check_source(source) -> str | None:
        return None if source in SOURCES else f"source 要是 {'／'.join(SOURCES)}（沒帶當 {DEFAULT_SOURCE}）"

    def active(self, now: float) -> dict | None:
        o = self.owner
        if o is None:
            return None
        t = self.core.turn
        if now < o["until"] or (o.get("turn_id") and t is not None and t.active and t.turn_id == o["turn_id"]):
            return o
        return None

    def view(self, now: float) -> dict | None:
        o = self.active(now)
        if o is None:
            return None
        return {"source": o["source"], "since_s": round(now - o["since"], 3),
                "until_s": round(max(0.0, o["until"] - now), 3), "turn_id": o.get("turn_id"),
                "hold": o.get("hold")}  # "stop"＝人停車後的保留期，沒有在開車

    def preempted(self, source: str, now: float) -> dict:
        o = self.active(now)
        self.last_preempted = {"source": source, "by": o["source"] if o else None, "t": round(now, 3)}
        self.preempted_count += 1
        return {"ok": False, "reason": "preempted", "owner": self.view(now),
                "error": f"{o['source'] if o else '?'} 正在開車（優先序比 {source} 高），這筆指令沒有效果"}

    def blocked(self, source: str, now: float) -> bool:
        o = self.active(now)
        return o is not None and SOURCES[o["source"]] > SOURCES[source]

    def outranked(self, source: str, now: float) -> dict | None:
        """有比 source 優先的擁有者（包括停止後的保留期）：回 preempted（記一次），否則 None。"""
        return self.preempted(source, now) if self.blocked(source, now) else None

    def stop(self, source: str, why: str, now: float) -> dict | None:
        """drive-stop 的擁有權部分。回 dict＝這筆停止沒有效果（呼叫端補上 state 照回）；None＝照常停車。"""
        o = self.active(now)
        if o is not None and SOURCES[o["source"]] > SOURCES[source]:
            if o.get("hold") == "stop":  # 人已經停了：導航收尾的停止照樣成功，不動保留期
                return {"ok": True, "owner": self.view(now)}
            return self.preempted(source, now)
        self.owner = ({"source": source, "since": now, "until": now + STOP_HOLD_S, "turn_id": None, "hold": "stop"}
                      if SOURCES[source] == max(SOURCES.values()) else None)
        self.last_stop = {"source": source, "why": why, "t": round(now, 3)}
        return None

    def estop(self, reason: str, now: float) -> None:
        self.owner = None
        self.last_stop = {"source": None, "why": f"estop: {reason}", "t": round(now, 3)}

    def torque_off(self, now: float | None = None) -> None:
        """關扭力：人停車的保留期留著（停穩那一刻重算，`now` 是 None 時不重算），其他情況沒有擁有者。"""
        o = self.owner
        if o is not None and o.get("hold") == "stop":
            if now is not None:
                o["until"] = max(o["until"], now + STOP_HOLD_S)
        else:
            self.owner = None

    def claim(self, source: str, now: float, until: float, turn_id: str | None = None) -> dict | None:
        """取得或延長擁有權；被擋住時回 preempted（呼叫端照回、不動車）。高優先接手時結束低優先的轉向。"""
        o = self.active(now)
        if self.blocked(source, now):
            return self.preempted(source, now)
        if o is not None and o["source"] != source:
            t = self.core.turn
            if t is not None and t.active and o.get("turn_id") == t.turn_id:
                self.core.stop_command(now, "preempted")
        since = o["since"] if o is not None and o["source"] == source else now
        self.owner = {"source": source, "since": since, "until": until, "turn_id": turn_id}
        return None

    def heartbeat_ended(self, turn_id: str) -> bool:
        """同一個 turn_id 的心跳，但轉向已經結束或不再屬於它：只回結果，不能搶回來（duckd 的 turn()）。"""
        t = self.core.turn
        return not t.active or self.owner is None or self.owner.get("turn_id") != turn_id
