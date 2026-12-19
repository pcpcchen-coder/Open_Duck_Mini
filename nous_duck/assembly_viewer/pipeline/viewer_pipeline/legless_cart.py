"""舵機控制台「拆腿履帶版」的 3D 資料：履帶底盤擺到檢視器座標，加上要拿掉的鴨子 body。

輸入（唯讀）：
- `nous_duck/hardware/tracks/stl/legless_assembly.json`（`python -m tracks_cad` 產生）：每個零件的列印方向 STL、
  擺到車上的 4×4 矩陣、跑道形履帶的參數、舵機外殼示意方塊、髖 roll 轉軸在車座標的位置、要拿掉的 body。
- 同目錄的 `*.stl`（列印方向，mm）。
- `scene.json`（`python -m viewer_pipeline` 產生）：髖 roll 關節在檢視器座標的位置與轉軸。

車座標（x 前、y 左、z 上）和 MuJoCo 世界座標的軸一樣（鴨子軀幹在 robot.xml 裡沒有旋轉，`tracks_cad/duck.py` 有檢查），
所以旋轉就是 `MUJOCO_TO_VIEWER`；平移用左邊髖 roll 轉軸對齊，再檢查右邊的轉軸位置與兩邊的方向都對得上
（拆腿版的髖 yaw／roll 都在 0 位，跟檢視器的零位一樣）。對不上就失敗，不輸出。

輸出（不進版控）：`dist/build/legless_cart.json`（schema `nous-duck/console-legless-cart@1`）＋`legless_cart.bin`
（網格格式同 `meshes.bin`）。只有舵機控制台的拆腿履帶版用；組裝檢視器本身不讀這兩個檔案。

這是**設計 v0／示意**：照 CAD 畫的，不是量實物；實車已經印好裝上（使用者 2026-12-19 自述），沒有實機測試。前端要標示清楚。

    cd nous_duck/assembly_viewer/pipeline
    python -m viewer_pipeline.legless_cart            # 先跑過 python -m viewer_pipeline
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np

from .geometry import MUJOCO_TO_VIEWER, read_binary_stl
from .meshes import MeshPack, encode_mesh

SCHEMA = "nous-duck/console-legless-cart@1"
ASSEMBLY = Path("nous_duck/hardware/tracks/stl/legless_assembly.json")
ANCHOR_TOL_MM = 0.1
AXIS_TOL = 1e-6
BELT_SEGMENTS = 48  # 每個半圓


def _apply(tris: np.ndarray, rot: np.ndarray, trans: np.ndarray) -> np.ndarray:
    """(T,3,3) 套上 rot·p + trans；行列式為負（鏡射）時把三角形頂點順序反過來，法向量才會朝外。"""
    out = tris.reshape(-1, 3) @ rot.T + trans
    out = out.reshape(-1, 3, 3)
    if np.linalg.det(rot) < 0:
        out = out[:, [0, 2, 1], :]
    return out


def _box(x0, x1, y0, y1, z0, z1) -> np.ndarray:
    c = np.array([[x, y, z] for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)])
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    tris = []
    for a, b, cc, d in quads:
        tris += [[c[a], c[b], c[cc]], [c[a], c[cc], c[d]]]
    return np.array(tris, dtype=float)


def _stadium(x_a: float, x_b: float, z: float, r: float, n: int) -> np.ndarray:
    """xz 平面上的跑道形（兩個半圓＋直線），逆時針取樣。x_a < x_b。"""
    pts = []
    for i in range(n + 1):  # 前輪（x_b）右半圓：-90° → 90°
        a = -math.pi / 2 + math.pi * i / n
        pts.append((x_b + r * math.cos(a), z + r * math.sin(a)))
    for i in range(n + 1):  # 後輪（x_a）左半圓：90° → 270°
        a = math.pi / 2 + math.pi * i / n
        pts.append((x_a + r * math.cos(a), z + r * math.sin(a)))
    return np.array(pts)


def belt_triangles(belt: dict, n: int = BELT_SEGMENTS) -> np.ndarray:
    """跑道形履帶（左邊，車座標）：外表面、內表面、兩個側面。示意，沒有齒。"""
    xa, xb = sorted((belt["x_drive_mm"], belt["x_idler_mm"]))
    outer = _stadium(xa, xb, belt["z_mm"], belt["r_outer_mm"], n)
    inner = _stadium(xa, xb, belt["z_mm"], belt["r_inner_mm"], n)
    y0, y1 = belt["y0_mm"], belt["y1_mm"]
    tris = []
    m = len(outer)
    for i in range(m):
        j = (i + 1) % m
        o0, o1, i0, i1 = outer[i], outer[j], inner[i], inner[j]
        P = lambda xz, y: [xz[0], y, xz[1]]  # noqa: E731
        tris += [[P(o0, y0), P(o1, y0), P(o1, y1)], [P(o0, y0), P(o1, y1), P(o0, y1)]]  # 外表面
        tris += [[P(i0, y0), P(i1, y1), P(i1, y0)], [P(i0, y0), P(i0, y1), P(i1, y1)]]  # 內表面
        tris += [[P(o0, y0), P(i1, y0), P(o1, y0)], [P(o0, y0), P(i0, y0), P(i1, y0)]]  # 側面 y0
        tris += [[P(o0, y1), P(o1, y1), P(i1, y1)], [P(o0, y1), P(i1, y1), P(i0, y1)]]  # 側面 y1
    return np.array(tris, dtype=float)


def cart_to_viewer(assembly: dict, scene: dict) -> tuple[np.ndarray, np.ndarray, dict]:
    """回傳 (旋轉, 平移 mm, 檢查結果)：車座標 → 檢視器座標。"""
    joints = {j["name"]: j for j in scene["joints"]}
    rot = MUJOCO_TO_VIEWER
    check = {}
    trans = None
    for side in ("left", "right"):
        hr = assembly["hip_roll"][side]
        j = joints[f"{side}_hip_roll"]
        want = np.array(j["position_mm"], dtype=float)
        if trans is None:
            trans = want - rot @ np.array(hr["anchor_mm"], dtype=float)
        got = rot @ np.array(hr["anchor_mm"], dtype=float) + trans
        err = float(np.linalg.norm(got - want))
        dot = float(abs(np.dot(rot @ np.array(hr["axis"], dtype=float), np.array(j["axis"], dtype=float))))
        if err > ANCHOR_TOL_MM:
            raise ValueError(f"{side} 髖 roll 轉軸位置對不上（差 {err:.3f} mm）：上游模型或 tracks_cad 改了？")
        if abs(dot - 1.0) > AXIS_TOL:
            raise ValueError(f"{side} 髖 roll 轉軸方向對不上（|cos| = {dot:.8f}）")
        check[side] = {"anchor_err_mm": round(err, 5), "axis_abs_cos": round(dot, 9)}
    return rot, trans, check


def _subtree(scene: dict, roots: list[str]) -> list[str]:
    parent = {b["name"]: b["parent"] for b in scene["bodies"]}
    missing = [r for r in roots if r not in parent]
    if missing:
        raise ValueError(f"scene.json 沒有這些 body：{missing}")
    out = []
    for name in parent:
        p = name
        while p is not None and p not in roots:
            p = parent[p]
        if p is not None:
            out.append(name)
    return out


def build(repo_root: Path, scene: dict) -> tuple[dict, bytes]:
    asm_path = Path(repo_root) / ASSEMBLY
    assembly = json.loads(asm_path.read_text(encoding="utf-8"))
    if assembly.get("schema") != "nous-duck/tracks-legless-assembly@1":
        raise ValueError(f"{asm_path} 的 schema 不對")
    rot, trans, check = cart_to_viewer(assembly, scene)
    stl_dir = asm_path.parent
    pack = MeshPack()
    parts = []

    def add(key: str, zh: str, color: str, kind: str, tris_cart: np.ndarray) -> None:
        tris = _apply(tris_cart, rot, trans)
        pack.add(key, encode_mesh(tris))
        parts.append({"id": key, "zh": zh, "color": color, "kind": kind, "mesh": key})

    for entry in assembly["parts"]:
        tris = read_binary_stl(stl_dir / entry["stl"]).astype(float)
        for n, flat in enumerate(entry["matrices"]):
            m = np.array(flat, dtype=float).reshape(4, 4)
            suffix = f"#{n + 1}" if len(entry["matrices"]) > 1 else ""
            add(f"{entry['key']}{suffix}", entry["zh"], entry["color"], "cart", _apply(tris, m[:3, :3], m[:3, 3]))

    belt = assembly["belt"]
    left = belt_triangles(belt)
    add("track_belt#1", belt["zh"], belt["color"], "belt", left)
    add("track_belt#2", belt["zh"], belt["color"], "belt", _apply(left, np.diag([1.0, -1.0, 1.0]), np.zeros(3)))
    sb = assembly["servo_boxes"]
    for n, b in enumerate(sb["boxes_mm"]):
        add(f"servo_box#{n + 1}", sb["zh"], sb["color"], "servo_box", _box(*b))

    floor = min(r["bbox_min_mm"][1] for r in pack.records.values())  # 履帶底面（檢視器 Y）
    data = {
        "schema": SCHEMA,
        "status": assembly["status"],
        "source": str(ASSEMBLY),
        "frame": "檢視器座標（+X 左、+Y 上、+Z 前，mm），和 scene.json 相同；車已經擺在鴨子零位底下",
        "cut_bodies": _subtree(scene, assembly["cut_bodies"]),
        "transform": {"rotation": rot.tolist(), "translation_mm": [round(float(v), 4) for v in trans]},
        "check": check,
        "meshes": pack.records,
        "parts": parts,
        "floor_y_mm": round(float(floor), 3),
        "summary": {
            "parts": len(parts),
            "triangles": sum(r["triangle_count"] for r in pack.records.values()),
            "bin_bytes": len(pack.tobytes()),
        },
    }
    return data, pack.tobytes()


def main() -> None:
    from .scene import default_repo_root  # noqa: PLC0415

    here = Path(__file__).resolve().parents[2] / "dist" / "build"
    parser = argparse.ArgumentParser(prog="viewer_pipeline.legless_cart", description="舵機控制台拆腿履帶版的 3D 資料")
    parser.add_argument("--repo-root", type=Path, default=default_repo_root())
    parser.add_argument("--build-dir", type=Path, default=here, help="scene.json 所在、也是輸出的目錄")
    args = parser.parse_args()
    scene_path = args.build_dir / "scene.json"
    if not scene_path.exists():
        raise SystemExit(f"缺少 {scene_path}：先執行 python -m viewer_pipeline")
    scene = json.loads(scene_path.read_text(encoding="utf-8"))
    data, blob = build(args.repo_root, scene)
    (args.build_dir / "legless_cart.bin").write_bytes(blob)
    (args.build_dir / "legless_cart.json").write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    s = data["summary"]
    print(f"legless_cart.json／.bin  {args.build_dir}（{s['parts']} 件、{s['triangles']:,} 個三角形、{s['bin_bytes']:,} bytes）")
    print(f"拿掉的 body：{len(data['cut_bodies'])} 個；髖 roll 對齊：{data['check']}")


if __name__ == "__main__":
    main()
