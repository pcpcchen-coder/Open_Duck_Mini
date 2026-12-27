"""動畫：眨眼、注視、過場、動作型表情、音效觸發、不假裝。"""

import numpy as np

from duck_eyes import EXPRESSIONS, EyeAnimator, Inputs
from duck_eyes.animator import BLINK_S, blink_closure


def test_blink_curve():
    assert blink_closure(-0.01) == 0 and blink_closure(BLINK_S + 0.01) == 0
    assert blink_closure(0.07) == 1.0


def test_auto_blink_happens_within_interval():
    anim = EyeAnimator("neutral", seed=1)
    lo, hi = EXPRESSIONS["neutral"].blink
    closed = [t / 100 for t in range(0, int((hi + 1) * 100)) if anim.frame(t / 100).left.upper > 0.95]
    assert closed and closed[0] <= hi + BLINK_S


def test_no_blink_for_closed_eye_expressions():
    for eid in ("sleeping", "joy", "dizzy"):
        anim = EyeAnimator(eid, seed=2)
        assert all(anim.frame(t / 10).left.upper == EXPRESSIONS[eid].left.upper for t in range(0, 200))


def test_gaze_follows_real_target_only():
    anim = EyeAnimator("neutral", seed=3)
    fr = anim.frame(1.0, Inputs(gaze=(0.6, -0.3)))
    assert (fr.left.look_x, fr.left.look_y) == (0.6, -0.3)
    # 思考中不跟著看（眼睛往右上想事情）
    anim = EyeAnimator("thinking", seed=3)
    fr = anim.frame(1.0, Inputs(gaze=(-0.9, 0.9)))
    assert fr.left.look_x > 0.3 and fr.left.look_y < -0.3


def test_wander_is_small_without_target():
    anim = EyeAnimator("neutral", seed=4)
    for k in range(400):
        fr = anim.frame(k / 20)
        assert abs(fr.left.look_x) <= 0.18 + 1e-6 and abs(fr.left.look_y) <= 0.12 + 1e-6


def test_speaking_does_not_fake_lipsync():
    anim = EyeAnimator("speaking", seed=5)
    anim._next_blink = float("inf")
    vals = {(anim.frame(t / 10).left.brightness, anim.frame(t / 10).left.pupil_r) for t in range(5, 60)}
    assert vals == {(1.0, EXPRESSIONS["speaking"].left.pupil_r)}
    loud = anim.frame(7.0, Inputs(audio_level=1.0)).left
    assert loud.brightness > 1.0 and loud.pupil_r < EXPRESSIONS["speaking"].left.pupil_r


def test_low_battery_uses_real_level_when_given():
    anim = EyeAnimator("low_battery", seed=6)
    ov = [o for _, o in anim.frame(1.0, Inputs(battery=0.07)).overlays if o.kind == "battery"]
    assert ov and ov[0].level == 0.07


def test_wink_is_temporary():
    anim = EyeAnimator("happy", seed=7)
    anim.set_expression("wink", 1.0)
    assert anim.frame(1.2).right.shape == "arc_up"
    fr = anim.frame(1.0 + EXPRESSIONS["wink"].action_s + 0.05)
    assert fr.expression == "happy" and fr.right.shape == "iris"


def test_sound_fires_once_on_change():
    anim = EyeAnimator("neutral", seed=8)
    anim.frame(0.0)
    anim.set_expression("happy", 1.0)
    sounds = [anim.frame(1.0 + k / 30).sound for k in range(30)]
    assert sounds[0] == "quack_happy" and all(s is None for s in sounds[1:])


def test_shape_change_dips_brightness():
    anim = EyeAnimator("neutral", seed=9)
    anim._next_blink = float("inf")
    anim.set_expression("love", 2.0)
    mid = anim.frame(2.0 + 0.11)
    assert mid.left.brightness < 0.2
    assert anim.frame(2.5).left.shape == "heart"


# ------------------------------------------------------------ 自動眨眼開關（設定頁 eyes.auto_blink）
def _run(anim, t0, t1, dt=0.01):
    return [(t0 + k * dt, anim.frame(t0 + k * dt).left.upper) for k in range(int(round((t1 - t0) / dt)))]


def test_auto_blink_off_never_blinks():
    base = EXPRESSIONS["neutral"].left.upper
    anim = EyeAnimator("neutral", seed=1)
    anim.set_auto_blink(False, 0.0)
    assert not anim.auto_blink
    assert {u for _, u in _run(anim, 0.0, 60.0)} == {base}
    anim.set_expression("scared", 60.0)  # 換表情也不會重新開始眨
    assert {u for _, u in _run(anim, 60.5, 90.0)} == {EXPRESSIONS["scared"].left.upper}


def test_auto_blink_off_keeps_wink():
    anim = EyeAnimator("happy", seed=7)
    anim.set_auto_blink(False, 0.0)
    anim.set_expression("wink", 1.0)
    assert anim.frame(1.2).right.shape == "arc_up"


def test_turning_on_reschedules_without_catching_up():
    lo, hi = EXPRESSIONS["neutral"].blink
    anim = EyeAnimator("neutral", seed=1)
    anim.set_auto_blink(False, 0.0)
    _run(anim, 0.0, 30.0)  # 關著時錯過好幾次
    anim.set_auto_blink(True, 30.0)
    closed = [t for t, u in _run(anim, 30.0, 30.0 + hi + 1) if u > 0.95]
    assert closed and 30.0 + lo <= closed[0] <= 30.0 + hi + BLINK_S


def test_setting_same_value_every_frame_does_not_reschedule():
    a, b = EyeAnimator("neutral", seed=3), EyeAnimator("neutral", seed=3)
    for k in range(3000):
        t = k / 100
        b.set_auto_blink(True, t)  # duckd 每一幀都會呼叫
        assert a.frame(t).left == b.frame(t).left


def test_turning_off_mid_blink_finishes_that_blink_only():
    base = EXPRESSIONS["neutral"].left.upper
    a, b = EyeAnimator("neutral", seed=1), EyeAnimator("neutral", seed=1)
    t = 0.0
    while a.frame(t).left.upper <= 0.3:  # 走到正在閉上的途中
        b.frame(t)
        t += 0.01
    b.frame(t)
    b.set_auto_blink(False, t)
    ta, tb = _run(a, t + 0.01, t + 0.3), _run(b, t + 0.01, t + 0.3)
    assert ta == tb and max(u for _, u in tb) > 0.95 and tb[-1][1] == base  # 和沒關時同一條曲線，最後張開
    assert {u for _, u in _run(b, t + 0.3, t + 30)} == {base}


def _blinks(fps, name="neutral", seconds=300, catch_up=True):
    """幀距固定地跑，回傳（每一幀的左眼, [(眨眼開始時間, 這一次閉合 ≥ 0.5 的幀數)]）。catch_up=False＝沒有補閉眼的原本畫法。"""
    anim, frames, shown = EyeAnimator(name, seed=1), [], {}
    if not catch_up:
        anim._blink_seen = True
    for k in range(seconds * fps):
        if not catch_up:
            anim._blink_seen = True
        before = anim._blink_t
        left = anim.frame(k / fps).left
        frames.append(left)
        start = anim._blink_t if anim._blink_t is not None else before
        if start is not None:
            shown[start] = shown.get(start, 0) + (left.upper >= 0.95 if fps <= 8 else left.upper >= 0.5)
    return frames, sorted(shown.items())


def test_every_frame_rate_shows_each_blink():
    """眨眼從某一幀當下開始，閉合 ≥ 0.5 只在第 0.03～0.12 秒：8 fps 以下下一幀來得太晚，改成補一幀閉眼。"""
    for fps in range(2, 21):
        _, blinks = _blinks(fps)
        blinks = blinks[:-1]  # 最後一次可能還沒眨完
        assert len(blinks) > 30 and all(n >= 1 for _, n in blinks), fps
        if fps <= 8:
            assert all(n == 1 for _, n in blinks), fps  # 只補一幀，下一幀就張開


def test_low_fps_catch_up_changes_nothing_else():
    """9 fps 以上逐幀和原本相同；8 fps 以下眨眼的時間表相同（不多眨），只有補的那一幀不同。"""
    for fps in range(2, 21):
        new, nb = _blinks(fps)
        old, ob = _blinks(fps, catch_up=False)
        assert [t for t, _ in nb] == [t for t, _ in ob] and len(new) == len(old), fps
        diff = sum(a != b for a, b in zip(new, old))
        assert diff == 0 if fps >= 9 else 0 <= len(nb) - diff <= 1, fps


def test_irregular_frames_still_show_the_blink():
    """幀距不固定（9 fps、每幀晚 0～40 ms）時也看得到，不是只看設定的幀率。"""
    rng = np.random.default_rng(0)
    anim, seen, cur = EyeAnimator("neutral", seed=1), {}, None
    for k in range(9 * 300):
        cur = anim._blink_t
        up = anim.frame(k / 9 + float(rng.uniform(0, 0.04))).left.upper
        start = anim._blink_t if anim._blink_t is not None else cur
        if start is not None:
            seen[start] = max(seen.get(start, 0.0), up)
    assert len(seen) > 30 and all(u >= 0.5 for u in list(seen.values())[:-1])


def test_no_late_blink_after_interruption():
    """眨眼剛開始就被眨單眼或閉眼的表情打斷：回來時不補一個遲到的閉眼。"""
    for name, back in (("wink", None), ("joy", "neutral")):
        anim, k = EyeAnimator("neutral", seed=1), 0
        while anim._blink_t is None:
            anim.frame(k / 5)
            k += 1
        anim.set_expression(name, k / 5)
        for _ in range(10):
            anim.frame(k / 5)
            k += 1
        if back:
            anim.set_expression(back, k / 5)
            anim.frame(k / 5)
            k += 2
        assert anim.frame(k / 5).left.upper < 0.5, name
