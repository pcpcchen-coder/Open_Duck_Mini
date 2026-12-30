"""節慶圖示的畫法：只用 `sdf` 的基本形狀，原創，沒有角色、商標、文字，也沒有外部圖檔。

每個函式收一支畫筆 `Pen`（座標以圖示中心為原點、單位 px、y 往下）與時間 `t`（秒）。
動畫都很慢（週期 1.6 秒以上）而且只是點綴：任何一個時間點停下來都認得出是什麼，5 fps 上下也看得到。
顏色避開保留給「鏡頭開著」的青色系；圖示都在表情層的圓（半徑 109）裡，外環疊在上面。
"""

from __future__ import annotations

import math

from . import sdf
from .params import GOLD, RGB, WHITE_WARM

LEAF: RGB = (0.16, 0.62, 0.20)
LEAF_LIGHT: RGB = (0.36, 0.80, 0.30)
LEAF_DARK: RGB = (0.08, 0.40, 0.12)
BARK: RGB = (0.50, 0.28, 0.12)
RED: RGB = (0.90, 0.12, 0.10)
RED_DARK: RGB = (0.58, 0.05, 0.05)
PINK: RGB = (1.00, 0.45, 0.62)
PURPLE: RGB = (0.68, 0.50, 1.00)
PUMPKIN: RGB = (1.00, 0.50, 0.08)
PUMPKIN_DARK: RGB = (0.80, 0.32, 0.04)
MOON: RGB = (1.00, 0.88, 0.48)
MOON_SHADE: RGB = (0.86, 0.68, 0.30)
STRING: RGB = (0.98, 0.90, 0.70)
NIGHT_BROWN: RGB = (0.16, 0.08, 0.03)


class Pen:
    """在畫布上以 (cx, cy) 為原點、`s` 倍大小畫形狀；每個形狀只算自己的外接範圍。"""

    def __init__(self, canvas, win, cx: float, cy: float, s: float) -> None:
        self._cv, self._win, self.cx, self.cy, self.s = canvas, win, cx, cy, s

    def _paint(self, x0, y0, x1, y1, dist, color, alpha) -> None:
        s = self.s
        w = self._win(self.cx + x0 * s, self.cy + y0 * s, self.cx + x1 * s, self.cy + y1 * s)
        self._cv.paint(w, lambda X, Y: dist((X - self.cx) / s, (Y - self.cy) / s) * s, color, alpha)

    def circle(self, x, y, r, color, alpha=1.0) -> None:
        self._paint(x - r, y - r, x + r, y + r, lambda X, Y: sdf.circle(X, Y, x, y, r), color, alpha)

    def oval(self, x, y, rx, ry, color, alpha=1.0) -> None:
        m = 0.5 * max(rx, ry) / min(rx, ry)  # sdf.ellipse 的近似距離在長軸方向偏小，範圍多留一點
        self._paint(x - rx - m, y - ry - m, x + rx + m, y + ry + m, lambda X, Y: sdf.ellipse(X, Y, x, y, rx, ry), color, alpha)

    def box(self, x, y, hw, hh, r, color, alpha=1.0) -> None:
        self._paint(x - hw, y - hh, x + hw, y + hh, lambda X, Y: sdf.box(X, Y, x, y, hw, hh, r), color, alpha)

    def poly(self, pts, color, alpha=1.0, grow=0.0) -> None:
        """多邊形；`grow` 往外長幾 px，角會變圓。"""
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        self._paint(min(xs) - grow, min(ys) - grow, max(xs) + grow, max(ys) + grow, lambda X, Y: sdf.polygon(X, Y, pts) - grow, color, alpha)

    def line(self, x0, y0, x1, y1, r, color, alpha=1.0) -> None:
        self._paint(min(x0, x1) - r, min(y0, y1) - r, max(x0, x1) + r, max(y0, y1) + r,
                    lambda X, Y: sdf.segment(X, Y, x0, y0, x1, y1, r), color, alpha)

    def arc(self, x, y, radius, w, a0, a1, color, alpha=1.0) -> None:
        m = radius + w
        self._paint(x - m, y - m, x + m, y + m, lambda X, Y: sdf.arc(X, Y, x, y, radius, w, a0, a1), color, alpha)

    def star(self, x, y, r_out, r_in, n, color, alpha=1.0, rot=0.0) -> None:
        self.poly(sdf.star_points(x, y, r_out, r_in, n, rot), color, alpha)


def _wave(t: float, period: float, shift: float = 0.0) -> float:
    """0～1 的慢呼吸。"""
    return 0.5 - 0.5 * math.cos(2 * math.pi * (t / period + shift))


def new_year(p: Pen, t: float) -> None:
    """元旦：三朵煙火。每朵一直看得到，只是輪流張大。"""
    for k, (x, y, r, color, n) in enumerate(((-6, -30, 56, GOLD, 12), (-46, 46, 34, PINK, 10), (48, 38, 38, PURPLE, 10))):
        g = 0.78 + 0.22 * _wave(t, 2.4, k / 3)
        for i in range(n):
            a = 2 * math.pi * i / n + 0.2 * k
            c, s = math.cos(a), math.sin(a)
            r0, r1 = r * 0.30 * g, r * 0.78 * g
            p.line(x + c * r0, y + s * r0, x + c * r1, y + s * r1, 2.6, color)
            p.circle(x + c * r * g, y + s * r * g, 4.2, WHITE_WARM if i % 2 else color)
        p.circle(x, y, 5.5, WHITE_WARM)


def spring(p: Pen, t: float) -> None:
    """春節：紅包（封口、金色圓印，沒有字）。"""
    p.box(0, 4, 54, 78, 9, RED)
    p.box(0, -62, 54, 12, 9, RED_DARK)
    p.poly([(-54, -62), (54, -62), (54, -48), (0, -8), (-54, -48)], RED_DARK)
    for side in (-1, 1):
        p.line(side * 52, -47, 0, -8, 2.4, GOLD)
    p.circle(0, -6, 21, GOLD)
    p.box(0, -6, 7, 7, 1.5, RED_DARK)
    p.arc(0, 48, 20, 2.6, 25, 155, GOLD)
    p.arc(0, 62, 20, 2.6, 25, 155, GOLD)
    for k, (x, y) in enumerate(((-72, -44), (74, -14), (-70, 50))):
        p.star(x, y, 15, 4.5, 4, GOLD, 0.35 + 0.65 * _wave(t, 1.8, k / 3))


def lantern(p: Pen, t: float) -> None:
    """元宵：發亮的紅燈籠，流蘇微微擺。"""
    glow = _wave(t, 2.6)
    p.line(0, -98, 0, -70, 2.6, GOLD)
    p.oval(0, -8, 74, 56, RED)
    p.oval(0, -8, 52, 54, (1.0, 0.30 + 0.08 * glow, 0.12))
    p.oval(0, -8, 26, 52, (1.0, 0.55 + 0.15 * glow, 0.22))
    p.box(0, -64, 30, 7, 3, GOLD)
    p.box(0, 48, 30, 7, 3, GOLD)
    sway = 4 * math.sin(2 * math.pi * t / 2.6)
    for x in (-14, 0, 14):
        p.line(x, 56, x + sway, 90, 3, GOLD)


def dragon_boat(p: Pen, t: float) -> None:
    """端午：包好的粽子（粽葉、綁繩），上面有熱氣。"""
    body = [(0, -44), (64, 58), (-64, 58)]
    p.poly(body, LEAF, grow=15)
    p.poly([(0, -44), (64, 58), (14, 58)], LEAF_DARK, grow=9)
    p.poly([(0, -44), (-64, 58), (-30, 58)], LEAF_LIGHT, grow=5)
    p.line(-54, 20, 54, 20, 4.2, STRING)
    p.line(-42, 2, 34, 70, 4.2, STRING)
    p.circle(-20, 21, 8, STRING)
    p.line(-20, 21, -42, 40, 3.2, STRING)
    p.line(-20, 21, -14, 46, 3.2, STRING)
    for k, x in enumerate((-22, 22)):
        a = 0.35 + 0.45 * _wave(t, 2.4, k / 2)
        p.arc(x + 6, -76, 9, 2.8, 90, 270, WHITE_WARM, a)
        p.arc(x + 6, -94 + 0, 9, 2.8, -90, 90, WHITE_WARM, a)


def mid_autumn(p: Pen, t: float) -> None:
    """中秋：滿月和一隻坐著的兔子剪影。"""
    p.circle(0, 0, 90, MOON)
    for x, y, r in ((-52, -34, 15), (-34, -62, 8), (56, 34, 11), (50, -46, 7)):
        p.circle(x, y, r, MOON_SHADE, 0.7)
    c = NIGHT_BROWN
    p.oval(6, 38, 34, 28, c)
    p.circle(-20, 4, 19, c)
    twitch = 3 * math.sin(2 * math.pi * t / 2.2)
    p.line(-22, -10, -30 + twitch, -46, 7, c)
    p.line(-10, -10, -6 + twitch, -48, 7, c)
    p.circle(42, 38, 10, c)
    p.oval(-18, 58, 17, 8, c)
    p.circle(-27, 1, 3.2, MOON)


def halloween(p: Pen, t: float) -> None:
    """萬聖節：笑臉南瓜燈（不兇）。裡面的燭光慢慢亮暗。"""
    p.line(0, -48, 10, -76, 7, LEAF)
    for x, rx in ((-46, 34), (46, 34)):
        p.oval(x, 14, rx, 54, PUMPKIN_DARK)
    for x in (-24, 24):
        p.oval(x, 14, 36, 60, PUMPKIN)
    p.oval(0, 14, 24, 62, (1.0, 0.58, 0.14))
    light = (1.0, 0.86 + 0.08 * _wave(t, 1.7), 0.42)
    for side in (-1, 1):
        x = side * 32
        p.poly([(x - 15, 6), (x + 15, 6), (x, -20)], NIGHT_BROWN, grow=4)
        p.poly([(x - 13, 5), (x + 13, 5), (x, -17)], light, grow=1)
    p.arc(0, 18, 36, 10, 205, 335, NIGHT_BROWN)
    p.arc(0, 18, 36, 6.5, 205, 335, light)
    p.box(0, 48, 7, 6, 1, PUMPKIN)


def christmas(p: Pen, t: float) -> None:
    """聖誕節：聖誕樹（使用者指定的例子），樹頂一顆星，彩球輪流亮。不用紫色：變暗時和綠葉混在一起會變成青色。"""
    p.box(0, 82, 11, 14, 2, BARK)
    for top, bottom, half, color in ((6, 68, 66, LEAF_DARK), (-26, 34, 52, LEAF), (-58, 0, 37, LEAF_LIGHT)):
        p.poly([(0, top), (half, bottom), (-half, bottom)], color, grow=4)
    p.star(0, -72, 21, 9, 5, GOLD)
    balls = ((-16, -8, RED), (14, -20, GOLD), (26, 24, PINK), (-6, 18, GOLD), (-32, 28, WHITE_WARM), (-44, 60, GOLD), (-14, 52, RED), (18, 56, WHITE_WARM), (46, 60, RED))
    for k, (x, y, color) in enumerate(balls):
        p.circle(x, y, 6.5, color, 0.55 + 0.45 * _wave(t, 1.8, (k % 3) / 3))


ICONS = {
    "festive_new_year": new_year,
    "festive_spring": spring,
    "festive_lantern": lantern,
    "festive_dragon_boat": dragon_boat,
    "festive_mid_autumn": mid_autumn,
    "festive_halloween": halloween,
    "festive_christmas": christmas,
}
