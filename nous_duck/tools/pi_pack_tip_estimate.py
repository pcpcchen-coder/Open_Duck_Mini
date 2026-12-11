#!/usr/bin/env python3
"""第二顆電池（Pi 獨立電源）放在不同位置時，拆腿版整車翻倒角的估計。

- 依據：`hardware/tracks/stl/parts.json` 的 `legless.mass_scenarios`（J 線的估計）。
- 做法：用「主估計」的質心與翻倒角反推翻倒邊（前、後、左右履帶中心），
  再把第二顆電池當成一個質點加進去，重算質心與翻倒角。
- 這是估計：電池重量是假設的範圍，放的位置是假設的座標，
  車上那些位置有沒有空間**沒有查**（要用 CAD 看）。

用法：python3 nous_duck/tools/pi_pack_tip_estimate.py
"""

from __future__ import annotations

import json
import math
from pathlib import Path

PARTS = Path(__file__).resolve().parents[1] / "hardware/tracks/stl/parts.json"
G = 9.81

# 第二顆電池整包重量（kg）：兩顆 21700 或 18650、電池座、保護板、充電板、線。假設範圍。
MASSES_KG = (0.15, 0.20, 0.25)

# 放的位置（車的座標，mm；x 往前、z 往上）。都是假設，沒有確認有空間。
PLACEMENTS = {
    "車底盤中間低處": (-48.0, 0.0, 55.0),
    "車尾低處": (-120.0, 0.0, 55.0),
    "車前低處": (40.0, 0.0, 55.0),
    "鴨子背後高處（電池盒旁）": (-110.0, 0.0, 230.0),
}

SCENARIOS = {
    "legs_as_model": "主估計 3.00 kg",
    "legs_scaled": "最輕 2.78 kg",
    "extra_in_head": "最壞（多的重量在頭上）3.00 kg",
}


def tip_edges(base: dict) -> tuple[float, float, float]:
    """由主估計反推翻倒邊：前緣 x、後緣 x、側緣 |y|（履帶中心）。"""
    cx, cy, cz = base["com_mm"]
    xf = cx + cz * math.tan(math.radians(base["tip_front_deg"]))
    xr = cx - cz * math.tan(math.radians(base["tip_rear_deg"]))
    ys = abs(cy) + cz * math.tan(math.radians(base["tip_side_deg_track_center"]))
    return xf, xr, ys


def angles(com: tuple[float, float, float], edges: tuple[float, float, float]):
    x, y, z = com
    xf, xr, ys = edges
    front = math.degrees(math.atan((xf - x) / z))
    rear = math.degrees(math.atan((x - xr) / z))
    side = math.degrees(math.atan((ys - abs(y)) / z))
    decel = G * (xf - x) / z
    return front, rear, side, decel


def add_mass(total_kg, com, m, pos):
    t = total_kg + m
    return t, tuple((total_kg * c + m * p) / t for c, p in zip(com, pos))


def main() -> None:
    legless = json.loads(PARTS.read_text(encoding="utf-8"))["legless"]
    sc = legless["mass_scenarios"]
    edges = tip_edges(sc["legs_as_model"])
    print(f"翻倒邊（由主估計反推）：前 x={edges[0]:.1f}、後 x={edges[1]:.1f}、側 |y|={edges[2]:.1f} mm")
    print()
    print("| 情況 | 第二顆電池 | 放哪裡 | 整車 kg | 質心高 mm | 前／後／左右 ° | 急停往前翻 m/s² |")
    print("|---|---|---|---:|---:|---|---:|")
    for key, label in SCENARIOS.items():
        s = sc[key]
        com = tuple(s["com_mm"])
        f, r, sd, a = angles(com, edges)
        print(f"| {label} | 不加 | — | {s['total_kg']:.2f} | {com[2]:.0f} | {f:.1f}／{r:.1f}／{sd:.1f} | {a:.1f} |")
        for m in MASSES_KG:
            for name, pos in PLACEMENTS.items():
                t, c = add_mass(s["total_kg"], com, m, pos)
                f, r, sd, a = angles(c, edges)
                print(f"| {label} | {m:.2f} kg | {name} | {t:.2f} | {c[2]:.0f} | {f:.1f}／{r:.1f}／{sd:.1f} | {a:.1f} |")


if __name__ == "__main__":
    main()
