"""build_handbook.py 的測試。驗證層級：單元測試（用 repo 本身的資料與 git 歷史）。"""
from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import build_handbook as b  # noqa: E402

REPO = Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=HERE, capture_output=True,
                           text=True, check=True).stdout.strip())
RAW = json.loads((REPO / b.DATA).read_text(encoding="utf-8"))
KEYS = [s["k"] for s in b.load_settings(REPO)]
ADRS = {int(a["id"][4:8]) for a in b.devlog.collect_adrs(REPO)}


@pytest.fixture(scope="module")
def data():
    d, errors = b.build_data(REPO, "HEAD")
    assert errors == []
    return d


def test_settings_come_from_schema(data):
    """手冊的設定和設定頁的 schema 一項不差。"""
    from duck_settings import schema

    known = {v.key for x in vars(schema).values() if isinstance(x, (list, tuple))
             for v in x if isinstance(v, schema.Setting)}
    assert {s["k"] for s in data["settings"]} == known


def test_unassigned_setting_is_listed_not_fatal():
    raw = copy.deepcopy(RAW)
    for f in raw["features"]:
        f["s"] = [p for p in f["s"] if p != "audio.speaker_volume"]
    assert b.check(raw, REPO, KEYS, ADRS) == []


@pytest.mark.parametrize("change,expect", [
    (lambda r: r["features"][0].update(s=["audio.no_such"]), "沒有這項設定 audio.no_such"),
    (lambda r: r["features"][0].update(adr=[999]), "沒有 ADR-0999"),
    (lambda r: r["features"][0].update(docs=[["x", "docs/none.md"]]), "檔案不存在 docs/none.md"),
    (lambda r: r["features"][0].update(st="done"), "沒有這個狀態 done"),
    (lambda r: r["features"][0].update(how=""), "缺 how"),
    (lambda r: r["features"].append(r["features"][0]), "功能代號重複"),
    (lambda r: r["decisions"][0].update(f=["nope"]), "沒有這個功能 nope"),
    (lambda r: r["todo"][0].update(f="nope"), "沒有這個功能 nope"),
    (lambda r: r["overrides"].update({"a.b": {"p": "README.md"}}), "沒有這項設定 a.b"),
])
def test_bad_reference_is_an_error(change, expect):
    raw = copy.deepcopy(RAW)
    change(raw)
    assert any(expect in e for e in b.check(raw, REPO, KEYS, ADRS))


def test_pending_prs_are_those_after_the_reviewed_one():
    assert b.pending_prs({"through": 10, "prs": [[12, "", ""], [9, "", ""], [11, "", ""], [10, "", ""]]}) == [11, 12]


def test_render_embeds_json_safely(data):
    d = {**data, "prs": [[1, "2026-01-01", "</script><b>"]]}
    html = b.render(d)
    assert "__HANDBOOK_DATA__" not in html
    assert "</script><b>" not in html


def test_page_links_back_to_devlog():
    """手冊的標題旁與分頁列都能回到開發日誌（使用者 2027-01-01 要求）。"""
    html = (HERE.parent / "template.html").read_text(encoding="utf-8")
    url = "https://claude.ai/artifact/WWgcRYUBpbnFQ6pyJgRfVb"
    assert f'<a href="{url}">← 回開發日誌</a>' in html
    assert f"LOG='{url}'" in html
    assert '<a href="${LOG}">開發日誌 ↗</a>' in html
