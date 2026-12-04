"""離線畫面圖：repo 裡的 images/pages.png 要和程式產生的一樣（改了畫面記得重新產生）。"""
from pathlib import Path

from PIL import Image, ImageChops

from duck_status_display import offline
from duck_status_display.__main__ import main

SHEET = Path(__file__).resolve().parents[1] / "images" / "pages.png"


def test_committed_sheet_matches_generator():
    assert SHEET.exists(), "缺少 images/pages.png：python -m duck_status_display --sheet images/pages.png"
    fresh = offline.contact_sheet()
    committed = Image.open(SHEET).convert("L")
    assert committed.size == fresh.size
    assert ImageChops.difference(committed, fresh).getbbox() is None, "畫面改了：重新產生 images/pages.png"


def test_render_dir_writes_one_png_per_screen(tmp_path):
    assert main(["--render-dir", str(tmp_path)]) == 0
    files = sorted(p.name for p in tmp_path.glob("*.png"))
    expected = sum(len(p) for _, p in offline.fixture_screens())
    assert len(files) == expected and "normal__power.png" in files and "estop__alert.png" in files
    img = Image.open(tmp_path / "normal__power.png")
    assert img.size == (512, 256)
