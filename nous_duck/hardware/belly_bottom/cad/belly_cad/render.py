"""README 用的預覽圖（matplotlib）。開發工具：CI 不跑。

    python -m belly_cad.render     # 輸出到 ../images/

灰色＝上游原本的料；橘色＝新加的補強。
"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from mpl_toolkits.mplot3d.art3d import Poly3DCollection  # noqa: E402

from .parts import build_body  # noqa: E402
from .upstream import load  # noqa: E402
from .variant import widen  # noqa: E402

IMG_DIR = Path(__file__).resolve().parents[2] / "images"


def _tris(m):
    mesh = m.to_mesh()
    return np.asarray(mesh.vert_properties)[:, :3][np.asarray(mesh.tri_verts)]


def _shade(t, base):
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-12
    light = np.array([0.6, 0.5, 0.6])
    k = 0.35 + 0.65 * np.abs(n @ (light / np.linalg.norm(light)))
    return np.clip(np.array(matplotlib.colors.to_rgb(base))[None, :] * k[:, None], 0, 1)


def draw(path: Path, mm: float, views=((25, -120), (25, 120))) -> None:
    up = load("body_middle_bottom")
    with widen(mm):
        extra = build_body() - up
    fig = plt.figure(figsize=(7 * len(views), 7))
    for i, (el, az) in enumerate(views):
        ax = fig.add_subplot(1, len(views), i + 1, projection="3d")
        for s, c in ((up, "#9a9a9a"), (extra, "#e07b28")):
            t = _tris(s)
            ax.add_collection3d(Poly3DCollection(t, facecolors=_shade(t, c), edgecolors="none"))
        lo, hi = np.array([-95, -55, -100]), np.array([55, 55, -13])
        c, r = (lo + hi) / 2, (hi - lo).max() / 2
        ax.set_xlim(c[0] - r, c[0] + r)
        ax.set_ylim(c[1] - r, c[1] + r)
        ax.set_zlim(c[2] - r, c[2] + r)
        ax.set_box_aspect((1, 1, 1))
        ax.view_init(elev=el, azim=az)
        ax.set_axis_off()
    fig.tight_layout()
    fig.savefig(path, dpi=90)
    plt.close(fig)


def sections(path: Path, mm: float) -> None:
    """剖面圖：俯視（z = −40）、正視（x = 45、肋所在處）、正面封板（x = 53.5）；灰線＝上游，橘色填色＝補強後。"""
    import trimesh

    from .geom import to_trimesh
    from .parts import rib_xs

    up = to_trimesh(load("body_middle_bottom"))
    with widen(mm):
        new = to_trimesh(build_body())
        rx = rib_xs()
    fig, ax = plt.subplots(1, 3, figsize=(19, 6.5))
    for m, kw in ((new, dict(color="#e07b28", lw=1.6)), (up, dict(color="#555555", lw=1.0, ls="--"))):
        for e in m.section([0, 0, 1], [0, 0, -40.0]).discrete:
            ax[0].plot(e[:, 0], e[:, 1], **kw)
        for e in m.section([1, 0, 0], [rx[1], 0, 0]).discrete:
            ax[1].plot(e[:, 1], e[:, 2], **kw)
        for e in m.section([1, 0, 0], [53.5, 0, 0]).discrete:
            ax[2].plot(e[:, 1], e[:, 2], **kw)
    ax[0].set_xlim(20, 60)
    ax[0].set_ylim(-60, 60)
    ax[0].set_title("俯視剖面 z = −40（右邊是胸板那側）")
    ax[1].set_xlim(-60, 60)
    ax[1].set_title(f"正視剖面 x = {rx[1]:.1f}（穿過肋）")
    ax[2].set_xlim(-60, 60)
    ax[2].set_title("正面剖面 x = 53.5（封板；四個圓是鎖胸板的孔）")
    for a in ax:
        a.set_aspect("equal")
        a.grid(alpha=0.3)
    ax[0].plot([], [], color="#e07b28", label="補強後")
    ax[0].plot([], [], color="#555555", ls="--", label="上游原本")
    ax[0].legend(loc="center left")
    fig.tight_layout()
    fig.savefig(path, dpi=90)
    plt.close(fig)


def main() -> None:
    plt.rcParams["font.family"] = ["Heiti TC", "Noto Sans CJK TC", "sans-serif"]
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    draw(IMG_DIR / "belly_bottom_strong.png", 0.0)
    draw(IMG_DIR / "belly_bottom_strong_wide3.png", 3.0)
    sections(IMG_DIR / "belly_bottom_sections.png", 0.0)
    sections(IMG_DIR / "belly_bottom_sections_wide3.png", 3.0)
    print("\n".join(str(p) for p in sorted(IMG_DIR.glob("*.png"))))


if __name__ == "__main__":
    main()
