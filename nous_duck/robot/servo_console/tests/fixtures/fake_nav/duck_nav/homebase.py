"""假的 `python -m duck_nav.homebase`（mock，測試用）。

只照 J 線向 C 線提的欄位回 JSON，讓控制台測得到子行程、逾時、錯誤、回讀的處理；**沒有任何真的規則**
（不貼牆、不查禁區、不規劃），結果不代表 C 線的 duck_nav.homebase 會怎麼判斷。
特殊輸入（測試用）：x < 0 → 不通過；x == 99 → 睡到逾時；x == 98 → 印非 JSON；x == 97 → ok:false。
"""
import json
import math
import sys
import time
from pathlib import Path


def main() -> int:
    op, path = sys.argv[1], Path(sys.argv[sys.argv.index("--map") + 1])
    doc = json.loads(path.read_text(encoding="utf-8"))
    dock = doc["dock"]
    living = next(p["pose"] for p in doc["places"] if p["id"] == "living_room")
    if op == "show":
        x, y, yaw = dock["pose"]
        out = {"ok": True, "mock": True, "synthetic": doc.get("synthetic", False), "map_version": doc.get("map_version"),
               "map": {k: doc[k] for k in ("bounds", "rooms", "doors", "zones", "places", "grid")},
               "dock": {"pose": dock["pose"], "tag_id": dock.get("tag_id")},
               "staging": [x + 0.5 * math.cos(yaw), y + 0.5 * math.sin(yaw), yaw], "living_goal": living,
               "routes": [{"place": p["id"], "ok": True, "reason": None} for p in doc["places"] if p["id"] != "dock"]}
        print(json.dumps(out))
        return 0
    req = json.loads(sys.stdin.read())["pose"]
    x, y, yaw = req
    if x == 99:
        time.sleep(60)
    if x == 98:
        print("Traceback…\nboom")
        print("ValueError: 假的錯誤", file=sys.stderr)
        return 1
    if x == 97:
        print(json.dumps({"ok": False, "error": "假的：地圖檔寫不進去"}))
        return 2
    ok = x >= 0
    out = {"ok": True, "mock": True, "pass": ok, "requested": req, "snapped": {"pose": req, "wall": "wall_outer_w"},
           "staging": [x + 0.5 * math.cos(yaw), y + 0.5 * math.sin(yaw), yaw], "living_goal": living,
           "routes": [{"place": p["id"], "ok": ok, "reason": None if ok else "假的：到不了"} for p in doc["places"] if p["id"] != "dock"],
           "reasons": [] if ok else ["假的：充電座不在地圖裡"]}
    if op == "set" and ok:
        doc["dock"]["pose"] = req
        path.write_text(json.dumps(doc), encoding="utf-8")
        out["written"] = json.loads(path.read_text(encoding="utf-8"))["dock"]["pose"]
        out["changed"] = True
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
