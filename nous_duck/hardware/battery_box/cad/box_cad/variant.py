"""版本：整個電池段往鴨子後方多移 REAR_SHIFT mm（電池匣離 Pi 更遠、觸點面也往後）。

2026-11-30 使用者要一個「電池盒離 Pi 多 10 mm、整體往後 10 mm」的版本。充電座已經印好不能改，
所以觸點面往後 10 mm 的結果是：鴨子停進充電座時，整隻會**比原本往前停 10 mm**（觸點一樣對上）。
"""

from __future__ import annotations

from contextlib import contextmanager

from . import params as P

SHIFTED = ("BOSS_FACE_X", "SLED_FRONT_X", "PARTITION_FRONT_X", "LID_SCREW_X")
#: 字尾 → (往後移多少 mm, 靠 Pi 那側在鎖孔補強塊以上挖空多寬 mm；0＝不挖)
VARIANTS = {"": (0.0, 0.0), "_plus10": (10.0, 0.0), "_gap15": (10.0, 15.0)}


@contextmanager
def rear_shift(mm: float, open_mm: float = 0.0):
    """open_mm：2026-11-30 使用者要的第三版——靠 Pi 那一側（從鎖合面往後 open_mm；先做 10 mm，使用者再要多挖 5 mm → 15 mm）在四個鎖孔的補強塊（z ＞ BUTTRESS_TOP_Z）以上
    整段拿掉，鎖好後電池盒和機身之間、Pi 那段有一條 10 mm 的透空間隙。"""
    saved = {k: getattr(P, k) for k in SHIFTED + ("DOCK_V_C", "GAP_OPEN_MM")}
    try:
        for k in SHIFTED:
            setattr(P, k, saved[k] - mm)
        P.DOCK_V_C = saved["DOCK_V_C"] + mm
        P.GAP_OPEN_MM = open_mm
        yield
    finally:
        for k, v in saved.items():
            setattr(P, k, v)
