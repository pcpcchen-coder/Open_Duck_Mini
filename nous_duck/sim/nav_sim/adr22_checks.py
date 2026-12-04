"""ADR-0022 §5.3（走路匯流排交接）相關的模擬檢查。全部是**模擬值**，重量是估計。

    cd nous_duck/sim
    .venv/bin/python -m nav_sim.adr22_checks --out /tmp/adr22.json     # 12 核約 5 分鐘

三件事：

1. **回充對質量的敏感度**：用現在的頭、新頭殼的質量跑「充電座 → 房間 → return_home」，
   步態反應表用上游質量量的（導航目前內建的）或依該質量重量的。
2. **導航跑多快才夠**：導航每 N 個 20 ms 週期才 step 一次、`applied_cmd` 延遲幾個週期，
   陀螺儀給瞬間值或區間平均。
3. **啟動時腿軟**：上游 `RLWalk` 啟動時 kp 降到 2（舵機單位，正常 30）約 1 秒。在模型裡把 kp 降到
   13.37 × 2 / 30 ≈ 0.89（同比例）或 2.0，維持站姿目標 1 秒，再接回策略，看會不會跌倒。
   模型的舵機沒有齒輪的靜摩擦，這一項**比實機悲觀**，只能拿來比較不同質量。
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

PLACES = ["brother_room", "study_room", "brother_bedside", "living_room", "hallway"]


def trip(args) -> dict:
    seed, place, mass, nav_every, cmd_delay, gait_path, trim, gyro_mean = args
    from duck_nav.gait import GaitModel
    from duck_nav.navigator import NavConfig
    from duck_nav.types import NavOutput
    from walk_sim.mass import budget_items, load_budget

    from .loop import make_mujoco_loop, sim_dock_trim

    kw = {"model_kw": {"mass_items": tuple(budget_items(load_budget(mass), "nominal"))}} if mass else {}
    loop = make_mujoco_loop(seed=seed, config=NavConfig(dock_lateral_trim_m=sim_dock_trim() if trim is None else trim), **kw)
    if gait_path:
        loop.nav.gait = GaitModel.load(gait_path)
    hist = collections.deque([(0.0, 0.0, 0.0)] * (cmd_delay + 1), maxlen=cmd_delay + 1)
    out, gyro, times = NavOutput(), [], []

    def run(max_s: float) -> None:
        nonlocal out
        import time

        for n in range(int(max_s / 0.02)):
            gyro.append(loop.body.gyro_z)
            if n % nav_every == 0:
                fr = loop.frame()
                fr.dt = 0.02 * nav_every
                fr.applied_cmd = hist[0]
                if gyro_mean:
                    fr.gyro_z = float(np.mean(gyro[-nav_every:]))
                t0 = time.perf_counter()
                out = loop.nav.step(fr)
                times.append(time.perf_counter() - t0)
                loop.result.events += out.events
                out.events = []
            loop.body.apply(out)
            hist.append(tuple(loop.body.cmd))
            loop.n += 1
            if loop.nav.mission is None:
                break

    loop.nav.go_to(place)
    run(300)
    go_ok = loop.result.events[-1]["event"] == "mission_done"
    loop.dock.reset()
    loop.nav.return_home()
    run(400)
    last = loop.result.events[-1]
    ent = loop.dock.entries
    return {
        "case": {"mass": mass or "upstream", "nav_hz": 50 / nav_every, "applied_cmd_delay_ms": cmd_delay * 20, "gait_table": "remeasured" if gait_path else "upstream", "dock_trim_m": trim, "gyro": "interval_mean" if gyro_mean else "instant"},
        "go_to": go_ok,
        "home": last["event"] == "mission_done" and last["data"].get("kind") == "return_home",
        "reason": last.get("reason"),
        "attempts": last.get("data", {}).get("attempts"),
        "first_lat_mm": round(ent[0]["lateral_m"] * 1000, 1) if ent else None,
        "fallen": bool(loop.body.fallen),
        "step_ms_mean": round(1000 * float(np.mean(times)), 3),
        "step_ms_max": round(1000 * float(np.max(times)), 2),
    }


def soft_start(args) -> dict:
    mass, kp_soft, secs, on_dock = args
    import mujoco

    from duck_nav.geometry import Pose2D
    from duck_nav.types import NavOutput
    from walk_sim.mass import budget_items, load_budget

    from .loop import synthetic_home
    from .scene import MujocoBody

    kw = {"model_kw": {"mass_items": tuple(budget_items(load_budget(mass), "nominal"))}} if mass else {}
    body = MujocoBody(synthetic_home(), start=None if on_dock else Pose2D(2.0, 1.4, 0.0), seed=0, obs_noise=False, **kw)
    sim = body.sim
    z0 = body.info.z
    kp0 = sim.m.actuator_gainprm[:, 0].copy()
    sim.m.actuator_gainprm[:, 0] = kp_soft
    sim.m.actuator_biasprm[:, 1] = -kp_soft
    zs, tilt = [], []
    for _ in range(int(secs * 50)):
        for _ in range(10):
            mujoco.mj_step(sim.m, sim.d)
        sim.steps += 1
        body.info = sim.info()
        zs.append(body.info.z)
        tilt.append(body.info.tilt_deg)
    sim.m.actuator_gainprm[:, 0] = kp0
    sim.m.actuator_biasprm[:, 1] = -kp0
    after = []
    for _ in range(150):
        body.apply(NavOutput())
        after.append(body.info)
    return {"mass": mass or "upstream", "kp_soft_model": round(kp_soft, 3), "seconds": secs, "on_dock": on_dock, "sag_mm": round((z0 - min(zs)) * 1000, 1),
            "tilt_max_soft_deg": round(max(tilt), 1), "fallen_after": bool(after[-1].fallen)}


def remeasure_gait(args) -> tuple[str, str]:
    mass, out_dir = args
    from walk_sim import measure
    from walk_sim.mass import budget_items, load_budget
    from walk_sim.model import ModelOptions
    from walk_sim.sim import SimOptions

    opts = ModelOptions(mass_items=tuple(budget_items(load_budget(mass), "nominal")))
    orig = measure.WalkSim
    measure.WalkSim = lambda *a, **k: orig(SimOptions(model=opts))
    try:
        t = measure.gait_table()
    finally:
        measure.WalkSim = orig
    p = Path(out_dir) / f"gait_{mass.split('.')[0]}.json"
    p.write_text(json.dumps(t, ensure_ascii=False), encoding="utf-8")
    return mass, str(p)


def summarize(rows: list[dict]) -> list[dict]:
    g = collections.defaultdict(list)
    for r in rows:
        g[json.dumps(r["case"], ensure_ascii=False)].append(r)
    return [
        {
            "case": json.loads(k),
            "n": len(v),
            "go_to_ok": sum(x["go_to"] for x in v),
            "return_home_ok": sum(x["home"] for x in v),
            "docked_first_attempt": sum(1 for x in v if x["home"] and x["attempts"] == 1),
            "falls": sum(x["fallen"] for x in v),
            "first_entry_lateral_mm": [x["first_lat_mm"] for x in v],
            "fail_reasons": [x["reason"] for x in v if not x["home"]],
            "nav_step_ms_mean": round(float(np.mean([x["step_ms_mean"] for x in v])), 3),
            "nav_step_ms_max": max(x["step_ms_max"] for x in v),
        }
        for k, v in g.items()
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m nav_sim.adr22_checks")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--trips", type=int, default=10)
    ap.add_argument("--workers", type=int, default=12)
    a = ap.parse_args(argv)
    tmp = a.out.parent
    cur, new = "p3_current_head.json", "p3_new_head_shell.json"
    with ProcessPoolExecutor(a.workers) as ex:
        gaits = dict(ex.map(remeasure_gait, [(cur, tmp), (new, tmp)]))
        jobs = []
        for i in range(a.trips):
            s, pl = 400 + i, PLACES[i % 5]
            for mass in (None, cur, new):
                jobs.append((s, pl, mass, 1, 0, None, None, False))
            for m in (cur, new):
                jobs.append((s, pl, m, 1, 0, gaits[m], None, False))
                jobs.append((s, pl, m, 1, 0, gaits[m], 0.0, False))
            for nav_every, delay, gm in ((5, 0, False), (5, 5, False), (2, 5, False), (5, 0, True), (5, 5, True)):
                jobs.append((s, pl, new, nav_every, delay, None, None, gm))
        trips = list(ex.map(trip, jobs))
        soft = list(ex.map(soft_start, [(m, k, 1.0, d) for m in (None, cur, new) for k in (13.37 * 2 / 30, 2.0) for d in (True, False)]))
    out = {
        "simulated": True,
        "note": "MuJoCo 模擬＋合成的家＋mock 感測器；重量是估計；導航每步的時間是在開發機量的，不是 Pi 4",
        "round_trips": summarize(trips),
        "soft_start": soft,
    }
    from walk_sim.weekend import dumps

    a.out.write_text(dumps(out), encoding="utf-8")
    print(f"寫入 {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
