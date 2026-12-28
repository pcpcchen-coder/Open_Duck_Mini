"""選配：開燈窗的圓肚，取代 `belly.stl`。設計 v0、未列印、未實機。

    python -m dome_shell_cad.belly_window            # 檢查，寫到 ../belly_window/envelope.json 與 stl/
    python -m dome_shell_cad.belly_window --images   # 重畫 ../belly_window/images/

外形、螺絲和原本的圓肚一樣，只多一個窗、少最內側兩條斜孔。燈還沒買，**燈的外形是假設**（見 `duck_light/`）。
燈座不在這裡：燈要裝在圓肚裡還是站在車上，使用者還沒選，兩種都用這個窗。
"""

from __future__ import annotations

import json
import sys
from functools import lru_cache

from . import check as C
from . import params as P
from . import parts as PT
from . import shape as S
from .deps import BC, Manifold, box, cyl, to_trimesh

OUT = C.OUT.parent / "belly_window"

WINDOW_W, WINDOW_H, WINDOW_Z = 32.0, 22.0, 96.0  # [設計] 寬、高、中心離地
CORNER = 6.0  # [設計] 四角 45° 切角：頂面朝下印時，要橋接的那一邊（裝上車是窗下緣）只剩 20 mm
SLOT_Y = P.BELLY_SLOT_Y[1:]  # 最內側左右各一條斜孔和窗重疊，拿掉

# ---------------------------------------------------------------- 燈（假設，和 duck_light 的示意外形同尺寸）
LED_X = 78.0  # 燈珠前端
LED_D, LED_H, BASE_D, BOARD_T, SINK_T = 8.0, 8.0, 20.0, 1.6, 9.3
BOARD_Y, BOARD_H, SINK_W = (-11.5, 28.5), 28.0, 28.0  # 燈珠不在板子正中間
PLUG = (12.0, 8.0, 5.0)  # 排針與焊接處的長、寬、厚


def window(grow: float = 0.0) -> Manifold:
    """窗的形狀（八角形），沿 x 穿過前壁。"""
    w, h = WINDOW_W / 2 + grow, WINDOW_H / 2 + grow
    c = CORNER
    a = box(P.SIDE_X1 + 20, 200, -w + c, w - c, WINDOW_Z - h, WINDOW_Z + h)
    b = box(P.SIDE_X1 + 20, 200, -w, w, WINDOW_Z - h + c, WINDOW_Z + h - c)
    return Manifold.batch_hull([a, b])


@lru_cache(maxsize=1)
def belly() -> Manifold:
    return PT.belly(SLOT_Y) - window()


@lru_cache(maxsize=1)
def lamp() -> dict[str, Manifold]:
    """燈的示意外形（假設）。"""
    front = LED_X - LED_H
    back = front - BOARD_T
    z = WINDOW_Z
    return {
        "led": cyl("x", (0, 0, z), LED_D / 2, front, LED_X) + cyl("x", (0, 0, z), BASE_D / 2, front, front + 1.6),
        "board": box(back, front, *BOARD_Y, z - BOARD_H / 2, z + BOARD_H / 2),
        "sink": box(back - SINK_T, back, -SINK_W / 2 - 1.5, SINK_W / 2 - 1.5, z - SINK_W / 2, z + SINK_W / 2),
        "plug": box(front, front + PLUG[2], BOARD_Y[1] + 1, BOARD_Y[1] + 1 + PLUG[0], z - PLUG[1] / 2, z + PLUG[1] / 2),
    }


def print_part() -> PT.Part:
    return PT.Part("belly_window", belly(), (180, 0, 0), "頂面朝下")


def run() -> dict:
    m, old, lm = belly(), PT.belly(), lamp()
    p = print_part().printable()
    b = p.bounding_box()
    return {
        "window_mm": {"width": WINDOW_W, "height": WINDOW_H, "center_z": WINDOW_Z, "corner": CORNER},
        "weight_g": {"belly": round(BC.grams(old), 1), "belly_window": round(BC.grams(m), 1)},
        "outside_original_outline_mm3": round(float((m - S.belly_solid()).volume()), 2),
        "lamp_overlap_mm3": round(sum(float((x ^ m).volume()) for x in lm.values()), 2),
        "lamp_gap_mm": {k: round(float(x.min_gap(m, 60.0)), 1) for k, x in lm.items()},
        "pull_off_hits_mm": [d for d in range(0, 101, 2) if any((x ^ m.translate([d, 0, 0])).volume() > 0.5 for x in lm.values())],
        "print_size_mm": [round(b[i + 3] - b[i], 1) for i in range(3)],
        "bridge_mm": WINDOW_W - 2 * CORNER,
    }


def images() -> None:
    from . import render as R
    from .render import BR, plt

    parts = {**S.body_parts(), "belly": belly()}
    col = {"led": "#f2d21b", "board": "#1f3a5f", "sink": "#a9afb5", "plug": "#222222"}

    def scene(off=0.0, lit=True):
        out = R.scene(cover=False)
        for k, m in parts.items():
            c = R.ACCENT if k == "belly" else R.DARK if k.startswith("rail") else R.SHELL
            out.append((BR.tris(m.translate([off if k == "belly" else 0, 0, 0])), c))
        return out + ([(BR.tris(m), col[k]) for k, m in lamp().items()] if lit else [])

    d = OUT / "images"
    d.mkdir(parents=True, exist_ok=True)
    fig, axs = plt.subplots(1, 3, figsize=(20, 7.6))
    R.show(axs[0], scene(), BR.FRONT, (-150, 150, 20, 320), 2.0)
    axs[0].set_title("前視：窗 32 × 22 mm，中心離地 96 mm", fontsize=13)
    R.show(axs[1], scene(), BR.iso(38, 14), (-190, 190, -30, 350), 2.0)
    axs[1].set_title("立體圖", fontsize=13)
    R.show(axs[2], scene(off=90), BR.iso(50, 22), (-190, 170, -90, 270), 2.0)
    axs[2].set_title("圓肚往前拆開（燈是假設的外形，燈座還沒畫）", fontsize=13)
    R.save(fig, d / "overview.png", "開燈窗的圓肚（選配）", (0, 0, 1, 0.95))


def main() -> None:
    if "--images" in sys.argv:
        images()
        return
    (OUT / "stl").mkdir(parents=True, exist_ok=True)
    p, r = print_part(), run()
    to_trimesh(p.printable()).export(OUT / "stl" / f"{p.key}.stl")
    text = json.dumps(r, ensure_ascii=False, indent=1)
    (OUT / "envelope.json").write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
