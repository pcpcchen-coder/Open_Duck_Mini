"""給眼睛子行程用的假實體螢幕（spawn 的子行程要能匯入，所以放在獨立模組）。"""
import time


class _Fake:
    def __init__(self, mode: str, after: int):
        self.mode, self.after, self.frames, self.pixels_sent, self.blits, self.last_sent = mode, after, 0, 0, 0, None
        self.reinit_calls = []

    def show(self, left, right):
        if self.frames >= self.after:
            if self.mode == "fail":
                raise OSError("spi gone")
            if self.mode == "hang":
                time.sleep(3600)  # SPI 卡住：送的執行緒停在這裡
        self.frames += 1
        self.last_sent = time.monotonic()
        return 0

    def reinit(self, hard=False):
        if self.mode == "reinit_fail":
            raise OSError("spi gone during reinit")
        self.reinit_calls.append(hard)

    def close(self):
        pass


def open_fake(mode: str = "ok", after: int = 10**9):
    return _Fake(mode, after)
