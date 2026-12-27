"""自動眨眼開關（設定頁 eyes.auto_blink，2026-12-27 使用者要求）：duckd 這一端。

動畫本身（眨到一半關掉、重新打開）在 `robot/eyes/tests/test_animator.py`。
眼睛是真的渲染程式但沒接螢幕（虛擬面板），身體是 MockBody。只到單元測試層級，沒有在 Pi 上看過。
"""
import time

import pytest
from conftest import make_harness

from duckd.eyes_out import EyesOutput
from duckd.eyes_proc import EyesProcess


def blinks(eyes, seconds, dt=0.02):
    """用控制的時間畫 `seconds` 秒，回傳眼皮閉上（≥0.5）的幀數；不真的渲染像素。"""
    now = eyes._t()
    uppers = []
    real = eyes._de
    eyes._de = type("Fake", (), {"Inputs": real.Inputs, "render_frame": staticmethod(lambda f, *a, **k: (uppers.append(f.left.upper), (None, None))[1]),
                                 "ring_spec": staticmethod(real.ring_spec)})
    try:
        for k in range(int(seconds / dt)):
            eyes._t = lambda t=now + k * dt: t
            eyes.render_once()
    finally:
        eyes._de = real
    return sum(u >= 0.5 for u in uppers)


def test_default_blinks_and_switch_stops_it():
    e = EyesOutput(None)
    assert e.auto_blink is True and e.stats()["auto_blink"] is True
    assert blinks(e, 20) > 0
    e.set_auto_blink(False)
    blinks(e, 0.3)  # 正在眨的那一下眨完
    assert blinks(e, 30) == 0 and e.stats()["auto_blink"] is False
    e.set_auto_blink(True)
    assert blinks(e, 20) > 0


def test_settings_apply_live_and_report_applied():
    eyes = EyesOutput(None)
    core = make_harness(eyes=eyes).core
    assert core.settings_applied()["eyes.auto_blink"] is True
    assert core.apply_settings({"eyes.auto_blink": False})["eyes.auto_blink"] is False
    assert eyes.auto_blink is False
    assert core.apply_settings({"eyes.auto_blink": True})["eyes.auto_blink"] is True


@pytest.mark.parametrize("values", [{}, {"eyes.fps": 10}, {"eyes.auto_blink": None}, {"eyes.auto_blink": 0}, {"eyes.auto_blink": "off"}])
def test_missing_or_wrong_type_keeps_blinking(values):
    eyes = EyesOutput(None)
    make_harness(eyes=eyes).core.apply_settings(values)
    assert eyes.auto_blink is True


def test_no_eyes_does_not_report_applied():
    assert "eyes.auto_blink" not in make_harness().core.apply_settings({"eyes.auto_blink": False})


def test_snapshot_carries_switch_to_child():
    parent, child = EyesProcess(None), EyesOutput(None)
    assert parent.snapshot()["auto_blink"] is True
    parent.set_auto_blink(False)
    child.apply_snapshot(parent.snapshot())
    assert child.auto_blink is False
    old = parent.snapshot()
    del old["auto_blink"]
    fresh = EyesOutput(None)
    fresh.apply_snapshot(old)  # 快照沒有這一項：維持預設
    assert fresh.auto_blink is True


def test_real_child_process_reports_the_switch(tmp_path):
    p = EyesProcess(tmp_path / "eyes.png", fps=10)
    p.start()
    try:
        def wait(value):
            end = time.monotonic() + 20
            while time.monotonic() < end:
                if p.stats().get("auto_blink") is value:
                    return True
                time.sleep(0.05)
            return False
        assert wait(True)
        p.set_auto_blink(False)  # 不重啟子行程
        assert wait(False) and p.restarts == 0
    finally:
        p.stop()


def test_low_fps_blinks_do_not_add_frames():
    """真的跑渲染迴圈（5 fps、縮短眨眼間隔）：每次眨眼都有一幀畫到閉眼，幀數不超過 5 fps 該有的。"""
    counts = {}
    for on in (True, False):
        e = EyesOutput(None, fps=5)
        e._anim._blink_gap = lambda exp, a=e._anim: float(a.rng.uniform(0.3, 0.5))
        e._anim._next_blink = 0.3
        e.set_auto_blink(on)
        uppers, real = [], e._anim.frame
        e._anim.frame = lambda t, inp=None, real=real, uppers=uppers: (uppers.append(f := real(t, inp)), f)[1]
        t0 = time.monotonic()
        e.start()
        time.sleep(3.0)
        e.stop()
        limit = (time.monotonic() - t0) * 5 + 1
        closed = sum(f.left.upper >= 0.95 for f in uppers)
        counts[on] = (len(uppers), closed)
        assert 0 < len(uppers) <= limit
    assert counts[True][1] >= 2 and counts[False][1] == 0
