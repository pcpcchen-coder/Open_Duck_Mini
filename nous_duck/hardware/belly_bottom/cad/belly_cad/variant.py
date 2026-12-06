"""版本：主版本（""）與「試試看」的橫向肋版本（"_hrib"，使用者 2026-12-06）。

加寬 3 mm 的比較版在使用者選定主版本後拿掉了（WIDEN_MM 一律 0）。
"""

from __future__ import annotations

from contextlib import contextmanager

from . import params as P

#: 檔名後綴 → 設定
VARIANTS = {"": {"widen": 0.0, "h_rib": False}, "_hrib": {"widen": 0.0, "h_rib": True}}


@contextmanager
def use(suffix: str):
    v = VARIANTS[suffix]
    old = P.WIDEN_MM, P.H_RIB
    P.WIDEN_MM, P.H_RIB = v["widen"], v["h_rib"]
    try:
        yield
    finally:
        P.WIDEN_MM, P.H_RIB = old


@contextmanager
def widen(mm: float):
    old = P.WIDEN_MM
    P.WIDEN_MM = mm
    try:
        yield
    finally:
        P.WIDEN_MM = old
