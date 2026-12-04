"""16 px 點陣字（GNU Unifont 子集，SIL OFL 1.1）：半形 8×16、全形 16×16。

字型檔是文字格式（`font/glyphs.hex`，每行 `碼位:點陣`），每一列 1 或 2 個位元組、最高位元在左，
和 Pillow 的單色圖（mode "1"）原始格式一樣，所以直接 `Image.frombytes`。
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from PIL import Image

HEIGHT = 16
FONT_FILE = Path(__file__).with_name("font") / "glyphs.hex"


class MissingGlyph(KeyError):
    """字型子集裡沒有這個字（要改 texts.py 並重新產生子集）。"""


@lru_cache(maxsize=1)
def table() -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for line in FONT_FILE.read_text(encoding="ascii").splitlines():
        if not line or line.startswith("#"):
            continue
        code, _, bits = line.partition(":")
        out[chr(int(code, 16))] = bytes.fromhex(bits)
    return out


def width(ch: str) -> int:
    try:
        data = table()[ch]
    except KeyError:
        raise MissingGlyph(ch) from None
    return 8 if len(data) == HEIGHT else 16


def text_width(text: str) -> int:
    return sum(width(c) for c in text)


def missing(text: str) -> set[str]:
    t = table()
    return {c for c in text if c not in t}


@lru_cache(maxsize=512)
def glyph(ch: str) -> Image.Image:
    data = table().get(ch)
    if data is None:
        raise MissingGlyph(ch)
    return Image.frombytes("1", (width(ch), HEIGHT), data)


def draw(img: Image.Image, x: int, y: int, text: str, fill: int = 1) -> int:
    """在 img（mode "1"）的 (x, y) 畫一行字，回傳畫完的 x。fill=0 時畫黑字（反白標題用）。"""
    for ch in text:
        g = glyph(ch)
        if fill:
            img.paste(1, (x, y), g)
        else:
            img.paste(0, (x, y), g)
        x += g.width
    return x
