"""用說的叫鴨子出發的 duckd 端（ADR-0032，A 線）：在場檢查、出發前檢查、複誦與空檔、開 `tapgo run`、任務心跳、停止句。

流程（ADR-0032 §3.3）：
1. Nous 送 `go_to {place}`／`return_home`。duckd 先做在場檢查（§3.2）：本機喚醒詞開始的對話還沒結束、這段裡 Nous 送過
   presence、心跳租約正常、本機喚醒後不超過 10 分鐘（第 7 題）。再做身體檢查（頭出力時 filtered_v ≥ 7.8 V、讀值新、
   throttled 目前位是 0）。`return_home` 在 duckd 啟動時沒加 `--dock-installed` 就拒絕（`dock_not_installed`）：
   使用者決定「回家就直接回充電座」，整合線 2026-12-21 確認不走「只走到座前」。
2. 都過了，在背景跑一次 `tapgo check --place …`（或 `--return-home`）。**ack 等檢查完才送**（約 1～3 s，主迴圈不等）。
3. 檢查通過：ack `accepted`＋`mission_id`，發 `mission_progress {phase: announcing}`，開始送任務心跳給 duck-voice
   （停止句從這時開始聽）。
4. 等複誦播完：受理**之後才開始**的一段 `speaking` 結束（受理當下正在講的不算）；10 s 內沒播完就**不出發**，
   以 `mission_failed`（`announce_timeout`）結束。播完再等 3 s（第 8 題）。
5. 開 `tapgo run --origin voice --mission-id …`（不加 `--no-fail-express`）。stdout 的 `event` 行轉成 duck-link 事件（加 mission_id），`result`
   沒有對應的結束事件就補一個。開了以後 5 s 內導航沒送同 id 的 `mission`，就取消（`mission_not_started`）。

ack 的 `reason` 用 duck-link `$defs/reason` 的值（ADR-0032 新增的值見 protocol PR #317），精確代碼放 `detail`。
只轉代碼，不轉座標、路徑、地圖。

子行程與檢查都可以注入（測試用假的 tapgo）。驗證層級：單元測試（假 tapgo、MockBody，mock），沒上 Pi、沒有實機。
"""
from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

log = logging.getLogger("duckd.voice_mission")

#: 本機喚醒後一段對話最多多久還能下出發指令（ADR-0032 第 7 題）
CONVERSATION_CAP_S = 600.0
#: 出發前的身體檢查（同控制台，ADR-0030 §7）
START_MIN_V = 7.8
VOLTAGE_FRESH_S = 2.0
#: 等複誦播完最多多久；播完後再等多久才開 tapgo run（第 8 題）
ANNOUNCE_MAX_S = 10.0
ANNOUNCE_GAP_S = 3.0
#: 開 tapgo run 後多久內導航要接手心跳（ADR-0032 §4.1.2，C 線改成從開 run 起算）
HANDOVER_S = 5.0
#: 語音任務中多久沒收到 listening:true 就停車（§4.1.2）
LISTEN_MAX_AGE_S = 1.0
#: 停止句停車後，子行程多久還沒結束就關 stdin 取消（舊版導航不認 voice_stop 時的保險）
STOP_CANCEL_AFTER_S = 3.5
#: 取消時關了 stdin 後多久沒結束送 SIGTERM
TERM_AFTER_S = 2.0
#: 委託單：送了 SIGTERM 後多久沒結束就強制結束
KILL_AFTER_S = 3.0
CHECK_TIMEOUT_S = 20.0
#: duck-link 的事件列舉裡和任務有關、可以照原樣轉的
#: 充電事件不轉：只由 duckd 自己送（dock_plug.py，ADR-0033 §10），不然會送兩次
FORWARD_EVENTS = ("mission_progress", "mission_done", "mission_failed", "docked", "undocked")

#: 精確代碼 → ack 的 reason（duck-link `$defs/reason`；ADR-0032 新增的 9 個值見 protocol PR #317，B／C／A 三方定案）。
#: 精確代碼本身放 `detail`（給人看與除錯，Nous 不靠它選話）。表上沒有的代碼落到 internal。
_REASON = {
    # 新增的值（#317）
    "not_present": "not_present", "voice_not_listening": "voice_not_listening",
    "no_path": "no_path", "outside_map": "no_path", "blocked_goal": "no_path", "unknown_area": "no_path",
    "not_standable": "no_path",
    "forbidden": "forbidden", "too_far_distance": "too_far_distance", "too_far_uncertain": "too_far_uncertain",
    "dock_not_installed": "dock_not_installed", "no_dock": "no_dock", "no_start": "no_dock", "no_home_spot": "no_dock",
    "already_here": "already_there",
    # 沿用現有的值
    "busy": "busy_mission", "lock_unreadable": "internal", "operator_driving": "controller_active",
    "pose_unknown": "not_localized", "pose_stale": "not_localized", "not_localized": "not_localized",
    "unknown_place": "unknown_name", "navigation_off": "unsupported", "low_voltage": "low_battery",
    "voltage_unknown": "hardware_fault", "throttled": "hardware_fault", "head_not_engaged": "hardware_fault",
    "tilt": "fallen", "tilt_unknown": "hardware_fault",
    "estop": "estop_latched", "cancelled": "cancelled",
    # 用說的短距離移動（voice_move.py）：check_motion 的 reason 本來就是列舉值
    "expired": "expired", "estop_latched": "estop_latched", "fallen": "fallen", "controller_active": "controller_active",
    "low_battery": "low_battery", "overheat": "overheat", "not_started": "hardware_fault",
    "move_disabled": "unsupported",
    "check_failed": "internal", "check_timeout": "internal", "duckd_unreachable": "internal", "usage": "internal",
}


def _throttled(core):
    """快取的旗標（pi_power.py），不會等；None＝不知道，當成不能出發。"""
    return core.read_throttled()


def ack_reason(code: str) -> str:
    return _REASON.get(code, "internal")


@dataclass
class NavConfig:
    """`tapgo` 的位置與參數（同控制台的 --nav-python／--nav-map／--nav-dir）。"""
    python: str
    map_path: Path
    nav_dir: Path | None = None
    state_dir: Path | None = None
    odom_cal: Path | None = None
    settings_dir: Path | None = None
    front_camera: bool = False
    dock_installed: bool = False

    def base(self, action: str) -> list[str]:
        cmd = [self.python, "-m", "duck_nav.tapgo", action, "--map", str(self.map_path)]
        if self.state_dir is not None:
            cmd += ["--state-dir", str(self.state_dir)]
        return cmd

    def target(self, kind: str, place: str | None) -> list[str]:
        if kind == "return_home":
            return ["--return-home"] + (["--dock-installed"] if self.dock_installed else [])
        return ["--place", str(place)]

    def env(self) -> dict:
        env = dict(os.environ)
        if self.nav_dir is not None:
            env["PYTHONPATH"] = str(self.nav_dir)
        return env


class _Proc:
    """`tapgo run` 子行程：stdout 一直讀（不塞住），一行一個 JSON 放進佇列；stderr 丟掉、不寫 log。"""

    def __init__(self, cmd: list[str], env: dict | None = None):
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, env=env, bufsize=1)
        self.lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True, name="duckd-tapgo-out").start()

    def _read(self) -> None:
        try:
            for line in self.p.stdout:
                self.lines.put(line)
        except (OSError, ValueError):
            pass
        self.lines.put(None)
        try:
            self.p.wait(timeout=10)  # 回收，不留殭屍行程
        except subprocess.TimeoutExpired:
            pass

    def close_stdin(self) -> None:
        try:
            self.p.stdin.close()
        except (OSError, ValueError):
            pass

    def terminate(self) -> None:
        try:
            self.p.terminate()
        except OSError:
            pass

    def kill(self) -> None:
        try:
            self.p.kill()
        except OSError:
            pass

    def poll(self):
        return self.p.poll()


def default_spawn(cmd: list[str], env: dict | None = None) -> _Proc:
    return _Proc(cmd, env)


def default_check(cmd: list[str], env: dict | None = None) -> dict:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=CHECK_TIMEOUT_S, env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": "check_timeout"}
    except OSError as exc:
        return {"ok": False, "code": "check_failed", "message": str(exc)[:120]}
    lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
    try:
        out = json.loads(lines[-1]) if lines else None
    except ValueError:
        out = None
    if not isinstance(out, dict):
        return {"ok": False, "code": "check_failed", "message": f"exit {r.returncode}"}
    return out


def check_code(out: dict) -> str | None:
    """tapgo check 的輸出 → None（過）或精確代碼。"""
    if out.get("ok") is True:
        return None
    err = out.get("error")
    if isinstance(err, dict) and isinstance(err.get("code"), str):
        return err["code"]
    code = out.get("code")
    return code if isinstance(code, str) and code else "check_failed"


class VoiceMissions:
    """一次最多一個語音任務。所有方法都在 core.lock 裡、由控制迴圈或 duck-link 呼叫。"""

    def __init__(self, core, cfg: NavConfig | None, spawn: Callable = default_spawn, check: Callable = default_check,
                 starter: Callable | None = None):
        self.core = core
        #: 背景檢查怎麼開（測試換成同步執行）
        self.starter = starter or (lambda fn: threading.Thread(target=fn, daemon=True, name="duckd-tapgo-check").start())
        self.cfg = cfg
        self.spawn = spawn
        self.check = check
        self.m: dict | None = None  # 進行中的任務；委託單的那一趟（errand_launch.py）帶 `errand`
        self.launcher = None  # 委託單的出發流程；None＝沒打開
        self.last: dict | None = None  # 上一個任務的結果（mission_status 用）
        self._n = 0
        self._check_q: queue.Queue = queue.Queue()
        #: 任務心跳（給 duck-voice）：{"id", "origin", "phase", "until", "by": "duckd"|"nav"}
        self.hb: dict | None = None
        #: duck-voice 的回覆：{"id", "listening", "reason", "degraded", "t"}
        self.listen: dict | None = None
        #: 上一次停止句／沒在聽的停車：{"mission_id", "keyword_id", "t_ms", "at", "stale", "cause"}
        self.voice_stop: dict | None = None
        self._stop_seen: set = set()
        self._guard_log_at = float("-inf")
        self.stats = {"go_to": 0, "return_home": 0, "rejected": 0, "accepted": 0, "stop_phrase": 0,
                      "voice_not_listening": 0, "mission_not_started": 0}

    @property
    def enabled(self) -> bool:
        return self.cfg is not None

    def active(self) -> bool:
        return self.m is not None

    # ------------------------------------------------------------ 指令
    def request(self, kind: str, place: str | None, rid: str, now: float):
        """`go_to`／`return_home`。回 (code, None) 表示立刻拒絕；回 (None, None) 表示已排背景檢查、ack 之後送。"""
        self.stats[kind] += 1
        if not self.enabled:
            return "navigation_off"
        if self.m is not None:
            return "busy"
        code = self._presence_code(now) or self._body_code(now)
        if code is None and kind == "return_home" and not self.cfg.dock_installed:
            code = "dock_not_installed"  # 回家＝回充電座（使用者決定）；充電座沒設定好就不出發，不跑 check
        if code is not None:
            return code
        cmd = self.cfg.base("check") + self.cfg.target(kind, place)
        self.m = {"state": "checking", "kind": kind, "place": place, "rid": rid, "id": None, "t_request": now,
                  "pi_gap0": self._pi_gap()}
        env = self.cfg.env()

        def work():
            try:
                out = self.check(cmd, env)
            except Exception as exc:  # noqa: BLE001
                out = {"ok": False, "code": "check_failed", "message": repr(exc)[:120]}
            self._check_q.put((rid, out))

        self.starter(work)
        return None

    def _presence_code(self, now: float) -> str | None:
        c = self.core
        conv = getattr(c, "_local_conv", None)
        if conv is None or not c.local_conversation(now):
            return "not_present"
        if not conv.get("nous_presence_seen"):
            return "not_present"
        if now - conv["started_at"] > CONVERSATION_CAP_S:
            return "not_present"
        if not c.arbiter.lease_ok:
            return "not_present"
        return None

    def _body_code(self, now: float, min_v: float = START_MIN_V) -> str | None:
        c = self.core
        if c.arbiter.estop_reason:
            return "estop"
        if not c.engaged:
            return "head_not_engaged"  # 對話中頭應該在出力；沒出力就量不到電壓
        b = c.battery
        if b.filtered_v is None or b.last_reading_at is None or now - b.last_reading_at > VOLTAGE_FRESH_S:
            return "voltage_unknown"
        if b.filtered_v < min_v:
            return "low_voltage"
        t = _throttled(c)
        if t is None or (t & 0xF):
            return "throttled"
        tilt = c.tracks.tilt_problem(now, "mission") if c.tracks is not None else None
        return None if tilt is None else tilt[0]

    def cancel(self, now: float, cause: str) -> bool:
        """Nous 的 `cancel_mission`／`stop`、對話結束等。車用操作者身分停；子行程關 stdin。"""
        m = self.m
        if m is None:
            return False
        if m.get("errand"):
            return bool(self.guard(now, self.launcher.cancel, now, cause))
        if m["state"] == "checking":
            m["cancel_cause"] = cause  # 檢查收回來時拒絕，不受理
            return False
        self._operator_stop(now, cause)
        if m["state"] in ("announcing", "gap"):
            self._finish(now, ok=False, reason="cancelled", data={"cause": cause})
        else:
            self._kill(m, now)
            m["cancel_cause"] = m.get("cancel_cause") or cause
        return True

    def status(self, now: float) -> dict:
        m = self.m
        if m is None:
            return {"active": False, "last": self.last}
        return {"active": True, "mission_id": m["id"], "kind": m["kind"], "place": m["place"], "state": m["state"],
                "phase": m.get("phase"), "announce_timeout": m.get("announce_timeout", False),
                "origin": "errand" if m.get("errand") else "voice"}

    # ------------------------------------------------------------ 本機：導航送的心跳、duck-voice 的回覆與停止句
    def nav_heartbeat(self, now: float, mid: str, origin: str, phase: str | None, ttl_s: float, release: bool) -> dict:
        if not isinstance(mid, str) or not mid or len(mid) > 64:
            return {"ok": False, "error": "id 要是 1～64 字的字串"}
        if origin not in ("voice", "console"):
            return {"ok": False, "error": "origin 要是 voice 或 console"}
        hb = self.hb
        if release:
            if hb is not None and hb["id"] == mid:
                self._end_hb(now)
            return {"ok": True, "released": True}
        ttl = min(max(float(ttl_s), 0.1), 1.0)
        if hb is not None and hb["id"] != mid:
            self._end_hb(now)  # 不同任務：舊的先送 active:false
            hb = None
        if hb is None:
            self.hb = hb = {"id": mid, "origin": origin, "phase": phase, "until": now + ttl, "by": "nav"}
        else:
            hb.update(until=now + ttl, by="nav", origin=origin)
            if phase:
                hb["phase"] = phase
        if self.m is not None and self.m.get("id") == mid:
            self.m["handed_over"] = True
            if phase:
                self.m["phase"] = phase
        return {"ok": True, "id": mid, "ttl_s": ttl}

    def on_ack(self, ack: dict, now: float) -> None:
        self.listen = {"id": ack["id"], "listening": ack["listening"], "reason": ack.get("reason"),
                       "degraded": ack.get("degraded"), "t": now}

    def on_stop_phrase(self, sp: dict, now: float) -> None:
        key = (sp.get("mission_id"), sp.get("t_ms"))
        if key in self._stop_seen:
            return
        self._stop_seen.add(key)
        if len(self._stop_seen) > 64:
            self._stop_seen = {key}
        self.stats["stop_phrase"] += 1
        hb_id = self.hb["id"] if self.hb else None
        stale = sp.get("mission_id") is None or sp.get("mission_id") != hb_id
        self.voice_stop = {"mission_id": sp.get("mission_id"), "keyword_id": sp.get("keyword_id"), "t_ms": sp.get("t_ms"),
                           "at": round(now, 2), "stale": stale, "cause": "local_voice"}
        log.warning("停止句（%s）：停車%s", sp.get("keyword_id"), "（不是目前的任務，照樣停）" if stale else "")
        c = self.core
        if not c.drive_moves.stop(now, "local_voice"):  # 用說的短距離移動：自己停、自己回報；其他情況用操作者身分停
            self._operator_stop(now, "local_voice")
        if c._nav_requested(now):
            c.local_head_look(now, release=True, rise=True, source="mission")  # 人在旁邊：不算安全原因，抬回對話姿勢
        m = self.m
        if m is not None and m["state"] in ("announcing", "gap"):
            self._finish(now, ok=False, reason="cancelled", data={"cause": "local_voice"})
        elif m is not None and m["state"] == "running":
            m.setdefault("stop_at", now)
        elif m is not None and m.get("errand"):
            self.guard(now, self.launcher.cancel, now, "local_voice")

    def listen_view(self, now: float) -> dict | None:
        L = self.listen
        if L is None:
            return None
        return {"id": L["id"], "listening": L["listening"], "reason": L["reason"], "degraded": L["degraded"],
                "age_s": round(now - L["t"], 2)}

    def view(self, now: float) -> dict:
        hb = self.hb
        return {"enabled": self.enabled, "dock_installed": bool(self.cfg and self.cfg.dock_installed),
                "mission": self.status(now),
                "heartbeat": None if hb is None else {"id": hb["id"], "origin": hb["origin"], "phase": hb.get("phase"),
                                                      "by": hb["by"], "expires_in_s": round(hb["until"] - now, 2)},
                "mission_listen": self.listen_view(now), "voice_stop": self.voice_stop, "stats": dict(self.stats)}

    # ------------------------------------------------------------ 每圈
    def step(self, now: float) -> None:
        self._take_checks(now)
        if self.launcher is not None:
            self.guard(now, self.launcher.step, now)
        m = self.m
        if m is not None:
            if m["state"] == "announcing":
                self._announce_step(m, now)
            if m["state"] == "gap" and now >= m["gap_until"]:
                self._start_run(m, now)
            if m["state"] in ("announcing", "gap"):
                if not self.core.local_conversation(now):
                    self.cancel(now, "conversation_ended")
            if self.m is not None and self.m["state"] == "running":
                if self.m.get("errand"):
                    self.guard(now, self._run_step, self.m, now)
                else:
                    self._run_step(self.m, now)
        self._hb_step(now)
        self._listen_guard(now)

    def guard(self, now: float, fn: Callable, *args):
        """呼叫委託單的出發流程。它的例外不能傳進控制迴圈：不然同一圈後面的行駛控制與緊急停止會被跳過。
        出例外就停車、收掉 tapgo、把這一趟記成失敗，然後照常回來。"""
        try:
            return fn(*args)
        except Exception:  # noqa: BLE001
            if now - self._guard_log_at >= 5.0:  # 每一圈都出錯時不要洗版
                self._guard_log_at = now
                log.exception("委託單的出發流程出錯，停車並結束這一趟")
            self.launcher.crash(now)
            return None

    def _take_checks(self, now: float) -> None:
        while True:
            try:
                rid, out = self._check_q.get_nowait()
            except queue.Empty:
                return
            m = self.m
            if m is None or m["state"] != "checking" or m["rid"] != rid:
                continue
            code = "cancelled" if m.get("cancel_cause") else check_code(out)
            if code is None:  # 檢查期間在場或身體變了：再看一次
                code = self._presence_code(now) or self._body_code(now)
            if code is not None:
                self.m = None
                self.reject(rid, code)
                continue
            self._n += 1
            m.update(state="announcing", id=f"m_{self._n:04d}_{int(now * 1000) % 1000000:06d}", t_accept=now,
                     saw_speaking=False, armed=self.core.presence.state != "speaking", phase="announcing")
            self.stats["accepted"] += 1
            self.core._voice_ack(rid, True, mission_id=m["id"])
            self._emit("mission_progress", request_id=rid, mission_id=m["id"],
                             data={"kind": m["kind"], "place": m["place"], "phase": "announcing", "origin": "voice"})
            self.hb = {"id": m["id"], "origin": "voice", "phase": "announcing", "until": now + 1.0, "by": "duckd"}
            log.info("語音任務 %s：受理（%s %s），等複誦", m["id"], m["kind"], m["place"] or "")

    def _emit(self, name: str, **fields) -> bool:
        """發 duck-link 事件；導航給的值不合 schema（例如 reason 格式）就照實改成 nav_bad_output，不讓控制迴圈出錯。"""
        try:
            self.core._event(name, **fields)
            return True
        except ValueError:
            log.warning("導航給的 %s 不合 duck-link schema，改送簡化版", name)
            if name not in ("mission_done", "mission_failed"):
                return False
            slim = {k: fields[k] for k in ("mission_id", "request_id") if k in fields}
            m = self.m or {}
            slim["data"] = {"kind": m.get("kind"), "place": m.get("place"), "detail": "nav_bad_output"}
            if name == "mission_failed":
                slim["reason"] = "nav_bad_output"
            try:
                self.core._event(name, **slim)
                return True
            except ValueError:
                return False

    def reject(self, rid: str, code: str) -> None:
        self.stats["rejected"] += 1
        self.core._voice_ack(rid, False, code=code)

    def _announce_step(self, m: dict, now: float) -> None:
        """只認受理之後才開始的那段 speaking：受理當下正在講的（例如工具回來前的「好，我看看」）要先講完，
        再等新的一段開始、結束，才算複誦播完（整合線 12-21）。"""
        speaking = self.core.presence.state == "speaking"
        if not speaking:
            m["armed"] = True
        elif m["armed"]:
            m["saw_speaking"] = True
        if m["saw_speaking"] and not speaking:
            m.update(state="gap", gap_until=now + ANNOUNCE_GAP_S)
            return
        if now - m["t_accept"] >= ANNOUNCE_MAX_S:
            # 沒聽到複誦就不出發：使用者「複誦後直接執行，有不對我會叫停」的前提是他聽到了要去哪（整合線 12-21，收緊）
            m["announce_timeout"] = True
            log.warning("語音任務 %s：%.0f s 內沒有播完複誦，不出發", m["id"], ANNOUNCE_MAX_S)
            self._finish(now, ok=False, reason="announce_timeout", data={})

    def _start_run(self, m: dict, now: float) -> None:
        cfg = self.cfg
        # 不加 --no-fail-express：第一版 Nous 不會主動說任務結果，失敗時保留鴨子本機的頭暈表情與音效
        # （使用者 12-20「任務失敗要講一聲」；整合線 12-21）。Nous 能主動講之後再改
        cmd = cfg.base("run") + cfg.target(m["kind"], m["place"]) + ["--origin", "voice", "--mission-id", m["id"]]
        if cfg.odom_cal is not None:
            cmd += ["--odom-cal", str(cfg.odom_cal)]
        if cfg.front_camera:
            cmd.append("--front-camera")
        if cfg.settings_dir is not None:
            cmd += ["--settings-dir", str(cfg.settings_dir)]
        try:
            m["proc"] = self.spawn(cmd, cfg.env())
        except Exception as exc:  # noqa: BLE001
            log.error("開不了 tapgo run：%r", exc)
            self._finish(now, ok=False, reason="nav_start_failed", data={})
            return
        m.update(state="running", t_spawn=now, handed_over=m.get("handed_over", False), terminal=False)
        log.info("語音任務 %s：開 tapgo run%s", m["id"], "（複誦逾時）" if m.get("announce_timeout") else "")

    def _run_step(self, m: dict, now: float) -> None:
        p = m["proc"]
        while True:
            try:
                line = p.lines.get_nowait()
            except queue.Empty:
                break
            if line is None:
                m["eof"] = True
                break
            self._line(m, line, now)
            if self.m is not m or m["state"] != "running":
                return
        if m.get("eof") and self.m is m:
            self._finish(now, ok=False, reason="nav_exited", data={}, from_result=True)
            return
        if not m["handed_over"] and now - m["t_spawn"] > HANDOVER_S and not m.get("killed"):
            self.stats["mission_not_started"] += 1
            log.warning("語音任務 %s：開 run 後 %.0f s 導航沒接手心跳，取消", m["id"], HANDOVER_S)
            self._end_hb(now)
            self._operator_stop(now, "mission_not_started")
            self._kill(m, now)
            m["cancel_cause"] = "mission_not_started"
        if m.get("stop_at") is not None and now - m["stop_at"] > STOP_CANCEL_AFTER_S and not m.get("killed"):
            self._kill(m, now)  # 停止句停車後導航還沒結束：關 stdin 取消（舊版導航的保險）
            m["cancel_cause"] = m.get("cancel_cause") or "local_voice"
        if m.get("killed") and m.get("term_at") is None and now - m["killed"] > TERM_AFTER_S and p.poll() is None:
            m["term_at"] = now
            p.terminate()
        if m.get("errand") and m.get("term_at") is not None and now - m["term_at"] > KILL_AFTER_S and p.poll() is None:
            p.kill()  # 委託單旁邊不一定有人：不肯結束的強制收掉

    def _line(self, m: dict, line: str, now: float) -> None:
        try:
            o = json.loads(line)
        except ValueError:
            return
        if not isinstance(o, dict):
            return
        t = o.get("type")
        if t == "progress":
            if isinstance(o.get("phase"), str):
                m["phase"] = o["phase"]
            if m.get("errand"):
                self.launcher.progress(now, o)
        elif m.get("errand"):  # 不轉事件：Nous 看的是 errand_changed，不是一個它沒下過的任務
            if t == "result":
                self.launcher.leg_ended(now, o)
            elif t == "accepted":
                self.launcher.accepted(now, o)
        elif t == "event":
            name = o.get("event")
            if name in FORWARD_EVENTS:
                data = o.get("data") if isinstance(o.get("data"), dict) else {}
                data = {k: v for k, v in data.items() if k not in ("pose", "path", "at", "goal", "start")}  # 只轉代碼與數值
                if o.get("mock"):
                    data["mock"] = True
                if name in ("mission_done", "mission_failed"):
                    data.update(self._pi_gap_data(m))
                    if m.get("announce_timeout"):
                        data["announce_timeout"] = True
                fields = {"mission_id": m["id"], "request_id": m["rid"], "data": data}
                if isinstance(o.get("reason"), str):
                    fields["reason"] = o["reason"]
                self._emit(name, **fields)
                if name in ("mission_done", "mission_failed"):
                    m["terminal"] = True
        elif t == "result":
            self._finish(now, ok=bool(o.get("ok")), reason=o.get("code") or o.get("reason"),
                         data={k: o[k] for k in ("cause",) if o.get(k)}, from_result=True)

    def _pi_gap(self) -> float:
        t = getattr(self.core, "tracks", None)
        return 0.0 if t is None else t.pi_unmonitored_s

    def _pi_gap_data(self, m: dict) -> dict:
        """這一趟有一段時間讀不到 Pi 供電就帶出來：沒停不代表沒欠壓。"""
        gap = self._pi_gap() - m["pi_gap0"]
        return {"pi_unmonitored_s": round(gap, 1)} if gap > 0 else {}

    def _finish(self, now: float, ok: bool, reason, data: dict, from_result: bool = False) -> None:
        m = self.m
        if m is None:
            return
        if m.get("errand"):  # 沒有結果行就結束
            self.launcher.leg_ended(now, None, reason)
            return
        if m.get("cancel_cause") and not ok:
            data = {**data, "cause": data.get("cause") or m["cancel_cause"]}
        if not m.get("terminal"):
            name = "mission_done" if ok else "mission_failed"
            fields = {"mission_id": m["id"], "request_id": m["rid"], "data": {"kind": m["kind"], "place": m["place"], **data, **self._pi_gap_data(m)}}
            if m.get("announce_timeout"):
                fields["data"]["announce_timeout"] = True
            if not ok:
                r = reason if isinstance(reason, str) and reason else "nav_exited"
                fields["reason"] = r if r.replace("_", "").isalnum() and r.islower() and len(r) <= 48 else "nav_exited"
            self._emit(name, **fields)
        p = m.get("proc")
        if p is not None and p.poll() is None and not m.get("killed"):
            self._kill(m, now)
        self.last = {"mission_id": m["id"], "kind": m["kind"], "place": m["place"], "ok": ok,
                     "reason": None if ok else reason, "cause": data.get("cause"), "at": round(now, 2), **self._pi_gap_data(m)}
        if self.hb is not None and self.hb["id"] == m["id"]:
            self._end_hb(now)
        self.m = None
        log.info("語音任務 %s：結束（%s）", m["id"], "完成" if ok else reason)

    def _kill(self, m: dict, now: float) -> None:
        p = m.get("proc")
        if p is not None and not m.get("killed"):
            m["killed"] = now
            p.close_stdin()

    def _operator_stop(self, now: float, cause: str) -> None:
        t = getattr(self.core, "tracks", None)
        if t is None:
            return
        t.stop(now, f"voice: {cause}", source="operator")
        if t.last_stop is not None:
            t.last_stop["cause"] = cause
            mid = (self.m or {}).get("id") or (self.hb or {}).get("id")
            if mid is not None:
                t.last_stop["mission_id"] = mid  # C 線讀 last_stop.cause／mission_id 判斷是不是自己的任務

    # ------------------------------------------------------------ 心跳與「沒在聽就停車」
    def _hb_step(self, now: float) -> None:
        hb, m = self.hb, self.m
        if hb is not None and hb["by"] == "duckd":
            if m is not None and m.get("id") == hb["id"] and m["state"] in ("announcing", "gap", "running", "errand") \
                    and not m.get("handed_over"):
                hb["until"] = now + 1.0  # duckd 自己送的那段（交接前）
                hb["phase"] = m.get("phase") or hb.get("phase")
        if hb is not None and now >= hb["until"]:
            self._end_hb(now)
            return
        v = self.core.voice
        if hb is not None and v is not None and hasattr(v, "mission"):
            v.mission(hb["id"], True, hb["origin"], now)

    def _end_hb(self, now: float) -> None:
        hb, self.hb = self.hb, None
        v = self.core.voice
        if hb is not None and v is not None and hasattr(v, "mission"):
            v.mission(hb["id"], False, hb["origin"], now, force=True)

    def _listen_guard(self, now: float) -> None:
        """語音任務開了 run 以後，約 1 s 沒收到這個任務的 listening:true 就用操作者身分停車（只套用 origin voice）。"""
        m = self.m
        if m is None or m["state"] != "running" or m.get("listen_stopped"):
            return
        L = self.listen
        ok = L is not None and L["id"] == m["id"] and L["listening"] is True and now - L["t"] <= LISTEN_MAX_AGE_S
        if ok:
            return
        m["listen_stopped"] = True
        self.stats["voice_not_listening"] += 1
        self.voice_stop = {"mission_id": m["id"], "keyword_id": None, "t_ms": None, "at": round(now, 2), "stale": False,
                           "cause": "voice_not_listening"}
        log.warning("語音任務 %s：停止句沒在聽（%s），停車", m["id"], "沒有回覆" if L is None else L.get("reason"))
        self._operator_stop(now, "voice_not_listening")
        m.setdefault("stop_at", now)
        m["cancel_cause"] = m.get("cancel_cause") or "voice_not_listening"
