"""README 用的預覽圖（matplotlib）。開發工具：CI 不跑。

    python -m neck_cad.render     # 輸出到 ../images/

灰色＝上游原件；橘色＝新加的肋條／補強。
"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from mpl_toolkits.mplot3d.art3d import Poly3DCollection  # noqa: E402

from .parts import build_all  # noqa: E402

IMG_DIR = Path(__file__).resolve().parents[2] / "images"
#: 每件的視角（仰角、方位角）：看得到加肋的那一面
VIEWS = {
    "neck_left_sheet": (15, 110),
    "neck_right_sheet": (15, -110),
    "head_pitch_to_yaw": (25, -150),
    "head_yaw_to_roll": (30, -40),
}


def _tris(m):
    mesh = m.to_mesh()
    return np.asarray(mesh.vert_properties)[:, :3][np.asarray(mesh.tri_verts)]


def _shade(t, base):
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-12
    light = np.array([0.6, 0.5, 0.6])
    k = 0.35 + 0.65 * np.abs(n @ (light / np.linalg.norm(light)))
    return np.clip(np.array(matplotlib.colors.to_rgb(base))[None, :] * k[:, None], 0, 1)


def draw(path: Path) -> None:
    parts = build_all()
    fig = plt.figure(figsize=(14, 13))
    for i, p in enumerate(parts):
        ax = fig.add_subplot(2, 2, i + 1, projection="3d")
        up, extra = p.upstream, p.solid - p.upstream
        # 放同一個 collection，matplotlib 才會一起做深度排序
        tu, te = _tris(up), _tris(extra)
        t = np.concatenate([tu, te])
        cols = np.concatenate([_shade(tu, "#9a9a9a"), _shade(te, "#e07b28")])
        ax.add_collection3d(Poly3DCollection(t, facecolors=cols, edgecolors="none"))
        bb = np.array(p.solid.bounding_box()).reshape(2, 3)
        c, r = bb.mean(0), (bb[1] - bb[0]).max() / 2
        ax.set_xlim(c[0] - r, c[0] + r)
        ax.set_ylim(c[1] - r, c[1] + r)
        ax.set_zlim(c[2] - r, c[2] + r)
        ax.set_box_aspect((1, 1, 1))
        ax.view_init(*VIEWS[p.key])
        ax.set_axis_off()
        ax.set_title(p.key)
    fig.tight_layout()
    fig.savefig(path, dpi=80)
    plt.close(fig)


def main() -> None:
    plt.rcParams["font.family"] = ["Heiti TC", "Noto Sans CJK TC", "sans-serif"]
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    draw(IMG_DIR / "neck_ribs.png")
    print("\n".join(str(p) for p in sorted(IMG_DIR.glob("*.png"))))


if __name__ == "__main__":
    main()
