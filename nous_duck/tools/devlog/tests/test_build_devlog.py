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


TECH_MD = """# 這隻鴨子用到的背景技術

## 更新規則

| 日期 | 補了什麼 | PR |
|---|---|---|
| 2026-01-01 | 不是更新紀錄的表格 | [#1](https://example.com/1) |

## 1. 機構與製造

### 1.1 FDM 3D 列印

## 8. AI 與 LLM 應用

## 更新紀錄

| 日期 | 補了什麼 | PR |
|---|---|---|
| 2026-12-27 | 第一版 | [#529](https://example.com/529) |
| 2026-12-28 | 9.9 改成 `keychain`，見 [說明](x.md) | [#540](https://example.com/540)、[#541](https://example.com/541) |
| 2026-12-28 | 同一天比較晚加的 | 待補 |
"""


def write_tech(repo: Path, text: str) -> None:
    doc = repo / b.TECH_DOC
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text(text, encoding="utf-8")


def test_collect_tech_reads_domains_and_updates_newest_first(tmp_path):
    write_tech(tmp_path, TECH_MD)
    tech, problems = b.collect_tech(tmp_path)
    assert problems == []
    assert tech["domains"] == [
        {"n": 1, "title": "機構與製造", "anchor": "1-機構與製造"},
        {"n": 8, "title": "AI 與 LLM 應用", "anchor": "8-ai-與-llm-應用"},
    ]
    assert [(u["date"], u["what"], u["prs"], u["pr"]) for u in tech["updates"]] == [
        ("2026-12-28", "同一天比較晚加的", [], "待補"),
        ("2026-12-28", "9.9 改成 keychain，見 說明", [540, 541], "#540、#541"),
        ("2026-12-27", "第一版", [529], "#529"),
    ]


@pytest.mark.parametrize(
    "text,expected",
    [
        (None, b.TECH_DOC),
        (TECH_MD.replace("## 更新紀錄", "## 改版"), "讀不到「## 更新紀錄」的表格"),
        (TECH_MD.replace("## 1. ", "## 一、").replace("## 8. ", "## 八、"), "讀不到領域標題"),
        (TECH_MD.replace("| 2026-12-27 |", "| 12-27 |"), "第 19 行：更新紀錄這一列讀不懂"),
        (TECH_MD.replace("| 第一版 |", "| 第一版 | 多一欄 |"), "第 19 行：更新紀錄這一列讀不懂"),
    ],
    ids=["沒有文件", "沒有更新紀錄", "沒有領域", "日期不完整", "欄數不對"],
)
def test_collect_tech_reports_what_it_cannot_read(tmp_path, text, expected):
    if text is not None:
        write_tech(tmp_path, text)
    _tech, problems = b.collect_tech(tmp_path)
    assert len(problems) == 1
    assert expected in problems[0]


def test_tech_from_repo_matches_document():
    """真的文件：領域的錨點和文件自己目錄用的一樣，更新紀錄每一列都有讀到。"""
    text = (REPO / b.TECH_DOC).read_text(encoding="utf-8")
    tech, problems = b.collect_tech(REPO)
    assert problems == []
    assert [d["n"] for d in tech["domains"]] == list(range(1, len(tech["domains"]) + 1))
    for d in tech["domains"]:
        assert f"| [{d['n']}. {d['title']}](#{d['anchor']}) |" in text
    log = text.split("## 更新紀錄", 1)[1]
    assert len(tech["updates"]) == sum(ln.startswith("| 20") for ln in log.splitlines())
    dates = [u["date"] for u in tech["updates"]]
    assert dates == sorted(dates, reverse=True)


def test_main_fails_without_writing_when_tech_unreadable(tmp_path, monkeypatch, capsys):
    """讀不到更新紀錄時結束碼是 1，不寫出頁面。"""
    problem = f"{b.TECH_DOC}：讀不到「## 更新紀錄」的表格"
    monkeypatch.setattr(b, "build_data", lambda repo, ref: ({}, [problem]))
    out = tmp_path / "index.html"
    assert b.main(["--repo", str(tmp_path), "--ref", "HEAD", "--out", str(out)]) == 1
    assert problem in capsys.readouterr().err
    assert not out.exists()


def test_page_links_to_handbook():
    """日誌的頁首與導覽列都連到鴨子手冊（使用者 2027-01-01 要求）。"""
    html = (HERE.parent / "template.html").read_text(encoding="utf-8")
    nav = html[html.index("<nav>"):html.index("</nav>")]
    assert html.count("https://claude.ai/artifact/9GZaH2qEqDtnRKFVRM3RNL") == 2
    assert "鴨子手冊" in nav
    assert (REPO / "nous_duck/docs/handbook/index.html").exists()
