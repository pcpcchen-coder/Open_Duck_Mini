"""用上游 MJCF（`robot.xml`，唯讀）算頸頭關節在各姿勢下的幾何。

- 頭殼列印座標 ↔ 世界座標：`head` 網格在 `head_assembly` 裡的 geom pos／quat（XML 原值；
  MuJoCo 編譯後會把網格移到質心，所以不能直接用編譯後的 geom_pos）。
- 側擺時，頭裡面的 `head_yaw_to_roll` 支架相對頭殼轉動；掃過的範圍給干涉測試。
- 線束長度：頭側出線點（底板 Ø15 孔）到身體側固定點（neck_pitch 轉軸）的直線距離，
  是**下限**（實際線會繞），只用來估餘長。
"""

from __future__ import annotations

import itertools
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path

import numpy as np

from . import params as P
from .upstream import default_repo_root

ROBOT_XML = Path("mini_bdx/robots/open_duck_mini_v2/robot.xml")
HEAD_JOINTS = ("neck_pitch", "head_pitch", "head_yaw", "head_roll")
#: 頭側出線點：上游底板後方 Ø15 的孔（[STL] x −44.5、y 0），在底板上緣
HEAD_CABLE_EXIT = np.array([-44.5, 0.0, P.SHEET_Z1])


def _quat_to_mat(q: np.ndarray) -> np.ndarray:
    w, x, y, z = q / np.linalg.norm(q)
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ]
    )


def _xml_geom(mesh: str, robot_xml: Path) -> tuple[np.ndarray, np.ndarray]:
    for g in ET.parse(robot_xml).getroot().iter("geom"):
        if g.get("mesh") == mesh:
            pos = np.array([float(v) for v in g.get("pos", "0 0 0").split()])
            quat = np.array([float(v) for v in g.get("quat", "1 0 0 0").split()])
            return pos, _quat_to_mat(quat)
    raise ValueError(f"robot.xml 找不到 {mesh}")


class Duck:
    def __init__(self, repo_root: Path | None = None):
        import mujoco

        self.mj = mujoco
        root = Path(repo_root or default_repo_root())
        self.xml = root / ROBOT_XML
        self.m = mujoco.MjModel.from_xml_path(str(self.xml))
        self.d = mujoco.MjData(self.m)
        self.head_pos, self.head_rot = _xml_geom("head", self.xml)  # print(m) → head_assembly 本體座標
        self.head_body = self.m.body("head_assembly").id

    # ------------------------------------------------------------ 姿勢
    def set_pose(self, pose_deg: dict[str, float] | None = None) -> None:
        self.d.qpos[:] = 0
        for name, deg in (pose_deg or {}).items():
            self.d.qpos[self.m.jnt_qposadr[self.m.joint(name).id]] = np.radians(deg)
        self.mj.mj_kinematics(self.m, self.d)

    # ------------------------------------------------------------ 座標換算（mm）
    def head_to_world(self, pts_mm: np.ndarray) -> np.ndarray:
        b = self.head_body
        local = (np.asarray(pts_mm, float) / 1000.0) @ self.head_rot.T + self.head_pos
        return (local @ self.d.xmat[b].reshape(3, 3).T + self.d.xpos[b]) * 1000.0

    def world_to_head(self, pts_mm: np.ndarray) -> np.ndarray:
        b = self.head_body
        local = ((np.asarray(pts_mm, float) / 1000.0) - self.d.xpos[b]) @ self.d.xmat[b].reshape(3, 3)
        return ((local - self.head_pos) @ self.head_rot) * 1000.0

    def geom_world(self, gi: int) -> tuple[np.ndarray, np.ndarray]:
        mid = self.m.geom_dataid[gi]
        va, vn = self.m.mesh_vertadr[mid], self.m.mesh_vertnum[mid]
        fa, fn = self.m.mesh_faceadr[mid], self.m.mesh_facenum[mid]
        v = self.m.mesh_vert[va : va + vn] @ self.d.geom_xmat[gi].reshape(3, 3).T + self.d.geom_xpos[gi]
        return v * 1000.0, self.m.mesh_face[fa : fa + fn].copy()

    def mesh_geoms(self, bodies: tuple[str, ...]) -> list[int]:
        ids = {self.m.body(b).id for b in bodies}
        return [
            gi
            for gi in range(self.m.ngeom)
            if self.m.geom_type[gi] == self.mj.mjtGeom.mjGEOM_MESH and self.m.geom_bodyid[gi] in ids
        ]

    def body_and_descendants(self, name: str) -> set[int]:
        root = self.m.body(name).id
        out = {root}
        changed = True
        while changed:
            changed = False
            for b in range(self.m.nbody):
                if b not in out and self.m.body_parentid[b] in out:
                    out.add(b)
                    changed = True
        return out


@lru_cache(maxsize=1)
def duck() -> Duck:
    return Duck()


# ------------------------------------------------------------------ 側擺掃掠
def roll_sweep_hulls(step_deg: float = 5.0) -> list[np.ndarray]:
    """頭殼座標裡，側擺 ±30° 時頭內支架（neck_yaw_assembly 的網格）各角度的頂點（每個網格各自一組）。"""
    dk = duck()
    lo, hi = P.JOINT_RANGES_DEG["head_roll"]
    out = []
    for deg in np.arange(lo, hi + 1e-9, step_deg):
        dk.set_pose({"head_roll": float(deg)})
        for gi in dk.mesh_geoms(("neck_yaw_assembly",)):
            v, _ = dk.geom_world(gi)
            out.append(dk.world_to_head(v))
    dk.set_pose()
    return out


# ------------------------------------------------------------------ 線束
def harness_poses() -> dict[str, dict[str, float]]:
    poses: dict[str, dict[str, float]] = {"neutral": {}}
    for j in HEAD_JOINTS:
        lo, hi = P.JOINT_RANGES_DEG[j]
        poses[f"{j}={lo:+.0f}"] = {j: lo}
        poses[f"{j}={hi:+.0f}"] = {j: hi}
    grids = [(P.JOINT_RANGES_DEG[j][0], 0.0, P.JOINT_RANGES_DEG[j][1]) for j in HEAD_JOINTS]
    for combo in itertools.product(*grids):
        if sum(1 for c in combo if c != 0) >= 2:
            poses["combo " + " ".join(f"{j}={c:+.0f}" for j, c in zip(HEAD_JOINTS, combo))] = dict(zip(HEAD_JOINTS, combo))
    for yaw in (P.JOINT_RANGES_DEG["head_yaw"][0], 0.0, P.JOINT_RANGES_DEG["head_yaw"][1]):
        for roll in (P.JOINT_RANGES_DEG["head_roll"][0], 0.0, P.JOINT_RANGES_DEG["head_roll"][1]):
            pose = dict(P.REST_POSE_DEG, head_yaw=yaw, head_roll=roll)
            poses[f"rest yaw={yaw:+.0f} roll={roll:+.0f}"] = pose
    return poses


def harness_lengths() -> dict[str, float]:
    dk = duck()
    jid = dk.m.joint("neck_pitch").id
    out = {}
    for name, pose in harness_poses().items():
        dk.set_pose(pose)
        body_anchor = dk.d.xanchor[jid] * 1000.0
        head_pt = dk.head_to_world(HEAD_CABLE_EXIT[None, :])[0]
        out[name] = float(np.linalg.norm(head_pt - body_anchor))
    dk.set_pose()
    return out


def harness_slack() -> dict[str, float | str]:
    lengths = harness_lengths()
    worst = max(lengths, key=lengths.get)
    base = lengths["neutral"]
    return {
        "neutral_mm": round(base, 1),
        "max_mm": round(lengths[worst], 1),
        "worst_pose": worst,
        "min_mm": round(min(lengths.values()), 1),
        "slack_mm": round(lengths[worst] - base + P.HARNESS_EXTRA, 1),
        "poses": len(lengths),
    }
