"""投影的狀態機：檢查、開電源、暖機、送畫面、停留、關掉。只管自己的事，不讀也不影響安全判斷。

不是執行緒安全的，而且 `stop` 會等子行程（最久約 10 秒）：`show`、`off`、`configure`、`step`、`close` 都要在**同一個專用執行緒**叫，
不能放在 duckd 的 50 Hz 迴圈。
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable

from .content import KINDS, LINE_CHARS, LINES, TITLE_CHARS, Content, ContentError, parse
from .icons import ICONS
from .output import CONNECTED, DISCONNECTED, ScreenError
from .power import PowerError
from .render import check_text, font_problem
from .settings import Settings

log = logging.getLogger("duck_projector")

DRAW_S = 15.0  # 自訂：畫一張加讀回最多等多久。Pi 上要多久還沒量
SCREEN_WAIT_S = 10.0  # 自訂：暖機完還沒偵測到 HDMI、或畫面記憶體還沒出現，最多再等多久
HDMI_LOST_S = 2.0  # 自訂：HDMI 連續這麼久沒有裝置才算斷線
OFF, WARMING, DRAWING, SHOWING = "off", "warming", "drawing", "showing"


@dataclass(frozen=True)
class Reply:
    """`show` 的立即回覆。`ok` 只代表開始做；`expect_s` 是最多幾秒內會有結果。"""

    ok: bool
    cause: str | None = None
    where: str = ""  # 哪個欄位；不帶內容
    expect_s: float | None = None


@dataclass
class _Job:
    content: Content
    request_id: str | None
    origin: str  # nous 或 local（設定頁）
    reported: bool = False


class Projector:
    """`emit(origin, name, request_id, reason, data)`：`show_result`、`show_ended`，欄位見協定提案。"""

    def __init__(self, stage, hdmi, power, settings: Settings = Settings(), emit: Callable = lambda *a: None, clock=time.monotonic):
        self.stage, self.hdmi, self.power = stage, hdmi, power
        self.settings, self.emit, self.clock = settings, emit, clock
        power.configure(settings)
        self.state = OFF
        self.last_error: str | None = None
        self.power_off_failed = False  # 到下一次電源操作成功才清掉
        self.low_battery = False
        self._closed = False
        self._reset()

    def _reset(self) -> None:
        self._job: _Job | None = None  # 正在暖機、畫或顯示的那一個
        self._shown: _Job | None = None  # 最後成功顯示的
        self._busy = False  # stage 還在畫
        self._redraw = False
        self._opened = False  # stage 已經打開
        self._on_at = self._ready_at = self._shown_at = self._draw_at = 0.0
        self._lost_at: float | None = None
        self._broken: str | None = None  # 開電源或開畫面時就失敗了

    @property
    def mock(self) -> bool:
        return bool(self.stage.mock or self.hdmi.mock or self.power.mock)

    # ---- 對外 ----
    def blocked(self) -> str | None:
        """現在不能投的原因；可以就是 None。"""
        if self._closed:
            return "projector_closed"
        if not self.settings.enabled:
            return "projector_disabled"
        if self.low_battery:
            return "low_battery"
        why = font_problem()
        if why:
            return why
        hdmi = self.hdmi.status()
        if hdmi == CONNECTED:  # 有接卻沒有畫面記憶體才是畫面壞了；暖機中可能剛接上，等一下
            return None if self.state == WARMING or self.stage.available() else "screen_unavailable"
        if self.state in (OFF, WARMING) and self.power.controls:
            return None  # 還沒給電或正在開機的投影機可能偵測不到，那時也沒有畫面記憶體；等暖機完再看
        return "hdmi_disconnected" if hdmi == DISCONNECTED else "hdmi_unknown"

    def show(self, params: dict, request_id: str | None = None, origin: str = "nous") -> Reply:
        why = self.blocked()
        if why:
            return Reply(False, why)
        try:
            content = parse(params)
            check_text(content)
        except ContentError as exc:
            log.warning("投影的內容不收：%s", exc)
            return Reply(False, exc.cause, exc.where)
        now = self.clock()
        self._result(False, "superseded")
        self._job = _Job(content, request_id, origin)
        log.info("投影：%s，大小 %d", content.kind, content.size)
        if self.state == OFF:
            self._on_at = now
            self._ready_at = now
            self.state = WARMING
            try:
                self.power.set(True)
                self.power_off_failed = False
                self._ready_at = now + self.power.ready_in(self.settings.warmup_s)
                self._open()
            except PowerError:
                self._broken = "power_failed"  # 下一次 step 才回報，`ack` 才會排在結果前面
            except ScreenError as exc:
                self._broken = exc.cause
        elif self.state != WARMING:
            self._redraw = True
        warm = max(0.0, self._ready_at - now) + SCREEN_WAIT_S if self.state == WARMING else 0.0
        return Reply(True, expect_s=round(warm + 2 * DRAW_S, 1))

    def off(self, reason: str = "requested") -> bool:
        """關掉。本來就關著回 False，什麼都不做。"""
        if self.state == OFF:
            return False
        self._end(reason, "cancelled")
        return True

    def configure(self, settings: Settings) -> None:
        old, self.settings = self.settings, settings
        self.power.configure(settings)
        if not settings.enabled:
            self.off("disabled")
        elif self.state in (DRAWING, SHOWING) and old.picture() != settings.picture():
            self._redraw = True  # 邊調邊看

    def set_low_battery(self, low: bool) -> None:
        """電池電壓偏低（使用者 2026-12-30：「電壓偏低要自動關!」）：正在投就關掉，恢復之前不接新的。"""
        self.low_battery = low
        if low and self.state != OFF:
            self._end("low_battery", "low_battery")

    def step(self) -> None:
        """每 0.1～0.5 秒叫一次。關著也要叫：紅外線的關機鍵可能還沒送完。"""
        try:
            self.power.step()
        except PowerError:
            if self.state == OFF:
                self._power_stuck()
            else:
                self._broken = "power_failed"
        if self.state == OFF:
            return
        now, s = self.clock(), self.settings
        if self._broken:
            return self._fail(self._broken)
        if s.max_on_s and now - self._on_at >= s.max_on_s:
            return self._end("max_on", "timeout")
        if self.state == WARMING:
            try:
                self._open()  # 畫面記憶體要偵測到 HDMI 之後才會出現；一出現就先變黑
            except ScreenError as exc:
                return self._fail(exc.cause)
            if now < self._ready_at:
                return
            connected = self.hdmi.status() == CONNECTED
            if not (connected and self._opened):
                if now - self._ready_at < SCREEN_WAIT_S:
                    return
                return self._fail("screen_unavailable") if connected else self._end("hdmi_disconnected", "hdmi_disconnected")
            self._draw(now)
        if self._lost(now):
            return self._end("hdmi_disconnected", "hdmi_disconnected")
        if self._busy:
            r = self.stage.poll()
            if r is None:
                if now - self._draw_at >= DRAW_S:
                    self._fail("timeout")
                return
            self._busy = False
            if r:
                return self._fail(r)
            if not self._redraw:
                if self.hdmi.status() != CONNECTED:  # 短暫斷線：等它回來或算斷線，再報結果
                    self._redraw = True
                    return
                self.state, self._shown_at, self._shown = SHOWING, now, self._job
                self.last_error = None
                self._result(True)
        if self._redraw and self.hdmi.status() == CONNECTED:
            self._draw(now)
        elif self.state == SHOWING and s.hold_s and now - self._shown_at >= s.hold_s:
            self._end("hold", "cancelled")

    def close(self) -> None:
        self.off("shutdown")
        self._closed = True
        try:
            self.power.flush()
        except PowerError:
            self._power_stuck()

    def press_power(self) -> str | None:
        """只送一次遙控器的電源鍵。成功是 None，不然是代號；投影機有沒有收到讀不到。"""
        if self._closed or not self.settings.enabled:
            return "projector_closed" if self._closed else "projector_disabled"
        try:
            self.power.press()
        except PowerError as exc:
            return str(exc)
        return None

    def hello(self) -> dict | None:
        """`hello.projector`；功能關著就不帶。"""
        if self._closed or not self.settings.enabled:
            return None
        why = self.blocked()
        status = "unsupported" if why else "mock" if self.mock else "degraded"
        reason = why or ("simulated output" if self.mock else "light on the floor cannot be read back; not verified on hardware")
        return {"status": status, "reason": reason, "kinds": list(KINDS), "icons": sorted(ICONS),
                "card": {"title_chars": TITLE_CHARS, "lines": LINES, "line_chars": LINE_CHARS}}

    def view(self) -> dict:
        """`state.projector`，也給設定頁用。"""
        why = self.blocked()
        out = {"ready": why is None, "on": self.state != OFF, "kind": self._shown.content.kind if self._shown else None,
               "request_id": self._shown.request_id if self._shown else None, "power_off_failed": self.power_off_failed,
               "hdmi": self.hdmi.status(), "power": self._power(), "mock": self.mock}
        return {**out, "reason": why} if why else out

    # ---- 內部 ----
    def _power(self) -> str:
        on = self.power.read()
        return "unknown" if on is None else "on" if on else "off"

    def _power_stuck(self) -> None:
        self.power_off_failed, self.last_error = True, "power_off_failed"
        log.error("投影機的電源關不掉")

    def _open(self) -> None:
        if not self._opened and self.stage.available():
            self._opened = True
            self.stage.start()

    def _draw(self, now: float) -> None:
        self.stage.draw(self._job.content, self.settings)
        self.state, self._busy, self._redraw, self._draw_at = DRAWING, True, False, now

    def _lost(self, now: float) -> bool:
        if self.hdmi.status() == CONNECTED:
            self._lost_at = None
        elif self._lost_at is None:
            self._lost_at = now
        return self._lost_at is not None and now - self._lost_at >= HDMI_LOST_S

    def _result(self, ok: bool, reason: str | None = None) -> None:
        job = self._job
        if job is None or job.reported:
            return
        job.reported = True
        data = {"ok": ok, "kind": job.content.kind, "mock": self.mock, "hdmi": self.hdmi.status(), "power": self._power()}
        self.emit(job.origin, "show_result", job.request_id, reason, data)

    def _fail(self, cause: str) -> None:
        self._end("screen_failed", cause)

    def _end(self, reason: str, pending: str) -> None:
        """`pending`：還沒顯示的那一個要回報的原因。"""
        if reason in ("hdmi_disconnected", "screen_failed"):
            self.last_error = pending
        self._result(False, pending)
        self.stage.stop()
        data = {}
        try:
            self.power.set(False)
            self.power_off_failed = False
        except PowerError:
            data["power_off_failed"] = True
            self._power_stuck()
        shown, on_s = self._shown, self.clock() - self._on_at
        self.state = OFF
        self._reset()
        log.info("投影關掉：%s，開了 %.0f 秒", reason, on_s)
        if shown is not None:
            self.emit(shown.origin, "show_ended", shown.request_id, reason, data)
