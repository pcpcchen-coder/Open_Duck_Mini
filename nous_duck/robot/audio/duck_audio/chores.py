"""背景雜事：會等磁碟或外部指令的工作，不能放在事件迴圈上。

`duck-voice` 的事件迴圈要回任務心跳（`mission_ack`、`call_ack`）、送停止句。寫設定回報檔會 `fsync`，查喇叭音量會等 `amixer`
（一個指令最久 3 秒）；放在迴圈上做，那段時間心跳不回、停止句也送不出去。所以交給這裡的一條執行緒依序做。
"""

from __future__ import annotations

import logging
import threading
from typing import Callable

log = logging.getLogger("duck-voice")


class Chores:
    """一條執行緒依序做；同一件事還在排隊就不重複排（正在做的時候又來，做完會再做一次，所以最後一次的狀態一定會寫到）。"""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._todo: list[Callable[[], None]] = []
        self._thread: threading.Thread | None = None

    def submit(self, fn: Callable[[], None]) -> None:
        with self._cond:
            if fn not in self._todo:
                self._todo.append(fn)
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="duck-voice-chores", daemon=True)
                self._thread.start()
            self._cond.notify()

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._todo:
                    self._cond.wait()
                fn = self._todo.pop(0)
            try:
                fn()
            except Exception:  # noqa: BLE001  一件事出錯不能讓後面的都不做
                log.exception("背景工作出錯")
