"""把 `duck_projector`（robot/projector）接進 duckd：一條專用執行緒負責全部操作，其他地方只讀它留下的快照。

- 開關畫面可能等子行程好幾秒，所以不在 50 Hz 迴圈裡做，也不拿著 `core.lock` 做。`core.lock` 裡只排工作、讀快照。
- `ack` 由這條執行緒做完才送（`core.late_ack`）；超過 `ttl_ms` 還沒輪到就回 `expired`，不動作。
- 事件只送 Nous 要求的。本機（設定頁、`duckd-ctl`）投的測試圖不送。
- log 只記代號，不記標題、內文、圖片；例外只記種類，因為訊息可能帶內容。
- 電池電壓偏低（和眼睛的「快沒電預警」同一條線）會關掉投影，恢復之前不接新的。停止、緊急停止、移動都不動投影。
- 安全判斷不讀這裡的值。

驗證層級：單元測試（假的畫面與 HDMI）。沒有上 Pi，沒有接過投影機；也沒有接過紅外線發射器。
"""
from __future__ import annotations

import argparse
import logging
import queue
import threading
import time

from ._paths import ensure_sibling_packages
from .arbiter import Decision

log = logging.getLogger("duckd.projector")

STEP_S = 0.2
CLOSE_S = 21.0  # 子行程正常結束最多 5 秒，被強制結束再加 5 秒，紅外線關機鍵最多再等 10 秒；systemd 給 25 秒
LOCAL_WAIT_S = 12.0
#: 拒絕的 cause → duck-link 的 reason（protocol/README.md「把畫面投影在地面上」）；不在表裡的是內容不對
REASONS = {
    "projector_disabled": "unsupported", "projector_closed": "unsupported", "renderer_missing": "unsupported", "font_missing": "unsupported",
    "low_battery": "low_battery", "hdmi_disconnected": "hardware_fault", "hdmi_unknown": "hardware_fault", "screen_unavailable": "hardware_fault",
}
#: 給人看的說明（設定頁、`duckd-ctl`）
WHY = {
    "projector_disabled": "投影沒有打開", "projector_closed": "duckd 正在結束", "low_battery": "電池電壓偏低", "renderer_missing": "鴨子沒有裝畫圖套件（Pillow）",
    "font_missing": "鴨子沒有可以用的中文字型", "hdmi_disconnected": "HDMI 沒有偵測到投影機", "hdmi_unknown": "讀不到 HDMI 的狀態",
    "screen_unavailable": "畫面輸出打不開", "screen_write_failed": "畫面寫不進去，或讀回來不一樣", "render_failed": "畫面畫不出來",
    "ir_disabled": "「怎麼開關投影機」不是紅外線遙控", "ir_missing": "找不到紅外線發射器", "ir_denied": "沒有權限用紅外線發射器",
    "ir_send_failed": "紅外線送不出去", "ir_busy": "剛送過，或還有鍵在排隊，等幾秒再按",
    "timeout": "太久沒有畫好", "power_failed": "投影機的電源打不開", "power_off_failed": "投影機的電源關不掉", "internal": "投影出錯了，看 duckd 的 log",
}
DISABLED = Decision(False, "unsupported", "projector is not enabled", cause="projector_disabled")
CLOSED = Decision(False, "unsupported", "duckd is shutting down", cause="projector_closed")


class ProjectorService:
    """`projector` 是 `duck_projector.controller.Projector`。`start()` 之前 `submit` 的工作先排著。"""

    def __init__(self, projector, core, clock=time.monotonic):
        self.projector, self.core, self.clock = projector, core, clock
        projector.emit = self._emit
        self.settings = projector.settings  # 最後一次套用的（設定頁回報用）
        self._jobs: queue.Queue = queue.Queue()
        self._pending: set[str] = set()  # 還沒 ack 的 request_id（core.lock 保護）
        self._low_battery = False
        self._closing = threading.Event()
        self._thread: threading.Thread | None = None
        self._refresh()

    # ---------------------------------------------------------------- 別的執行緒叫的（都不會等）
    def hello(self) -> dict | None:
        return self._hello

    def state(self) -> dict | None:
        """`state.projector`；`hello` 沒帶投影時也不帶。"""
        return self._view if self._hello is not None else None

    def view(self) -> dict:
        """設定頁與 `duckd-ctl` 用：不管功能開不開都有。"""
        v, err = self._view, self._last_error
        return {**v, "enabled": self.settings.enabled, "ir": self.settings.enabled and self.settings.power == "ir", "phase": self._phase, "last_error": err,
                "why": why_text(v.get("reason")), "last_error_text": why_text(err)}

    def configure(self, values: dict) -> None:
        """設定頁的 `projector.*`。不合格就維持原本的。"""
        try:
            s = type(self.settings).from_values(values)
        except (TypeError, ValueError) as exc:
            log.warning("投影設定不合格，維持原本的：%s", exc)
            return
        if s != self.settings:
            self.settings = s
            self._jobs.put(lambda: self.projector.configure(s))

    def battery(self, low: bool) -> None:
        """控制迴圈每一拍叫：電池電壓是不是偏低。變了才排工作。"""
        if low != self._low_battery:
            self._low_battery = low
            self._jobs.put(lambda: self.projector.set_low_battery(low))

    def request(self, action: str, params: dict, ttl_ms: int, rid: str) -> Decision | None:
        """Nous 的 `show`、`show_off`（拿著 core.lock 時叫）。None＝之後由這條執行緒送 ack。"""
        if self._closing.is_set():
            return CLOSED
        if rid not in self._pending:  # 同一個 request_id 還在排隊：等那一個 ack
            self._pending.add(rid)
            deadline = self.clock() + ttl_ms / 1000.0
            self._jobs.put(lambda: self._nous(action, params, deadline, rid))
        return None

    def local(self, action: str, timeout: float = LOCAL_WAIT_S) -> dict:
        """本機的 `test`（投測試圖）、`off`（關掉）、`ir-power`（只送一次遙控器的電源鍵）。會等結果，不要拿著 core.lock 叫。"""
        out: dict = {}
        done, cancelled = threading.Event(), threading.Event()

        def job():
            if not cancelled.is_set():
                try:
                    out.update(self._local(action))
                finally:
                    done.set()

        if self._closing.is_set():
            return {"ok": False, "cause": "projector_closed", "error": WHY["projector_closed"], "projector": self.view()}
        self._jobs.put(job)
        if not done.wait(timeout):
            cancelled.set()
            return {"ok": False, "cause": "timeout", "error": "投影正在忙，沒有等到結果", "projector": self.view()}
        out = out or {"ok": False, "cause": "internal"}
        return {**out, **({} if out["ok"] else {"error": why_text(out["cause"])}), "projector": self.view()}

    # ---------------------------------------------------------------- 專用執行緒
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="duckd-projector", daemon=True)
        self._thread.start()

    def begin_close(self) -> None:
        """開始關，不等。duckd 結束時先叫這個，再去放頭。"""
        self._closing.set()
        self._jobs.put(lambda: None)  # 叫醒

    def close(self) -> None:
        self.begin_close()
        if self._thread is not None:
            self._thread.join(CLOSE_S)
            if self._thread.is_alive():
                log.error("投影 %.0f 秒內沒有關完", CLOSE_S)

    def _run(self) -> None:
        while not self._closing.is_set():
            self.turn(STEP_S)
        self._guard(self.projector.close)
        self._drain()
        self._refresh()

    def turn(self, wait: float = 0.0) -> None:
        """做一件排隊的工作（沒有就最多等 `wait` 秒），再走一步。測試直接叫它。"""
        try:
            job = self._jobs.get(timeout=wait) if wait else self._jobs.get_nowait()
        except queue.Empty:
            job = None
        if job is not None:
            self._guard(job)
        self._guard(self.projector.step)
        self._refresh()

    def _drain(self) -> None:
        """關掉之後還排著的：每個 show、show_off 還是要有一個 ack。"""
        while True:
            try:
                self._guard(self._jobs.get_nowait())
            except queue.Empty:
                return

    @staticmethod
    def _guard(fn) -> None:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 投影出錯不能影響 duckd
            log.error("投影出錯：%s", exc.__class__.__name__)

    def _refresh(self) -> None:
        old = getattr(self, "_view", None), getattr(self, "_hello", None)
        self._view, self._hello = self.projector.view(), self.projector.hello()
        self._phase, self._last_error = self.projector.state, self.projector.last_error
        if (self._view, self._hello) != old:
            self.core.projector_changed()

    def _nous(self, action: str, params: dict, deadline: float, rid: str) -> None:
        d = Decision(False, "internal")
        turn_off = False
        try:
            if self.clock() > deadline:
                d = Decision(False, "expired")
            elif action == "show":
                r = self.projector.show(params, rid, "nous")
                d = Decision(True, applied={"expect_s": r.expect_s}) if r.ok else _refused(r)
            else:
                turn_off = self.projector.state != "off"
                d = Decision(True, applied=None if turn_off else {"on": False})
        finally:
            with self.core.lock:
                self._pending.discard(rid)
                self.core.late_ack(rid, d)
        if turn_off:  # 先 ack 再關：關完可能要好幾秒，Nous 靠之後的 state 確認
            self.projector.off("requested")

    def _local(self, action: str) -> dict:
        if action == "test":
            r = self.projector.show({"kind": "test"}, None, "local")
            self._refresh()
            return {"ok": True, "expect_s": r.expect_s} if r.ok else {"ok": False, "cause": r.cause}
        if action == "ir-power":
            cause = self.projector.press_power()
            return {"ok": True} if cause is None else {"ok": False, "cause": cause}
        was_on = self.projector.off("local")
        self._refresh()
        if was_on and self.projector.power_off_failed:
            return {"ok": False, "cause": "power_off_failed", "was_on": True}
        return {"ok": True, "was_on": was_on}

    def _emit(self, origin: str, name: str, rid: str | None, reason: str | None, data: dict) -> None:
        if origin == "nous":
            self.core.projector_event(name, rid, reason, data)


def why_text(code: str | None) -> str | None:
    return None if code is None else WHY.get(code, code)


def _refused(r) -> Decision:
    """`detail` 只有固定的句子與欄位名稱，不帶內容。"""
    reason = REASONS.get(r.cause, "invalid")
    detail = f"content not accepted: {r.where or 'params'}" if reason == "invalid" else "projector is not ready"
    return Decision(False, reason, detail, cause=r.cause)


def add_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--projector", choices=["off", "fb", "mock"], default="off",
                   help="把畫面投影在地面上（ADR-0040）：fb＝Pi 的 HDMI 畫面記憶體、mock＝模擬輸出；預設 off（沒有這個功能）。"
                        "打開後設定頁的總開關還是預設關。沒有上過 Pi、沒有接過投影機；怎麼開關投影機在設定頁選")


def from_args(args, core) -> ProjectorService | None:
    kind = getattr(args, "projector", "off")
    if kind == "off":
        return None
    try:
        ensure_sibling_packages()
        from duck_projector import controller, ir, output, power, settings, stage  # noqa: PLC0415
    except ImportError as exc:
        log.warning("投影不能用（其他功能照常）：找不到 duck_projector（%s）", exc)
        return None
    if kind == "mock":
        parts = stage.ProcessStage(output.MockScreen), output.MockHdmi()
        remote, other = ir.MockSender(), power.MockPower()
    else:
        parts = stage.ProcessStage(output.FbScreen), output.SysfsHdmi()
        remote, other = ir.LircSender(), power.NoPower()
    return ProjectorService(controller.Projector(*parts, ir.IrPower(remote, settings.Settings(), other)), core)
