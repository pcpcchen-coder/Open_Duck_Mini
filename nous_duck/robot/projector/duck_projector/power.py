"""投影機的電源（ADR-0040 §5）。都在投影的專用執行緒叫。

`set` 做不到就丟 `PowerError`；要分好幾步的（紅外線）先排著，由 `step` 送，之後才失敗也從 `step` 丟。
"""
from __future__ import annotations


class PowerError(Exception):
    pass


class NoPower:
    """鴨子不管電源：投影機一直開著，或使用者自己按。只切畫面。"""

    controls = False  # 鴨子管不管得到電源
    mock = False

    def configure(self, settings) -> None:
        pass

    def set(self, on: bool) -> None:
        pass

    def step(self) -> None:
        pass

    def press(self) -> None:
        """只送一次遙控器的電源鍵。"""
        raise PowerError("ir_disabled")

    def ready_in(self, warmup_s: float) -> float:
        """`set(True)` 之後，幾秒後可以送畫面。"""
        return warmup_s

    def flush(self) -> None:
        """結束前把還沒做完的做完。"""

    def read(self) -> bool | None:
        """實際開著嗎；讀不到是 None。"""
        return None


class MockPower(NoPower):
    """假的電源開關（mock）：沒有接任何東西。"""

    controls = True
    mock = True

    def __init__(self):
        self.on = False
        self.fail = False

    def set(self, on: bool) -> None:
        if self.fail:
            raise PowerError("mock failure")
        self.on = on

    def read(self) -> bool | None:
        return self.on
