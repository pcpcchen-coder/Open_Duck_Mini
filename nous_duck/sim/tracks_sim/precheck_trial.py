"""出發前檢查算進牆上的標籤（ADR-0037 §6）：用已存檔的來回批次離線重算，前後對照。

「現在」那一欄直接呼叫 `tapgo` 的檢查（`Checker.check(use_tags=True)`）。不重跑模擬：回程的起點、不確定度與結果都取自存檔。

    cd nous_duck/sim
    PYTHONPATH=.:../robot/navigation:../robot/tracks python -m tracks_sim.precheck_trial ../docs/validation/data/precheck-tags-trial-2026-12-25.json

規則：
- `odom`：之前的檢查，只算里程。
- `tags`：沿規劃的路推算不確定度；到了會停車找標籤的門檻，而且照地圖看得到標籤，就當成修正一次（只算最好的那一張）。
- `any1`：同 `tags`，但路上任何一張標籤沒看到（掉了、被擋、認不出來）也要過得了。充電座上的標籤整組算一張。
- `seen`：現在的檢查。`odom` 過了就放行；沒過的話，`any1` 要過，而且去程真的靠標籤修正過至少一次（表示標籤、鏡頭、感知端當時都正常）。
路上只要有一點超過上限就不放行。
"""

from __future__ import annotations

import json
import math
import sys
from collections import Counter
from dataclasses import replace

from duck_nav import errand as ER
from duck_nav import tapgo as T
from duck_nav.dockalign import AlignConfig, dock_tags
from duck_nav.geometry import Pose2D
from duck_nav.planner import CostMap, plan_path
from duck_nav.runner import stage1_navigator
from duck_nav.tagpredict import predict_tags

from .errand_study import ErrandLoop

#: 存檔沒有記去程結束時的航向不確定度。每趟反推：找一個值，讓重算的「現在的檢查」等於存檔的預估（範圍，rad）；
#: 對得多準會印出來。起點的朝向也沒有記，一律當成 0（只影響第一次原地轉，差別由反推吸收）
SIGMA_YAW_RANGE = (0.0, 0.5)


class Trial:
    def __init__(self, layout: str):
        self.map = ErrandLoop(layout, 0).map
        self.cfg = stage1_navigator(self.map, speed=ER.SPEED, turn_rate=ER.TURN_RATE).cfg
        self.cm = CostMap(self.map, self.cfg.planner)
        # 充電座上有標籤就當成有開座前對位：路上的抬頭時間要替它留（`tagpredict`）
        self.align = bool(dock_tags(self.map, AlignConfig()))
        self.cfg = replace(self.cfg, dock_align=self.align)
        self.checker = T.Checker(self.map, speed=ER.SPEED, turn_rate=ER.TURN_RATE)
        *goal, self.goal_yaw = T.home_dock_goal(self.map, ER.SPEED, ER.TURN_RATE)
        self.goal = tuple(goal)
        dock = set(dock_tags(self.map, AlignConfig()))
        #: 一次拿掉一張（充電座上的整組一起拿）
        self.drops = [{i} for i in self.map.tags if i not in dock] + ([dock] if dock else [])

    def run(self, at, sigma: float, archived: float, seen: bool) -> dict:
        p, lim = Pose2D(*at, 0.0), self.checker.limit
        path = plan_path(self.cm, at, self.goal).points

        def odom(sy):
            return T.predict(self.map, self.cfg.localizer, p, sigma, sy, path, ER.SPEED, ER.TURN_RATE).sigma_m

        lo, hi = SIGMA_YAW_RANGE
        for _ in range(12):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if odom(mid) < archived else (lo, mid)
        sy = (lo + hi) / 2
        old = self.checker.check(T.PoseState(p, sigma, sy, "trial"), *self.goal, None, here_ok=True, suggest=False)

        def worst(drop=frozenset()):
            m = replace(self.map, tags={k: t for k, t in self.map.tags.items() if k not in drop})
            q = predict_tags(m, self.cfg, self.cm, p, sigma, sy, path, ER.SPEED, ER.TURN_RATE)
            return q.worst_m, q.end_m, len(q.used)

        w, end, n = worst()
        ones = [worst(d)[0] for d in self.drops]
        new = self.checker.check(T.PoseState(p, sigma, sy, "trial", tag_seen=seen), *self.goal, self.goal_yaw, here_ok=True, suggest=False, use_tags=True,
                                 dock_align=self.align)
        return {"sigma_yaw": sy, "odom": old["ok"], "odom_sigma": old["predicted_sigma_m"], "tags": w < lim, "tags_worst": round(w, 3), "tags_end": round(end, 3),
                "looks": n, "seen": new["ok"], "code": new["code"], "any1": w < lim and max(ones, default=w) < lim, "any1_worst": round(max(ones, default=w), 3)}


def main(argv=None) -> int:
    doc = json.load(open((argv or sys.argv[1:])[0], encoding="utf-8"))
    trials, groups, diff, same, yaws = {}, {}, 0.0, 0, []
    for r in doc["rows"]:
        t = trials.get(r["layout"]) or trials.setdefault(r["layout"], Trial(r["layout"]))
        got = t.run(tuple(r["start"]), r["sigma_m"], r["archived_sigma_m"], r["go_fixes"] >= 1)
        same += got["odom"] == r["archived_ok"]
        yaws.append(math.degrees(got["sigma_yaw"]))
        diff = max(diff, abs(got["odom_sigma"] - r["archived_sigma_m"]))
        g = groups.setdefault((r["batch"], r["name"], r["goal"], r["door_closed"]), Counter())
        g["n"] += 1
        g["archived_ok"] += r["archived_ok"]
        g["reached"] += r["reached"]
        g["docked"] += r["docked"]
        g["why_" + str(got["code"])] += 1
        for k in ("odom", "tags", "any1", "seen"):
            g[k] += got[k]
            g[k + "_bad"] += got[k] and not r["reached"]
            g[k + "_miss"] += r["reached"] and not got[k]
        g["w"], g["w1"] = max(g["w"], got["tags_worst"]), max(g["w1"], got["any1_worst"])
    print(f"重算和存檔的預估最多差 {diff:.3f} m；放不放行相同 {same}／{len(yaws)}；反推的航向不確定度 {min(yaws):.1f}～{max(yaws):.1f}°")
    print("| 批次 | 組 | 從哪裡回來 | 趟數 | 實際走到座前 | 接上 | 放行：存檔 | 之前 | 算標籤 | 少一張也過 | 現在 | 最大（算標籤／少一張） |\n|" + "---|" * 12)
    for (b, name, goal, door), g in groups.items():
        print(f"| {b} | {name} | {goal}{'，門關著' if door else ''} | {g['n']} | {g['reached']} | {g['docked']} | {g['archived_ok']} | {g['odom']} | {g['tags']} | {g['any1']} | {g['seen']} | {g['w']}／{g['w1']} |")
    tot = Counter()
    for g in groups.values():
        tot.update({k: v for k, v in g.items() if k not in ("w", "w1")})
    print(dict(tot))
    return 0


if __name__ == "__main__":
    sys.exit(main())
