"""出發前檢查算進標籤（`tagpredict`，ADR-0037 §6）與位姿檔的 `tag_seen`。合成地圖，純計算，沒有實機。"""

import json
import math
from dataclasses import replace

import pytest

from duck_nav import tapgo as T
from duck_nav import tagpredict as TP
from duck_nav.geometry import Pose2D, compose
from duck_nav.mapfile import Tag
from test_errand import _rig
from test_voice_go import homed  # noqa: F401  （fixture）

S = -math.pi / 2
FAR = T.PoseState(Pose2D(2.6, 4.8, math.pi), 0.12, math.radians(5), "mission_end", tag_seen=True)
HOME = (1.4, 1.5)


def _map(synthetic, tags):
    return replace(synthetic, tags={i: Tag(i, 0.15, x, y, z, yaw) for i, (x, y, yaw, z) in enumerate(tags)})


@pytest.fixture()
def synthetic(homed):
    from duck_nav.mapfile import load_map

    return load_map(homed[0])


def _check(m, st=FAR, **kw):
    return T.Checker(m).check(st, *HOME, None, here_ok=True, suggest=False, **{"use_tags": True, **kw})


DOORS = [(2.7, 2.949, S, 0.9), (2.2, 3.949, S, 0.9)]
ROUTE = DOORS + [(0.051, 4.8, 0.0, 0.9)]


def test_odometry_only_checks_are_unchanged(synthetic):
    m = _map(synthetic, ROUTE)
    a, b = _check(m, use_tags=None), _check(_map(synthetic, []), use_tags=None)
    assert a == b and a["code"] == "too_far_uncertain" and "tag_check" not in a


@pytest.mark.parametrize("tags,st,use,why", [
    (ROUTE, FAR, True, None),
    ([], FAR, True, "none_in_time"),
    (DOORS, replace(FAR, sigma_xy=0.25), True, "none_in_time"),  # 房間裡沒有標籤，還沒走到門口就估不準了
    (ROUTE[2:], FAR, True, "not_enough"),  # 只有房間裡那張：出了房間就沒有了，後半段估不準
    (ROUTE, replace(FAR, tag_seen=False), True, "not_seen_yet"),
    (ROUTE, FAR, False, "tags_off"),
])
def test_far_return(synthetic, tags, st, use, why):
    r = _check(_map(synthetic, tags), st, use_tags=use)
    assert (r["ok"], r["code"], r["tag_check"]["why"]) == (why is None, None if why is None else "no_tag_to_localize", why)
    assert why is None or TP.WHY[why] in r["message"]


def test_near_return_does_not_need_tags(synthetic):
    r = _check(_map(synthetic, []), T.PoseState(Pose2D(1.4, 2.4, 0.0), 0.05, 0.05, "mission_end"))
    assert r["ok"] and "tag_check" not in r


def test_one_missing_tag_must_not_break_the_way_home(synthetic):
    """只有一張撐著全程：那一張沒看到就回不來，不放行。"""
    whys = {i: _check(_map(synthetic, [t]))["tag_check"] for i, t in enumerate(ROUTE)}
    assert any(q["why"] == "one_missing" and q["worst_m"] < 0.30 <= q["one_missing_worst_m"] for q in whys.values()), whys


def _predict(m, missing=frozenset(), **cfg):
    chk = T.Checker(m)
    path = [(FAR.pose.x, FAR.pose.y), (2.2, 4.2), (2.2, 3.2), (2.7, 3.2), (2.7, 2.2), HOME]
    return TP.predict_tags(m, replace(chk.cfg, **cfg), chk.cm, FAR.pose, FAR.sigma_xy, FAR.sigma_yaw, path, chk.speed, chk.turn_rate, missing=missing)


def test_turning_to_look_and_back_is_counted(synthetic, monkeypatch):
    """轉去看標籤再轉回來也有誤差：同一條路，要轉的比不用轉的不準。"""
    m = _map(synthetic, ROUTE)
    real, plan = _predict(m), TP.plan_views
    monkeypatch.setattr(TP, "plan_views", lambda dm, p, *a: [(i, p.yaw) for i, _ in plan(dm, p, *a)])  # 假裝標籤都在正前方
    free = _predict(m)
    assert real.used and free.used and real.worst_m > free.worst_m


def test_looking_time_is_kept_for_the_dock(synthetic):
    """有座前對位時，路上的抬頭時間用到剩留給座前的就不再停（和導航同一條規則）；沒有對位就不限。"""
    m = _map(synthetic, ROUTE)
    al = TP.AlignConfig
    keep = 5 * 8.0  # （最多看 3 個方向＋座前 2 次）× 每次 8 秒
    assert len(_predict(m).used) >= 2
    assert len(_predict(m, dock_align=True, align=al(look_budget_s=keep + 1.0)).used) == 1
    assert _predict(m, dock_align=True, align=al(look_budget_s=keep - 1.0)).used == ()
    assert len(_predict(m, align=al(look_budget_s=keep - 1.0)).used) >= 2


def test_a_missing_tag_still_costs_a_stop(synthetic):
    """少一張：照樣停下來轉過去看，看不到再走。比地圖上根本沒有那張更不準，而且只為它停一次。"""
    m = _map(synthetic, ROUTE)
    for i in _predict(m).used:
        lost, never = _predict(m, missing=frozenset({i})), _predict(replace(m, tags={k: t for k, t in m.tags.items() if k != i}))
        assert i not in lost.used and lost.worst_m >= never.worst_m - 1e-9
    assert any(_predict(m, missing=frozenset({i})).worst_m > _predict(replace(m, tags={k: t for k, t in m.tags.items() if k != i})).worst_m
               for i in _predict(m).used)


@pytest.mark.parametrize("cmd", ["check", "run"])
@pytest.mark.parametrize("flags,on", [(["--dock-align"], True), (["--find-tags"], False)])
def test_command_line_passes_dock_alignment_to_the_check(homed, tmp_path, monkeypatch, capsys, cmd, flags, on):
    """`tapgo check`／`run` 有沒有給 `--dock-align`，出發前檢查都要知道（要替座前留抬頭的時間）。"""
    path, _, doc = homed
    dock, d = T.DockCfg(doc).dock(), json.loads(path.read_text())
    q = compose(dock.pose, Pose2D(0.06, 0.0, 0.0))
    d["tags"] = d.get("tags", []) + [{"id": 100, "family": "tag36h11", "size_m": 0.15, "pose": {"x": q.x, "y": q.y, "z": 0.7, "yaw": q.yaw}}]
    path.write_text(json.dumps(d))
    rig, state = _rig(homed, start=Pose2D(1.6, 1.5, 0.0), tmp=tmp_path)[0], tmp_path / "s"
    seen = []

    def check(self, *a, **kw):
        seen.append((kw.get("use_tags"), kw.get("dock_align")))
        return {"ok": False, "code": "no_path", "message": "測試到此為止"}

    monkeypatch.setattr(T.Checker, "check", check)
    argv = [cmd, "--map", str(path), "--state-dir", str(state), "--settings-dir", str(state), "--return-home", "--dock-installed", *flags]
    T.main(argv + (["--front-camera"] if cmd == "run" else []), request=rig.request, boot=None)
    assert seen == [(True, on)], capsys.readouterr().out


def test_the_check_passes_dock_alignment_on(synthetic, monkeypatch):
    seen, real = [], T.judge
    monkeypatch.setattr(T, "judge", lambda m, cfg, *a: seen.append(cfg.dock_align) or real(m, cfg, *a))
    for on in (True, False):
        _check(_map(synthetic, ROUTE), dock_align=on)
    assert seen == [True, False]


FIX, MISS = {"data": {"detail": "tag_fix"}}, {"data": {"detail": "tag_not_seen"}}
WRONG = {"event": "mission_failed", "reason": "lost", "data": {"cause": "tag_mismatch"}}


@pytest.mark.parametrize("events,before,after", [
    ([FIX], False, True), ([MISS], True, False), ([FIX, MISS], False, True), ([MISS, FIX], False, True),
    ([WRONG], True, False), ([FIX, WRONG], True, False),
    ([{"event": "mission_done"}], True, True), ([{"event": "mission_done"}], False, False),  # 沒找：沿用上一趟的
])
def test_tag_seen_after_a_trip(events, before, after):
    assert T.tag_seen_after(events, before) is after


def test_tag_seen_survives_the_pose_file_and_old_files_mean_no(tmp_path):
    marks = {"distance_m": 1.0, "yaw_deg": 0.0}
    T.write_pose(tmp_path, "m", FAR, marks, None)
    assert T.read_pose(tmp_path, "m", marks, None)[0].tag_seen is True
    p = T.pose_path(tmp_path)
    p.write_text(p.read_text().replace('"tag_seen": true', '"x": 1'))
    assert T.read_pose(tmp_path, "m", marks, None)[0].tag_seen is False
