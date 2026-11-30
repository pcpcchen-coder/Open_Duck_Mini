"""和**已印好的充電座**（`dock/cad`，不能改）比對：鴨子停好時新電池盒不撞充電座，觸片位置和充電座設計一致。

只在測試與開發時用：會 import `dock/cad` 的程式（需要 mujoco 算鴨子站姿）。
"""

from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path

DOCK_CAD = Path(__file__).resolve().parents[3] / "dock" / "cad"


@lru_cache(maxsize=1)
def dock():
    if str(DOCK_CAD) not in sys.path:
        sys.path.insert(0, str(DOCK_CAD))
    from dock_cad import params as dp  # noqa: E402
    from dock_cad.build import build  # noqa: E402
    from dock_cad.duck import load_duck  # noqa: E402

    r = build()
    duck = load_duck()
    return dp, r, duck


def box_in_dock_frame(m):
    _, _, duck = dock()
    return m.translate(list(duck.print_to_dock_offset))
