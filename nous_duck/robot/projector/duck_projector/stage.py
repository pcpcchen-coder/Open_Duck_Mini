"""畫圖加送出。`InlineStage` 在同一個行程做（測試、工具）；`ProcessStage` 在子行程做，不和 duckd 的控制迴圈搶時間。

介面：`start()` 打開並輸出全黑、`draw(content, settings)` 開始畫、`poll()` 還沒好是 None，好了是 `""`，失敗是原因代號；
`stop()` 變黑並放開（可以重複叫）。同一時間只畫一張。
"""
from __future__ import annotations

import logging
import multiprocessing as mp
import os
import signal

from .output import ScreenError
from .render import compose

log = logging.getLogger("duck_projector")
CHILD_NICE = 5  # 和眼睛的子行程一樣，比 duckd 的控制迴圈低
STOP_S = 5.0


def _draw(screen, content, settings) -> str:
    try:
        screen.start()
        screen.show(compose(content, settings, screen.size))
        return ""
    except ScreenError as exc:
        log.error("投影畫面送不出去：%s", exc.detail)
        return exc.cause
    except Exception as exc:  # noqa: BLE001 只記種類：訊息可能帶內容
        log.error("投影畫面畫不出來：%s", exc.__class__.__name__)
        return "render_failed"


class InlineStage:
    def __init__(self, screen):
        self.screen = screen
        self._result: str | None = None

    @property
    def mock(self) -> bool:
        return self.screen.mock

    def available(self) -> bool:
        return self.screen.available()

    def start(self) -> None:
        self._result = None
        self.screen.start()

    def draw(self, content, settings) -> None:
        self._result = _draw(self.screen, content, settings)

    def poll(self) -> str | None:
        r, self._result = self._result, None
        return r

    def stop(self) -> None:
        self._result = None
        self.screen.stop()


def _child_main(conn, factory, args) -> None:  # pragma: no cover - 在子行程跑；測試從父行程觀察
    """父行程不見了（管線斷掉）或收到結束訊號，就變黑、結束，畫面不會留在地上。"""

    def leave(*_):
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, signal.SIG_IGN)  # 收尾時不要再被打斷
        raise SystemExit(0)

    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, leave)
    try:
        os.nice(CHILD_NICE)
    except OSError:
        pass
    screen = factory(*args)
    try:
        try:
            screen.start()  # 先輸出全黑：有些投影機開機時會找有訊號的輸入
        except ScreenError as exc:
            log.error("投影畫面打不開：%s", exc.detail)  # 之後畫的時候會再試，並回報原因
        while (msg := conn.recv()) is not None:
            conn.send(_draw(screen, *msg))
    except (EOFError, OSError):
        pass
    finally:
        screen.stop()


class ProcessStage:
    """`factory(*args)` 在子行程裡產生畫面後端，要能被 spawn 匯入。"""

    def __init__(self, factory, *args):
        self._factory, self._args = factory, args
        self._probe = factory(*args)  # 父行程只問能不能用，不打開
        self._proc = self._conn = None

    @property
    def mock(self) -> bool:
        return self._probe.mock

    def available(self) -> bool:
        return self._probe.available()

    def start(self) -> None:
        if self._proc is not None:
            return
        ctx = mp.get_context("spawn")  # duckd 有很多執行緒，fork 不安全
        self._conn, child = ctx.Pipe()
        self._proc = ctx.Process(target=_child_main, args=(child, self._factory, self._args), name="duck-projector", daemon=True)
        self._proc.start()
        child.close()

    def draw(self, content, settings) -> None:
        try:
            self._conn.send((content, settings))
        except (OSError, AttributeError):
            pass  # poll 會回報

    def poll(self) -> str | None:
        try:
            if self._conn.poll():
                return self._conn.recv()
        except (EOFError, OSError, AttributeError):
            return "screen_write_failed"
        return None if self._proc.is_alive() else "screen_write_failed"

    def stop(self) -> None:
        proc, conn, self._proc, self._conn = self._proc, self._conn, None, None
        if proc is None:
            return
        try:
            conn.send(None)
        except OSError:
            pass
        proc.join(STOP_S)
        clean = proc.exitcode == 0
        if proc.is_alive():
            proc.kill()
            proc.join(STOP_S)
        conn.close()
        if not clean:  # 子行程沒有自己收尾：由父行程把畫面變黑
            log.error("投影子行程沒有正常結束（%s），改由父行程關畫面", proc.exitcode)
            try:
                self._probe.start()
            except ScreenError as exc:
                log.error("投影畫面關不掉：%s", exc.detail)
            self._probe.stop()
