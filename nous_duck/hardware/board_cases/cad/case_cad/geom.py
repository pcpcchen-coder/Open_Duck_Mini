"""manifold3d 的小工具（寫法照 `head_shell/cad/head_cad/geom.py`；各個 CAD 獨立，不互相 import）。"""

from __future__ import annotations

import numpy as np
import trimesh
from manifold3d import Manifold, OpType

SEGMENTS = 48


def box(x0: float, x1: float, y0: float, y1: float, z0: float, z1: float) -> Manifold:
    return Manifold.cube([x1 - x0, y1 - y0, z1 - z0]).translate([x0, y0, z0])


def cyl_z(x: float, y: float, d: float, z0: float, z1: float) -> Manifold:
    return Manifold.cylinder(z1 - z0, d / 2, d / 2, SEGMENTS).translate([x, y, z0])


def cyl_x(y: float, z: float, d: float, x0: float, x1: float) -> Manifold:
    return Manifold.cylinder(x1 - x0, d / 2, d / 2, SEGMENTS).rotate([0, 90, 0]).translate([x0, y, z])


def union(parts: list[Manifold]) -> Manifold:
    return Manifold.batch_boolean(parts, OpType.Add)


def cut(base: Manifold, cutters: list[Manifold]) -> Manifold:
    return base - union(cutters)


def to_trimesh(m: Manifold) -> trimesh.Trimesh:
    mesh = m.to_mesh()
    return trimesh.Trimesh(vertices=np.asarray(mesh.vert_properties)[:, :3], faces=np.asarray(mesh.tri_verts), process=True)
