"""給舵機控制台「拆腿履帶版」3D 用的擺放資料：`../stl/legless_assembly.json`。

控制台的 3D（`assembly_viewer/web/src/console/`）要把拆腿版的車畫在鴨子底下。這裡不另外存一份網格，
只輸出「repo 裡的列印方向 STL（`../stl/*.stl`）要怎麼擺到車上」：
- 每個零件、每個位置一個 4×4 矩陣（列印方向 → 車座標，mm）。矩陣是把 `Part.place()` 套在一個小四面體上
  反推出來的（`placement_matrices`），所以和 `parts.py` 的擺法一定一致；測試再拿 STL 套矩陣和 `placed()` 比對。
- 履帶裝上後是跑道形（`belt_assembled_left`），不是列印時的圓環，所以另外給參數讓檢視器自己產生（示意：沒有齒）。
- 舵機外殼是示意方塊（`servo_boxes`）。
- 髖 roll 轉軸在車座標的位置：檢視器用它把車對到鴨子上（兩邊都要對得上，否則建置失敗）。

這份資料是**設計 v0**，照 CAD 畫的，不是量實物。實車已經印好裝上（使用者 2026-12-19 自述，沒有重新量測），
2026-12-19 起在木地板短距離跑過（ADR-0027 §1）；那是整車會不會動的驗證，不是這份擺放資料的尺寸驗證。檢視器要把車標成「設計 v0／示意」。

    python -m tracks_cad.viewer_export     # 也會由 python -m tracks_cad 一起產生
"""

from __future__ import annotations

import itertools
import json
from pathlib import Path

import numpy as np
from manifold3d import Manifold

from . import params as P
from .duck import LEGLESS_CUT_BODIES, load_duck
from .parts import Part, build_all, servo_boxes

OUT_NAME = "legless_assembly.json"
# 和 render.py 的顏色相同
COLORS = {
    "drive_sprocket": "#e07b28",
    "idler_sprocket": "#e0a628",
    "idler_spacer": "#e0a628",
    "idler_mid_spacer": "#e0a628",
    "idler_slot_filler": "#c0392b",
    "servo_pod_left": "#2f7fc1",
    "servo_pod_right": "#2f7fc1",
    "servo_cap": "#5fa3dc",
    "chassis": "#3d9a5b",
    "saddle_legless": "#9b59b6",
    "hip_bracket": "#c0392b",
    "track_belt": "#3b3b3b",
    "servo_box": "#20262e",
}
ZH = {
    "drive_sprocket": "驅動鏈輪",
    "idler_sprocket": "導輪",
    "idler_spacer": "導輪間隔管（靠車身）",
    "idler_mid_spacer": "導輪中間管（兩顆軸承之間）",
    "idler_slot_filler": "導輪長槽填塊",
    "servo_pod_left": "左舵機座",
    "servo_pod_right": "右舵機座",
    "servo_cap": "舵機蓋",
    "chassis": "底盤",
    "saddle_legless": "支撐座（拆腿版）",
    "hip_bracket": "骨盆架",
    "track_belt": "履帶",
    "servo_box": "驅動舵機 40／41（外殼示意）",
}
#: 探針：邊長各不相同的四面體，任何旋轉／鏡射後四個頂點都還認得出來
_PROBE = np.array([[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 20.0, 0.0], [0.0, 0.0, 30.0]])


def _probe_manifold(points: np.ndarray) -> Manifold:
    from manifold3d import Mesh  # noqa: PLC0415

    faces = np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]], dtype=np.uint32)
    return Manifold(Mesh(vert_properties=points.astype(np.float32), tri_verts=faces))


def _affine_from(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    """src 的四個點對到 dst（順序未知）：找出讓線性部分是正交矩陣（旋轉或鏡射）的那一種對應。"""
    hs = np.hstack([src, np.ones((4, 1))])
    best = None
    for perm in itertools.permutations(range(4)):
        hd = np.hstack([dst[list(perm)], np.ones((4, 1))])
        m = np.linalg.solve(hs, hd).T  # 4×4，row = 輸出座標
        r = m[:3, :3]
        err = np.abs(r.T @ r - np.eye(3)).max()
        if best is None or err < best[0]:
            best = (err, m)
    if best[0] > 1e-4:
        raise ValueError(f"擺法不是剛體變換（誤差 {best[0]:.2g}）")
    m = best[1]
    m[3] = [0, 0, 0, 1]
    return m


def placement_matrices(part: Part) -> list[np.ndarray]:
    """列印方向（`printable()`，也就是 repo 裡 STL 的座標）→ 車座標，每個位置一個 4×4 矩陣。"""
    # 照 `Part.printable()` 反推：printable = R(solid) + shift，R 是繞 x 轉 print_angle_x()（print_flip 是 180°）。
    # 2026-12-16 以前這裡只算平移、漏了轉動，print_flip 的件（舵機蓋、驅動鏈輪）在控制台 3D 裡上下顛倒、內外對調。
    a = part.print_angle_x()
    ca, sa = np.cos(np.radians(a)), np.sin(np.radians(a))
    rot = np.array([[1.0, 0.0, 0.0], [0.0, ca, -sa], [0.0, sa, ca]])  # manifold3d 的 rotate([a, 0, 0])
    m = part.solid.rotate([a, 0, 0]) if a else part.solid
    x0, y0, z0, x1, y1, z1 = m.bounding_box()
    shift = np.array([-(x0 + x1) / 2, -(y0 + y1) / 2, -z0])
    probe = _probe_manifold((_PROBE - shift) @ rot)  # 探針在 solid 座標裡：solid = R⁻¹(p − shift)，列向量右乘 R
    out = []
    for placed in part.place(probe):
        verts = np.asarray(placed.to_mesh().vert_properties)[:, :3].astype(float)
        if len(verts) != 4:
            raise ValueError(f"{part.key} 的擺法改變了頂點數")
        out.append(_affine_from(_PROBE, verts))
    return out


def export(parts: list[Part] | None = None) -> dict:
    parts = parts or build_all()
    duck = load_duck(legless=True)
    anchors = {}
    for side, (anchor, axis) in zip(("left", "right"), duck.hip_roll_axes):
        anchors[side] = {"anchor_mm": [round(float(v), 4) for v in anchor], "axis": [round(float(v), 6) for v in axis]}
    out_parts = []
    for p in parts:
        if p.kit not in ("common", "legless") or p.key == "track_belt":
            continue
        out_parts.append(
            {
                "key": p.key,
                "zh": ZH[p.key],
                "stl": f"{p.key}.stl",
                "color": COLORS[p.key],
                "matrices": [[round(float(v), 6) for v in m.flatten()] for m in placement_matrices(p)],
            }
        )
    boxes = []
    for b in servo_boxes():
        x0, y0, z0, x1, y1, z1 = b.bounding_box()
        boxes.append([round(v, 3) for v in (x0, x1, y0, y1, z0, z1)])
    return {
        "schema": "nous-duck/tracks-legless-assembly@1",
        "generated_by": "nous_duck/hardware/tracks/cad (python -m tracks_cad.viewer_export)",
        "status": "設計 v0／示意：拆腿版履帶底盤的 CAD（實車已印好裝上，使用者 2026-12-19 自述，沒有重新量測；2026-12-19 起在木地板短距離跑過，docs/adr/ADR-0027 §1）。給舵機控制台的 3D 用，不能當成實物量測",
        "frame": "車座標：x 前、y 左、z 上，mm；z = 0 地板，x = y = 0 鴨子軀幹位置",
        "matrix_layout": "row-major 4×4；把 stl 裡的點（列印方向，mm）換到車座標",
        "cut_bodies": list(LEGLESS_CUT_BODIES),
        "hip_roll": anchors,
        "parts": out_parts,
        "belt": {
            "zh": ZH["track_belt"],
            "color": COLORS["track_belt"],
            "note": "裝上後的跑道形（示意：只有本體，沒有齒）；右邊是左邊對 y = 0 鏡射",
            "x_drive_mm": P.X_DRIVE,
            "x_idler_mm": P.X_IDLER,
            "z_mm": round(P.WHEEL_Z, 4),
            "r_outer_mm": round(P.R_P + P.BELT_T / 2, 4),
            "r_inner_mm": round(P.R_P - P.BELT_T / 2, 4),
            "y0_mm": round(P.BELT_Y0, 4),
            "y1_mm": round(P.BELT_Y1, 4),
        },
        "servo_boxes": {"zh": ZH["servo_box"], "color": COLORS["servo_box"], "boxes_mm": boxes},
    }


def write(out_dir: Path, data: dict) -> Path:
    path = Path(out_dir) / OUT_NAME
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return path


def main() -> None:
    from .build import OUT_DIR  # noqa: PLC0415

    print(write(OUT_DIR, export()))


if __name__ == "__main__":
    main()
