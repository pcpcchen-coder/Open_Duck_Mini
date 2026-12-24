"""叫人與聽回答的 duckd 端（ADR-0035 §5～§7）：`errand_launch.Caller` 的實作，對手是聲音服務 `duck-voice`（`--call-out`，D 線）。

**預設不建立**：duckd 要加 `--errand-call`。**現在就算兩邊都開也不會出發**：正式的「起床了」音檔還沒有，`duck-voice` 會回
`clip_missing`，`ready()` 就回 `call_clip_missing`，出發前就結束。

分工：這裡管叫幾次、隔多久、暫停、結果；`duck-voice` 只管「播一次」和「有沒有在聽、聽到回答」。欄位見 `robot/audio/README.md`。
只送地點以外的代碼：單號、第幾次、房間裡或門口。**沒有姓名**；這一批只播本機句，和 Nous 有沒有連線無關。

一次叫人（每次的 n）：
1. 送心跳，收到 `call_ack` 才送 `call_say`。沒回覆就每 1 s 重送（同一次不會重播）；還沒開始就失敗，隔 2 s 再試；共 10 s 為止。
2. `started` 之後等 `done`，最多 10 s。開始出聲之後才失敗的不重播，免得連續出聲。
3. 聽 30 s，再叫下一次。

- **對話中**（`call_ack` 的原因是 `conversation`，看 `duck-voice` 的，不看 duckd 自己的）：心跳照送、計時停住；結束後靜 5 s 再接著叫。
- **有人回答**：至少播完一次之後聽到的才算。`started` 只代表聲音交給了播放程式，喇叭卡住時也會有。
- **沒在聽不能當成沒有人回答**：總共超過 10 s 沒在聽，結果是 `not_listening`。鴨子自己出聲的那幾秒不算。

都在控制迴圈裡、拿著 core.lock 呼叫，不等待。驗證層級：單元測試（假的 `duck-voice`）＋真的 `duck-voice` 程式配假麥克風、假喇叭；
沒有上 Pi、沒有真的出聲。
"""
from __future__ import annotations

import logging

log = logging.getLogger("duckd.errand_call")

#: 心跳多久送一次、有效多久
BEAT_S, TTL_S = 0.5, 1.0
#: 多久沒有新的 `call_ack` 就當成沒在聽
ACK_MAX_AGE_S = 1.5
#: 多久問一次能不能叫、答案最多用多久
READY_EVERY_S, READY_MAX_AGE_S = 5.0, 15.0
#: 沒回覆、失敗時多久重送一次
RESEND_S, RETRY_S = 1.0, 2.0
#: 送出到開始播、開始播到播完，各最多多久（音檔上限 5 s）
START_WAIT_S, DONE_WAIT_S = 10.0, 10.0
#: 對話結束後靜多久才接著叫；一趟總共最多暫停多久
RESUME_S, PAUSE_MAX_S = 5.0, 300.0
#: 總共多久沒在聽（對話中不算），就不能說「沒有人回答」
DEAF_MAX_S = 10.0
#: 不算「沒在聽」的原因：自己在出聲
OWN_SOUND = "self_playback"


class LocalCaller:
    def __init__(self, core):
        self.core = core
        self.now: float | None = None
        self.c: dict | None = None  # 進行中的這一次叫人
        self.last: dict = {"phase": "ended", "calls": 0, "result": "not_played", "paused_s": 0.0}
        self._ready: tuple[float, str | None] | None = None  # (什麼時候, None＝可以叫 或 原因)
        self._first_ask: float | None = None
        self._ask_at, self._n_ask = float("-inf"), 0

    # ------------------------------------------------------------ Caller
    def ready(self) -> str | None:
        """None＝可以叫。剛啟動、還沒等到第一個答案時回 `busy`（在時間窗內再等，不把單子結束掉）。"""
        now = self.now
        if now is not None and self._ready is not None and now - self._ready[0] <= READY_MAX_AGE_S:
            return self._ready[1]
        if self._ready is None and (now is None or self._first_ask is None or now - self._first_ask <= READY_MAX_AGE_S):
            return "busy"
        return "call_voice_silent"

    def start(self, request: dict) -> None:
        self.c = {"id": request["errand_id"], "where": request["where"], "times": request["times"], "interval_s": request["interval_s"],
                  "n": 1, "phase": "say", "t": 0.0, "started": set(), "done": set(), "ack": None, "ack_at": None, "beat_at": None,
                  "try_at": 0.0, "deaf_s": 0.0, "paused_s": 0.0, "quiet_s": None, "talk": False}

    def poll(self, nous_connected: bool) -> dict:
        c = self.c
        if c is None:
            return dict(self.last)
        return {"phase": "calling", "calls": len(c["done"]), "paused_s": c["paused_s"]}

    def stop(self, cause: str) -> None:
        if self.c is not None:
            self._end("stopped", cause)

    def step(self, now: float) -> None:
        """控制迴圈每一圈都叫，沒有單子時也要：問能不能叫。"""
        dt = 0.0 if self.now is None else min(max(now - self.now, 0.0), 1.0)
        self.now = now
        p = self.core.percept
        for m in (p.take_call_msgs() if hasattr(p, "take_call_msgs") else ()):
            if m["kind"] == "call_ready_result":
                self._on_ready(m, now)
            elif self.c is not None and m["id"] == self.c["id"]:
                (self._on_ack if m["kind"] == "call_ack" else self._on_say)(self.c, m, now)
        if now - self._ask_at >= READY_EVERY_S:
            self._ask_at = now
            self._first_ask = now if self._first_ask is None else self._first_ask
            self._n_ask += 1
            self._send({"kind": "call_ready", "req": f"r{self._n_ask}"})
        if self.c is not None:
            self._call_step(self.c, now, dt)

    # ------------------------------------------------------------ duck-voice 的回覆
    def _on_ready(self, m: dict, now: float) -> None:
        if m["req"] != f"r{self._n_ask}":
            return  # 舊的答案不能把時間往後延
        why = None if m["ready"] else f"call_{m['reason'] or 'not_ready'}"[:48]
        if why is None and m["clip_mock"]:
            why = "call_clip_mock"  # 合成的佔位檔不拿來叫人
        if self._ready is None or self._ready[1] != why:
            log.info("能不能叫人：%s", why or "可以")
        self._ready = (now, why)

    def _on_ack(self, c: dict, m: dict, now: float) -> None:
        c["ack"], c["ack_at"] = m, now
        c["talk"] = m["reason"] == "conversation"
        if m["answer"] is None:
            return
        if c["done"]:
            self._end("answered")
        else:  # 還沒有一次播完就「有人回答」（喇叭卡住也會先回 started）：不算。duck-voice 只記第一個，清掉才收得到真的
            log.info("還沒播完過就聽到回答，不算")
            self._send({"kind": "call", "id": c["id"], "active": False})
            c.update(ack=None, ack_at=None, beat_at=None)

    def _on_say(self, c: dict, m: dict, now: float) -> None:
        n, status = m["n"], m["status"]
        if n > c["n"]:
            return
        if status != "failed":
            if n < c["n"] and not {n, c["n"]} & c["started"]:  # 上一次晚到：退回那一次，不要緊接著再播
                c.update(n=n, phase="say", t=0.0)
            new = n not in c["started"]
            c["started"].add(n)
            if status == "done":
                c["done"].add(n)
            if n == c["n"] and c["phase"] == "say":
                if status == "done":
                    c.update(phase="listen", t=0.0)
                elif new:
                    c["t"] = 0.0
        elif n == c["n"] and c["phase"] == "say":
            log.info("第 %d 次沒播成：%s", n, m["reason"])
            if m["reason"] == "conversation":
                c["started"].discard(n)  # 被對話打斷：對話結束後這一次重叫
                c["talk"] = True
                c["t"] = c["try_at"] = 0.0
            elif n in c["started"]:
                c.update(phase="listen", t=0.0)
            else:
                c["try_at"] = c["t"] + RETRY_S

    # ------------------------------------------------------------ 每圈
    def _call_step(self, c: dict, now: float, dt: float) -> None:
        if c["beat_at"] is None or now - c["beat_at"] >= BEAT_S:
            c["beat_at"] = now
            self._send({"kind": "call", "id": c["id"], "active": True, "n": c["n"], "where": c["where"], "ttl_s": TTL_S})
        fresh = c["ack_at"] is not None and now - c["ack_at"] <= ACK_MAX_AGE_S
        c["talk"] = c["talk"] and fresh  # duck-voice 不見了：不能一直停在「對話中」
        if c["talk"] or c["quiet_s"] is not None:
            c["paused_s"] += dt
            c["quiet_s"] = 0.0 if c["talk"] else c["quiet_s"] + dt
            if c["paused_s"] > PAUSE_MAX_S:
                self._end("interrupted")
                return
            if c["quiet_s"] < RESUME_S:
                return
            c["quiet_s"] = None
        c["t"] += dt
        if not fresh or not (c["ack"]["listening"] or c["ack"]["reason"] == OWN_SOUND):
            c["deaf_s"] += dt
        if c["phase"] == "listen":
            if c["t"] >= c["interval_s"]:
                self._next(c)
            return
        if c["n"] in c["started"]:
            if c["t"] >= DONE_WAIT_S:
                c.update(phase="listen", t=0.0)  # 開始播了但不知道有沒有播完：不重播
            return
        if c["t"] >= START_WAIT_S:
            self._next(c)
        elif fresh and c["t"] >= c["try_at"]:
            c["try_at"] = c["t"] + RESEND_S
            self._send({"kind": "call_say", "id": c["id"], "n": c["n"], "where": c["where"]})

    def _next(self, c: dict) -> None:
        if c["n"] < c["times"]:
            c.update(n=c["n"] + 1, phase="say", t=0.0, try_at=0.0, beat_at=None)
        elif not c["done"]:
            self._end("not_played")
        else:
            self._end("not_listening" if c["deaf_s"] > DEAF_MAX_S else "no_answer")

    def _end(self, result: str, cause: str | None = None) -> None:
        c, self.c = self.c, None
        self.last = {"phase": "ended", "calls": len(c["done"]), "result": result, "paused_s": c["paused_s"]}
        self._send({"kind": "call", "id": c["id"], "active": False})
        log.info("叫人結束：%s（播完 %d 次，沒在聽 %.0f s）", cause or result, len(c["done"]), c["deaf_s"])

    def _send(self, msg: dict) -> None:
        v = self.core.voice
        if hasattr(v, "call"):
            v.call(msg)
