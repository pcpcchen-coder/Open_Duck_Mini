"""抬頭看的收送（`duck_nav.look_link`）：請求、期限、檢查回覆，和整趟（假 duckd、假的感知端）。

請求交給感知端**真的** `TagLookRequests`（D 線）判斷收不收；畫面與辨識是假的（mock）。沒有上 Pi、沒有實機。
"""

import json
import math
import socket
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from duck_nav import look_link as L
from duck_nav.doorview import above_door
from duck_nav.geometry import Pose2D
from duck_nav.mock_sensors import HeadTagCamera
from duck_nav.runner import NavRunner, stage1_navigator
from duck_nav.tagview import DOCK_LOOK_DEG, HEAD_UP_DEG
from test_errand import DOOR, HALL, WALLS, _rig, tapgo
from test_head_look import LookRig
from test_runner_fake_duckd import START
from test_tag_localization import N, S, tagged
from test_voice_go import homed  # noqa: F401  （fixture）

PERCEPTION = Path(__file__).resolve().parents[2] / "perception"
FIX = PERCEPTION / "tests" / "fixtures"


@pytest.fixture
def tl():
    sys.path.insert(0, str(PERCEPTION))
    try:
        return pytest.importorskip("duck_perception.tag_look")
    finally:
        sys.path.pop(0)


class Wire:
    """假的線路：送出的請求與要給導航的回覆。"""

    def __init__(self, **kw):
        self.out, self.inbox = [], []
        self.link = L.LookLink(self.out.append, self._recv, **{"door": True, "accept_mock": True, **kw})

    def _recv(self):
        got, self.inbox = self.inbox, []
        return got

    def reply(self, m, now):
        self.inbox.append(m if isinstance(m, bytes) else json.dumps(m).encode())
        return self.link.poll(now)


TAGS = {"tags": [{"id": 3, "size_m": 0.15}, {"id": 8, "size_m": 0.15}]}
DOOR_WANT = {"door": {"x": 0.6, "y": 0.0, "yaw": 3.14, "width_m": 0.8}}


def _msg(w, t, **kw):
    m = {"type": "tag_observations", "v": 1, "seq": 1, "mission_id": "m", "req": w.link.req, "t_capture": t, "frame": "base",
         "valid": True, "reason": "ok", "head": {"pitch_deg": 22.0, "yaw_deg": 0.0}, "mock": False,
         "tags": [{"id": 3, "family": "tag36h11", "x": 1.4, "y": 0.1, "yaw": 3.1, "sigma_xy": 0.03, "sigma_yaw": 0.05}]}
    return {**m, **kw}


# ------------------------------------------------------------------ 請求


def test_request_every_half_second_then_stop_once():
    w = Wire()
    for i in range(41):
        w.link.request(TAGS, "m", 100 + i * 0.05)
    w.link.request(None, "m", 102.05)
    w.link.request(None, "m", 102.10)
    assert [m["active"] for m in w.out] == [True] * 5 + [False]
    assert {m["req"] for m in w.out} == {100} and w.out[0]["tags"] == TAGS["tags"]
    w.link.request(DOOR_WANT, "m", 103.0)
    assert w.out[-1]["type"] == "door_look" and w.out[-1]["req"] == 101  # 兩種共用一串


def test_requests_are_accepted_by_the_real_perception_parser(tl):
    w = Wire()
    w.link.request(TAGS, "m", 100.0)
    w.link.request(None, "m", 100.5)
    w.link.request(DOOR_WANT, "m", 101.0)
    got = [tl.parse_request(m) for m in w.out]
    assert [g.active for g in got] == [True, False, True] and got[0].sizes == {3: 0.15, 8: 0.15} and got[2].door.width_m == 0.8
    assert (L.MAX_STOP_S, L.MAX_MISSION_S, L.NEW_STOP_M) == (tl.MAX_STOP_S, tl.MAX_MISSION_S, tl.NEW_STOP_M) and L.LOOK_S < tl.MAX_REQ_S
    assert (L.REQUEST_PORT, L.OBS_PORT, L.TAG_FAMILY) == (tl.REQUEST_PORT, tl.OBS_PORT, tl.FAMILY)


def test_time_limits_per_stop_and_per_mission():
    w, t = Wire(), 100.0

    def look(travel):
        nonlocal t
        w.link.request(TAGS, "m", t, travel)
        t += 8.0
        w.link.request(None, "m", t, travel)

    for _ in range(3):
        assert w.link.allowed(1.0)
        look(1.0)
    assert not w.link.allowed(1.1)  # 同一個地方已經 24 s
    n = 3
    while w.link.allowed(1.0 + n):
        look(1.0 + n)
        n += 1
    assert n == 15  # 任務合計 120 s


def test_only_asks_for_what_is_turned_on(home):
    w = Wire(tags=False)
    w.link.request(TAGS, "m", 1.0)
    w.link.request({"tags": []}, "m", 1.0)
    w.link.request(DOOR_WANT, None, 1.0)
    assert w.out == []
    m = replace(home, tags={i: replace(t, id=i) for i, t in enumerate(list(home.tags.values())[:1] * 80)})
    assert len(L.tag_specs(m, Pose2D(1, 1, 0))) == 64


# ------------------------------------------------------------------ 回覆


def test_shared_samples_from_perception():
    for name, want in (("tag_observations_samples.json", TAGS), ("door_view_samples.json", DOOR_WANT)):
        for s in json.loads((FIX / name).read_text(encoding="utf-8"))["samples"]:
            w, m = Wire(), s["message"]
            w.link.request(want, m["mission_id"], 1000.0)
            tags, doors = w.reply({**m, "req": w.link.req}, 1010.0)
            assert w.link.stats["dropped"] == {}, s["name"]
            if want is TAGS:
                assert [o.tag_id for o in tags] == [t["id"] for t in m["tags"]] and all(o.mock for o in tags)
            else:
                assert (doors[0].valid, doors[0].reason, doors[0].open_above_m) == (m["valid"], m["reason"], m["open_above_m"])


@pytest.mark.parametrize("change,why", [
    ({"req": 99}, "old_req"), ({"mission_id": "other"}, "old_req"), ({"t_capture": 99.9}, "time"), ({"t_capture": 105.0}, "time"),
    ({"v": 2}, "bad"), ({"frame": "camera"}, "bad"), ({"type": "door_view"}, "bad"), ({"valid": False}, "bad"),
    ({"valid": False, "reason": "too_dark"}, "bad"),  # 無效卻帶標籤
    ({"mock": None}, "bad"), ({"t_capture": float("nan")}, "bad"),
    ({"tags": [{"id": 3, "family": "tag36h11", "x": 1, "y": 0, "yaw": 0, "sigma_xy": 0, "sigma_yaw": 0.1}]}, "bad"),
    ({"tags": [{"id": 3, "family": "other", "x": 1, "y": 0, "yaw": 0, "sigma_xy": 0.1, "sigma_yaw": 0.1}]}, "bad"),
])
def test_bad_or_old_replies_are_dropped(change, why):
    w = Wire()
    w.link.request(TAGS, "m", 100.0)
    assert w.reply(_msg(w, 100.5, **change), 101.0) == ([], []) and w.link.stats["dropped"] == {why: 1}


def test_order_unknown_ids_and_garbage():
    w = Wire()
    assert w.reply(b"\xff{", 1.0) == ([], []) and w.reply(b"[1]", 1.0) == ([], [])
    w.link.request(TAGS, "m", 100.0)
    assert len(w.reply(_msg(w, 100.5, seq=5), 101.0)[0]) == 1
    assert w.reply(_msg(w, 100.5, seq=5), 101.0)[0] == [] and w.reply(_msg(w, 100.4, seq=6), 101.0)[0] == []
    other = _msg(w, 100.6)["tags"][0] | {"id": 7}
    assert w.reply(_msg(w, 100.6, tags=[other]), 101.0)[0] == []  # 沒問的編號
    assert w.reply(_msg(w, 100.7, valid=False, reason="too_dark", tags=[]), 101.0)[0] == []
    assert w.link.stats["invalid"] == {"too_dark": 1}
    w.link.stop(101.0)
    assert w.reply(_msg(w, 100.8), 101.0)[0] == []  # 看完了才到


def test_mock_replies_are_refused_on_a_real_map():
    w = Wire(accept_mock=False)
    w.link.request(TAGS, "m", 100.0)
    assert w.reply(_msg(w, 100.5, mock=True), 101.0)[0] == [] and w.link.stats["dropped"] == {"mock": 1} and w.link.stats["mock"]
    assert len(w.reply(_msg(w, 100.6), 101.0)[0]) == 1


def test_real_udp_loopback_round_trip():
    srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    srv.bind(("127.0.0.1", 0))
    srv.settimeout(2.0)
    link = L.open_link(tags=True, door=False, accept_mock=True, request_port=srv.getsockname()[1], obs_port=0)
    try:
        link.request(TAGS, "m", 100.0)
        assert json.loads(srv.recv(65536))["type"] == "tag_look"
    finally:
        link.close()
        srv.close()


# ------------------------------------------------------------------ 門口上方


def _d(open_above=0.6, top=None, reason="ok"):
    return L.DoorObs(reason == "ok", reason, open_above if reason == "ok" else None, top)


@pytest.mark.parametrize("looks,want", [
    ([_d()] * 3, ("open", "ok")),
    ([_d(reason="head_moving")] * 4 + [_d()] * 3, ("open", "ok")),
    ([_d()] * 2, ("unknown", "too_few")),
    ([_d()] * 5 + [_d(None, 0.98)], ("unknown", "not_open")),  # 有一張看到門板
    ([_d(0.8)] * 3, ("unknown", "not_open")),
    ([_d()] * 5 + [_d(reason="distance_mismatch")], ("unknown", "distance_mismatch")),
    ([_d(reason="head_pose")] * 2 + [_d(reason="head_moving")] * 4 + [_d()] * 3, ("open", "ok")),  # 頭還在抬的不算
    ([_d()] * 5 + [_d(reason="head_moving")], ("unknown", "head_moving")),  # 看清楚之後頭又動了
    ([_d(reason="head_moving")] * 4, ("unknown", "head_moving")),
    ([_d(reason="low_texture")] * 9, ("unknown", "low_texture")),
    ([_d(reason="too_far")], ("unknown", "too_far")),
    ([], ("unknown", "no_reply")),
])
def test_only_a_clear_opening_overrules_the_door(looks, want):
    assert above_door(looks, 3, 0.8) == want


@pytest.mark.parametrize("reason", sorted(L.REASONS - {"ok"}) + ["other"])
@pytest.mark.parametrize("at", [1, 5])
def test_any_unknown_among_open_ones_keeps_the_door_closed(reason, at):
    looks = [_d()] * 5
    looks.insert(at, _d(reason=reason))
    assert above_door(looks, 3, 0.8) == ("unknown", reason)


def test_head_pose_after_a_clear_view_overrules_the_opening():
    """看清楚過之後又出現 head_pose：否決，就算後面又有夠多張說是通的。"""
    assert above_door([_d(reason="head_pose")] + [_d()] * 3, 3, 0.8) == ("open", "ok")
    assert above_door([_d()] * 3 + [_d(reason="head_pose")], 3, 0.8) == ("unknown", "head_pose")
    assert above_door([_d(), _d(reason="head_pose")] + [_d()] * 9, 3, 0.8) == ("unknown", "head_pose")


@pytest.mark.parametrize("reasons", [["head_moving"] * 20, ["head_pose"] * 20, ["head_moving", "head_pose"] * 10])
def test_head_never_settled_keeps_the_door_closed(reasons):
    """全程只有 head_moving／head_pose，沒有任何一張看清楚：不改判。"""
    assert above_door([_d(reason=r) for r in reasons], 3, 0.8) == ("unknown", reasons[-1])


@pytest.mark.parametrize("key,value", [("x", 1e200), ("y", -21.0), ("yaw", 1e9), ("sigma_xy", 1e200), ("sigma_yaw", 50.0),
                                       ("x", float("inf")), ("x", 10**400)])
def test_out_of_range_numbers_are_no_observation(key, value):
    w = Wire()
    w.link.request(TAGS, "m", 100.0)
    tag = _msg(w, 100.5)["tags"][0]
    assert w.reply(_msg(w, 100.5, tags=[{**tag, key: value}]), 101.0) == ([], []) and w.link.stats["dropped"] == {"bad": 1}
    w.link.request(DOOR_WANT, "m", 102.0)
    door = {**_msg(w, 102.5), "type": "door_view", "top_m": None, "open_above_m": abs(value) if key == "x" else -1.0}
    assert w.reply(door, 103.0) == ([], []) and w.link.stats["dropped"] == {"bad": 2}


def test_reasons_are_a_fixed_list(tl):
    from duck_perception.door_view import REASONS as DOOR_REASONS
    assert L.REASONS == set(tl.REASONS) | set(DOOR_REASONS)
    w = Wire()
    w.link.request(TAGS, "m", 100.0)
    w.reply(_msg(w, 100.5, valid=False, reason="任意文字", tags=[]), 101.0)
    assert w.link.stats["invalid"] == {"other": 1}


# ------------------------------------------------------------------ 整趟：假 duckd＋假的感知端


class BeatRig(LookRig):
    """收任務心跳的假 duckd（mock）。"""

    def _fake_handle(self, req):
        return {"ok": True} if req.get("cmd") == "mission" else super()._fake_handle(req)


class FakePerception:
    """假的感知端（mock）：收不收請求由 D 線真的 `TagLookRequests` 決定；看到什麼由 `view`（`DoorView`）或幾何決定。"""

    def __init__(self, tl, rig, view=None, tagcam=None, **kw):
        self.tl, self.rig, self.view, self.tagcam = tl, rig, view, tagcam
        self.wire = Wire(**kw)
        self.reqs = tl.TagLookRequests(self._take)
        self.seq, self.up_since, self.active, self.first_sent = 0, None, [], None
        #: 第一次開始看之後幾秒有人開始對話、說多久（秒）；對話時頭被借走，結束後要再收到 `look_up` 才抬上來
        self.talk: tuple[float, float] | None = None
        self.never_up = False
        self.asked: list[dict] = []  # 收到的請求，原樣
        self.said: list[tuple[int, float, str]] = []  # (請求編號, 時間, 原因)
        advance = rig._advance

        def step(dt):
            advance(dt)
            self.step()

        rig._advance = step

    def _take(self):
        if self.wire.out and self.first_sent is None:
            self.first_sent = self.rig.clock.t
        self.asked += self.wire.out
        got, self.wire.out[:] = [json.dumps(m).encode() for m in self.wire.out], []
        return got

    def _status(self):
        r = self.rig
        beats = [s for s in r.sent if s["cmd"] == "mission"][-1:]
        hb = {"id": beats[0]["id"], "by": "nav", "expires_in_s": 1.0} if beats and not beats[0].get("release") else None
        return {"ok": True, "voice_mission": {"heartbeat": hb}, "tracks": {"odometry": {"x_m": r.true[0], "y_m": r.true[1]}}}

    def step(self):
        r, now, tl = self.rig, self.rig.clock.t, self.tl
        heads = [s for s in r.sent if s["cmd"] == "head-look"][-1:]
        up = bool(heads and heads[0].get("release"))
        talking, raised = False, up
        if self.talk is not None and self.active:
            t0 = self.active[0][0] + self.talk[0]
            talking = t0 <= now < t0 + self.talk[1]
            if now >= t0:
                raised = not talking and up and any(t >= t0 + self.talk[1] and q.get("pose") in ("look_up", "dock_look") for t, q in r.looks)
        self.up_since = (self.up_since or now) if raised else None
        look = self.reqs.update(self._status(), now)
        if look is None:
            return
        self.active.append((now, up, r.speeds()))
        if len(self.active) == 1:
            assert now == self.first_sent  # 第一包請求就對得上心跳
        self.seq += 1
        pitch = DOCK_LOOK_DEG if heads and heads[0].get("pose") == "dock_look" else HEAD_UP_DEG
        head = tl.HeadAngles(pitch, 0.0, 0.0)
        ready = raised and now - self.up_since > 1.0 and not self.never_up
        why = "ok" if ready else "head_pose" if talking or self.never_up else "head_moving"
        self.said.append((look.req, now, why))
        if look.door is not None:
            from duck_perception.door_view import DoorView, door_view_message  # 已由 tl 載入
            view = self.view if ready else DoorView(why)
            m = door_view_message(look.mission_id, look.req, self.seq, now, view, head, True)
        else:
            pose = Pose2D(r.true[0], r.true[1], r.yaw0 + r.fake.gyro.true_yaw)
            tags = [tl.TagPose(o.tag_id, o.x, o.y, 0.9, o.yaw, o.sigma_xy, o.sigma_yaw, 1.0, False)
                    for o in self.tagcam.observe(pose, pitch) if o.tag_id in look.sizes] if ready else []
            m = tl.observations_message(look, self.seq, now, why, head, tags, True)
            assert tl.check_message(m) is None
        self.wire.inbox.append(json.dumps(m).encode())


def _tag_run(home, tl, on=True, **kw):
    m = tagged(home, (0.001, 2.3, 0.0, 0.9), (2.7, 2.949, S, 0.9), (2.2, 3.949, S, 0.9), (2.7, 0.001, N, 0.9))
    r = BeatRig(m, tag_localization=on)
    p = FakePerception(tl, r, tagcam=HeadTagCamera(m, seed=3))
    vars(p).update(kw)
    r.runner = NavRunner(r.nav, r.request, clock=r.clock, look=p.wire.link)
    assert r.runner.begin("hallway", START, sigma_xy=0.14)["status"] == "accepted"
    r.run(300)
    return r, p


def test_tags_over_the_link_fix_the_position(home, tl):
    r, p = _tag_run(home, tl)
    res = r.runner.result
    assert res.ok, (res.reason, res.cause)
    assert any((e.get("data") or {}).get("detail") == "tag_fix" for e in res.events)
    assert p.reqs.bad == p.reqs.ignored == p.reqs.limited == 0
    assert p.active and all(up and v < 1e-3 for _, up, v in p.active)  # 只在抬著頭、車停著時要鏡頭
    s = p.wire.link.stats
    assert s["mock"] and s["received"] > 5 and set(s["dropped"]) <= {"old_req"} and s["looks"] >= 1  # 看完才到的會丟掉


def _details(r):
    return [d for e in r.runner.result.events if (d := (e.get("data") or {}).get("detail")) in ("tag_fix", "tag_not_seen")]


def test_look_up_pose_is_asked_for_only_while_looking(home, tl):
    """抬頭看的期間每 0.5 s 帶 `pose: look_up` 重送；到點的抬頭、低頭看路都不帶。"""
    r, p = _tag_run(home, tl)
    ups = [t for t, q in r.looks if q.get("pose")]
    assert ups and all(q == {"cmd": "head-look", "source": "mission", "release": True, "rise": True, "pose": "look_up"}
                       for _, q in r.looks if q.get("pose"))
    assert min(b - a for a, b in zip(ups, ups[1:])) >= 0.5 - 1e-9
    assert len(ups) > len(r.runner.result.head_look["raised"])
    assert [q for _, q in r.looks if q.get("release") and not q.get("pose")] == [
        {"cmd": "head-look", "source": "mission", "release": True, "rise": True}] == [r.looks[-1][1]]


def test_short_conversation_goes_on_in_the_same_look(home, tl):
    """抬頭看到一半有人說話 2 s：時間照算，結束後在同一次裡接著看，不另開一次。"""
    r, p = _tag_run(home, tl, talk=(0.5, 2.0))
    assert r.runner.result.ok and _details(r)[0] == "tag_fix"
    first = [(t, why) for req, t, why in p.said if req == p.said[0][0]]
    assert {w for _, w in first} >= {"head_pose", "ok"} and first[-1][0] - first[0][0] <= r.nav.cfg.tag_look_timeout_s + 0.1


def test_long_conversation_uses_up_the_look_and_the_trip_goes_on(home, tl):
    """說得比這一次的時間久：不延長，當成沒看到，照里程走。"""
    r, p = _tag_run(home, tl, talk=(0.5, 200.0))
    assert r.runner.result.done and _details(r)[0] == "tag_not_seen"
    by_req = {}
    for req, t, _ in p.said:
        by_req.setdefault(req, []).append(t)
    assert all(ts[-1] - ts[0] <= r.nav.cfg.tag_look_timeout_s + 0.1 for ts in by_req.values())
    assert p.reqs.limited == 0  # 沒有拖到感知端的上限


def test_head_never_high_enough_goes_on_with_odometry(home, tl):
    """duckd 給的姿勢不夠高（感知端一直回 `head_pose`）：找標籤照里程走，不當成標籤對不上。"""
    r, p = _tag_run(home, tl, never_up=True)
    assert r.runner.result.done and "tag_fix" not in _details(r) and _details(r)
    assert r.runner.result.cause != "tag_mismatch" and {w for _, _, w in p.said} == {"head_pose"}


def _back(r):
    return [s for s in r.sent if s["cmd"] == "drive-cmd" and s["vx"] < 0]


def _dock_run(homed, tl, silent=False, **kw):
    """回充：從座前跑到開始倒退或任務結束。"""
    from duck_nav import tapgo as T
    from duck_nav.geometry import compose
    from duck_nav.mapfile import Tag
    _, m0, doc = homed
    m, _ = T.resolve_target(m0, return_home=True, dock_installed=True, home=doc)
    at = [compose(m.dock.pose, Pose2D(0.06, y, 0.0)) for y in (-0.15, 0.15)]
    m = replace(m, tags={i: Tag(i, 0.15, p.x, p.y, 0.7, p.yaw) for i, p in enumerate(at, 100)})
    start = compose(m.dock.pose, Pose2D(1.6, 0.05, math.pi))
    r = BeatRig(m, start=start, dock_align=True, odom_turn_shift=True)
    p = FakePerception(tl, r, tagcam=HeadTagCamera(m, seed=3))
    vars(p).update(kw)
    if silent:
        p.wire.link.recv = lambda: []
    r.runner = NavRunner(r.nav, r.request, clock=r.clock, look=p.wire.link)
    assert r.runner.begin_home(start, 0.03, 0.03)["status"] == "accepted"
    while not r.runner.result.done and not _back(r) and r.clock.t < 10_000 + 400:
        r._advance(0.05)
        r.runner.tick()
    return r, p


@pytest.mark.parametrize("answers", [True, False, "head_pose"])
def test_dock_align_looks_go_through_the_link(homed, tl, answers):
    """座前對位（`dock_align`）的遠、近兩次也走這條收送；感知端沒有回覆就不倒退。"""
    r, p = _dock_run(homed, tl, silent=not answers, never_up=answers == "head_pose")
    looks = [e["data"] for e in r.runner.result.events if (e.get("data") or {}).get("detail") == "dock_align"]
    assert p.reqs.bad == p.reqs.ignored == p.reqs.limited == 0 and all(up and v < 1e-3 for _, up, v in p.active)
    if answers is True:
        assert [(q["at"], q["result"], q["tags"]) for q in looks[-2:]] == [("far", "ok", [100, 101]), ("near", "ok", [100, 101])] and _back(r)
    else:
        assert r.runner.result.cause == "dock_align" and not _back(r) and {q["result"] for q in looks} == {"not_seen"}


def _streaks(looks):
    """每一段連續的 `look_up`：從第一則到接著的低頭或結束（沒帶 pose 的那一則）幾秒。"""
    out, t0 = [], None
    for t, q in looks:
        if q.get("pose") == "look_up":
            t0 = t if t0 is None else t0
        elif t0 is not None:
            out.append(t - t0)
            t0 = None
    assert t0 is None, "最後一段抬頭之後沒有低頭也沒有結束"
    return out


@pytest.mark.parametrize("talk", [None, (0.5, 200.0)])
@pytest.mark.parametrize("what", ["tags", "door", "dock"])
def test_every_look_up_ends_well_before_the_duckd_limit(home, homed, tmp_path, tl, what, talk):
    """每一段抬頭不超過 9 s，之後一定低頭或結束：正常流程碰不到 duckd 的抬頭上限（`LOOK_UP_MAX_S` 60 s），對話很久也一樣。"""
    if what == "tags":
        r, p = _tag_run(home, tl, talk=talk)
        looks = r.looks
    elif what == "dock":
        r, p = _dock_run(homed, tl, talk=talk)
        looks = r.looks
    else:
        go, _, p, _ = _door_run(homed, tmp_path, tl, {"reason": "ok", "open_above_m": 0.6}, talk=talk)
        assert go["errand"]["code"] == ("door_closed" if talk else "room_unreachable")
        looks = p.rig.looks
    got = _streaks(looks)
    assert p.active and got and max(got) <= 9.0, got
    if talk:
        assert max(got) > 7.5  # 真的用完一次的時間，不是根本沒看


def test_blocked_reason_is_only_recorded(home, tl, monkeypatch):
    """duckd 回的 `look.last.blocked` 記進那一次抬頭的紀錄；走法和沒有這個欄位時一樣。"""
    plain, _ = _tag_run(home, tl)
    assert all(x["blocked"] == [] for x in plain.runner.result.head_look["raised"])
    handle, n = BeatRig._fake_handle, []

    def blocked(self, req):
        rep = handle(self, req)
        if req.get("pose"):
            n.append(1)
            rep["look"]["last"]["blocked"] = {2: "conversation", 3: "conversation", 4: "time_limit"}.get(len(n))
        return rep

    monkeypatch.setattr(BeatRig, "_fake_handle", blocked)
    r, _ = _tag_run(home, tl)
    a, b = plain.runner.result, r.runner.result
    assert [x["blocked"] for x in b.head_look["raised"]][:2] == [["conversation", "time_limit"], []]
    assert (b.ok, r.true, r.clock.t, _details(r)) == (a.ok, plain.true, plain.clock.t, _details(plain))


@pytest.mark.parametrize("rep", [None, {}, {"look": None}, {"look": {"last": None}}, {"look": {"last": {"blocked": 3}}}])
def test_odd_replies_leave_the_record_empty(home, rep):
    r = BeatRig(home, tag_localization=True)
    r.runner.result.head_look["raised"].append({"blocked": []})
    r.runner._note_up_blocked(rep)
    assert r.runner.result.head_look["raised"] == [{"blocked": []}]


@pytest.mark.parametrize("kw,counts", [({}, True), ({"never_up": True}, False), ({"talk": (0.5, 200.0)}, False)])
def test_tags_are_gone_only_when_the_pictures_were_good(home, tl, kw, counts):
    """牆上其實沒有標籤：感知端回 `ok` 而且沒有標籤才算不在；一直 `head_pose`（姿勢不對、對話）不算看過，下一站照樣找。"""
    r, _ = _tag_run(home, tl, tagcam=HeadTagCamera(replace(home, tags={}), seed=3), **kw)
    stops = [d for e in r.runner.result.events if (d := e.get("data") or {}).get("detail") in ("tag_fix", "tag_not_seen")]
    assert stops and all(d["detail"] == "tag_not_seen" and bool(d["tags_gone"]) is counts for d in stops)
    gone = [i for d in stops for i in d["tags_gone"]]
    assert len(gone) == len(set(gone))  # 同一張不會再停一次


def test_dock_align_still_looks_at_tags_marked_gone(homed, tl, monkeypatch):
    """路上當成不在的標籤，座前對位照樣看（另一個開關）。"""
    from duck_nav import navigator as NV
    reset = NV.Navigator._tag_reset
    monkeypatch.setattr(NV.Navigator, "_tag_reset", lambda self: (reset(self), self._tag_gone.update(range(200)))[0])
    test_dock_align_looks_go_through_the_link(homed, tl, True)


def test_nothing_is_requested_when_off(home, tl):
    r, p = _tag_run(home, tl, on=False)
    assert r.runner.result.ok and p.active == [] and p.wire.link.stats["sent"] == 0


def test_no_reply_goes_on_with_odometry(home, tl):
    m = tagged(home, (0.001, 2.3, 0.0, 0.9), (2.7, 2.949, S, 0.9), (2.2, 3.949, S, 0.9))
    r, w = BeatRig(m, tag_localization=True), Wire()
    r.runner = NavRunner(r.nav, r.request, clock=r.clock, look=w.link)
    r.runner.begin("hallway", START, sigma_xy=0.14)
    r.run(300)
    res = r.runner.result
    assert res.done and any((e.get("data") or {}).get("detail") == "tag_not_seen" for e in res.events)
    assert w.link.stats["received"] == 0 and w.out[-1]["active"] is False


def test_no_request_before_a_heartbeat_gets_through(home):
    r, w = LookRig(home), Wire()
    r.runner = NavRunner(r.nav, r.request, clock=r.clock, look=w.link)
    r.nav.look_request = lambda: TAGS
    r.runner.result.mission_beat.update(sent=2, failed=2)
    r.runner._look_request(r.clock.t)
    assert w.out == []


def _door_run(homed, tmp_path, tl, view, sigma=0.02, door_look=True, talk=None):
    from duck_perception.door_view import DoorView
    rig, m0, doc = _rig(homed, [DOOR, *WALLS], tmp=tmp_path, sigma=sigma)
    p = FakePerception(tl, rig, view=DoorView(**view), tags=False, door=door_look)
    p.talk, rig.looks, ask = talk, [], rig.request

    def request(q):
        if q.get("cmd") == "head-look":
            rig.looks.append((rig.clock.t, dict(q)))
        return ask(q)

    rig.request = request
    ys = []
    go, out = tapgo(rig, m0, doc, tmp_path, place="brother_room", look=p.wire.link, hook=lambda n, r: ys.append(r.true[1]))
    data = next(o["data"] for o in out if o["type"] == "event" and "door_view" in (o.get("data") or {}))
    return go, data["door_view"], p, ys


@pytest.mark.parametrize("view,code,above", [
    ({"reason": "ok", "open_above_m": 0.6}, "room_unreachable", ("open", "ok")),
    ({"reason": "ok", "top_m": 0.98, "dist_m": 0.6}, "door_closed", ("unknown", "not_open")),
    ({"reason": "low_texture"}, "door_closed", ("unknown", "low_texture")),
    ({"reason": "distance_mismatch"}, "door_closed", ("unknown", "distance_mismatch")),
    ({"reason": "head_pose"}, "door_closed", ("unknown", "head_pose")),  # 姿勢一直不夠高
])
def test_door_look_only_overrules_when_clearly_open(homed, tmp_path, tl, view, code, above):
    go, dv, p, ys = _door_run(homed, tmp_path, tl, view)
    assert go["errand"]["code"] == code and go["errand"]["call"] == "at_door", go
    assert dv["face"] == "flat" and (dv["above"], dv["above_why"]) == above
    assert p.active and all(up and v < 1e-3 for _, up, v in p.active)
    assert p.reqs.bad == p.reqs.limited == 0  # 任務結束那一拍的包晚於心跳放開，被忽略沒關係：感知端那時已經結束
    assert max(ys) < 3.72  # 說通的也不往前走
    assert go["look"]["looks"] == 1 and go["look"]["mock"] is True


def test_door_look_off_or_position_unsure_keeps_the_2d_answer(homed, tmp_path, tl):
    view = {"reason": "ok", "open_above_m": 0.6}
    go, dv, p, _ = _door_run(homed, tmp_path, tl, view, door_look=False)
    assert go["errand"]["code"] == "door_closed" and "above" not in dv and p.active == []


def test_door_look_not_started_when_position_is_unsure(home):
    nav = stage1_navigator(home, front_vision=True, door_check=True, door_look=True)
    from duck_nav.types import SensorFrame
    nav.loc.set_pose(Pose2D(1.6, 3.4, math.pi / 2), 0.02, 0.03)
    assert nav.go_to("brother_room")["status"] == "accepted"
    nav.mission.door_fail, nav.mission.goal_yaw = "door_hall_brother", math.pi / 2
    f = SensorFrame(t=0.0, dt=0.05)
    nav._door_scan = {}
    assert nav._door_look_start(f, {}) is None and nav._door_scan["spec"]["x"] == pytest.approx(0.6)
    assert abs(nav._door_scan["spec"]["yaw"]) == pytest.approx(math.pi, abs=1e-3)
    f.look_ok = False
    assert nav._door_look_start(f, {}) == "look_limit"
    nav.loc.set_pose(Pose2D(1.6, 3.4, math.pi / 2), 0.25, 0.03)
    assert nav._door_look_start(f, {}) == "position"
    nav.loc.set_pose(Pose2D(1.6, 2.9, math.pi / 2), 0.02, 0.03)
    f.look_ok = None
    assert nav._door_look_start(f, {}) == "range"


# ------------------------------------------------------------------ 命令列


@pytest.mark.parametrize("extra", [["--find-tags"], ["--front-camera", "--door-look"]])
def test_cli_needs_the_camera_and_the_errand(homed, tmp_path, capsys, extra):
    from duck_nav import tapgo as T
    p, _, _ = homed
    assert T.main(["run", "--map", str(p), "--state-dir", str(tmp_path), "--place", "hallway", *extra], request=lambda r: None, boot=None) == 2
    assert "error" in json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("camera", [False, True])
def test_cli_with_the_reply_port_taken(homed, tmp_path, capsys, monkeypatch, camera):
    """收觀測的埠被佔用：不出發。沒給 --front-camera 時照原本的原因擋下，不會因為沒有鏡頭可關而出錯。"""
    import io

    from duck_nav import front as F
    from duck_nav import tapgo as T
    busy = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    busy.bind(("127.0.0.1", 0))
    monkeypatch.setattr(L.open_link, "__kwdefaults__", {**L.open_link.__kwdefaults__, "obs_port": busy.getsockname()[1]})
    monkeypatch.setattr(F, "PORT", 0)
    p, _, _ = homed
    argv = ["run", "--map", str(p), "--state-dir", str(tmp_path), "--place", "hallway", "--errand", "--door-look",
            "--origin", "voice", "--mission-id", "m-1"] + ["--front-camera"] * camera
    sent = []
    try:
        code = T.main(argv, request=lambda r: sent.append(r), boot=None, stdin=io.StringIO(""))
    finally:
        busy.close()
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert code == 1 and out["code"] == ("look_link_unavailable" if camera else "errand_needs_front_camera")
    assert out["errand"]["code"] == "not_started" and not any(r["cmd"] == "drive-cmd" for r in sent)
