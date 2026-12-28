"""選配：裝燈的圓肚（開窗＋兩根燈座柱），取代 `belly.stl`；以及可拆的燈座。設計 v0、未列印、未實機。

    python -m dome_shell_cad.belly_window            # 檢查，寫到 ../belly_window/envelope.json 與 stl/
    python -m dome_shell_cad.belly_window --images   # 重畫 ../belly_window/images/

外形、螺絲和原本的圓肚一樣，多一個窗與裡面兩根柱子、少最內側兩條斜孔。使用者 2026-12-28 選燈「裝進圓肚」。
燈還沒買，**燈的外形是假設**（見 `duck_light/`）。和燈的尺寸有關的都放在燈座上：量完不合只重印燈座，不用重印圓肚。
"""

from __future__ import annotations

import json
import sys
from functools import lru_cache

from . import check as C
from . import params as P
from . import parts as PT
from . import shape as S
from .deps import BC, BP, Manifold, box, cyl, to_trimesh

OUT = C.OUT.parent / "belly_window"

WINDOW_W, WINDOW_H, WINDOW_Z = 32.0, 22.0, 96.0  # [設計] 寬、高、中心離地
CORNER = 6.0  # [設計] 四角 45° 切角：頂面朝下印時，要橋接的那一邊（裝上車是窗下緣）只剩 20 mm
SLOT_Y = P.BELLY_SLOT_Y[1:]  # 最內側左右各一條斜孔和窗重疊，拿掉

# ---------------------------------------------------------------- 燈（假設，和 duck_light 的示意外形同尺寸）
LED_X = 78.0  # 燈珠前端
LED_D, LED_H, BASE_D, BOARD_T, SINK_T = 8.0, 8.0, 20.0, 1.6, 9.3
BOARD_Y, BOARD_H, SINK_W = (-11.5, 28.5), 28.0, 28.0  # 燈珠不在板子正中間
PLUG = (12.0, 8.0, 5.0)  # 排針與焊接處的長、寬、厚
HOLE_Y, HOLE_Z = 16.5, (WINDOW_Z - 14.0, WINDOW_Z)  # 板子下緣的半圓缺口、中間的固定孔
STANDOFF, STANDOFF_D = 20.0, 5.5  # M3 雙母尼龍柱

# ---------------------------------------------------------------- 燈座（一片平板，從圓肚後面鎖到兩根柱子上）
SEAT_X1 = LED_X - LED_H - BOARD_T - STANDOFF  # 48.4 平板前面＝柱子後面
SEAT_T = 4.0
POST_Y, POST_W, POST_D, POST_Z0 = 32.0, 10.0, 9.0, 109.0  # 柱子從圓肚頂面往下長；頂面朝下印，不用支撐
POST_SCREW_Z = 117.0
BAR_Z = (111.0, 124.0)  # 橫樑在散熱片（頂 110）上方，不擋散熱片背後的空氣
TOWER_W, TOWER_Z0 = 15.0, 70.0
SLOT_Y_ADJ = 4.0  # 燈的螺絲孔左右各可調，讓燈珠對準窗
TIE_Z = 74.0  # 束帶孔


def window(grow: float = 0.0) -> Manifold:
    """窗的形狀（八角形），沿 x 穿過前壁。"""
    w, h = WINDOW_W / 2 + grow, WINDOW_H / 2 + grow
    c = CORNER
    a = box(P.SIDE_X1 + 20, 200, -w + c, w - c, WINDOW_Z - h, WINDOW_Z + h)
    b = box(P.SIDE_X1 + 20, 200, -w, w, WINDOW_Z - h + c, WINDOW_Z + h - c)
    return Manifold.batch_hull([a, b])


def posts() -> Manifold:
    """兩根柱子，後面各一個 M3 熱熔螺母孔。"""
    out = Manifold()
    for s in (1, -1):
        y = s * POST_Y
        out += box(SEAT_X1, SEAT_X1 + POST_D, y - POST_W / 2, y + POST_W / 2, POST_Z0, P.BELLY_Z1 - 0.5)
        out -= cyl("x", (0, y, POST_SCREW_Z), BP.INSERT_D / 2, SEAT_X1 - 1, SEAT_X1 + BP.INSERT_DEPTH, 32)
    return out


@lru_cache(maxsize=1)
def belly() -> Manifold:
    return PT.belly(SLOT_Y) - window() + posts()


@lru_cache(maxsize=1)
def seat() -> Manifold:
    """燈座：橫樑＋一根往下的板，燈用兩根尼龍柱架在前面。"""
    x0, x1 = SEAT_X1 - SEAT_T, SEAT_X1
    half = POST_Y + POST_W / 2
    m = box(x0, x1, -half, half, *BAR_Z) + box(x0, x1, HOLE_Y - TOWER_W / 2, HOLE_Y + TOWER_W / 2, TOWER_Z0, BAR_Z[1])
    for s in (1, -1):  # M3 沉頭 × 8，從後面鎖
        y = s * POST_Y
        m -= cyl("x", (0, y, POST_SCREW_Z), BP.M3_CLEAR / 2, x0 - 1, x1 + 1, 32)
        m -= Manifold.batch_hull([cyl("x", (0, y, POST_SCREW_Z), r, a, a + 0.01, 32) for r, a in ((BP.M3_CSK_D / 2, x0 - 0.01), (BP.M3_CLEAR / 2, x0 + BP.M3_CSK_H))])
    for z in HOLE_Z:
        m -= Manifold.batch_hull([cyl("x", (0, HOLE_Y + s * SLOT_Y_ADJ, z), BP.M3_CLEAR / 2, x0 - 1, x1 + 1, 32) for s in (1, -1)])
    for s in (1, -1):
        m -= box(x0 - 1, x1 + 1, HOLE_Y + s * 4 - 1, HOLE_Y + s * 4 + 1, TIE_Z - 1.75, TIE_Z + 1.75)
    return m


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
        "standoffs": Manifold.compose([cyl("x", (0, HOLE_Y, z), STANDOFF_D / 2, SEAT_X1, back) for z in HOLE_Z]),
        "plug": box(front, front + PLUG[2], BOARD_Y[1] + 1, BOARD_Y[1] + 1 + PLUG[0], z - PLUG[1] / 2, z + PLUG[1] / 2),
    }


def print_parts() -> list[PT.Part]:
    return [PT.Part("belly_lamp", belly(), (180, 0, 0), "頂面朝下"), PT.Part("lamp_seat", seat(), (0, 90, 0), "前面朝下")]


def _hot_gaps() -> dict[str, float]:
    """發熱的東西（不含尼龍柱）離兩個列印件多近。"""
    lm = lamp()
    return {f"{k}_to_{n}": round(float(lm[k].min_gap(m, 60.0)), 1) for k in ("led", "board", "sink", "plug") for n, m in (("belly", belly()), ("seat", seat()))}


def _slide_in_hits() -> list:
    """圓肚連同燈座、燈一起從正前方推進去，會不會碰到車、側殼或機身。"""
    load = [belly(), seat(), *lamp().values()]
    fixed = {k: list(v) for k, v in BC.cart_solids().items()}
    fixed["shell"] = [m for k, m in S.body_parts().items() if k != "belly"]
    fixed["body"] = [box(*P.BODY_BOX)]
    hits = []
    for d in range(0, 61, 5):
        mv = Manifold.compose([m.translate([d, 0, 0]) for m in load[:1]]) + Manifold.batch_hull(load[1:]).translate([d, 0, 0])
        hits += [[d, k] for k, v in fixed.items() if sum(float((mv ^ m).volume()) for m in v) > 0.5]
    return hits


def run() -> dict:
    m, st = belly(), seat()
    sizes = {}
    for p in print_parts():
        b = p.printable().bounding_box()
        sizes[p.key] = [round(b[i + 3] - b[i], 1) for i in range(3)]
    everything = [m, st, *lamp().values()]
    n = len(everything)
    return {
        "window_mm": {"width": WINDOW_W, "height": WINDOW_H, "center_z": WINDOW_Z, "corner": CORNER},
        "weight_g": {"belly": round(BC.grams(PT.belly()), 1), "belly_lamp": round(BC.grams(m), 1), "lamp_seat": round(BC.grams(st), 1)},
        "outside_original_outline_mm3": round(float((m - S.belly_solid()).volume()), 2),
        "overlap_mm3": round(sum(float((everything[i] ^ everything[j]).volume()) for i in range(2) for j in range(i + 1, n)), 2),
        "hot_gap_mm": _hot_gaps(),
        "slide_in_hits": _slide_in_hits(),
        "print_size_mm": sizes,
        "bridge_mm": WINDOW_W - 2 * CORNER,
    }


def images() -> None:
    from . import render as R
    from .render import BR, plt

    parts = {**S.body_parts(), "belly": belly()}
    col = {"led": "#f2d21b", "board": "#1f3a5f", "sink": "#a9afb5", "standoffs": "#f4f4f4", "plug": "#222222"}

    def scene():
        out = R.scene(cover=False)
        for k, m in parts.items():
            out.append((BR.tris(m), R.ACCENT if k == "belly" else R.DARK if k.startswith("rail") else R.SHELL))
        return out + [(BR.tris(m), col[k]) for k, m in lamp().items()] + [(BR.tris(seat()), R.HILITE)]

    def inside(back=0.0):
        """只有圓肚、燈座、燈；back＝往後拉開多少。"""
        out = [(BR.tris(belly()), R.ACCENT), (BR.tris(seat().translate([-back, 0, 0])), R.HILITE)]
        return out + [(BR.tris(m.translate([-back * 0.55, 0, 0])), col[k]) for k, m in lamp().items()]

    d = OUT / "images"
    d.mkdir(parents=True, exist_ok=True)
    fig, axs = plt.subplots(2, 2, figsize=(16, 12.5))
    R.show(axs[0, 0], scene(), BR.FRONT, (-150, 150, 20, 320), 2.0)
    axs[0, 0].set_title("前視：窗 32 × 22 mm，中心離地 96 mm", fontsize=13)
    R.show(axs[0, 1], scene(), BR.iso(38, 14), (-190, 190, -30, 350), 2.0)
    axs[0, 1].set_title("立體圖", fontsize=13)
    R.show(axs[1, 0], inside(), BR.iso(205, -18), (-110, 110, 25, 135), 3.0)
    axs[1, 0].set_title("從後下方看圓肚裡面：黃色是燈座，燈是假設的外形", fontsize=13)
    R.show(axs[1, 1], inside(90), BR.iso(140, 20), (-120, 80, 45, 160), 3.0)
    axs[1, 1].set_title("拆開：圓肚（裡面兩根柱子）← 燈 ← 燈座，從後面鎖 2 顆螺絲", fontsize=13)
    R.save(fig, d / "overview.png", "裝燈的圓肚（選配）", (0, 0, 1, 0.96))


def main() -> None:
    if "--images" in sys.argv:
        images()
        return
    (OUT / "stl").mkdir(parents=True, exist_ok=True)
    for p in print_parts():
        to_trimesh(p.printable()).export(OUT / "stl" / f"{p.key}.stl")
    text = json.dumps(run(), ensure_ascii=False, indent=1)
    (OUT / "envelope.json").write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
