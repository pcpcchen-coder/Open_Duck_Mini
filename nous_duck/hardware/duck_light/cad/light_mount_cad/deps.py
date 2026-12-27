"""唯讀借用箱型外殼、圓頂外殼與它們借用的 CAD，不改它們。"""

from __future__ import annotations

import sys
from pathlib import Path

HARDWARE = Path(__file__).resolve().parents[3]
for _d in ("box_shell", "dome_shell"):
    _p = str(HARDWARE / _d / "cad")
    if _p not in sys.path:
        sys.path.append(_p)

from box_shell_cad import check as BC  # noqa: E402,F401
from box_shell_cad import parts as BX  # noqa: E402,F401
from box_shell_cad import shape as BS  # noqa: E402,F401
from box_shell_cad.deps import Manifold, box, cyl, hp, to_trimesh  # noqa: E402,F401
from dome_shell_cad import parts as DX  # noqa: E402,F401

sys.path.append(str(HARDWARE / "duck_light" / "calc"))
import estimates as EST  # noqa: E402,F401  電流與發熱只有這一個來源
