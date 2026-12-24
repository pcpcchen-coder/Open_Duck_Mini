"""出發前檢查算進標籤的離線重算（ADR-0037 §6）：重算要和存檔對得上，現在的檢查照規則放行；檢查本身不依賴這支工具。"""

import json
from pathlib import Path

from tracks_sim import precheck_trial as P

DATA = Path(__file__).resolve().parents[2] / "docs" / "validation" / "data" / "precheck-tags-trial-2026-12-25.json"


def test_recomputed_check_matches_the_archive_and_missing_tags_are_not_allowed():
    rows = json.loads(DATA.read_text(encoding="utf-8"))["rows"]
    assert len(rows) == 600
    pick = {}
    for r in rows:  # 每種貼法、每個出發點各一趟
        pick.setdefault((r["layout"], r["goal"], r["door_closed"]), r)
    trials = {}
    for (layout, goal, _), r in pick.items():
        t = trials.get(layout) or trials.setdefault(layout, P.Trial(layout))
        got = t.run(tuple(r["start"]), r["sigma_m"], r["archived_sigma_m"], r["go_fixes"] >= 1)
        assert got["odom"] == r["archived_ok"] and abs(got["odom_sigma"] - r["archived_sigma_m"]) <= 0.002
        assert got["tags"] == got["any1"] == (goal == "near" or layout != "none")
        # 現在的檢查：只算里程過得了就放行；過不了的，要標籤算得過，而且去程真的靠標籤修正過
        assert got["seen"] == (got["odom"] or (got["any1"] and r["go_fixes"] >= 1))


def test_real_check_does_not_use_the_trial():
    from duck_nav import tapgo
    assert "precheck_trial" not in Path(tapgo.__file__).read_text(encoding="utf-8")
