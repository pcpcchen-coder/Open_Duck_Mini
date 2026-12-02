"""版本：目前只有主版本（不往後加寬）；加寬 3 mm 的比較版在使用者選定主版本後拿掉了。"""

from __future__ import annotations

from contextlib import contextmanager

from . import params as P

VARIANTS = {"": 0.0}


@contextmanager
def widen(mm: float):
    old = P.WIDEN_MM
    P.WIDEN_MM = mm
    try:
        yield
    finally:
        P.WIDEN_MM = old
