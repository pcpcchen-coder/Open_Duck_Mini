"""離線產生畫面圖（不碰硬體）：每個 fixture 的 4 頁＋插播／走路畫面。畫面圖是 **fixture 的假資料**，不是實機讀值。

    python -m duck_status_display --render-dir out/     # 一頁一個 PNG
    python -m duck_status_display --sheet images/pages.png   # 全部拼成一張（README 用，進版控）
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image

from . import fixtures, glyphs, model
from . import texts as T
from .render import HEIGHT, WIDTH, Screen, render, save_png, shift_at
from .scheduler import DEFAULTS, Scheduler


def fixture_screens() -> list[tuple[str, list[tuple[str, Screen]]]]:
    """[(fixture 名稱, [(頁, 畫面), ...]), ...]。每列：4 頁輪播＋（有的話）插播或走路時的畫面。"""
    cfg = dict(DEFAULTS)
    rows = []
    snaps = fixtures.snapshots()
    for name, snap in snaps.items():
        pages = [(page, Screen(T.PAGE_TITLES[page], tuple(model.page_lines(page, snap, True)), right=f"{i + 1}/{len(model.PAGES)}"))
                 for i, page in enumerate(model.PAGES)]
        d = Scheduler(clock=lambda: 0.0).decide(snap, cfg)
        if d.why == "alert":
            pages.append(("alert", d.screen))
        if d.why == "moving":
            notice = Scheduler(clock=lambda: 0.0).decide(snap, {**cfg, "status_display.while_moving": "notice"})
            pages.append(("notice", notice.screen))
        rows.append((name, pages))
    rows.append(("show_ip_off", [("net", Screen(T.PAGE_TITLES["net"], tuple(model.page_lines("net", snaps["normal"], False)), right="3/4"))]))
    rows.append(("test_pattern", [("test", Screen(T.TEST_TITLE, T.TEST_LINES, border=True))]))
    return rows


def render_fixtures(out_dir: Path, scale: int = 4) -> list[Path]:
    written = []
    for name, pages in fixture_screens():
        for page, screen in pages:
            path = out_dir / f"{name}__{page}.png"
            save_png(render(screen, shift_at(fixtures.WALL)), path, scale)
            written.append(path)
    return written


def contact_sheet(scale: int = 2, gap: int = 8) -> Image.Image:
    rows = fixture_screens()
    cols = max(len(p) for _, p in rows)
    cw, ch = WIDTH * scale, HEIGHT * scale
    label_h = glyphs.HEIGHT + 4
    sheet = Image.new("L", (gap + cols * (cw + gap), gap + len(rows) * (label_h + ch + gap)), 96)
    for r, (name, pages) in enumerate(rows):
        y = gap + r * (label_h + ch + gap)
        strip = Image.new("1", (glyphs.text_width(name), glyphs.HEIGHT), 0)
        glyphs.draw(strip, 0, 0, name)
        sheet.paste(255, (gap, y), strip)
        for c, (_, screen) in enumerate(pages):
            img = render(screen, shift_at(fixtures.WALL)).convert("L").resize((cw, ch), Image.NEAREST)
            sheet.paste(img, (gap + c * (cw + gap), y + label_h))
    return sheet
