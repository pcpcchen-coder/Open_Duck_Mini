"""委託單的出發流程（ADR-0035 §3.4.1、§5、§8）：準備 → 去程 → 叫人 → 回程或留在原地。

**預設不建立**：duckd 要加 `--errand-launch`；叫人的程式（`errand_call.py`）另外要 `--errand-call`，沒有就回 `call_not_available`、
不出發。**現在全部打開也不會出發**：正式的「起床了」音檔還沒有，`can_begin` 會回 `call_clip_missing`。

- tapgo 子行程、任務心跳、停止句、「停止句沒在聽就停車」、取消與收掉子行程都用 `VoiceMissions` 那一套。從準備到結束都佔著
  `missions.m`，所以同時只有一趟，這段時間用說的出發與移動會回 busy。
- 在場檢查 `_presence_code` 沒有改。預約的單子不查在場（查的是單子，在 `errand_service.py`）；「現在去叫」照查。
- 出發後任何失敗都停在原地、不重試。和 Nous 斷線不算失敗（使用者 2026-12-24：斷線照走）。
- 回程被出發前檢查擋下是**預期中的主要情況**：留在原地，照實記 `returned: "stayed"`。

執行緒：公開方法由委託單的執行緒呼叫，自己拿 core.lock；`step`、`cancel`、`leg_ended` 在控制迴圈裡、已經拿著 core.lock，
不寫檔、不等待。驗證層級：單元測試（假 tapgo、假的叫人、MockBody），沒有上 Pi、沒有實機。
"""
from __future__ import annotations

import logging
import math
import queue
import re
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from .presence import CONVERSATION_STATES
from .voice_mission import ANNOUNCE_GAP_S, ANNOUNCE_MAX_S, LISTEN_MAX_AGE_S, NavConfig, check_code

log = logging.getLogger("duckd.errand_launch")

#: 頭抬好之後等多久才走（使用者：「不出聲，抬頭等 3 秒就走。」）
HEAD_WAIT_S = 3.0
#: 停車抬頭看標籤、門口時，脖子＋頭（照範圍夾過）至少要抬這麼高才有用；感知端自己的門檻是 15°，這裡留餘裕
LOOK_POSE_MIN_DEG = 20.0
#: 座前對位的固定姿勢（`dock_look`，看矮標籤）不能用「抬得夠高」檢查；頭部範圍把它夾掉這麼多以上就看不到標籤（**暫定**，沒有量測）
DOCK_POSE_OFF_DEG = 3.0
#: 去程、回程的出發前準備最多多久；過了就用當時卡住的原因結束
PREPARE_MAX_S = 60.0
#: 路線檢查的結果最多用多久，過了重查
CHECK_FRESH_S = 30.0
#: 抬頭的停留多久續一次（`local_rise` 一次最長 60 s）
HOLD_S, HOLD_RENEW_S = 60.0, 20.0
#: 交接後多久沒有導航的任務心跳、也沒有結果，就當成導航沒回應
NAV_SILENT_S = 5.0
#: tapgo 自己會在 `accepted` 行的 `time_limit_s` 停下；再過這麼久還沒有結果才由這裡停。上限不寫死：開對位時比較長
RUN_GRACE_S = 30.0
#: tapgo 在 `progress` 行回報的 `paused_s`（這一趟沒算進它自己時限的累計等待）最多讓外層時限延長多少（暫定）。
#: 導航的理論最長：回充確認窗每次 5＋120＋30＋5 s、最多 3 次＝480 s（`duck_nav/dock_confirm.py`），加上路上有人跟鴨子講話、
#: 一趟累計最多等 300 s（使用者 2026-12-25 採用的建議）＝780 s，留一點餘裕
RUN_PAUSE_MAX_S = 900.0
#: 走到一半等對話、等完要接著走時請 duck-voice 說一句（「我繼續走了」）。導航在 `progress` 行的 `resumes` 累計次數；多的不理
RESUME_SAY, RESUMES_MAX = "resume", 99
#: 一張單子最多說幾次「我繼續走了」（**暫定**，沒有實測依據）：導航回報錯了也不會一直講。超過就不說、照走
RESUME_SAYS_MAX = 5
#: 累計等待不會比時間走得快；兩行 progress 的間隔會抖，每一行容許多這麼多
RUN_PAUSE_SLACK_S = 2.0
#: 停車時讀不到或超過傾角持續多久才算數（同行駛中的 1 s）
TILT_HOLD_S = 1.0
#: 結束後子行程還在：多久送 SIGTERM、多久強制結束
REAP_TERM_S, REAP_KILL_S = 2.0, 5.0
#: duckd 要結束時：等 tapgo 自己退出多久送 SIGTERM、多久強制結束
CLOSE_TERM_S, CLOSE_KILL_S = 2.0, 3.0
#: 休息時段收尾：最多等履帶關扭力多久才放下頭
REST_WAIT_S = 15.0

#: 叫幾次、隔幾秒（使用者 2026-12-24）；叫人的程式超過預定時間這麼久沒說結束就停掉它
CALL_TIMES, CALL_INTERVAL_S, CALL_GRACE_S = 3, 30.0, 30.0
#: 一次叫人從送出到播完最多多久（errand_call.py 的兩段期限）
CALL_SAY_MAX_S = 20.0
#: 對話暫停最多讓叫人的時限延長多少（不照單全收叫人程式回的數字）
CALL_PAUSE_MAX_S = 300.0
#: 叫人的程式每圈都出錯時，多久記一次
CALLER_LOG_EVERY_S = 60.0
CALL_RESULTS = ("answered", "no_answer", "not_listening", "not_played", "interrupted")
#: 有叫到（至少播完一次），但這張單子算失敗的結果 → 單子的原因
CALL_FAILED = {"not_played": "call_not_played", "not_listening": "call_not_listening", "interrupted": "call_interrupted"}

#: 安全原因：回程遇到也算這張單子失敗
#: 車停著的時候控制台接手開車、借走匯流排、或開了自己的導航（控制台優先）
TAKEN_OVER = "operator_took_over"
SAFETY = ("tilt", "tilt_unknown", "low_voltage", "drive_mismatch", "estop", "fallen")
#: 導航說這一趟是被人停下或被接手的（`duck_nav/errand.py` 的 HUMAN_STOP，加上不知道被誰停的）：就算結果寫要叫，也不叫
HUMAN_STOP = ("local_voice", "operator_preempted", "console_override", "console_gone", "stopped_externally")
#: 出發前就在目標點上：不走路，直接叫（使用者 2026-12-25：「直接叫」）
HERE = "already_here"
#: `room_reached`：進了目的地房間、但被擋在目標點之前，就地叫（使用者 2026-12-25：「叫。」；由導航判定）
GO_CALL = {"arrived": "inside", "room_reached": "inside", "door_closed": "at_door", "room_unreachable": "at_door",
           "not_reached": "none", "not_started": "none", "stopped": "none"}
RETURN_CODES = ("docked", "dock_unconfirmed", "return_failed", "not_started", "stopped")
_NAME = re.compile(r"^[a-z0-9_]{1,48}$")
_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")


class Caller(Protocol):
    """叫人與聽回答（實作：`errand_call.LocalCaller`）。介面說明在 `robot/duckd/README.md`。都在 core.lock 裡呼叫，不能等待。"""

    def ready(self) -> str | None:
        """None＝可以叫；否則是原因代碼（例如本機「起床了」的檔案不在）。沒有這個就不出發。"""

    def start(self, request: dict) -> None:
        """{"errand_id", "place", "where": "inside"|"at_door", "times", "interval_s"}。沒有姓名。"""

    def poll(self, nous_connected: bool) -> dict:
        """{"phase": "calling"|"ended", "calls": 播完幾次, "result": CALL_RESULTS 之一, "paused_s": 對話暫停了多久}"""

    def step(self, now: float) -> None:
        """控制迴圈每一圈都叫，沒有單子時也叫。"""

    def stop(self, cause: str) -> None:
        """馬上停止出聲與聽回答。可以重複呼叫。"""


@dataclass
class LaunchConfig:
    """`return_home`：叫完要不要試著回充電座（`--errand-return-home`）。`dock_align`：回程座前看標籤對位（`--errand-dock-align`）。全部預設關。"""
    nav: NavConfig
    return_home: bool = False
    find_tags: bool = False
    door_look: bool = False
    dock_align: bool = False


def tapgo_args(cfg: LaunchConfig, action: str, leg: str, place: str, mission_id: str | None = None) -> list[str]:
    """委託單的 tapgo 參數**只在這裡組**。`leg`：go／return。直行速度不從這裡給：導航自己讀設定頁的導航速度，
    叫人起床沒有例外（使用者 2026-12-27）。"""
    nav = cfg.nav
    cmd = nav.base(action) + nav.target("return_home" if leg == "return" else "go_to", place) + ["--errand", "--front-camera"]
    if cfg.dock_align and leg == "return":
        cmd.append("--dock-align")  # check 也要帶：地圖上沒有充電座的標籤時，出發前就知道
    if cfg.find_tags:
        cmd.append("--find-tags")  # check 也要帶：不帶的話，遠處回座只算里程，會被當成太遠擋下
    if action != "run":
        return cmd
    cmd += ["--origin", "voice", "--mission-id", str(mission_id)]
    if nav.odom_cal is not None:
        cmd += ["--odom-cal", str(nav.odom_cal)]
    if nav.settings_dir is not None:
        cmd += ["--settings-dir", str(nav.settings_dir)]
    if cfg.door_look and leg == "go":
        cmd.append("--door-look")
    return cmd


def _name(*codes) -> str | None:
    return next((c for c in codes if isinstance(c, str) and _NAME.match(c)), None)


def position_ok(out: dict) -> bool:
    """`tapgo check` 說已經在目標點上時，位置準不準（它判斷 `already_here` 時沒有比誤差）。缺欄位就是不知道，不能在這裡出聲。"""
    start = out.get("start")
    sigma, limit = start.get("sigma_xy") if isinstance(start, dict) else None, out.get("limit_sigma_m")
    return all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (sigma, limit)) and 0 <= sigma < limit


def leg_info(out: dict | None, leg: str) -> dict | None:
    """結果行的 `errand` 段；欄位不對、彼此矛盾都回 None（不猜）。"""
    info = (out or {}).get("errand")
    if not isinstance(info, dict) or info.get("leg") != leg:
        return None
    code = info.get("code")
    if leg == "go":
        if not isinstance(code, str) or GO_CALL.get(code) != info.get("call") or (code == "arrived") != (out.get("ok") is True):
            return None
    elif code not in RETURN_CODES or (code == "docked") != (out.get("ok") is True):
        return None
    ids = {k: v if isinstance(v := info.get(k), str) and _ID.match(v) else None for k in ("door", "near")}
    return {"code": code, "call": info.get("call"), **ids}


class ErrandLauncher:
    """`errand_service.Launcher` 的實作。"""

    def __init__(self, core, cfg: LaunchConfig, caller: Caller | None = None, clock: Callable[[], float] = time.monotonic):
        self.core, self.cfg, self.caller, self.clock = core, cfg, caller, clock
        self.r: dict | None = None  # 進行中的這一趟
        self._ended: tuple[str, dict] | None = None  # 上一趟的 (單號, poll 的回覆)
        self._procs: list[list] = []  # 已經有結果、還沒退出的子行程：[proc, 從什麼時候, 做到哪一步]
        self._rest_at: float | None = None
        self._caller_log_at: float | None = None  # 上次記下「叫人的程式出錯」的時間
        self._checks: queue.Queue = queue.Queue()
        self._n = 0
        core.missions.launcher = self

    @property
    def available(self) -> bool:
        """有沒有可能出發（給設定頁看）。"""
        return self.caller is not None and self.cfg.nav.front_camera

    @property
    def returns_home(self) -> bool:
        return self.cfg.return_home and self.cfg.nav.dock_installed

    def crash(self, now: float) -> None:
        """出發流程自己出例外（`VoiceMissions.guard` 呼叫）：停車、收掉 tapgo、停止叫人、放開任務，記成 `internal_error`。
        每一步各自接住例外，前一步失敗不擋後一步。"""
        r, self.r, ms = self.r, None, self.core.missions
        m = (r or {}).get("m") or (ms.m if ms.m is not None and ms.m.get("errand") else None)
        if r is None and m is None:
            return  # 沒有進行中的單子：不碰別人的車
        if r is not None:  # 先記結果：後面不管哪一步出錯，單子都有結局
            self._ended = (r["id"], {"phase": "ended", "ok": False, "reason": "internal_error", "outcome": r.get("outcome") or {}})
            if not r.get("engaged_before", True):
                self._rest_at = now

        def collect():
            p = (m or {}).get("proc")
            if p is not None and not any(x[0] is p for x in self._procs):
                self._procs.append([p, now, 0])
                p.close_stdin()

        def release():
            if ms.m is not None and ms.m.get("errand"):
                ms.m = None
            if m is not None and ms.hb is not None and ms.hb["id"] == m.get("id"):
                ms._end_hb(now)

        for step in (lambda: ms._operator_stop(now, "internal_error"), collect, lambda: self.caller and self.caller.stop("internal_error"), release):
            try:
                step()
            except Exception:  # noqa: BLE001
                log.exception("出發流程出錯後的收尾有一步失敗")

    def close(self) -> None:
        """duckd 要結束：等 tapgo 退出，不肯的收掉。不拿著 core.lock 等。"""
        with self.core.lock:
            procs = [x[0] for x in self._procs]
            p = self.r["m"].get("proc") if self.r is not None else None
            if p is not None and p not in procs:
                procs.append(p)
        t0, termed = time.monotonic(), False
        for p in procs:
            p.close_stdin()
        while (left := [p for p in procs if p.poll() is None]):
            waited = time.monotonic() - t0
            if waited > CLOSE_KILL_S:
                for p in left:
                    p.kill()
                return
            if waited > CLOSE_TERM_S and not termed:
                termed = True
                for p in left:
                    p.terminate()
            time.sleep(0.05)

    # ------------------------------------------------------------ Launcher：委託單的執行緒
    def can_begin(self, e: dict) -> str | None:
        with self.core.lock:
            now, c = self.clock(), self.core
            if not self.cfg.nav.front_camera:
                return "front_camera_off"
            if self.caller is None:
                return "call_not_available"
            if (why := self._caller_ready()) is not None:
                return why
            if c.tracks is None:
                return "drive_not_available"
            if c.stopping:
                return "duckd_stopping"
            if c.arbiter.estop_reason:
                return "estop"
            if c.arbiter.fallen:
                return "fallen"
            # 控制台優先、別的任務先跑完：在時間窗內等
            if (self.r is not None or self._procs or c.missions.active() or c.missions.hb is not None or c.drive_moves.active()
                    or c.bus_lent is not None or c._releasing_until is not None or c._nav_requested(now)
                    or c.tracks_active() or c.tracks.owner_view(now) is not None):
                return "busy"
            if not e.get("attended") and self._talking():
                return "busy"  # 有人在跟鴨子說話
            return None

    def begin(self, e: dict) -> None:
        with self.core.lock:
            now = self.clock()
            self._ended = self._rest_at = None
            self.r = {"id": e["id"], "place": e["place"], "attended": bool(e.get("attended")), "outcome": {}, "engaged_before": self.core.engaged,
                      "began": now, "hold_at": now}
            self.core.missions.guard(now, self._begin, now)

    def _begin(self, now: float) -> None:
        self._enter("prepare", "go", now)
        out = self.core.local_rise(now, auto=True, hold_s=HOLD_S)
        if not out["ok"]:
            self._end(now, False, _name(out.get("reason")) or "engage_failed")

    def depart(self, e: dict) -> None:
        with self.core.lock:
            now, r = self.clock(), self.r
            if r is None or r["id"] != e["id"] or r["stage"] != "prepare" or r["m"]["state"] != "errand":
                return
            self.core.missions.guard(now, self._depart, now)

    def _depart(self, now: float) -> None:
        # 到了才發現不能叫就太晚了，開車前一刻再問一次
        code = self._taken_over(now) or self._blocked(now) or self._safety(now) or self._caller_ready()
        if code is not None:
            self._end(now, False, code)
        elif self.r["here"]:
            log.warning("委託單 %s：已經在 %s，不走路，直接叫", self.r["id"], self.r["place"])
            self.r["outcome"].update(go=HERE, near=self.r["place"])
            self._start_calling(self.r, now, "inside")
        else:
            self._spawn(now)

    def stop(self, errand_id: str, cause: str) -> None:
        with self.core.lock:
            if self.r is not None and self.r["id"] == errand_id:
                now = self.clock()
                self.core.missions.guard(now, self.cancel, now, cause)

    def poll(self, errand_id: str) -> dict:
        with self.core.lock:
            r = self.r
            if r is not None and r["id"] == errand_id:
                if r["stage"] != "prepare":
                    return {"phase": "running"}
                return {"phase": "ready" if r.get("ready") else "preparing"}
            if self._ended is not None and self._ended[0] == errand_id:
                return dict(self._ended[1])
            return {"phase": "ended", "ok": False, "reason": "launcher_lost"}

    # ------------------------------------------------------------ 控制迴圈
    def step(self, now: float) -> None:
        if self.caller is not None:
            try:
                self.caller.step(now)
            except Exception:  # noqa: BLE001 叫人的程式出錯：當成沒播出來，不影響停車與收尾
                calling = self.r is not None and self.r["stage"] == "calling"
                if calling or self._caller_log_at is None or now - self._caller_log_at >= CALLER_LOG_EVERY_S:
                    self._caller_log_at = now
                    log.exception("叫人的程式出錯（%s）", f"委託單 {self.r['id']} 叫人中" if calling else "沒有在叫人")
                if calling:
                    self._stop_caller("call_failed")
                    self._call_ended(self.r, now, "not_played")
        p = self.core.percept
        for x in (p.take_say_results() if hasattr(p, "take_say_results") else ()):
            log.info("任務 %s 途中說話（第 %d 次）：%s", x["id"], x["n"], x["reason"] or x["status"])  # 只記錄，不影響走
        self._reap(now)
        self._rest_step(now)
        r = self.r
        if r is None:
            return
        if r["m"]["state"] == "running":
            self._watch_run(r, now)
            return
        bad = self._safety(now)
        if bad not in ("estop", "fallen") and self._taken_over(now) is not None:
            self._not_going(now, TAKEN_OVER)  # 不用操作者身分停車：車現在是控制台的
            return
        self._own_heartbeat(now)
        if bad is not None:
            self.cancel(now, bad)
            return
        if now - r["hold_at"] >= HOLD_RENEW_S and self.core.engaged:
            r["hold_at"] = now
            self.core.local_rise(now, hold_s=HOLD_S)  # 不帶 auto：叫人途中頭被放下就不再接手
        if r["stage"] == "calling":
            self._call_step(r, now)
        else:
            self._prepare_step(r, now)

    def cancel(self, now: float, cause: str) -> bool:
        """停在原地。喊停、Nous 的停止、取消單子、安全原因都走這裡；不重試。回傳有沒有東西被停下。"""
        r = self.r
        if r is None:
            return False
        ms, m = self.core.missions, r["m"]
        ms._operator_stop(now, cause)
        if m["state"] == "running":
            m["cancel_cause"] = m.get("cancel_cause") or cause
            ms._kill(m, now)  # 等導航寫完位姿、印出結果；不肯結束的由 VoiceMissions 送 SIGTERM、SIGKILL
        else:
            self._end(now, False, cause)
        return True

    def leg_ended(self, now: float, out: dict | None, reason: str | None = None) -> None:
        """tapgo run 有結果了，或沒有結果就退出（`out` 是 None）。"""
        r = self.r
        m, o = r["m"], out or {}
        m["state"] = "errand"
        if m.get("stop_at") is not None:  # 喊停之後才收到的結果（包括剛好走到、剛好接上）：這一趟已經取消
            m["cancel_cause"] = m.get("cancel_cause") or "local_voice"
        p = m.get("proc")
        if p is not None and p.poll() is None:
            self.core.missions._kill(m, now)
            self._procs.append([p, now, 0])
        info = leg_info(out, r["leg"])
        codes = (o.get("cause"), m.get("cancel_cause"))
        cause = next((c for c in codes if c in SAFETY), None) or _name(m.get("cancel_cause"), o.get("cause"))
        why = cause or _name(o.get("code"), o.get("reason"))
        if info is not None:
            r["outcome"].update({k: info[k] for k in ("door", "near") if info[k] is not None})
        if r["leg"] == "go":
            self._go_ended(r, now, info, m.get("cancel_cause") is not None, why if out is not None else cause or reason or "nav_exited")
            return
        stopped = m.get("cancel_cause") is not None or cause in SAFETY or info is None or info["code"] == "stopped"
        r["outcome"]["returned"] = "return_failed" if info is None or info["code"] == "stopped" else \
            "stayed" if info["code"] == "not_started" else info["code"]
        if r["outcome"]["returned"] != "docked":
            r["outcome"]["return_reason"] = why or (reason or "nav_exited" if out is None else "nav_bad_output" if info is None else info["code"])
        self._end(now, not stopped, (why or r["outcome"].get("return_reason")) if stopped else None)

    def accepted(self, now: float, out: dict) -> None:
        """tapgo 的 `accepted` 行：外層的上限跟著它回的 `time_limit_s`；去程的巡航速度記下來，只是紀錄、不拿來判斷。"""
        speed = out.get("speed_mps")
        if self.r["leg"] == "go" and isinstance(speed, (int, float)) and not isinstance(speed, bool) and 0 < speed < 1:
            self.r["outcome"]["speed_mps"] = round(float(speed), 3)
        limit = out.get("time_limit_s")
        if isinstance(limit, (int, float)) and not isinstance(limit, bool) and math.isfinite(limit) and limit > 0:
            self.r["m"]["deadline"] = now + limit + RUN_GRACE_S

    def progress(self, now: float, out: dict) -> None:
        """tapgo 的 `progress` 行。"""
        self._resumed(out)
        self._paused(now, out)

    def _resumed(self, out: dict) -> None:
        """`resumes` 變大＝剛等完一段對話、要接著走：請 duck-voice 說一句。只送一次、不等結果；沒有音檔、喇叭被佔用就是不說，照走。"""
        m, v = self.r["m"], out.get("resumes")
        if not isinstance(v, int) or isinstance(v, bool) or not m.get("resumes", 0) < v <= RESUMES_MAX:
            return
        m["resumes"] = v
        if m.get("killed") or m.get("stop_at") is not None:
            return  # 已經被叫停：不能說「我繼續走了」
        said = self.r["resume_says"] = self.r.get("resume_says", 0) + 1
        if said > RESUME_SAYS_MAX:
            if said == RESUME_SAYS_MAX + 1:
                log.warning("委託單 %s：「我繼續走了」已經說了 %d 次，這張單子不再說", self.r["id"], RESUME_SAYS_MAX)
            return
        try:
            self.core.voice.mission_say(m["id"], v, RESUME_SAY)
        except Exception:  # noqa: BLE001 說不出來不能影響走路
            log.exception("委託單 %s：送不出「繼續走」的提示", self.r["id"])

    def _paused(self, now: float, out: dict) -> None:
        """累計等待 `paused_s` 讓外層的上限跟著延長。沒有這一欄（舊的導航）就不延長。
        不照單全收：不是數字、變小、或增加得比時間還快的那一筆不採用，沿用上一個值。"""
        if "paused_s" not in out:
            return
        m, v = self.r["m"], out["paused_s"]
        last, at = m.get("paused") or (0.0, m["t_spawn"])
        if (isinstance(v, (int, float)) and not isinstance(v, bool)  # NaN、無限大過不了下面的比較
                and last <= v <= min(last + now - at + RUN_PAUSE_SLACK_S, now - m["t_spawn"])):
            m["paused"] = (float(v), now)
        elif not m.get("paused_bad"):
            m["paused_bad"] = True
            log.warning("委託單 %s：導航回報的 paused_s 不合理（%.40r，上一個 %.1f s），不採用", self.r["id"], v, last)

    # ------------------------------------------------------------ 各階段
    def _enter(self, stage: str, leg: str, now: float) -> None:
        """換階段：佔住任務，開始送這一段的任務心跳（停止句從準備時就在聽）。"""
        r, ms = self.r, self.core.missions
        r.update(stage=stage, leg=leg, t_stage=now, ready=False, here=False, head_at=None, check=None, checking=None, waiting=None, tilt_at=None)
        mid = f"{r['id']}_{leg}"
        phase = {"prepare": "preparing", "calling": "calling", "return": "returning"}[stage]
        r["m"] = {"state": "errand", "errand": True, "kind": "return_home" if stage == "return" else "go_to", "place": r["place"], "rid": None,
                  "id": mid, "phase": phase, "t_request": now, "pi_gap0": ms._pi_gap()}
        ms.m = r["m"]
        self._own_heartbeat(now)

    def _own_heartbeat(self, now: float) -> None:
        m, ms = self.r["m"], self.core.missions
        if ms.hb is None or ms.hb["id"] != m["id"]:
            ms._end_hb(now)
            ms.hb = {"id": m["id"], "origin": "voice", "phase": m["phase"], "until": now + 1.0, "by": "duckd"}

    def _prepare_step(self, r: dict, now: float) -> None:
        """去程與回程出發前都走這裡。"""
        if r["attended"] and r["leg"] == "go":
            if self.core.missions._presence_code(now) is not None:
                self._end(now, False, "conversation_ended")
                return
            if not self._announced(r, now):
                if now - r["began"] >= ANNOUNCE_MAX_S and r.get("spoke_end") is None:
                    self._end(now, False, "announce_timeout")
                    return
        failed = self._take_check(r)
        if failed is not None:
            self._not_going(now, failed)
            return
        r["waiting"] = self._blocked(now)
        if r["waiting"] is None:
            r["t_stage"] = now
            if r["leg"] == "return":
                self._spawn(now)
            else:
                r["ready"] = True  # 等委託單把「用過了」寫進檔案，再叫 `depart`
            return
        r["ready"] = False
        if now - r["t_stage"] >= PREPARE_MAX_S:
            self._not_going(now, r["waiting"])

    def _not_going(self, now: float, code: str) -> None:
        """不出發或不再往下做。回程＝留在原地、照樣算完成（人已經叫了）；其他＝這張單子失敗。"""
        if self.r["stage"] == "return":
            self.r["outcome"].update(returned="stayed", return_reason=code)
            self._end(now, True, None)
        else:
            self._end(now, False, code)

    def _blocked(self, now: float) -> str | None:
        """現在還不能出發的原因；None＝可以。會順便開路線檢查。"""
        c, r = self.core, self.r
        if self._procs:
            return "busy"
        if c._releasing_until is not None or not c.engaged:
            r["head_at"] = None
            return "head_not_engaged"
        if self._talking() and not (r["attended"] and r["leg"] == "go"):
            r["head_at"] = None
            return "conversation"  # 說話時頭給對話用，看不了路
        if c._rise is not None:
            r["head_at"] = None
            return "head_not_raised"
        if r["head_at"] is None:
            r["head_at"] = now
        if (code := c.missions._body_code(now)) is not None:
            return code
        L = c.missions.listen
        if L is None or L["id"] != r["m"]["id"] or L["listening"] is not True or now - L["t"] > LISTEN_MAX_AGE_S:
            return "voice_not_listening"
        if r["check"] is None or now - r["check"] > CHECK_FRESH_S:
            self._start_check(r, now)
            return "checking"
        if r["attended"] and r["leg"] == "go" and not self._announced(r, now):
            return "announcing"
        return "head_not_raised" if now - r["head_at"] < HEAD_WAIT_S else None

    def _announced(self, r: dict, now: float) -> bool:
        """「現在去叫」照舊複誦（同 `VoiceMissions._announce_step`）：開始準備之後才講的那一段說完，再等 3 s。"""
        speaking = self.core.presence.state == "speaking"
        if not speaking:
            r["armed"] = True
            if r.get("spoke") and r.get("spoke_end") is None:
                r["spoke_end"] = now
        elif r.get("armed") and r.get("spoke_end") is None:
            r["spoke"] = True
        return r.get("spoke_end") is not None and not speaking and now - r["spoke_end"] >= ANNOUNCE_GAP_S

    def _start_check(self, r: dict, now: float) -> None:
        if r["checking"] is not None:
            return
        self._n += 1
        n = r["checking"] = self._n
        r["check_at"] = now
        cmd, env, check = tapgo_args(self.cfg, "check", r["leg"], r["place"]), self.cfg.nav.env(), self.core.missions.check

        def work():
            try:
                out = check(cmd, env)
            except Exception:  # noqa: BLE001
                out = {"ok": False, "code": "check_failed"}
            self._checks.put((n, out))

        self.core.missions.starter(work)

    def _take_check(self, r: dict) -> str | None:
        """收檢查結果；沒過回原因代碼。"""
        while True:
            try:
                n, out = self._checks.get_nowait()
            except queue.Empty:
                return None
            if n != r["checking"]:
                continue  # 上一段或上一趟的
            r["checking"] = None
            code = check_code(out) if isinstance(out, dict) else "check_failed"
            r["here"] = code == HERE and r["leg"] == "go"
            if r["here"]:
                if not position_ok(out):
                    return "too_far_uncertain"
                r["check"] = r["check_at"]
                continue
            if code is not None:
                return _name(code) or "check_failed"
            if (why := self._look_pose_why(r, out)) is not None:
                return why
            r["check"] = r["check_at"]

    def _look_pose_why(self, r: dict, out: dict) -> str | None:
        """停車看的姿勢看不看得到標籤或門口；一定要看到卻看不到就回原因代碼，不出發。

        - 路上找標籤、看門口：`tapgo check` 回 `look_pose: "look_up"`＝導航會要固定姿勢；沒回＝舊的導航，會抬到使用者設定的
          對話姿勢。要抬得夠高。平常只是輔助，不夠時記下來照走；但回程只算里程過不了、靠標籤才過的（`tag_check.ok`），不夠就不走。
        - 座前對位（只有回程）：一定要看到標籤，不要開回去停在充電座前面。`dock_look_pose` 是導航會要的姿勢；沒回＝舊的導航，
          和路上用同一個姿勢、同一個標準。"""
        cfg, back = self.cfg, r["leg"] == "return"
        path = "look_up" if out.get("look_pose") == "look_up" else "talk"
        if back and cfg.dock_align:
            dock = out.get("dock_look_pose")
            if dock is None or dock == "look_up":
                if not self._high_enough(r, dock or path):
                    return "look_pose_too_low"
            else:
                off = self.core.pose_off_deg(dock) if isinstance(dock, str) else None
                if off is None or off > DOCK_POSE_OFF_DEG:
                    log.warning("委託單 %s：座前對位的姿勢 %r %s，看不到充電座的標籤", r["id"], dock,
                                "這一版 duckd 不認得" if off is None else f"被頭部範圍夾掉 {off:.0f}°")
                    return "dock_pose_unavailable"
        if cfg.find_tags or (cfg.dock_align if back else cfg.door_look):  # 導航的 `--dock-align` 也會在路上找標籤
            tags = out.get("tag_check")
            if not self._high_enough(r, path) and back and isinstance(tags, dict) and tags.get("ok") is True:
                return "look_pose_too_low"
        return None

    def _high_enough(self, r: dict, pose: str) -> bool:
        deg = self.core.up_pitch_deg(pose)
        if deg >= LOOK_POSE_MIN_DEG - 1e-6:
            return True
        if r["outcome"].get("look_pose") != "too_low":
            r["outcome"]["look_pose"] = "too_low"
            log.warning("委託單 %s：停車抬頭看的姿勢只有 %.0f°（%s），要 %.0f° 以上，看不到標籤或門口", r["id"], deg, pose, LOOK_POSE_MIN_DEG)
        return False

    def _spawn(self, now: float) -> None:
        r, ms = self.r, self.core.missions
        m = r["m"]
        r["stage"] = "running"
        try:
            m["proc"] = ms.spawn(tapgo_args(self.cfg, "run", r["leg"], r["place"], m["id"]), self.cfg.nav.env())
        except Exception as exc:  # noqa: BLE001
            log.error("委託單 %s：開不了 tapgo run：%r", r["id"], exc)
            self.leg_ended(now, None, "nav_start_failed")
            return
        m.update(state="running", t_spawn=now, handed_over=False, terminal=False)
        log.warning("委託單 %s：開 tapgo run（%s）", r["id"], r["leg"])

    def _run_safety(self, m: dict) -> str | None:
        """這一段行駛從開始到現在，duckd 自己看到的安全原因。"""
        c = self.core
        bad = "estop" if c.arbiter.estop_reason else "fallen" if c.arbiter.fallen else None
        s = c.tracks.last_stop if c.tracks is not None else None
        if bad is None and s is not None and s.get("t", 0.0) >= round(m["t_spawn"], 3) and s.get("cause") in SAFETY:
            bad = s["cause"]
        v = c.read_throttled()
        # 頭部的低電壓保護（安全門檻，預設 6.6 V）先發生時，履帶是跟著頭放開而停的，導航只看得到「被操作者停」：原因在這裡記對
        if bad is None and ((v is not None and v & 0x1) or (c.reading is not None and "low_voltage" in (c.reading.faults or ()))):
            bad = "low_voltage"
        return bad

    def _watch_run(self, r: dict, now: float) -> None:
        """行駛中：履帶自己會停；這裡確保 tapgo 也收掉，單子記得到原因。"""
        m, c = r["m"], self.core
        if m.get("killed"):
            return
        bad = self._run_safety(m)
        if bad is None:
            hb = c.missions.hb
            if not m["handed_over"] or (hb is not None and hb["id"] == m["id"]):
                m["beat_at"] = now
            elif now - m["beat_at"] > NAV_SILENT_S:
                bad = "nav_silent"
        paused = min((m.get("paused") or (0.0,))[0], RUN_PAUSE_MAX_S)
        if bad is None and m.get("deadline") is not None and now > m["deadline"] + paused:
            bad = "nav_timeout"
        if bad is not None:
            self.cancel(now, bad)

    def _go_ended(self, r: dict, now: float, info: dict | None, cancelled: bool, why: str | None) -> None:
        if info is not None:
            r["outcome"]["go"] = info["code"]
        here = info is not None and info["code"] == "not_started" and why == HERE
        if cancelled or info is None or (info["call"] == "none" and not here):
            self._end(now, False, why or ("nav_bad_output" if info is None else info["code"]))
            return
        # 安全原因、被人停下或接手而結束的一律不叫，不管導航的結果寫要不要叫；duckd 剛看到、導航還不知道的也算
        bad = why if why in SAFETY + HUMAN_STOP else self._run_safety(r["m"]) or self._taken_over(now)
        if bad is not None:
            self._end(now, False, bad)
            return
        if here:  # 出發前檢查（30 秒內、位置準）過了，tapgo 再查一次時剛好算在點上：車沒有動，一樣直接叫
            r["outcome"].update(go=HERE, near=r["place"])
        self._start_calling(r, now, "inside" if here else info["call"])

    def _start_calling(self, r: dict, now: float, where: str) -> None:
        r["outcome"]["call"] = where
        self._enter("calling", "return", now)
        try:
            self.caller.start({"errand_id": r["id"], "place": r["place"], "where": where, "times": CALL_TIMES,
                               "interval_s": CALL_INTERVAL_S})
        except Exception:  # noqa: BLE001
            log.exception("委託單 %s：開始叫人失敗", r["id"])
            self._call_ended(r, now, "not_played")

    def _call_step(self, r: dict, now: float) -> None:
        try:
            st = self.caller.poll(bool(self.core.connected and self.core.arbiter.lease_ok))
            calls, ended, result = st.get("calls"), st["phase"] == "ended", st.get("result")
            limit = CALL_TIMES * (CALL_INTERVAL_S + CALL_SAY_MAX_S) + CALL_GRACE_S
            limit += min(max(float(st.get("paused_s") or 0.0), 0.0), CALL_PAUSE_MAX_S)  # 暫停的時間不算
        except Exception:  # noqa: BLE001
            log.exception("委託單 %s：叫人的程式出錯", r["id"])
            self._stop_caller("call_failed")
            self._call_ended(r, now, "not_played")
            return
        if isinstance(calls, int) and not isinstance(calls, bool) and 0 <= calls <= CALL_TIMES:
            r["outcome"]["calls"] = calls
        if ended:
            self._call_ended(r, now, result if result in CALL_RESULTS else "not_played")
        elif not now - r["t_stage"] <= limit:
            self._end(now, False, "call_timeout")

    def _call_ended(self, r: dict, now: float, result: str) -> None:
        r["outcome"]["answer"] = result
        if result in CALL_FAILED:  # 沒叫到人、聽不到回答、被對話打斷太久：不算完成，也不回去，等人處理
            self._end(now, False, CALL_FAILED[result])
        elif not self.returns_home:
            r["stage"] = "return"
            self._not_going(now, "return_off")
        else:
            self._enter("return", "return", now)

    def _end(self, now: float, ok: bool, reason: str | None) -> None:
        r, ms = self.r, self.core.missions
        if r["stage"] == "calling":
            self._stop_caller(reason or "ended")
        out = r["outcome"]
        if out.get("call") and out.get("answer") in ("answered", "no_answer", "not_listening", "interrupted"):
            out.setdefault("returned", "stayed")
            if out["returned"] == "stayed":
                out.setdefault("return_reason", reason or "return_off")
        self.r = None
        if ms.hb is not None and ms.hb["id"] == r["m"]["id"]:
            ms._end_hb(now)
        if ms.m is r["m"]:
            ms.m = None
        self._ended = (r["id"], {"phase": "ended", "ok": ok, "reason": reason, "outcome": out})
        if not r["engaged_before"]:
            self._rest_at = now
        log.warning("委託單 %s：流程結束（%s）%s", r["id"], "完成" if ok else reason, out)

    # ------------------------------------------------------------ 共用
    def _talking(self) -> bool:
        return self.core.presence.state in CONVERSATION_STATES

    def _taken_over(self, now: float) -> str | None:
        """控制台優先（只在車停著的階段看；行駛中由導航自己讓開）。"""
        c, hb = self.core, self.core.missions.hb
        owner = c.tracks.owner_view(now) if c.tracks is not None else None
        if (c.bus_lent is not None or (owner is not None and owner.get("source") == "operator")
                or (hb is not None and hb["origin"] == "console" and hb["id"] != self.r["m"]["id"])):
            return TAKEN_OVER
        return None

    def _safety(self, now: float) -> str | None:
        """車停著的時候（準備、叫人、回程前）。準備中的電壓與傾角另外由 `_body_code` 等到好為止。"""
        c, r = self.core, self.r
        if c.arbiter.estop_reason:
            return "estop"
        if c.arbiter.fallen:
            return "fallen"
        v, t = c.read_throttled(), c.tracks
        if v is not None and v & 0x1:
            return "low_voltage"
        if t is None or r["stage"] == "prepare":
            return None
        if t._low_v_held(now, "mission") is not None:
            return "low_voltage"
        tilt = t.tilt_problem(now, "mission")
        if tilt is None:
            r["tilt_at"] = None
        elif r["tilt_at"] is None:
            r["tilt_at"] = now
        elif now - r["tilt_at"] >= TILT_HOLD_S:
            return tilt[0]
        return None

    def _caller_ready(self) -> str | None:
        try:
            why = self.caller.ready()
        except Exception:  # noqa: BLE001
            log.exception("問不到叫人的程式好了沒")
            return "call_not_available"
        return None if why is None else _name(why) or "call_not_available"

    def _stop_caller(self, cause: str) -> None:
        try:
            self.caller.stop(cause)
        except Exception:  # noqa: BLE001 停不了聲音不能擋住停車
            log.exception("停不了叫人的程式")

    def _reap(self, now: float) -> None:
        for item in list(self._procs):
            p, since, done = item
            if p.poll() is not None:
                self._procs.remove(item)
            elif done == 0 and now - since > REAP_TERM_S:
                item[2] = 1
                p.terminate()
            elif done == 1 and now - since > REAP_KILL_S:
                item[2] = 2
                p.kill()

    def _rest_step(self, now: float) -> None:
        """休息時段收尾：頭是這張單子抬起來的，放回休息姿勢（§3.4.1）。醒著時段照原本的規則。"""
        if self._rest_at is None:
            return
        c = self.core
        if not c.engaged or c.awake.period(now)[0] != "rest" or c.local_conversation(now) or c.arbiter.estop_reason or c.arbiter.fallen:
            self._rest_at = None
        elif not c.tracks_active() or now - self._rest_at >= REST_WAIT_S:
            self._rest_at = None
            c.rest(now, "errand ended")
