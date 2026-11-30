"""元件的**示意**外形（給干涉測試用，不是實物量測）。"""

from __future__ import annotations

from manifold3d import Manifold

from . import params as P
from .geom import box, cyl
from .parts import pi_keepout, sled_plate_x


def pi4() -> Manifold:
    """Pi 4 加往兩側的線（[量]：往後凸出 18 mm、在鎖合面下緣往上 75～110 mm、每側比上游內寬多 5 mm）。"""
    return box(P.PI_X_BACK, P.FRONT_X + 1, -P.PI_HALF_W, P.PI_HALF_W, P.PI_Z0, P.PI_Z1)


def holders_and_cells() -> Manifold:
    gx0, _ = sled_plate_x()
    z0, z1 = P.HOLDER_Z0, P.HOLDER_Z0 + P.HOLDER_L
    out = []
    for s in (1, -1):
        y = s * P.HOLDER_W / 2
        out.append(box(gx0 - P.HOLDER_H, gx0, y - P.HOLDER_W / 2, y + P.HOLDER_W / 2, z0, z1))
        out.append(cyl("z", (gx0 - P.CELL_TOP + P.CELL_D / 2, y, 0), P.CELL_D / 2, z0 + 3, z1 - 3))
        for z in (z0 - P.HOLDER_TAB, z1):  # 焊片
            out.append(box(gx0 - 8, gx0, y - 4, y + 4, z, z + P.HOLDER_TAB))
    return Manifold.batch_boolean(out, __import__("manifold3d").OpType.Add)


def all_mocks() -> dict[str, Manifold]:
    return {"pi4": pi4(), "batteries": holders_and_cells()}


__all__ = ["all_mocks", "pi4", "holders_and_cells", "pi_keepout"]
