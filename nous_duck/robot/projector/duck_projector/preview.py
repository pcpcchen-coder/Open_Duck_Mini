"""產生預覽圖：平的畫面、送到 HDMI 的畫面、照到地上的樣子（**模擬**，不是實拍）。

    python -m duck_projector.preview --out docs/img
"""
from __future__ import annotations

import argparse
import base64
import io
import time
from pathlib import Path

from .content import parse
from .floor_sim import tuned_settings, view
from .render import _font, compose, draw_card, draw_test, flat
from .settings import Settings

PANEL = (1280, 960)
BG, FG = (32, 34, 38), (225, 228, 232)
CARDS = (
    {"kind": "card", "title": "晚餐", "lines": ["六點半"], "icon": "clock"},
    {"kind": "card", "title": "明天天氣", "lines": ["下雨 18～22 度", "記得帶傘"], "icon": "rain"},
    {"kind": "card", "lines": ["門口有包裹"], "icon": "info"},
    {"kind": "card", "title": "Nous", "lines": ["Meeting at 3 pm", "Room 2"], "icon": "check"},
)


def sample_jpeg() -> bytes:
    """合成的示範圖片（fixture，不是照片）。"""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (640, 480), (120, 190, 235))
    d = ImageDraw.Draw(img)
    d.rectangle((0, 330, 640, 480), fill=(96, 160, 90))
    d.ellipse((470, 50, 570, 150), fill=(255, 220, 90))
    d.polygon([(80, 330), (230, 130), (380, 330)], fill=(120, 110, 130))
    d.polygon([(280, 330), (400, 190), (520, 330)], fill=(150, 140, 160))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return buf.getvalue()


def label(img, text: str, height: int | None = None):
    from PIL import Image, ImageDraw

    if height:
        img = img.resize((round(img.width * height / img.height), height), Image.Resampling.LANCZOS)
    f = _font(20)
    out = Image.new("RGB", (max(img.width, round(f.getlength(text))) + 24, img.height + 46), BG)
    ImageDraw.Draw(out).text((12, 8), text, font=f, fill=FG)
    out.paste(img, (12, 38))
    return out


def row(imgs):
    from PIL import Image

    out = Image.new("RGB", (sum(i.width for i in imgs), max(i.height for i in imgs)), BG)
    x = 0
    for i in imgs:
        out.paste(i, (x, 0))
        x += i.width
    return out


def column(imgs):
    from PIL import Image

    out = Image.new("RGB", (max(i.width for i in imgs), sum(i.height for i in imgs)), BG)
    y = 0
    for i in imgs:
        out.paste(i, (0, y))
        y += i.height
    return out


def cards():
    wide = row([label(draw_card(parse(c), (640, 480), "dark"), "暗底", 260) for c in CARDS[:3]])
    light = row([label(draw_card(parse(c), (640, 480), "light"), "亮底", 260) for c in (CARDS[1], CARDS[3])] + [label(draw_test((640, 480), "dark"), "測試圖", 260)])
    return column([wide, light])


def floor():
    raw = Settings(rotation=90)
    ok = tuned_settings(PANEL)
    side = tuned_settings(PANEL, rotation=0)
    img = parse({"kind": "image", "jpeg_b64": base64.b64encode(sample_jpeg()).decode()})
    cells = [
        (parse({"kind": "test"}), raw, "沒修梯形"), (parse({"kind": "test"}), ok, "修好梯形"),
        (parse(CARDS[1]), ok, "卡片，直的"), (parse(CARDS[1]), side, "卡片，轉 90 度"), (img, ok, "圖片，直的"),
    ]
    return column([label(row([label(view(compose(c, s, PANEL)), t) for c, s, t in cells]), "模擬：從上面看地面，下方靠近鴨子。藍線是光照得到的範圍。沒有模擬對焦與亮度")])


def hdmi():
    c, s = parse(CARDS[1]), tuned_settings(PANEL)
    f = flat(c, s, PANEL)
    return row([label(f.rotate(90, expand=True), "平的畫面", 420), label(compose(c, s, PANEL), "送到 HDMI 的畫面（已轉方向、已做梯形）", 420)])


def bench(n: int = 3) -> str:
    out = []
    for name, c in (("卡片", parse(CARDS[1])), ("測試圖", parse({"kind": "test"}))):
        t = time.perf_counter()
        for _ in range(n):
            compose(c, tuned_settings(PANEL), PANEL)
        out.append(f"{name} {(time.perf_counter() - t) / n * 1000:.0f} ms")
    return "、".join(out)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--bench", action="store_true", help="量畫一張要多久（這台電腦，不是 Pi）")
    a = p.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    for name, img in (("cards", cards()), ("floor-sim", floor()), ("hdmi", hdmi())):
        img.save(a.out / f"{name}.png", optimize=True)
        print(a.out / f"{name}.png", img.size)
    if a.bench:
        print(bench())


if __name__ == "__main__":
    main()
