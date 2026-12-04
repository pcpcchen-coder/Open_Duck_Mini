"""字型子集：每個固定字串、每個 fixture 畫面上的字都畫得出來，一行不超過 120 px；授權檔在。"""
import re

import pytest

from duck_status_display import glyphs, offline, render
from duck_status_display import texts as T


def test_font_file_is_unifont_hex_with_license():
    t = glyphs.table()
    assert len(t) >= 200
    for ch, data in t.items():
        assert len(data) in (16, 32), hex(ord(ch))
    assert (glyphs.FONT_FILE.parent / "OFL.txt").read_text().count("SIL OPEN FONT LICENSE Version 1.1") == 1
    assert "GNU Unifont 17.0.05" in glyphs.FONT_FILE.read_text().splitlines()[0]


def test_every_fixed_string_has_glyphs_and_fits():
    for s in T.all_fixed_strings():
        assert not glyphs.missing(s), (s, glyphs.missing(s))
    assert not glyphs.missing(T.ASCII + T.EXTRA)
    assert glyphs.width("A") == 8 and glyphs.width("鴨" if "鴨" in glyphs.table() else "電") == 16


def test_every_rendered_line_fits_without_truncation():
    for name, pages in offline.fixture_screens():
        for page, screen in pages:
            for line in screen.lines:
                assert glyphs.text_width(line) <= render.MAX_TEXT_W, (name, page, line)
            assert glyphs.text_width(screen.title) + glyphs.text_width(screen.right) + 8 <= render.MAX_TEXT_W


@pytest.mark.parametrize("ip", ["255.255.255.255", "192.168.100.200"])
def test_longest_ip_and_numbers_fit(ip):
    assert glyphs.text_width(ip) <= render.MAX_TEXT_W
    assert glyphs.text_width("WiFi -100dBm") <= render.MAX_TEXT_W
    assert glyphs.text_width("舵機 12.6V 正常") <= render.MAX_TEXT_W
    assert glyphs.text_width("舵機 100°C 過高") <= render.MAX_TEXT_W


def test_missing_glyph_raises():
    with pytest.raises(glyphs.MissingGlyph):
        glyphs.width("龘")
