"""README 用的圖（沿用箱型外殼的正投影繪圖）。開發工具：CI 不跑，要有中文字型。

    python -m light_mount_cad.render     # 輸出到 ../images/

燈模組、散熱片、墊柱、電阻、線都是**示意**外形；燈還沒買。
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from . import check as C  # noqa: F401  先載入，路徑才會包含箱型外殼
from . import params as P
from . import parts as L
from .deps import BC, BS, DX, Manifold

import matplotlib.pyplot as plt  # noqa: E402,I001
from matplotlib.patches import PathPatch  # noqa: E402
from matplotlib.path import Path as Path_  # noqa: E402
from box_shell_cad import render as BR  # noqa: E402

IMG = Path(__file__).resolve().parents[2] / "images"
tris, show, dim, iso = BR.tris, BR.show, BR.dim, BR.iso
MOUNT, SINK, BOARD, LED, WIRE, GREY, TRACK = "#1f8a4c", "#b9c2c9", "#26415e", "#ffd84a", "#c0392b", "#9aa0a6", "#3c4043"
LAMP = {"sink": SINK, "board": BOARD, "led": LED, "standoffs": "#f4f1e6", "screws": "#f4f1e6", "plug": WIRE}
STAMP = "設計 v0：燈還沒買，未列印、未實機"


def lamp_items(wire=True):
    out = [(tris(L.mount()), MOUNT), (tris(L.tape()), "#f0c9d6")]
    out += [(tris(m), LAMP[k]) for k, m in L.lamp().items()]
    return out + ([(tris(L.wire()), WIRE)] if wire else [])


def cart_items():
    return [(tris(m), TRACK if k == "track_belt" else GREY) for k, ms in BC.cart_solids().items() for m in ms]


def note(ax, text, xy, at, color="#222"):
    ax.annotate(text, xy=xy, xytext=at, fontsize=11.5, color=color, ha="center", va="center", bbox=dict(fc="white", ec=color, pad=3, alpha=0.95), arrowprops=dict(arrowstyle="-", color=color, lw=1.2))


def save(fig, path, title, foot):
    fig.suptitle(f"{title}　{STAMP}", fontsize=15)
    fig.text(0.5, 0.012, foot, ha="center", fontsize=11)
    fig.tight_layout(rect=(0, 0.035, 1, 0.95))
    fig.savefig(path, dpi=88)
    plt.close(fig)


def on_cart(path: Path) -> None:
    fig, axs = plt.subplots(1, 3, figsize=(20, 7.6), gridspec_kw={"width_ratios": [1.25, 1, 1.05]})
    show(axs[0], cart_items() + lamp_items(), iso(38, 28), (-150, 160, -75, 185), 2.6)
    axs[0].set_title("從左前上方看（鴨子身體沒畫）", fontsize=13)
    show(axs[1], cart_items() + lamp_items(), BR.FRONT, (-75, 75, 10, 135), 5)
    axs[1].set_title("從正前方看", fontsize=13)
    note(axs[1], "燈珠", (0, 58), (0, 96), "#8a6d00")
    note(axs[1], "護片", (-27.5, 58), (-55, 88), MOUNT)
    note(axs[1], "護片", (59.5, 58), (64, 96), MOUNT)
    note(axs[1], "線從這一側出去", (36, 58), (38, 118), WIRE)
    show(axs[2], cart_items() + lamp_items(), BR.TOP, (-100, 100, -110, 110), 3.6)
    axs[2].set_title("從上面看（上方是車頭）", fontsize=13)
    save(fig, path, "燈裝在車頭平台", "綠＝要印的燈座，灰銀＝散熱片，深藍＝燈板，黃＝燈珠，紅＝線（示意），粉紅＝雙面膠。燈的外形是假設，不是量到的。")


def cut(m: Manifold, y: float) -> list[np.ndarray]:
    """在 y 這個面切開的 (x, z) 輪廓。繞 x 轉 90° 後，高度是原本的 y、第二軸是 −z。"""
    return [q * [1, -1] for q in m.rotate([90, 0, 0]).slice(y).to_polygons()]


def section(ax, m: Manifold, y: float, color, **kw):
    qs = cut(m, y)
    if qs:  # 有洞的截面要一起畫成同一個路徑，洞才會是空的
        path = Path_.make_compound_path(*[Path_(np.vstack([q, q[:1]]), closed=True) for q in qs])
        ax.add_patch(PathPatch(path, fc=color, **{"ec": "none", **kw}))


def with_covers(path: Path) -> None:
    fig, axs = plt.subplots(1, 3, figsize=(20, 8.2))
    covers = (("不裝外殼", None, None), ("箱型外殼", BS.body_parts()["front_skirt"], "#b59a6a"), ("圓頂外殼", DX.placed()["belly"], "#c4663a"))
    lamp = L.lamp()
    gaps = C.clearance()["belly_gap_by_part_mm"]
    for ax, (name, m, color) in zip(axs, covers):
        for k, ms in BC.cart_solids().items():
            for c in ms:
                if k in ("chassis", "saddle_legless"):
                    section(ax, c, 0.0, GREY)
                elif k == "track_belt":
                    b = c.bounding_box()
                    if b[1] > 0:
                        for q in cut(c, 117.0):
                            ax.plot(q[:, 0], q[:, 1], color=TRACK, lw=1.2, ls="--")
        if m is not None:
            section(ax, m, 0.0, color)
        section(ax, L.mount(), 0.0, MOUNT)
        section(ax, L.mount(), P.SCREW_Y, MOUNT, alpha=0.35)
        section(ax, lamp["standoffs"], P.SCREW_Y, "#cfc8a8", alpha=0.8)
        for k in ("sink", "board", "led"):
            section(ax, lamp[k], 0.0, LAMP[k], ec="#333", lw=0.6)
        b = L.mount().bounding_box()
        ax.plot([b[0], P.WING_X1, P.WING_X1], [P.CHEEK_Z1, P.CHEEK_Z1, P.WING_Z0], color=MOUNT, lw=1.2, ls=":")
        o = L.led_point()
        for ang in (-60, -30, 0, 30, 60):
            r = np.radians(ang)
            ax.plot([o[0], o[0] + 34 * np.cos(r)], [o[2], o[2] + 34 * np.sin(r)], color="#e0b000", lw=1, alpha=0.7)
        ax.axhline(0, color="#777", lw=2)
        ax.set_xlim(20, 125)
        ax.set_ylim(-4, 135)
        ax.set_aspect("equal")
        ax.set_title(name, fontsize=14)
        ax.set_xlabel("前 → （mm）")
    axs[0].text(48, 128, "虛線：履帶前端", fontsize=11, color=TRACK)
    dim(axs[0], (o[0], 20), (100.2, 20), "縮進 23")
    dim(axs[0], (112, 0), (112, o[2]), f"燈高 {o[2]:.0f}")
    axs[1].text(48, 128, "前裙板下緣在燈的上後方，碰不到", fontsize=11)
    axs[2].text(48, 131, f"圓肚的底是空的，燈的上緣伸進去 {C.clearance()['dome_over_lamp_mm']:.0f} mm", fontsize=11)
    note(axs[2], f"燈珠離圓肚 {gaps['led']}", (82, 62), (108, 40), "#c4663a")
    save(fig, path, "從左側切開（y = 0）看和外殼的關係", "淡綠色是旁邊 y = 16.5 的立柱與墊柱，點線是護片的輪廓。黃線是光的方向。燈的外形是假設。")


def seat(path: Path) -> None:
    r = L.resistors()
    cols = {"perfboard": "#d9b45a", "resistors": "#f3efe4", "fuse": "#c0392b", "solder": "#999999"}
    items = [(tris(L.resistor_seat()), MOUNT)] + [(tris(m), cols[k]) for k, m in r.items()]
    fig, axs = plt.subplots(1, 3, figsize=(20, 7))
    show(axs[0], items, iso(-50, 28), (-60, 60, -38, 52), 7)
    axs[0].set_title("立體圖", fontsize=13)
    side = ((1, 0, 0), (0, 0, 1))
    show(axs[1], items, side, (-56, 56, -12, 66), 7)
    axs[1].set_title("側面", fontsize=13)
    b = L.resistor_seat().bounding_box()
    dim(axs[1], (b[0], -6), (b[3], -6), f"長 {b[3] - b[0]:.0f}")
    dim(axs[1], (47, 0), (47, b[5]), f"高 {b[5]:.0f}")
    top = r["resistors"].bounding_box()[5]
    dim(axs[1], (0, top), (0, top + 20), "上方留空 20")
    dim(axs[1], (22, P.SEAT_BASE_T), (22, P.SEAT_BASE_T + P.SEAT_UNDER), "12")
    ax = axs[2]
    show(ax, items, ((1, 0, 0), (0, 1, 0)), (-56, 56, -34, 40), 7)
    ax.set_title("從上面看", fontsize=13)
    note(ax, "10 Ω × 2", (6, 7), (-28, 32), "#555")
    note(ax, "115 °C 溫度保險絲\n（待使用者確認）", (0, 0), (30, 32), "#c0392b")
    note(ax, "洞洞板 3 × 7 cm", (24, -9), (24, -28), "#8a6d00")
    save(fig, path, "電阻座：放在 P05C 那一端", "綠＝要印的零件。兩顆電阻與保險絲焊在玻纖洞洞板上，不碰列印件。電阻與保險絲的外形是假設。")


def main() -> None:
    IMG.mkdir(exist_ok=True)
    on_cart(IMG / "mount_on_cart.png")
    with_covers(IMG / "mount_covers.png")
    seat(IMG / "resistor_seat.png")


if __name__ == "__main__":
    main()
