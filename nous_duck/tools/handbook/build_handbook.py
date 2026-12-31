#!/usr/bin/env python3
"""產生「鴨子手冊」：給使用者查鴨子現在會什麼、怎麼用、設定在哪、決定過什麼。

- 功能、決定、待辦：手寫在 `docs/handbook/features.json`。
- 設定：直接匯入 `robot/settings/duck_settings/schema.py`（設定的唯一定義處），不重抄。
- 合併過的 PR：git 歷史（沿用 `tools/devlog/build_devlog.py`）。

引用的檔案、設定、ADR、功能代號有一個對不上就失敗（結束碼 1），不寫出網頁。
沒有歸到任何功能的設定、手冊整理之後才合併的 PR 不算錯，會列在網頁上。只用標準函式庫。
"""
from __future__ import annotations

import argparse
import fnmatch
import importlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "devlog"))
import build_devlog as devlog  # noqa: E402

DATA = "nous_duck/docs/handbook/features.json"
OUTPUT = "nous_duck/docs/handbook/index.html"
SETTINGS_DIR = "nous_duck/robot/settings"
DECISION_KINDS = ("yes", "no", "change")
TODO_KINDS = ("decide", "do")


def load_settings(repo: Path) -> list[dict]:
    """設定頁的每一項，欄位照 schema.py，不改寫說明。"""
    path = str(repo / SETTINGS_DIR)
    if path not in sys.path:
        sys.path.insert(0, path)
    schema = importlib.import_module("duck_settings.schema")
    items = max(
        (v for v in vars(schema).values()
         if isinstance(v, (list, tuple)) and v and isinstance(v[0], schema.Setting)),
        key=len,
    )
    sections = {s[0]: s[1] for s in schema.SECTIONS}
    out = []
    for s in items:
        choices = dict(s.choices)
        out.append({
            "k": s.key,
            "sec": sections.get(s.section, s.section),
            "n": s.label,
            "d": show_value(s.default, choices),
            "r": show_range(s),
            "u": s.unit,
            "x": s.description,
            "on": s.status == "implemented",
            "why": s.blocked_by,
        })
    return out


def show_value(v, choices: dict) -> str:
    if isinstance(v, bool):
        return "開" if v else "關"
    if v in choices:
        return str(choices[v])
    if isinstance(v, float):
        return f"{v:g}" if abs(v) < 1e5 else f"{v:.0f}"
    return str(v)


def show_range(s) -> str:
    if s.type == "bool":
        return "開／關"
    if s.choices:
        return f"{len(s.choices)} 種可選"
    if s.min is not None and s.max is not None:
        lo, hi = show_value(float(s.min), {}), show_value(float(s.max), {})
        return f"{lo}～{hi}"
    return "時刻" if s.type == "time" else ""


def match_settings(patterns: list[str], keys: list[str]) -> tuple[list[str], list[str]]:
    """樣式 → 設定。回傳（對到的設定，沒對到任何設定的樣式）。"""
    hit, bad = [], []
    for p in patterns:
        found = fnmatch.filter(keys, p)
        if not found:
            bad.append(p)
        hit += [k for k in found if k not in hit]
    return hit, bad


def collect_prs(repo: Path, ref: str) -> list[list]:
    """[編號, 日期, 標題]，新的在前。"""
    prs = [e for e in devlog.collect_entries(repo, ref) if e.kind == "pr"]
    return [[e.number, e.date, e.title] for e in reversed(prs)]


def check(raw: dict, repo: Path, keys: list[str], adr_ids: set[int]) -> list[str]:
    err: list[str] = []
    ids = [f["id"] for f in raw["features"]]
    err += [f"功能代號重複：{i}" for i in sorted({i for i in ids if ids.count(i) > 1})]
    groups = {g["id"] for g in raw["groups"]}

    def need_file(where: str, rel: str) -> None:
        if not (repo / "nous_duck" / rel).exists():
            err.append(f"{where}：檔案不存在 {rel}")

    for f in raw["features"]:
        w = f"功能 {f['id']}"
        if f["g"] not in groups:
            err.append(f"{w}：沒有這個分類 {f['g']}")
        if f["st"] not in raw["status"]:
            err.append(f"{w}：沒有這個狀態 {f['st']}")
        for field in ("name", "what", "how"):
            if not f.get(field):
                err.append(f"{w}：缺 {field}")
        err += [f"{w}：沒有這項設定 {p}" for p in match_settings(f["s"], keys)[1]]
        err += [f"{w}：沒有 ADR-{n:04d}" for n in f["adr"] if n not in adr_ids]
        for _label, rel in f["docs"]:
            need_file(w, rel)
    for d in raw["decisions"]:
        w = f"決定「{d['t']}」"
        if d["k"] not in DECISION_KINDS:
            err.append(f"{w}：沒有這種類型 {d['k']}")
        err += [f"{w}：沒有這個功能 {i}" for i in d["f"] if i not in ids]
        need_file(w, d["p"])
    for t in raw["todo"]:
        w = f"待辦「{t['t']}」"
        if t["k"] not in TODO_KINDS:
            err.append(f"{w}：沒有這種類型 {t['k']}")
        if t["f"] not in ids:
            err.append(f"{w}：沒有這個功能 {t['f']}")
    for k, o in raw["overrides"].items():
        if k not in keys:
            err.append(f"改過的設定：沒有這項設定 {k}")
        need_file(f"改過的設定 {k}", o["p"])
    return err


def build_data(repo: Path, ref: str) -> tuple[dict, list[str]]:
    raw = json.loads((repo / DATA).read_text(encoding="utf-8"))
    settings = load_settings(repo)
    keys = [s["k"] for s in settings]
    adrs = {int(a["id"][4:8]): a["path"].removeprefix("nous_duck/") for a in devlog.collect_adrs(repo)}
    errors = check(raw, repo, keys, set(adrs))
    owner: dict[str, str] = {}
    for f in raw["features"]:
        f["s"] = match_settings(f["s"], keys)[0]
        f["adr"] = [[n, adrs[n]] for n in f["adr"] if n in adrs]
        for k in f["s"]:
            owner.setdefault(k, f["id"])
    for s in settings:
        s["f"] = owner.get(s["k"], "")
    prs = collect_prs(repo, ref)
    data = {k: raw[k] for k in ("checked", "status", "groups", "features", "decisions", "todo", "overrides")}
    data |= {
        "through": raw["reviewed_through"],
        "settings": settings,
        "prs": prs,
        "head": devlog.git(repo, "rev-parse", "--short", ref).strip(),
    }
    return data, errors


def pending_prs(data: dict) -> list[int]:
    return sorted(n for n, _d, _t in data["prs"] if n > data["through"])


def render(data: dict) -> str:
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return (HERE / "template.html").read_text(encoding="utf-8").replace("__HANDBOOK_DATA__", blob)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--ref", default=None, help="要讀的 git ref（預設 origin/v2，沒有就用 HEAD）")
    ap.add_argument("--check", action="store_true", help="只檢查，不寫檔")
    args = ap.parse_args(argv)
    repo = Path(args.repo).resolve()
    data, errors = build_data(repo, args.ref or devlog.default_ref(repo))
    if errors:
        print("手冊資料有對不上的地方：", *(f"  - {e}" for e in errors), sep="\n", file=sys.stderr)
        return 1
    loose = [s["k"] for s in data["settings"] if not s["f"]]
    print(f"{len(data['features'])} 個功能、{len(data['settings'])} 項設定、{len(data['decisions'])} 個決定、"
          f"{len(data['prs'])} 個 PR（{data['head']}）")
    if loose:
        print(f"還沒歸到功能的設定 {len(loose)} 項：" + "、".join(loose))
    if pend := pending_prs(data):
        print(f"手冊整理到 #{data['through']}，之後合併的還沒整理：" + "、".join(f"#{n}" for n in pend))
    if not args.check:
        (repo / OUTPUT).write_text(render(data), encoding="utf-8")
        print(f"已寫出 {OUTPUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
