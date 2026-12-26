"""README 用的預覽圖（matplotlib 軟體算圖）。開發工具：CI 不跑。

    python -m case_cad.render     # ../images/servo_case.png，要有中文字型

圖裡的電路板與接頭是**示意**外形。
"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from mpl_toolkits.mplot3d.art3d import Poly3DCollection  # noqa: E402

from . import servo as S  # noqa: E402

IMG = Path(__file__).resolve().parents[2] / "images" / "servo_case.png"
COLORS = {"base": "#d08a2a", "lid": "#8fa3b5", "pcb": "#2f6f4f", "part": "#444a52", "servo": "#efe3cf", "terminal": "#58b368", "usb": "#c9ced4", "jump": "#f2d21f"}


def _tris(m):
    mesh = m.to_mesh()
    t = np.asarray(mesh.vert_properties)[:, :3][np.asarray(mesh.tri_verts)]
    # 細分大三角形，matplotlib 的前後排序才不會錯亂
    for _ in range(7):
        e = np.linalg.norm(t - np.roll(t, -1, axis=1), axis=2)
        big = e.max(axis=1) > 2.5
        if not big.any():
            break
        keep, s = t[~big], t[big]
        k = e[big].argmax(axis=1)
        i = np.arange(len(s))
        a, b, c = s[i, k], s[i, (k + 1) % 3], s[i, (k + 2) % 3]
        mid = (a + b) / 2
        t = np.concatenate([keep, np.stack([a, mid, c], 1), np.stack([mid, b, c], 1)])
    return t


def _panel(ax, items, elev, azim, title, span=30.0, center=(21, 16.5, 11)):
    d = np.array([np.cos(np.radians(elev)) * np.cos(np.radians(azim)), np.cos(np.radians(elev)) * np.sin(np.radians(azim)), np.sin(np.radians(elev))])
    tris, cols = [], []
    for m, color in items:
        t = _tris(m)
        n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-12
        front = n @ d > 0
        t, n = t[front], n[front]
        light = d + np.array([0.3, -0.5, 0.9])
        k = 0.5 + 0.5 * np.clip(n @ (light / np.linalg.norm(light)), 0, 1)
        tris.append(t)
        cols.append(np.clip(np.array(matplotlib.colors.to_rgb(color))[None] * k[:, None], 0, 1))
    ax.add_collection3d(Poly3DCollection(np.concatenate(tris), facecolors=np.concatenate(cols), edgecolors=np.concatenate(cols), linewidths=0.2))
    ax.set_xlim(center[0] - span, center[0] + span)
    ax.set_ylim(center[1] - span, center[1] + span)
    ax.set_zlim(center[2] - span, center[2] + span)
    ax.set_box_aspect((1, 1, 1), zoom=1.55)
    ax.set_proj_type("ortho")
    ax.view_init(elev=elev, azim=azim)
    ax.set_axis_off()
    ax.set_title(title, fontsize=13, y=0.96)


def main() -> None:
    plt.rcParams["font.sans-serif"] = ["PingFang TC", "Heiti TC", "Arial Unicode MS", "Noto Sans CJK TC"]
    base, lid = S.base(), S.lid()
    hue = {"terminal": "terminal", "usb_c": "usb", "servo_1": "servo", "servo_2": "servo", "jumpers": "jump"}
    board = [(S.mock_pcb(), COLORS["pcb"])] + [(m, COLORS[hue.get(k, "part")]) for k, m in S.mock_parts().items() if k != "other_smd"]

    def up(items, dz):
        return [(m.translate([0, 0, dz]), c) for m, c in items]

    fig = plt.figure(figsize=(13, 10))
    a, w, z = S.outer()
    _panel(fig.add_subplot(221, projection="3d"), [(base, COLORS["base"]), *board, (lid, COLORS["lid"])], 32, -62, f"前面：DC、端子、USB-C（{a:.0f} × {w:.0f} × {z:.0f} mm）")
    _panel(fig.add_subplot(222, projection="3d"), [(base, COLORS["base"]), *board, (lid, COLORS["lid"])], 38, 118, "後面：舵機插座往上、往後都開")
    _panel(fig.add_subplot(223, projection="3d"), [(base, COLORS["base"]), *up(board, 14), *up([(lid, COLORS["lid"])], 34)], 20, -62, "拆開：底座、電路板（示意）、上蓋", span=46, center=(21, 16.5, 31))
    _panel(fig.add_subplot(224, projection="3d"), [(base, COLORS["base"])], 42, -62, "底座：四根短柱、左右側耳、前後擋牆")
    fig.subplots_adjust(0, 0, 1, 0.97, 0, 0.02)
    fig.savefig(IMG, dpi=100)
    print(IMG.name)


if __name__ == "__main__":
    main()
