"""認不到充電座標籤時的原因診斷（合成畫面 mock、假鏡頭；沒有上 Pi）。"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from duck_perception import camera_service, eyes_gate, uvc
from duck_perception import dock_tag_why as why
from duck_perception.camera import Frame
from duck_perception.tag_detect import HeadAngles

from test_camera_service import BANNED, _strings
from test_dock_tag import CALIB, picture, status, tags_at


def eyes(blur, tags=True, n=3, **kw):
    """實際貼法：面對充電座 100 在左（合成研究的 `tags_at` 是反的，這裡換過來）。"""
    rng = np.random.default_rng(3)
    t = [replace(x, id=201 - x.id) for x in tags_at("遠", rng)] if tags else []
    return [picture(t, rng, blur_px=blur, **kw) for _ in range(n)]


def test_far_too_blurred_to_read_but_still_found_in_the_picture():
    r = why.explain(eyes(5.0))
    m = r["as_is"]["match"]
    assert r["as_is"]["ids"] == {} and r["as_is"]["mean_ids"] == []
    assert m["score"] > 0.9 > r["mirrored"]["match"]["score"] and m["contrast"] > 60
    assert m["side_px"] == pytest.approx(33, abs=3) and m["blur_px"] >= 3.0 and m["v"] == pytest.approx(0.42, abs=0.03)


def test_no_tag_in_the_picture_scores_low():
    r = why.explain(eyes(1.5, tags=False))
    for side in ("as_is", "mirrored"):
        assert r[side]["ids"] == {} and r[side]["match"]["score"] < 0.8 and r[side]["match"]["contrast"] < 40


def test_mirrored_picture_is_told_apart():
    r = why.explain([np.ascontiguousarray(g[:, ::-1]) for g in eyes(1.5)])
    assert r["as_is"]["ids"] == {} and r["mirrored"]["ids"] == {100: 3, 101: 3}
    assert r["mirrored"]["match"]["score"] > r["as_is"]["match"]["score"] + 0.1


def test_darkness_shows_in_the_light_numbers():
    assert why.explain(eyes(1.5, brightness=0.12))["light"]["mean"] < 25 < why.explain(eyes(1.5))["light"]["mean"]


@pytest.fixture
def camera(monkeypatch):
    """假鏡頭：記下開了哪些模式、關了幾次；畫面依模式給 640 或 1280 寬。"""
    clock, log = [0.0], SimpleNamespace(opened=[], closed=0, fail_on=None, permitted=True)
    small = np.dstack([eyes(1.5, n=1)[0]] * 3)

    class Fake:
        ring_confirmed = True

        def __init__(self, mode):
            if len(log.opened) == log.fail_on:
                raise uvc.CameraError("mock")
            log.opened.append(mode.eye_size)
            k = mode.eye_size[0] // 640
            self.img = small.repeat(k, 0).repeat(k, 1)

        def grab(self):
            return True

        def read(self):
            clock[0] += 0.1
            return Frame(seq=1, t_capture=clock[0], left=self.img, right=self.img, mock=True)

        def close(self):
            log.closed += 1

    monkeypatch.setattr(uvc, "UvcStereoSource", Fake)
    monkeypatch.setattr(eyes_gate, "request_duckd", lambda msg: status(clock))
    monkeypatch.setattr(camera_service, "read_privacy", lambda: SimpleNamespace(camera=log.permitted, mode="normal"))
    monkeypatch.setattr(why, "_stop_on_signals", lambda: None)
    monkeypatch.setattr(why.collect, "__defaults__", (30, 20.0, lambda: clock[0]))
    return log


def test_both_modes_are_measured_and_the_camera_is_closed_before_computing(camera, monkeypatch, capsys):
    real = why.explain
    monkeypatch.setattr(why, "explain", lambda e: real(e) if camera.closed == 2 else pytest.fail("鏡頭還開著就在算"))
    assert why.main() == 0 and camera.opened == [(640, 360), (1280, 720)] and camera.closed == 2
    res = json.loads(capsys.readouterr().out)
    for mode in why.MODES:
        assert res[mode]["frames"] == why.FRAMES and res[mode]["left"]["as_is"]["ids"] == {"100": 3, "101": 3}
        assert res[mode]["right"]["as_is"]["match"]["side_px"] == pytest.approx(33, abs=2)


def test_first_numbers_survive_when_the_second_mode_fails(camera, capsys):
    camera.fail_on = 1
    assert why.main() == 1 and camera.closed == 1
    res = json.loads(capsys.readouterr().out)
    assert res["camera_error"] and res[why.MODES[0]]["frames"] == why.FRAMES and why.MODES[1] not in res


@pytest.mark.parametrize("error, code", [(uvc.CameraLost("mock"), 1), (SystemExit(143), 143), (RuntimeError("mock"), None)])
def test_an_error_while_looking_still_closes_the_camera(camera, monkeypatch, error, code):
    def read(self):
        raise error

    monkeypatch.setattr(uvc.UvcStereoSource, "read", read)
    if isinstance(error, uvc.CameraError):
        assert why.main() == code
    else:
        with pytest.raises(type(error)):
            why.main()
    assert len(camera.opened) == camera.closed == 1


def test_privacy_setting_keeps_the_camera_closed(camera):
    camera.permitted = False
    assert why.main() == 1 and camera.opened == []


class Head:
    """會慢慢轉的假頭（20°/s）加假鏡頭：畫面照頭的角度畫，原生 1280 寬（mock）。`stuck`：指令沒作用。"""

    ring_confirmed = True

    def __init__(self, stuck=False, axis="pitch"):
        self.axis = axis
        self.t, self.pitch, self.goal, self.stuck, self.asked = 0.0, -10.0, -10.0, stuck, []
        self.rng = np.random.default_rng(3)
        self.tags = [replace(x, id=201 - x.id) for x in tags_at("遠", self.rng)]

    def move(self, a):
        self.asked.append(a)
        self.goal = self.goal if self.stuck else a

    def _tick(self):
        self.t += 0.05
        self.pitch += float(np.clip(self.goal - self.pitch, -1.0, 1.0))

    def status(self):
        pitch, yaw = (self.pitch, 0.0) if self.axis == "pitch" else (-10.0, self.pitch)  # 轉的是哪一軸
        return {"ok": True, "head": {"actual_deg": {"neck_pitch": 0.0, "head_pitch": pitch, "head_yaw": yaw, "head_roll": 0.0}, "actual_t": self.t}}

    def grab(self):
        self._tick()

    def read(self):
        img = picture(self.tags, self.rng, HeadAngles(0.0, self.pitch, 0.0), blur_px=1.2).repeat(2, 0).repeat(2, 1)
        return Frame(seq=1, t_capture=self.t, left=img, right=img, mock=True)


def test_scan_stops_at_each_angle_and_reports_only_numbers():
    h = Head()
    steps = why.scan(h, h.status, [-20, -10, 25], h.move, clock=lambda: h.t)
    res = why.scan_report(steps)
    assert [r["target_deg"] for r in res] == [-20, -10, 25] and all(r["frames"] == 2 and r["incomplete"] is None for r in res)
    assert all(abs(r["head"]["pitch_deg"] - r["target_deg"]) <= 1.5 for r in res)
    for r in res[:2]:  # 標籤在畫面裡；鏡頭抬高，標籤往畫面下方走
        assert set(r["small"]["left"]["as_is"]["side_px"]) == {100, 101} and r["small"]["left"]["mirrored"]["side_px"] == {}
        assert r["full"]["right"]["as_is"]["side_px"][100] == pytest.approx(66, abs=5) and r["match"]["as_is"]["score"] > 0.9
    assert res[0]["match"]["as_is"]["v"] < res[1]["match"]["as_is"]["v"]
    assert res[2]["small"]["left"]["as_is"]["side_px"] == {} and res[2]["match"]["as_is"]["score"] < 0.9
    json.dumps(res)


def test_scan_can_turn_the_head_sideways():
    h = Head(axis="head_yaw")
    steps = why.scan(h, h.status, [0, -8, 8], h.move, axis="head_yaw", clock=lambda: h.t)
    assert [s["incomplete"] for s in steps] == [None] * 3
    assert all(abs(a.head_yaw - s["target_deg"]) <= 1.5 and a.head_pitch == -10.0 for s in steps for _, a in s["frames"])


def test_scan_says_when_the_head_never_gets_there():
    h = Head(stuck=True)
    steps = why.scan(h, h.status, [-10, 5], h.move, clock=lambda: h.t)
    assert steps[0]["incomplete"] is None and steps[1]["frames"] == [] and steps[1]["incomplete"] == "not_reached"
    assert h.asked.count(5) >= 4  # 沒到之前一直重送
    assert "full" not in why.scan_report(steps)[1]


def test_scan_stops_at_the_total_time_limit():
    h = Head(stuck=True)
    steps = why.scan(h, h.status, list(range(5, 45)), h.move, max_s=20.0, clock=lambda: h.t)
    assert h.t < 22.0 and len(steps) < 6


@pytest.fixture(scope="module")
def turned():
    """頭左右轉 −8°、0°、+8° 的合成雙眼畫面（正確的左眼、右眼）。右眼＝標籤往左移一個基線再畫。"""
    rng = np.random.default_rng(3)
    tags = [replace(x, id=201 - x.id) for x in tags_at("遠", rng)]
    b = CALIB.rectified.baseline_m
    out = []
    for yaw in (-8, 0, 8):
        h, c = HeadAngles(0.0, -10.0, float(yaw)), np.radians(yaw)
        shifted = [replace(t, x=t.x - b * np.sin(c), y=t.y + b * np.cos(c)) for t in tags]
        out.append((h, picture(tags, rng, h, blur_px=1.2), picture(shifted, rng, h, blur_px=1.2)))
    return out


def seen_through(turned, raw_mirrored, raw_swapped, print_mirrored, mirror, swap):
    """照鏡頭真正的樣子排出原始併排畫面，再走 `UvcStereoSource` 真的切法。紙印反：畫面翻過來再把頭的轉向也反過來。"""
    cut = SimpleNamespace(mode=uvc.DEFAULT_MODE, mirror=mirror, rotate_180=False, swap_eyes=swap)
    steps = []
    for h, left, right in turned:
        if print_mirrored:
            left, right, h = right[:, ::-1], left[:, ::-1], replace(h, head_yaw=-h.head_yaw)
        raw = np.hstack([right, left] if raw_swapped else [left, right])
        raw = np.dstack([raw[:, ::-1] if raw_mirrored else raw] * 3)
        f = Frame(1, 0.0, *uvc.UvcStereoSource._split(cut, raw), mock=True)
        steps.append({"target_deg": h.head_yaw, "frames": [(why.both_eyes(f), h)] * 2, "incomplete": None})
    return why.facing_report(steps, mirror, swap, {100: 0.075, 101: 0.075})


@pytest.mark.parametrize("raw_mirrored", [False, True])
@pytest.mark.parametrize("raw_swapped", [False, True])
@pytest.mark.parametrize("print_mirrored", [False, True])
def test_turning_the_head_finds_the_right_setting(turned, raw_mirrored, raw_swapped, print_mirrored):
    r = seen_through(turned, raw_mirrored, raw_swapped, print_mirrored, mirror=True, swap=False)
    assert r["use"] == {"mirror": raw_mirrored, "swap_eyes": raw_swapped} and r["print_mirrored"] is print_mirrored
    assert all(v["seen"] == (0 if print_mirrored else 2) for v in r["static"]["tags"].values())
    again = seen_through(turned, raw_mirrored, raw_swapped, print_mirrored, **{"mirror": raw_mirrored, "swap": raw_swapped})
    assert again["use"] == r["use"] and again["px_per_deg"][0] > 7 and 18 < again["disparity_px"][0] <= again["disparity_px"][1] < 28


def test_setting_is_not_guessed_without_enough_turn(turned):
    r = seen_through(turned[1:2], True, False, False, mirror=True, swap=False)
    assert r["use"] is None and "static" not in r


def test_never_writes_images():
    src = Path(why.__file__).read_text(encoding="utf-8")
    assert not re.search(r"imwrite|imencode|imshow|VideoWriter|np\.save|tofile|open\(", src)
    assert [s for s in _strings(why) if BANNED.search(s)] == []
