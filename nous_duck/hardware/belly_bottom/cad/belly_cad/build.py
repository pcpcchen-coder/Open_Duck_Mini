"""產生補強後肚子底殼的 STL 與摘要。

    cd nous_duck/hardware/belly_bottom/cad
    python -m belly_cad            # 輸出到 ../stl/
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import trimesh

from . import params as P
from .geom import to_trimesh
from .parts import Part, build_all
from .upstream import load
from .variant import VARIANTS, use

OUT_DIR = Path(__file__).resolve().parents[2] / "stl"
SHELL_T = 1.2
INFILL = 0.15


def est_grams(m) -> float:
    vol = m.volume()
    shell = min(vol, m.surface_area() * SHELL_T)
    return (shell + max(0.0, vol - shell) * INFILL) / 1000 * P.PLA_DENSITY


@dataclass
class BuildResult:
    parts: list[Part]
    summary: dict
    suffix: str = ""
    widen: float = 0.0


def build(suffix: str = "") -> BuildResult:
    mm = VARIANTS[suffix]["widen"]
    with use(suffix):
        parts = build_all()
    up = load("body_middle_bottom")
    entries = []
    for p in parts:
        pm = p.printable()
        bb = pm.bounding_box()
        entries.append(
            {
                "file": f"{p.key}{suffix}.stl",
                "material": p.material,
                "qty": p.qty,
                "print_size_mm": [round(bb[3] - bb[0], 1), round(bb[4] - bb[1], 1), round(bb[5] - bb[2], 1)],
                "solid_volume_cm3": round(pm.volume() / 1000, 1),
                "estimated_g_each": round(est_grams(pm), 0),
                "orientation": p.note,
            }
        )
    summary = {
        "generated_by": "nous_duck/hardware/belly_bottom/cad (python -m belly_cad)",
        "frame": "上游 print/body_middle_bottom.stl 座標：x 前、y 左、z 上，mm；STL 和上游同座標同方向",
        "status": "設計 v0：上游原樣（前段往前延伸）＋前方側板加厚加肋＋正面封板＋後段（接電池盒）螺柱補強塊、斜底板加厚、側牆加厚加肋；未列印、未實機",
        "rear_floor_thickness_mm": [3.1, P.REAR_FLOOR_T],
        "rear_screw_depth_mm": [7.0, P.REAR_BLOCK_X1 - P.REAR_X0],
        "parts": entries,
        "variant": "現行版" if not suffix else "試試看：兩個螺絲孔中間的高度（z {:.2f}）前後側板各加一條橫向肋，穿過所有垂直肋".format(P.H_RIB_Z),
        "upstream_solid_cm3": round(up.volume() / 1000, 1),
        "upstream_estimated_g": round(est_grams(up), 0),
        "plate_thickness_mm": [P.PLATE_T, P.NEW_T],
        "plate_width_mm": [P.PLATE_X1 - P.PLATE_X0, P.PLATE_X1 - P.PLATE_X0 + mm + P.FRONT_EXTEND_MM],
        "front_extend_mm": P.FRONT_EXTEND_MM,
        "chest_note": "胸板 body_front 不用改，往前移 {:.0f} mm 鎖在新的正面（x = {:.0f}）；body_middle_top 尚未對應加長".format(P.FRONT_EXTEND_MM, P.PLATE_X1 + P.FRONT_EXTEND_MM),
        "estimate_note": "線材為估算：外殼 1.2 mm＋15 % 填充；以切片軟體為準",
    }
    return BuildResult(parts, summary, suffix, mm)


def write_outputs(result: BuildResult, out_dir: Path = OUT_DIR) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for p in result.parts:
        path = out_dir / f"{p.key}{result.suffix}.stl"
        to_trimesh(p.printable()).export(path)
        written.append(path)
    js = out_dir / f"parts{result.suffix}.json"
    js.write_text(json.dumps(result.summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    written.append(js)
    return written


def main() -> None:
    for s in VARIANTS:
        for p in write_outputs(build(s)):
            print(p)


if __name__ == "__main__":
    main()
