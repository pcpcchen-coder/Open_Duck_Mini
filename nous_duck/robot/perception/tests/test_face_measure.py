"""量測工具（face_measure）：合成畫面（mock）與假時鐘。這裡的次數不代表真人偵測率。"""

from __future__ import annotations

import json

import pytest

from duck_perception import face_measure as fm
from duck_perception.face_detect import FaceDetection
from duck_perception.synthetic import SyntheticStereoSource
from duck_perception.uvc import CameraBlocked

from test_camera_service import LEFT, Rig
from test_front_service import Clock

COOL = {"temp_c": 60.0, "throttled": "0x0"}


def _watch(rig, seconds, board=lambda: dict(COOL), script=None, **kw):
    lines: list[str] = []
    tally = fm.Tally(rig.clock, lines.append)
    rig.svc.send_face = tally.on_state
    make = rig.svc.make_detector
    rig.svc.make_detector = lambda: tally.wrap(make())

    def sleep(_):
        rig.clock.t += 0.05
        if script:
            script(rig.clock.t - tally.t0)

    out = fm.watch(rig.svc, tally, seconds, board=board, clock=rig.clock, sleep=sleep, cpu_clock=lambda: 0.0, **kw)
    return out, [json.loads(x) for x in lines]


def test_watch_counts_nothing_when_no_face():
    out, rows = _watch(Rig(calib=None), 60)
    assert out["ok"] and out["seen_events"] == 0 and out["frames_with_face"] == 0 and 200 <= out["detections"] <= 310
    assert sum("temp_c" in r for r in rows) in (5, 6)


def test_watch_counts_walk_ins_with_side_and_delay():
    r = Rig(calib=None)

    def script(t):
        r.people[:] = [LEFT] if 20 <= t < 25 or 45 <= t < 50 else []

    out, rows = _watch(r, 70, script=script)
    seen = [x for x in rows if x.get("seen") is True]
    assert out["seen_events"] == 2 and [x["bearing"] for x in seen] == ["left", "left"]
    assert all(0 < x["after_first_hit_s"] < 1.0 for x in seen)


@pytest.mark.parametrize("bad", [{"temp_c": 80.0, "throttled": "0x0"}, {"temp_c": 60.0, "throttled": "0x50000"}])
def test_watch_stops_and_closes_on_heat_or_throttle(bad):
    r = Rig(calib=None)
    out, _ = _watch(r, 60, board=lambda: dict(bad if r.clock.t > r.start + 10 else COOL))
    assert not out["ok"] and out["stopped"] and out["seconds"] < 13 and r.face_sources[-1].closed
    r = Rig(calib=None)
    out, _ = _watch(r, 60, board=lambda: dict(bad))
    assert "沒開鏡頭" in out["stopped"] and r.face_sources == []


def test_watch_stops_when_told():
    r = Rig(calib=None)
    out, _ = _watch(r, 60, should_stop=lambda: r.clock.t > r.start + 5)
    assert out["stopped"] == "被叫停" and r.face_sources[-1].closed


def test_unreadable_board_does_not_stop():
    assert fm.board_problem({"temp_c": None, "throttled": None}) is None


class _Every:
    """假的偵測器：每 `n` 張看到一次。"""

    def __init__(self, n):
        self.n, self.images = n, []

    def detect(self, image):
        self.images.append(image)
        return [FaceDetection(100.0, 100.0, 40.0, 50.0, 0.9)] if len(self.images) % self.n == 0 else []


class _Source(SyntheticStereoSource):
    def __init__(self, clock, fail_at=None):
        super().__init__(people=[], stereo=False)
        self.h, self.fail_at, self.ring_confirmed, self.grabs, self.shut = clock, fail_at, False, 0, False

    def grab(self):
        self.h.t += 0.05
        self.grabs += 1
        self.ring_confirmed = self.grabs > 20
        return True

    def read(self):
        if self.fail_at is not None and self.h.t > self.fail_at:
            raise CameraBlocked("眼睛停了（假）")
        return super().read()

    def close(self):
        self.shut = True


def test_compare_gives_both_widths_the_same_frame():
    clock = Clock()
    src, a, b = _Source(clock), _Every(2), _Every(4)
    out = fm.compare(src, {320: a, 640: b}, 10, clock=clock)
    assert out["ok"] and src.shut and out["frames"] == len(a.images) > 100
    assert all(x is y for x, y in zip(a.images, b.images))
    assert set(out["hit_by"]) == {"none", "320", "320+640"} and sum(out["hit_by"].values()) == out["frames"]
    assert out["320"]["rate"] == pytest.approx(0.5, abs=0.01) and out["640"]["rate"] == pytest.approx(0.25, abs=0.01)


def test_compare_reports_blocked_camera():
    clock = Clock()
    src = _Source(clock, fail_at=clock.t + 5)
    out = fm.compare(src, {320: _Every(1)}, 60, clock=clock)
    assert not out["ok"] and "眼睛停了" in out["error"] and src.shut
