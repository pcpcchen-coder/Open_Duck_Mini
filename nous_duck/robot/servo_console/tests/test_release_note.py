"""「結束調校」旁邊的提醒：還給 duckd 後頭可能會自己抬起來，手請離開頭部。

原始版與履帶版是同一份頁面原始碼打包的兩個檔案，這裡只讀原始碼核對文字在、位置在按鈕旁、只在調校中顯示。
畫面實際長相要用瀏覽器看，這個測試不涵蓋。
"""
from __future__ import annotations

import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[3] / "assembly_viewer/web"
PAGE = WEB / "src/console/index.html"
MAIN = WEB / "src/console/main.ts"


def test_note_is_right_after_the_button():
    html = PAGE.read_text(encoding="utf-8")
    m = re.search(r'<button[^>]*id="btn-connect"[^>]*>[^<]*</button>\s*<span id="release-note"[^>]*\bhidden>([^<]*)</span>', html)
    assert m, "「結束調校」按鈕後面找不到提醒，或預設不是隱藏"
    assert "頭可能會自己抬起來" in m.group(1) and "手請離開頭部" in m.group(1)


def test_note_shows_only_while_tuning_with_duckd():
    src = MAIN.read_text(encoding="utf-8")
    assert '$("#release-note").hidden = !(s.connected && h?.enabled);' in src


def test_both_pages_are_built_from_this_source():
    build = (WEB / "build_console.mjs").read_text(encoding="utf-8")
    assert "duck_console_tracks" in build and build.count("index.html") == 1
