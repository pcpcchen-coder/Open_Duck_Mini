"""README 用的預覽圖（matplotlib 軟體算圖）。開發工具：CI 不跑。

    python -m head_cad.render     # 輸出到 ../images/

圖裡的元件（麥克風、鏡頭、眼睛、喇叭、開關）是**示意**外形，尺寸是估計。
"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from mpl_toolkits.mplot3d.art3d import Poly3DCollection  # noqa: E402

from . import mocks  # noqa: E402
from .parts import build_all, build_eye_clamp, build_mic_pad, eye_centers, mic_pad_xy  # noqa: E402
from .upstream import load  # noqa: E402

IMG_DIR = Path(__file__).resolve().parents[2] / "images"

COLORS = {
    "head_body": "#3a3a3a",
    "head_front_panel": "#505050",
    "head_rear_hatch": "#505050",
    "eye_clamp": "#d08a2a",
    "cam_clamp": "#d08a2a",
    "mic_pad": "#d08a2a",
    "spk_cradle": "#d08a2a",
    "sheet": "#9aa4ad",
}
MOCK_COLOR = "#3fa7d6"


def _tris(m):
    mesh = m.to_mesh()
    v = np.asarray(mesh.vert_properties)[:, :3]
    return v[np.asarray(mesh.tri_verts)]


def _shade(tris, base, light=np.array([0.4, -0.5, 0.8])):
    n = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-12
    k = 0.45 + 0.55 * np.clip(n @ (light / np.linalg.norm(light)), 0, 1)
    rgb = np.array(matplotlib.colors.to_rgb(base))
    return np.clip(rgb[None, :] * k[:, None], 0, 1)


def _scene(explode: float = 0.0):
    items = []
    for p in build_all():
        off = {"head_front_panel": (explode, 0, 0), "head_rear_hatch": (-explode, 0, 0), "eye_clamp": (explode * 0.6, 0, 0), "cam_clamp": (explode * 0.6, 0, 0), "mic_pad": (0, 0, explode * 0.5), "spk_cradle": (-explode * 0.6, 0, 0)}.get(p.key, (0, 0, 0))
        items.append((p.solid.translate(list(off)), COLORS[p.key], 1.0))
        if p.key == "eye_clamp":
            (ry, rz) = eye_centers()[1]
            items.append((build_eye_clamp(ry, rz).translate(list(off)), COLORS[p.key], 1.0))
        if p.key == "mic_pad":
            for x, y in mic_pad_xy()[1:]:
                items.append((build_mic_pad(x, y).translate(list(off)), COLORS[p.key], 1.0))
    items.append((load("head_bot_sheet"), COLORS["sheet"], 1.0))
    for k, m in mocks.all_mocks().items():
        off = (0, 0, explode) if k == "mic" else (explode * 1.3, 0, 0) if k in ("camera", "led") or k.startswith("eye") else (-explode * 1.3, 0, 0) if k in ("speaker", "switch") else (0, 0, 0)
        items.append((m.translate(list(off)), MOCK_COLOR, 0.55))
    return items


def draw(path: Path, elev: float, azim: float, explode: float = 0.0) -> None:
    """圖說寫在 README（matplotlib 預設字型沒有中文）。"""
    fig = plt.figure(figsize=(9, 7))
    ax = fig.add_subplot(111, projection="3d")
    for m, color, alpha in _scene(explode):
        t = _tris(m)
        pc = Poly3DCollection(t, facecolors=_shade(t, color), edgecolors="none", alpha=alpha)
        ax.add_collection3d(pc)
    lo, hi = np.array([-90 - explode, -100, 105]), np.array([125 + explode * 1.3, 100, 215 + explode])
    c, r = (lo + hi) / 2, (hi - lo).max() / 2
    ax.set_xlim(c[0] - r, c[0] + r)
    ax.set_ylim(c[1] - r, c[1] + r)
    ax.set_zlim(c[2] - r, c[2] + r)
    ax.set_box_aspect((1, 1, 1))
    ax.view_init(elev=elev, azim=azim)
    ax.set_axis_off()
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def draw_body_inside(path: Path) -> None:
    """只畫外殼本體、從下面往上看，看得到側牆內側的肋條。"""
    body = next(p for p in build_all() if p.key == "head_body").solid
    fig = plt.figure(figsize=(9, 7))
    ax = fig.add_subplot(111, projection="3d")
    t = _tris(body)
    ax.add_collection3d(Poly3DCollection(t, facecolors=_shade(t, "#6a6a6a", np.array([0.3, 0.4, -0.85])), edgecolors="none"))
    lo, hi = np.array([-90, -100, 105]), np.array([125, 100, 200])
    c, r = (lo + hi) / 2, (hi - lo).max() / 2
    ax.set_xlim(c[0] - r, c[0] + r)
    ax.set_ylim(c[1] - r, c[1] + r)
    ax.set_zlim(c[2] - r, c[2] + r)
    ax.set_box_aspect((1, 1, 1))
    ax.view_init(elev=-55, azim=-60)
    ax.set_axis_off()
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def main() -> None:
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    draw(IMG_DIR / "head_front.png", 18, 25, 0.0)
    draw(IMG_DIR / "head_rear.png", 22, 205, 0.0)
    draw(IMG_DIR / "head_exploded.png", 20, 35, 45.0)
    draw_body_inside(IMG_DIR / "head_body_inside.png")
    print("\n".join(str(p) for p in sorted(IMG_DIR.glob("head_*.png"))))


if __name__ == "__main__":
    main()
