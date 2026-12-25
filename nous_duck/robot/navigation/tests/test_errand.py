"""叫人起床的導航端（ADR-0035 批 5）：門口判斷、結果代碼、整趟流程與中途失敗。
合成地圖＋假 duckd＋假鏡頭＋假插座（全部 mock），沒有上 Pi、沒有實機。`Orchestrator` 扮演 duckd：去一次、叫人、回一次。"""

import json
import math
from dataclasses import replace

import pytest

from duck_nav import errand as ER
from duck_nav import tapgo as T
from duck_nav.doorview import door_view
from duck_nav.geometry import Pose2D
from test_dock_confirm import PlugRig
from test_front import FakeCamera
from test_voice_go import MID, homed  # noqa: F401  （homed 是 fixture）

DOOR = (1.2, 3.97, 2.0, 4.03)  # 目的地房間的門板，剛好填滿門口
WALLS = [(0.0, 3.95, 1.2, 4.05), (2.0, 3.95, 4.0, 4.05)]  # 門口兩側的牆：真的鏡頭也看得到
OTHER_DOOR = (1.5, 2.97, 2.5, 3.03)  # 中間那道門（客廳 → 走廊）
HALL = Pose2D(2.6, 3.5, math.pi)
LIMITS = dict(speed=ER.SPEED, turn_rate=ER.TURN_RATE)


class ErrandRig(PlugRig):
    def __init__(self, m, dock, boxes=(), **kw):
        super().__init__(m, dock, **kw)
        self.cam = FakeCamera(self, list(boxes))


def tapgo(rig, m0, doc, state, *, place=None, home=False, installed=True, hook=None, max_s=1500.0, **kw):
    m, t = T.resolve_target(m0, place=place, return_home=home, dock_installed=installed, home=doc)
    out, n = [], {"i": 0}

    def sleep(dt):
        rig._advance(dt)
        n["i"] += 1
        if hook:
            hook(n["i"], rig)
        assert n["i"] * dt < max_s, "跑太久"

    a = dict(origin="voice", mission_id=MID, front=rig.cam, errand=True, dock_cfg=T.DockCfg(doc), hour=12, **LIMITS) | kw
    code = T.run_mission(m, t.get("x"), t.get("y"), t.get("yaw"), state, rig.request, None, emit=out.append, clock=rig.clock,
                         sleep=sleep, target=t, **a)
    json.dumps(out)
    assert out[-1]["type"] == "result" and code == (0 if out[-1]["ok"] else 1)
    return out[-1], out


def errand_trip(rig, m0, doc, state, place, answer_at=None, can_return=True, **kw):
    """假 duckd 的委託流程（mock）：去 → 最多叫 3 次、每次等 30 秒 → 回充電座。回傳 (去的結果, 叫了幾次, 回的結果)。"""
    go, _ = tapgo(rig, m0, doc, state, place=place, **kw)
    e, calls = go["errand"], 0
    if e["call"] == "none":
        return go, 0, None
    for calls in (1, 2, 3):
        rig.run_fake(30.0)
        if calls == answer_at:
            break
    return go, calls, tapgo(rig, m0, doc, state, home=True, **kw)[0] if can_return else None


def _rig(homed, boxes=(), start=HALL, tmp=None, sigma=0.02, **kw):
    _, m0, doc = homed
    m0 = _with_near(m0)
    m, _ = T.resolve_target(m0, return_home=True, dock_installed=True, home=doc)
    rig = ErrandRig(m, m.dock.pose, boxes, start=start, **kw)
    marks = T.duckd_marks(rig.fake.handle({"cmd": "drive-status"}))
    T.write_pose(tmp, m.map_version, T.PoseState(start, sigma, 0.03, "human_set"), marks, None)
    return rig, m0, doc


def _with_near(m0):
    """加一個近的地點：只靠里程時，稍遠的地方去得了、回程的出發前檢查就過不了（見 test_return_is_refused…）。"""
    h = m0.places["hallway"]
    return replace(m0, places={**m0.places, "hall_near": replace(h, id="hall_near", x=2.0, y=3.35),
                               "living_near": replace(h, id="living_near", room="living_room", x=1.4, y=2.2)})


# ------------------------------------------------------------------ 門口判斷（純幾何）


def _door(home):
    return home.doors["door_hall_brother"]


def _line(y0, y1, x0=1.2, x1=2.0, n=28):
    return [(x0 + (x1 - x0) * i / (n - 1), y0 + (y1 - y0) * i / (n - 1)) for i in range(n)]


FROM = (1.6, 3.5)


def test_door_view_flat_only_when_whole_width_is_a_straight_line_at_the_door(home):
    d = _door(home)
    v = door_view(d, FROM, _line(3.97, 3.97), [])
    assert v["face"] == "flat" and v["cover"] == 1.0 and v["offset_m"] == pytest.approx(0.03)
    assert door_view(d, FROM, _line(3.87, 3.97), [])["face"] == "flat"  # 航向偏一點
    assert door_view(d, FROM, _line(3.97, 3.97, x1=1.65), [])["face"] == "partial"  # 半開
    assert door_view(d, FROM, _line(3.60, 3.60), [])["face"] == "partial"  # 門前 0.4 m 的寬箱子
    assert door_view(d, FROM, _line(3.97, 3.97), [(1.6, 4.3), (1.6, 4.35), (1.65, 4.3)])["face"] == "partial"  # 後面看得到地
    bumpy = [(x, y - (0.15 if 1.45 < x < 1.75 else 0.0)) for x, y in _line(3.97, 3.97)]
    assert door_view(d, FROM, bumpy, [])["face"] == "partial"  # 門前還有箱子
    assert door_view(d, FROM, [], [])["face"] == "none"


def test_flat_box_as_wide_as_the_door_cannot_be_told_apart(home):
    """已知限制：放在門口、和門一樣寬的平面箱子，2D 點分不出來（要感知端給高度）。"""
    assert door_view(_door(home), FROM, _line(3.90, 3.90), [])["face"] == "flat"


# ------------------------------------------------------------------ 結果代碼（純函式）


@pytest.mark.parametrize("reason,cause,data,code,call", [
    ("door_closed", None, {"door_view": {"face": "flat"}}, "door_closed", "at_door"),
    ("door_closed", None, {"door_view": {"face": "partial"}}, "room_unreachable", "at_door"),
    ("door_closed", None, {}, "room_unreachable", "at_door"),
    ("blocked", "front_obstacle", {}, "room_unreachable", "at_door"),
    ("lost", "vision_unavailable", {"sensor_reason": "low_texture"}, "room_unreachable", "at_door"),
    ("lost", "vision_unavailable", {"blocked": "parked"}, "not_reached", "none"),
    ("blocked", "drive_mismatch", {}, "not_reached", "none"),
    ("lost", "dead_reckoning_limit", {}, "not_reached", "none"),
    ("cancelled", "tilt", {}, "not_reached", "none"),
    ("cancelled", "low_voltage", {}, "not_reached", "none"),
    ("cancelled", "local_voice", {}, "stopped", "none"),
    ("cancelled", "operator_preempted", {}, "stopped", "none"),
])
def test_go_codes_at_the_door(home, reason, cause, data, code, call):
    p = home.places["brother_room"]
    kw = dict(started=True, ok=False, reason=reason, cause=cause, data=data, duck_map=home, goal_xy=(p.x, p.y), near="hallway")
    r = ER.summarize("go", pose=Pose2D(1.6, 3.5, 1.57), trusted=True, **kw)
    assert (r["code"], r["call"]) == (code, call) and r["code"] in ER.CODES["go"]
    assert r["door"] == ("door_hall_brother" if call == "at_door" else None) and r["near"] == "hallway"
    # 同樣的原因，但不在那扇門旁邊、還隔著別的門、或位置不可信：都不叫
    for pose, trusted in ((Pose2D(3.4, 3.5, 0.0), True), (Pose2D(1.6, 2.6, 0.0), True), (Pose2D(1.6, 3.5, 0.0), False)):
        q = ER.summarize("go", pose=pose, trusted=trusted, **kw)
        assert q["call"] == "none" and q["code"] in ("not_reached", "stopped") and (trusted or q["near"] is None)


@pytest.mark.parametrize("pose,sigma,call", [
    (Pose2D(1.6, 4.8, 1.57), 0.05, "inside"),
    (Pose2D(1.6, 4.8, 1.57), 0.29, "inside"),
    (Pose2D(1.6, 4.3, 1.57), 0.20, "none"),  # 剛進門：可能還在門外
    (Pose2D(1.6, 3.5, 1.57), 0.05, "at_door"),  # 在門外照原本的規則
    (Pose2D(1.6, 1.5, 1.57), 0.05, "none"),
])
def test_blocked_inside_the_goal_room_calls_from_there(home, pose, sigma, call):
    def f(reason="blocked", cause="front_obstacle", data=None, trusted=True):
        return ER.summarize("go", started=True, ok=False, reason=reason, cause=cause, data=data or {}, duck_map=home, pose=pose,
                            goal_xy=(2.6, 5.2), near="brother_room", trusted=trusted, sigma=sigma)

    r = f()
    assert r["call"] == call and (r["code"] == "room_reached") is (call == "inside") and r["code"] in ER.CODES["go"]
    if call != "inside":
        return
    assert r["door"] is None and r["near"] == "brother_room" and f(cause=None)["code"] == "room_reached"  # 找不到路繞
    # 位置不可信、安全停車、定位、逾時、被人停下：都不叫
    assert f(trusted=False)["call"] == "none"
    for reason, cause, data in (("blocked", "drive_mismatch", {}), ("blocked", None, {"detail": "gait_did_not_start"}), ("timeout", None, {}),
                                ("lost", "dead_reckoning_limit", {}), ("lost", "vision_unavailable", {}), ("fell", None, {}),
                                ("cancelled", "low_voltage", {}), ("cancelled", "tilt", {}), ("cancelled", "local_voice", {})):
        assert f(reason, cause, data)["call"] == "none", (reason, cause)


def test_overlapping_room_boxes_never_count_as_in_the_room(home):
    """L 形房間的外接長方形蓋到別間：分不清在哪一間就不叫（免得在別的房間叫人）。"""
    rooms = dict(home.rooms)
    r = rooms["brother_room"]
    big = replace(home, rooms={**rooms, "brother_room": replace(r, rect=(0.0, 4.0, 5.0, 7.0))})  # 蓋到隔壁書房的一部分
    goal = (2.6, 5.2)
    assert ER.in_goal_room(big, Pose2D(1.6, 4.8, 0.0), goal, 0.05)
    assert not ER.in_goal_room(big, Pose2D(4.2, 5.2, 0.0), goal, 0.05)  # 真的在書房，但也在長方形裡
    assert not ER.in_goal_room(big, Pose2D(3.3, 5.2, 0.0), goal, 0.15)  # 離重疊區不夠遠
    assert not ER.in_goal_room(big, Pose2D(1.6, 4.8, 0.0), (4.2, 5.2), 0.05)  # 目標點自己就分不清
    # 目標點是地圖上的地點：照它自己記的房間；人在的地方照樣要分得清
    named = replace(big, places={**big.places, "corner": replace(big.places["brother_room"], id="corner", x=4.2, y=5.2)})
    assert ER.in_goal_room(named, Pose2D(1.6, 4.8, 0.0), (4.2, 5.2), 0.05) and not ER.in_goal_room(named, Pose2D(4.0, 5.2, 0.0), (4.2, 5.2), 0.05)
    # 和地圖裡房間的順序無關
    flip = replace(big, rooms=dict(reversed(list(big.rooms.items()))))
    assert not ER.in_goal_room(flip, Pose2D(4.2, 5.2, 0.0), goal, 0.05)


def test_overlapping_room_boxes_never_call_at_another_rooms_door(home):
    """目標落在兩間重疊的地方：照地點記的房間認門，不會把別間的門當成目的地的門；人在的地方分不清也不叫。"""
    rooms, place = dict(home.rooms), home.places["brother_room"]
    # 臥室的長方形蓋到隔壁書房；目標點在重疊處，但地點記的是臥室
    big = replace(home, rooms={**rooms, "study_room": rooms["study_room"], "brother_room": replace(rooms["brother_room"], rect=(0.0, 4.0, 5.0, 7.0))},
                  places={**home.places, "corner": replace(place, id="corner", x=4.2, y=5.2)})
    doors = {next(r for r in d.between if r != "hallway"): d for d in home.doors.values() if "hallway" in d.between and
             set(d.between) & {"brother_room", "study_room"}}
    goal = (4.2, 5.2)

    def at(d):
        return Pose2D(d.center[0], d.center[1] - 0.5, math.pi / 2)

    for m in (big, replace(big, rooms=dict(reversed(list(big.rooms.items()))))):  # 和房間的順序無關
        assert ER.room_door(m, at(doors["brother_room"]), goal).id == doors["brother_room"].id
        assert ER.room_door(m, at(doors["study_room"]), goal) is None
        assert ER.room_door(m, at(doors["brother_room"]), (4.3, 5.4)) is None  # 不是地點，分不清是哪一間
    # 走廊的長方形也被別間蓋到：人在哪一間分不清
    both = replace(big, rooms={**big.rooms, "study_room": replace(rooms["study_room"], rect=(0.0, 3.0, 9.0, 7.0))})
    assert ER.room_door(both, at(doors["brother_room"]), goal) is None


def test_return_codes():
    def f(**kw):
        return ER.summarize("return", **{"started": True, "ok": False, **kw})["code"]

    assert f(ok=True) == "docked" and f(started=False) == "not_started"
    assert f(reason="dock_failed", data={"reached_contact": True}) == "dock_unconfirmed"
    assert f(reason="dock_failed", data={"detail": "align"}) == "return_failed"
    assert f(reason="blocked", cause="front_obstacle") == "return_failed"
    assert f(reason="cancelled", cause="local_voice") == "stopped"


# ------------------------------------------------------------------ 整趟（假 duckd、假鏡頭、假插座）


def test_full_errand_from_dock_and_back(homed, tmp_path):
    """出座 → 走到近的地點 → 抬頭停好 → 叫 3 次沒人回答 → 回充電座 → 插座確認。每段的位置靠位姿檔接起來。"""
    from test_undock import _put_on_dock
    _, m0, doc = homed
    m0 = _with_near(m0)
    m, _ = T.resolve_target(m0, return_home=True, dock_installed=True, home=doc)
    rig = ErrandRig(m, m.dock.pose, start=T.dock_base(m.dock))
    _put_on_dock(rig, tmp_path, doc)
    go, calls, back = errand_trip(rig, m0, doc, tmp_path, "living_near")
    assert go["errand"] == {"leg": "go", "code": "arrived", "call": "inside", "door": None, "near": "living_near"}
    assert go["undock_first"] and go["undocked"] and go["head_look"]["released"]["rise"] is True
    assert calls == 3 and back["errand"]["code"] == "docked" and back["dock"]["charging_signal"] == "dock_plug"


def test_answer_stops_calling_and_unconfirmed_dock_is_said_so(homed, tmp_path):
    rig, m0, doc = _rig(homed, start=Pose2D(1.6, 1.5, 0.0), tmp=tmp_path, contact=lambda n: False)
    go, calls, back = errand_trip(rig, m0, doc, tmp_path, "living_near", answer_at=2)
    assert calls == 2 and back["errand"]["code"] == "dock_unconfirmed" and back["maybe_on_dock"] is True


def test_closed_door_stops_outside_faces_it_and_calls_there(homed, tmp_path):
    rig, m0, doc = _rig(homed, [DOOR, *WALLS], tmp=tmp_path)
    go, calls, _ = errand_trip(rig, m0, doc, tmp_path, "brother_room", can_return=False)
    assert go["errand"] == {"leg": "go", "code": "door_closed", "call": "at_door", "door": "door_hall_brother", "near": "hall_near"}, go
    assert calls == 3
    assert go["head_look"]["released"]["rise"] is True and go["fail_express"] is None  # 抬頭準備叫人，不做失敗音效


@pytest.mark.parametrize("name,boxes", [
    ("half_open", [(1.2, 3.97, 1.65, 4.03)]),
    ("box", [(1.45, 3.9, 1.75, 4.1)]),
    ("wide_box_in_front", [(1.2, 3.6, 2.0, 3.95)]),
])
def test_unsure_doorway_is_not_called_a_closed_door(homed, tmp_path, name, boxes):
    rig, m0, doc = _rig(homed, boxes + WALLS, tmp=tmp_path)
    t0 = rig.clock.t
    go, out = tapgo(rig, m0, doc, tmp_path, place="brother_room")
    assert (go["errand"]["code"], go["errand"]["call"]) == ("room_unreachable", "at_door"), go
    assert rig.clock.t - t0 < 120  # 門前的站位被佔住時不會一直原地轉
    y = rig.true[1]
    assert 3.0 < y < 3.75  # 停在走廊側、離門口線有距離


def test_blocked_in_front_of_the_goal_inside_the_room(homed, tmp_path):
    """進了房間，目標前橫著一排東西繞不過去：就地叫，不做失敗音效。一般的「去某處」不受影響。"""
    row = [(0.05, 4.95, 3.45, 5.05)]
    seen = []
    for errand in (True, False):
        d = tmp_path / str(errand)
        rig, m0, doc = _rig(homed, row, tmp=d)
        h = m0.places["brother_room"]
        m0 = replace(m0, places={**m0.places, "room_deep": replace(h, id="room_deep", x=2.8, y=5.3)})
        go, _ = tapgo(rig, m0, doc, d, place="room_deep", errand=errand)
        assert not go["ok"] and (go["reason"], go["cause"]) == ("blocked", "front_obstacle"), go
        assert 4.2 < rig.true[1] < 4.9 and go["head_look"]["released"]["rise"] is True
        seen.append((go.get("errand"), go["fail_express"] is None))
    assert (seen[0][0]["code"], seen[0][0]["call"], seen[0][0]["door"]) == ("room_reached", "inside", None) and seen[0][1]
    assert seen[1] == (None, False)


def test_never_moves_forward_while_looking_at_the_door(homed, tmp_path):
    rig, m0, doc = _rig(homed, [DOOR, *WALLS], tmp=tmp_path)
    log = []
    go, _ = tapgo(rig, m0, doc, tmp_path, place="brother_room", hook=lambda n, r: log.append((r.clock.t, tuple(r.true), r.speeds())))
    end = log[-1][1]
    near = [p for _, p, _ in log if math.hypot(p[0] - end[0], p[1] - end[1]) < 0.02]
    assert len(near) > 100 and max(p[1] for _, p, _ in log) < 3.72  # 門板前緣 3.97，機身前方 0.11


def test_blank_door_that_cannot_be_seen_is_unsure(homed, tmp_path):
    """素色門板：走到門前後鏡頭說看不清楚 10 秒 → 進不了房間，不說門關著。"""
    rig, m0, doc = _rig(homed, WALLS, tmp=tmp_path)

    def hook(n, r):
        if r.true[1] > 3.45 and abs(r.true[0] - 1.6) < 0.25:
            r.cam.mode = "low_texture"

    go, _ = tapgo(rig, m0, doc, tmp_path, place="brother_room", hook=hook)
    assert (go["cause"], go["errand"]["code"]) == ("vision_unavailable", "room_unreachable")


def test_other_door_closed_does_not_call(homed, tmp_path):
    rig, m0, doc = _rig(homed, [OTHER_DOOR], start=Pose2D(1.8, 2.0, 1.2), tmp=tmp_path)
    go, calls, back = errand_trip(rig, m0, doc, tmp_path, "brother_room")
    assert go["reason"] == "door_closed", go
    assert go["errand"]["code"] == "not_reached" and calls == 0 and back is None


def test_stopped_by_voice_neither_calls_nor_returns(homed, tmp_path):
    rig, m0, doc = _rig(homed, start=Pose2D(1.6, 1.5, 0.0), tmp=tmp_path)
    go, calls, back = errand_trip(rig, m0, doc, tmp_path, "hallway", hook=lambda n, r: r.voice_stop_now() if n == 200 else None)
    assert go["errand"]["code"] == "stopped" and calls == 0 and back is None


def test_blocked_on_the_way_back(homed, tmp_path):
    rig, m0, doc = _rig(homed, start=Pose2D(1.6, 1.5, 0.0), tmp=tmp_path)
    go, _ = tapgo(rig, m0, doc, tmp_path, place="hall_near")
    rig.cam.boxes = [(1.0, 0.5, 1.1, 2.95)]  # 客廳中間橫著一排東西，繞不過去
    back, _ = tapgo(rig, m0, doc, tmp_path, home=True)
    assert go["ok"] and back["errand"]["code"] == "return_failed" and back["errand"]["call"] == "none"


def test_return_is_refused_when_position_is_no_longer_good_enough(homed, tmp_path):
    """只靠里程：走到走廊到得了，回程的出發前檢查過不了 → 留在原地（ADR-0035 §8.3），不硬走。"""
    rig, m0, doc = _rig(homed, start=Pose2D(1.6, 1.5, 0.0), tmp=tmp_path)
    go, calls, back = errand_trip(rig, m0, doc, tmp_path, "hallway")
    assert go["errand"]["code"] == "arrived" and (back["code"], back["errand"]["code"]) == ("no_tag_to_localize", "not_started")
    assert back["tag_check"]["why"] == "tags_off"


def test_position_not_good_enough_to_leave(homed, tmp_path):
    rig, m0, doc = _rig(homed, start=Pose2D(1.6, 1.5, 0.0), tmp=tmp_path, sigma=0.25)
    go, _ = tapgo(rig, m0, doc, tmp_path, place="brother_room")
    assert go["code"] == "too_far_uncertain" and go["errand"]["code"] == "not_started"
    assert not any(s["cmd"] == "drive-cmd" for s in rig.sent)


@pytest.mark.parametrize("kw,code", [
    ({"front": None}, "errand_needs_front_camera"), ({"origin": "console"}, "errand_needs_stop_phrase"),
    ({"speed": 0.05}, "errand_fixed_speed"), ({"turn_rate": 0.2}, "errand_fixed_speed"),
    ({"installed": False, "home": True, "place": None}, "dock_not_installed"),
])
def test_limits_refuse_before_moving(homed, tmp_path, kw, code):
    rig, m0, doc = _rig(homed, tmp=tmp_path)
    r, _ = tapgo(rig, m0, doc, tmp_path, **{"place": "hallway", **kw})
    assert r["code"] == code and r["errand"]["code"] == "not_started"
    assert not any(s["cmd"] == "drive-cmd" for s in rig.sent)


def test_point_target_is_refused(homed):
    assert T.errand_problem({"kind": "point"}, "voice", 0.06, 0.29, True) == "errand_place_only"


def test_off_by_default_no_errand_field_and_no_door_check(homed, tmp_path):
    rig, m0, doc = _rig(homed, [DOOR, *WALLS], tmp=tmp_path)
    r, out = tapgo(rig, m0, doc, tmp_path, place="brother_room", errand=False)
    assert r["reason"] == "door_closed" and "errand" not in r
    assert not any("door_view" in (o.get("data") or {}) for o in out if o["type"] == "event")


def test_too_close_to_the_door_backs_off_before_looking(homed, tmp_path):
    """直直開向門板，停下時離門只剩約 0.3 m、鏡頭看不到整片：先回到站位再看，才判得出是門。"""
    rig, m0, doc = _rig(homed, [DOOR, *WALLS], start=Pose2D(1.65, 3.05, math.pi / 2), tmp=tmp_path)
    ys = []
    go, _ = tapgo(rig, m0, doc, tmp_path, place="brother_room", hook=lambda n, r: ys.append(r.true[1]))
    assert max(ys) > 3.65 and rig.true[1] < max(ys) - 0.03  # 真的先太近、再退開（到站位的容許量 0.12 m 內就算到）
    assert go["errand"]["code"] == "door_closed", go


def _cli_check(homed, tmp_path, capsys, *extra):
    p, _, _ = homed
    rig, _, _ = _rig(homed, start=Pose2D(1.6, 1.5, 0.0), tmp=tmp_path)
    code = T.main(["check", "--map", str(p), "--state-dir", str(tmp_path), *extra], request=rig.request, boot=None)
    return code, json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_check_accepts_errand_with_the_same_limits(homed, tmp_path, capsys):
    ok = ["--place", "hallway", "--errand", "--front-camera"]
    code, r = _cli_check(homed, tmp_path, capsys, *ok)
    assert code == 0 and r["ok"], r
    assert r["look_pose"] == "look_up"  # duckd 用它算抬頭夠不夠高
    assert "look_pose" not in _cli_check(homed, tmp_path, capsys, "--place", "hallway")[1]
    for extra, want in ((["--place", "hallway", "--errand"], "errand_needs_front_camera"), ([*ok, "--speed", "0.05"], "errand_fixed_speed"),
                        (["--at", "2.0,2.0", "--errand", "--front-camera"], "errand_place_only")):
        code, r = _cli_check(homed, tmp_path, capsys, *extra)
        assert code == 1 and r["code"] == want and r["look_pose"] == "look_up", r


def test_tilt_before_start_is_in_cause(homed, tmp_path):
    """duckd 看 cause 關總開關：沒出發時也要帶（mock 的 drive-status）。"""
    rig, m0, doc = _rig(homed, tmp=tmp_path)
    ask = rig.request
    rig.request = lambda q: {**ask(q), "tilt": {"state": "tripped", "deg": 20.0, "tripped": True}} if q.get("cmd") == "drive-status" else ask(q)
    r, _ = tapgo(rig, m0, doc, tmp_path, place="hallway")
    assert r["errand"]["code"] == "not_started" and r["code"] == r["cause"] and r["cause"].startswith("tilt"), r
