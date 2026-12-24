"""控制台設的充電座在地圖上沒有結構物，扶手會不會被前方鏡頭當成障礙（ADR-0032 §2.4.1 第 11 項）。

「忽略充電座結構」只認地圖本體的 `dock` 結構物；控制台的覆蓋檔只給 `dock_wall`，沒有結構物。這裡把合成地圖上
充電座三個結構物（靠背、左右扶手，ADR-0004 設計 v0 的尺寸，**未校準**）相對於它的充電座的位置，套到控制台設的
充電座上，只給假鏡頭看（不進規劃柵格），跑回充（走向座前、轉身、靠座、退出重試）與出座。

**測到的是合成尺寸與合成地圖，不是實物**：扶手的實際長度、位置都沒量過（§2.4.1 第 1 項）；假鏡頭是 mock（不是雙目偵測）。
結果（2026-12-24）：鏡頭在靠座、轉身、退出時看得到扶手，但最近 0.41 m，比停車區（車頭前 0.05～0.30 m）遠；
近車圖層記得的點也沒有落進停車區；沒有一段被擋、等待、繞路或規劃不到；出座時鏡頭朝外，看不到扶手。
所以這個 PR 不加修正（不從 `dock_wall` 推結構物矩形）。
"""

import math
import shutil
from dataclasses import replace

import pytest

from duck_nav import homebase as H
from duck_nav import tapgo as T
from duck_nav.geometry import Pose2D, to_map
from duck_nav.mapfile import load_map

from conftest import MAP_PATH
from test_front import FakeCamera
from test_runner_fake_duckd import Rig

LIVING = Pose2D(1.6, 1.5, math.radians(75))


def _arm_rects_in_dock_frame():
    """合成地圖的充電座結構物，換成相對於它的充電座（觸點平面）的矩形（設計 v0，未校準）。"""
    syn = load_map(MAP_PATH)
    d = syn.dock.pose
    assert d.yaw == 0.0
    return [(x0 - d.x, y0 - d.y, x1 - d.x, y1 - d.y) for x0, y0, x1, y1 in (s.rect for s in syn.structures if s.kind == "dock")]


def _boxes_at(dock):
    out = []
    for x0, y0, x1, y1 in _arm_rects_in_dock_frame():
        pts = [to_map(dock.pose, x, y) for x in (x0, x1) for y in (y0, y1)]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        out.append((min(xs), min(ys), max(xs), max(ys)))
    return out


@pytest.fixture(scope="module")
def console_dock(tmp_path_factory):
    p = tmp_path_factory.mktemp("arms") / "home.duckmap.json"
    shutil.copy(MAP_PATH, p)
    assert H.main(["set", "--map", str(p), "--at", "0.3,2.2", "--no-duckd-check"]) == 0
    m0, hp = H.load_map_with_home(p)
    dock = T.dock_from_home(H.read_home(hp))
    m = replace(m0, dock=dock)
    # 前提：控制台的充電座在地圖上沒有結構物，地圖本體的 dock 結構物在別的地方（不會被「忽略充電座結構」吃掉）
    assert all(not (x0 - 0.2 <= dock.pose.x <= x1 + 0.2 and y0 - 0.2 <= dock.pose.y <= y1 + 0.2)
               for x0, y0, x1, y1 in (s.rect for s in m.structures if s.kind == "dock"))
    return m, dock, _boxes_at(dock)


def _instrumented(m, start, boxes):
    r = Rig(m, start=start, front_vision=True)
    cam = FakeCamera(r, boxes)
    r.runner.front = cam
    seen = {}  # 階段 → 看到的扶手點數、最近的 x
    orig_msg = cam.message

    def message(t_cap):
        msg = orig_msg(t_cap)
        ph = r.nav.mission.phase if r.nav.mission else "-"
        s = seen.setdefault(ph, {"pts": 0, "min_x": math.inf})
        for bx, _ in msg.get("points") or []:
            s["pts"] += 1
            s["min_x"] = min(s["min_x"], bx)
        return msg

    cam.message = message
    in_zone = []
    orig_ingest = r.nav._front_ingest

    def ingest(frame, ignore_dock=False):
        out = orig_ingest(frame, ignore_dock=ignore_dock)
        if out[1]:
            in_zone.append(r.nav.mission.phase if r.nav.mission else "-")
        return out

    r.nav._front_ingest = ingest
    replans = []
    orig_replan = r.nav._replan

    def replan(why):
        replans.append(why)
        return orig_replan(why)

    r.nav._replan = replan
    phases = []

    def after(_i):
        if r.nav.mission is not None and (not phases or phases[-1] != r.nav.mission.phase):
            phases.append(r.nav.mission.phase)

    return r, seen, in_zone, replans, phases, after


def test_return_home_with_arms_seen_by_camera_is_never_blocked(console_dock):
    """走向座前（navigating）、轉身、靠座、退出重試：看得到扶手，但沒有一次停車區有東西、沒有繞路，3 次後照常 dock_failed。"""
    m, dock, boxes = console_dock
    r, seen, in_zone, replans, phases, after = _instrumented(m, LIVING, boxes)
    r.runner.begin_home(LIVING, 0.02, 0.05)
    r.run(500, after_tick=after)
    res = r.runner.result
    assert res.done and res.reason == "dock_failed" and res.cause is None
    ev = [e for e in res.events if e.get("event") == "mission_failed"][-1]
    assert ev["data"]["detail"] == "no_charging_signal" and ev["data"]["attempts"] == 3 and ev["data"]["reached_contact"]
    # 不是空測：鏡頭真的看到了扶手（靠座、轉身、退出）
    for ph in ("dock_approach", "dock_turn", "dock_retreat"):
        assert seen.get(ph, {}).get("pts", 0) > 100, (ph, seen)
    assert min(s["min_x"] for s in seen.values()) > 0.30  # 最近的也在停車區（≤ 0.30 m）外
    assert in_zone == [] and "stop_zone" not in replans  # 停車區從沒有東西 → 沒停、沒把近車圖層併進規劃、沒繞
    assert not [e for e in res.events if (e.get("data") or {}).get("cause") == "front_obstacle"]
    # 每一趟都照常走完：走向座前 → 轉身 → 靠座 → 倒退（沒有卡在某一段）
    assert phases.count("dock_back") == 3 and phases.count("navigating") == 4 and "planning" in phases


def test_undock_with_arms_does_not_see_them(console_dock):
    """出座：鏡頭朝外，看不到扶手；照常出座、走到走廊。"""
    m, dock, boxes = console_dock
    base = T.dock_base(dock)
    r, seen, in_zone, replans, phases, after = _instrumented(m, base, boxes)
    h = m.places["hallway"]
    r.runner.begin_point(h.x, h.y, h.yaw, base, 0.02, 0.05, on_dock=True)
    r.run(300, after_tick=after)
    res = r.runner.result
    assert res.done and res.ok
    assert phases[0] == "undocking" and [e for e in res.events if e.get("event") == "undocked"]
    assert seen.get("undocking", {}).get("pts", 0) == 0
    assert in_zone == [] and "stop_zone" not in replans
