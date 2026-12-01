"""唯讀量上游 `print/body_back.stl` 的鎖合孔位（給測試比對）。"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import trimesh

from .geom import from_trimesh


def upstream_screw_holes(x: float = -96.0) -> list[tuple[float, float]]:
    root = Path(__file__).resolve().parents[5]
    m = from_trimesh(trimesh.load(root / "print" / "body_back.stl"))
    # 繞 y 轉 −90°：x → z（切 x = const 的平面）；轉完 (x', y') = (−z, y)
    out = []
    for poly in m.rotate([0, -90, 0]).slice(x).to_polygons():
        p = np.asarray(poly)
        c = p.mean(0)
        r = np.linalg.norm(p - c, axis=1)
        if r.max() < 3 and r.std() < 0.3:
            out.append((round(float(c[1]), 1), round(float(-c[0]), 1)))
    return out
