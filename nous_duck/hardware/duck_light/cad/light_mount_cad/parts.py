"""零件與示意元件。設計 v0、未列印。"""

from __future__ import annotations

from functools import lru_cache

import numpy as np

from . import params as P
from .deps import BX, Manifold, box, cyl

Part = BX.Part
unsupported_mm2 = BX.unsupported_mm2


# ------------------------------------------------------------------ 示意元件（不是列印件）
@lru_cache(maxsize=1)
def lamp() -> dict[str, Manifold]:
    """燈模組、散熱片、墊柱、接頭的示意外形（車座標）。"""
    x, y0, z0 = P.BOARD_X, P.BOARD_Y0, P.LAMP_Z0
    front, zc = x + P.BOARD_T, z0 + P.BOARD_W / 2
    ys = P.LED_Y + P.SINK_SHIFT
    y1 = y0 + P.BOARD_L
    pl, pw, pt = P.PLUG
    return {
        "sink": box(P.SINK_BACK_X, x, ys - P.SINK_W / 2, ys + P.SINK_W / 2, zc - P.SINK_W / 2, zc + P.SINK_W / 2),
        "board": box(x, front, y0, y1, z0, z0 + P.BOARD_W)
        - cyl("x", (0, P.SCREW_Y, zc), 1.6, x - 1, front + 1)
        - cyl("x", (0, P.SCREW_Y, z0), 2.0, x - 1, front + 1)
        - cyl("x", (0, P.SCREW_Y, z0 + P.BOARD_W), 2.0, x - 1, front + 1),
        "led": cyl("x", (0, P.LED_Y, zc), P.LED_BASE_D / 2, front, front + P.LED_BASE_H)
        + cyl("x", (0, P.LED_Y, zc), P.LED_D / 2, front + P.LED_BASE_H, front + P.LED_H),
        "standoffs": Manifold.compose([cyl("x", (0, P.SCREW_Y, z), P.STANDOFF_D / 2, P.PLATE_X1, x) for z in P.SCREW_Z]),
        "screws": Manifold.compose([cyl("x", (0, P.SCREW_Y, z), 3.0, front, front + 2.6) for z in P.SCREW_Z]),
        "plug": box(front, front + pt, y1 + 1.0, y1 + 1.0 + pl, zc - pw / 2, zc + pw / 2),
    }


def led_point() -> np.ndarray:
    return np.array([P.BOARD_X + P.BOARD_T + P.LED_H, P.LED_Y, P.LAMP_Z0 + P.BOARD_W / 2])


@lru_cache(maxsize=1)
def wire() -> Manifold:
    pts, r = P.WIRE, P.WIRE_D / 2
    ball = Manifold.sphere(r, 16)
    out = Manifold()
    for a, b in zip(pts, pts[1:]):
        out += Manifold.batch_hull([ball.translate(list(a)), ball.translate(list(b))])
    return out


def wire_length() -> float:
    p = np.array(P.WIRE)
    return float(np.linalg.norm(np.diff(p, axis=0), axis=1).sum())


# ------------------------------------------------------------------ 燈座
@lru_cache(maxsize=1)
def mount() -> Manifold:
    x0, x1, (z0, z1) = P.PLATE_X0, P.PLATE_X1, P.PLATE_Z
    m = box(x0, x1, P.WING_R[0], P.WING_L[1], z0, z1)  # 背板
    tower = (P.SCREW_Y - P.TOWER_W / 2, P.SCREW_Y + P.TOWER_W / 2)
    m += box(x0, x1, *tower, z0, P.TOWER_Z1)
    m += box(x0, x1, P.TIE_Y - P.TIE_TAB_W / 2, P.TIE_Y + P.TIE_TAB_W / 2, z0, P.TIE_Z1)
    for y0, y1 in (P.WING_R, P.WING_L):
        m += box(x0, P.WING_X1, y0, y1, P.WING_Z0, P.WING_Z0 + P.WING_T)
    for y0, y1 in ((P.WING_R[1] - P.CHEEK_T, P.WING_R[1]), (P.WING_L[1] - P.CHEEK_T, P.WING_L[1])):
        m += box(x0, P.WING_X1, y0, y1, P.WING_Z0, P.CHEEK_Z1)
    for y0, y1 in (P.WING_R, P.WING_L):  # 定位凸點：往前頂到平台後緣就是對的位置
        yc = (y0 + y1) / 2
        m += box(x1, P.DECK_X[0] - P.STOP_GAP, yc - P.STOP_W / 2, yc + P.STOP_W / 2, z0, P.STOP_Z1)
    for z in P.SCREW_Z:  # 左右可調的長孔
        m -= Manifold.batch_hull([cyl("x", (0, P.SCREW_Y + s * P.SLOT_Y, z), P.M3_CLEAR / 2, x0 - 1, x1 + 1, 32) for s in (1, -1)])
    sw, sh = P.TIE_SLOT
    for s in (1, -1):  # 束帶穿過的兩個孔
        m -= box(x0 - 1, x1 + 1, P.TIE_Y + s * 4.0 - sh / 2, P.TIE_Y + s * 4.0 + sh / 2, P.TIE_Z1 - 3.0 - sw, P.TIE_Z1 - 3.0)
    return m


def tape() -> Manifold:
    x0, x1, z = P.DECK_X[0] + 0.5, P.WING_X1, P.DECK_Z
    return Manifold.compose([box(x0, x1, y0, y1, z, z + P.TAPE_T) for y0, y1 in (P.WING_R, P.WING_L)])


# ------------------------------------------------------------------ 電阻座（自己的座標：x 長、y 寬、底面 z = 0）
@lru_cache(maxsize=1)
def resistor_seat() -> Manifold:
    lx = P.PERF[0] / 2 + P.PERF_CLEAR  # 洞洞板端面
    inner, outer = P.PERF[0] / 2 - P.GRIP, lx + P.SEAT_WALL
    hw = P.PERF[1] / 2 + P.PERF_CLEAR
    y0, y1 = -hw - P.SEAT_STOP, hw + P.SEAT_PIN_W
    zb = P.SEAT_BASE_T + P.SEAT_UNDER  # 洞洞板底面
    top = zb + P.PERF[2] + P.RES_LIFT + P.RES[2] + P.SEAT_ABOVE
    m = box(-outer, outer, y0, y1, 0, P.SEAT_BASE_T)
    for i in range(-1, 2):  # 底板挖空，讓空氣上來；分成三格，每格只有 12 mm 的短橋
        m -= box(i * 16.0 - 6.0, i * 16.0 + 6.0, y0 + 5, y1 - 5, -1, P.SEAT_BASE_T + 1)
    for s in (1, -1):
        a, b = sorted((s * inner, s * outer))
        post = box(a, b, y0, y1, 0, zb + P.PERF[2] + 5.0)
        a2, b2 = sorted((s * lx, s * outer))
        post += box(a2, b2, y0, y1, 0, top)  # 端牆比電阻高 10，擋住上面壓下來的線
        g0, g1 = sorted((s * (inner - 1), s * lx))
        post -= box(g0, g1, -hw, y1 + 1, zb, zb + P.PERF[2] + P.PERF_CLEAR)  # 洞洞板從側面推進去
        post -= cyl("z", (s * (inner + 2.4), hw + P.SEAT_PIN_W / 2, 0), P.SEAT_PIN_D / 2, zb - 8.0, top + 1)  # 插銷孔，擋住推進去那一側
        m += post
    return m


@lru_cache(maxsize=1)
def resistors() -> dict[str, Manifold]:
    """洞洞板、兩顆電阻、溫度保險絲、焊點的示意外形（電阻座座標）。"""
    zb = P.SEAT_BASE_T + P.SEAT_UNDER
    zr = zb + P.PERF[2] + P.RES_LIFT
    lx, wy, hz = P.RES
    off = P.RES_GAP_Y / 2
    return {
        "perfboard": box(-P.PERF[0] / 2, P.PERF[0] / 2, -P.PERF[1] / 2, P.PERF[1] / 2, zb, zb + P.PERF[2]),
        "resistors": Manifold.compose([box(-lx / 2, lx / 2, *sorted((s * off, s * (off + wy))), zr, zr + hz) for s in (1, -1)]),
        "fuse": cyl("x", (0, 0, zr + hz / 2), P.RES_GAP_Y / 2, -6.0, 6.0),
        "solder": Manifold.compose([cyl("z", (s * 15.0, t * (off + wy / 2), 0), 1.2, zb - P.SOLDER, zb) for s in (1, -1) for t in (1, -1)]),
    }


def print_parts() -> list[Part]:
    return [
        Part("light_mount", mount(), (0, -90, 0), "背板朝下，兩翼與護片往上長"),
        Part("resistor_seat", resistor_seat(), (-90, 0, 0), "有擋牆的側面朝下"),
    ]
