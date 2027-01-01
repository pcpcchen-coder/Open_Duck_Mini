"""拆腿版「點地圖出發」：在「家」分頁的地圖上點一個位置，按「啟動」，鴨子走過去（ADR-0030 §4.3，2026-12-20）。

使用者 2026-12-20（整合線轉述原話）：「能做到讓我在家地圖上點位置，然後按啟動，鴨子就走到那個位置嗎？」→「開始做」；
六個題目「都照建議」（ADR-0030 §9）。

分工（ADR-0030）：
- 規則只有一份，在 duck_nav（C 線）的 `python -m duck_nav.tapgo`：出發前的檢查與不確定度預估、位姿檔、任務鎖、真的開車。
  這個模組**不 import duck_nav**，用 nav-venv 的 python 以子行程呼叫（和「鴨子的家」homebase.py 一樣）：
  - 點選：常駐的 `tapgo serve`（一行 `{"at": [...], "id": n}` 一行結果），壞了改用一次性的 `tapgo check --at=…`。
  - 位姿：`tapgo pose show|set-home|set`。
  - 出發：每趟開一個 `tapgo run --at=…` 子行程，stdout 一行一個 JSON（accepted → progress 每 0.5 s → event → result），
    stdin 一關就取消任務。stdout 一直讀不塞住；stderr 丟掉、不寫 log。
- 控制台這邊（J 線）：功能開關、同時只能一個任務（導航的鎖再擋一次）、出發前抬頭與身體檢查（ADR-0030 §7「頭」，A 線 #289）、
  任務中每 20 s 續約抬頭、停止的順序、子行程沒回結果時照實回報並補送停止。

頭（使用者 2026-12-21，整合線轉述：「低頭看路移動到那邊後，抬頭進入對話模式」；ADR-0029 §2.1、A 線 #295）：
- 出發前：控制台抬頭（rise），在頭出力的狀態下量電壓。
- 行進中：導航程式每 0.5 s 送看路請求（head-look），duckd 把頭低到看路姿勢，`rise` 一律回 `superseded`（`owner: nav_look`），
  控制台照原本的規則停止續約。**控制台不送看路請求。**
- 結束：導航程式放開（或請求過期），duckd 自己抬回對話姿勢待命；低電壓停車、履帶停車等安全原因不抬（`look.last.rise_veto`）。
  控制台結束後最多等 3 s 讀 `head.look.last`，記成 `head_end` 給頁面看。
- 導航程式還沒送看路請求的版本（C 線合併前）：頭整趟停在對話姿勢（控制台每 20 s 續約），`head_end` 是 `none`，頁面照實說。

出發前（按「啟動」之後、開 run 之前，背景執行緒；任一項不過就不出發，原因照實給頁面）：
1. duckd `rise {auto: true, hold_s: 60}`：頭抬到對話姿勢。`reached` 是 true（或本來就在：already／renewed）才算過。
2. 抬好之後等 6 s（battery_alert 的 10 s 中位數大約慢 5 s），再送一次 rise（續約）讀電壓：
   `filtered_v_age_s` < 2 而且 `filtered_v` ≥ duckd 回的 `start_min_v`（設定頁可調，預設 7.8 V）。
3. throttled（整合線定）：`throttled & 0xF`（目前的欠壓、降頻）有任一位就不出發；讀不到也不出發。
   歷史位（0x10000 以上，「開機以來發生過」）不擋，但頁面明顯提醒。

停止（ADR-0030 §4.3）：先用操作者身分送 `drive-stop`（人的停止一定有效），再關子行程的 stdin，2 s 內沒結束送 SIGTERM。
停車本身不靠子行程配合。網頁關掉任務照跑（使用者決定，ADR-0030 §9 第 3 題）；控制台結束時照同樣的順序停掉。

隱私：地圖座標、位姿、路線只經 `POST /api/navgo` 給打開「家」分頁的頁面；`/api/state` 只有 `{enabled, running, phase}`；
不寫 log（控制台紀錄只寫「開始／結束與原因」，不寫座標）。啟動不加密碼（使用者決定，ADR-0030 §9 第 4 題）。

驗證層級：單元測試（假的 duck_nav.tapgo＋假 duckd，mock）＋本機預覽（C 線的 tapgo＋合成地圖＋假 duckd）；沒有在 Pi、實機上跑過。
"""
from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from .homebase import (MAX_OUTPUT, OFF, Homebase, HomebaseError, _at, _json_obj, _raise_error, _Serve, _ServeFailed,
                       _tail)
from .tracks import TrackError

MODULE = "duck_nav.tapgo"
OPS = ("check", "start", "stop", "status", "pose", "pose_home", "pose_set")
TIMEOUT_S = 10.0
SERVE_TIMEOUT_S = 3.0
#: 抬頭的停留期限與續約間隔（A 線 #289：hold_s 上限 60 s；ADR-0030 §7）
RISE_HOLD_S = 60.0
RISE_RENEW_S = 20.0
#: 任務結束後等 duckd 收掉看路請求（放開，或 1 s 過期）、寫好 look.last 的時間
HEAD_END_WAIT_S = 3.0
NO_LOOK = object()  # duckd 沒有看路請求（A 線 #295 之前的版本）：不記 head_end
#: 抬好之後等多久再讀電壓（battery_alert.filtered_v 是 10 s 中位數，大約慢 5 s；A 線 2026-12-20）
POWER_SETTLE_S = 6.0
#: duckd 沒有回 `start_min_v`（舊版）時用的門檻。新版的值在設定頁調（`power.nav_start_volt`，預設也是 7.8）
POWER_MIN_V = 7.8
POWER_MAX_AGE_S = 2.0
#: throttled：目前的欠壓與降頻（不出發）；歷史位（開機以來發生過，只提醒）
THROTTLED_NOW = 0xF
THROTTLED_HISTORY = 0xF0000
#: 停止：關 stdin 後等多久送 SIGTERM；再等多久強制結束
STOP_WAIT_S = 2.0
KILL_WAIT_S = 3.0
EVENTS_KEEP = 20
NOT_DUCKD = "這個控制台沒有經 duckd 操控，不能抬頭、也不能停車，不出發"

#: rise 的 reason（A 線 #289）→ 給使用者看的一句話
RISE_ZH = {
    "auto_engage_off": "頭不能自己出力：請到設定頁打開「對話時讓頭出力」，再按啟動",
    "superseded": "頭正由別的來源控制，沒有搶回來",
    "conversation": "鴨子正在對話，頭給對話用；對話結束後再按啟動",
    "timeout": "頭抬不到對話姿勢（duckd 已把頭放回休息姿勢、關扭力）",
    "not_engaged": "頭沒出力",
    "parked": "頭停放中",
    "releasing": "頭正在放回，等放完再按啟動",
    "estop": "緊急停止中",
    "fallen": "duckd 判定跌倒",
    "invalid": "抬頭的參數不對（控制台的錯）",
}


#: 頭由誰控制（duckd status `head.owner`、rise 的 superseded `owner`，A 線 #295）
OWNER_ZH = {
    "nav_look": "導航的看路請求",
    "gesture": "手勢動作",
    "tracking": "追蹤臉或聲音",
    "local": "操控頁的頭頸",
    "estop": "緊急停止",
    "rest": "休息（放回中）",
    "parked": "停放",
    "relaxed": "頭沒出力",
    "conversation": "對話／閒置動作",
}
#: 看路結束時 duckd 不抬頭的原因（`look.last.rise_veto`，A 線 #295）
VETO_ZH = {
    "low_voltage": "行駛中低電壓停車，停車保持期間不抬頭",
    "drive_fault": "履帶安全停車中（IMU、堵轉、過熱等），不抬頭",
    "battery_warn": "電池電壓偏低（預警），不多出力抬頭",
    "battery_critical": "電池電壓危險，不多出力抬頭",
}


def veto_text(v: str | None) -> str | None:
    if not v:
        return None
    if v.startswith("head_block:"):
        return f"頭部舵機保護中（{v.partition(':')[2]}），不抬頭"
    return VETO_ZH.get(v, f"安全原因（{v}），不抬頭")


def rise_text(r: dict | None) -> str:
    """rise 回覆 → 一句中文（不只顯示代碼）。"""
    if not r:
        return "duckd 沒有回覆"
    reason = str(r.get("reason") or "")
    if reason == "superseded" and r.get("owner") == "nav_look":
        return "導航任務正在看路（頭低著），沒有搶回來；等那個任務結束再按啟動"
    if reason == "superseded" and r.get("owner") in OWNER_ZH:
        return f"頭正由{OWNER_ZH[r['owner']]}控制，沒有搶回來"
    if reason.startswith("engage_failed"):
        return f"頭接手失敗（{reason.partition(':')[2] or r.get('error') or '原因不明'}）"
    return RISE_ZH.get(reason) or str(r.get("error") or reason or "原因不明")


def power_check(r: dict) -> tuple[str | None, dict]:
    """抬好之後的電壓與降頻檢查。回 (不出發的原因或 None, 給頁面看的數字)。"""
    v, age, thr = r.get("filtered_v"), r.get("filtered_v_age_s"), r.get("throttled")
    low = r.get("start_min_v")
    low = float(low) if isinstance(low, (int, float)) and not isinstance(low, bool) else POWER_MIN_V
    view = {"filtered_v": v, "filtered_v_age_s": age, "throttled": thr, "min_v": low,
            "throttled_history": isinstance(thr, int) and bool(thr & THROTTLED_HISTORY)}
    if not isinstance(thr, int):
        return "讀不到 Pi 的欠壓與降頻狀態（throttled），不知道有沒有欠壓，不出發", view
    if thr & THROTTLED_NOW:
        return f"Pi 現在有欠壓或降頻（throttled=0x{thr:x}），不出發", view
    if not isinstance(v, (int, float)) or not isinstance(age, (int, float)) or age >= POWER_MAX_AGE_S:
        return "讀不到夠新的電池電壓（filtered_v），不出發", view
    if v < low:
        return f"電池電壓 {v:.2f} V 低於 {low:g} V（頭抬著、出力中量的），不出發", view
    return None, view


class NavGo:
    """「點地圖出發」。用 Homebase 的地圖、nav python、nav 資料夾（同一張地圖、同一個開關）。"""

    def __init__(self, home: Homebase, state_dir: Path | str | None = None, *, popen=subprocess.Popen, run=subprocess.run,
                 settle_s: float = POWER_SETTLE_S, renew_s: float = RISE_RENEW_S, stop_wait_s: float = STOP_WAIT_S,
                 timeout: float = TIMEOUT_S, serve_timeout: float = SERVE_TIMEOUT_S, head_end_wait_s: float = HEAD_END_WAIT_S):
        self.home = home
        self.state_dir = Path(state_dir) if state_dir else None
        if self.state_dir is not None:
            home.state_dir = self.state_dir  # 家分頁的 set 查同一個任務鎖
        self.tracks = None  # DuckdTrackDrive（server 接上）
        self.log: Callable[[str, str], None] = lambda level, msg: None
        self._popen, self._run = popen, run
        self.settle_s, self.renew_s, self.stop_wait_s = settle_s, renew_s, stop_wait_s
        self.timeout, self.serve_timeout = timeout, serve_timeout
        self.head_end_wait_s = head_end_wait_s
        self._busy = threading.Lock()  # check／pose 一次一件
        self._lock = threading.RLock()  # 任務狀態
        self._serve: _Serve | None = None
        self._seq = 0
        self._m: dict | None = None
        self._proc: subprocess.Popen | None = None
        self._count = 0

    @classmethod
    def from_home(cls, home: Homebase, state_dir: Path | str | None = None, **kw) -> "NavGo":
        """--mock 的合成地圖：位姿檔與任務鎖也放在同一個暫存資料夾（不寫 ~/duck/nav/state）。"""
        if state_dir is None and home._tmp is not None:
            state_dir = home._tmp / "state"
            os.makedirs(state_dir, mode=0o700, exist_ok=True)
        return cls(home, Path(state_dir).expanduser() if state_dir else None, **kw)

    @property
    def enabled(self) -> bool:
        return self.home.enabled

    def running(self) -> bool:
        with self._lock:
            return self._m is not None and self._m["stage"] != "done"

    def view(self) -> dict:
        """給 /api/state：只有開關、在不在跑、階段，**沒有**座標。"""
        with self._lock:
            m = self._m
            phase = None
            if m is not None and m["stage"] != "done":
                phase = (m.get("progress") or {}).get("phase") if m["stage"] == "running" else m["stage"]
                phase = phase or m["stage"]
            return {"enabled": self.enabled, "running": self.running(), "phase": phase}

    # ------------------------------------------------------------ API
    def call(self, op: str, body: dict) -> dict:
        if not self.enabled:
            raise HomebaseError(OFF)
        if op not in OPS:
            raise HomebaseError(f"不認得的操作：{op}（只有 {'、'.join(OPS)}）")
        if op == "status":
            return self.status()
        if op == "start":
            return self.start(body.get("at"), body.get("confirm"))
        if op == "stop":
            return self.stop("你按了停止")
        if op in ("pose_home", "pose_set") and self.running():
            raise HomebaseError("任務進行中，不能改鴨子的位置：先停止")
        point = _at(body.get("at")) if op in ("check", "pose_set") else None
        if op == "pose_set" and len(point) != 3:
            raise HomebaseError("指定位置要有方向：[x, y, 朝向]（拖出車頭方向）")
        if not self._busy.acquire(timeout=self.timeout):
            raise HomebaseError("上一個地圖操作還沒做完，等一下再按")
        try:
            if op == "check":
                try:
                    return self._serve_check(point)
                except _ServeFailed:
                    self._close_serve()
                return self._invoke(["check"], point)
            sub = {"pose": "show", "pose_home": "set-home", "pose_set": "set"}[op]
            return self._invoke(["pose", sub], point)
        finally:
            self._busy.release()

    def status(self) -> dict:
        with self._lock:
            m = self._m
            if m is None:
                return {"running": False, "mission": None}
            out = json.loads(json.dumps({k: v for k, v in m.items() if not k.startswith("_")}))
            return {"running": m["stage"] != "done", "mission": out}

    def start(self, at, confirm) -> dict:
        """按「啟動」：三條使用條件都勾了才開始；之後的抬頭、檢查、開子行程在背景做（start 馬上回）。"""
        need = ("watching", "clear", "doors")
        if not isinstance(confirm, dict) or not all(confirm.get(k) is True for k in need):
            raise HomebaseError("出發前要確認三條使用條件：有人看著、路上淨空、門開著")
        point = _at(at)
        t = self.tracks
        if getattr(t, "via", None) != "duckd":
            raise HomebaseError(NOT_DUCKD)
        with self._lock:
            if self.running():
                raise HomebaseError("已經有任務在跑：先停止，或等它結束")
            self._count += 1
            m = {"id": self._count, "at": point, "stage": "head_up", "started_at": time.time(), "head": None,
                 "head_note": None, "head_look": False, "head_end": None, "power": None, "accepted": None, "progress": None, "events": [], "result": None,
                 "error": None, "exit_code": None, "stop_requested": None, "_stop": threading.Event(),
                 # 欄位一開始就要齊：任務執行緒之後才加新欄位，會讓正在轉 JSON 的 status() 丟例外
                 "_thread": None, "_look_before": NO_LOOK}
            self._m = m
        self.log("info", "點地圖出發：按了啟動，先抬頭、檢查電壓（目的地不記在紀錄裡）")
        th = threading.Thread(target=self._mission, args=(m,), name="navgo-mission", daemon=True)
        m["_thread"] = th
        th.start()
        return self.status()

    def stop(self, why: str) -> dict:
        """停止：先送操作者的 drive-stop，再關 stdin，2 s 內沒結束送 SIGTERM（ADR-0030 §4.3）。"""
        with self._lock:
            m = self._m
            if m is None or m["stage"] == "done":
                return {"stopped": False, "message": "沒有任務在跑", **self.status()}
            m["stop_requested"] = why
            m["_stop"].set()
            proc = self._proc
            stage = m["stage"]
        notes = []
        if stage == "running" or proc is not None:
            t = self.tracks
            try:
                if t is not None:
                    t.stop_mission()
            except TrackError as exc:  # 停不了要照實說；子行程那邊照樣關
                notes.append(f"停車指令沒送到：{exc}")
            self._end_proc(proc)
        th = m.get("_thread")
        if th is not None and th is not threading.current_thread():
            th.join(timeout=3.0)  # 讓任務執行緒讀完最後的 result、收好尾，回覆時狀態就是結束（最多等 3 s）
        msg = "已停止" if stage == "running" else "還沒出發，已取消"
        if notes:
            msg += "；" + "；".join(notes)
            with self._lock:
                m["error"] = "；".join(notes)
        return {"stopped": True, "message": msg, **self.status()}

    def close(self) -> None:
        if self.running():
            self.stop("控制台結束")
        self._close_serve()

    # ------------------------------------------------------------ 任務
    def _set(self, m: dict, **kw) -> None:
        with self._lock:
            m.update(kw)

    def _fail(self, m: dict, why: str) -> None:
        with self._lock:
            m.update(stage="done", error=why)
        self.log("warning", f"點地圖出發：{why}")  # why 本身已是「沒有出發：…」或「還沒出發，已取消」

    def _mission(self, m: dict) -> None:
        """任務執行緒。外面一層兜底：任何沒預料到的例外都停車、結束子行程、把任務標成結束，不會卡在「進行中」。"""
        try:
            self._mission_steps(m)
        except Exception as exc:  # noqa: BLE001 — 兜底，原因照實寫進任務狀態與紀錄
            self._crash(m, exc)

    def _crash(self, m: dict, exc: Exception) -> None:
        """控制台內部錯誤：子行程已開 → 先用操作者身分送 drive-stop，再照停止的順序結束子行程。
        紀錄只寫例外的類別名（訊息可能帶座標）。"""
        name = type(exc).__name__
        with self._lock:
            proc = self._proc
        if proc is None:
            note = "還沒開車"
        else:
            note = "已送停止"
            try:
                if self.tracks is not None:
                    self.tracks.stop_mission()
            except Exception as exc2:  # noqa: BLE001 — 停不了也要照實寫、照樣結束子行程
                note = f"停車指令沒送到（{type(exc2).__name__}）"
            try:
                self._end_proc(proc)
            except Exception:  # noqa: BLE001
                note += "；結束導航程式時也出錯"
            try:
                proc.stdout.close()  # 沒有人再讀了
            except (OSError, ValueError, AttributeError):
                pass
        why = f"控制台內部錯誤（{name}）；{note}"
        with self._lock:
            if self._proc is proc:
                self._proc = None
            if proc is not None and m.get("exit_code") is None:
                m["exit_code"] = proc.poll()
            m.update(stage="done", error=why)
        self.log("error", f"點地圖出發：{why}")
        logging.error("點地圖出發：任務執行緒出錯（%s）", name)

    def _mission_steps(self, m: dict) -> None:
        stop: threading.Event = m["_stop"]
        t = self.tracks
        try:
            # 1. 抬頭
            r = t.rise(RISE_HOLD_S)
            if "unknown cmd" in str(r.get("error") or ""):
                return self._fail(m, "執行中的 duckd 是舊版，沒有抬頭（rise），不出發")
            ok = r.get("reached") is True or (r.get("ok") and r.get("reason") in ("already", "renewed"))
            self._set(m, head={k: r.get(k) for k in ("reason", "reached", "already", "goal_deg", "actual_deg", "hold_until_s")})
            if not ok:
                return self._fail(m, "沒有出發：" + rise_text(r))
            if stop.is_set():
                return self._fail(m, "還沒出發，已取消")
            # 2. 等電壓反映頭的負載，再續約一次讀電壓與降頻
            self._set(m, stage="power")
            if stop.wait(self.settle_s):
                return self._fail(m, "還沒出發，已取消")
            r = t.rise(RISE_HOLD_S)
            if not (r.get("ok") and r.get("reason") in ("already", "renewed", "")):
                return self._fail(m, "沒有出發：" + rise_text(r))
            why, power = power_check(r)
            self._set(m, power=power)
            if why:
                return self._fail(m, "沒有出發：" + why)
            h = t.head_status()
            look = h.get("look") if isinstance(h, dict) else None
            m["_look_before"] = look.get("last") if isinstance(look, dict) else NO_LOOK
        except TrackError as exc:
            return self._fail(m, f"沒有出發：{exc}")
        with self._lock:
            if stop.is_set():
                m.update(stage="done", error="還沒出發，已取消")
                return
            m["stage"] = "starting"
            try:
                proc = self._spawn_run(m["at"])
            except OSError as exc:
                m.update(stage="done", error=f"叫不起 nav 的 python（{exc.strerror or exc}）：--nav-python 對嗎？")
                return
            self._proc = proc
        threading.Thread(target=self._renew, args=(m,), name="navgo-renew", daemon=True).start()
        self._read(m, proc)
        if m.get("_look_before", NO_LOOK) is not NO_LOOK:
            threading.Thread(target=self._head_end, args=(m,), name="navgo-head-end", daemon=True).start()

    def _head_end(self, m: dict) -> None:
        """任務結束後讀 duckd 的 `head.look.last`（A 線 #295）：頭有沒有抬回對話姿勢、沒抬的原因。
        和出發前的值一樣（這趟沒有看路請求）就是 `none`。不寫座標。"""
        before = m.get("_look_before")
        end = time.monotonic() + self.head_end_wait_s
        last = before
        while True:
            h = self.tracks.head_status() if self.tracks is not None else None
            look = h.get("look") if isinstance(h, dict) else None
            if isinstance(look, dict):
                last = look.get("last")
                if last != before and isinstance(last, dict) and not look.get("requested"):
                    view = {"state": "done", "rise": bool(last.get("rise")), "rise_veto": last.get("rise_veto"),
                            "why": last.get("why"), "veto_text": veto_text(last.get("rise_veto"))}
                    self._set(m, head_end=view)
                    if not view["rise"] and view["veto_text"]:
                        self.log("warning", f"點地圖出發：結束後頭沒有抬回對話姿勢（{view['veto_text']}）")
                    return
            if time.monotonic() >= end:
                break
            time.sleep(0.1)
        self._set(m, head_end={"state": "none" if last == before else "unknown"})

    def _spawn_run(self, point: list[float]):
        cmd = self._cmd(["run"]) + ["--at=" + ",".join(repr(v) for v in point)]
        return self._popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           cwd=str(self.home.nav_dir) if self.home.nav_dir else None, env=self.home._env())

    def _read(self, m: dict, proc) -> None:
        """一直讀 stdout（不塞住）；不是 JSON 的行略過。結束後照實記結束碼，沒有 result 就補送停止。"""
        size = 0
        for raw in proc.stdout:
            size += len(raw)
            if size > MAX_OUTPUT * 8:
                continue
            d = _json_obj(raw)
            if d is None:
                continue
            kind = d.get("type")
            with self._lock:
                if kind == "accepted":
                    m.update(accepted=d, stage="running")
                elif kind == "progress":
                    m.update(progress=d, stage="running")
                elif kind == "event":
                    m["events"] = (m["events"] + [d])[-EVENTS_KEEP:]
                elif kind == "result":
                    m["result"] = d
        rc = proc.wait()
        with self._lock:
            res = m["result"]
        why = None
        if res is None:  # 先補送停止、組好原因，再和「結束」一起寫（不留「已結束但沒有原因」的空檔）
            why = f"導航程式結束了但沒有回結果（結束碼 {rc}）"
            try:
                if self.tracks is not None:
                    self.tracks.stop_mission()
                    why += "；控制台已補送停止"
            except TrackError as exc:
                why += f"；補送停止也失敗：{exc}"
        with self._lock:
            self._proc = None
            m.update(exit_code=rc, stage="done")
            if why is not None:
                m["error"] = why
            if m.get("_look_before", NO_LOOK) is not NO_LOOK:
                m["head_end"] = {"state": "waiting"}  # 頁面看到結束時就知道還在等頭的結果
        if why is not None:
            self.log("error", f"點地圖出發：{why}")
        else:
            self.log("info", f"點地圖出發：結束（{'到了' if res.get('ok') else res.get('message') or res.get('cause') or res.get('code')}）")

    def _renew(self, m: dict) -> None:
        """任務中每 20 s 續約抬頭（像 deadman）。別人在控制頭（superseded）就停止續約，任務照跑。"""
        stop: threading.Event = m["_stop"]
        while not stop.wait(self.renew_s):
            with self._lock:
                if m["stage"] == "done":
                    return
            try:
                r = self.tracks.rise(RISE_HOLD_S)
            except TrackError as exc:
                self._set(m, head_note=f"續約抬頭失敗（{exc}）；任務照跑")
                continue
            reason = r.get("reason")
            if reason == "superseded":
                owner = r.get("owner")
                if owner == "nav_look":  # 導航程式在看路（A 線 #295）：正常，頭交給它，到了 duckd 自己抬回
                    self._set(m, head_note=None, head_look=True)
                else:
                    self._set(m, head_note=f"頭正由{OWNER_ZH.get(owner, '別的來源')}控制：不再續約抬頭，任務照跑")
                return
            if reason == "conversation":
                self._set(m, head_note="鴨子在對話：頭給對話用，續約照送，對話結束後會再抬起來")
            elif not r.get("ok"):
                self._set(m, head_note=f"續約抬頭沒成功（{rise_text(r)}）；任務照跑")
            else:
                self._set(m, head_note=None)

    def _end_proc(self, proc) -> None:
        if proc is None:
            return
        try:
            proc.stdin.close()  # stdin EOF：導航取消任務、送 drive-stop、寫位姿、印 result
        except (OSError, ValueError):
            pass
        try:
            proc.wait(timeout=self.stop_wait_s)
            return
        except subprocess.TimeoutExpired:
            pass
        proc.terminate()
        try:
            proc.wait(timeout=KILL_WAIT_S)
        except subprocess.TimeoutExpired:
            proc.kill()

    # ------------------------------------------------------------ 子行程（check、pose）
    def _cmd(self, args: list[str]) -> list[str]:
        h = self.home
        cmd = [h.nav_python, "-m", MODULE, *args, "--map", str(h.map_path)]
        if self.state_dir is not None:
            cmd += ["--state-dir", str(self.state_dir)]
        if h.duckd_socket:
            cmd += ["--socket", h.duckd_socket]
        return cmd

    def _invoke(self, args: list[str], point: list[float] | None) -> dict:
        cmd = self._cmd(args)
        if point is not None:
            cmd.append("--at=" + ",".join(repr(v) for v in point))
        name = " ".join(args)
        writes = args[0] == "pose" and args[1] != "show"
        unsure = "；有沒有寫入不知道，請重新讀取鴨子的位置" if writes else ""
        try:
            r = self._run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=self.timeout,
                          cwd=str(self.home.nav_dir) if self.home.nav_dir else None, env=self.home._env())
        except subprocess.TimeoutExpired as exc:
            raise HomebaseError(f"duck_nav tapgo {name} 超過 {self.timeout:g} 秒沒有回應{unsure}") from exc
        except OSError as exc:
            raise HomebaseError(f"叫不起 nav 的 python（{exc.strerror or exc}）：--nav-python 對嗎？") from exc
        out = r.stdout or b""
        if len(out) > MAX_OUTPUT:
            raise HomebaseError(f"duck_nav tapgo {name} 回的資料太大（{len(out)} bytes），不處理")
        data = _json_obj(out)
        if data is None:
            raise HomebaseError(f"duck_nav tapgo {name} 沒有回 JSON（exit {r.returncode}）{_tail(r.stderr)}{unsure}")
        _raise_error(f"tapgo {name}", data)
        if r.returncode not in (0, 1):
            raise HomebaseError(f"duck_nav tapgo {name} 結束碼 {r.returncode}{_tail(r.stderr)}{unsure}")
        return data

    def _serve_check(self, point: list[float]) -> dict:
        h = self.home
        if self._serve is None or not self._serve.alive() or self._serve.stale(h.map_path):
            self._close_serve()
            try:
                self._serve = _Serve(self._popen, self._cmd(["serve"]), h._env(), h.nav_dir, h.map_path)
            except OSError as exc:
                raise _ServeFailed from exc
        self._seq += 1
        data = self._serve.ask({"at": point, "id": self._seq}, self._seq, self.serve_timeout)
        _raise_error("tapgo check", data)
        data.pop("id", None)
        return data

    def _close_serve(self) -> None:
        if self._serve is not None:
            self._serve.close()
            self._serve = None
