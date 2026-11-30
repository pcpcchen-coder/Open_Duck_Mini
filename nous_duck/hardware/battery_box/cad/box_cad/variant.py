"""版本：整個電池段往鴨子後方多移 REAR_SHIFT mm（電池匣離 Pi 更遠、觸點面也往後）。

2026-11-30 使用者要一個「電池盒離 Pi 多 10 mm、整體往後 10 mm」的版本。充電座已經印好不能改，
所以觸點面往後 10 mm 的結果是：鴨子停進充電座時，整隻會**比原本往前停 10 mm**（觸點一樣對上）。
"""

from __future__ import annotations

from contextlib import contextmanager

from . import params as P

SHIFTED = ("BOSS_FACE_X", "SLED_FRONT_X", "PARTITION_FRONT_X", "LID_SCREW_X")
VARIANTS = {"": 0.0, "_plus10": 10.0}


@contextmanager
def rear_shift(mm: float):
    saved = {k: getattr(P, k) for k in SHIFTED + ("DOCK_V_C",)}
    try:
        for k in SHIFTED:
            setattr(P, k, saved[k] - mm)
        P.DOCK_V_C = saved["DOCK_V_C"] + mm
        yield
    finally:
        for k, v in saved.items():
            setattr(P, k, v)
