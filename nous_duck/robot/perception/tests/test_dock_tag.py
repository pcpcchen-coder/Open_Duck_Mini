"""充電座上椅背的標籤：座前對位的姿勢、失焦時的補救、靜態確認的數字（全部是合成畫面 mock）。"""

from __future__ import annotations

import json
import re
import signal
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from duck_perception import dock_tag_check as dc
from duck_perception.camera import Frame
from duck_perception.synthetic_tag import TagScene
from duck_perception.tag_detect import camera_at_head
from duck_perception.tag_look import POSE_PITCH_DEG, parse_request

from test_camera_service import BANNED, _strings
from test_front_service import REF
from test_tag_look import TagRig, request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from dock_tag_study import CALIB, DET, HEAD, SIZE_M, picture, tags_at  # noqa: E402

SIZES = {100: SIZE_M, 101: SIZE_M}
ASK = [{"id": i, "size_m": s} for i, s in SIZES.items()]


def rig(pitch, neck=0.0):
    r = TagRig()
    r.fixed_head, r.neck, r.pitch = True, neck, pitch
    r.scene = TagScene(tags_at("近", np.random.default_rng(1)))
    return r


def look(r, seconds=3.0, **extra):
    r.requested, r.asking = False, {**request(tags=ASK), **extra}
    r.go(seconds)
    return r.obs[-1]


def test_dock_pose_finds_both_tags():
    m = look(rig(-10.0), pose="dock_look")
    assert m["valid"] and [t["id"] for t in m["tags"]] == [100, 101] and m["head"]["pitch_deg"] == -10.0


def test_low_head_is_still_refused_when_the_request_does_not_say_dock():
    """一般找標籤的 15° 門檻沒有變：頭低著不能說「看了、沒有標籤」。"""
    assert look(rig(-10.0))["reason"] == "head_pose"
    assert look(rig(-10.0), pose="look_up")["reason"] == "head_pose"


@pytest.mark.parametrize("neck, pitch", [(0.0, REF), (5.0, 17.0), (0.0, -20.0), (0.0, 0.0)])
def test_dock_look_with_the_head_somewhere_else_is_refused(neck, pitch):
    """還在看路姿勢、抬頭看的姿勢，或差太多，一樣不看。"""
    m = look(rig(pitch, neck), pose="dock_look")
    assert m["reason"] == "head_pose" and not m["valid"]


def test_pose_names():
    assert parse_request(request()).pose == "look_up" and parse_request({**request(), "pose": "dock_look"}).pose == "dock_look"
    for bad in ("", "talk", None, 1, ["dock_look"]):
        assert parse_request({**request(), "pose": bad}) is None
    door = {**request(), "type": "door_look", "door": {"x": 0.6, "y": 0.0, "yaw": 3.14, "width_m": 0.8}}
    assert parse_request(door) is not None and parse_request({**door, "pose": "dock_look"}) is None
    assert POSE_PITCH_DEG["look_up"][0] == 15.0


# ---- 失焦 ----


def seen(station, sharpen, n=5, **kw):
    rng = np.random.default_rng(3)
    return sum(len(DET.detect(picture(tags_at(station, rng), rng, **kw), HEAD, SIZES, sharpen=sharpen)) == 2 for _ in range(n))


def test_out_of_focus_small_tags_need_the_sharpened_pass():
    assert seen("遠", False, blur_px=2.0) == 0 and seen("遠", True, blur_px=2.0) == 5


def test_sharpening_does_not_invent_or_double_tags():
    rng = np.random.default_rng(0)
    for _ in range(20):
        assert DET.detect(rng.integers(0, 255, (360, 640), dtype=np.uint8), HEAD, {i: 0.075 for i in range(587)}, sharpen=True) == []
    others = [replace(t, id=t.id + 50) for t in tags_at("遠", rng)]
    assert DET.detect(picture(others, rng, blur_px=2.0), HEAD, SIZES, sharpen=True) == []
    twice = [replace(t, id=100) for t in tags_at("近", rng)]
    assert DET.detect(picture(twice, rng, blur_px=2.0), HEAD, SIZES, sharpen=True) == []


def test_only_the_dock_look_pays_for_sharpening(monkeypatch):
    asked = []
    r = rig(-10.0)
    monkeypatch.setattr(r.finder.detector, "detect", lambda g, h, s, sharpen=False: asked.append(sharpen) or [])
    look(r, pose="dock_look")
    assert asked and all(asked)
    asked.clear()
    r = rig(17.0, 5.0)
    look(r)
    assert asked and not any(asked)


# ---- 靜態確認 ----


@pytest.mark.parametrize("station", ["遠", "近"])
@pytest.mark.parametrize("blur", [1.2, 1.8])
def test_static_check_numbers(station, blur):
    rng = np.random.default_rng(5)
    tags = tags_at(station, rng)
    m = dc.measure([(picture(tags, rng, blur_px=blur), HEAD) for _ in range(5)], DET, SIZES)
    origin = camera_at_head(CALIB, HEAD)[1]
    assert m["frames"] == 5 and m["spacing_m"] == pytest.approx(0.10, abs=0.01)
    for t in tags:
        got = m["tags"][t.id]
        assert got["seen"] == 5 and got["blur_px"] == pytest.approx(blur, abs=0.4)
        assert got["range_m"] == pytest.approx(float(np.linalg.norm(np.array([t.x, t.y, t.z]) - origin)), abs=0.04)
    json.dumps(m)


def test_static_check_reports_missing_tags_as_missing():
    rng = np.random.default_rng(5)
    m = dc.measure([(picture(tags_at("近", rng)[:1], rng), HEAD)], DET, SIZES)
    assert m["tags"][100]["seen"] == 1 and m["tags"][101]["seen"] == 0 and m["tags"][101]["range_m"] is None and "spacing_m" not in m


class Source:
    def __init__(self, clock, ring_after=0):
        self.clock, self.n, self.ring_after = clock, 0, ring_after

    @property
    def ring_confirmed(self):
        return self.n > self.ring_after

    def grab(self):
        return True

    def read(self):
        self.clock[0] += 0.1
        self.n += 1
        return Frame(seq=self.n, t_capture=self.clock[0], left=np.zeros((2, 2), np.uint8), right=None, mock=True)


def status(clock, roll=0.0):
    return {"ok": True, "head": {"actual_deg": {"neck_pitch": 0.0, "head_pitch": -10.0, "head_yaw": 0.0, "head_roll": roll}, "actual_t": clock[0]}}


def test_static_check_waits_for_the_ring_and_a_still_head():
    clock = [0.0]
    frames, why = dc.collect(Source(clock, ring_after=20), lambda: status(clock), n=5, clock=lambda: clock[0])
    assert why is None and len(frames) == 5 and clock[0] > 2.0 and frames[0][1].pitch == -10.0
    clock = [0.0]
    assert dc.collect(Source(clock, ring_after=10**9), lambda: status(clock), clock=lambda: clock[0]) == ([], "ring_not_shown")
    clock = [0.0]
    assert dc.collect(Source(clock), lambda: status(clock, roll=9.0), clock=lambda: clock[0]) == ([], "head_pose")


def test_static_check_never_writes_images():
    src = Path(dc.__file__).read_text(encoding="utf-8")
    assert not re.search(r"imwrite|imencode|imshow|VideoWriter|np\.save|tofile|open\(", src)
    assert [s for s in _strings(dc) if BANNED.search(s)] == []


def test_static_check_shows_the_head_leaving_midway():
    """頭中途離開時中位數看不出來，`pitch_spread_deg` 要看得出來。"""
    img = np.full((360, 640), 128, np.uint8)
    res = dc.measure([(img, replace(HEAD, head_pitch=p)) for p in (-10.0, -10.0, -16.0)], DET, SIZES)
    assert res["head"]["pitch_deg"] == -10.0 and res["head"]["pitch_spread_deg"] == 6.0


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_a_signal_closes_the_camera_even_when_started_in_the_background(sig):
    """從 shell 背景啟動時 INT 預設被忽略；A 線會記 PID 送信號停下，一定要停得掉而且關鏡頭（假鏡頭）。"""
    here = Path(__file__).resolve().parent
    p = subprocess.Popen([sys.executable, str(here / "_sig_child.py")], cwd=here.parent, env={"PYTHONPATH": str(here.parent)},
                         stdout=subprocess.PIPE, text=True, preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_IGN))
    try:
        assert p.stdout.readline() == "grab\n"
        p.send_signal(sig)
        out, _ = p.communicate(timeout=10)
    finally:
        p.kill()
        p.wait()
    assert p.returncode == 128 + sig and out.splitlines()[-1] == "closed"


def test_static_check_stops_itself_at_the_time_limit():
    """一直收不到能用的畫面：時間到自己停、關鏡頭、說原因（假鏡頭，上限改成 0.5 秒）。"""
    assert dc.MAX_S == 20.0 and dc.collect.__defaults__[1] == dc.MAX_S
    here = Path(__file__).resolve().parent
    p = subprocess.run([sys.executable, str(here / "_sig_child.py"), "0.5"], cwd=here.parent, env={"PYTHONPATH": str(here.parent)},
                       stdout=subprocess.PIPE, text=True, timeout=30)
    lines = p.stdout.splitlines()
    assert p.returncode == 1 and lines[-2] == "closed" and json.loads(lines[-1])["incomplete"] == "no_frame"


@pytest.mark.parametrize("station,side", [("遠", 32), ("近", 58)])
def test_before_calibration_only_seen_and_blur_are_reported(station, side):
    rng = np.random.default_rng(5)
    tags = tags_at(station, rng)
    m = dc.measure_uncalibrated([(picture(tags, rng, blur_px=1.8), HEAD) for _ in range(5)], SIZES)
    assert m["calibrated"] is False and m["head"]["pitch_deg"] == -10.0
    for t in tags:
        got = m["tags"][t.id]
        assert set(got) == {"seen", "seen_only_sharpened", "side_px", "blur_px"}  # 沒有距離與角度
        assert got["seen"] == 5 and got["blur_px"] == pytest.approx(1.8, abs=0.4) and got["side_px"] == pytest.approx(side, rel=0.15)
    gone = dc.measure_uncalibrated([(np.full((360, 640), 128, np.uint8), HEAD)], SIZES)
    assert all(v["seen"] == 0 and v["blur_px"] is None for v in gone["tags"].values())
