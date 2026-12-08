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
        self._solids: dict[int, Manifold] = {}
        self._hulls: dict[int, np.ndarray] = {}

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

    def posed(self, bodies: set[int]) -> list[tuple[str, Manifold, tuple[np.ndarray, np.ndarray]]]:
        """這些 body 現在姿勢的實體與外框（body_middle_bottom 座標，mm）。

        外框由網格凸包頂點轉換後算出，和網格頂點的外框完全相同，但不用逼實體把整個網格轉換一次。

        和對 meshes() 的頂點呼叫 `solid()` 結果相同，但實體在網格自己的座標裡只建一次（`solid()` 很慢），
        之後每個姿勢只做仿射轉換；凸包退路對仿射轉換也成立（轉換後的凸包＝凸包的轉換）。"""
        tb = self.m.body("trunk_assembly").id
        rot, p0 = self.d.xmat[tb].reshape(3, 3), self.d.xpos[tb]
        out = []
        for gi in self._mesh_geoms(bodies):
            mid = self.m.geom_dataid[gi]
            rg, pg = self.d.geom_xmat[gi].reshape(3, 3), self.d.geom_xpos[gi]
            a = 1000.0 * rot.T @ rg
            b = 1000.0 * (rot.T @ (pg - p0) - BODY_GEOM_POS)
            hv = self._hull_verts(mid) @ a.T + b
            out.append((self.m.mesh(mid).name, self._local_solid(mid).transform(np.hstack([a, b[:, None]])), (hv.min(0), hv.max(0))))
        return out

    def _hull_verts(self, mid: int) -> np.ndarray:
        if mid not in self._hulls:
            va, vn = self.m.mesh_vertadr[mid], self.m.mesh_vertnum[mid]
            hull = Manifold.hull_points(self.m.mesh_vert[va : va + vn].astype(np.float64).tolist())
            self._hulls[mid] = np.asarray(hull.to_mesh().vert_properties, np.float64)[:, :3]
        return self._hulls[mid]

    def _local_solid(self, mid: int) -> Manifold:
        if mid not in self._solids:
            va, vn = self.m.mesh_vertadr[mid], self.m.mesh_vertnum[mid]
            fa, fn = self.m.mesh_faceadr[mid], self.m.mesh_facenum[mid]
            self._solids[mid] = solid(self.m.mesh_vert[va : va + vn].astype(np.float64), self.m.mesh_face[fa : fa + fn])
        return self._solids[mid]

    def _mesh_geoms(self, bodies: set[int]) -> list[int]:
        return [gi for gi in range(self.m.ngeom) if self.m.geom_type[gi] == self.mj.mjtGeom.mjGEOM_MESH and self.m.geom_bodyid[gi] in bodies]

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
