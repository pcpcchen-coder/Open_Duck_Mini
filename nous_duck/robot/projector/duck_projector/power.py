"""投影機的電源。真的開關還沒寫：要等使用者決定怎麼打開投影機（ADR-0040 §5）。

後端要有：`controls`（鴨子管不管得到電源）、`mock`、`set(on)`（做不到就丟 `PowerError`）、
`read()`（True／False，讀不到是 None）。
"""
from __future__ import annotations


class PowerError(Exception):
    pass


class NoPower:
    """鴨子不管電源：投影機一直開著，或使用者自己按。只切畫面。"""

    controls = False
    mock = False

    def set(self, on: bool) -> None:
        pass

    def read(self) -> bool | None:
        return None


class MockPower:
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
