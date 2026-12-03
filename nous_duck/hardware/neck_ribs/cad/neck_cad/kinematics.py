"""用上游 MJCF（`robot.xml`，唯讀）算頸頭關節在各姿勢下，其他零件相對於某個連接件的位置。

座標：連接件自己的組裝座標（= 上游 `print/*.stl` 座標，mm）。換算用 robot.xml 裡該網格 geom 的
原始 pos／quat（MuJoCo 編譯時會把網格移到質心，編譯後的 geom_pos 不能直接用）。
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from functools import lru_cache

import numpy as np
from manifold3d import Manifold, Mesh

from .upstream import REPO

ROBOT_XML = REPO / "mini_bdx" / "robots" / "open_duck_mini_v2" / "robot.xml"
HEAD_JOINTS = ("neck_pitch", "head_pitch", "head_yaw", "head_roll")


def _quat_to_mat(q) -> np.ndarray:
    w, x, y, z = np.asarray(q, float) / np.linalg.norm(q)
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ]
    )


def _xml_geom(mesh: str) -> tuple[np.ndarray, np.ndarray]:
    for g in ET.parse(ROBOT_XML).getroot().iter("geom"):
        if g.get("mesh") == mesh:
            pos = np.array([float(v) for v in g.get("pos", "0 0 0").split()])
            return pos, _quat_to_mat([float(v) for v in g.get("quat", "1 0 0 0").split()])
    raise ValueError(f"robot.xml 找不到 {mesh}")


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

    def others(self, part: str, body: str) -> list[tuple[str, str, np.ndarray, np.ndarray]]:
        """不在 body 上的所有網格，換到 part 的組裝座標（mm）：(body 名, 網格名, 頂點, 面)。"""
        bid = self.m.body(body).id
        pos, rot = _xml_geom(part)
        R, p0 = self.d.xmat[bid].reshape(3, 3), self.d.xpos[bid]
        out = []
        for gi in range(self.m.ngeom):
            if self.m.geom_type[gi] != self.mj.mjtGeom.mjGEOM_MESH or self.m.geom_bodyid[gi] == bid:
                continue
            mid = self.m.geom_dataid[gi]
            va, vn = self.m.mesh_vertadr[mid], self.m.mesh_vertnum[mid]
            fa, fn = self.m.mesh_faceadr[mid], self.m.mesh_facenum[mid]
            v = self.m.mesh_vert[va : va + vn] @ self.d.geom_xmat[gi].reshape(3, 3).T + self.d.geom_xpos[gi]
            v = (((v - p0) @ R) - pos) @ rot * 1000.0
            out.append((self.m.body(self.m.geom_bodyid[gi]).name, self.m.mesh(mid).name, v, self.m.mesh_face[fa : fa + fn].copy()))
        return out

    def joint_range_deg(self, j: str) -> tuple[float, float]:
        lo, hi = self.m.jnt_range[self.m.joint(j).id]
        return float(np.degrees(lo)), float(np.degrees(hi))


def solid(v: np.ndarray, f: np.ndarray) -> Manifold:
    """網格轉成實體；不是封閉流形就用凸包（保守）。上游頸頭附近的網格都是封閉流形。"""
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
