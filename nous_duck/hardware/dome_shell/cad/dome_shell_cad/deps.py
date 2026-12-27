"""唯讀借用箱型外殼的 CAD（鎖架、姿勢、載入車與頭的程式），不改它。"""

from __future__ import annotations

import sys
from pathlib import Path

_BOX = str(Path(__file__).resolve().parents[3] / "box_shell" / "cad")
if _BOX not in sys.path:
    sys.path.append(_BOX)

from box_shell_cad import check as BC  # noqa: E402,F401
from box_shell_cad import params as BP  # noqa: E402,F401
from box_shell_cad import parts as BX  # noqa: E402,F401
from box_shell_cad.deps import Manifold, box, cyl, from_trimesh, hp, to_trimesh  # noqa: E402,F401
