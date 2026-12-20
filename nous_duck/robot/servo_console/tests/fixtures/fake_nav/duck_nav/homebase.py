"""假的 `python -m duck_nav.homebase`（mock，測試用）。

介面照 C 線定稿（共用筆記 C-homebase-interface-2026-12-20.md、PR #267）：show／check／set 用 `--at X,Y[,YAW]`、
serve 一行一筆、結束碼 0／1／2。**沒有任何真的規則**（不貼牆、不查禁區、不規劃），只讓控制台測得到
子行程、serve、逾時、錯誤、回讀的處理；結果不代表 C 線的 duck_nav.homebase 會怎麼判斷。
特殊輸入（測試用）：x < 0 → 檢查沒過；x == 99 → 睡到逾時；x == 98 → 印非 JSON；x == 97 → 結束碼 2；
x == 96 → serve 直接結束（測改用一次性 check）。
"""
import argparse
import json
import math
import sys
import time
from pathlib import Path


def home_path(p: Path) -> Path:
    return p.with_name(p.name.replace(".duckmap.json", ".home.json"))


def evaluate(doc, x, y, yaw):
    face = 0.0 if yaw is None else yaw
    ok = x >= 0
    start = [x + 0.6 * math.cos(face), y + 0.6 * math.sin(face), face]
    reach = {p["id"]: ok for p in doc["places"] if p["id"] not in ("start", "home_spot")}
    errs = [] if ok else [{"code": "unreachable", "message": f"假的：從起點到「{p}」規劃不通", "detail": {"place": p, "why": "假的"}}
                          for p in reach]
    return {"ok": ok, "dock_wall": [x, y, face], "dock_outline": [[x, y - 0.18], [x + 0.2, y - 0.18], [x + 0.2, y + 0.18], [x, y + 0.18]],
            "start": start, "home_spot": start, "reachable": reach, "errors": errs, "warnings": [], "mock": True}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("action")
    ap.add_argument("--map", type=Path)
    ap.add_argument("--at")
    ap.add_argument("--socket")
    a = ap.parse_args()
    doc = json.loads(a.map.read_text(encoding="utf-8"))
    hp = home_path(a.map)
    if a.action == "serve":
        for line in sys.stdin:
            req = json.loads(line)
            x, y = req["at"][:2]
            if x == 96:
                return 0
            out = evaluate(doc, x, y, req["at"][2] if len(req["at"]) == 3 else None)
            out["id"] = req.get("id")
            print(json.dumps(out), flush=True)
        return 0
    if a.action == "show":
        geo = {k: doc[k] for k in ("bounds", "rooms", "doors", "zones", "places", "grid")}
        geo.update(map_version=doc.get("map_version"), synthetic=doc.get("synthetic", False))
        home = json.loads(hp.read_text(encoding="utf-8")) if hp.exists() else None
        print(json.dumps({"ok": True, "mock": True, "geometry": geo, "home": home, "home_file": hp.name, "warnings": []}))
        return 0
    v = [float(t) for t in a.at.split(",")]
    x, y, yaw = v[0], v[1], (v[2] if len(v) == 3 else None)
    if x == 99:
        time.sleep(60)
    if x == 98:
        print("Traceback…\nboom")
        print("ValueError: 假的錯誤", file=sys.stderr)
        return 1
    if x == 97:
        print(json.dumps({"ok": False, "error": {"code": "bad_input", "message": "假的：地圖讀不了"}}))
        return 2
    out = evaluate(doc, x, y, yaw)
    out["written"] = False
    if a.action == "set" and out["ok"]:
        old = json.loads(hp.read_text(encoding="utf-8")) if hp.exists() else None
        home = {k: out[k] for k in ("dock_wall", "start", "home_spot", "dock_outline")}
        hp.write_text(json.dumps(home), encoding="utf-8")
        out.update(written=True, changed=old != home, home_file=hp.name, socket=a.socket)
    print(json.dumps(out))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
