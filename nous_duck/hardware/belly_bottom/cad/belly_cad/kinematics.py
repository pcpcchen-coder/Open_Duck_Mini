"""用上游 MJCF（`robot.xml`，唯讀）算腿在各關節角度時的網格，換到 body_middle_bottom 的座標。"""

from __future__ import annotations

from functools import lru_cache

import numpy as np
from manifold3d import Manifold, Mesh

from .upstream import REPO

ROBOT_XML = REPO / "mini_bdx" / "robots" / "open_duck_mini_v2" / "robot.xml"
#: robot.xml 裡軀幹網格（body_* 共用）的 geom pos，m
BODY_GEOM_POS = np.array([-0.019, 0.0, 0.0648909])
HIP = {"left": "hip_roll_assembly", "right": "hip_roll_assembly_2"}


class Duck:
    def __init__(self):
        import mujoco

        self.mj = mujoco
        self.m = mujoco.MjModel.from_xml_path(str(ROBOT_XML))
        self.d = mujoco.MjData(self.m)

    def set_pose(self, q_deg: dict[str, float] | None = None) -> None:
        self.d.qpos[:] = self.m.qpos0
        for k, v in (q_deg or {}).items():
            self.d.qpos[self.m.jnt_qposadr[self.m.joint(k).id]] = np.radians(v)
        self.mj.mj_kinematics(self.m, self.d)

    def subtree(self, name: str) -> set[int]:
        out = {self.m.body(name).id}
        changed = True
        while changed:
            changed = False
            for b in range(self.m.nbody):
                if b not in out and self.m.body_parentid[b] in out:
                    out.add(b)
                    changed = True
        return out

    def meshes(self, bodies: set[int]) -> list[tuple[str, np.ndarray, np.ndarray]]:
        """這些 body 的網格頂點（body_middle_bottom 座標，mm）與面。"""
        tb = self.m.body("trunk_assembly").id
        rot, p0 = self.d.xmat[tb].reshape(3, 3), self.d.xpos[tb]
        out = []
        for gi in range(self.m.ngeom):
            if self.m.geom_type[gi] != self.mj.mjtGeom.mjGEOM_MESH or self.m.geom_bodyid[gi] not in bodies:
                continue
            mid = self.m.geom_dataid[gi]
            va, vn = self.m.mesh_vertadr[mid], self.m.mesh_vertnum[mid]
            fa, fn = self.m.mesh_faceadr[mid], self.m.mesh_facenum[mid]
            v = self.m.mesh_vert[va : va + vn] @ self.d.geom_xmat[gi].reshape(3, 3).T + self.d.geom_xpos[gi]
            v = ((v - p0) @ rot - BODY_GEOM_POS) * 1000.0
            out.append((self.m.mesh(mid).name, v, self.m.mesh_face[fa : fa + fn].copy()))
        return out


def solid(v: np.ndarray, f: np.ndarray) -> Manifold:
    """網格轉成實體；不是封閉流形就用凸包（保守）。"""
    try:
        m = Manifold(Mesh(vert_properties=np.asarray(v, np.float32), tri_verts=np.asarray(f, np.uint32)))
        if m.status().name == "NoError" and m.volume() > 0:
            return m
    except Exception:
        pass
    return Manifold.hull_points(np.asarray(v).tolist())


@lru_cache(maxsize=1)
def duck() -> Duck:
    return Duck()
