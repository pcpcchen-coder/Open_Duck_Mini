"""走路時的匯流排交接，duckd 這一端（ADR-0022）。

狀態：idle → preparing（頭回正）→ launching（放開匯流排、啟動步態 host、等第一則 status）→ walking
→ finishing（送 finish、等程序結束）→ reclaiming（等序列埠空出來、重新接手頭與腿）→ idle。
任何一步出錯都走 reclaiming；收回失敗就停在 failed 並照實回報（這時扭力可能還開著、沒人監看）。

指令來源可以換（ADR-0022 §2.4）：這裡只有 `forward_walk()`，不管意圖從哪裡來。
驗證層級：**單元測試（假程序、假通道、MockBody）**，沒有連過真的舵機。
"""
from __future__ import annotations

import logging
import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable

from . import gait_link
from .body import EngageError
from .limits import HEAD_JOINTS

log = logging.getLogger("duckd.walk")

HEAD_CENTER_TOL = math.radians(2.0)
PREPARE_TIMEOUT_S = 6.0  # 頭回正最多等這麼久（30°/s，最遠約 160° 的極端情況也來得及）
LAUNCH_TIMEOUT_S = 25.0  # 上游 import＋start()（約 2～3 s）＋ONNX 載入；第一則 status 要在這之內到
FINISH_TIMEOUT_S = 6.0
KILL_AFTER_S = 1.0
PORT_FREE_TIMEOUT_S = 3.0


def read_throttled() -> int | None:
    """`vcgencmd get_throttled` → 整數；讀不到（不是 Pi、沒有 vcgencmd）回 None。"""
    try:
        out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"throttled=(0x[0-9a-fA-F]+)", out)
    return int(m.group(1), 16) if m else None


def default_spawn(run_dir: Path, python: str | None = None, extra: list[str] | None = None):
    """真的啟動步態 host（runtime-venv 的 python）。回傳 Popen。"""
    py = python or str(Path.home() / "duck" / "runtime-venv" / "bin" / "python")
    cwd = Path(__file__).resolve().parents[1]
    return subprocess.Popen([py, "-m", "duckd.gait_host_main", "--run-dir", str(run_dir), *(extra or [])], cwd=str(cwd))


class WalkSession:
    def __init__(self, core, run_dir: Path, *, spawn: Callable[[], object] | None = None,
                 endpoint_factory: Callable[[], object] | None = None, throttled: Callable[[], int | None] = read_throttled,
                 port_free: Callable[[], bool] | None = None):
        self.core = core
        self.run_dir = Path(run_dir)
        self.fake = False  # walk-start --fake：步態 host 用假硬體（不碰舵機），只驗證交接
        self._spawn = spawn or (lambda: default_spawn(self.run_dir, extra=["--fake"] if self.fake else None))
        self._endpoint_factory = endpoint_factory or (lambda: gait_link.duckd_endpoint(self.run_dir))
        self._throttled = throttled
        self._port_free = port_free or (lambda: True)
        self.state = "idle"
        self.reason = ""
        self.since: float | None = None
        self.suspended = False
        self.proc = None
        self.endpoint = None
        self.last_status: dict | None = None
        self.last_status_at: float | None = None
        self.bye: dict | None = None
        self.result: dict | None = None
        self.events: list[dict] = []
        self._lease_at = -math.inf
        self._killing_at: float | None = None
        self._deadline: float | None = None

    # ---------------------------------------------------------- 入口（本機 duckd-ctl）
    def start(self, now: float, suspended: bool = False, fake: bool = False) -> dict:
        c = self.core
        with c.lock:
            if self.state not in ("idle", "failed"):
                return {"ok": False, "error": f"走路交接正在進行（{self.state}）"}
            why = self._preconditions(suspended)
            if why:
                return {"ok": False, "error": why}
            self.suspended, self.fake, self.bye, self.last_status, self.result = suspended, fake, None, None, None
            c._cancel_gesture("interrupted")
            c._end_tracking()
            c._clear_hold("release")
            c.presence_motion = False
            c.arbiter.local_head_goal({n: 0.0 for n in HEAD_JOINTS})  # ADR-0016：走路時頭回正
            self._enter("preparing", now, PREPARE_TIMEOUT_S, "頭回正")
            return {"ok": True, "state": self.state, "suspended": suspended, "fake": fake}

    def forward_walk(self, vx: float, vy: float, yaw: float, ttl_ms: int, now: float) -> dict:
        """把一筆走路意圖轉給步態 host。來源（walk-cmd、之後的按鈕或 Nous）不管；夾限都在步態 host 的仲裁器。"""
        if self.state != "walking":
            return {"ok": False, "error": f"不在走路狀態（{self.state}）"}
        try:
            msg = gait_link.validate({"kind": "walk", "vx": vx, "vy": vy, "yaw": yaw, "ttl_ms": int(ttl_ms)}, gait_link.TO_HOST)
        except gait_link.LinkError as exc:
            return {"ok": False, "error": str(exc)}
        sent = self.endpoint.send(msg)
        return {"ok": sent, **({} if sent else {"error": "送不到步態 host"})}

    def send_simple(self, kind: str, now: float, reason: str = "") -> dict:
        if self.state != "walking":
            return {"ok": False, "error": f"不在走路狀態（{self.state}）"}
        sent = self.endpoint.send({"kind": kind, **({"reason": reason} if reason else {})})
        return {"ok": sent}

    def forward_estop(self, reason: str, now: float) -> bool:
        """duckd 本機的緊急停止（duckd-ctl estop、SIGUSR1）轉給步態 host：速度歸零、暫停、扭力保持、鎖住。"""
        if self.state not in ("launching", "walking", "finishing") or self.endpoint is None:
            return False
        self._event(now, "estop", reason)
        return self.endpoint.send({"kind": "estop", "reason": reason})

    def finish(self, now: float, reason: str = "walk-stop") -> dict:
        with self.core.lock:
            if self.state == "walking":
                self.endpoint.send({"kind": "finish", "reason": reason})
                self._enter("finishing", now, FINISH_TIMEOUT_S, reason)
                return {"ok": True, "state": self.state}
            if self.state in ("preparing",):
                self._reclaim_now(now, "取消（還沒放開匯流排）")
                return {"ok": True, "state": self.state}
            return {"ok": False, "error": f"沒有在走路（{self.state}）"}

    def status(self) -> dict:
        p = self.proc
        return {"state": self.state, "reason": self.reason, "since": self.since, "suspended": self.suspended, "fake": self.fake,
                "pid": getattr(p, "pid", None), "gait": self.last_status, "bye": self.bye, "result": self.result,
                "events": self.events[-10:]}

    # ---------------------------------------------------------- 每圈（core.tick 呼叫）
    def step(self, now: float) -> None:
        if self.state in ("idle", "failed"):
            return
        c = self.core
        if self.state == "preparing":
            head = c.reading.head or {}
            centered = head and all(abs(head.get(n, 0.0)) < HEAD_CENTER_TOL for n in HEAD_JOINTS) and c.arbiter.head_settled()
            if centered:
                self._handoff(now)
            elif now >= self._deadline:
                self._finish_reclaim(now, failed=False, why="頭回正逾時，沒有放開匯流排")
            return
        self._pump(now)
        if self.state in ("launching", "walking", "finishing"):
            exited = self.proc is not None and self.proc.poll() is not None
            if exited:
                normal = self.bye is not None and self.state == "finishing"
                self._begin_reclaim(now, "步態 host 正常結束" if normal else f"步態 host 結束了（exit {self.proc.poll()}）")
                return
            if now - self._lease_at >= gait_link.PERIOD_S:
                self._lease_at = now
                self.endpoint.send({"kind": "lease"})
            if self.state == "launching" and self.last_status is not None:
                self._enter("walking", now, None, "步態 host 已就緒（暫停中）")
            stale = self.last_status_at is not None and now - self.last_status_at > gait_link.LEASE_S
            if self._killing_at is None and (
                    (self.state == "walking" and stale) or (self._deadline is not None and now >= self._deadline)):
                why = "0.5 s 沒有收到步態 host 的狀態" if stale else f"{self.state} 逾時"
                self._kill(now, why)
            if self._killing_at is not None and now - self._killing_at >= KILL_AFTER_S and self.proc.poll() is None:
                self._event(now, "kill", "SIGTERM 之後還在，送 SIGKILL")
                self.proc.kill()
            return
        if self.state == "reclaiming":
            if self._port_free():
                self._finish_reclaim(now)
            elif now >= self._deadline:
                self._finish_reclaim(now, failed=True, why="序列埠一直沒有空出來（步態 host 可能還開著）")

    # ---------------------------------------------------------- 內部
    def _preconditions(self, suspended: bool) -> str | None:
        c, a, r = self.core, self.core.arbiter, self.core.reading
        if c.posture is None:
            return "duckd 沒有用 --legs 啟動：走路要 duckd 管腿"
        if c.bus_lent is not None:
            return f"匯流排借給{c.bus_lent['holder']}中"
        if not (c.engaged and r.legs_engaged):
            return "頭與腿都要先由 duckd 接手（duckd-ctl engage、engage-legs）"
        if a.estop_reason:
            return f"緊急停止鎖定中：{a.estop_reason}"
        if a.fallen:
            return "標記為跌倒，要先本機 reset-fallen"
        if r.block:
            return f"{r.block[0]}：{r.block[1]}"
        if not suspended and c.posture.state != "standing":
            return f"要先站好（姿勢是 {c.posture.state}）；架高試跑用 --suspended"
        if not getattr(c.body, "mock", False):
            t = self._throttled()
            if t is None:
                return "讀不到 vcgencmd get_throttled：不知道 Pi 有沒有欠壓或降頻，不開始"
            if t & 0xF:  # 0x1 欠壓、0x2 降頻上限、0x4 降頻、0x8 過熱上限：「現在」有任何一項就不開始
                return f"Pi 現在有欠壓或降頻（throttled=0x{t:x}）"
        return None

    def _enter(self, state: str, now: float, timeout: float | None, reason: str) -> None:
        self.state, self.since, self.reason = state, round(now, 2), reason
        self._deadline = None if timeout is None else now + timeout
        self._event(now, state, reason)

    def _event(self, now: float, kind: str, detail: str) -> None:
        self.events.append({"t": round(now, 2), "kind": kind, "detail": detail})
        log.info("走路交接 %s：%s", kind, detail)

    def _handoff(self, now: float) -> None:
        c = self.core
        with c.lock:
            # 放開匯流排但扭力保持（頭在 0、腿站姿），借給步態 host；借出期間 duckd 不接手（ADR-0022 §2.1）
            if c.posture is not None:
                c.posture_stop(now, "walk handoff")
            c.bus_lent = {"holder": "步態 host", "pid": 0, "kind": "gait", "since": round(now, 2), "was_engaged": True,
                          "paused_checks": []}
            c.body.release(relax=False)
            c.arbiter.disable_head()
            c.parked_since = None
            c.hold_watch.update(state="lent", reason="walk", since=round(now, 2))
            c.reading = c.body.read(now)
        try:
            self.endpoint = self._endpoint_factory()
            self.proc = self._spawn()
        except Exception as exc:  # noqa: BLE001
            self._event(now, "spawn_failed", str(exc)[:160])
            self._begin_reclaim(now, f"啟動步態 host 失敗：{exc}"[:160])
            return
        c.bus_lent["pid"] = getattr(self.proc, "pid", 0) or 0
        self._enter("launching", now, LAUNCH_TIMEOUT_S, f"步態 host PID {c.bus_lent['pid']}")

    def _pump(self, now: float) -> None:
        if self.endpoint is None:
            return
        for m in self.endpoint.recv_all():
            if m["kind"] == "status":
                self.last_status, self.last_status_at = m, now
            elif m["kind"] == "bye":
                self.bye = m

    def _kill(self, now: float, why: str) -> None:
        self._event(now, "terminate", why)
        self._killing_at = now
        try:
            self.proc.terminate()
        except OSError:
            pass

    def _begin_reclaim(self, now: float, why: str) -> None:
        self._killing_at = None
        self._enter("reclaiming", now, PORT_FREE_TIMEOUT_S, why)

    def _reclaim_now(self, now: float, why: str) -> None:
        self._enter("reclaiming", now, PORT_FREE_TIMEOUT_S, why)
        self._finish_reclaim(now)

    def _finish_reclaim(self, now: float, failed: bool = False, why: str = "") -> None:
        c = self.core
        if self.endpoint is not None:
            self.endpoint.close()
            self.endpoint = None
        last = self.last_status or {}
        with c.lock:
            lent = c.bus_lent is not None and c.bus_lent.get("kind") == "gait"
            if failed:
                self.result = {"ok": False, "error": why, "torque": "可能還開著，沒有程式在監看：請扶著鴨子，用舵機控制台處理"}
                self._enter("failed", now, None, why)
                return
            if lent:
                c.bus_lent = None
            reasons = [self.reason] + ([why] if why else [])
            try:
                if not c.engaged:
                    c.engage(now)  # 先寫目前位置，不跳
                if c.posture is not None and not c.reading.legs_engaged:
                    c.engage_legs(now)
            except EngageError as exc:
                self.result = {"ok": False, "error": f"收回了，但重新接手失敗：{exc}",
                               "torque": "腿與頭的扭力可能還開著、沒人監看：請扶著鴨子"}
                self._enter("failed", now, None, self.result["error"])
                return
            if last.get("fallen"):
                c.arbiter.fallen = True
            self.result = {"ok": True, "reasons": reasons, "fallen": bool(last.get("fallen")),
                           "settled": bool((self.bye or {}).get("settled"))}
            self.proc = None
            self._enter("idle", now, None, "；".join(r for r in reasons if r))
