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

#: 頭回正到這個範圍內才交出匯流排。原本 2°；2026-12-05 晚實機電壓 7.7 V 時，新頭殼撐不到 0（neck −3.7°、
#: head_pitch −2.9°），回正逾時，要使用者用手托。C 線的條件是 ±0.1 rad（約 5.7°），使用者同意放寬到 5°
HEAD_CENTER_TOL = math.radians(5.0)
PREPARE_TIMEOUT_S = 6.0  # 頭回正最多等這麼久（30°/s，最遠約 160° 的極端情況也來得及）
LAUNCH_TIMEOUT_S = 25.0  # 上游 import＋start()（約 2～3 s）＋ONNX 載入；第一則 status 要在這之內到
FINISH_TIMEOUT_S = 6.0
KILL_AFTER_S = 1.0
PORT_FREE_TIMEOUT_S = 3.0
#: 操作頁「按住才走」：頁面按住時每 0.1 s 送一次，每筆 ttl 固定 0.3 s（放開、頁面斷線、逾時都在 0.3 s 內停）
HOLD_TTL_MS = 300
#: 走路意圖的來源與優先順序（ADR-0022 §2.4）：數字大的可以搶占數字小的；同一個來源一直送就一直保有。
#: 停止（任何來源）永遠接受；跌倒、低電壓、過熱、斷線、緊急停止在步態 host 的仲裁器裡，比所有來源都優先。
#: mission、duck_link 是**規劃中**的來源（導航任務、Nous 直接送的 walk），現在沒有程式會用這兩個名字送。
SOURCE_PRIORITY = {"operator_page": 30, "local_cli": 30, "mission": 20, "duck_link": 10}
#: 一個來源最後一筆之後保有控制權多久；超過就讓別的來源接手
OWNER_HOLD_S = 1.0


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
        self.tilt_stop_deg: float | None = None  # walk-start --tilt-stop-deg：現場收緊相對傾角門檻（5～15°）
        self._spawn = spawn or (lambda: default_spawn(self.run_dir, extra=self._spawn_extra()))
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
        self.owner: str | None = None
        self.owner_at = -math.inf
        self.preempted: list[dict] = []  # 被搶占的紀錄（給之後的任務管理：任務被手動控制打斷後不自動繼續）
        self._killing_at: float | None = None
        self._deadline: float | None = None
        #: 走路中（策略在跑）步態 host 沒回應被結束：最後一份 status 不代表結束時的狀態
        self._hung_while_moving = False

    # ---------------------------------------------------------- 入口（本機 duckd-ctl）
    def _spawn_extra(self) -> list[str]:
        extra = ["--fake"] if self.fake else []
        if self.tilt_stop_deg is not None:
            extra += ["--tilt-stop-deg", f"{self.tilt_stop_deg:g}"]
        return extra

    def start(self, now: float, suspended: bool = False, fake: bool = False, tilt_stop_deg: float | None = None) -> dict:
        c = self.core
        with c.lock:
            if self.state not in ("idle", "failed"):
                return {"ok": False, "error": f"走路交接正在進行（{self.state}）"}
            why = self._preconditions(suspended)
            if why:
                return {"ok": False, "error": why}
            if tilt_stop_deg is not None:
                from .fall import REL_STOP_RANGE  # noqa: PLC0415

                lo, hi = REL_STOP_RANGE
                if not (isinstance(tilt_stop_deg, (int, float)) and lo <= float(tilt_stop_deg) <= hi):
                    return {"ok": False, "error": f"--tilt-stop-deg 只能是 {lo:g}～{hi:g}（只能比預設 15° 嚴）"}
            self.tilt_stop_deg = None if tilt_stop_deg is None else float(tilt_stop_deg)
            self.suspended, self.fake, self.bye, self.last_status, self.result = suspended, fake, None, None, None
            self._hung_while_moving = False
            c._cancel_gesture("interrupted")
            c._end_tracking()
            c._clear_hold("release")
            c.presence_motion = False
            c.arbiter.local_head_goal({n: 0.0 for n in HEAD_JOINTS})  # ADR-0016：走路時頭回正
            self._enter("preparing", now, PREPARE_TIMEOUT_S, "頭回正")
            return {"ok": True, "state": self.state, "suspended": suspended, "fake": fake,
                    "tilt_stop_deg": self.tilt_stop_deg if self.tilt_stop_deg is not None else 15.0}

    def forward_walk(self, vx: float, vy: float, yaw: float, ttl_ms: int, now: float, source: str = "local_cli") -> dict:
        """把一筆走路意圖轉給步態 host。夾限、加速度限制、ttl 都在步態 host 的仲裁器；這裡只決定「現在聽誰的」。"""
        if self.state != "walking":
            return {"ok": False, "error": f"不在走路狀態（{self.state}）"}
        if source not in SOURCE_PRIORITY:
            return {"ok": False, "error": f"不認得的指令來源 {source!r}"}
        cur = self.owner if (self.owner is not None and now - self.owner_at < OWNER_HOLD_S) else None
        if cur is not None and cur != source and SOURCE_PRIORITY[source] <= SOURCE_PRIORITY[cur]:
            return {"ok": False, "error": f"{cur} 正在控制（{source} 的優先順序沒有比較高）", "owner": cur}
        if cur is not None and cur != source:
            self.preempted.append({"t": round(now, 2), "by": source, "from": cur})
            self._event(now, "preempt", f"{source} 搶占 {cur}")
        self.owner, self.owner_at = source, now
        try:
            msg = gait_link.validate({"kind": "walk", "vx": vx, "vy": vy, "yaw": yaw, "ttl_ms": int(ttl_ms)}, gait_link.TO_HOST)
        except gait_link.LinkError as exc:
            return {"ok": False, "error": str(exc)}
        sent = self.endpoint.send(msg)
        return {"ok": sent, **({} if sent else {"error": "送不到步態 host"})}

    def hold(self, vx: float, vy: float, yaw: float, now: float, source: str = "operator_page") -> dict:
        """操作頁「按住才走」：每 0.1 s 一次；ttl 固定 HOLD_TTL_MS，所以放開、頁面斷線都在 0.3 s 內停。"""
        return self.forward_walk(vx, vy, yaw, HOLD_TTL_MS, now, source)

    def release(self, now: float, source: str = "operator_page") -> dict:
        """放開按鈕：送一筆速度 0（照加速度限制減速、兩腳著地後自己暫停）。任何來源的停都接受。"""
        if self.state != "walking":
            return {"ok": False, "error": f"不在走路狀態（{self.state}）"}
        sent = self.endpoint.send({"kind": "walk", "vx": 0.0, "vy": 0.0, "yaw": 0.0, "ttl_ms": HOLD_TTL_MS})
        if self.owner == source:
            self.owner = None
        return {"ok": sent}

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

    def recover(self, now: float) -> dict:
        """`failed` 之後的恢復（`duckd-ctl walk-recover`，人在旁邊處理過之後）：
        步態 host 還在跑就先送 SIGTERM；序列埠空出來之後收回匯流排、重新接手頭與腿（先寫目前位置，不跳）。"""
        with self.core.lock:
            if self.state != "failed":
                return {"ok": False, "error": f"不在 failed 狀態（{self.state}）"}
            if self.proc is not None and self.proc.poll() is None:
                try:
                    self.proc.terminate()
                except OSError:
                    pass
                self._event(now, "terminate", "walk-recover：步態 host 還在跑")
                return {"ok": False, "error": f"步態 host 還在跑（PID {self.proc.pid}）：已送 SIGTERM，幾秒後再 walk-recover"}
            if not self._port_free():
                return {"ok": False, "error": "序列埠還被占用（看 `fuser /dev/ttyACM0`）；停掉那個程式後再 walk-recover"}
            self._enter("reclaiming", now, PORT_FREE_TIMEOUT_S, "walk-recover")
            self._finish_reclaim(now)
            return {"ok": self.state == "idle", "state": self.state, "result": self.result}

    def status(self) -> dict:
        p = self.proc
        return {"state": self.state, "reason": self.reason, "since": self.since, "suspended": self.suspended, "fake": self.fake,
                "owner": self.owner, "preempted": self.preempted[-5:],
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
                if stale and not (self.last_status or {}).get("paused", True):
                    self._hung_while_moving = True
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
        legless = c.body_profile.legs_unavailable_reason() if hasattr(c, "body_profile") else None
        if legless:
            return legless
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
            if hasattr(c, "halt_tracks"):
                c.halt_tracks("walk handoff")  # 拆腿版不會走到這裡（walk-start 被拒），保險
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
            fallen: bool | None = bool(last.get("fallen"))
            if self._hung_while_moving and not self.suspended:
                # 2026-12-05 晚實機：兩次都在快倒時卡住，最後一份 status 寫沒倒，實際上倒了。
                # 卡住期間舵機停在最後的目標上，倒沒倒 duckd 不知道：寧可當作倒了，人看過再 reset-fallen
                fallen = None
                reasons.append("步態 host 走路中卡住：不知道有沒有倒，先鎖定成跌倒；扶好、看過之後用 duckd-ctl reset-fallen 解除")
            legs_relax: dict | None = None
            try:
                if not c.engaged:
                    c.engage(now)  # 先寫目前位置，不跳
                if c.posture is not None and fallen is True:
                    # 2026-12-11 實機：倒地後收回又把腿開扭力，躺著時腿一直出力。步態 host 確認倒了（45°）才放鬆腿；
                    # 卡住、不知道倒沒倒（fallen=None）時照舊接手，可能還站著，放鬆會倒
                    legs_relax = c.relax_legs(now, "fallen")
                    reasons.append("確認跌倒：腿的扭力已關" if legs_relax.get("torque_off_confirmed")
                                   else f"確認跌倒：關腿扭力沒有確認成功（{legs_relax.get('error') or '未知'}）")
                elif c.posture is not None and not c.reading.legs_engaged:
                    c.engage_legs(now)
            except EngageError as exc:
                self.result = {"ok": False, "error": f"收回了，但重新接手失敗：{exc}",
                               "torque": "腿與頭的扭力可能還開著、沒人監看：請扶著鴨子"}
                self._enter("failed", now, None, self.result["error"])
                return
            if fallen is not False:
                c.arbiter.fallen = True
            self.result = {"ok": True, "reasons": reasons, "fallen": fallen,
                           "settled": bool((self.bye or {}).get("settled"))}
            if legs_relax is not None:
                self.result["legs_relaxed"] = legs_relax
            self.proc = None
            self._enter("idle", now, None, "；".join(r for r in reasons if r))
