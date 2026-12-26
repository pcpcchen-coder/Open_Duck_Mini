"""產生 STL 並印出外形、重量：python -m case_cad"""

from __future__ import annotations

from pathlib import Path

from . import params as P
from .geom import to_trimesh
from .servo import outer, parts

OUT_DIR = Path(__file__).resolve().parents[2] / "stl"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    total = 0.0
    for p in parts():
        m = p.printable()
        b = m.bounding_box()
        total += p.grams()
        path = OUT_DIR / f"{p.key}.stl"
        to_trimesh(m).export(path)
        print(f"{p.name}：列印外形 {b[3]:.1f} × {b[4]:.1f} × {b[5]:.1f} mm，約 {p.grams():.1f} g → {path.name}")
    a, w, z = outer()
    print(f"裝起來 {a:.1f} × {w:.1f} × {z:.1f} mm，合計約 {total:.1f} g（實心 PLA {P.PLA_DENSITY * 1e3:.2f} g/cm³，不含螺絲）")


if __name__ == "__main__":
    main()
