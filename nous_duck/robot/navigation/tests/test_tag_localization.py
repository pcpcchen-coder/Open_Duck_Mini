"""停車抬頭找標籤（ADR-0037）：幾何、合併觀測、流程、執行器的低頭抬頭。全部是單元測試＋假 duckd＋mock 標籤，沒有實機。"""

import math
from dataclasses import replace

import numpy as np
import pytest

from duck_nav.geometry import Pose2D
from duck_nav.mapfile import Tag
from duck_nav.mock_sensors import HeadTagCamera
from duck_nav.runner import NavRunner, stage1_navigator
from duck_nav.tagscan import combine, plan_views
from duck_nav.tagview import HEAD_UP_DEG, LOOK_DOWN_DEG, HeadCam, visible_range
from duck_nav.types import SensorFrame, TagObservation
from test_head_look import LookRig
from test_runner_fake_duckd import START

S, N = -math.pi / 2, math.pi / 2


def tagged(home, *tags):
    """合成的家，換成這幾張標籤：(x, y, 面朝, 高度)。"""
    return replace(home, tags={i: Tag(i, 0.15, x, y, z, yaw) for i, (x, y, yaw, z) in enumerate(tags)})


# ------------------------------------------------------------------ 幾何


def test_tag_at_camera_height_is_invisible_in_both_head_poses():
    assert visible_range(0.15, 0.35, LOOK_DOWN_DEG) is None
    assert visible_range(0.15, 0.35, HEAD_UP_DEG) is None


def test_recommended_height_visible_only_with_head_up_even_if_pitch_is_off_by_10_deg():
    assert visible_range(0.15, 0.9, LOOK_DOWN_DEG) is None
    for d, far in ((-10, 2.3), (0, 2.3), (10, 1.6)):  # 鏡頭多仰 10° 時遠的標籤會掉出畫面下緣
        lo, hi = visible_range(0.15, 0.9, HEAD_UP_DEG + d)
        assert lo <= 0.95 and hi >= far


def test_low_tag_seen_while_driving_only_within_about_two_thirds_of_a_metre():
    lo, hi = visible_range(0.15, 0.10, LOOK_DOWN_DEG)
    assert 0.2 < lo < 0.3 and 0.6 < hi < 0.7


def test_plan_views_respects_walls_and_range(home):
    m = tagged(home, (2.7, 3.051, N, 0.9), (2.7, 2.949, S, 0.9), (0.001, 6.9, 0.0, 0.9))
    assert [i for i, _ in plan_views(m, Pose2D(2.3, 1.2, 0.0), HeadCam(), 2.4)] == [1]  # 0 在牆另一面、2 太遠
    assert plan_views(m, Pose2D(2.8, 1.5, 0.0), HeadCam(), 2.4) == []  # 桌子擋住
    assert plan_views(replace(m, tags={}), Pose2D(2.3, 1.2, 0.0), HeadCam(), 2.4) == []


# ------------------------------------------------------------------ 合併與融合


def _obs(x, y=0.0, yaw=math.pi, tid=0):
    return TagObservation(tid, x, y, yaw, 0.02, 0.05, mock=True)


KW = dict(min_obs=5, spread_m=0.10, map_sigma_m=0.03, map_sigma_yaw=0.05, range_frac=0.03)


def test_combine_needs_enough_agreeing_observations_and_ignores_outlier():
    assert combine([_obs(1.0)] * 4, **KW) is None
    o = combine([_obs(1.0)] * 6 + [_obs(2.5)], **KW)
    assert o.x == pytest.approx(1.0) and o.mock
    assert o.sigma_xy > math.hypot(0.02, 0.03)  # 加上貼的位置量不準與距離比例誤差，不因為筆數多而縮小
    assert combine([_obs(1.0), _obs(2.0)] * 5, **KW) is None  # 兩群一樣多：不猜


def test_combine_yaw_across_pi():
    o = combine([_obs(1.0, yaw=math.pi - 0.01), _obs(1.0, yaw=-math.pi + 0.01)] * 4, **KW)
    assert abs(abs(o.yaw) - math.pi) < 0.02


def _scan_once(home, obs_of, on=True, tags=((2.7, 2.949, S, 0.9),), **kw):
    """停在客廳、不確定度 0.15 m、正要走：跑到這一輪找標籤結束。回傳 (導航器, 事件, 每拍的 (looking_up, 轉速, 前進))。"""
    m = tagged(home, *tags)
    nav = stage1_navigator(m, tag_localization=on, **kw)
    nav.on_dock = False
    pose = [2.4, 1.2, 1.2]
    nav.loc.set_pose(Pose2D(*pose), 0.15, 0.05)
    nav.go_to_point(2.0, 2.6)
    ev, log, cmd, t = [], [], (0.0, 0.0, 0.0), 0.0
    for _ in range(2000):
        t += 0.05
        up = nav.looking_up
        f = SensorFrame(t=t, dt=0.05, gyro_z=cmd[2], applied_cmd=cmd, stepping=cmd != (0.0, 0.0, 0.0), head_down=not up,
                        tags=obs_of(nav) if up else [])
        out = nav.step(f)
        cmd = out.velocity
        ev += out.events
        log.append((nav.looking_up, cmd[2], cmd[0]))
        if nav.mission is None or any((e.get("data") or {}).get("detail") in ("tag_fix", "tag_not_seen") for e in ev):
            break
    return nav, ev, log


def _exact(nav, dx=0.0):
    from duck_nav.geometry import to_body, wrap
    t, p = nav.map.tags[0], nav.loc.pose
    x, y = to_body(p, t.x, t.y)
    return [TagObservation(0, x + dx, y, wrap(t.yaw - p.yaw), 0.02, 0.05, mock=True)]


def test_scan_fixes_position_and_never_moves_with_head_up(home):
    nav, ev, log = _scan_once(home, _exact)
    d = next(e["data"] for e in ev if (e.get("data") or {}).get("detail") == "tag_fix")
    assert d["tags_used"] == [0] and d["sigma_after_m"] < 0.6 * d["sigma_before_m"]
    assert any(up for up, _, _ in log) and all(w == 0 and v == 0 for up, w, v in log if up)
    assert nav.mission is not None and nav.mission.phase == "planning"


def test_scan_without_any_sighting_continues_and_keeps_sigma(home):
    nav, ev, _ = _scan_once(home, lambda nav: [])
    d = next(e["data"] for e in ev if (e.get("data") or {}).get("detail") == "tag_not_seen")
    assert d["tags_used"] == [] and d["sigma_after_m"] >= d["sigma_before_m"]
    assert nav.mission is not None


def _two_stops(home, views_of, obs_of=lambda nav, n: []):
    """第一次停車後把不確定度拉高、站在看得到標籤的地方，看會不會再停一次。`views_of(第幾拍抬頭)`＝那一拍收到幾張有效影像。"""
    nav = stage1_navigator(tagged(home, (2.7, 2.949, S, 0.9), (2.2, 0.001, N, 0.9)), tag_localization=True)
    nav.on_dock = False
    nav.loc.set_pose(Pose2D(2.4, 1.2, 1.2), 0.15, 0.05)
    nav.go_to_point(2.0, 2.6)
    ev, cmd, t, ups, scans = [], (0.0, 0.0, 0.0), 0.0, 0, 0
    while t < 200 and nav.mission is not None:
        t += 0.05
        up = nav.looking_up
        ups += up
        f = SensorFrame(t=t, dt=0.05, gyro_z=cmd[2], applied_cmd=cmd, stepping=cmd != (0.0, 0.0, 0.0), head_down=not up,
                        tags=obs_of(nav, ups) if up else [], tag_views=views_of(ups) if up else 0)
        was = nav._tag_scan
        out = nav.step(f)
        cmd = out.velocity
        ev += [d for e in out.events if (d := e.get("data") or {}).get("detail") in ("tag_fix", "tag_not_seen")]
        scans += was is None and nav._tag_scan is not None
        if was is not None and nav._tag_scan is None and len(ev) == 1:
            nav.loc.P[:2, :2] += 0.012 * np.eye(2)
        if scans == 2:
            break
    return ev[0], scans


@pytest.mark.parametrize("views_of,gone", [
    (lambda n: 1, [0, 1]),  # 每個方向都真的看了、沒有標籤
    (lambda n: 0, []),  # 頭被擋下、在動、姿勢不對、太暗、沒有回覆：沒看成
    (lambda n: None, []),  # 來源說不出來
    (lambda n: int(n <= 4), []),  # 只看成幾張就被打斷
    (lambda n: int(n <= 100), None),  # 第一個方向真的看了，第二個方向沒看成：只有第一張算不在
])
def test_only_tags_really_looked_for_are_skipped(home, views_of, gone):
    first, scans = _two_stops(home, views_of)
    assert first["detail"] == "tag_not_seen" and first["views"] == 2
    if gone is None:
        assert len(first["tags_gone"]) == 1
    else:
        assert first["tags_gone"] == gone
    assert scans == (1 if gone == [0, 1] else 2)  # 還有沒看過的標籤就照樣再停


def test_a_tag_seen_but_not_used_is_not_gone(home):
    """看得到、只是筆數不夠而沒採用：不算不在。"""
    first, scans = _two_stops(home, lambda n: 1, lambda nav, n: _exact(nav) if n % 160 == 1 else [])
    assert first["detail"] == "tag_not_seen" and 0 not in first["tags_gone"] and scans == 2


def test_the_next_trip_searches_again(home):
    nav = stage1_navigator(home, tag_localization=True)
    nav._tag_gone = {0}
    nav.on_dock = False
    nav.loc.set_pose(Pose2D(2.4, 1.2, 1.2), 0.05, 0.05)
    assert nav.go_to_point(2.0, 2.6)["status"] == "accepted" and nav._tag_gone == set()


def test_all_seen_tags_disagree_stops_mission(home):
    nav, ev, _ = _scan_once(home, lambda nav: _exact(nav, dx=1.5))
    f = ev[-1]
    assert f["event"] == "mission_failed" and f["reason"] == "lost" and f["data"]["cause"] == "tag_mismatch"
    assert nav.mission is None


def test_no_visible_tag_means_no_stop(home):
    _, ev, log = _scan_once(home, _exact, tags=((0.001, 6.9, 0.0, 0.9),))
    assert not any(up for up, _, _ in log)
    assert ev[-1]["event"] == "mission_done"


def test_off_by_default_ignores_tags(home):
    assert stage1_navigator(home).cfg.tag_localization is False
    nav, ev, log = _scan_once(home, _exact, on=False)
    assert not any(up for up, _, _ in log) and ev[-1]["event"] == "mission_done"


# ------------------------------------------------------------------ 執行器＋假 duckd


class Tags:
    """標籤來源（mock）：頭抬著（放開看路）才看得到牆上的標籤。"""

    def __init__(self, rig):
        self.rig, self.cam, self.polls = rig, HeadTagCamera(rig.nav.map, seed=3), 0

    def poll(self, now):
        self.polls += 1
        r = self.rig
        up = bool(r.looks) and bool(r.looks[-1][1].get("release"))
        return self.cam.observe(Pose2D(r.true[0], r.true[1], r.yaw0 + r.fake.gyro.true_yaw), HEAD_UP_DEG if up else LOOK_DOWN_DEG)


def _runner_rig(home, on=True):
    m = tagged(home, (0.001, 2.3, 0.0, 0.9), (2.7, 2.949, S, 0.9), (2.2, 3.949, S, 0.9), (2.7, 0.001, N, 0.9))
    r = LookRig(m, tag_localization=on)
    r.tags = Tags(r)
    r.runner = NavRunner(r.nav, r.request, clock=r.clock, tags=r.tags)
    return r


def test_runner_raises_head_for_scan_and_lowers_before_driving(home):
    r = _runner_rig(home)
    assert r.runner.begin("hallway", START, sigma_xy=0.14)["status"] == "accepted"
    moving_up = []

    def watch(_):
        if r.looks and r.looks[-1][1].get("release") and r.speeds() > 1e-3 and not r.runner.result.done:
            moving_up.append(r.clock.t)

    r.run(300, after_tick=watch)
    res = r.runner.result
    assert res.done and res.ok, (res.reason, res.cause)
    fixes = [e for e in res.events if (e.get("data") or {}).get("detail") == "tag_fix"]
    assert fixes and len(res.head_look["raised"]) >= 1
    assert all(x["rise"] is True for x in res.head_look["raised"])
    assert not moving_up  # 頭抬著時車都沒動
    i = next(i for i, (_, q) in enumerate(r.looks) if q.get("release"))
    after = next(q for _, q in r.looks[i:] if q.get("pose") != "look_up")  # 看的期間重送 look_up
    assert not after.get("release")  # 看完就再低頭


def test_runner_does_not_poll_tags_when_off(home):
    r = _runner_rig(home, on=False)
    r.runner.begin("hallway", START)
    r.run(300)
    assert r.runner.result.ok and r.tags.polls == 0 and r.runner.result.head_look["raised"] == []


@pytest.mark.parametrize("with_tags", [False, True])
def test_tapgo_run_uses_tags_only_when_given_a_source(home, tmp_path, with_tags):
    from duck_nav import tapgo as T
    from test_tapgo_run import LIVING, _place

    m = tagged(home, (0.001, 2.3, 0.0, 0.9), (2.7, 2.949, S, 0.9), (2.2, 3.949, S, 0.9), (2.7, 0.001, N, 0.9))
    r = LookRig(m, start=LIVING)
    tags = Tags(r)
    _place(r, tmp_path, sigma_xy=0.14)
    out = []
    p = m.places["hallway"]
    code = T.run_mission(m, p.x, p.y, None, tmp_path, r.request, None, emit=out.append, clock=r.clock, sleep=r._advance,
                         tags=tags if with_tags else None)
    assert code == 0 and out[-1]["ok"]
    details = [((o.get("data") or {}).get("detail")) for o in out if o["type"] == "event"]
    assert ("tag_fix" in details) is with_tags and (tags.polls > 0) is with_tags
    if with_tags:
        d = next(o["data"] for o in out if (o.get("data") or {}).get("detail") == "tag_fix")
        assert d["sigma_after_m"] < d["sigma_before_m"]
