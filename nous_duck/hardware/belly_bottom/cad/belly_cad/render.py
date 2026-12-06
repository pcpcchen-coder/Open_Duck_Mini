"""README 用的預覽圖（matplotlib）。開發工具：CI 不跑。

    python -m belly_cad.render     # 輸出到 ../images/

灰色＝上游原本的料（前段已往前移）；橘色＝新加的補強。
"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from mpl_toolkits.mplot3d.art3d import Poly3DCollection  # noqa: E402

from .parts import build_body, front_x  # noqa: E402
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
    """3D 預覽；views＝(仰角, 方位角)。"""
    from .parts import extend_front

    up = extend_front(load("body_middle_bottom"))
    with widen(mm):
        extra = build_body() - up
    fig = plt.figure(figsize=(7 * len(views), 7))
    for i, (el, az) in enumerate(views):
        ax = fig.add_subplot(1, len(views), i + 1, projection="3d")
        for s, c in ((up, "#9a9a9a"), (extra, "#e07b28")):
            t = _tris(s)
            ax.add_collection3d(Poly3DCollection(t, facecolors=_shade(t, c), edgecolors="none"))
        lo, hi = np.array([-95, -55, -100]), np.array([65, 55, -13])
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
        for e in m.section([1, 0, 0], [front_x() - 1.5 if m is new else 53.5, 0, 0]).discrete:
            ax[2].plot(e[:, 1], e[:, 2], **kw)
    ax[0].set_xlim(20, 70)
    ax[0].set_ylim(-60, 60)
    ax[0].set_title("俯視剖面 z = −40（右邊是胸板那側）")
    ax[1].set_xlim(-60, 60)
    ax[1].set_title(f"正視剖面 x = {rx[1]:.1f}（穿過肋）")
    ax[2].set_xlim(-60, 60)
    ax[2].set_title("正面剖面（封板；四個圓是鎖胸板的孔；虛線是上游 x 53.5）")
    for a in ax:
        a.set_aspect("equal")
        a.grid(alpha=0.3)
    ax[0].plot([], [], color="#e07b28", label="補強後")
    ax[0].plot([], [], color="#555555", ls="--", label="上游原本")
    ax[0].legend(loc="center left")
    fig.tight_layout()
    fig.savefig(path, dpi=90)
    plt.close(fig)


def rear_sections(path: Path, mm: float) -> None:
    """後段（接電池盒那頭）剖面：側視 y = 0（底板轉折）、側視 y = 45（螺柱補強塊與鎖孔）、正視 x = −87（補強塊）、正視 x = −65（肋）。"""
    from . import params as P
    from .geom import to_trimesh

    up = to_trimesh(load("body_middle_bottom"))
    with widen(mm):
        new = to_trimesh(build_body())
    cuts = [("y", 0.0, "側視 y = 0：後段斜底板（左＝接電池盒）"), ("y", 45.0, "側視 y = 45：螺柱補強塊、鎖孔"),
            ("x", -87.0, "正視 x = −87：補強塊（兩顆鎖孔之間）"), ("x", P.REAR_RIB_XS[0], f"正視 x = {P.REAR_RIB_XS[0]:.0f}：側牆加厚＋肋")]
    fig, ax = plt.subplots(1, 4, figsize=(24, 6.5))
    for a, (axis, v, title) in zip(ax, cuts):
        n, o, ij = ([0, 1, 0], [0, v, 0], [0, 2]) if axis == "y" else ([1, 0, 0], [v, 0, 0], [1, 2])
        for m, kw in ((new, dict(color="#e07b28", lw=1.6)), (up, dict(color="#555555", lw=1.0, ls="--"))):
            sec = m.section(n, o)
            if sec is None:
                continue
            for e in sec.discrete:
                a.plot(e[:, ij[0]], e[:, ij[1]], **kw)
        if axis == "y":
            a.set_xlim(-100, -20)
        else:
            a.set_xlim(-60, 60)
        a.set_ylim(-105, -10)
        a.set_title(title)
        a.set_aspect("equal")
        a.grid(alpha=0.3)
    ax[0].plot([], [], color="#e07b28", label="補強後")
    ax[0].plot([], [], color="#555555", ls="--", label="上游原本")
    ax[0].legend(loc="upper right")
    fig.tight_layout()
    fig.savefig(path, dpi=80)
    plt.close(fig)


def hrib_sections(path: Path) -> None:
    """_hrib 版本（試試看）：側視 y = 46 看橫向肋穿過垂直肋、俯視 z = 肋高、前後段各一個正視。"""
    from . import params as P
    from .geom import to_trimesh
    from .variant import use

    up = to_trimesh(load("body_middle_bottom"))
    with use("_hrib"):
        new = to_trimesh(build_body())
    cuts = [([0, 1, 0], [0, 46, 0], [0, 2], (-100, 70), (-100, -10), "側視 y = 46：中間那條水平帶＝橫向肋（左＝電池盒、右＝胸板）"),
            ([0, 0, 1], [0, 0, P.H_RIB_Z], [0, 1], (-100, 70), (-60, 60), f"俯視 z = {P.H_RIB_Z:.1f}（橫向肋的高度）"),
            ([1, 0, 0], [44, 0, 0], [1, 2], (20, 58), (-100, -10), "正視 x = 44（前段，肋與肋之間）"),
            ([1, 0, 0], [-57, 0, 0], [1, 2], (20, 58), (-100, -10), "正視 x = −57（後段，肋與肋之間）")]
    fig, ax = plt.subplots(1, 4, figsize=(24, 6.5))
    for a, (n, o, ij, xl, yl, title) in zip(ax, cuts):
        for m, kw in ((new, dict(color="#e07b28", lw=1.6)), (up, dict(color="#555555", lw=1.0, ls="--"))):
            sec = m.section(n, o)
            if sec is None:
                continue
            for e in sec.discrete:
                a.plot(e[:, ij[0]], e[:, ij[1]], **kw)
        a.set_xlim(*xl)
        a.set_ylim(*yl)
        a.set_title(title)
        a.set_aspect("equal")
        a.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=75)
    plt.close(fig)


def main() -> None:
    plt.rcParams["font.family"] = ["Heiti TC", "Noto Sans CJK TC", "sans-serif"]
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    draw(IMG_DIR / "belly_bottom_strong.png", 0.0)
    sections(IMG_DIR / "belly_bottom_sections.png", 0.0)
    rear_sections(IMG_DIR / "belly_bottom_rear_sections.png", 0.0)
    draw(IMG_DIR / "belly_bottom_rear.png", 0.0, views=((40, 25), (55, -20)))
    hrib_sections(IMG_DIR / "belly_bottom_hrib_sections.png")
    print("\n".join(str(p) for p in sorted(IMG_DIR.glob("*.png"))))


if __name__ == "__main__":
    main()
