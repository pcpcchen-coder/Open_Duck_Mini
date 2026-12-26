"""唯讀借用履帶、頭殼、充電座的 CAD（各自的資料夾，不改它們）。"""

from __future__ import annotations

import sys
from pathlib import Path

HARDWARE = Path(__file__).resolve().parents[3]
for _d in ("tracks", "head_shell", "dock"):
    _p = str(HARDWARE / _d / "cad")
    if _p not in sys.path:
        sys.path.append(_p)

from manifold3d import Manifold  # noqa: E402,F401
from tracks_cad.geom import box, cyl, extrude_yz, from_trimesh, to_trimesh  # noqa: E402,F401


def hp():
    from head_cad import params

    return params
