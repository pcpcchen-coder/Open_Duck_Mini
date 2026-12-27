"""「操控」頁的三種移動速度：搖桿、用說的、導航（使用者 2026-12-27 要求在控制頁面上能設定）。

值存在鴨子設定（`duck_settings` 的 `motion.*`），和設定頁是同一份：兩邊改的是同一個值。
這裡只有搖桿真的由控制台使用；另外兩項由 duckd、導航程式自己讀，控制台只負責顯示與儲存。

- 範圍寫死在 `tracks.py`（`SPEED_MIN_CM_S`～`SPEED_MAX_CM_S`）：設定檔裡的值不管是多少，用之前都再夾一次。
- 設定讀不到（duck_settings 不在、舊版沒有這幾項）：搖桿照樣能改，但只到控制台重啟為止，頁面會說明沒有存。
"""

from __future__ import annotations

import logging
import threading

from .controller import CommandError
from .tracks import DEFAULT_SPEED_MPS, SPEED_MAX_CM_S, SPEED_MIN_CM_S, TrackError

log = logging.getLogger("servo_console.motion")

JOYSTICK = "motion.joystick_speed_cm_s"
KEYS = (JOYSTICK, "motion.voice_speed_cm_s", "motion.nav_speed_cm_s")
DEFAULT_CM_S = round(DEFAULT_SPEED_MPS * 100)
NO_DRIVE = "這個控制台沒有經 duckd 操控，搖桿不能開車"


def clamp_cm_s(value) -> int:
    """設定值 → 搖桿實際用的公分／秒。不是數字就用預設。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return DEFAULT_CM_S
    return int(min(max(value, SPEED_MIN_CM_S), SPEED_MAX_CM_S))


class MotionSettings:
    def __init__(self, controller, tracks, watcher, used: dict | None = None, inactive: dict | None = None):
        """`watcher`：duck_settings 的 Watcher（None＝讀不到）。`used`、`inactive`：同一份回報裡的腿部上下限。"""
        self.controller, self.tracks, self.watcher = controller, tracks, watcher
        self._used, self._inactive = dict(used or {}), dict(inactive or {})
        self._lock = threading.Lock()  # 只管「讀設定 → 套用 → 回報」的先後；裡面才拿 controller.lock
        self.schema = None
        if watcher is not None:
            from duck_settings import schema  # noqa: PLC0415  Watcher 匯入得了，這個一定在

            if JOYSTICK in schema.BY_KEY:
                self.schema = schema
        if self.schema is None:
            log.warning("移動速度：鴨子設定讀不到或是舊版，搖桿速度改了不會存")
        self.poll(force=True)

    # ------------------------------------------------------------ 讀
    def poll(self, force: bool = False) -> None:
        if self.schema is None:
            return
        with self._lock:
            if self.watcher.poll(force=force) is None:
                return
            cm = clamp_cm_s(self.watcher.view.values.get(JOYSTICK))
            self._apply(cm)
            inactive = dict(self._inactive)
            if getattr(self.tracks, "via", None) != "duckd":
                inactive[JOYSTICK] = NO_DRIVE
            self.watcher.report({**self._used, JOYSTICK: cm}, inactive=inactive)

    def _apply(self, cm: int) -> None:
        with self.controller.lock:  # 取鎖順序：controller.lock → tracks.lock
            if round(self.tracks.speed_mps * 100) != cm:
                self.tracks.set_speed(cm / 100)

    def view(self) -> dict:
        """頁面用：每一項的值、範圍、能不能改。"""
        if self.schema is None:
            return {"saved": False, "items": [{
                "key": JOYSTICK, "label": "搖桿速度上限", "value": round(self.tracks.speed_mps * 100), "default": DEFAULT_CM_S,
                "min": SPEED_MIN_CM_S, "max": SPEED_MAX_CM_S, "writable": True, "why": ""}]}
        values, items = self.watcher.view.values, []
        for key in KEYS:
            s = self.schema.BY_KEY.get(key)
            if s is not None:
                items.append({"key": key, "label": s.label, "value": values[key], "default": s.default, "min": s.min, "max": s.max,
                              "writable": s.writable, "why": s.blocked_by})
        return {"saved": True, "items": items}

    # ------------------------------------------------------------ 寫
    def save(self, key: str, cm_s: float) -> dict:
        if key not in KEYS:
            raise CommandError("沒有這個速度設定")
        if self.schema is None:
            if key != JOYSTICK:
                raise CommandError("鴨子設定讀不到或是舊版，這一項不能改")
            try:
                with self.controller.lock:
                    self.tracks.set_speed(cm_s / 100)
            except TrackError as exc:
                raise CommandError(str(exc)) from exc
            return {"message": "已套用，但沒有存：鴨子設定讀不到或是舊版，控制台重啟就會回到預設"}
        from duck_settings.store import SaveError, Store  # noqa: PLC0415

        try:
            Store(self.watcher.directory).apply({key: cm_s}, "web", note="控制台")
        except SaveError as exc:
            raise CommandError("；".join(exc.errors.values())) from exc
        self.poll(force=True)
        return {}
