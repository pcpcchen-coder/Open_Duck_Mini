"""產生新頭殼的全部 STL 與摘要 JSON。

    cd nous_duck/hardware/head_shell/cad
    python -m head_cad            # 輸出到 ../stl/
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from . import kinematics as K
from . import params as P
from .geom import to_trimesh
from .mass import est_grams, head_mass
from .parts import Part, build_all
from .upstream import load

OUT_DIR = Path(__file__).resolve().parents[2] / "stl"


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
        dens = P.PLA_DENSITY if p.material == "PLA" else P.TPU_DENSITY
        solid, est = est_grams(pm, dens)
        entries.append(
            {
                "file": f"{p.key}.stl",
                "material": p.material,
                "qty": p.qty,
                "print_size_mm": [round(bb[3] - bb[0], 1), round(bb[4] - bb[1], 1), round(bb[5] - bb[2], 1)],
                "solid_volume_cm3": round(pm.volume() / 1000, 1),
                "estimated_g_each": round(est, 0),
                "orientation": p.note,
            }
        )
    up_solid, up_est = est_grams(load("head"), P.PLA_DENSITY)
    summary = {
        "generated_by": "nous_duck/hardware/head_shell/cad (python -m head_cad)",
        "frame": "上游頭殼列印座標（print/head.stl）：x 前、y 左、z 上，mm；STL 已轉成列印方向並放在平台上",
        "status": "設計 v0：元件尺寸大多是估計（params.py 標 [估]），未列印、未實機",
        "parts": entries,
        "upstream_head_stl_g": {"solid": round(up_solid, 0), "estimated": round(up_est, 0)},
        "head_mass": head_mass(parts),
        "harness": K.harness_slack(),
        "estimate_note": "列印件重量：外殼 1.2 mm＋15 % 填充估算，以切片軟體為準；元件重量都沒秤過",
    }
    return BuildResult(parts, summary)


def write_outputs(result: BuildResult, out_dir: Path = OUT_DIR) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for p in result.parts:
        path = out_dir / f"{p.key}.stl"
        to_trimesh(p.printable()).export(path)
        written.append(path)
    path = out_dir / "parts.json"
    path.write_text(json.dumps(result.summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    written.append(path)
    return written


def main() -> None:
    result = build()
    for path in write_outputs(result):
        print(path.relative_to(OUT_DIR.parents[3]))
    hm = result.summary["head_mass"]["new_parts_g"]
    print(f"頭上新零件＋元件估計 {hm['nominal']:.0f} g（{hm['low']:.0f}～{hm['high']:.0f}）；線束餘長 {result.summary['harness']['slack_mm']} mm")


if __name__ == "__main__":
    main()
