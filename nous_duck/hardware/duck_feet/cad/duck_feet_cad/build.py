"""產生鴨掌的 STL、零件表與給模擬用的凸包。

    cd nous_duck/hardware/duck_feet/cad
    python -m duck_feet_cad            # 寫 ../stl/ 與 ../images/
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from . import feet as F

OUT = Path(__file__).resolve().parents[2]
STL_DIR = OUT / "stl"
IMG_DIR = OUT / "images"
SIDES = ("left", "right")
#: 填充係數：外殼 3 圈＋40 % 填充時，這種 2～4 mm 薄件幾乎是實心，用 0.9 估。
FILL = 0.9

SUPPORTS = {
    "petg": "只有腳尖罩裡面的頂要支撐（照腳尖頂面的形狀，約 7 cm²、離床 10～16 mm）：開「只在列印床上」的樹狀支撐，"
    "印完從後面的開口拿掉；螺絲孔與凸台是小圓孔，不用支撐",
    "tpu": "不用支撐：腳尖罩內頂做成 50° 斜屋頂；螺絲孔與凸台是小圓孔，側板後下角的小圓角貼近床面",
}


def stl_name(side: str, v: F.Variant = F.PETG) -> str:
    return f"duck_web_{side}.stl" if v is F.PETG else f"duck_web_{v.name}_{side}.stl"


def part_info(side: str, v: F.Variant = F.PETG) -> dict:
    m = F.build_web(side, v)
    printed = F.print_orientation(m)
    lo, hi = np.asarray(printed.bounding_box()[:3]), np.asarray(printed.bounding_box()[3:])
    vol = m.volume() / 1000.0
    return {
        "file": stl_name(side, v),
        "variant": v.name,
        "side": side,
        "qty": 1,
        "material": v.material,
        "print_size_mm": np.round(hi - lo, 1).tolist(),
        "volume_cm3": round(vol, 2),
        "estimated_g": round(vol * v.density_g_cm3 * FILL, 1),
        "orientation": "蹼的底面朝下貼床（蹼、側板下緣、腳尖罩下緣都在床上）",
        "supports": SUPPORTS[v.name],
    }


def _screws(v: F.Variant) -> dict:
    lo, hi = F.screw_length_range(v)
    return {
        "length_mm_range": [round(lo, 1), round(hi, 1)],
        "recommended_length_mm": v.recommended_screw_mm,
        "washer": f"螺絲頭下墊平墊圈（外徑 8 mm 以內、厚約 {v.washer_t} mm）" if v.washer_t else "不用",
        "strap_mm": v.strap_wall,
    }


def build(write: bool = True) -> dict:
    info = [part_info(s, v) for v in F.VARIANTS.values() for s in SIDES]
    summary = {
        "status": "設計 v0：幾何測試通過，未列印、未實機",
        "frame": "上游 foot_assembly 的 body 座標（mm）；STL 已轉成列印方向",
        "web_lift_mm": F.WEB_LIFT,
        "screws": {
            "where": "上游 foot_side 的兩個橫向螺絲（x 45.8 與 −27.2），拿掉原本的，換長的鎖回去",
            "diameter": "和原本的一樣（上游導孔 Ø2、穿孔 Ø3.5、沉頭 Ø6.5）",
            "qty_per_foot": 2,
            "by_variant": {name: _screws(v) for name, v in F.VARIANTS.items()},
        },
        "parts": info,
    }
    if write:
        STL_DIR.mkdir(parents=True, exist_ok=True)
        for v in F.VARIANTS.values():
            for s in SIDES:
                F.to_trimesh(F.print_orientation(F.build_web(s, v))).export(STL_DIR / stl_name(s, v))
        (STL_DIR / "parts.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        (STL_DIR / "sim_meshes.json").write_text(json.dumps(sim_meshes(info)) + "\n", encoding="utf-8")
    return summary


def sim_meshes(info: list[dict] | None = None) -> dict:
    """給 sim/walk_sim/foot_compare.py 用：腳 body 座標（m）的碰撞凸包、顯示用網格、質量性質。"""
    info = info or [part_info(s, v) for v in F.VARIANTS.values() for s in SIDES]
    out = {
        "note": "腳 body 座標（m）。hulls：碰撞用凸包（蹼、腳尖罩、側板各一塊）；visual：零件網格；"
        "mass_kg 是估計（PETG 1.27、TPU 1.21 g/cm³，× 0.9）；com／inertia 照均勻密度算。模擬裡兩種都當剛體",
        "variants": {},
    }
    for name, v in F.VARIANTS.items():
        sides = {}
        for s in SIDES:
            t = F.to_trimesh(F.build_web(s, v))
            mass_kg = next(i["estimated_g"] for i in info if i["side"] == s and i["variant"] == name) / 1000.0
            tm = t.copy()
            tm.apply_scale(0.001)
            tm.density = mass_kg / tm.volume
            sides[s] = {
                "mass_kg": mass_kg,
                "com_m": np.round(tm.center_mass, 6).tolist(),
                "inertia_com_kgm2": np.round(tm.moment_inertia, 12).tolist(),
                "hulls": [np.round(h, 6).tolist() for h in F.collision_hulls(s, v)],
                "visual": {"vertices": np.round(tm.vertices, 6).tolist(), "faces": tm.faces.tolist()},
            }
        out["variants"][name] = {"sides": sides}
    return out


def render(path: Path | None = None, v: F.Variant = F.PETG) -> Path:
    """預覽圖：左腳裝上鴨掌，三個角度（matplotlib；開發用）。"""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection

    g = F.foot_geom()
    part = F.to_trimesh(F.build_web("left", v))
    fig = plt.figure(figsize=(15, 5.2))
    colors = {"foot_top": "#f2b705", "foot_side": "#f2b705", "foot_bottom_pla": "#555555", "foot_bottom_tpu": "#333333"}
    for i, (el, az) in enumerate([(20, -60), (25, -130), (55, -90)]):
        ax = fig.add_subplot(1, 3, i + 1, projection="3d")
        for n, t in g.meshes.items():
            ax.add_collection3d(Poly3DCollection(t.vertices[t.faces][:, :, [0, 2, 1]], facecolor=colors[n], edgecolor="none", alpha=0.5))
        ax.add_collection3d(Poly3DCollection(part.vertices[part.faces][:, :, [0, 2, 1]], facecolor="#e8731c", edgecolor="none", alpha=0.95))
        ax.set_xlim(-40, 105)
        ax.set_ylim(-30, 60)
        ax.set_zlim(-40, 20)
        ax.view_init(el, az)
        ax.set_box_aspect((145, 90, 60))
        ax.set_axis_off()
    fig.suptitle(f"left foot + duck web, {v.name.upper()} (orange)", fontsize=11)
    fig.tight_layout()
    path = path or IMG_DIR / ("duck_web_left_on_foot.png" if v is F.PETG else f"duck_web_{v.name}_left_on_foot.png")
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=80)
    plt.close(fig)
    return path


def main() -> None:
    s = build()
    print(json.dumps(s, ensure_ascii=False, indent=1))
    for v in F.VARIANTS.values():
        print(f"寫入 {render(v=v)}")
