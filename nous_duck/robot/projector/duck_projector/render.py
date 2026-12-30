"""畫出三種內容：大字卡片、單張圖片、測試圖。"""
from __future__ import annotations

import io
import logging
import os
from functools import lru_cache
from pathlib import Path

from .content import Content, ContentError
from .icons import draw_icon
from .settings import Settings
from .warp import canvas_size, warp

log = logging.getLogger("duck_projector")

THEMES = {"dark": ((0, 0, 0), (255, 255, 255), (255, 208, 96)), "light": ((255, 255, 255), (0, 0, 0), (150, 70, 0))}  # 底、字、標題與圖示
FONTS = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "/System/Library/Fonts/PingFang.ttc", "/System/Library/Fonts/STHeiti Medium.ttc",
)
PROBES = ("\U0010ffff", "\ufffe", "\U0004ffff")  # 永遠不會有定義的碼位：畫出來一定是字型的缺字方框
LINE_H = 1.25
TITLE_X = 1.35  # 標題字比內文大多少


def find_font() -> str | None:
    """中文字型的路徑；`DUCK_PROJECTOR_FONT` 可以指定。找不到就是 None，不用缺字的字型硬畫。"""
    return next((f for f in (os.environ.get("DUCK_PROJECTOR_FONT"), *FONTS) if f and Path(f).is_file()), None)


def _font(size: float):
    path = find_font()
    if path is None:
        raise RuntimeError("no CJK font")
    return _load(path, max(1, round(size)))


def _load(path: str, size: int):
    from PIL import ImageFont

    index = 3 if "NotoSansCJK" in path else 0  # Noto CJK 的 .ttc：0 日、1 韓、2 簡、3 繁
    return ImageFont.truetype(path, size, index=index)


@lru_cache(maxsize=2)
def _font_at(path: str, size: int):
    return _load(path, size)


@lru_cache(maxsize=2048)
def _picture(path: str, ch: str):
    f = _font_at(path, 64)
    mask, offset = f.getmask2(ch, mode="L")
    return mask.size, offset, f.getlength(ch), bytes(mask)


def can_check(path: str) -> bool:
    """這個字型的缺字方框能不能拿來比對：幾個沒定義的碼位要畫成同一個、不是空白的圖。"""
    boxes = {_picture(path, c) for c in PROBES}
    return len(boxes) == 1 and any(next(iter(boxes))[3])


def font_problem() -> str | None:
    """不能畫的原因：沒裝 Pillow、沒有中文字型，或查不出缺字（不用猜的）。"""
    try:
        import PIL.ImageFont  # noqa: F401, PLC0415
    except ImportError:
        return "renderer_missing"
    path = find_font()
    if path is None:
        return "font_missing"
    if not can_check(path):
        log.error("這個字型查不出缺字，不能用：%s", path)
        return "font_missing"
    return None


def check_text(c: Content) -> None:
    """有字型畫不出來的字就拒收（不刪字、不畫成方框）。空白以外畫出來是空的也算。"""
    path = find_font()
    box = _picture(path, PROBES[0])
    for where, text in (("title", c.title), ("lines", "".join(c.lines))):
        for ch in set(text) - {" "}:
            pic = _picture(path, ch)
            if pic == box or not (ch.isspace() or any(pic[3])):
                raise ContentError("unsupported_char", where)


def wrap(text: str, font, width: float) -> list[str]:
    """照寬度斷行：英文數字盡量整個字一起換行，放不下才拆。"""
    words: list[str] = []
    for ch in text:
        if words and ch.isascii() and ch != " " and words[-1][-1].isascii() and words[-1][-1] != " ":
            words[-1] += ch
        else:
            words.append(ch)
    rows, cur = [], ""
    for word in words:
        for part in ([word] if font.getlength(word) <= width else word):
            if cur and font.getlength(cur + part) > width:
                rows.append(cur.rstrip())
                cur = ""
            cur += part if cur or part != " " else ""
    return rows + ([cur.rstrip()] if cur.strip() else [])


def _layout(c: Content, size: float, width: float):
    """某個字級下的每一列：(文字, 字型, 是不是標題)。"""
    title, body = _font(size * TITLE_X), _font(size)
    return [(t, title, True) for t in wrap(c.title, title, width)] + [(t, body, False) for ln in c.lines for t in wrap(ln, body, width)]


def _height(rows) -> float:
    return sum(f.size * LINE_H for _, f, _ in rows)


def _fits(rows, width: float, height: float) -> bool:
    return _height(rows) <= height and max(f.getlength(t) for t, f, _ in rows) <= width


def _orphan(c: Content, rows) -> bool:
    """有沒有一行只剩一個字（原本就只有一個字的不算）。"""
    return any(len(t) == 1 and t not in (c.title, *c.lines) for t, _, _ in rows)


def draw_card(c: Content, size: tuple[int, int], theme: str):
    """字盡量大：從大到小找第一個放得下的字級。直的畫面圖示在上，橫的在左。"""
    from PIL import Image, ImageDraw

    back, ink, accent = THEMES[theme]
    w, h = size
    img = Image.new("RGB", size, back)
    d = ImageDraw.Draw(img)
    pad = min(w, h) * 0.06
    bw, bh = w - 2 * pad, h - 2 * pad
    icon = 0.0
    if c.icon:
        if w >= h * 1.2:
            icon = min(bh, bw * 0.28)
            bw -= icon + pad
        else:
            icon = min(bw * 0.6, bh * 0.25)
            bh -= icon + pad
    fs = min(bh, bw)
    rows = _layout(c, fs, bw)
    while not _fits(rows, bw, bh) and fs >= 8:
        fs *= 0.94
        rows = _layout(c, fs, bw)
    for k in range(1, 5):  # 有一行只剩一個字時，稍微縮小看能不能收回去
        if not _orphan(c, rows):
            break
        smaller = _layout(c, fs * 0.94**k, bw)
        if not _orphan(c, smaller):
            rows = smaller
    text_h, text_w = _height(rows), max(f.getlength(t) for t, f, _ in rows)
    if c.icon and w < h * 1.2:
        top = (h - (icon + pad + text_h)) / 2
        draw_icon(d, c.icon, (w - icon) / 2, top, icon, accent, back)
        cx, y = w / 2, top + icon + pad
    elif c.icon:  # 圖示和字當成一組置中
        icon = min(icon, text_h)
        left = (w - (icon + pad + text_w)) / 2
        draw_icon(d, c.icon, left, (h - icon) / 2, icon, accent, back)
        cx, y = left + icon + pad + text_w / 2, (h - text_h) / 2
    else:
        cx, y = w / 2, (h - text_h) / 2
    for text, font, is_title in rows:
        d.text((cx, y + font.size * LINE_H / 2), text, font=font, fill=accent if is_title else ink, anchor="mm")
        y += font.size * LINE_H
    return img


def draw_image(c: Content, size: tuple[int, int], theme: str):
    """整張放進去、不裁切、比例不變。"""
    from PIL import Image, ImageOps

    img = Image.new("RGB", size, THEMES[theme][0])
    with Image.open(io.BytesIO(c.jpeg), formats=("JPEG",)) as src:
        pic = ImageOps.contain(ImageOps.exif_transpose(src).convert("RGB"), size, Image.Resampling.LANCZOS)
    img.paste(pic, ((size[0] - pic.width) // 2, (size[1] - pic.height) // 2))
    return img


def draw_test(size: tuple[int, int], theme: str):
    """測試圖：方格、圓、四邊的框、上下左右、大小不同的字。圓是圓的、方格一樣大，就是調好了。"""
    from PIL import Image, ImageDraw

    back, ink, accent = THEMES[theme]
    w, h = size
    img = Image.new("RGB", size, back)
    d = ImageDraw.Draw(img)
    short = min(w, h)
    step, line = short / 6, max(2, round(short / 160))
    grey = tuple((a + b) // 2 for a, b in zip(back, ink))
    for i in range(-int(w / step), int(w / step) + 1):
        d.line((w / 2 + i * step, 0, w / 2 + i * step, h), fill=grey, width=line)
    for i in range(-int(h / step), int(h / step) + 1):
        d.line((0, h / 2 + i * step, w, h / 2 + i * step), fill=grey, width=line)
    d.rectangle((0, 0, w - 1, h - 1), outline=accent, width=line * 3)
    n = max(1, int(max(w, h) / (short * 0.95)))
    for i in range(n):  # 長的畫面沿長邊多放幾個圓，近的和遠的都看得到
        off = (i - (n - 1) / 2) * max(w, h) / n
        cx, cy = (w / 2 + off, h / 2) if w >= h else (w / 2, h / 2 + off)
        r = short * 0.4
        d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=ink, width=line * 3)
        for k, fs in enumerate((0.2, 0.11, 0.06)):
            d.text((cx, cy + (-0.13, 0.06, 0.18)[k] * short), "投影", font=_font(short * fs), fill=ink, anchor="mm", stroke_width=line * 2, stroke_fill=back)
    f = _font(short * 0.1)
    for t, xy in {"上": (w / 2, f.size * 0.8), "下": (w / 2, h - f.size * 0.8), "左": (f.size * 0.8, h / 2), "右": (w - f.size * 0.8, h / 2)}.items():
        d.text(xy, t, font=f, fill=accent, anchor="mm", stroke_width=line * 2, stroke_fill=back)
    return img


def flat(c: Content, s: Settings, panel: tuple[int, int]):
    """平的畫面，方向已經轉好、還沒做梯形。"""
    w, h = canvas_size(panel, s.aspect)
    size = (h, w) if s.rotation in (90, 270) else (w, h)
    img = draw_card(c, size, s.theme) if c.kind == "card" else draw_image(c, size, s.theme) if c.kind == "image" else draw_test(size, s.theme)
    return img.rotate(-s.rotation, expand=True) if s.rotation else img  # 順時針


def compose(c: Content, s: Settings, panel: tuple[int, int]):
    """要送到 HDMI 的整張圖。"""
    return warp(flat(c, s, panel), panel, s)
