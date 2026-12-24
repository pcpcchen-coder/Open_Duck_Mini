"""出發前檢查算進標籤（`tagpredict`，ADR-0037 §6）與位姿檔的 `tag_seen`。合成地圖，純計算，沒有實機。"""

import math
from dataclasses import replace

import pytest

from duck_nav import tapgo as T
from duck_nav import tagpredict as TP
from duck_nav.geometry import Pose2D
from duck_nav.mapfile import Tag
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


def test_tag_seen_survives_the_pose_file_and_old_files_mean_no(tmp_path):
    marks = {"distance_m": 1.0, "yaw_deg": 0.0}
    T.write_pose(tmp_path, "m", FAR, marks, None)
    assert T.read_pose(tmp_path, "m", marks, None)[0].tag_seen is True
    p = T.pose_path(tmp_path)
    p.write_text(p.read_text().replace('"tag_seen": true', '"x": 1'))
    assert T.read_pose(tmp_path, "m", marks, None)[0].tag_seen is False
