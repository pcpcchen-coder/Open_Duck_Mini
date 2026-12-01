"""README 用的預覽圖（matplotlib）。開發工具：CI 不跑。

    python -m box_cad.render     # 輸出到 ../images/

藍色半透明＝Pi 4 與電池的示意外形（不是實物量測）。
"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from mpl_toolkits.mplot3d.art3d import Poly3DCollection  # noqa: E402

from . import mocks  # noqa: E402
from .parts import build_all  # noqa: E402

IMG_DIR = Path(__file__).resolve().parents[2] / "images"
COL = {"battery_box": "#3a3a3a", "battery_sled": "#d08a2a", "battery_lid": "#5a5a5a"}


def _tris(m):
    mesh = m.to_mesh()
    v = np.asarray(mesh.vert_properties)[:, :3]
    return v[np.asarray(mesh.tri_verts)]


def _shade(t, base):
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-12
    light = np.array([-0.5, 0.4, 0.75])
    k = 0.45 + 0.55 * np.clip(n @ (light / np.linalg.norm(light)), 0, 1)
    return np.clip(np.array(matplotlib.colors.to_rgb(base))[None, :] * k[:, None], 0, 1)


def draw(path: Path, elev: float, azim: float, lift: float) -> None:
    fig = plt.figure(figsize=(8, 8))
    ax = fig.add_subplot(111, projection="3d")
    items = []
    for p in build_all():
        dz = {"battery_sled": lift, "battery_lid": lift * 1.6}.get(p.key, 0.0)
        items.append((p.solid.translate([0, 0, dz]), COL[p.key], 1.0))
    m = mocks.all_mocks()
    items.append((m["pi4"], "#3fa7d6", 0.5))
    items.append((m["batteries"].translate([0, 0, lift]), "#3fa7d6", 0.5))
    for s, c, a in items:
        t = _tris(s)
        ax.add_collection3d(Poly3DCollection(t, facecolors=_shade(t, c), edgecolors="none", alpha=a))
    lo, hi = np.array([-160, -65, -85]), np.array([-90, 65, 45 + lift * 1.6])
    c, r = (lo + hi) / 2, (hi - lo).max() / 2
    ax.set_xlim(c[0] - r, c[0] + r)
    ax.set_ylim(c[1] - r, c[1] + r)
    ax.set_zlim(c[2] - r, c[2] + r)
    ax.set_box_aspect((1, 1, 1))
    ax.view_init(elev=elev, azim=azim)
    ax.set_axis_off()
    fig.tight_layout()
    fig.savefig(path, dpi=100)
    plt.close(fig)


def main() -> None:
    from .variant import rear_shift

    IMG_DIR.mkdir(parents=True, exist_ok=True)
    draw(IMG_DIR / "battery_box_rear.png", 20, 210, 0.0)
    draw(IMG_DIR / "battery_box_sled_out.png", 25, 230, 80.0)
    with rear_shift(10.0, 15.0):
        draw(IMG_DIR / "battery_box_gap15.png", 22, 125, 0.0)
    print("\n".join(str(p) for p in sorted(IMG_DIR.glob("*.png"))))


if __name__ == "__main__":
    main()
