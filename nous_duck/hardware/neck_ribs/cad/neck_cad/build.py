"""產生加肋頸部連接件的 STL 與摘要。

    cd nous_duck/hardware/neck_ribs/cad
    python -m neck_cad            # 輸出到 ../stl/
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from . import params as P
from .geom import to_trimesh
from .parts import Part, build_all

OUT_DIR = Path(__file__).resolve().parents[2] / "stl"
SHELL_T = 1.2
INFILL = 0.15
SUFFIX = "_ribbed"


def est_grams(m) -> float:
    vol = m.volume()
    shell = min(vol, m.surface_area() * SHELL_T)
    return (shell + max(0.0, vol - shell) * INFILL) / 1000 * P.PLA_DENSITY


@dataclass
class BuildResult:
    parts: list[Part]
    summary: dict


def build() -> BuildResult:
    parts = build_all()
    entries = []
    for p in parts:
        pm = p.printable()
        bb = pm.bounding_box()
        entries.append(
            {
                "file": f"{p.key}{SUFFIX}.stl",
                "replaces": f"print/{p.key}.stl",
                "material": "PLA",
                "qty": 1,
                "size_mm": [round(bb[3] - bb[0], 1), round(bb[4] - bb[1], 1), round(bb[5] - bb[2], 1)],
                "solid_volume_cm3": round(pm.volume() / 1000, 2),
                "upstream_solid_cm3": round(p.upstream.volume() / 1000, 2),
                "estimated_g_each": round(est_grams(pm), 1),
                "upstream_estimated_g": round(est_grams(p.upstream), 1),
                "note": p.note,
            }
        )
    summary = {
        "generated_by": "nous_duck/hardware/neck_ribs/cad (python -m neck_cad)",
        "frame": "上游 print/*.stl 原座標（組裝姿勢，所有關節 0°）：x 前、y 左、z 上，mm；切片軟體裡自己轉成要的列印方向",
        "status": "設計 v0：上游原件不動，只在外側加肋／三角補強；未列印、未實機",
        "rib_mm": {"height": P.RIB_H, "width": P.RIB_W, "hyr_gusset_t": P.HYR_GUSSET_T},
        "parts": entries,
        "estimate_note": "線材為估算：外殼 1.2 mm＋15 % 填充；以切片軟體為準",
    }
    return BuildResult(parts, summary)


def write_outputs(result: BuildResult, out_dir: Path = OUT_DIR) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for p in result.parts:
        path = out_dir / f"{p.key}{SUFFIX}.stl"
        to_trimesh(p.printable()).export(path)
        written.append(path)
    js = out_dir / "parts.json"
    js.write_text(json.dumps(result.summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    written.append(js)
    return written


def main() -> None:
    for p in write_outputs(build()):
        print(p)


if __name__ == "__main__":
    main()
