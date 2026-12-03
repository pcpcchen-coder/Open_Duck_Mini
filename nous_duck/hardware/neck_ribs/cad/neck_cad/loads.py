"""頭變重以後，頸部各連接件扛的重力負載（開發工具；README §1 的數字從這裡來，CI 不跑）。

    python -m neck_cad.loads

方法（只算靜態重力，1 g；走路衝擊、跌倒另計）：
- 上游 `robot.xml`，把 `head_assembly` 換成新頭殼的質量與重心（params，**估計**）；轉動慣量照質量比例放大。
- 掃姿勢：機身前後、左右各傾 −15／0／15°，neck_pitch、head_pitch、head_yaw、head_roll 各取數個角度（含兩端）。
- 每個關節「下游整串」的重力，對關節軸心取力矩，拆成：
  - 繞關節軸的分量 → 舵機要出的保持扭力；
  - 垂直關節軸的分量 → 由連接件與舵機軸承扛的彎矩（這就是連接件的負擔）。
"""

from __future__ import annotations

import itertools

import numpy as np

from . import params as P
from .kinematics import ROBOT_XML, _xml_geom

JOINTS = ("neck_pitch", "head_pitch", "head_yaw", "head_roll")
#: 關節軸心上的彎矩，主要由哪個連接件扛（連接件從這個關節一路接到下一個關節）
CARRIER = {
    "neck_pitch": "脖子兩片側板（下端接 neck_pitch 舵盤，上端夾 head_pitch 舵機）",
    "head_pitch": "head_pitch_to_yaw（下端接 head_pitch 舵盤，上下夾 head_yaw 舵盤）",
    "head_yaw": "head_yaw_to_roll 的底環（接 head_yaw 舵機）",
    "head_roll": "head_yaw_to_roll 的側擺立牆與後方軸座（頭的重量從這裡進來）",
}
GRID = {"tilt": [-15, 0, 15], "neck_pitch": 4, "head_pitch": 3, "head_yaw": 9, "head_roll": 3}


def model(new: bool):
    import mujoco

    m = mujoco.MjModel.from_xml_path(str(ROBOT_XML))
    if new:
        h = m.body("head_assembly").id
        pos, rot = _xml_geom("head")
        com = np.asarray(P.HEAD_COM_NEW_MM) / 1000.0 @ rot.T + pos
        m.body_inertia[h] *= P.HEAD_MASS_NEW_KG / m.body_mass[h]
        m.body_mass[h] = P.HEAD_MASS_NEW_KG
        m.body_ipos[h] = com
    return m


def _subtree(m, root: int) -> list[int]:
    out = [root]
    for b in range(m.nbody):
        a = b
        while a > 0:
            a = m.body_parentid[a]
            if a == root:
                out.append(b)
                break
    return out


def loads(new: bool) -> dict[str, dict[str, float]]:
    import mujoco

    m = model(new)
    d = mujoco.MjData(m)
    g = np.array([0, 0, -9.81])
    child = {j: m.jnt_bodyid[m.joint(j).id] for j in JOINTS}
    sub = {j: _subtree(m, child[j]) for j in JOINTS}
    ranges = [np.linspace(*np.degrees(m.jnt_range[m.joint(j).id]), GRID[j]) for j in JOINTS]
    out = {j: {"torque": 0.0, "bend": 0.0} for j in JOINTS}
    out["_mass_g"] = {"head_assembly": round(float(m.body_mass[m.body("head_assembly").id]) * 1000)}
    for tp, tr, *q in itertools.product(GRID["tilt"], GRID["tilt"], *ranges):
        d.qpos[:] = m.qpos0
        quat = np.zeros(4)
        mujoco.mju_euler2Quat(quat, np.radians([tr, tp, 0]), "xyz")
        d.qpos[3:7] = quat
        for j, v in zip(JOINTS, q):
            d.qpos[m.jnt_qposadr[m.joint(j).id]] = np.radians(v)
        mujoco.mj_kinematics(m, d)
        for j in JOINTS:
            jid = m.joint(j).id
            a, ax = d.xanchor[jid], d.xaxis[jid]
            mass = sum(m.body_mass[b] for b in sub[j])
            com = sum(m.body_mass[b] * d.xipos[b] for b in sub[j]) / mass
            M = np.cross(com - a, mass * g)
            t = float(abs(M @ ax))
            b = float(np.linalg.norm(M - (M @ ax) * ax))
            out[j]["torque"] = max(out[j]["torque"], t)
            out[j]["bend"] = max(out[j]["bend"], b)
    return out


def main() -> None:
    old, new = loads(False), loads(True)
    print(f"頭組質量：上游 {old['_mass_g']['head_assembly']} g → 新 {new['_mass_g']['head_assembly']} g（估計）")
    print("關節 | 舵機保持扭力 N·m（上游 → 新，占 STS3215 額定） | 連接件彎矩 N·m（上游 → 新，倍數） | 負責的連接件")
    for j in JOINTS:
        o, n = old[j], new[j]
        print(
            f"{j} | {o['torque']:.3f} → {n['torque']:.3f}（{n['torque'] / P.SERVO_TORQUE_NM:.0%}）"
            f" | {o['bend']:.3f} → {n['bend']:.3f}（×{n['bend'] / o['bend']:.2f}） | {CARRIER[j]}"
        )


if __name__ == "__main__":
    main()
