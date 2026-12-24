"""一支鏡頭同時只給一個程式用（ADR-0036 階段 1b）：手動工具可以向常駐服務借。

兩個空的鎖檔（`flock`，裡面不寫任何東西）：

- `camera.lock`：開著鏡頭的程式拿著。
- `camera.request`：手動工具想用鏡頭時先拿著，一直拿到用完。

常駐服務每個週期看一次 `camera.request`：有人拿著就關鏡頭、放開 `camera.lock`；工具等到 `camera.lock` 才開。程式結束或當掉時
作業系統會自己放開，所以不會有「借了沒還」，也不用設逾時。

位置：環境變數 `DUCK_CAMERA_LOCK_DIR`，沒設就用 `~/duck/run`。服務和工具要用同一個帳號與同一個位置。
"""

from __future__ import annotations

import fcntl
import os
import time
from pathlib import Path
from typing import Callable

#: 工具最多等服務讓出鏡頭多久。
BORROW_WAIT_S = 5.0


def lock_dir() -> Path:
    env = os.environ.get("DUCK_CAMERA_LOCK_DIR")
    return Path(env) if env else Path.home() / "duck" / "run"


class _Flock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._fd: int | None = None

    def try_acquire(self) -> bool:
        if self._fd is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return False
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd
        return True

    def release(self) -> None:
        if self._fd is not None:
            os.close(self._fd)  # 關掉就放開
            self._fd = None

    def __del__(self) -> None:  # 忘了關也不要一直佔著
        try:
            self.release()
        except Exception:  # noqa: BLE001 直譯器結束時
            pass


class ServiceLock:
    """常駐服務用：拿不到就算了，不等、不提出借用。"""

    def __init__(self, directory: Path | None = None) -> None:
        self._camera = _Flock((directory or lock_dir()) / "camera.lock")

    def acquire(self) -> bool:
        return self._camera.try_acquire()

    def release(self) -> None:
        self._camera.release()


class BorrowLock:
    """手動工具用：先提出借用，等服務讓出來。"""

    def __init__(self, directory: Path | None = None, wait_s: float = BORROW_WAIT_S,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> None:
        d = directory or lock_dir()
        self._request, self._camera = _Flock(d / "camera.request"), _Flock(d / "camera.lock")
        self.wait_s, self.clock, self.sleep = wait_s, clock, sleep

    def acquire(self) -> bool:
        end = self.clock() + self.wait_s
        while True:
            # 一次沒拿到不代表有別的工具：服務檢查的那一瞬間也會碰到這個鎖
            if self._request.try_acquire() and self._camera.try_acquire():
                return True
            if self.clock() >= end:
                self.release()
                return False
            self.sleep(0.05)

    def release(self) -> None:
        self._camera.release()
        self._request.release()


def borrow_requested(directory: Path | None = None) -> bool:
    """服務用：有沒有工具要借鏡頭。"""
    probe = _Flock((directory or lock_dir()) / "camera.request")
    if probe.try_acquire():
        probe.release()
        return False
    return True
