#!/usr/bin/env python3
"""產生 Nous Duck 開發日誌網頁（單一 HTML、可離線開啟）。

資料來源全部是 repo 本身：
- git 歷史：v2 上合併的 PR（標題、日期、分支、改到的檔案、PR 內的 commit）
- nous_duck/docs/validation/*.md：驗證紀錄（日期、標題、驗證層級）
- nous_duck/docs/adr/ADR-*.md：決策紀錄（標題、狀態）
- nous_duck/docs/devlog/daily/*.md：每日觀察（手寫）
- nous_duck/docs/devlog/rebuild_path.json：學生重建路徑（手寫）
- nous_duck/docs/tech_background.md：背景技術文件（領域標題、更新紀錄）

只用標準函式庫。不輸出作者姓名或 email。

用法（在 repo 根目錄）：
    python3 nous_duck/tools/devlog/build_devlog.py            # 寫出 nous_duck/docs/devlog/index.html
    python3 nous_duck/tools/devlog/build_devlog.py --ref v2   # 指定要讀的分支
    python3 nous_duck/tools/devlog/build_devlog.py --check    # 只檢查路徑與資料，不寫檔
"""

from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

REPO_URL = "https://github.com/pcpcchen-coder/Open_Duck_Mini"
BLOB_BASE = f"{REPO_URL}/blob/v2/"
HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "template.html"
DEVLOG_DIR = "nous_duck/docs/devlog"
OUTPUT = f"{DEVLOG_DIR}/index.html"
TECH_DOC = "nous_duck/docs/tech_background.md"
FORK_START = "2026-11-12"  # 第一個 nous_duck commit 的日期（CLAUDE.md 建立日期）
MAX_FILES_PER_PR = 40

# 模組分類：依序比對路徑前綴，第一個符合的算數。key 是穩定 id（網頁用來上色與篩選）。
MODULES: list[tuple[str, str, tuple[str, ...]]] = [
    ("viewer", "組裝檢視器", ("nous_duck/assembly_viewer/",)),
    ("eyes", "眼睛", ("nous_duck/robot/eyes/", "nous_duck/hardware/expression_mods/")),
    ("sense", "聲音與感知", ("nous_duck/robot/audio/", "nous_duck/robot/perception/", "nous_duck/hardware/sensors/")),
    ("settings", "設定頁與控制台", ("nous_duck/robot/settings/", "nous_duck/robot/servo_console/")),
    ("nav", "模擬與導航", ("nous_duck/sim/", "nous_duck/robot/navigation/")),
    ("nous", "Nous 端與協定", ("nous_duck/nous_adapter/", "nous_duck/protocol/", "nous_duck/tools/mac_")),
    ("hardware", "硬體改裝", ("nous_duck/hardware/", "nous_duck/robot/tracks/")),
    ("body", "鴨子本體程式", ("nous_duck/robot/",)),
    ("tools", "工具與 CI", ("nous_duck/tools/", ".github/")),
    ("docs", "文件與紀錄", ("nous_duck/docs/", "nous_duck/README", "CLAUDE.md")),
]
MODULE_LABELS = {k: label for k, label, _ in MODULES}

TYPE_LABELS = {
    "feat": "新功能",
    "fix": "修正",
    "docs": "文件",
    "test": "測試",
    "perf": "效能",
    "refactor": "重構",
    "ci": "CI",
    "chore": "雜項",
    "other": "其他",
}

# 分支名稱裡的開發線字母（claude/duck-<x>-...），對照 docs/companion 與各驗證紀錄的說法
STREAMS = {
    "a": "A 身體",
    "b": "B Nous 端",
    "c": "C 模擬與導航",
    "d": "D 感知與音訊",
    "e": "E 設定頁",
    "f": "F 眼睛",
    "h": "H Mac 選單列",
    "i": "I 機身改裝",
    "j": "J 底盤",
    "k": "K 供電",
}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout


def classify_path(path: str) -> str | None:
    for key, _label, prefixes in MODULES:
        if any(path.startswith(p) for p in prefixes):
            return key
    return None


def primary_module(files: list[str]) -> str:
    """改到最多檔案的模組；只改文件時才算「文件與紀錄」。"""
    counts = Counter(m for f in files if (m := classify_path(f)))
    non_doc = {k: v for k, v in counts.items() if k != "docs"}
    pool = non_doc or counts
    if not pool:
        return "docs"
    order = [k for k, _l, _p in MODULES]
    return max(pool, key=lambda k: (pool[k], -order.index(k)))


_CC = re.compile(r"^(?P<type>[a-z]+)(?:\((?P<scope>[^)]*)\))?!?[:：]\s*(?P<rest>.*)$")


def parse_conventional(title: str) -> tuple[str, str, str]:
    m = _CC.match(title.strip())
    if not m:
        return "other", "", title.strip()
    t = m.group("type")
    return (t if t in TYPE_LABELS else "other"), (m.group("scope") or ""), m.group("rest")


# 兩種合併訊息：GitHub 預設的「from owner/branch」（標題在內文第一行），
# 以及早期手動合併的「Merge pull request #N: 標題」。
_PR = re.compile(r"^Merge pull request #(?P<num>\d+)(?: from [^/\s]+/(?P<branch>\S+)|[:：]\s*(?P<title>.+))")
_STREAM = re.compile(r"claude/duck-(?P<s>[a-z])-")


@dataclass
class Entry:
    kind: str  # pr | direct | sync
    number: int | None
    sha: str
    date: str
    time: str
    branch: str
    title: str
    type: str
    scope: str
    module: str
    modules: list[str]
    stream: str
    files: list[str]
    files_total: int
    commits: list[list[str]]

    def to_json(self) -> dict:
        return {
            "kind": self.kind,
            "n": self.number,
            "sha": self.sha,
            "date": self.date,
            "time": self.time,
            "branch": self.branch,
            "title": self.title,
            "type": self.type,
            "scope": self.scope,
            "module": self.module,
            "modules": self.modules,
            "stream": self.stream,
            "files": self.files,
            "filesTotal": self.files_total,
            "commits": self.commits,
        }


def collect_entries(repo: Path, ref: str) -> list[Entry]:
    """v2 的 first-parent 歷史：每一個 PR 合併、或直接推到 v2 的 commit 算一筆。"""
    raw = git(
        repo,
        "log",
        "--first-parent",
        f"--since={FORK_START}T00:00:00+08:00",
        "--date=format:%Y-%m-%d %H:%M",
        "--format=%H%x1f%P%x1f%cd%x1f%s%x1f%b%x1e",
        ref,
    )
    entries: list[Entry] = []
    for rec in raw.split("\x1e"):
        rec = rec.strip("\n")
        if not rec:
            continue
        sha, parents, cdate, subject, body = (rec.split("\x1f") + [""] * 5)[:5]
        parents_l = parents.split()
        date, _, time = cdate.partition(" ")
        m = _PR.match(subject)
        if m and parents_l:
            kind = "pr"
            number = int(m.group("num"))
            branch = m.group("branch") or ""
            title = (m.group("title") or "").strip() or next(
                (ln.strip() for ln in body.splitlines() if ln.strip()), branch
            )
            files_all = git(repo, "diff", "--name-only", parents_l[0], sha).split()
            if len(parents_l) >= 2:
                commit_raw = git(
                    repo, "log", "--no-merges", "--format=%h%x1f%s",
                    f"{parents_l[0]}..{parents_l[1]}",
                )
                commits = [ln.split("\x1f", 1) for ln in commit_raw.splitlines() if "\x1f" in ln]
            else:
                commits = [[sha[:7], title]]
        else:
            number = None
            branch = ""
            title = subject
            base = parents_l[0] if parents_l else None
            if base:
                files_all = git(repo, "diff", "--name-only", base, sha).split()
            else:
                files_all = git(repo, "show", "--name-only", "--format=", sha).split()
            kind = "sync" if subject.startswith("Merge") and "upstream" in subject else "direct"
            commits = [[sha[:7], subject]]
        ctype, scope, _rest = parse_conventional(title)
        sm = _STREAM.search(branch)
        mods = sorted({m for f in files_all if (m := classify_path(f))})
        entries.append(
            Entry(
                kind=kind,
                number=number,
                sha=sha[:7],
                date=date,
                time=time,
                branch=branch,
                title=title,
                type=ctype,
                scope=scope,
                module=primary_module(files_all),
                modules=mods,
                stream=STREAMS.get(sm.group("s"), sm.group("s").upper()) if sm else "",
                files=files_all[:MAX_FILES_PER_PR],
                files_total=len(files_all),
                commits=commits,
            )
        )
    entries.sort(key=lambda e: (e.date, e.time, e.number or 0))
    return entries


def first_heading(text: str) -> str:
    for ln in text.splitlines():
        if ln.startswith("# "):
            return ln[2:].strip()
    return ""


def strip_md(s: str) -> str:
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = s.replace("**", "").replace("`", "")
    return s.strip()


def find_line(text: str, keyword: str, limit: int = 160) -> str:
    """找「keyword：…」這種欄位行（行首可以有 -、*、>、**），取冒號之後。
    給「狀態」「驗證層級」用；沒有這個欄位就回空字串，不猜。"""
    pat = re.compile(r"^[\s>*\-]*(?:\*\*)?" + re.escape(keyword) + r"(?:\*\*)?\s*[:：]\s*(.*)$")
    for ln in text.splitlines():
        m = pat.match(ln)
        if m:
            v = strip_md(m.group(1))
            if not v:  # 欄位寫在下一層清單
                continue
            return v[:limit] + ("…" if len(v) > limit else "")
    return ""


def readme_levels(repo: Path) -> dict[str, str]:
    """驗證紀錄 README 的索引表：檔名 → 「層級」欄。紀錄本身沒寫欄位時拿來補。"""
    levels = {}
    readme = repo / "nous_duck/docs/validation/README.md"
    for ln in readme.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if len(cells) >= 3:
            m = re.search(r"\]\(([^)#]+\.md)", cells[1])
            if m:
                levels[PurePosixPath(m.group(1)).name] = strip_md(cells[-1])
    return levels


def collect_validation(repo: Path) -> list[dict]:
    idx = readme_levels(repo)
    out = []
    for p in sorted((repo / "nous_duck/docs/validation").glob("*.md")):
        if p.name == "README.md":
            continue
        text = p.read_text(encoding="utf-8")
        m = re.search(r"(\d{4}-\d{2}-\d{2})", p.name)
        out.append(
            {
                "path": p.relative_to(repo).as_posix(),
                "date": m.group(1) if m else "",
                "title": re.sub(r"^驗證紀錄[:：]\s*", "", strip_md(first_heading(text))) or p.stem,
                "level": find_line(text, "驗證層級") or find_line(text, "層級") or idx.get(p.name, ""),
            }
        )
    out.sort(key=lambda d: (d["date"], d["path"]))
    return out


def collect_adrs(repo: Path) -> list[dict]:
    out = []
    for p in sorted((repo / "nous_duck/docs/adr").glob("ADR-*.md")):
        text = p.read_text(encoding="utf-8")
        m = re.search(r"日期[:：]\s*(\d{4}-\d{2}-\d{2})", text)
        out.append(
            {
                "path": p.relative_to(repo).as_posix(),
                "id": p.name[:8],
                "title": strip_md(first_heading(text)),
                "status": find_line(text, "狀態", 80),
                "date": m.group(1) if m else "",
            }
        )
    return out


# ---------- 極簡 Markdown → HTML（每日觀察用） ----------

def _link_target(href: str, md_path: str) -> str:
    if re.match(r"^[a-z]+:", href) or href.startswith("#"):
        return href
    path, _, frag = href.partition("#")
    resolved = PurePosixPath(md_path).parent / path
    parts: list[str] = []
    for part in resolved.parts:
        if part == "..":
            if parts:
                parts.pop()
        elif part != ".":
            parts.append(part)
    target = "/".join(parts)
    if target == OUTPUT:  # 連到日誌網頁自己：改成頁內連結
        return "#" + (frag or "timeline")
    return "repo:" + target + (("#" + frag) if frag else "")


def _inline(text: str, md_path: str) -> str:
    codes: list[str] = []

    def keep_code(m: re.Match) -> str:
        codes.append(f"<code>{html.escape(m.group(1))}</code>")
        return f"\x00{len(codes) - 1}\x00"

    text = re.sub(r"`([^`]+)`", keep_code, text)
    text = html.escape(text, quote=False)

    def link(m: re.Match) -> str:
        label, href = m.group(1), html.unescape(m.group(2))
        tgt = _link_target(href, md_path)
        return f'<a href="{html.escape(tgt)}">{label}</a>'

    text = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", link, text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    return re.sub(r"\x00(\d+)\x00", lambda m: codes[int(m.group(1))], text)


def md_to_html(md: str, md_path: str) -> str:
    lines = md.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("```"):
            j = i + 1
            buf = []
            while j < len(lines) and not lines[j].startswith("```"):
                buf.append(lines[j])
                j += 1
            out.append(f"<pre><code>{html.escape(chr(10).join(buf))}</code></pre>")
            i = j + 1
            continue
        h = re.match(r"^(#{1,4})\s+(.*)$", ln)
        if h:
            lvl = min(len(h.group(1)) + 1, 5)
            out.append(f"<h{lvl}>{_inline(h.group(2), md_path)}</h{lvl}>")
            i += 1
            continue
        if ln.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append(lines[i])
                i += 1
            cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
            body = [r for r in cells if not all(re.fullmatch(r":?-{2,}:?", c) for c in r)]
            if body:
                head, rest = body[0], body[1:]
                t = ["<div class=scroll><table class=stack><thead><tr>"]
                t += [f"<th>{_inline(c, md_path)}</th>" for c in head]
                t.append("</tr></thead><tbody>")
                for r in rest:
                    t.append("<tr>" + "".join(f"<td>{_inline(c, md_path)}</td>" for c in r) + "</tr>")
                t.append("</tbody></table></div>")
                out.append("".join(t))
            continue
        lm = re.match(r"^(\s*)([-*]|\d+\.)\s+(.*)$", ln)
        if lm:
            tag = "ol" if lm.group(2)[0].isdigit() else "ul"
            items = []
            while i < len(lines):
                m2 = re.match(r"^(\s*)([-*]|\d+\.)\s+(.*)$", lines[i])
                if not m2:
                    break
                items.append(f"<li>{_inline(m2.group(3), md_path)}</li>")
                i += 1
            out.append(f"<{tag}>{''.join(items)}</{tag}>")
            continue
        if not ln.strip():
            i += 1
            continue
        para = [ln.strip()]
        i += 1
        while i < len(lines) and lines[i].strip() and not re.match(r"^(#|\||```|\s*([-*]|\d+\.)\s)", lines[i]):
            para.append(lines[i].strip())
            i += 1
        out.append(f"<p>{_inline(' '.join(para), md_path)}</p>")
    return "\n".join(out)


def broken_links(repo: Path, daily: list[dict]) -> list[str]:
    """每日觀察裡連到 repo 內的檔案，必須存在。"""
    bad = []
    for d in daily:
        for href in re.findall(r'href="repo:([^"#]+)', d["html"]):
            if not (repo / html.unescape(href)).exists():
                bad.append(f"{d['path']} → {href}")
    return bad


_SOCIAL_HEAD = re.compile(r"^##\s+FB 發文對照")
_SOCIAL_TIME = re.compile(r"(\d{4}-\d{2}-\d{2})\s+(\d{1,2}:\d{2})")
_SOCIAL_URL = re.compile(r"\[([^\]]+)\]\((https://(?:www\.)?facebook\.com/[^)\s]+)\)")


def collect_social(repo: Path) -> list[dict]:
    """每日觀察裡「## FB 發文對照」表格的每一列：發文時間、進度、連結。
    表格格式：| FB 發文時間 | 進度 | 對應的紀錄時間 | FB |。只收 facebook.com 連結。"""
    posts: dict[str, dict] = {}
    for p in sorted((repo / DEVLOG_DIR / "daily").glob("*.md")):
        rel = p.relative_to(repo).as_posix()
        inside = False
        for ln in p.read_text(encoding="utf-8").splitlines():
            if ln.startswith("## "):
                inside = bool(_SOCIAL_HEAD.match(ln))
                continue
            if not inside or not ln.startswith("|"):
                continue
            cells = [c.strip() for c in ln.strip().strip("|").split("|")]
            if len(cells) < 4:
                continue
            t = _SOCIAL_TIME.search(cells[0])
            u = _SOCIAL_URL.search(cells[-1])
            if not (t and u):
                continue
            posts[u.group(2)] = {
                "date": t.group(1),
                "time": t.group(2).zfill(5),
                "title": strip_md(cells[1]),
                "kind": "影片" if "/reel/" in u.group(2) or "影片" in u.group(1) else "發文",
                "url": u.group(2),
                "note": rel,
            }
    return sorted(posts.values(), key=lambda d: (d["date"], d["time"]))


def collect_daily(repo: Path) -> list[dict]:
    out = []
    for p in sorted((repo / DEVLOG_DIR / "daily").glob("*.md"), reverse=True):
        rel = p.relative_to(repo).as_posix()
        text = p.read_text(encoding="utf-8")
        out.append(
            {
                "date": p.stem,
                "path": rel,
                "title": strip_md(first_heading(text)) or p.stem,
                "html": md_to_html(text, rel),
            }
        )
    return out


_TECH_DOMAIN = re.compile(r"^##\s+((\d+)\.\s+(.+?))\s*$")


def heading_anchor(heading: str) -> str:
    """GitHub 給標題的錨點：小寫、拿掉標點、空白換成 -。"""
    return re.sub(r"[^\w\- ]", "", strip_md(heading).lower()).replace(" ", "-")


def collect_tech(repo: Path) -> tuple[dict, list[str]]:
    """背景技術文件的領域標題（## 1. …）與「## 更新紀錄」表格的每一列，新的在上面。
    表格格式：| 日期 | 補了什麼 | PR |。文件不存在、讀不到領域或更新紀錄、
    某一列讀不懂，都放進回傳的問題清單，不當成沒事。"""
    tech: dict = {"path": TECH_DOC, "domains": [], "updates": []}
    doc = repo / TECH_DOC
    if not doc.exists():
        return tech, [TECH_DOC]
    problems: list[str] = []
    rows: list[dict] = []
    inside = False
    for no, ln in enumerate(doc.read_text(encoding="utf-8").splitlines(), 1):
        if ln.startswith("## "):
            inside = ln[3:].strip() == "更新紀錄"
            if m := _TECH_DOMAIN.match(ln):
                tech["domains"].append(
                    {"n": int(m.group(2)), "title": strip_md(m.group(3)), "anchor": heading_anchor(m.group(1))}
                )
            continue
        if not inside or not ln.startswith("|"):
            continue
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if cells[0] == "日期" or all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
            continue
        if len(cells) != 3 or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", cells[0]) or not cells[1]:
            problems.append(f"{TECH_DOC} 第 {no} 行：更新紀錄這一列讀不懂（要有日期、補了什麼、PR 三欄）")
            continue
        pr = strip_md(cells[2])
        rows.append(
            {
                "date": cells[0],
                "what": strip_md(cells[1]),
                "prs": [int(n) for n in re.findall(r"#(\d+)", pr)],
                "pr": pr,
            }
        )
    # 文件是往下加，同一天的也是越下面越新
    tech["updates"] = sorted(reversed(rows), key=lambda r: r["date"], reverse=True)
    if not rows and not problems:
        problems.append(f"{TECH_DOC}：讀不到「## 更新紀錄」的表格")
    if not tech["domains"]:
        problems.append(f"{TECH_DOC}：讀不到領域標題（## 1. …）")
    return tech, problems


def default_ref(repo: Path) -> str:
    probe = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "origin/v2"], cwd=repo, capture_output=True
    )
    return "origin/v2" if probe.returncode == 0 else "HEAD"


def path_exists(repo: Path, rel: str) -> bool:
    return (repo / rel).exists()


def collect_rebuild(repo: Path, entries: list[Entry]) -> tuple[dict, list[str]]:
    data = json.loads((repo / DEVLOG_DIR / "rebuild_path.json").read_text(encoding="utf-8"))
    missing: list[str] = []
    for ms in data.get("milestones", []):
        if not path_exists(repo, ms["doc"]):
            missing.append(ms["doc"])
    for st in data["stages"]:
        docs = []
        for d in st["docs"]:
            ok = path_exists(repo, d)
            if not ok:
                missing.append(d)
            status = ""
            if ok and d.endswith(".md"):
                status = find_line((repo / d).read_text(encoding="utf-8"), "狀態", 140)
            docs.append({"path": d, "status": status})
        st["docs"] = docs
        prs = [
            e.number if e.number is not None else e.sha
            for e in entries
            if any(f.startswith(p) for f in e.files for p in st["paths"])
        ]
        st["related"] = prs
    return data, missing


def build_data(repo: Path, ref: str) -> tuple[dict, list[str]]:
    entries = collect_entries(repo, ref)
    rebuild, missing = collect_rebuild(repo, entries)
    daily = collect_daily(repo)
    missing += broken_links(repo, daily)
    tech, tech_problems = collect_tech(repo)
    missing += tech_problems
    head = git(repo, "rev-parse", "--short", ref).strip()
    head_date = git(repo, "log", "-1", "--date=format:%Y-%m-%d %H:%M", "--format=%cd", ref).strip()
    all_commits = int(
        git(repo, "rev-list", "--count", f"--since={FORK_START}T00:00:00+08:00", "--no-merges", ref).strip()
    )
    data = {
        "repo": REPO_URL,
        "blob": BLOB_BASE,
        "ref": ref,
        "head": head,
        "headDate": head_date,
        "forkStart": FORK_START,
        "commitCount": all_commits,
        "modules": [{"key": k, "label": label} for k, label, _ in MODULES],
        "types": TYPE_LABELS,
        "entries": [e.to_json() for e in entries],
        "validation": collect_validation(repo),
        "adrs": collect_adrs(repo),
        "daily": daily,
        "social": collect_social(repo),
        "rebuild": rebuild,
        "tech": tech,
    }
    return data, missing


def render(data: dict) -> str:
    tpl = TEMPLATE.read_text(encoding="utf-8")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("</", "<\\/")  # 不讓資料提早關掉 <script>
    return tpl.replace("/*__DEVLOG_DATA__*/null", payload)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=".", help="repo 根目錄（預設：目前目錄）")
    ap.add_argument("--ref", default=None, help="要讀的 git ref（預設 origin/v2，沒有就用 HEAD）")
    ap.add_argument("--out", default=OUTPUT, help=f"輸出路徑（預設 {OUTPUT}）")
    ap.add_argument("--check", action="store_true", help="只檢查，不寫檔")
    args = ap.parse_args(argv)
    repo = Path(args.repo).resolve()
    ref = args.ref or default_ref(repo)
    data, missing = build_data(repo, ref)
    if missing:
        print("重建路徑、里程碑、每日觀察引用的檔案不存在，或背景技術文件讀不到：", file=sys.stderr)
        for m in missing:
            print(f"  - {m}", file=sys.stderr)
        return 1
    n_pr = sum(1 for e in data["entries"] if e["kind"] == "pr")
    summary = (
        f"{n_pr} 個 PR、{data['commitCount']} 個 commit、{len(data['validation'])} 份驗證紀錄、"
        f"{len(data['adrs'])} 份 ADR、{len(data['daily'])} 篇每日觀察、{len(data['social'])} 則 FB 發文、"
        f"背景技術 {len(data['tech']['domains'])} 個領域與 {len(data['tech']['updates'])} 列更新"
        f"（{data['ref']} @ {data['head']}）"
    )
    if args.check:
        print("檢查通過：" + summary)
        return 0
    out = repo / args.out
    out.write_text(render(data), encoding="utf-8")
    print(f"已寫出 {args.out}：{summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
