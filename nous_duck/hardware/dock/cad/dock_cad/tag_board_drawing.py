"""標籤立板的尺寸圖（PNG，給人看的）。開發工具：需要 matplotlib 與 macOS 的 Heiti TC，CI 不跑。

    python -m dock_cad.tag_board_drawing        # 輸出到 ../images/tag_board_drawing.png
"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.collections import PolyCollection  # noqa: E402

from . import params as P  # noqa: E402
from . import tag_board as B  # noqa: E402
from .build import build  # noqa: E402
from .geom import to_trimesh  # noqa: E402
from .tag import tag_bits  # noqa: E402

OUT = Path(__file__).resolve().parents[2] / "images" / "tag_board_drawing.png"
BLUE, GREY, RED = "#7aa6c2", "#c9ced3", "#b03030"


def draw(ax, groups, view: np.ndarray, right: np.ndarray) -> None:
    """正投影：由遠到近畫三角形。`groups` 是 [(實體, 顏色)]，`view` 指向看的人。"""
    tris, shade, depth = [], [], []
    for s, color in [(s, c) for solids, c in groups for s in solids]:
        tm = to_trimesh(s).subdivide_to_size(20.0)  # 切小才能照遠近排序
        keep = tm.face_normals @ view > 0.01
        t = tm.triangles[keep]
        tris.append(np.stack([t @ right, t[..., 2]], -1))
        shade.append((0.55 + 0.45 * (tm.face_normals[keep] @ view))[:, None] * np.array(matplotlib.colors.to_rgb(color)))
        depth.append((t @ view).mean(1))
    tris, shade, depth = np.concatenate(tris), np.concatenate(shade), np.concatenate(depth)
    o = np.argsort(depth)
    ax.add_collection(PolyCollection(tris[o], facecolors=np.clip(shade[o], 0, 1), edgecolors="none", antialiased=False))


def dim(ax, a, b, text, off=(0.0, 0.0), rot=0):
    ax.annotate("", a, b, arrowprops=dict(arrowstyle="<->", color=RED, lw=1.1, shrinkA=0, shrinkB=0))
    m = ((a[0] + b[0]) / 2 + off[0], (a[1] + b[1]) / 2 + off[1])
    ax.text(*m, text, color=RED, fontsize=10, ha="center", va="center", rotation=rot, bbox=dict(fc="white", ec="none", pad=1.2))


def main() -> None:
    plt.rcParams["font.family"] = "Heiti TC"
    dock = [p.solid for p in build().parts]
    board = B.assembled()
    fig, (f, s) = plt.subplots(1, 2, figsize=(15, 12.5), gridspec_kw={"width_ratios": [1.35, 1]})

    # 正面：面對充電座看，右邊是 +Y
    both = [(dock, GREY), (board, BLUE)]
    draw(f, both, np.array([1.0, 0, 0]), np.array([0, 1.0, 0]))
    c, h = B.TAG_BLACK / 8, B.TAG_PAPER / 2
    for i, y in B.TAGS.items():
        f.add_patch(plt.Rectangle((y - h, B.TAG_Z - h), 2 * h, 2 * h, fc="white", ec="#999", lw=0.6))
        for r, row in enumerate(tag_bits(i)):
            for k, v in enumerate(row):
                if not v:
                    f.add_patch(plt.Rectangle((y - h + k * c, B.TAG_Z + h - (r + 1) * c), c, c, fc="black", ec="black", lw=0.2))
        f.text(y, B.PANEL_Z[1] + 14, f"標籤 {i}（{'右' if y > 0 else '左'}）", ha="center", fontsize=12)
        f.plot([y], [B.TAG_Z], "+", color=RED, ms=16, mew=2)
    dim(f, (-150, 660), (150, 660), "兩張中心相距 300")
    f.plot([-150, -150], [B.TAG_Z, 650], ":", color=RED, lw=0.8)
    f.plot([150, 150], [B.TAG_Z, 650], ":", color=RED, lw=0.8)
    dim(f, (290, 0), (290, B.TAG_Z), "標籤中心離地 800", rot=90)
    f.plot([150, 300], [B.TAG_Z] * 2, ":", color=RED, lw=0.8)
    dim(f, (340, 0), (340, B.PANEL_Z[1]), "總高 900", rot=90)
    f.plot([248, 350], [B.PANEL_Z[1]] * 2, ":", color=RED, lw=0.8)
    dim(f, (-248, 955), (248, 955), "面板總寬 496")
    dim(f, (-75, B.TAG_Z - 104), (-225, B.TAG_Z - 104), "黑框 150")
    dim(f, (-P.BACK_HALF_W, 215), (P.BACK_HALF_W, 215), "椅背寬 200")
    dim(f, (-290, 0), (-290, P.ARM_TOP_Z), "側翼頂 125", rot=90)
    f.plot([-300, -100], [P.ARM_TOP_Z] * 2, ":", color=RED, lw=0.8)
    f.set_title("正面（面對充電座看）", fontsize=14)

    # 側面：從鴨子的左邊看過去，房間在左
    v, r = np.array([0, 1.0, 0]), np.array([-1.0, 0, 0])
    draw(s, both, v, r)
    s.plot([12, 12], [B.PANEL_Z[0], B.PANEL_Z[1]], color=RED, lw=2)
    s.text(-10, 850, "標籤面\n（和椅背正面同一平面）", color=RED, ha="right", va="center", fontsize=10)
    foot = -min(b.bounding_box()[0] for b in board)
    dim(s, (62, -28), (foot, -28), f"後撐腳往後 {foot + P.BACK_REAR_X:.0f}")
    dim(s, (12, 545), (62, 545), "椅背厚 50", off=(55, 0))
    dim(s, (-P.ARM_FRONT_X, -28), (62, -28), "原本深 198")
    for z, t in ((250, "夾座（125～375）"), (430, "下立柱（325～570）"), (640, "上立柱（520～765）")):
        s.text(75 if z != 250 else 115, z, t, fontsize=10, va="center")
    s.set_title("側面（左邊是房間）", fontsize=14)
    for a in (f, s):
        a.plot([-400, 400], [0, 0], color="#444", lw=1)
        a.set_aspect("equal")
        a.axis("off")
    f.set_xlim(-320, 365)
    s.set_xlim(-190, 260)
    for a in (f, s):
        a.set_ylim(-50, 980)
    fig.suptitle("充電座標籤立板（單位 mm，設計 v0；還沒列印、沒有實機驗證）", fontsize=16)
    fig.tight_layout()
    fig.savefig(OUT, dpi=110)
    print(OUT)


if __name__ == "__main__":
    main()
