"""前方障礙送出服務（ADR-0029 PR 3）：假 duckd status、合成雙目畫面（mock）、假 UDP。沒有真的鏡頭。"""

from __future__ import annotations

import json

import pytest

from duck_perception.eyes_gate import RING_NOT_SHOWN
from duck_perception.camera import Frame
from duck_perception.front_calib import pose_at_head
from duck_perception.front_obstacles import check_message
from duck_perception.front_service import (
    FrontObstacleService,
    ServiceConfig,
    encode,
    head_from_status,
    udp_sender,
)
from duck_perception.synthetic_floor import FloorScene, SceneBox, nominal_mock_calib, render_pair
from duck_perception.uvc import CameraBlocked, CameraLost

CALIB = nominal_mock_calib()
REF = CALIB.camera_pose.head_pitch_ref_deg


class Clock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def status(requested=True, at_pose=True, blocked=None, owner="nav_look", head_pitch=REF, neck=0.0, yaw=0.0, roll=0.0, t=None, clock=None):
    return {
        "ok": True,
        "head": {
            "owner": owner,
            "actual_deg": {"neck_pitch": neck, "head_pitch": head_pitch, "head_yaw": yaw, "head_roll": roll},
            "actual_t": t if t is not None else (clock() if clock else 0.0),
            "look": {"requested": requested, "active": requested and blocked is None, "at_pose": at_pose, "blocked": blocked,
                     "target_deg": {"neck_pitch": 0.0, "head_pitch": REF}, "tol_deg": 5.0},
        },
    }


class FakeSource:
    """合成畫面的鏡頭（mock）。`scene` 和 `pitch_sum` 可以中途改。"""

    mock = True

    def __init__(self, clock, scene=None, pitch_sum=REF):
        self.clock, self.scene, self.pitch_sum = clock, scene or FloorScene(), pitch_sum
        self.closed = False
        self.reads = 0
        self.lose_after: int | None = None
        self.delay_s = 0.0

    def grab(self):
        return True

    def read(self):
        if self.closed:
            raise AssertionError("read after close")
        self.reads += 1
        if self.lose_after is not None and self.reads > self.lose_after:
            raise CameraLost("USB 掉了（假）")
        t = self.clock()
        left, right = render_pair(CALIB, self.scene, pose_at_head(CALIB, self.pitch_sum))
        self.clock.t += self.delay_s
        return Frame(seq=self.reads, t_capture=t, left=left, right=right, mock=True)

    def close(self):
        self.closed = True


class Harness:
    def __init__(self, calib=CALIB, calib_error=None, cfg=None):
        self.clock = Clock()
        self.status = lambda: status(clock=self.clock)
        self.sent: list[dict] = []
        self.sources: list[FakeSource] = []
        self.open_error: Exception | None = None
        self.scene = FloorScene()

        def open_source():
            if self.open_error is not None:
                raise self.open_error
            s = FakeSource(self.clock, self.scene)
            self.sources.append(s)
            return s

        self.svc = FrontObstacleService(calib, lambda: self.status(), open_source, self.sent.append, calib_error=calib_error,
                                        clock=self.clock, config=cfg)

    def step(self, dt=0.1):
        m = self.svc.step()
        self.clock.t += dt
        return m


# ---- 讀 duckd status ----


def test_head_from_status_sums_neck_and_head_pitch():
    h = head_from_status(status(head_pitch=-38.0, neck=1.5, t=5.0))
    assert h.reading.pitch_deg == pytest.approx(-36.5)
    assert h.requested and h.actual_t == 5.0 and h.reading.at_pose is True and h.reading.owner == "nav_look"


@pytest.mark.parametrize("s", [None, {"ok": False}, {"ok": True}, {"ok": True, "head": {"look": {"requested": True}, "actual_deg": None}}])
def test_head_from_status_unusable(s):
    h = head_from_status(s)
    assert h.reading is None and h.error


def test_blocked_head_is_never_at_pose():
    h = head_from_status(status(blocked="conversation", at_pose=True, owner="conversation"))
    assert h.reading.at_pose is False and h.reading.blocked == "conversation"


# ---- 鏡頭什麼時候開 ----


def test_no_request_never_opens_camera_and_sends_camera_off_slowly():
    hz = Harness()
    hz.status = lambda: status(requested=False, clock=hz.clock)
    for _ in range(30):  # 3 s
        hz.step()
    assert hz.sources == [] and not hz.svc.camera_open
    assert {m["reason"] for m in hz.sent} == {"camera_off"}
    assert 2 <= len(hz.sent) <= 4  # 約 1 Hz


def test_request_opens_camera_and_sends_valid_frames():
    hz = Harness()
    msgs = [hz.step() for _ in range(5)]
    assert len(hz.sources) == 1 and hz.svc.camera_open
    assert all(m is not None and m["valid"] and m["reason"] == "ok" for m in msgs)
    assert all(check_message(m) is None for m in msgs)
    assert [m["seq"] for m in msgs] == [1, 2, 3, 4, 5]
    assert all(m["mock"] is True for m in msgs)
    assert msgs[0]["head"]["owner"] == "nav_look" and msgs[0]["head"]["pitch_deg"] == round(REF, 1)


def test_camera_closes_after_grace_when_request_ends():
    hz = Harness(cfg=ServiceConfig(grace_s=2.0))
    for _ in range(3):
        hz.step()
    hz.status = lambda: status(requested=False, clock=hz.clock)
    for _ in range(15):  # 1.5 s：還在緩衝期內
        hz.step()
    assert hz.svc.camera_open
    for _ in range(10):
        hz.step()
    assert not hz.svc.camera_open and hz.sources[0].closed


def test_no_calibration_never_opens_camera():
    hz = Harness(calib=None, calib_error="file not found")
    for _ in range(10):
        hz.step()
    assert hz.sources == []
    assert hz.sent and all(m["reason"] == "no_calibration" and check_message(m) is None for m in hz.sent)


def test_eyes_not_showing_blocks_camera_and_retries():
    hz = Harness(cfg=ServiceConfig(retry_open_s=1.0))
    hz.open_error = CameraBlocked("眼睛沒在顯示（假）")
    for _ in range(5):
        hz.step()
    assert hz.sources == [] and hz.svc.counters.open_failures == 1  # 1 s 內只試一次
    assert {m["reason"] for m in hz.sent} == {"eyes_down"} and all(check_message(m) is None for m in hz.sent)
    hz.open_error = None
    for _ in range(10):
        hz.step()
    assert hz.svc.camera_open and hz.sent[-1]["reason"] == "ok"


def test_ring_not_shown_waits_long_before_retrying():
    """每試一次鏡頭會開著約 3 秒而沒有提示，所以不能每秒重試。"""
    hz = Harness()
    hz.open_error = CameraBlocked("環沒畫出來（假）", RING_NOT_SHOWN)
    for _ in range(290):  # 29 s
        hz.step()
    assert hz.svc.counters.open_failures == 1 and {m["reason"] for m in hz.sent} == {"ring_not_shown"}
    hz.open_error = None
    for _ in range(20):
        hz.step()
    assert hz.sent[-1]["reason"] == "ok"


def test_camera_lost_mid_stream_reports_camera_off_then_reopens():
    hz = Harness(cfg=ServiceConfig(retry_open_s=0.5))
    hz.step()
    hz.sources[0].lose_after = 1
    m = hz.step()
    assert m["reason"] == "camera_off" and not hz.svc.camera_open and hz.sources[0].closed
    for _ in range(8):
        hz.step()
    assert len(hz.sources) == 2 and hz.sent[-1]["reason"] == "ok"


# ---- 頭 ----


@pytest.mark.parametrize("blocked", ["conversation", "gesture", "local", "tracking", "parked", "relaxed", "rest", "estop"])
def test_head_borrowed_or_unavailable_is_head_pose(blocked):
    hz = Harness()
    hz.status = lambda: status(blocked=blocked, owner=blocked, clock=hz.clock)
    m = hz.step()
    assert m["valid"] is False and m["reason"] == "head_pose"
    assert m["head"]["blocked"] == blocked and m["head"]["at_pose"] is False
    assert check_message(m) is None


def test_head_not_at_pose_is_head_pose():
    hz = Harness()
    hz.status = lambda: status(at_pose=False, clock=hz.clock)
    assert hz.step()["reason"] == "head_pose"


def test_stale_head_readback_is_head_pose():
    hz = Harness()
    hz.status = lambda: status(t=hz.clock() - 0.5, clock=hz.clock)
    assert hz.step()["reason"] == "head_pose"


def test_duckd_unreachable_is_head_pose_while_camera_open():
    hz = Harness()
    hz.step()
    hz.status = lambda: None
    m = hz.step()
    assert hz.svc.camera_open  # 緩衝期內鏡頭還開著
    assert m["reason"] == "head_pose" and m["head"] is None


def test_yaw_off_is_head_pose():
    hz = Harness()
    hz.status = lambda: status(yaw=3.0, clock=hz.clock)
    assert hz.step()["reason"] == "head_pose"


@pytest.mark.parametrize("missing", ["head_yaw", "head_roll"])
def test_missing_yaw_or_roll_is_head_pose(missing):
    """讀回少了 yaw 或 roll：當成不在位（保守），不當成 0 放行。"""
    hz = Harness()

    def st():
        s = status(clock=hz.clock)
        del s["head"]["actual_deg"][missing]
        return s

    hz.status = st
    m = hz.step()
    assert m["reason"] == "head_pose"


def test_pitch_uses_readback_sum():
    """脖子和頭各比校正多低 2°（和 4°）：兩個都算進去就沒有誤報；只看 head_pitch 會差 2°，合成畫面上會誤報（紀錄 §2.3）。"""
    hz = Harness()
    hz.status = lambda: status(head_pitch=REF - 2.0, neck=-2.0, clock=hz.clock)
    hz.step()
    hz.sources[0].pitch_sum = REF - 4.0
    msgs = [hz.step() for _ in range(3)]
    assert all(m["reason"] == "ok" and m["points"] == [] for m in msgs)


# ---- 障礙與過慢 ----


def test_box_is_reported():
    hz = Harness()
    hz.scene = FloorScene(boxes=[SceneBox(0.6, 0.9, -0.15, 0.15, 0, 0.2)])
    m = hz.step()
    assert m["valid"] and m["points"] and abs(m["points"][0][0] - 0.6) < 0.02
    assert len(m["point_src"]) == len(m["points"]) and m["seen"] is not None


def test_slow_processing_is_overloaded():
    hz = Harness()
    hz.step()
    hz.sources[0].delay_s = 0.5  # 取完畫面到處理完超過 0.3 s
    assert hz.step()["reason"] == "overloaded"


# ---- 送出 ----


def test_udp_sender_only_loopback():
    with pytest.raises(ValueError):
        udp_sender("192.168.1.10", 8796)


def test_udp_sender_delivers_compact_json():
    import socket

    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(2.0)
    try:
        hz = Harness()
        msg = hz.step()
        udp_sender("127.0.0.1", rx.getsockname()[1])(msg)
        data = rx.recv(65536)
        assert data == encode(msg) and b", " not in data
        assert check_message(json.loads(data)) is None
    finally:
        rx.close()


def test_udp_sender_without_listener_does_not_raise():
    udp_sender("127.0.0.1", 9)({"v": 1})  # 沒人收（沒有導航任務）是正常的


# ---- 和 C 線接收端共用的樣本（tests/fixtures/front_obstacles_samples.json，tools/front_obstacle_samples.py 產生） ----


def test_shared_samples_are_valid_messages():
    from pathlib import Path

    doc = json.loads((Path(__file__).parent / "fixtures" / "front_obstacles_samples.json").read_text(encoding="utf-8"))
    by = {s["name"]: s["message"] for s in doc["samples"]}
    assert len(by) == len(doc["samples"])
    for name, m in by.items():
        assert check_message(m) is None, name
        assert m["mock"] is (name != "no_calibration")  # 沒有校正檔時連合成校正都沒有，照實是 false
        assert len(encode(m)) < 2560
    assert {by[n]["reason"] for n in ("head_borrowed", "head_parked")} == {"head_pose"}
    assert by["head_parked"]["head"]["blocked"] == "parked"
    assert by["camera_off"]["reason"] == "camera_off" and by["eyes_down"]["reason"] == "eyes_down" and by["ring_not_shown"]["reason"] == "ring_not_shown"
    assert by["no_calibration"]["reason"] == "no_calibration"
    assert by["overloaded"]["reason"] == "overloaded"
    assert by["clear_floor"]["points"] == [] and by["clear_floor"]["seen"]
    assert by["plain_box_0.7"]["point_src"][0] == "hole"
    t = by["truncated_corridor_first"]
    corridor = [p for p in t["points"] if abs(p[1]) <= 0.16]
    assert len(t["points"]) == 64 and corridor and abs(corridor[0][0] - 0.95) < 0.03
    assert t["coverage"]["x_max"] <= 0.96
