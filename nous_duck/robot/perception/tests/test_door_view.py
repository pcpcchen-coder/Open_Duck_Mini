"""停在門口抬頭看是不是箱子（給 ADR-0035 的導航用）：合成雙目畫面（mock）、假 duckd。**不是真的門。**"""

from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

import numpy as np
import pytest

from duck_perception import door_view
from duck_perception.camera import Frame
from duck_perception.camera_service import Privacy
from duck_perception.door_view import DoorSpec, DoorViewer, check_message, parse_door
from duck_perception.front_calib import CameraPose
from duck_perception.synthetic_floor import FloorScene, SceneBox, render_pair
from duck_perception.tag_detect import HeadAngles, camera_at_head
from duck_perception.tag_look import MAX_STOP_S, parse_request

from test_camera_service import BANNED, _strings
from test_front_service import CALIB
from test_tag_look import HeadSource, TagRig, held, request

UP = HeadAngles(5.0, 17.2, 0.0)
VIEW = DoorViewer(CALIB)
DOOR = {"x": 0.6, "y": 0.0, "yaw": math.pi, "width_m": 0.8}


def pose_of(head):
    pos = camera_at_head(CALIB, head)[1]
    c = CALIB.camera_pose
    return CameraPose(*[float(v) for v in pos], c.pitch_down_deg - (head.pitch - c.head_pitch_ref_deg), 0.0, 0.0, head.pitch)


def box(top, d=0.6, textured=True, y0=-0.45, y1=0.45, deep=0.3):
    return SceneBox(d, d + deep, y0, y1, 0.0, top, textured=textured, albedo=190)


def look(*boxes, spec=None, head=UP, true_head=None, **kw):
    left, right = render_pair(CALIB, FloorScene(boxes=list(boxes), **kw), pose_of(true_head or head))
    return VIEW.look(left, right, head, spec or DoorSpec(**DOOR))


@pytest.mark.parametrize("textured", [True, False])
@pytest.mark.parametrize("top", [0.0, 0.3, 0.5, 0.6, 0.7, 0.75])
@pytest.mark.parametrize("d", [0.6, 0.9])
def test_low_box_is_never_a_closed_door(top, textured, d):
    v = look(*([box(top, d, textured)] if top else []), spec=DoorSpec(d, 0.0, math.pi, 0.8))
    assert v.valid and v.open_above_m == pytest.approx(max(top, 0.53), abs=0.06) and v.open_above_m < 0.8


@pytest.mark.parametrize("d, textured, reason, top_m, open_above_m", [
    (0.6, True, "ok", 0.9, None), (0.6, False, "low_texture", None, None), (0.9, True, "ok", 0.9, 0.9), (0.9, False, "ok", None, 0.9)])
def test_box_090_never_gets_below_the_threshold(d, textured, reason, top_m, open_above_m):
    v = look(box(0.9, d, textured), spec=DoorSpec(d, 0.0, math.pi, 0.8))
    assert v.reason == reason
    assert v.top_m == (None if top_m is None else pytest.approx(top_m, abs=0.03))
    assert v.open_above_m == (None if open_above_m is None else pytest.approx(open_above_m, abs=0.03))


@pytest.mark.parametrize("asked", [0.4, 0.6, 0.9, 1.0])
@pytest.mark.parametrize("off", [-0.3, 0.0, 0.3, 0.6])
@pytest.mark.parametrize("shift_px", [-3, 0, 3])
@pytest.mark.parametrize("yaw", [0.0, 0.4])
def test_closed_door_is_never_open_when_the_estimate_is_off(asked, off, shift_px, yaw):
    """審查找到的誤判：門比請求的遠 0.6 m、右眼偏 3 px，關著的門曾被說成通的。導航只看低於 0.8 m 的值。"""
    left, right = render_pair(CALIB, FloorScene(boxes=[box(2.0, asked + off, y0=-1.2, y1=1.2)], back_wall_x_m=4.0), pose_of(UP))
    v = VIEW.look(left, np.roll(right, shift_px, axis=1), UP, DoorSpec(asked, 0.0, math.pi + yaw, 0.8))
    assert v.open_above_m is None or v.open_above_m > 1.0


def test_door_much_farther_than_asked_says_why():
    v = look(box(2.0, 1.2, y0=-1.2, y1=1.2))
    assert (v.reason, v.valid, v.open_above_m) == ("distance_mismatch", False, None)


def test_far_door_is_not_looked_at():
    for x in (1.05, 2.0):
        v = look(box(2.0, x, y0=-1.2, y1=1.2), spec=DoorSpec(x, 0.0, math.pi, 0.8))
        assert v.reason == "too_far" and v.open_above_m is None


def test_textured_door_reports_its_plane_up_to_the_top_of_the_picture():
    v = look(box(2.0, deep=0.04))
    assert v.valid and v.open_above_m is None and v.flat is True
    assert v.dist_m == pytest.approx(0.6, abs=0.02) and v.top_m > 0.9


def test_plain_door_is_not_guessed():
    for seed in range(4):
        v = look(box(2.0, textured=False), seed=seed, noise_sigma=4.0)
        assert not v.valid and v.reason == "low_texture" and v.open_above_m is None and v.top_m is None


def test_plain_tall_box_cannot_be_told_from_a_plain_door():
    """已知限制：站 0.6 m 時，1 m 以上的素色箱子和素色門板一樣是 low_texture。"""
    assert look(box(1.1, textured=False)).reason == "low_texture"


@pytest.mark.parametrize("true_d", [0.45, 0.75])
@pytest.mark.parametrize("pitch", [-3.0, 3.0])
def test_closed_door_is_not_called_open_when_position_and_head_are_off(true_d, pitch):
    v = look(box(2.0, true_d), true_head=HeadAngles(5.0, 17.2 + pitch, 0.0))
    assert v.open_above_m is None


def test_near_wall_behind_a_box_is_not_enough():
    """後面 0.4 m 就是牆（不到 1 m）：看到的可能是同一件東西的後段，不說看得到後面。"""
    assert look(box(0.6, deep=0.05), back_wall_x_m=1.0).open_above_m is None


def test_half_open_door_is_not_called_open():
    assert look(box(2.0, y0=-0.45, y1=0.0)).open_above_m is None


def test_dark_and_out_of_view():
    assert look(box(2.0), brightness=0.05).reason == "too_dark"
    assert look(box(2.0), spec=DoorSpec(0.0, 0.8, -math.pi / 2, 0.8)).reason == "out_of_view"


# ---- 接上鏡頭服務 ----


class DoorSource(HeadSource):
    def read(self):
        f = super().read()
        left, right = render_pair(CALIB, FloorScene(boxes=self.h.boxes), pose_of(HeadAngles(self.h.neck, self.h.pitch, 0.0)))
        return Frame(seq=f.seq, t_capture=f.t_capture, left=left, right=right, mock=True)


class DoorRig(TagRig):
    def __init__(self, boxes=(), **kw):
        super().__init__(**kw)
        self.boxes = list(boxes)
        self.make_front_source = lambda: DoorSource(self)

    def look_door(self, seconds, req=1, door=None):
        self.requested, self.asking = False, door_request(req=req, door=door)
        self._next_ask = 0.0
        self.go(seconds)


def door_request(req=1, door=None):
    return {"type": "door_look", "v": 1, "mission_id": "m-1", "req": req, "active": True, "ttl_s": 1.0, "door": door or DOOR}


def test_whole_door_look_keeps_the_camera_open_and_answers():
    r = DoorRig([box(0.6, textured=False)])
    r.drive()
    r.look_door(6.0)
    assert len(r.front_sources) == 1 and r.front_open
    assert all(check_message(m) is None for m in r.obs)
    assert r.obs[0]["reason"] == "head_moving" and r.obs[-1]["valid"] and r.obs[-1]["open_above_m"] < 0.8 and r.obs[-1]["mock"] is True
    r.asking = None
    r.go(1.5)
    assert not r.front_open


def test_door_then_tags_in_the_same_mission():
    r = DoorRig([box(0.6)])
    r.look_door(5.0)
    n = len(r.obs)
    r.look_up(1.0, req=2)
    assert {m["type"] for m in r.obs[:n]} == {"door_view"} and {m["type"] for m in r.obs[n:]} == {"tag_observations"}


def test_doors_and_tags_share_the_limit_of_one_stop():
    r = DoorRig([box(0.6)])
    r.look_door(0.1)
    ask = lambda i: r.ask(door_request(req=2 + i // 20) if i // 20 % 2 else request(req=2 + i // 20))  # noqa: E731
    assert held(r, 60, ask) == pytest.approx(MAX_STOP_S, abs=0.5)


def test_far_door_never_opens_the_camera():
    r = DoorRig()
    r.look_door(2.0, door={**DOOR, "x": 1.5})
    assert r.front_sources == [] and r.obs and {m["reason"] for m in r.obs} == {"too_far"}
    assert all(check_message(m) is None for m in r.obs)


def test_door_look_needs_mission_and_privacy():
    r = DoorRig()
    r.heartbeat = None
    r.look_door(2.0)
    assert r.front_sources == [] and r.obs == []
    r = DoorRig()
    r.privacy = Privacy(False, "normal")
    r.look_door(1.0)
    assert r.front_sources == [] and r.obs[-1]["reason"] == "privacy" and check_message(r.obs[-1]) is None


@pytest.mark.parametrize("kind", ["door", "tags"])
def test_request_for_a_switched_off_kind_never_opens_the_camera(kind):
    r = DoorRig()
    setattr(r.finder.requests, f"allow_{kind}", False)
    (r.look_door if kind == "door" else r.look_up)(2.0)
    assert r.front_sources == [] and r.obs == []


# ---- 格式 ----


@pytest.mark.parametrize("change", [{"x": "0.6"}, {"x": 5.0}, {"x": 0.0}, {"yaw": None}, {"yaw": 10**400}, {"x": 10**400}, {"width_m": float("nan")}, {"y": True}, {"width_m": 0.1}, {"width_m": 3.0}])
def test_bad_door_is_refused(change):
    assert parse_door(DOOR) is not None and parse_request(door_request()) is not None
    assert parse_door({**DOOR, **change}) is None and parse_request(door_request(door={**DOOR, **change})) is None


def test_samples_file_matches_what_the_service_sends():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
    from door_view_samples import OUT, build

    saved = json.loads(OUT.read_text(encoding="utf-8"))
    key = [(s["name"], s["message"]["reason"], s["message"]["open_above_m"] is None) for s in saved["samples"]]
    assert all(check_message(s["message"]) is None and s["message"]["mock"] is True for s in saved["samples"])
    assert [(s["name"], s["message"]["reason"], s["message"]["open_above_m"] is None) for s in build()] == key
    assert parse_request(saved["request"]) is not None


def test_never_writes_images_or_claims_anyone_is_there():
    src = Path(door_view.__file__).read_text(encoding="utf-8")
    assert not re.search(r"imwrite|imencode|VideoWriter|np\.save|tofile|open\(", src)
    assert [s for s in _strings(door_view) if BANNED.search(s)] == []
