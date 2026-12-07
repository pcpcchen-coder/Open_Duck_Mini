"""從上游 MJCF 算出鴨子站姿（home）的幾何，換到車座標（做法和 `hardware/dock/cad/dock_cad/duck.py` 相同）。

只唯讀上游檔案：`mini_bdx/robots/open_duck_mini_v2/robot.xml` 與同目錄的網格。
站姿用上游 Open_Duck_Playground `scene_flat_terrain.xml` 的 `home` keyframe。

車座標：X 前、Y 左、Z 上；Z = 0 是地板、X = Y = 0 是軀幹位置。坐上車的鴨子整隻再往上 LIFT。
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

from . import params as P

#: 上游 Open_Duck_Playground（main，2026-11-13 取得）scene_flat_terrain.xml 的 home keyframe。
HOME_POSE = {
    "left_hip_yaw": 0.002,
    "left_hip_roll": 0.053,
    "left_hip_pitch": -0.63,
    "left_knee": 1.368,
    "left_ankle": -0.784,
    "neck_pitch": 0.0,
    "head_pitch": 0.0,
    "head_yaw": 0.0,
    "head_roll": 0.0,
    "right_hip_yaw": -0.003,
    "right_hip_roll": -0.065,
    "right_hip_pitch": 0.635,
    "right_knee": 1.379,
    "right_ankle": -0.796,
}

ROBOT_DIR = Path("mini_bdx/robots/open_duck_mini_v2")
#: 上游 print/body_back.stl 的平面背板外表面（print frame x）減掉觸點凸台突出量（8 mm）。
#: 和 hardware/dock/cad/dock_cad/params.py 的 BOSS_FACE_X 相同。
BOSS_FACE_PRINT_X = -135.0 - 8.0

#: 這些網格是腿（髖 roll 以下）；坐車時腳懸空，要特別檢查它們。
LEG_MESHES = ("foot", "leg", "knee", "ankle", "tibia", "shin", "hip", "roll", "palonier")


def default_repo_root() -> Path:
    # .../nous_duck/hardware/tracks/cad/tracks_cad/duck.py → repo 根目錄往上 5 層
    return Path(__file__).resolve().parents[5]


@dataclass
class DuckPart:
    name: str
    body: str
    vertices: np.ndarray  # (N, 3) mm，車座標（站在地上，還沒抬高）
    faces: np.ndarray


@dataclass
class Duck:
    parts: list[DuckPart]
    #: 整隻質量（kg，上游模型）、質心（mm，車座標，站在地上）。
    mass_kg: float
    com: np.ndarray
    #: 觸點凸台外表面的 X（車座標）。
    dock_face_x: float

    def vertices(self, lift: float = 0.0) -> np.ndarray:
        return np.vstack([p.vertices for p in self.parts]) + np.array([0, 0, lift])

    def meshes(self, lift: float = 0.0):
        import trimesh

        return [
            (p.name, p.body, trimesh.Trimesh(p.vertices + np.array([0, 0, lift]), p.faces, process=False))
            for p in self.parts
        ]


def _body_back_geom_pos_mm(robot_xml: Path) -> np.ndarray:
    root = ET.parse(robot_xml).getroot()
    for geom in root.iter("geom"):
        if geom.get("mesh") == "body_back":
            return np.array([float(v) for v in geom.get("pos", "0 0 0").split()]) * 1000.0
    raise ValueError("robot.xml 找不到 body_back 網格")


@lru_cache(maxsize=2)
def load_duck(repo_root: Path | None = None) -> Duck:
    import mujoco  # 只有需要鴨子幾何時才載入

    repo_root = Path(repo_root or default_repo_root())
    robot_xml = repo_root / ROBOT_DIR / "robot.xml"
    m = mujoco.MjModel.from_xml_path(str(robot_xml))
    d = mujoco.MjData(m)
    for name, value in HOME_POSE.items():
        d.qpos[m.jnt_qposadr[m.joint(name).id]] = value
    mujoco.mj_kinematics(m, d)
    mujoco.mj_comPos(m, d)

    raw = []
    for gi in range(m.ngeom):
        if m.geom_type[gi] != mujoco.mjtGeom.mjGEOM_MESH:
            continue
        mid = m.geom_dataid[gi]
        vadr, vnum = m.mesh_vertadr[mid], m.mesh_vertnum[mid]
        fadr, fnum = m.mesh_faceadr[mid], m.mesh_facenum[mid]
        verts = m.mesh_vert[vadr : vadr + vnum] @ d.geom_xmat[gi].reshape(3, 3).T + d.geom_xpos[gi]
        body = m.body(m.geom_bodyid[gi]).name
        raw.append((m.mesh(mid).name, body, verts * 1000.0, m.mesh_face[fadr : fadr + fnum].copy()))

    floor = min(v[:, 2].min() for _, _, v, _ in raw)
    trunk = m.body("trunk_assembly").id
    if not np.allclose(d.xmat[trunk].reshape(3, 3), np.eye(3), atol=1e-9):
        raise ValueError("站姿下軀幹應該沒有旋轉；上游模型可能改了，請重新檢查座標換算")
    origin = np.array([d.xpos[trunk][0] * 1000.0, d.xpos[trunk][1] * 1000.0, floor])

    root = m.body_rootid[trunk]
    com = d.subtree_com[root] * 1000.0 - origin
    mass = float(m.body_subtreemass[root])
    face_x = BOSS_FACE_PRINT_X + _body_back_geom_pos_mm(robot_xml)[0] + d.xpos[trunk][0] * 1000.0 - origin[0]

    parts = [DuckPart(n, b, v - origin, f) for n, b, v, f in raw]
    return Duck(parts=parts, mass_kg=mass, com=com, dock_face_x=float(face_x))
