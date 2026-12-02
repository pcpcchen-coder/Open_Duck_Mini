"""版本：主版本（不加寬）與 _wide3（往後加寬 3 mm）。"""

from __future__ import annotations

from contextlib import contextmanager

from . import params as P

VARIANTS = {"": 0.0, "_wide3": 3.0}


@contextmanager
def widen(mm: float):
    old = P.WIDEN_MM
    P.WIDEN_MM = mm
    try:
        yield
    finally:
        P.WIDEN_MM = old
