"""叫人起床的一趟來回（ADR-0035 批 5）：出座 → 目的地 → 回充電座 → 插座確認，標籤定位開與關各跑。
**平面運動學模擬＋合成的家＋mock 標籤、mock 前方鏡頭、mock 插座**；沒有影像辨識、沒有 duckd、沒有實機。

    python -m tracks_sim.errand_study --time          # 量單趟時間
    python -m tracks_sim.errand_study --seeds 20 --out study.json

導航的設定和 `tapgo run --errand` 一樣（0.06 m/s、0.29 rad/s、前方鏡頭、門口檢查），去和回各一個導航器，
中間只接位置與不確定度（和位姿檔一樣）。出發前的「太遠」檢查**另外記**（`allowed`）：檢查不放行時實機不會出發，
這裡照樣走下去，才看得出是檢查太保守還是真的走不到。叫人的停留時間（最多 90 s）不算在時間裡。
"""

from __future__ import annotations

import argparse
import json
import math
import resource
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace

import numpy as np

from duck_nav import errand as ER
from duck_nav import tapgo as T
from duck_nav.gait import CONTROL_DT
from duck_nav.geometry import Pose2D
from duck_nav.mock_sensors import HeadTagCamera, MockDockContact, MockFrontCamera
from duck_nav.navigator import BASE_TO_CONTACT_M
from duck_nav.runner import stage1_navigator
from duck_nav.tagview import HEAD_UP_DEG, LOOK_DOWN_DEG
from duck_nav.types import SensorFrame

from .body import SlipConfig, TrackedBody
from .loop import synthetic_home
from .tag_study import ARRIVED_M, LAYOUTS, with_tags

#: near：客廳裡；hall：走廊；room：走廊再過一道門，停在門內 0.8 m
GOALS = {"near": (1.4, 2.2), "hall": (2.6, 3.5), "room": (1.6, 4.8)}
#: 標籤的貼法：3 張（家旁邊、房間裡、門旁），以及再加一張在充電座正上方
ERRAND_LAYOUTS = {"none": [], "tags3": LAYOUTS["end2_door1"], "tags3_dock": LAYOUTS["end2_door1"] + [(0.001, 1.5, 0.0)]}
CLOSED_DOOR = (1.2, 3.97, 2.0, 4.03)
PLUG_EVERY_S = 10.0


class ErrandLoop:
    def __init__(self, layout: str, seed: int, door_closed: bool = False):
        base = synthetic_home()
        self.map = replace(with_tags(base, ERRAND_LAYOUTS[layout], 0.15, 0.9), dock=base.dock)
        self.tags_on = layout != "none"
        rng = np.random.default_rng(seed + 5000)
        slip = SlipConfig(yaw_eff=0.61, gyro_bias=float(rng.normal(0, 0.001)))
        d = T.dock_base(self.map.dock)
        # 停在座上的真實位置也有一點誤差（假設值）
        self.body = TrackedBody(self.map, Pose2D(d.x, d.y + rng.normal(0, 0.005), d.yaw + rng.normal(0, 0.01)), seed=seed, slip=slip)
        self.tagcam = HeadTagCamera(self.map, seed=seed + 1)
        self.walls = [s.rect for s in self.map.structures]
        if door_closed:
            self.body.extra_boxes = [CLOSED_DOOR]
            self.tagcam.extra_boxes = [(CLOSED_DOOR, 2.0)]
            self.walls.append(CLOSED_DOOR)
        self.front = MockFrontCamera(lambda: self.body.true_pose)
        self.contact = MockDockContact(self.map, BASE_TO_CONTACT_M)
        self.reads: list[tuple[float, bool]] = []
        self.pitch, self.n = LOOK_DOWN_DEG, 0
        self.start = T.PoseState(d, 0.01, 0.04, "dock", maybe_on_dock=True)

    def _dock_power(self, t: float) -> dict | None:
        on = self.contact.update(self.body.true_pose)
        if not self.reads or t - self.reads[-1][0] >= PLUG_EVERY_S:
            self.reads.append((t, on))
        if len(self.reads) < 2:
            return None
        (t1, a), (t2, b) = self.reads[-2:]
        state = "drawing" if a and b else "idle" if not a and not b else "unknown"
        return {"state": state, "source": "lan", "usable": state != "unknown", "usable_why": None if state != "unknown" else "plug_unknown",
                "received_age_s": 0.5, "age_s": t - t2, "oldest_age_s": t - t1, "why": None, "valid_s": 60}

    def _front(self, t: float):
        p = self.body.true_pose
        # 只留附近的牆（看得到 1.43 m），省時間
        self.front.boxes = [r for r in self.walls if math.hypot(max(r[0] - p.x, 0, p.x - r[2]), max(r[1] - p.y, 0, p.y - r[3])) < 1.6]
        self.front.mode = "ok" if abs(self.pitch - LOOK_DOWN_DEG) < 5.0 else "head_pose"
        return self.front.poll(t)

    def leg(self, name: str, goal, max_s: float = 1200.0) -> dict:
        """一段（`go`／`return`）＝一次 `tapgo run --errand`。結束後 `self.start` 是下一段的起點（同位姿檔）。"""
        st, b = self.start, self.body
        home = name == "return"
        gx, gy = T.home_dock_goal(self.map, ER.SPEED, ER.TURN_RATE)[:2] if home else goal
        dcfg = T.DockCfg()
        from_ = replace(st, pose=T.undock_end(self.map.dock, dcfg.undock_m), maybe_on_dock=False) if st.maybe_on_dock else st
        chk = T.Checker(self.map, speed=ER.SPEED, turn_rate=ER.TURN_RATE).check(from_, gx, gy, None, here_ok=home, suggest=False)
        nav = stage1_navigator(self.map, speed=ER.SPEED, turn_rate=ER.TURN_RATE, dr_max_distance_m=T.DEFAULT_MAX_DISTANCE, front_vision=True, door_check=True,
                               tag_localization=self.tags_on, dock_confirm_origin="voice", mission_timeout_s=max_s)
        nav.mock = True
        nav.loc.set_pose(st.pose, st.sigma_xy, st.sigma_yaw)
        nav.on_dock = st.maybe_on_dock
        t0, hits0, n_arm, events = b.t, b.collisions, len(b.arm_entries), []
        r = nav.return_home() if home else nav.go_to_point(gx, gy)
        assert r["status"] == "accepted", r
        settle = 50
        while (nav.mission is not None or settle > 0) and b.t - t0 < max_s + 5:
            settle -= nav.mission is None
            up = HEAD_UP_DEG if nav.looking_up else LOOK_DOWN_DEG
            self.pitch += max(-15.0 * CONTROL_DT, min(15.0 * CONTROL_DT, up - self.pitch))
            seen = self.tagcam.observe(b.true_pose, self.pitch) if self.tags_on and self.pitch > LOOK_DOWN_DEG + 5 and self.n % 10 == 0 else []
            f = SensorFrame(t=b.t, dt=CONTROL_DT, tags=seen, gyro_z=b.gyro_z, applied_cmd=tuple(b.cmd), stepping=bool(b.stepping),
                            moving=bool(b.stepping), track_speed=abs(b.vl + b.vr) / 2, head_down=abs(self.pitch - LOOK_DOWN_DEG) < 5.0,
                            front=self._front(b.t), dock_power=self._dock_power(b.t))
            out = nav.step(f)
            events += out.events
            b.apply(out)
            self.n += 1
        m, pose = nav.last_mission, nav.loc.pose
        data = next((e.get("data") or {} for e in reversed(events) if e["event"] in ("mission_done", "mission_failed")), {})
        ok, trusted = m.status == "done", bool(nav.loc.localized)
        e = ER.summarize(name, started=True, ok=ok, reason=m.reason, cause=data.get("cause"), data=data, duck_map=self.map, pose=pose,
                         trusted=trusted, goal_xy=None if home else goal)
        self.start = T.PoseState(pose, nav.loc.pos_sigma, nav.loc.yaw_sigma, "mission_end", maybe_on_dock=home and ok)
        p = b.true_pose
        # 真的有沒有做到：地點看真實距離，回充看真實的接觸
        real = self.contact.update(p) if home else math.hypot(p.x - gx, p.y - gy) <= ARRIVED_M
        return {"code": e["code"], "call": e["call"], "real": bool(real), "allowed": bool(chk["ok"]), "deny": chk.get("code"),
                "predicted_sigma_m": chk.get("predicted_sigma_m"), "reason": m.reason, "cause": data.get("cause") or data.get("detail"),
                "limit": data.get("limit"), "phase": data.get("phase"), "attempts": m.dock_attempts,
                "arms": [{k: round(v, 4) for k, v in a.items()} for a in b.arm_entries[n_arm:]], "time_s": b.t - t0, "sigma_m": nav.loc.pos_sigma,
                "est_err_m": math.hypot(p.x - pose.x, p.y - pose.y), "true_xy": [round(p.x, 2), round(p.y, 2)],
                "fixes": sum((q.get("data") or {}).get("detail") == "tag_fix" for q in events), "hits": b.collisions - hits0,
                "door_view": data.get("door_view")}


def why_not_docked(leg: dict) -> str | None:
    """回程沒接上的原因：`position`＝還沒開始倒退就因為位置估不準停住；`arms`＝倒退時車尾碰到扶手；
    `short`＝倒到底，沒碰扶手也沒接上；`other`＝其他。"""
    if leg["code"] == "docked":
        return None if leg["real"] else "other"
    if any(a["hits"] for a in leg["arms"]) or (leg["attempts"] and leg["hits"]):
        return "arms"
    if leg["attempts"]:
        return "short"
    return "position" if leg["cause"] == "dead_reckoning_limit" else "other"


def rss_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1e6 if sys.platform == "darwin" else 1e3)


def trip(job: dict) -> dict:
    lp = ErrandLoop(job["layout"], job["seed"], job.get("door_closed", False))
    go = lp.leg("go", GOALS[job["goal"]])
    return {**job, "go": go, "back": lp.leg("return", None) if go["call"] != "none" else None, "rss_mb": rss_mb()}


def summary(rows: list[dict]) -> dict:
    want = "door_closed" if rows[0].get("door_closed") else "arrived"
    gos, backs = [r["go"] for r in rows], [r["back"] for r in rows if r["back"]]

    def whole(r):  # 去到該到的地方（門關著時＝停在門口說門關著），而且真的接上充電座
        return r["go"]["code"] == want and (want == "door_closed" or r["go"]["real"]) and r["back"] is not None \
            and r["back"]["code"] == "docked" and r["back"]["real"]

    def count(ls):
        c: dict = {}
        for leg in ls:
            k = leg["code"] + (f":{leg['cause'] or leg['reason']}" if leg["code"] in ("not_reached", "return_failed", "dock_unconfirmed") else "")
            c[k] = c.get(k, 0) + 1
        return dict(sorted(c.items()))

    done = [r for r in rows if whole(r)]
    why: dict = {}
    for b in backs:
        k = why_not_docked(b)
        if k:
            why[k] = why.get(k, 0) + 1
    first = [b["arms"][0] for b in backs if b["arms"]]  # 每趟第一次進到扶手之間時的偏差（真實值）
    t = [r["go"]["time_s"] + r["back"]["time_s"] for r in done]
    return {"n": len(rows), "whole_ok": len(done), "whole_ok_allowed": sum(r["go"]["allowed"] and r["back"]["allowed"] for r in done),
            "go_allowed": sum(g["allowed"] for g in gos), "back_allowed": sum(b["allowed"] for b in backs), "back_n": len(backs),
            "go": count(gos), "back": count(backs), "go_wrong_ok": sum(g["code"] == "arrived" and not g["real"] for g in gos),
            "dock_wrong_ok": sum(b["code"] == "docked" and not b["real"] for b in backs),
            "why_not_docked": dict(sorted(why.items())),
            "first_entry_lat_mm_p50_p95": [round(1000 * float(np.percentile([abs(a["lateral_m"]) for a in first], q)), 1) for q in (50, 95)] if first else None,
            "first_entry_yaw_deg_p50_p95": [round(math.degrees(float(np.percentile([abs(a["yaw_rad"]) for a in first], q))), 1) for q in (50, 95)] if first else None,
            "touched": sum(leg["hits"] > 0 for leg in gos + backs), "time_s_p50": round(float(np.median(t))) if t else None,
            "time_s_max": round(max(t)) if t else None,
            "go_time_p50": round(float(np.median([g["time_s"] for g in gos]))), "fixes": round(sum(leg["fixes"] for leg in gos + backs) / len(rows), 1)}


def entry_errors(rows: list[dict], first_only: bool = False) -> dict:
    """車尾每次進到扶手前緣時的真實偏差（同一趟重試的也算；`first_only`＝每趟只算第一次）：左右 mm 與航向度，中位數與 95%。"""
    a = [x for r in rows if r["back"] for x in r["back"]["arms"][: 1 if first_only else None]]
    if not a:
        return {"n": 0}
    lat, yaw = [abs(1000 * x["lateral_m"]) for x in a], [abs(math.degrees(x["yaw_rad"])) for x in a]
    return {"n": len(a), "lat_mm_p50_p95": [round(float(np.percentile(lat, q)), 1) for q in (50, 95)],
            "yaw_deg_p50_p95": [round(float(np.percentile(yaw, q)), 1) for q in (50, 95)]}


def report(d: dict) -> dict:
    """驗證紀錄裡的數字，全部從結果檔的逐趟資料重算（`--report 結果檔`）。"""
    rows = d["rows"]
    far = [r["back"] for r in rows if r["goal"] != "near" and r["back"]]
    lays = list(dict.fromkeys(r["layout"] for r in rows))
    return {"n": len(rows), "go_touched": sum(r["go"]["hits"] > 0 for r in rows), "back_touched": sum(r["back"]["hits"] > 0 for r in rows if r["back"]),
            "docked": sum(r["back"]["code"] == "docked" and r["back"]["real"] for r in rows if r["back"]),
            "far_back_denied": sum(not b["allowed"] for b in far), "distance_limit": sum(r["back"]["limit"] == "distance" for r in rows if r["back"]),
            "go_time_s_p50": {f"{r}:{lay}": round(float(np.median([x["go"]["time_s"] for x in rows if x["goal"] == r and x["layout"] == lay and not x["door_closed"]])))
                              for r in ("near", "hall", "room") for lay in lays},
            "back_time_s_p50": {f"{g}{':closed' if c else ''}:{lay}": round(float(np.median([x["back"]["time_s"] for x in rows if (x["goal"], x["door_closed"], x["layout"]) == (g, c, lay)])))
                                for g, c in (("near", False), ("hall", False), ("room", False), ("room", True)) for lay in lays},
            "entry_errors": {lay: entry_errors([r for r in rows if r["layout"] == lay]) for lay in lays},
            "groups": [{k: g[k] for k in ("layout", "goal", "door_closed")} | summary([r for r in rows if r["g"] == i]) for i, g in enumerate(d["groups"])]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--time", action="store_true")
    ap.add_argument("--seeds", type=int, default=20)
    ap.add_argument("--first-seed", type=int, default=0)
    ap.add_argument("--workers", type=int, default=5)
    ap.add_argument("--out")
    ap.add_argument("--report", help="不跑模擬：從結果檔重算驗證紀錄裡的數字")
    a = ap.parse_args(argv)
    if a.report:
        with open(a.report, encoding="utf-8") as f:
            print(json.dumps(report(json.load(f)), ensure_ascii=False, indent=1))
        return 0
    if a.time:
        for layout, goal, closed in (("none", "near", False), ("none", "room", False), ("tags3", "room", False), ("tags3", "room", True)):
            t = time.time()
            r = trip({"layout": layout, "goal": goal, "seed": 0, "door_closed": closed})
            print(f"{time.time() - t:.1f} s", json.dumps(r, ensure_ascii=False))
        return 0
    groups = [{"layout": lay, "goal": g, "door_closed": c} for g, c in (("near", False), ("hall", False), ("room", False), ("room", True))
              for lay in ERRAND_LAYOUTS]
    jobs = [{**g, "seed": s, "g": i} for i, g in enumerate(groups) for s in range(a.first_seed, a.first_seed + a.seeds)]
    t0 = time.time()
    with ProcessPoolExecutor(a.workers) as ex:
        rows = list(ex.map(trip, jobs, chunksize=2))
    res = [{**g, **summary([r for r in rows if r["g"] == i])} for i, g in enumerate(groups)]
    for r in res:
        print(json.dumps(r, ensure_ascii=False))
    run = {"wall_s": round(time.time() - t0), "worker_rss_mb_max": round(max(r["rss_mb"] for r in rows))}
    print(json.dumps(run))
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump({"mock": True, "first_seed": a.first_seed, "seeds": a.seeds, "run": run, "groups": res, "rows": rows}, f, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
