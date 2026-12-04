"""讀鴨子設定（`~/duck/settings`，ADR-0019）裡的 `status_display.*`，並回報實際在用的值給設定頁。

用設定頁的 `duck_settings.reader`（只用標準函式庫；Pi 上由部署腳本的 .pth 接進來）。
找不到 duck_settings、或執行中的設定版本還沒有這幾項（設定頁還沒更新）時，用 `scheduler.DEFAULTS`，照常運作。
"""
from __future__ import annotations

import logging
from pathlib import Path

from .scheduler import DEFAULTS

log = logging.getLogger("duck_status_display")
SERVICE = "duck-status-display"


class SettingsIn:
    def __init__(self, directory: Path | None):
        self.values = dict(DEFAULTS)
        self.note = ""
        self._w = None
        try:
            from duck_settings import schema
            from duck_settings.reader import Watcher
        except ImportError:
            self.note = "找不到 duck_settings（設定頁），用內建預設值"
            return
        if not all(k in schema.BY_KEY for k in DEFAULTS):
            self.note = "設定頁還沒有「狀態螢幕」這一區（舊版），用內建預設值"
            return
        self._w = Watcher(directory, SERVICE)
        self._apply(self._w.poll(force=True))

    def _apply(self, view) -> None:
        if view is None:
            return
        self.values = {k: view.values.get(k, v) for k, v in DEFAULTS.items()}
        if view.problems:
            log.warning("設定有問題（用預設值）：%s", "；".join(view.problems)[:300])

    def poll(self) -> bool:
        """設定檔變了回 True。"""
        if self._w is None:
            return False
        view = self._w.poll()
        self._apply(view)
        return view is not None

    def report(self, inactive: dict[str, str] | None = None, alerts: list[str] | None = None) -> None:
        if self._w is not None:
            self._w.report(dict(self.values), note=self.note, inactive=inactive, alerts=alerts)
