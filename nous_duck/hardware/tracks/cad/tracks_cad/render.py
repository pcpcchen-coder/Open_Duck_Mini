"""README 用的預覽圖（matplotlib）。開發工具：CI 不跑。

    python -m tracks_cad.render     # 輸出到 ../images/

灰色＝鴨子（上游模型、站姿；坐車版抬高 LIFT，拆腿版拿掉腿、不抬高）；其他顏色＝車的零件；舵機外殼是示意方塊。
"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from mpl_toolkits.mplot3d.art3d import Poly3DCollection  # noqa: E402

from . import params as P  # noqa: E402
from .duck import load_duck  # noqa: E402
from .parts import assembly_solids, servo_boxes  # noqa: E402

IMG_DIR = Path(__file__).resolve().parents[2] / "images"
COLORS = {
    "track_belt": "#3b3b3b",
    "drive_sprocket": "#e07b28",
    "idler_sprocket": "#e0a628",
    "idler_spacer": "#e0a628",
    "servo_pod_left": "#2f7fc1",
    "servo_pod_right": "#2f7fc1",
    "servo_cap": "#5fa3dc",
    "chassis": "#3d9a5b",
    "saddle": "#9b59b6",
    "saddle_legless": "#9b59b6",
    "hip_bracket": "#c0392b",
}


def _tris(m):
    mesh = m.to_mesh()
    return np.asarray(mesh.vert_properties)[:, :3][np.asarray(mesh.tri_verts)]


def _shade(t, base):
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-12
    light = np.array([0.5, 0.4, 0.75])
    k = 0.35 + 0.65 * np.abs(n @ (light / np.linalg.norm(light)))
    return np.clip(np.array(matplotlib.colors.to_rgb(base))[None, :] * k[:, None], 0, 1)


def _scene(with_duck: bool, kit: str = "sit"):
    items = []
    for key, solids in assembly_solids(kit=kit).items():
        for s in solids:
            items.append((_tris(s), COLORS[key], 1.0))
    for s in servo_boxes():
        items.append((_tris(s), "#20262e", 1.0))
    if with_duck:
        legless = kit == "legless"
        duck = load_duck(legless=legless)
        for _, _, tm in duck.meshes(P.LEGLESS_LIFT if legless else P.LIFT):
            t = np.asarray(tm.vertices)[np.asarray(tm.faces)]
            items.append((t, "#b9b9b9", 0.35))
    return items


def draw(path: Path, with_duck: bool, views, lims, kit: str = "sit") -> None:
    items = _scene(with_duck, kit)
    fig = plt.figure(figsize=(7 * len(views), 7))
    for i, (el, az) in enumerate(views):
        ax = fig.add_subplot(1, len(views), i + 1, projection="3d")
        for t, c, a in items:
            ax.add_collection3d(Poly3DCollection(t, facecolors=_shade(t, c), edgecolors="none", alpha=a))
        lo, hi = np.array(lims[0]), np.array(lims[1])
        c, r = (lo + hi) / 2, (hi - lo).max() / 2
        ax.set_xlim(c[0] - r, c[0] + r)
        ax.set_ylim(c[1] - r, c[1] + r)
        ax.set_zlim(c[2] - r, c[2] + r)
        ax.set_box_aspect((1, 1, 1))
        ax.view_init(elev=el, azim=az)
        ax.set_axis_off()
    fig.tight_layout()
    fig.savefig(path, dpi=80)
    plt.close(fig)


def main() -> None:
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    draw(IMG_DIR / "cart_with_duck.png", True, ((15, -60), (5, -90)), ((-170, -160, 0), (110, 160, 420)))
    draw(IMG_DIR / "cart_only.png", False, ((35, -55), (60, 130)), ((-170, -160, 0), (110, 160, 140)))
    draw(IMG_DIR / "legless_with_duck.png", True, ((15, -60), (5, -90)), ((-170, -160, 0), (110, 160, 420)), kit="legless")
    draw(IMG_DIR / "legless_cart.png", False, ((30, -50), (10, -90)), ((-170, -160, 0), (110, 160, 200)), kit="legless")
    print("\n".join(str(p) for p in sorted(IMG_DIR.glob("*.png"))))


if __name__ == "__main__":
    main()
