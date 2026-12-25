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

from test_camera_service import BANNED, _strings
from test_dock_tag import picture, status, tags_at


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


def test_privacy_setting_keeps_the_camera_closed(camera):
    camera.permitted = False
    assert why.main() == 1 and camera.opened == []


def test_never_writes_images():
    src = Path(why.__file__).read_text(encoding="utf-8")
    assert not re.search(r"imwrite|imencode|imshow|VideoWriter|np\.save|tofile|open\(", src)
    assert [s for s in _strings(why) if BANNED.search(s)] == []
