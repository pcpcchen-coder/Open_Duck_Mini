"""產生新電池盒的 STL 與摘要。

    cd nous_duck/hardware/battery_box/cad
    python -m box_cad            # 輸出到 ../stl/
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import trimesh

from . import params as P
from .geom import to_trimesh
from .parts import Part, build_all
from .variant import VARIANTS, rear_shift

OUT_DIR = Path(__file__).resolve().parents[2] / "stl"
SHELL_T = 1.2
INFILL = 0.15


def est_grams(m) -> tuple[float, float]:
    vol = m.volume()
    shell = min(vol, m.surface_area() * SHELL_T)
    return vol / 1000 * P.PLA_DENSITY, (shell + max(0.0, vol - shell) * INFILL) / 1000 * P.PLA_DENSITY


@dataclass
class BuildResult:
    parts: list[Part]
    summary: dict
    suffix: str = ""
    shift: float = 0.0
    gap: float = 0.0


def build(suffix: str = "") -> BuildResult:
    shift, gap = VARIANTS[suffix]
    with rear_shift(shift, gap):
        parts = build_all()
    entries = []
    for p in parts:
        pm = p.printable()
        bb = pm.bounding_box()
        solid, est = est_grams(pm)
        entries.append(
            {
                "file": f"{p.key}{suffix}.stl",
                "material": p.material,
                "qty": p.qty,
                "print_size_mm": [round(bb[3] - bb[0], 1), round(bb[4] - bb[1], 1), round(bb[5] - bb[2], 1)],
                "solid_volume_cm3": round(pm.volume() / 1000, 1),
                "estimated_g_each": round(est, 0),
                "orientation": p.note,
            }
        )
    root = Path(__file__).resolve().parents[5]
    up = trimesh.load(root / "print" / "body_back.stl")
    summary = {
        "generated_by": "nous_duck/hardware/battery_box/cad (python -m box_cad)",
        "frame": "上游 print/body_back.stl 列印座標：x 前、y 左、z 上，mm；STL 已轉成列印方向",
        "status": "設計 v0：Pi 位置與電池座尺寸是使用者量的或商品圖；USB-C 與開關開孔是估計；未列印、未實機",
        "parts": entries,
        "upstream_body_back_solid_cm3": round(up.volume / 1000, 1),
        "screws_used": [list(s) for s in P.SCREWS],
        "screws_dropped": [list(s) for s in P.UPSTREAM_SCREWS if s not in P.SCREWS],
        "rear_shift_mm": shift,
        "open_gap_mm_above_buttress": gap,
        "dock_note": "觸點面往後 {:.0f} mm：停進充電座時鴨子比原設計往前 {:.0f} mm".format(shift, shift) if shift else "觸點面在原設計位置",
        "estimate_note": "線材為估算：外殼 1.2 mm＋15 % 填充；以切片軟體為準",
    }
    return BuildResult(parts, summary, suffix, shift, gap)


def write_outputs(result: BuildResult, out_dir: Path = OUT_DIR) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for p in result.parts:
        path = out_dir / f"{p.key}{result.suffix}.stl"
        to_trimesh(p.printable()).export(path)
        written.append(path)
    path = out_dir / f"parts{result.suffix}.json"
    path.write_text(json.dumps(result.summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    written.append(path)
    return written


def main() -> None:
    for suffix in VARIANTS:
        for path in write_outputs(build(suffix)):
            print(path.relative_to(OUT_DIR.parents[3]))


if __name__ == "__main__":
    main()
