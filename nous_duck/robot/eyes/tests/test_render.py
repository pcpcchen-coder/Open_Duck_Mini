"""渲染：狀態環在最上層、青色保留、表情畫不出界。"""

import colorsys

import numpy as np
import pytest

from duck_eyes import EXPRESSIONS, DeviceState, EyeAnimator, Inputs, render_expression_layer, render_frame
from duck_eyes import params as P
from duck_eyes.render import SIZE, expression_mask, ring_mask
from duck_eyes.sdf import grid

TIMES = (0.05, 0.4, 0.9, 1.7, 2.6)


def _frames(eid):
    anim = EyeAnimator(eid, seed=5)
    if EXPRESSIONS[eid].action_s is not None:
        anim = EyeAnimator("neutral", seed=5)
        anim.set_expression(eid, 0.0)
    for t in TIMES:
        yield t, anim.frame(t, Inputs(audio_level=0.7, battery=0.1, gaze=(0.3, -0.2)))


def test_output_shape_and_outside_black():
    a, b = render_frame(EyeAnimator().frame(0.5), DeviceState(True), 0.5)
    for img in (a, b):
        assert img.shape == (SIZE, SIZE, 3) and img.dtype == np.uint8
    x, y = grid(SIZE)
    outside = np.hypot(x, y) > 121
    assert a[outside].max() == 0 and b[outside].max() == 0


@pytest.mark.parametrize("dev", [DeviceState(True), DeviceState(False, conversation_active=True), DeviceState(True, night=True)])
def test_ring_identical_for_every_expression(dev):
    """任何表情都改不到狀態環的像素。"""
    m = ring_mask()
    ref = None
    for eid in EXPRESSIONS:
        for t, fr in _frames(eid):
            left, right = render_frame(fr, dev, 0.4)  # 狀態環用同一個時間
            for img in (left, right):
                if ref is None:
                    ref = img[m].copy()
                assert np.array_equal(img[m], ref), eid


def test_expression_layer_stays_inside():
    inside = expression_mask()
    for eid in EXPRESSIONS:
        for t, fr in _frames(eid):
            for p, side in ((fr.left, -1.0), (fr.right, 1.0)):
                ov = [o for i, o in fr.overlays if i == (0 if side < 0 else 1)]
                layer = render_expression_layer(p, ov, side)
                assert layer[~inside].max() == 0, eid


def _reserved_pixels(layer):
    flat = layer.reshape(-1, 3)
    hsv = np.array([colorsys.rgb_to_hsv(*px) for px in flat[flat.max(axis=1) > 0.2]])
    if len(hsv) == 0:
        return 0
    vivid = hsv[(hsv[:, 1] > 0.35) & (hsv[:, 2] > 0.2)]
    lo, hi = P.RESERVED_HUE_DEG
    h = vivid[:, 0] * 360
    return int(((h >= lo) & (h <= hi)).sum())


def test_palette_avoids_reserved_cyan():
    lo, hi = P.RESERVED_HUE_DEG
    for name in dir(P):
        v = getattr(P, name)
        if isinstance(v, tuple) and len(v) == 3 and all(isinstance(c, float) for c in v):
            s = colorsys.rgb_to_hsv(*v)[1]
            if s > 0.2:
                assert not (lo <= P.hue_deg(v) <= hi), name


@pytest.mark.parametrize("eid", list(EXPRESSIONS))
def test_rendered_expression_never_uses_cyan(eid):
    for t, fr in _frames(eid):
        for p, idx, side in ((fr.left, 0, -1.0), (fr.right, 1, 1.0)):
            ov = [o for i, o in fr.overlays if i == idx]
            assert _reserved_pixels(render_expression_layer(p, ov, side)[::3, ::3]) == 0, (eid, t)


def test_deterministic():
    a = [render_frame(EyeAnimator("happy", seed=9).frame(t), DeviceState(True), t) for t in (0.2, 3.3)]
    b = [render_frame(EyeAnimator("happy", seed=9).frame(t), DeviceState(True), t) for t in (0.2, 3.3)]
    for (a0, a1), (b0, b1) in zip(a, b):
        assert np.array_equal(a0, b0) and np.array_equal(a1, b1)


@pytest.mark.parametrize("brightness", [1.0, 0.4, 0.1])
def test_brightness_dims_expression_but_camera_ring_stays_visible(brightness):
    """設定頁調暗：表情層跟著變暗，鏡頭開著的青色環不低於最低亮度（ADR-0006 §4.2.2）。"""
    from duck_eyes.status import CAMERA_MIN_LEVEL, CYAN

    fr = EyeAnimator("happy", seed=3).frame(0.4)
    full, _ = render_frame(fr, DeviceState(True), 0.4)
    dim, _ = render_frame(fr, DeviceState(True), 0.4, brightness=brightness)
    m, e = ring_mask(), expression_mask()
    ring = dim[m].astype(float) / 255.0
    want = np.array(CYAN) * max(CAMERA_MIN_LEVEL, brightness)
    assert np.allclose(ring.mean(axis=0), want, atol=0.01)
    assert dim[e].astype(float).mean() == pytest.approx(full[e].astype(float).mean() * brightness, rel=0.03, abs=0.6)


@pytest.mark.parametrize("width", [7, 8, 10, 12, 15])
def test_ring_width_setting_draws_only_inside_the_outer_band(width):
    """外環寬度 7～15（2026-12-02 使用者要求）：外緣固定在 119、往內長；外緣以外全黑。
    寬 7 時和表情層之間仍有 3 px 黑邊；更寬時蓋住表情層外緣，但環內一定是環的顏色。"""
    from duck_eyes import RingStyle

    fr = EyeAnimator("happy", seed=3).frame(0.4)
    img, _ = render_frame(fr, DeviceState(True), 0.4, ring_style=RingStyle.make(width_px=width))
    on = ring_mask(width)
    assert (img[on].astype(int).sum(axis=1) > 150).all()  # 整圈都亮
    x, y = grid(SIZE)
    r = np.hypot(x, y)
    assert img[r > 120].max() == 0
    if width == 7:
        assert img[(r < 119 - width - 1) & (r > 110)].max() == 0


@pytest.mark.parametrize("width", [10, 15])
def test_wide_ring_still_cannot_be_changed_by_any_expression(width):
    """外環調粗、蓋到表情層時，仍然沒有任何表情改得到外環的像素（外環在最上層）。"""
    from duck_eyes import RingStyle

    m = ring_mask(width)
    style = RingStyle.make(width_px=width)
    ref = None
    for eid in EXPRESSIONS:
        for t, fr in _frames(eid):
            for img in render_frame(fr, DeviceState(True), 0.4, ring_style=style):
                if ref is None:
                    ref = img[m].copy()
                assert np.array_equal(img[m], ref), eid
