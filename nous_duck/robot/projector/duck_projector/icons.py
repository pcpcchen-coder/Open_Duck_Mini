"""卡片用的簡單圖示：只用基本形狀，粗線條，糊一點也認得出來。每個函式畫在 (0,0)～(1,1) 裡。"""
from __future__ import annotations

import math


class Pen:
    """把 0～1 的座標換成像素。"""

    def __init__(self, draw, x: float, y: float, size: float, color, back):
        self.d, self.x, self.y, self.s, self.color, self.back = draw, x, y, size, color, back

    def pt(self, px, py):
        return self.x + px * self.s, self.y + py * self.s

    def line(self, *pts, w=0.1):
        p = [self.pt(*q) for q in pts]
        width = max(1, round(w * self.s))
        self.d.line(p, fill=self.color, width=width, joint="curve")
        for q in (p[0], p[-1]):  # 圓頭
            self.d.ellipse((q[0] - width / 2, q[1] - width / 2, q[0] + width / 2, q[1] + width / 2), fill=self.color)

    def dot(self, cx, cy, r, back=False):
        a, b = self.pt(cx - r, cy - r), self.pt(cx + r, cy + r)
        self.d.ellipse((*a, *b), fill=self.back if back else self.color)

    def ring(self, cx, cy, r, w=0.1):
        self.dot(cx, cy, r)
        self.dot(cx, cy, r - w, back=True)

    def poly(self, *pts):
        self.d.polygon([self.pt(*q) for q in pts], fill=self.color)


def _info(p):
    p.ring(0.5, 0.5, 0.48)
    p.dot(0.5, 0.27, 0.07)
    p.line((0.5, 0.45), (0.5, 0.73), w=0.12)


def _check(p):
    p.line((0.12, 0.55), (0.4, 0.82), (0.9, 0.2), w=0.15)


def _warning(p):
    p.line((0.5, 0.1), (0.94, 0.88), (0.06, 0.88), (0.5, 0.1))
    p.line((0.5, 0.38), (0.5, 0.6), w=0.1)
    p.dot(0.5, 0.75, 0.06)


def _clock(p):
    p.ring(0.5, 0.5, 0.48)
    p.line((0.5, 0.22), (0.5, 0.5), (0.7, 0.62), w=0.09)


def _heart(p):
    pts = []
    for i in range(80):
        t = math.tau * i / 80
        x = 16 * math.sin(t) ** 3
        y = 13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t)
        pts.append((0.5 + x / 35, 0.46 - y / 35))
    p.poly(*pts)


def _sun(p):
    p.dot(0.5, 0.5, 0.22)
    for i in range(8):
        c, s = math.cos(math.tau * i / 8), math.sin(math.tau * i / 8)
        p.line((0.5 + 0.32 * c, 0.5 + 0.32 * s), (0.5 + 0.45 * c, 0.5 + 0.45 * s), w=0.08)


def _rain(p):
    p.dot(0.3, 0.42, 0.2)
    p.dot(0.55, 0.32, 0.25)
    p.dot(0.77, 0.45, 0.17)
    p.line((0.3, 0.53), (0.77, 0.53), w=0.18)
    for x in (0.3, 0.52, 0.74):
        p.line((x, 0.74), (x - 0.07, 0.92), w=0.07)


def _arrow(p):
    p.line((0.5, 0.9), (0.5, 0.14), w=0.13)
    p.line((0.18, 0.44), (0.5, 0.12), (0.82, 0.44), w=0.13)


ICONS = {"info": _info, "check": _check, "warning": _warning, "clock": _clock, "heart": _heart, "sun": _sun, "rain": _rain, "arrow": _arrow}


def draw_icon(draw, name: str, x: float, y: float, size: float, color, back) -> None:
    ICONS[name](Pen(draw, x, y, size, color, back))
