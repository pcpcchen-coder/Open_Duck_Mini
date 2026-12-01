"""頭的質量與重心估計（**全部是估計**：列印件用 CAD 體積×密度，元件用名目或猜的值）。

列印件給兩個數字：
- `solid_g`：全實心（上限）。
- `est_g`：切片常見設定（外殼 3 圈 1.2 mm＋15 % 填充）的估計，以切片軟體為準。
"""

from __future__ import annotations

import numpy as np
from manifold3d import Manifold

from . import mocks
from . import params as P
from .parts import Part

SHELL_T = 1.2
INFILL = 0.15

#: 元件（名目值 g，低、高）與來源；都**沒秤過**，實秤後改這裡。
COMPONENTS = {
    "mic": (80.0, 40.0, 150.0, "guess：XVF3800 含外殼版，沒有官方重量"),
    "camera": (15.0, 15.0, 27.0, "datasheet：質量預算 p2_single_pi4.json 的 AR0144 值"),
    "eye_module_0": (8.4, 8.0, 15.0, "datasheet：質量預算"),
    "eye_module_1": (8.4, 8.0, 15.0, "datasheet：質量預算"),
    "speaker": (80.0, 50.0, 130.0, "guess：照片估的 USB 喇叭"),
    "switch": (3.0, 2.0, 6.0, "guess"),
    "led": (0.5, 0.3, 1.0, "guess"),
}
#: 熱熔螺母 8＋4＋4 顆、螺絲、線束（頭內那段）
HARDWARE_G = (12.0, 8.0, 25.0)
#: 上游 robot.xml 的 head_assembly 質量（含頭殼、底板、側擺舵機與座、Pi Zero、天線舵機等）
UPSTREAM_HEAD_ASSEMBLY_G = 352.6
#: 這次不再裝在頭裡的上游元件（[名目]）：Pi Zero 2 W、兩顆 SG90、兩個天線支架＋天線
REMOVED_G = {"pi_zero_2w": 15.0, "sg90_x2": 18.0, "antenna_holders_x2": 8.4}


def est_grams(m: Manifold, density: float) -> tuple[float, float]:
    vol = m.volume()
    shell = min(vol, m.surface_area() * SHELL_T)
    est = (shell + max(0.0, vol - shell) * INFILL) / 1000.0 * density
    return vol / 1000.0 * density, est


def _centroid(m: Manifold) -> np.ndarray:
    """用四面體分解算實心體的質心。"""
    mesh = m.to_mesh()
    v = np.asarray(mesh.vert_properties)[:, :3]
    f = np.asarray(mesh.tri_verts)
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    vol6 = np.einsum("ij,ij->i", a, np.cross(b, c))
    return ((a + b + c) / 4.0 * vol6[:, None]).sum(0) / vol6.sum()


def head_mass(parts: list[Part]) -> dict:
    rows = []
    total = np.zeros(3)  # 名目、低、高
    moment = np.zeros(3)
    for p in parts:
        dens = P.PLA_DENSITY if p.material == "PLA" else P.TPU_DENSITY
        solid, est = est_grams(p.solid, dens)
        q = p.qty
        rows.append({"item": p.key, "kind": "printed", "qty": q, "est_g": round(est * q, 1), "solid_g": round(solid * q, 1)})
        total += np.array([est, est, solid]) * q
        moment += _centroid(p.solid) * est * q
    m = mocks.all_mocks()
    for key, (nom, lo, hi, src) in COMPONENTS.items():
        rows.append({"item": key, "kind": "component", "qty": 1, "est_g": nom, "low_g": lo, "high_g": hi, "source": src})
        total += np.array([nom, lo, hi])
        moment += _centroid(m[key]) * nom
    rows.append({"item": "hardware_and_wiring", "kind": "other", "est_g": HARDWARE_G[0], "low_g": HARDWARE_G[1], "high_g": HARDWARE_G[2]})
    total += np.array(HARDWARE_G)
    com = moment / (total[0] - HARDWARE_G[0])
    return {
        "rows": rows,
        "new_parts_g": {"nominal": round(total[0], 0), "low": round(total[1], 0), "high": round(total[2], 0)},
        "com_head_frame_mm_excl_hardware": [round(float(c), 1) for c in com],
        "upstream_head_assembly_g": UPSTREAM_HEAD_ASSEMBLY_G,
        "removed_from_head_g": REMOVED_G,
        "note": "新頭殼的列印件＋頭上元件；底板沿用上游（不重印，不算在內），側擺舵機與座也不變。全部是估計，沒有秤過。",
    }
