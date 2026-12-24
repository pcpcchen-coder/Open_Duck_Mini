"""臉的狀態（ADR-0036 1b）：方位換算、防抖、訊息格式。純邏輯；角度與時間都是合成的，不代表真人偵測率。"""

from __future__ import annotations

import math

import pytest

from duck_perception.face_state import (
    BEARINGS,
    WHY,
    FaceStateConfig,
    FaceStateTracker,
    HeadPose,
    body_yaw,
    check_message,
    classify,
    face_state_message,
    head_pose_from_status,
    unknown,
)
from duck_perception.synthetic import body_dir, body_to_cam

CFG = FaceStateConfig()
R = math.radians


class Run:
    """每 0.2 秒一次偵測。`yaw` 是臉相對**身體**的方位（度）；None＝這張沒看到。"""

    def __init__(self, start=100.0):
        self.t = start
        self.tr = FaceStateTracker()
        self.tr.reset(start)

    def see(self, yaw, n=1, head_yaw=0.0, head=True, width=60.0):
        for _ in range(n):
            self.t = round(self.t + 0.2, 3)
            faces = [] if yaw is None else [(R(yaw - head_yaw), 0.0, width)]
            self.tr.update(self.t, faces, HeadPose(head_yaw, 0.0, self.t) if head else None, mock=True)
        return self.now()

    def now(self, later=0.0):
        s = self.tr.state(self.t + later)
        assert check_message(face_state_message(s, 1, "on")) is None
        return s.seen, s.bearing, s.why


# ---- 方位 ----


@pytest.mark.parametrize("head_yaw,cam,want", [(0, 20, 20), (30, 0, 30), (30, -30, 0), (-30, 0, -30), (-20, -20, -40)])
def test_body_yaw_adds_head_yaw_when_head_level(head_yaw, cam, want):
    assert math.degrees(body_yaw(R(cam), 0.0, HeadPose(head_yaw, 0.0, 0))) == pytest.approx(want)


@pytest.mark.parametrize("pitch", [-38.0, -10.0, 20.0])
@pytest.mark.parametrize("yaw,elev", [(25.0, 20.0), (-25.0, -10.0), (0.0, 15.0)])
def test_body_yaw_undoes_head_pitch(pitch, yaw, elev):
    """已知身體座標的方向 → 投到俯仰過的鏡頭 → 換回來要相同（合成器另外寫的投影）。"""
    pc = body_to_cam(body_dir(R(yaw), R(elev)), 0.0, R(pitch))
    cam_yaw = math.atan2(-pc[0], pc[2])
    cam_pitch = math.asin(-pc[1])
    assert math.degrees(body_yaw(cam_yaw, cam_pitch, HeadPose(0.0, pitch, 0))) == pytest.approx(yaw, abs=1e-6)


def test_left_is_ducks_own_left_with_hysteresis():
    assert [classify(R(d), None, CFG) for d in (16, 14, -14, -16)] == ["left", "center", "center", "right"]
    assert classify(R(18), "center", CFG) == "center" and classify(R(21), "center", CFG) == "left"
    assert classify(R(12), "left", CFG) == "left" and classify(R(9), "left", CFG) == "center"
    assert classify(R(-18), "center", CFG) == "center" and classify(R(-12), "right", CFG) == "right"
    assert classify(R(-30), "left", CFG) == "right"


def test_head_turned_left_center_of_image_is_left_of_body():
    assert Run().see(30, 3, head_yaw=30) == (True, "left", None)


def test_no_head_readback_gives_no_bearing():
    assert Run().see(30, 5, head=False) == (True, None, None)


@pytest.mark.parametrize("drop", ["neck_pitch", "head_pitch", "head_yaw", "actual_t", "actual_deg"])
def test_head_pose_never_fills_in_missing_angles(drop):
    st = {"ok": True, "head": {"actual_deg": {"neck_pitch": 1.0, "head_pitch": -5.0, "head_yaw": 7.0}, "actual_t": 9.0}}
    assert head_pose_from_status(st) == HeadPose(7.0, -4.0, 9.0)
    (st["head"] if drop.startswith("actual") else st["head"]["actual_deg"])[drop] = None
    assert head_pose_from_status(st) is None
    assert head_pose_from_status(None) is None and head_pose_from_status({"ok": False}) is None


# ---- 防抖 ----


def test_needs_three_hits_within_one_second():
    r = Run()
    assert r.see(0, 2) == (None, None, "starting")
    assert r.see(0, 1) == (True, "center", None)
    r = Run()
    for _ in range(6):  # 1.2 秒才看到一次
        r.see(0, 1)
        r.see(None, 5)
    assert r.now()[0] is None


def test_hits_far_apart_do_not_confirm():
    r = Run()
    for yaw in (-25, 0, 25, -25, 0):  # 每張位置都不同：多半是誤報
        r.see(yaw)
    assert r.now()[0] is None


def test_false_needs_ten_watched_seconds():
    r = Run()
    r.see(None, 1)
    assert r.see(None, 49)[0] is None  # 9.8 秒
    assert r.see(None, 1) == (False, None, None)


def test_seen_stays_until_ten_seconds_without_face():
    r = Run()
    r.see(20, 5)
    assert r.see(None, 40) == (True, "left", None)
    r.see(20, 1)  # 偶爾看到一次就重新算
    assert r.see(None, 49)[0] is True
    assert r.see(None, 1) == (False, None, None)


def test_gaps_do_not_count_as_watching():
    """每 1 秒才偵測一次：沒有連續在看，不能說「沒看到」。"""
    tr = FaceStateTracker()
    tr.reset(0.0)
    for i in range(1, 60):
        tr.update(float(i), [], None)
    assert tr.state(59.0).seen is None


def test_stale_becomes_unknown_and_must_reconfirm():
    r = Run()
    r.see(0, 5)
    assert r.now(later=2.9)[0] is True
    assert r.now(later=3.1) == (None, None, "stale")
    r.t += 3.1
    assert r.see(0, 1)[0] is None
    assert r.see(0, 2)[0] is True


def test_moving_head_pauses_judgement():
    r = Run()
    r.see(0, 5)
    yaw = 0.0
    for _ in range(10):  # 2 秒，每秒轉 10°
        yaw += 2.0
        assert r.see(None, 1, head_yaw=yaw)[0] is True
    assert r.now(later=1.5) == (None, None, "head_moving")  # 太久沒有可用的偵測


def test_moving_time_is_not_counted_as_not_seen():
    r = Run()
    yaw = 0.0
    for _ in range(12):
        r.see(None, 10, head_yaw=yaw)
        for _ in range(3):
            yaw += 2.0
            r.see(None, 1, head_yaw=yaw)
        if r.now()[0] is False:
            break
    # 每輪有在看的時間不到 2.0 秒，所以至少要 5 輪以上（約 13 秒）才會變 False
    assert r.now()[0] is False and r.t - 100.0 > 12.0


def test_biggest_confirmed_face_wins():
    tr = FaceStateTracker()
    tr.reset(0.0)
    for i in range(1, 5):
        t = i * 0.2
        tr.update(t, [(R(25), 0.0, 40.0), (R(-25), 0.0, 90.0)], HeadPose(0.0, 0.0, t))
    assert tr.state(0.8).bearing == "right"


def test_stale_head_reading_is_not_used():
    tr = FaceStateTracker()
    tr.reset(0.0)
    for i in range(1, 5):
        tr.update(i * 0.2, [(0.0, 0.0, 50.0)], HeadPose(30.0, 0.0, i * 0.2 - 0.5))
    s = tr.state(0.8)
    assert s.seen is True and s.bearing is None


# ---- 訊息 ----


def test_message_fields_and_unknown_reasons():
    m = face_state_message(unknown("mission"), 5, "on")
    assert m == {"v": 1, "kind": "face_state", "seen": None, "bearing": None, "distance": None, "age_ms": None,
                 "why": "mission", "camera": "on", "t_ms": 5, "mock": False}
    for why in WHY:
        assert check_message(face_state_message(unknown(why), 1, "off")) is None
    with pytest.raises(ValueError):
        unknown("nobody_home")
    assert BEARINGS == ("left", "center", "right")


@pytest.mark.parametrize("bad", [
    {"seen": 1}, {"seen": False, "why": "stale"}, {"seen": None, "why": None}, {"bearing": "left"}, {"distance": 1.0},
    {"age_ms": -1}, {"age_ms": True}, {"kind": "face"}, {"mock": None}, {"camera": None}, {"camera": "broken"},
    {"seen": False, "why": None, "age_ms": 5, "camera": "off"}, {"seen": False, "why": None, "age_ms": None},
])
def test_check_message_rejects(bad):
    assert check_message({**face_state_message(unknown("stale"), 1, "on"), **bad}) is not None


def test_check_message_ignores_extra_fields_but_needs_all_known_ones():
    m = face_state_message(unknown("stale"), 1, "on")
    assert check_message({**m, "added_later": 1}) is None
    for k in m:
        assert check_message({a: b for a, b in m.items() if a != k}) is not None, k
