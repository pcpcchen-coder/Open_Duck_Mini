"""座前精準對位的計算（`dockalign`）。合成觀測，沒有影像、沒有實機。"""

import math

import numpy as np
import pytest

from duck_nav.dockalign import AlignConfig, Look, dock_tags, solve
from duck_nav.geometry import Pose2D, compose, to_body, wrap
from duck_nav.mapfile import Tag
from duck_nav.tagview import HeadCam
from duck_nav.types import TagObservation

CAM = HeadCam().x_m
CFG = AlignConfig()
TWO = {1: Pose2D(0.0, -0.15, 0.0), 2: Pose2D(0.0, 0.15, 0.0)}
ONE = {1: Pose2D(0.0, 0.0, 0.0)}


def look(at: Pose2D, odom: Pose2D, tags, cam_yaw=0.0, scale=1.0) -> Look:
    obs = {}
    for tid, t in tags.items():
        x, y = to_body(at, t.x, t.y)
        r, b = scale * math.hypot(x - CAM, y), math.atan2(y, x - CAM) - cam_yaw
        obs[tid] = TagObservation(tid, CAM + r * math.cos(b), r * math.sin(b), wrap(t.yaw - at.yaw), mock=True)
    return Look(odom, obs)


def run(tags, y=0.03, yaw_deg=3.0, **kw):
    """真的在 1.25 m、偏 `y`、歪 `yaw_deg`，直走到 0.72 m；里程以為自己在正中間。"""
    far = Pose2D(1.25, y, wrap(math.pi + math.radians(yaw_deg)))
    near = compose(far, Pose2D(0.53, 0.0, 0.0))
    guess = Pose2D(1.25, 0.0, math.pi)
    fix = solve([look(far, guess, tags, **kw), look(near, compose(guess, Pose2D(0.53, 0.0, 0.0)), tags, **kw)], tags, guess, (0.05, 0.05), CAM, CFG)
    return near, fix


@pytest.mark.parametrize("cam_deg,scale", [(0.0, 1.0), (1.5, 1.0), (-1.0, 1.02)])
def test_two_tags_find_the_offset_even_with_a_crooked_camera(cam_deg, scale):
    near, fix = run(TWO, cam_yaw=math.radians(cam_deg), scale=scale)
    assert abs(fix.pose.y - near.y) < 0.008 and abs(wrap(fix.pose.yaw - near.yaw)) < math.radians(0.6)
    assert fix.resid < CFG.max_resid


def test_two_tags_are_more_certain_than_one():
    assert run(TWO)[1].end_95_m(0.6, CFG.turn_sigma) < run(ONE)[1].end_95_m(0.6, CFG.turn_sigma)


def test_end_error_covers_the_real_spread():
    """推算的 95% 範圍要蓋得住真的誤差（照 `AlignConfig` 假設的雜訊抽 200 次）；正負號弄反時會差很多。"""
    rng, inside = np.random.default_rng(0), 0
    for _ in range(200):
        far = Pose2D(1.25 + rng.normal(0, 0.05), rng.normal(0, 0.05), wrap(math.pi + rng.normal(0, math.radians(3))))
        near, guess = compose(far, Pose2D(0.53, 0.0, 0.0)), Pose2D(1.25, 0.0, math.pi)
        cam, scale, looks = rng.normal(0, CFG.cam_yaw_sigma), 1 + rng.normal(0, CFG.range_frac_sigma), []
        for at, od in ((far, guess), (near, compose(guess, Pose2D(0.53, 0.0, 0.0)))):
            lk = look(at, od, TWO, cam, scale)
            for t, o in lk.tags.items():
                lk.tags[t] = TagObservation(t, o.x + rng.normal(0, CFG.range_sigma_m), o.y + rng.normal(0, CFG.bearing_sigma),
                                            o.yaw + rng.normal(0, CFG.tag_yaw_sigma), mock=True)
            looks.append(lk)
        fix = solve(looks, TWO, guess, (0.05, 0.05), CAM, CFG)
        back = 0.6
        err = (near.y - fix.pose.y) - back * wrap(near.yaw - fix.pose.yaw)  # 轉身後倒 0.6 m 的左右誤差
        inside += abs(err) <= fix.end_95_m(back, 0.0)
    assert 180 <= inside <= 200


def test_wrong_tag_shows_up_as_inconsistent():
    far, near = Pose2D(1.25, 0.0, math.pi), Pose2D(0.72, 0.0, math.pi)
    moved = {1: TWO[1], 2: Pose2D(0.0, 0.35, 0.0)}  # 真的貼在別的地方
    fix = solve([look(far, far, moved), look(near, near, moved)], TWO, far, (0.05, 0.05), CAM, CFG)
    assert fix.resid > CFG.max_resid


def test_no_tag_no_fix():
    at = Pose2D(1.25, 0.0, math.pi)
    assert solve([Look(at, {})], TWO, at, (0.05, 0.05), CAM, CFG) is None
    assert solve([], TWO, at, (0.05, 0.05), CAM, CFG) is None


def test_only_tags_on_the_dock_count():
    from types import SimpleNamespace
    dock = SimpleNamespace(pose=Pose2D(1.0, 2.0, math.pi / 2))
    on, side, back = Tag(1, 0.15, 1.1, 2.05, 0.7, math.pi / 2), Tag(2, 0.15, 2.0, 2.05, 0.7, math.pi / 2), Tag(3, 0.15, 1.0, 2.0, 0.7, -math.pi / 2)
    out = dock_tags(SimpleNamespace(dock=dock, tags={t.id: t for t in (on, side, back)}), CFG)
    assert list(out) == [1] and out[1].x == pytest.approx(0.05) and out[1].y == pytest.approx(-0.1)
    assert dock_tags(SimpleNamespace(dock=None, tags={1: on}), CFG) == {}
