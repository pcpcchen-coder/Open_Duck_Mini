"""舵機板外殼：底座（servo_base）與上蓋（servo_lid）。尺寸與座標說明在 params.py。

- 底座：一片平板，四根短柱托住電路板，兩個側耳讓上蓋從左右各鎖一顆螺絲。
  前後各有一道矮牆，補上蓋缺口下面的空隙，蓋住板底的焊點。
- 上蓋：罩在底座外面。前牆的缺口往下開到底，後面的缺口往上、往後都開，
  所以線插著也能把上蓋直接往上拿掉。
"""

from __future__ import annotations

from dataclasses import dataclass

from manifold3d import Manifold

from . import params as P
from .geom import box, cut, cyl_x, cyl_z, union

IN_X0, IN_X1 = -P.GAP, P.PCB_L + P.GAP
IN_Y0, IN_Y1 = -P.GAP, P.PCB_W + P.GAP
OUT_X0, OUT_X1 = IN_X0 - P.WALL, IN_X1 + P.WALL
OUT_Y0, OUT_Y1 = IN_Y0 - P.WALL, IN_Y1 + P.WALL
EPS = 1.0  # 切穿用的多餘長度


def outer() -> tuple[float, float, float]:
    return OUT_X1 - OUT_X0, OUT_Y1 - OUT_Y0, P.Z_OUT


def lug_box(side: str) -> tuple[float, float, float, float, float, float]:
    if side == "left":
        x0, y = IN_X0 + P.FIT, P.LUG_Y_LEFT
        return x0, x0 + P.LUG_DEPTH, y - P.LUG_W / 2, y + P.LUG_W / 2, 0.0, P.LUG_H
    x1, y = IN_X1 - P.FIT, P.LUG_Y_RIGHT
    return x1 - P.LUG_DEPTH, x1, y - P.LUG_W / 2, y + P.LUG_W / 2, 0.0, P.LUG_H


def base() -> Manifold:
    px0, px1, py0, py1 = IN_X0 + P.FIT, IN_X1 - P.FIT, IN_Y0 + P.FIT, IN_Y1 - P.FIT
    solids = [box(px0, px1, py0, py1, 0, P.FLOOR)]
    solids += [cyl_z(x, y, P.BOSS_D, 0, P.Z_PCB) for x, y in P.HOLES]
    solids += [box(*lug_box(s)) for s in ("left", "right")]

    # 前擋牆：DC 圓座與端子那一段到板面下 0.3，USB-C 那一段更低，讓線端外模過得去
    fx0, fx1 = P.FRONT_X[0] + P.TAB_FIT, P.FRONT_X[1] - P.TAB_FIT
    solids += [
        box(fx0, fx1, OUT_Y0, 0.0, 0, P.FLOOR),
        box(fx0, P.FRONT_TERM_X1, OUT_Y0, IN_Y0, 0, P.Z_TOP - 0.3),
        box(P.FRONT_TERM_X1 - EPS, fx1, OUT_Y0, IN_Y0, 0, P.Z_TOP - P.FRONT_TAB_USB_DROP),
    ]
    # 後擋牆
    bx0, bx1 = P.BACK_X[0] + P.TAB_FIT, P.BACK_X[1] - P.TAB_FIT
    solids += [
        box(bx0, bx1, P.PCB_W, OUT_Y1, 0, P.FLOOR),
        box(bx0, bx1, IN_Y1, OUT_Y1, 0, P.Z_TOP + P.BACK_TAB_H),
    ]

    cutters = [cyl_z(x, y, P.PILOT_D, -EPS, P.Z_PCB + EPS) for x, y in P.HOLES]
    for side, y in (("left", P.LUG_Y_LEFT), ("right", P.LUG_Y_RIGHT)):
        x0, x1 = lug_box(side)[:2]
        cutters.append(cyl_x(y, P.LUG_Z, P.PILOT_D, x0 - EPS, x1 + EPS))
    # 右前短柱靠 USB-C 那一側的上半段切平
    hx, hy = P.HOLES[1]
    cutters.append(box(hx - P.BOSS_D, P.BOSS_RELIEF_X, hy - P.BOSS_D, hy + P.BOSS_D, P.Z_PCB - P.BOSS_RELIEF_H, P.Z_PCB + EPS))
    return cut(union(solids), cutters)


def lid() -> Manifold:
    shell = box(OUT_X0, OUT_X1, OUT_Y0, OUT_Y1, 0, P.Z_OUT) - box(IN_X0, IN_X1, IN_Y0, IN_Y1, -EPS, P.Z_CEIL)
    c: list[Manifold] = []

    # 前牆：三段高度不同的缺口，都往下開到底
    y0, y1 = OUT_Y0 - EPS, IN_Y0 + 0.01
    c += [
        box(P.FRONT_X[0], P.FRONT_DC_X1, y0, y1, -EPS, P.Z_CEIL),
        box(P.FRONT_DC_X1 - 0.01, P.FRONT_TERM_X1, y0, y1, -EPS, P.Z_TOP + P.FRONT_TERM_H),
        box(P.FRONT_TERM_X1 - 0.01, P.FRONT_X[1], y0, y1, -EPS, P.Z_TOP + P.FRONT_USB_H),
    ]
    # 舵機插座：上蓋與後牆一起開
    c.append(box(P.BACK_X[0], P.BACK_X[1], P.BACK_Y0, OUT_Y1 + EPS, -EPS, P.Z_OUT + EPS))

    # 側面的上蓋螺絲
    c.append(cyl_x(P.LUG_Y_LEFT, P.LUG_Z, P.CLEAR_D, OUT_X0 - EPS, IN_X0 + 0.01))
    c.append(cyl_x(P.LUG_Y_RIGHT, P.LUG_Z, P.CLEAR_D, IN_X1 - 0.01, OUT_X1 + EPS))

    # 束帶淺溝：上面與左右兩面
    for y in P.STRAP_Y:
        a, b = y - P.STRAP_W / 2, y + P.STRAP_W / 2
        c.append(box(OUT_X0 - EPS, OUT_X1 + EPS, a, b, P.Z_OUT - P.STRAP_DEPTH, P.Z_OUT + EPS))
        c.append(box(OUT_X0 - EPS, OUT_X0 + P.STRAP_DEPTH, a, b, -EPS, P.Z_OUT + EPS))
        c.append(box(OUT_X1 - P.STRAP_DEPTH, OUT_X1 + EPS, a, b, -EPS, P.Z_OUT + EPS))

    # 通風與電源燈
    c += [box(x, x + P.VENT_W, *P.TOP_VENTS_Y, P.Z_CEIL - EPS, P.Z_OUT + EPS) for x in P.TOP_VENTS_X]
    for y in P.SIDE_VENTS_Y:
        c.append(box(OUT_X0 - EPS, IN_X0 + 0.01, y - P.VENT_W / 2, y + P.VENT_W / 2, *P.SIDE_VENTS_Z))
        c.append(box(IN_X1 - 0.01, OUT_X1 + EPS, y - P.VENT_W / 2, y + P.VENT_W / 2, *P.SIDE_VENTS_Z))
    c.append(cyl_z(*P.LED_XY, P.LED_HOLE_D, P.Z_CEIL - EPS, P.Z_OUT + EPS))
    return cut(shell, c)


@dataclass(frozen=True)
class Printed:
    key: str
    name: str
    solid: Manifold  # 裝好的位置

    def printable(self) -> Manifold:
        """列印方向：底座照原樣；上蓋翻過來，頂面貼床。最低點移到 z = 0。"""
        m = self.solid.rotate([180, 0, 0]) if self.key == "servo_lid" else self.solid
        b = m.bounding_box()
        return m.translate([-b[0], -b[1], -b[2]])

    def grams(self) -> float:
        """牆與平板都是 1.6 mm，切片後幾乎是實心，所以直接用體積算。"""
        return self.solid.volume() * P.PLA_DENSITY


def parts() -> list[Printed]:
    return [Printed("servo_base", "舵機板底座", base()), Printed("servo_lid", "舵機板上蓋", lid())]


# ---------------------------------------------------------------- 示意元件（檢查干涉與畫圖用，不列印）
def mock_pcb() -> Manifold:
    return cut(
        box(0, P.PCB_L, 0, P.PCB_W, P.Z_PCB, P.Z_TOP),
        [cyl_z(x, y, P.PCB_HOLE_D, P.Z_PCB - EPS, P.Z_TOP + EPS) for x, y in P.HOLES],
    )


def mock_parts() -> dict[str, Manifold]:
    return {p.key: box(p.x0, p.x1, p.y0, p.y1, P.Z_TOP, P.Z_TOP + p.h) for p in P.PARTS}


def mock_solder() -> Manifold:
    return union([box(x0, x1, y0, y1, P.Z_PCB - P.SOLDER_H, P.Z_PCB) for x0, x1, y0, y1 in P.UNDERSIDE])


def mock_board_screws() -> Manifold:
    """電路板螺絲頭（桿在預鑽孔裡，另外算咬合長度）。"""
    return union([cyl_z(x, y, P.SCREW_HEAD_D, P.Z_TOP, P.Z_TOP + 2.0) for x, y in P.HOLES])


def mock_plugs() -> dict[str, Manifold]:
    return {k: box(x0, x1, y0, y1, P.Z_TOP + z0, P.Z_TOP + z1) for k, (x0, x1, y0, y1, z0, z1) in P.PLUGS.items()}
