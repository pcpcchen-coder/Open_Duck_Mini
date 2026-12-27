"""假髖塊說明圖（matplotlib，開發工具，CI 不跑）：`python -m tracks_cad.hip_block --images`，幾秒。"""

from __future__ import annotations

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import trimesh  # noqa: E402
from mpl_toolkits.mplot3d.art3d import Poly3DCollection  # noqa: E402

from . import hip_block as B  # noqa: E402
from .duck import load_duck  # noqa: E402
from .geom import box, from_trimesh  # noqa: E402
from .parts import build_hip_bracket_left  # noqa: E402
from .render import IMG_DIR, _shade, _tris  # noqa: E402

NOTE = "設計草案，未列印、未實機"
C_BLOCK, C_PIN, C_BRACKET, C_TOP, C_BOTTOM, C_OLD, C_BEARING = "#e07b28", "#2b8a3e", "#c0392b", "#9aa7b4", "#c3ccd4", "#4c6ef5", "#666666"


def _font() -> None:
    plt.rcParams["font.sans-serif"] = ["PingFang TC", "Heiti TC", "PingFang HK", "Arial Unicode MS", "Noto Sans CJK TC"]
    plt.rcParams["axes.unicode_minus"] = False


def _upstream():
    out = {}
    for p in load_duck(legless=True).parts:
        if p.body in ("trunk_assembly", "hip_roll_assembly") and p.vertices[:, 1].max() > 15:
            tm = trimesh.Trimesh(p.vertices, p.faces, process=True)
            tm.merge_vertices(digits_vertex=4)
            out.setdefault((p.body, p.name), []).append(from_trimesh(tm))
    left = box(-70, 40, -1, 60, 100, 260)
    old = [max(v, key=lambda m: m.bounding_box()[4]) for (b, n), v in out.items() if b == "trunk_assembly" and ("wj-" in n or "palonier" in n)]
    old += [m for (b, n), v in out.items() if b == "hip_roll_assembly" and n != "roll_motor_bottom" for m in v]
    return {
        "top": out["trunk_assembly", "trunk_top"][0] ^ left,
        "bottom": out["trunk_assembly", "trunk_bottom"][0] ^ left,
        "bearing": out["trunk_assembly", "roll_bearing"][0],
        "seat": out["hip_roll_assembly", "roll_motor_bottom"][0],
        "old": old,
    }


def _ax(fig, spec, items, lims, view, title):
    ax = fig.add_subplot(spec, projection="3d")
    tris = np.concatenate([t for t, _ in items])
    cols = np.concatenate([_shade(t, c) for t, c in items])
    ax.add_collection3d(Poly3DCollection(tris, facecolors=cols, linewidths=0))
    ax.set_xlim(*lims[0]), ax.set_ylim(*lims[1]), ax.set_zlim(*lims[2])
    ax.set_box_aspect([b - a for a, b in lims], zoom=1.25)
    ax.view_init(*view)
    ax.set_axis_off()
    ax.set_title(title, fontsize=13)
    return ax


def _foot(fig):
    fig.text(0.995, 0.008, NOTE, ha="right", va="bottom", fontsize=11, color="#c0392b", weight="bold")


def draw_parts() -> None:
    """兩個零件：車上的方向與列印方向。"""
    fig = plt.figure(figsize=(15, 6.4))
    b, p = B.block_left(), B.pin_left()
    _ax(fig, 131, [(_tris(b), C_BLOCK), (_tris(p.translate([0, 0, -22])), C_PIN)], [(-66, 16), (-6, 76), (108, 268)], (16, -38), "車上的方向（左邊；定位銷畫低一點）")
    pr = B.printables()
    _ax(fig, 132, [(_tris(pr["hip_block"]), C_BLOCK)], [(-50, 50), (-50, 50), (0, 45)], (35, -60), "假髖塊的列印方向：側面平躺、不用支撐")
    _ax(fig, 133, [(_tris(pr["hip_block_pin"]), C_PIN)], [(-16, 16), (-16, 16), (0, 20)], (22, -60), "定位銷的列印方向：插銷朝下、不用支撐")
    fig.suptitle("假髖塊與定位銷：左右各印一組，同一個檔案", fontsize=16, weight="bold")
    _foot(fig)
    fig.savefig(IMG_DIR / "hip_block_parts.png", dpi=90, bbox_inches="tight")
    plt.close(fig)


def draw_steps() -> None:
    """拆舊、裝新三張（只畫左邊；底殼、上蓋、胸板已經拿掉）。"""
    u = _upstream()
    base = [(_tris(u["top"]), C_TOP), (_tris(u["bottom"]), C_BOTTOM), (_tris(u["bearing"]), C_BEARING)]
    lims = [(-66, 82), (-4, 100), (138, 256)]
    fig = plt.figure(figsize=(18, 7))
    v = (18, 38)
    old = [(_tris(m.translate([62, 0, 0])), C_OLD) for m in u["old"]]
    _ax(fig, 131, [*base, (_tris(u["seat"]), "#e8a33d"), *old], lims, v, "1 舊舵機整串往正前方抽\n黃色的 U 形座留著，之後往上拿")
    b, p, k = B.block_left(), B.pin_left(), build_hip_bracket_left()
    _ax(fig, 132, [*base, (_tris(p), C_PIN), (_tris(b.translate([0, 48, 0])), C_BLOCK)], lims, v, "2 定位銷放進軸承，\n假髖塊從外側往內推")
    _ax(fig, 133, [*base, (_tris(p), C_PIN), (_tris(b), C_BLOCK), (_tris(k), C_BRACKET)], [(-66, 82), (-4, 100), (122, 256)], v, "3 原來的骨盆架鎖回前後兩面")
    fig.suptitle("換假髖塊：上板、下板和頭都不用拆開（左邊；底殼、上蓋、胸板先拿掉，圖上沒畫）", fontsize=16, weight="bold")
    _foot(fig)
    fig.savefig(IMG_DIR / "hip_block_steps.png", dpi=80, bbox_inches="tight")
    plt.close(fig)


def draw_all() -> None:
    _font()
    draw_parts()
    draw_steps()
