"""模擬（mock）：面板上的畫面斜斜照到地上會變成什麼樣子。只給預覽圖與測試用。

針孔模型，幾何是 `hardware/dome_shell/projector` 的**估計值**。沒有模擬對焦、亮度、鏡頭變形。
投影機直立：面板的右邊朝遠處，面板的下邊朝右（站在鴨子後面看）。
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .settings import Settings
from .warp import apply, inverse, mul, scale


@dataclass(frozen=True)
class Floor:
    lens_h: float = 0.1913  # 鏡頭離地（m），取自 dome_shell/projector/envelope.json
    tilt_deg: float = 35.0
    throw: float = 1.4  # 距離 ÷ 長邊
    short: float = 0.75  # 短邊 ÷ 長邊

    def matrix(self):
        """面板（0～1）→ 地面（公尺；x 往右、y 往前）。"""
        s, c, h = math.sin(math.radians(self.tilt_deg)), math.cos(math.radians(self.tilt_deg)), self.lens_h
        a, b = 1 / self.throw, self.short / self.throw
        # 光線 = 前方 + 上方·a(px−½) + 右方·b(py−½)；打到地面的距離 = h ÷ 往下的分量
        down = (-c * a, 0.0, s + c * a / 2)
        return ((0.0, h * b, -h * b / 2), (h * s * a, 0.0, h * (c - s * a / 2)), down)

    def tuned(self, panel: tuple[int, int]) -> dict:
        """這個幾何下應該調到的梯形與長寬比（模擬裡的正確答案，不是實機的設定值）。"""
        m = self.matrix()
        near, far = apply(m, 0, 1)[0] - apply(m, 0, 0)[0], apply(m, 1, 1)[0] - apply(m, 1, 0)[0]
        length = apply(m, 1, 0.5)[1] - apply(m, 0, 0.5)[1]
        return {"keystone_h": round((1 - near / far) * 100, 1), "aspect": round((near / length) * panel[0] / panel[1], 3)}


def view(panel_img, floor: Floor = Floor(), px_per_m: int = 900, outline: bool = True):
    """從正上方看地面，遠處在上。外框線是光照得到的範圍。"""
    from PIL import Image, ImageDraw

    m = floor.matrix()
    pts = [apply(m, *p) for p in ((0, 0), (1, 0), (1, 1), (0, 1))]
    margin = 0.03
    x0, y1 = min(p[0] for p in pts) - margin, max(p[1] for p in pts) + margin
    size = (round((max(p[0] for p in pts) + margin - x0) * px_per_m), round((y1 - min(p[1] for p in pts) + margin) * px_per_m))
    to_floor = ((1 / px_per_m, 0.0, x0), (0.0, -1 / px_per_m, y1), (0.0, 0.0, 1.0))
    inv = mul(scale(panel_img.width, panel_img.height), mul(inverse(m), to_floor))
    out = panel_img.transform(size, Image.Transform.PERSPECTIVE, [v / inv[2][2] for r in inv for v in r][:8], Image.Resampling.BICUBIC, fillcolor=(70, 66, 60))
    if outline:
        poly = [((x - x0) * px_per_m, (y1 - y) * px_per_m) for x, y in pts]
        ImageDraw.Draw(out).line([*poly, poly[0]], fill=(120, 170, 220), width=2)
    return out


def tuned_settings(panel: tuple[int, int], floor: Floor = Floor(), **kw) -> Settings:
    return Settings(**{**floor.tuned(panel), "rotation": 90, **kw})
