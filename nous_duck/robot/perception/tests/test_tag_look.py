"""停車抬頭找標籤的請求、期限與鏡頭開關（ADR-0037）：假 duckd、合成畫面（mock）、假 UDP。"""

from __future__ import annotations

import json
import math
import re
import socket
from pathlib import Path

import pytest

from duck_perception import tag_detect, tag_look
from duck_perception.camera import Frame
from duck_perception.camera_service import Privacy
from duck_perception.door_view import DoorViewer
from duck_perception.synthetic_tag import TagScene, WallTag, render
from duck_perception.tag_detect import HeadAngles, TagDetector
from duck_perception.tag_look import (
    MAX_MISSION_S,
    MAX_REQ_S,
    MAX_STOP_S,
    TagFinder,
    TagLookRequests,
    check_message,
    heartbeat_mission,
    parse_request,
    udp_receiver,
)
from duck_perception.uvc import CameraBlocked, CameraLost

from test_camera_service import BANNED, Rig, _strings
from test_front_service import CALIB, REF

TAG = WallTag(3, 1.4, 0.05, z=0.9, yaw=math.pi)
DET = TagDetector(CALIB)
DOOR = DoorViewer(CALIB)


def request(active=True, req=1, mission="m-1", ttl=1.0, tags=None):
    m = {"type": "tag_look", "v": 1, "mission_id": mission, "req": req, "active": active}
    if active:
        m.update(ttl_s=ttl, tags=tags or [{"id": 3, "size_m": 0.15}])
    return m


def mission_status(mission="m-1", x=0.0):
    return {"ok": True, "voice_mission": {"heartbeat": {"id": mission, "by": "nav", "expires_in_s": 0.5}},
            "tracks": {"odometry": {"x_m": x, "y_m": 0.0}}}


class HeadSource:
    """看著牆上標籤的鏡頭（mock）；頭的角度跟著 rig 走。"""

    mock = True

    def __init__(self, rig):
        self.h, self.closed, self.ring_confirmed, self.error, self.n = rig, False, rig.ring, None, 0

    def grab(self):
        return True

    def read(self):
        assert not self.closed
        if self.error is not None:
            raise self.error
        self.n += 1
        img = render(CALIB, HeadAngles(self.h.neck, self.h.pitch, 0.0), self.h.scene)
        return Frame(seq=self.n, t_capture=self.h.clock(), left=img, right=img, mock=True)

    def close(self):
        self.closed = True


class TagRig(Rig):
    """導航的樣子：每 0.5 s 送看路或找標籤，頭以 15°/s 動。"""

    def __init__(self, tags=True, **kw):
        self.inbox: list[bytes] = []
        self.obs: list[dict] = []
        self.neck, self.pitch, self.roll = 0.0, REF, 0.0
        self.heartbeat = "m-1"
        self.xy = [0.0, 0.0]
        self.fixed_head = False
        self.scene = TagScene([TAG])
        self.asking: dict | None = None
        self._next_ask = 0.0
        finder = TagFinder(TagLookRequests(self._recv), DET, self.obs.append, mock_calib=True, door_viewer=DOOR) if tags else None
        super().__init__(face=False, tags=finder, **kw)
        self.finder = finder
        if finder is not None:
            finder.clock = self.clock
        self.make_front_source = lambda: HeadSource(self)

    def _recv(self):
        out, self.inbox = self.inbox, []
        return out

    def duckd(self):
        st = super().duckd()
        if st is None:
            return None
        st["head"]["actual_deg"].update(neck_pitch=self.neck, head_pitch=self.pitch, head_roll=self.roll)
        st["head"]["look"]["at_pose"] = self.requested and abs(self.pitch - REF) < 5
        st["voice_mission"] = {"heartbeat": None if self.heartbeat is None else
                               {"id": self.heartbeat, "origin": "console", "phase": "localizing", "by": "nav", "expires_in_s": 0.7}}
        st["tracks"] = {"odometry": None if self.xy is None else {"x_m": self.xy[0], "y_m": self.xy[1]}}
        return st

    def ask(self, m):
        self.inbox.append(json.dumps(m).encode())

    def go(self, seconds, dt=0.1):
        for _ in range(round(seconds / dt)):
            up = not self.requested
            for name, goal in () if self.fixed_head else (("neck", 5.0 if up else 0.0), ("pitch", 17.2 if up else REF)):
                v = getattr(self, name)
                setattr(self, name, v + max(-15 * dt, min(15 * dt, goal - v)))
            if self.asking is not None and self.clock() >= self._next_ask:
                self._next_ask = self.clock() + 0.5
                self.ask(self.asking)
            self.svc.step()
            self.clock.t += dt

    def drive(self, seconds=1.0):
        self.requested, self.asking = True, None
        self.go(seconds)

    def look_up(self, seconds, **kw):
        self.requested, self.asking = False, request(**kw)
        self._next_ask = 0.0
        self.go(seconds)

    def reasons(self):
        return {m["reason"] for m in self.obs}


# ---- 整個流程 ----


def test_whole_look_uses_the_same_open_camera_and_finds_the_tag():
    r = TagRig()
    r.drive()
    r.look_up(8.0)
    assert all(check_message(m) is None for m in r.obs)
    ok = [m for m in r.obs if m["reason"] == "ok"]
    first = ok[0]["t_capture"] - r.obs[0]["t_capture"]
    assert 3.7 < first < 4.5  # 抬頭約 3.7 s，停穩才開始看
    assert r.obs[0]["reason"] == "head_moving" and len(ok) >= 5 * 3
    for m in ok:
        t = m["tags"][0]
        assert t["id"] == 3 and math.hypot(t["x"] - TAG.x, t["y"] - TAG.y) < 0.04 and m["mock"] is True
        assert (m["mission_id"], m["req"]) == ("m-1", 1)
    assert {m["reason"] for m in r.front_sent[15:]} == {"head_pose"}  # 頭抬著，前方障礙不說看得清楚
    r.ask(request(active=False))
    r.drive(5.0)
    assert len(r.front_sources) == 1 and r.front_open and r.front_sources[0].closed is False  # 從頭到尾沒有關掉重開
    assert r.front_sent[-1]["reason"] != "head_pose"
    n = len(r.obs)
    r.go(1.0)
    assert len(r.obs) == n


def test_without_flag_camera_still_closes_after_five_seconds():
    r = TagRig(tags=False)
    r.drive()
    r.look_up(8.0)
    assert r.obs == [] and not r.front_open and len(r.front_sources) == 1


def test_request_alone_can_open_the_camera_during_a_mission():
    r = TagRig()
    r.look_up(6.0)
    assert len(r.front_sources) == 1 and "ok" in r.reasons()


# ---- 沒有任務、過期、太久 ----


@pytest.mark.parametrize("hb", [None, "other"])
def test_request_without_matching_mission_never_opens_camera(hb):
    r = TagRig()
    r.heartbeat = hb
    r.look_up(6.0)
    assert r.front_sources == [] and r.obs == []


def test_heartbeat_must_be_live_and_from_navigation():
    def st(**kw):
        return {"ok": True, "voice_mission": {"heartbeat": {"id": "m-1", "by": "nav", "expires_in_s": 0.5, **kw}}}

    assert heartbeat_mission(st()) == "m-1"
    assert heartbeat_mission(st(by="move")) is None and heartbeat_mission(st(expires_in_s=0.0)) is None
    assert heartbeat_mission(None) is None and heartbeat_mission({"ok": True}) is None and heartbeat_mission({"ok": False}) is None


def test_mission_end_closes_camera_at_once():
    r = TagRig()
    r.look_up(6.0)
    r.heartbeat = None
    r.go(0.2)
    assert not r.front_open


def test_navigation_crash_closes_camera_in_about_a_second():
    r = TagRig()
    r.look_up(6.0)
    r.asking = None
    r.go(0.4)
    assert r.front_open
    r.go(1.0)
    assert not r.front_open


def held(r, seconds, extra=lambda i: None, dt=0.1):
    """鏡頭（因為找標籤）開著幾秒。`extra(i)` 每個週期可以多送封包。"""
    total = 0.0
    for i in range(round(seconds / dt)):
        extra(i)
        r.go(dt, dt)
        total += dt * r.front_open
    return total


def test_one_request_number_is_limited():
    r = TagRig()
    r.look_up(MAX_REQ_S + 0.5)
    assert not r.front_open
    r.go(3.0)
    assert not r.front_open and len(r.front_sources) == 1  # 同一個 req 一直送也不會再開
    r.look_up(1.0, req=2)
    assert r.front_open


def test_other_mission_ids_do_not_reset_the_limit():
    """審查實測：中間插一包別的 mission_id，60 秒裡曾經開了 58.5 秒。"""
    r = TagRig()
    r.look_up(0.1)

    def noise(i):
        if i % 10 == 0:
            r.ask(request(mission=f"x-{i}", req=i))
            r.ask(request())

    assert held(r, 60, noise) <= MAX_REQ_S + 0.2
    assert r.finder.requests.ignored > 0


def test_counting_up_requests_cannot_pass_the_limit_of_one_stop():
    r = TagRig()
    r.look_up(0.1)
    assert held(r, 120, lambda i: r.ask(request(req=2 + i // 20))) == pytest.approx(MAX_STOP_S, abs=0.5)


def test_turning_in_place_is_the_same_stop_but_driving_away_is_a_new_one():
    r = TagRig()
    r.look_up(0.1)
    held(r, 60, lambda i: r.ask(request(req=2 + i // 20)))
    r.xy = [0.05, 0.05]  # 原地轉時的小位移
    r.look_up(1.0, req=100)
    assert not r.front_open
    r.xy = [0.5, 0.0]
    r.look_up(1.0, req=101)
    assert r.front_open


def test_missing_odometry_does_not_count_as_driving_away():
    r = TagRig()
    r.look_up(0.1)
    held(r, 60, lambda i: r.ask(request(req=2 + i // 20)))
    r.xy = None
    r.look_up(1.0, req=100)
    r.xy = [0.0, 0.0]
    r.go(1.0)
    assert not r.front_open


def test_one_mission_is_limited_even_when_it_keeps_driving():
    q, t, used = TagLookRequests(lambda: box), 0.0, 0.0
    for i in range(8000):
        box = [json.dumps(request(req=i // 50)).encode()]
        st = mission_status(x=0.3 * (i // 100))
        used += 0.1 * (q.update(st, t) is not None)
        t += 0.1
    assert used == pytest.approx(MAX_MISSION_S, abs=0.5)
    # 換成別的任務再換回來，用掉的時間還在
    box = [json.dumps(request(mission="m-2")).encode()]
    assert q.update(mission_status("m-2", x=0.0), t) is not None
    box = [json.dumps(request(req=9999)).encode()]
    assert q.update(mission_status(x=0.0), t + 0.1) is None


def test_camera_follows_the_road_rule_after_the_limit():
    r = TagRig()
    r.look_up(MAX_REQ_S + 1.0)
    assert not r.front_open
    r.drive(1.0)
    assert r.front_open  # 看路照舊會開


def test_one_missed_duckd_reply_does_not_reopen_camera():
    r = TagRig()
    r.look_up(6.0)
    r.duckd_up = False
    r.go(0.3)
    r.duckd_up = True
    r.go(1.0)
    assert len(r.front_sources) == 1 and r.front_open
    r.duckd_up = False
    r.go(2.0)
    assert not r.front_open


# ---- 沿用的檢查 ----


def test_privacy_wins():
    r = TagRig()
    r.look_up(5.0)
    r.privacy = Privacy(False, "normal")
    r.go(1.5)
    assert not r.front_open and r.obs[-1]["reason"] == "privacy" and r.obs[-1]["tags"] == []


def test_borrowed_camera_reports_camera_off():
    r = TagRig()
    r.borrowed = True
    r.look_up(1.0)
    assert r.front_sources == [] and r.reasons() == {"camera_off"}


@pytest.mark.parametrize("kind", ["eyes_down", "ring_not_shown"])
def test_eyes_or_ring_missing(kind):
    r = TagRig()
    r.front_error = CameraBlocked("假的", kind)
    r.look_up(1.0)
    assert r.front_sources == [] and r.reasons() == {kind}


def test_nothing_is_looked_at_before_the_ring_is_shown():
    r = TagRig()
    r.ring = False
    r.look_up(6.0)
    assert r.front_open and r.reasons() == {"ring_not_shown"}
    r.front_sources[0].ring_confirmed = True
    r.go(0.5)
    assert r.obs[-1]["reason"] == "ok"


def test_camera_lost_while_looking():
    r = TagRig()
    r.look_up(5.0)
    r.front_sources[0].error = CameraLost("USB 掉了（假）")
    r.go(0.3)
    assert r.obs[-1]["reason"] == "camera_off"


def test_no_calibration_never_opens_camera():
    r = TagRig(calib=None)
    r.look_up(2.0)
    assert r.front_sources == [] and r.reasons() == {"no_calibration"}


# ---- 頭 ----


def test_head_roll_or_missing_readback_is_head_pose():
    r = TagRig()
    r.look_up(5.0)
    r.roll = 4.0
    r.go(0.3)
    assert r.obs[-1]["reason"] == "head_pose"


@pytest.mark.parametrize("why", ["never_rises", "stuck_half_way"])
def test_head_not_raised_is_never_a_valid_empty_look(why):
    """頭低著或卡在半路、停穩了：不能說「看了、沒有標籤」。"""
    r = TagRig()
    r.fixed_head, r.pitch = True, REF if why == "never_rises" else 5.0
    r.look_up(4.0)
    assert r.obs and not any(m["valid"] for m in r.obs) and r.obs[-1]["reason"] == "head_pose"


def test_empty_wall_is_valid_and_empty():
    r = TagRig()
    r.scene = TagScene([])
    r.look_up(6.0)
    assert r.obs[-1]["valid"] is True and r.obs[-1]["tags"] == [] and check_message(r.obs[-1]) is None


def test_dark_room():
    r = TagRig()
    r.scene = TagScene([TAG], brightness=0.05)
    r.look_up(6.0)
    assert r.obs[-1]["reason"] == "too_dark"


def test_detector_error_sends_nothing():
    r = TagRig()

    class Broken:
        def prepare(self, img):
            raise RuntimeError("壞了（假）")

    r.finder.detector = Broken()
    r.look_up(6.0)
    assert "ok" not in r.reasons() and r.finder.counters.detect_errors > 0


# ---- 格式 ----


HUGE = 10**400


@pytest.mark.parametrize("bad", [HUGE, -HUGE, math.nan, math.inf, -math.inf, -1, True, "1", None, [], {}])
def test_bad_numbers_never_stop_the_camera_service(bad):
    r = TagRig()
    r.drive(1.0)
    n = len(r.front_sent)
    r.ask({**request(), "ttl_s": bad})
    r.ask(request(tags=[{"id": 3, "size_m": bad}]))
    r.ask(request(tags=[{"id": bad, "size_m": 0.15}]))
    r.go(1.0)
    assert len(r.front_sent) > n + 5 and r.finder.requests.bad == 3 and r.obs == []


def test_huge_request_number_is_harmless():
    r = TagRig()
    r.drive(0.5)
    r.look_up(6.0, req=HUGE)
    assert "ok" in r.reasons()


@pytest.mark.parametrize("change", [
    {"type": "x"}, {"v": 2}, {"mission_id": ""}, {"mission_id": 3}, {"req": -1}, {"req": True}, {"active": 1}, {"ttl_s": 0}, {"ttl_s": "1"},
    {"tags": []}, {"tags": [{"id": 587, "size_m": 0.15}]}, {"tags": [{"id": 3, "size_m": 0.0}]}, {"tags": [{"id": 3}]},
    {"tags": [{"id": 3, "size_m": 0.15}] * 2}, {"tags": [{"id": i, "size_m": 0.15} for i in range(65)]},
])
def test_bad_requests_are_refused(change):
    assert parse_request(request()) is not None
    assert parse_request({**request(), **change}) is None


def test_ttl_is_capped_and_garbage_is_counted():
    assert parse_request(request(ttl=60)).ttl_s == 1.0
    q = TagLookRequests(lambda: [b"\xff", b"[]", b"{", json.dumps(request()).encode()])
    assert q.update(None, 0.0) is None and q.bad == 3 and q.ignored == 1


def test_late_stop_or_older_number_does_not_cancel_the_new_look():
    box = [json.dumps(m).encode() for m in (request(req=2), request(active=False, req=1), request(req=1))]
    q = TagLookRequests(lambda: box)
    assert q.update(mission_status(), 0.0).req == 2


def test_udp_is_loopback_only():
    with pytest.raises(ValueError):
        udp_receiver("0.0.0.0")
    recv = udp_receiver(port=0)
    try:
        assert recv() == []
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.sendto(b"hi", ("127.0.0.1", recv.port))
        for _ in range(100):
            got = recv()
            if got:
                break
        assert got == [b"hi"]
    finally:
        recv.close()


def test_samples_file_matches_what_the_service_sends():
    import sys

    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "tools"))
    from tag_observation_samples import OUT, build

    saved = json.loads(OUT.read_text(encoding="utf-8"))
    assert all(check_message(s["message"]) is None and s["message"]["mock"] is True for s in saved["samples"])
    fresh = build()
    assert [(s["name"], s["message"]["reason"], [t["id"] for t in s["message"]["tags"]]) for s in fresh] == \
           [(s["name"], s["message"]["reason"], [t["id"] for t in s["message"]["tags"]]) for s in saved["samples"]]
    assert parse_request(saved["request"]) is not None


# ---- 隱私 ----


@pytest.mark.parametrize("module", [tag_look, tag_detect])
def test_never_writes_images_or_claims_anyone_is_there(module):
    src = Path(module.__file__).read_text(encoding="utf-8")
    assert not re.search(r"imwrite|imencode|VideoWriter|np\.save|tofile|open\(", src)
    assert [s for s in _strings(module) if BANNED.search(s)] == []
