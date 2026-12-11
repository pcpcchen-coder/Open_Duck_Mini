"""build_devlog.py 的單元測試。驗證層級：單元測試（用 repo 本身的 git 歷史）。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import build_devlog as b  # noqa: E402

REPO = Path(
    subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=HERE, capture_output=True, text=True, check=True
    ).stdout.strip()
)


@pytest.mark.parametrize(
    "title,expected",
    [
        ("feat(hardware): 鴨掌零件", ("feat", "hardware", "鴨掌零件")),
        ("docs: 交接文件", ("docs", "", "交接文件")),
        ("fix(duckd)!: 改介面", ("fix", "duckd", "改介面")),
        ("Merge branch 'x'", ("other", "", "Merge branch 'x'")),
        ("wip(x): 不認得的類型", ("other", "x", "不認得的類型")),
    ],
)
def test_parse_conventional(title, expected):
    assert b.parse_conventional(title) == expected


def test_primary_module_prefers_code_over_docs():
    files = [
        "nous_duck/docs/validation/a.md",
        "nous_duck/docs/validation/b.md",
        "nous_duck/robot/eyes/eyes.py",
    ]
    assert b.primary_module(files) == "eyes"
    assert b.primary_module(["nous_duck/docs/adr/ADR-0001.md"]) == "docs"
    assert b.primary_module(["mini_bdx/x.py"]) == "docs"  # 不認得的路徑不會讓程式出錯


def test_classify_specific_before_generic():
    assert b.classify_path("nous_duck/robot/settings/app.py") == "settings"
    assert b.classify_path("nous_duck/robot/tracks/x.py") == "hardware"
    assert b.classify_path("nous_duck/robot/duckd/x.py") == "body"
    assert b.classify_path(".github/workflows/nous-duck-ci.yml") == "tools"


def test_find_line_only_reads_field_lines():
    text = "# 標題\n## 目前狀態（2026-11-29）\n- 狀態：**草案**（2026-11-12）\n"
    assert b.find_line(text, "狀態") == "草案（2026-11-12）"
    assert b.find_line("## 狀態說明\n沒有欄位", "狀態") == ""


def test_md_to_html_links_tables_and_escaping():
    md = (
        "# 標題\n\n"
        "文字 <script>alert(1)</script> 與 `a<b` 和 [紀錄](../../validation/x.md#s2)。\n\n"
        "| 甲 | 乙 |\n|---|---|\n| 1 | **2** |\n\n"
        "- [外部](https://example.com)\n- [自己](../index.html#rebuild)\n"
    )
    out = b.md_to_html(md, "nous_duck/docs/devlog/daily/2026-12-10.md")
    assert "<script>" not in out
    assert "&lt;script&gt;" in out
    assert "<code>a&lt;b</code>" in out
    assert 'href="repo:nous_duck/docs/validation/x.md#s2"' in out
    assert 'href="https://example.com"' in out
    assert 'href="#rebuild"' in out
    assert "<table" in out and "<strong>2</strong>" in out


def test_render_keeps_data_inside_script():
    data = {"x": "</script><b>"}
    out = b.render(data)
    assert "</script><b>" not in out
    start = out.index('<script id="devlog-data" type="application/json">') + len(
        '<script id="devlog-data" type="application/json">'
    )
    payload = out[start : out.index("</script>", start)]
    assert json.loads(payload) == data


def test_rebuild_path_shape():
    data = json.loads((REPO / b.DEVLOG_DIR / "rebuild_path.json").read_text(encoding="utf-8"))
    ids = [s["id"] for s in data["stages"]]
    assert len(ids) == len(set(ids))
    for s in data["stages"]:
        assert {"id", "title", "goal", "steps", "docs", "paths", "check"} <= s.keys()
        assert s["docs"] and s["paths"]
    dates = [m["date"] for m in data["milestones"]]
    assert dates == sorted(dates)


def test_build_from_repo_history():
    """用目前的 git 歷史實際產生一次：引用的檔案都要存在，不輸出作者資訊。"""
    data, missing = b.build_data(REPO, "HEAD")
    assert missing == []
    prs = [e for e in data["entries"] if e["kind"] == "pr"]
    assert prs, "至少要讀到一個 PR 合併"
    assert all(e["date"] >= b.FORK_START for e in data["entries"])
    assert all(e["module"] in b.MODULE_LABELS for e in data["entries"])
    html = b.render(data)
    assert "@" not in json.dumps([e["branch"] for e in data["entries"]])
    assert "devlog-data" in html and "/*__DEVLOG_DATA__*/" not in html


def test_collect_social_reads_fb_tables(tmp_path):
    daily = tmp_path / b.DEVLOG_DIR / "daily"
    daily.mkdir(parents=True)
    (daily / "2026-12-10.md").write_text(
        "# x\n\n## 卡在哪裡\n\n| 2026-01-01 10:00 | 不是 FB 表格 | x | [連結](https://facebook.com/a/) |\n\n"
        "## FB 發文對照\n\n| FB 發文時間 | 進度 | 對應的紀錄時間 | FB |\n|---|---|---|---|\n"
        "| 2026-11-27 9:23 | 開始連接測試 | 11-27 | [FB 發文](https://facebook.com/1/posts/abc/) |\n"
        "| 2026-12-05 11:35 | 目標走路 | 12-05 | [FB 影片](https://facebook.com/reel/9/) |\n"
        "| 沒有時間 | 略過 | x | [FB](https://facebook.com/x/) |\n",
        encoding="utf-8",
    )
    posts = b.collect_social(tmp_path)
    assert [(p["date"], p["time"], p["title"], p["kind"]) for p in posts] == [
        ("2026-11-27", "09:23", "開始連接測試", "發文"),
        ("2026-12-05", "11:35", "目標走路", "影片"),
    ]
