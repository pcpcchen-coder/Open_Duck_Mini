import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
ROBOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROBOT / "settings"))  # duck_settings（讀設定、schema）


class FakeSMBus:
    """假的 smbus2.SMBus（mock）：記下每一筆傳輸。`absent=True` 時每一筆都回 NACK（errno 121）。"""

    def __init__(self, absent: bool = False, clock=None):
        self.absent = absent
        self.clock = clock
        self.log: list[tuple] = []  # (時間, 種類, 位址, 暫存器, 資料長度)
        self.closed = False

    def _check(self):
        if self.absent:
            raise OSError(121, "Remote I/O error")

    def write_i2c_block_data(self, addr, reg, data):
        self._check()
        self.log.append((self.clock() if self.clock else 0.0, "block", addr, reg, list(data)))

    def write_quick(self, addr):
        self._check()
        self.log.append((self.clock() if self.clock else 0.0, "quick", addr, None, []))

    def close(self):
        self.closed = True


class FakeClock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def sleep(self, dt: float) -> None:
        self.t += dt
