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

#: 拆腿版：從這兩個 body（上游 `left/right_roll_to_pitch.stl` 那一件）以下整段拿掉，
#: 也就是髖 pitch、膝、踝三顆舵機與腳。髖 yaw、髖 roll 兩顆留在鴨子上，骨盆架鎖在髖 roll 的舵盤上。
LEGLESS_CUT_BODIES = ("left_roll_to_pitch_assembly", "right_roll_to_pitch_assembly")
#: 拆腿版的髖關節角度：都用 0 位（上游的零點），骨盆架照這個姿勢設計。
LEGLESS_POSE = {"left_hip_yaw": 0.0, "left_hip_roll": 0.0, "right_hip_yaw": 0.0, "right_hip_roll": 0.0}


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
    #: 拆腿版才有：拿掉的質量（kg，上游模型）、左右髖 roll 軸（[左, 右]，每個是 (錨點 mm, 單位方向)）。
    removed_kg: float = 0.0
    hip_roll_axes: tuple = ()
    #: 頭（上游 head_assembly 以下）的質心（mm，車座標，站在地上）。估計「多出來的重量在頭上」時用。
    head_com: np.ndarray | None = None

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


def _subtree(m, root: int) -> set[int]:
    ids = {root}
    for b in range(m.nbody):
        p = b
        while p > 0 and p not in ids:
            p = m.body_parentid[p]
        if p in ids:
            ids.add(b)
    return ids


@lru_cache(maxsize=4)
def load_duck(repo_root: Path | None = None, legless: bool = False) -> Duck:
    """鴨子站姿的幾何。legless=True：拿掉髖 pitch 以下（`LEGLESS_CUT_BODIES`），髖 yaw、roll 在 0 位。

    兩種都用站姿時的地板當 z = 0、軀幹位置當 x = y = 0（軀幹在 MJCF 裡是固定的，所以兩種的軀幹位置完全一樣）。
    """
    import mujoco  # 只有需要鴨子幾何時才載入

    repo_root = Path(repo_root or default_repo_root())
    robot_xml = repo_root / ROBOT_DIR / "robot.xml"
    m = mujoco.MjModel.from_xml_path(str(robot_xml))
    d = mujoco.MjData(m)

    def pose(values: dict[str, float]) -> None:
        for name, value in values.items():
            d.qpos[m.jnt_qposadr[m.joint(name).id]] = value
        mujoco.mj_kinematics(m, d)
        mujoco.mj_comPos(m, d)

    def mesh_geoms():
        for gi in range(m.ngeom):
            if m.geom_type[gi] != mujoco.mjtGeom.mjGEOM_MESH:
                continue
            mid = m.geom_dataid[gi]
            vadr, vnum = m.mesh_vertadr[mid], m.mesh_vertnum[mid]
            fadr, fnum = m.mesh_faceadr[mid], m.mesh_facenum[mid]
            verts = m.mesh_vert[vadr : vadr + vnum] @ d.geom_xmat[gi].reshape(3, 3).T + d.geom_xpos[gi]
            yield gi, m.mesh(mid).name, verts * 1000.0, m.mesh_face[fadr : fadr + fnum].copy()

    pose(HOME_POSE)
    floor = min(v[:, 2].min() for _, _, v, _ in mesh_geoms())
    trunk = m.body("trunk_assembly").id
    if not np.allclose(d.xmat[trunk].reshape(3, 3), np.eye(3), atol=1e-9):
        raise ValueError("站姿下軀幹應該沒有旋轉；上游模型可能改了，請重新檢查座標換算")
    origin = np.array([d.xpos[trunk][0] * 1000.0, d.xpos[trunk][1] * 1000.0, floor])
    root = m.body_rootid[trunk]
    face_x = BOSS_FACE_PRINT_X + _body_back_geom_pos_mm(robot_xml)[0] + d.xpos[trunk][0] * 1000.0 - origin[0]

    cut: set[int] = set()
    removed = 0.0
    axes: tuple = ()
    if legless:
        pose(LEGLESS_POSE)
        for name in LEGLESS_CUT_BODIES:
            b = m.body(name).id
            cut |= _subtree(m, b)
            removed += float(m.body_subtreemass[b])
        axes = tuple(
            (d.xanchor[m.joint(j).id] * 1000.0 - origin, d.xaxis[m.joint(j).id].copy()) for j in ("left_hip_roll", "right_hip_roll")
        )

    keep = [b for b in _subtree(m, root) if b not in cut]
    mass = float(sum(m.body_mass[b] for b in keep))
    com = sum(m.body_mass[b] * d.xipos[b] for b in keep) / mass * 1000.0 - origin

    head = _subtree(m, m.body("head_assembly").id)
    head_com = sum(m.body_mass[b] * d.xipos[b] for b in head) / sum(m.body_mass[b] for b in head) * 1000.0 - origin

    parts = [
        DuckPart(n, m.body(m.geom_bodyid[gi]).name, v - origin, f) for gi, n, v, f in mesh_geoms() if m.geom_bodyid[gi] not in cut
    ]
    return Duck(
        parts=parts, mass_kg=mass, com=com, dock_face_x=float(face_x), removed_kg=removed, hip_roll_axes=axes, head_com=head_com
    )


def upstream_roll_to_pitch(repo_root: Path | None = None) -> tuple[np.ndarray, np.ndarray]:
    """拆腿時拿掉的上游 `left_roll_to_pitch` 那一件（0 位、車座標）的頂點與面；骨盆架的夾板照它的孔位做，測試拿它來核對。"""
    import mujoco

    repo_root = Path(repo_root or default_repo_root())
    m = mujoco.MjModel.from_xml_path(str(repo_root / ROBOT_DIR / "robot.xml"))
    d = mujoco.MjData(m)
    for name, value in LEGLESS_POSE.items():
        d.qpos[m.jnt_qposadr[m.joint(name).id]] = value
    mujoco.mj_kinematics(m, d)
    trunk = m.body("trunk_assembly").id
    for gi in range(m.ngeom):
        if m.geom_type[gi] == mujoco.mjtGeom.mjGEOM_MESH and m.mesh(m.geom_dataid[gi]).name == "left_roll_to_pitch":
            mid = m.geom_dataid[gi]
            vadr, vnum = m.mesh_vertadr[mid], m.mesh_vertnum[mid]
            fadr, fnum = m.mesh_faceadr[mid], m.mesh_facenum[mid]
            v = (m.mesh_vert[vadr : vadr + vnum] @ d.geom_xmat[gi].reshape(3, 3).T + d.geom_xpos[gi]) * 1000.0
            # 和 load_duck 同一個原點：軀幹的 x、y，站姿的地板
            off = np.array([d.xpos[trunk][0] * 1000.0, d.xpos[trunk][1] * 1000.0, 0.0])
            v = v - off
            v[:, 2] -= _floor_mm(m)
            return v, m.mesh_face[fadr : fadr + fnum].copy()
    raise ValueError("robot.xml 找不到 left_roll_to_pitch 網格")


def _floor_mm(m) -> float:
    import mujoco

    d = mujoco.MjData(m)
    for name, value in HOME_POSE.items():
        d.qpos[m.jnt_qposadr[m.joint(name).id]] = value
    mujoco.mj_kinematics(m, d)
    zs = []
    for gi in range(m.ngeom):
        if m.geom_type[gi] != mujoco.mjtGeom.mjGEOM_MESH:
            continue
        mid = m.geom_dataid[gi]
        vadr, vnum = m.mesh_vertadr[mid], m.mesh_vertnum[mid]
        zs.append(((m.mesh_vert[vadr : vadr + vnum] @ d.geom_xmat[gi].reshape(3, 3).T) + d.geom_xpos[gi])[:, 2].min())
    return min(zs) * 1000.0
