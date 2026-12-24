"""標籤貼在哪、貼幾張、多久停一次（ADR-0037）。**平面運動學模擬＋合成的家＋mock 標籤觀測**，沒有影像辨識、沒有實機。

    python -m tracks_sim.tag_study --time          # 量單趟時間
    python -m tracks_sim.tag_study --seeds 20 --out study.json

一趟＝從家出發到目的地，再帶著到達時的估計位置與不確定度回家（和 `tapgo` 的位姿檔一樣）。
導航是第一階段的設定（`stage1_navigator`，0.06 m/s、0.29 rad/s），頭的俯仰以 15°/s 移動。
出發前的「太遠」檢查（`tapgo`）沒有套用：這裡要看的是真的走下去會怎樣。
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

from duck_nav.gait import CONTROL_DT
from duck_nav.geometry import Pose2D
from duck_nav.mapfile import DuckMap, Tag
from duck_nav.mock_sensors import HeadTagCamera
from duck_nav.runner import stage1_navigator
from duck_nav.tagview import HEAD_UP_DEG, LOOK_DOWN_DEG
from duck_nav.types import SensorFrame

from .body import SlipConfig, TrackedBody
from .loop import synthetic_home

START = Pose2D(0.50, 1.5, 0.0)
E, N, W, S = 0.0, math.pi / 2, math.pi, -math.pi / 2
#: 路徑約 3.0 m（走廊）與 4.1 m（要穿過兩個門）的目的地
GOALS = {"hall": (2.6, 3.5), "room": (1.6, 4.8)}
#: 門旁邊的牆，兩面各一張（門框邊緣外 0.2 m）
DOOR_TAGS = [(2.7, 2.949, S), (2.7, 3.051, N), (2.2, 3.949, S), (2.2, 4.051, N)]
#: 家旁邊與房間裡各一張
END_TAGS = [(0.001, 2.3, E), (0.001, 4.8, E)]
#: 沿牆等距貼用的牆：(起點, 方向, 長度, 面朝)。只放車會經過的客廳、走廊西段、目的地房間南段
WALLS = [((0.001, 1.9), (0, 1), 1.0, E), ((0.1, 2.949), (1, 0), 1.3, S), ((2.6, 2.949), (1, 0), 1.3, S), ((3.949, 0.3), (0, 1), 2.5, W),
         ((0.3, 0.001), (1, 0), 2.2, N), ((0.1, 3.051), (1, 0), 1.3, N), ((2.6, 3.051), (1, 0), 1.4, N), ((2.1, 3.949), (1, 0), 1.9, S),
         ((0.1, 3.949), (1, 0), 1.0, S), ((0.001, 3.1), (0, 1), 0.8, E), ((0.001, 4.1), (0, 1), 1.4, E), ((2.1, 4.051), (1, 0), 1.3, N),
         ((3.449, 4.1), (0, 1), 1.9, W)]


def along_walls(spacing: float) -> list:
    """每面牆至少中間一張；長的牆照間距貼。"""
    out = []
    for (x, y), (ux, uy), length, face in WALLS:
        n = max(1, int(round(length / spacing)))
        for i in range(n):
            d = (i + 0.5) * length / n
            out.append((x + ux * d, y + uy * d, face))
    return out


LAYOUTS = {"end2_door1": END_TAGS + DOOR_TAGS[2:3], "door4": DOOR_TAGS, "door4_end2": DOOR_TAGS + END_TAGS, "door2_hall": DOOR_TAGS[1:3], "wall_2.0m": along_walls(2.0), "wall_1.0m": along_walls(1.0)}


def with_tags(m: DuckMap, layout, size: float, z: float) -> DuckMap:
    return replace(m, tags={i: Tag(i, size, x, y, z, yaw) for i, (x, y, yaw) in enumerate(layout)}, dock=None)


class TagLoop:
    """第一階段導航器＋履帶平面車身＋會低頭抬頭的合成標籤鏡頭。"""

    def __init__(self, nav_map: DuckMap, seed: int, true_map: DuckMap | None = None, extra_boxes=(), start: Pose2D = START,
                 tags_on: bool = True, sigma0: float = 0.02, tell: bool = True, hide_first: bool = False, **nav_kw):
        rng = np.random.default_rng(seed + 5000)
        slip = SlipConfig(yaw_eff=0.61, gyro_bias=float(rng.normal(0, 0.001)))
        self.nav = stage1_navigator(nav_map, speed=0.06, turn_rate=0.29, tag_localization=tags_on, dr_max_distance_m=10.0, **nav_kw)
        self.nav.mock = True
        self.nav.on_dock = False
        self.nav.loc.set_pose(start, sigma0, 0.05)
        # 人擺的起點也有誤差（和導航相信的 `sigma0`、0.05 rad 一致）
        real = Pose2D(start.x + rng.normal(0, sigma0), start.y + rng.normal(0, sigma0), start.yaw + rng.normal(0, 0.05))
        self.body = TrackedBody(true_map or nav_map, real, seed=seed, slip=slip)
        self.cam = HeadTagCamera(true_map or nav_map, seed=seed + 1)
        self.cam.extra_boxes = list(extra_boxes)
        self.pitch, self.n = LOOK_DOWN_DEG, 0
        #: `tell`：告訴導航哪些影像真的看了（False＝不會把看不到的標籤當成不在）；`hide_first`：第一次停車打算看的標籤實際上都不在
        self.tell, self.hide_first = tell, hide_first
        self.moved_head_up = 0.0
        self.events: list[dict] = []
        self.tags_seen_moving = 0

    def step(self) -> None:
        b, nav = self.body, self.nav
        goal = HEAD_UP_DEG if nav.looking_up else LOOK_DOWN_DEG
        self.pitch += max(-15.0 * CONTROL_DT, min(15.0 * CONTROL_DT, goal - self.pitch))
        tags, views = [], 0
        if self.hide_first and nav._tag_scan is not None:
            gone, self.hide_first = {i for i, _ in nav._tag_scan.views}, False
            self.cam.map = replace(self.cam.map, tags={i: t for i, t in self.cam.map.tags.items() if i not in gone})
        # 抬頭時 5 Hz；低頭移動時只是統計看不看得到，1 Hz 就夠
        if self.n % (10 if self.pitch > LOOK_DOWN_DEG + 5.0 else 50) == 0:
            tags = self.cam.observe(b.true_pose, self.pitch)
            views = int(abs(self.pitch - HEAD_UP_DEG) < 1.0)  # 頭到位才算真的看了
            if b.stepping and tags:
                self.tags_seen_moving += 1
        if b.stepping and self.pitch > LOOK_DOWN_DEG + 5.0:
            self.moved_head_up += CONTROL_DT
        f = SensorFrame(t=b.t, dt=CONTROL_DT, tags=tags, gyro_z=b.gyro_z, applied_cmd=tuple(b.cmd), stepping=bool(b.stepping),
                        track_speed=abs(b.vl + b.vr) / 2, head_down=abs(self.pitch - LOOK_DOWN_DEG) < 5.0,
                        tag_views=views if self.tell else None)
        out = nav.step(f)
        self.events += out.events
        b.apply(out)
        self.n += 1

    def go(self, x: float, y: float, max_s: float = 900.0) -> dict:
        n0, t0, hits0 = len(self.events), self.body.t, self.body.collisions
        assert self.nav.go_to_point(x, y)["status"] == "accepted"
        while self.nav.mission is not None and self.body.t - t0 < max_s:
            self.step()
        for _ in range(50):  # 等車停穩
            self.step()
        m, p, e = self.nav.last_mission, self.body.true_pose, self.nav.loc.pose
        ev = [q for q in self.events[n0:] if (q.get("data") or {}).get("detail") in ("tag_fix", "tag_not_seen")]
        last = next((q for q in reversed(self.events) if q["event"] in ("mission_done", "mission_failed")), {})
        return {"ok": m.status == "done", "reason": m.reason, "cause": (last.get("data") or {}).get("cause"),
                "err_m": math.hypot(p.x - x, p.y - y), "est_err_m": math.hypot(p.x - e.x, p.y - e.y),
                "sigma_m": self.nav.loc.pos_sigma, "time_s": self.body.t - t0, "stops": len(ev),
                "fixes": sum(q["data"]["detail"] == "tag_fix" for q in ev),
                "rejected": sum(len(q["data"]["tags_rejected"]) for q in ev),
                "used": [i for q in ev for i in q["data"]["tags_used"]], "hits": self.body.collisions - hits0}


def round_trip(job: dict) -> dict:
    """job：layout、size、z、goal、seed，選填 soft、place_sigma（標籤量錯）、misread、hide、sigma0、tell、hide_first、off（不找標籤）。"""
    rng = np.random.default_rng(job["seed"] + 9000)
    base = synthetic_home()
    layout = LAYOUTS.get(job["layout"], [])
    nav_map = with_tags(base, layout, job.get("size", 0.15), job.get("z", 0.9))
    true_map = nav_map
    ps = job.get("place_sigma", 0.0)
    bad = job.get("place_off", 0.0)
    if ps or bad:
        tags = {}
        for i, t in nav_map.tags.items():
            off = bad if i == job.get("bad_tag", 0) else 0.0  # 沿牆的方向整張貼錯
            tags[i] = replace(t, x=t.x + (off + rng.normal(0, ps)) * abs(math.sin(t.yaw)), y=t.y + (off + rng.normal(0, ps)) * abs(math.cos(t.yaw)),
                              yaw=t.yaw + rng.normal(0, math.radians(2.0) if ps else 0.0))
        true_map = replace(nav_map, tags=tags)
    kw = {"tag_soft_sigma_m": job["soft"]} if "soft" in job else {}
    hide = set(job.get("hide", ()))
    if hide:
        true_map = replace(true_map, tags={i: t for i, t in true_map.tags.items() if i not in hide})
    kw |= {k: job[k] for k in ("sigma0", "tell", "hide_first") if k in job}
    lp = TagLoop(nav_map, job["seed"], true_map=true_map, tags_on=job["layout"] != "none" and not job.get("off"), **kw)
    lp.cam.pitch_err += job.get("pitch_bias_deg", 0.0)
    lp.cam.misread = {int(k): v for k, v in job.get("misread", {}).items()}
    gx, gy = GOALS[job["goal"]]
    out = lp.go(gx, gy)
    back = lp.go(START.x, START.y) if out["ok"] else None
    return {**job, "out": out, "back": back, "moved_head_up_s": lp.moved_head_up, "tags_seen_moving": lp.tags_seen_moving}


#: 真實位置離目的地這麼近才算真的到了（m）。導航自己說到了不算數：碰到門框、位置估錯時它也會說到了
ARRIVED_M = 0.30


def summary(rows: list[dict]) -> dict:
    outs = [r["out"] for r in rows]
    backs = [r["back"] for r in rows if r["back"]]
    legs = outs + backs
    good = [leg for leg in legs if leg["ok"] and leg["err_m"] <= ARRIVED_M]
    causes: dict = {}
    used: dict = {}
    for leg in legs:
        if not leg["ok"]:
            k = leg["cause"] or leg["reason"]
            causes[k] = causes.get(k, 0) + 1
        for i in leg["used"]:
            used[i] = used.get(i, 0) + 1

    def err(ls):
        v = [leg["err_m"] for leg in ls if leg["ok"]]
        return [round(float(np.percentile(v, q)), 2) for q in (50, 95)] if v else None

    return {"n": len(rows), "out_real": sum(o in good for o in outs), "back_real": sum(b in good for b in backs),
            "wrong_ok": sum(leg["ok"] and leg["err_m"] > ARRIVED_M for leg in legs), "touched_trips": sum(leg["hits"] > 0 for leg in legs),
            "out_err_p50_p95": err(outs), "back_err_p50_p95": err(backs), "stops": round(float(np.mean([leg["stops"] for leg in legs])), 1),
            "time_s": round(float(np.mean([leg["time_s"] for leg in legs]))), "rejected": sum(leg["rejected"] for leg in legs), "fail": causes,
            "used": dict(sorted(used.items())), "seen_moving": sum(r["tags_seen_moving"] for r in rows),
            "moved_head_up_s": round(sum(r["moved_head_up_s"] for r in rows), 2)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--time", action="store_true", help="只量單趟時間與記憶體")
    ap.add_argument("--seeds", type=int, default=20)
    ap.add_argument("--first-seed", type=int, default=0)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--jobs", help="JSON 檔：[{name, layout, …}]；沒給用內建的貼法比較")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    if a.time:
        for goal in GOALS:
            for layout in ("none", "door4_end2"):
                t = time.time()
                r = round_trip({"layout": layout, "goal": goal, "seed": 0})
                print(layout, goal, f"{time.time() - t:.1f} s", json.dumps({k: r[k] for k in ("out", "back", "moved_head_up_s", "tags_seen_moving")}))
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1e6 if sys.platform == "darwin" else 1e3)
        print(f"記憶體最高 {rss:.0f} MB")
        return 0
    groups = json.loads(open(a.jobs, encoding="utf-8").read()) if a.jobs else [{"layout": k} for k in ("none", *LAYOUTS)]
    jobs = [{**g, "goal": goal, "seed": s, "g": i} for i, g in enumerate(groups) for goal in GOALS for s in range(a.first_seed, a.first_seed + a.seeds)]
    with ProcessPoolExecutor(a.workers) as ex:
        rows = list(ex.map(round_trip, jobs, chunksize=4))
    res = []
    for i, g in enumerate(groups):
        for goal in GOALS:
            s_ = summary([r for r in rows if r["g"] == i and r["goal"] == goal])
            res.append({**g, "tags": len(LAYOUTS.get(g["layout"], [])), "goal": goal, **s_})
            print(json.dumps(res[-1], ensure_ascii=False))
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump({"mock": True, "first_seed": a.first_seed, "seeds": a.seeds, "groups": res}, f, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
