"""把一個畫面（標題＋3 行）畫成 128×64 單色圖。只用 Pillow，不碰硬體（ADR-0025 §2.9）。

版面：4 行 × 16 px＝64 px。左右各留 `MARGIN` px，整個畫面可以左右位移 ±2 px 防烙印（§2.7），不會切到字。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from . import glyphs

WIDTH, HEIGHT = 128, 64
MARGIN = 4
LINE_H = glyphs.HEIGHT
#: 每 SHIFT_PERIOD_S 秒換下一個位移量（px）
SHIFT_SEQ = (0, 1, 2, 1, 0, -1, -2, -1)
SHIFT_PERIOD_S = 60
MAX_TEXT_W = WIDTH - 2 * MARGIN


@dataclass(frozen=True)
class Screen:
    title: str
    lines: tuple[str, ...] = ()
    right: str = ""  # 標題列右邊的小字（頁碼）
    inverted: bool = False  # 標題反白（插播）
    border: bool = False  # 外框（測試畫面：四邊都看得到才代表晶片選對、沒有偏移）

    def texts(self) -> list[str]:
        return [self.title, self.right, *self.lines]


def shift_at(wall: float) -> int:
    return SHIFT_SEQ[int(wall // SHIFT_PERIOD_S) % len(SHIFT_SEQ)]


def fit(text: str, limit: int = MAX_TEXT_W) -> str:
    """超出寬度就從後面截掉（不應該發生，測試會檢查固定字串都放得下）。"""
    while text and glyphs.text_width(text) > limit:
        text = text[:-1]
    return text


def render(screen: Screen, shift: int = 0) -> Image.Image:
    img = Image.new("1", (WIDTH, HEIGHT), 0)
    if screen.border:
        for x in range(WIDTH):
            img.putpixel((x, 0), 1)
            img.putpixel((x, HEIGHT - 1), 1)
        for y in range(HEIGHT):
            img.putpixel((0, y), 1)
            img.putpixel((WIDTH - 1, y), 1)
        shift = 0
    x0 = MARGIN + shift
    right = fit(screen.right, MAX_TEXT_W // 2)
    title = fit(screen.title, MAX_TEXT_W - glyphs.text_width(right) - (8 if right else 0))
    if screen.inverted:
        img.paste(1, (max(0, x0 - 2), 0, min(WIDTH, WIDTH - MARGIN + shift + 2), LINE_H))
    glyphs.draw(img, x0, 0, title, fill=0 if screen.inverted else 1)
    if right:
        glyphs.draw(img, WIDTH - MARGIN + shift - glyphs.text_width(right), 0, right, fill=0 if screen.inverted else 1)
    for i, line in enumerate(screen.lines[:3]):
        glyphs.draw(img, x0, LINE_H * (i + 1), fit(line))
    return img


def save_png(img: Image.Image, path: Path, scale: int = 4) -> None:
    """離線檢查用：放大、白字黑底，像實際的白色 OLED。"""
    big = img.convert("L").resize((img.width * scale, img.height * scale), Image.NEAREST)
    path.parent.mkdir(parents=True, exist_ok=True)
    big.save(path, optimize=True)
