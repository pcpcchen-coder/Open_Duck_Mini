"""產生 `firstrun_line.duckmap.json`：首跑量誤差用的**合成直線空地**（fixture，不是任何真實住家的格局）。

用途（ADR-0028 §6 首跑）：在客廳挑一段淨空的直線，地上貼起點記號，鴨子擺在起點、面向要走的方向，
用 `--pose 0,0,0` 起跑、走到 `line_3m` 等點。地圖上沒有任何障礙，所以量到的偏差只有里程誤差，不混進地圖誤差。
**這張地圖不知道現場有什麼**：路線上的淨空由人在現場確認，旁邊要有人看著。

座標：起點 (0, 0)，前進方向是 +x。地點 `line_1m`…`line_4m` 在 x = 1～4 m、y = 0，朝向 0（到了不用轉）。
空地範圍 x −0.6～4.8 m、y −1.0～1.0 m（規劃半徑 0.22 m，邊界不會讓路線偏離直線）。

    python maps/make_firstrun_line.py           # 重新產生
    python maps/make_firstrun_line.py --check   # 檢查檔案和產生器一致
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from duck_nav.mapfile import parse_map, rasterize  # noqa: E402

OUT = Path(__file__).with_name("firstrun_line.duckmap.json")
RES = 0.05
BOUNDS = [-0.6, -1.0, 4.8, 1.0]
POINTS_M = (1.0, 2.0, 3.0, 3.5, 4.0)


def _pid(d: float) -> str:
    return "line_" + (f"{d:g}".replace(".", "_")) + "m"


def build() -> dict:
    places = [{"id": "line_start", "room": "floor", "pose": [0.0, 0.0, 0.0]}]
    places += [{"id": _pid(d), "room": "floor", "pose": [d, 0.0, 0.0]} for d in POINTS_M]
    rows = rasterize(BOUNDS, RES, [])
    return {
        "format": "duck-map",
        "format_version": 1,
        "map_version": "firstrun-line-1",
        "synthetic": True,
        "description": "合成的直線空地（fixture）：首跑量里程誤差用，沒有任何障礙；不是任何真實住家的格局。現場淨空由人確認。",
        "no_stairs": True,
        "bounds": BOUNDS,
        "rooms": [{"id": "floor", "rect": BOUNDS}],
        "doors": [],
        "places": places,
        "zones": [],
        "tags": [],
        "grid": {"resolution_m": RES, "origin": BOUNDS[:2], "width": len(rows[0]), "height": len(rows),
                 "encoding": "rows-bottom-up", "rows": rows},
    }


def dumps(doc: dict) -> str:
    g = dict(doc["grid"])
    rows = g.pop("rows")
    head = {k: v for k, v in doc.items() if k != "grid"}
    text = json.dumps(head, ensure_ascii=False, indent=1)[:-2]
    text += ',\n "grid": ' + json.dumps(g, ensure_ascii=False)[:-1] + ', "rows": [\n'
    text += ",\n".join(f'  "{r}"' for r in rows) + "\n ]}\n}\n"
    return text


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--check", action="store_true")
    a = p.parse_args()
    text = dumps(build())
    parse_map(json.loads(text))
    if a.check:
        if not OUT.exists() or OUT.read_text(encoding="utf-8") != text:
            print(f"{OUT.name} 跟產生器不一致，請重新產生", file=sys.stderr)
            return 1
        print("一致")
        return 0
    OUT.write_text(text, encoding="utf-8")
    print(f"寫入 {OUT}（{len(text) / 1024:.1f} KB）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
