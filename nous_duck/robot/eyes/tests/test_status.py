"""狀態環規則（ADR-0006 §4.2.2、§4.2.3）。"""

import colorsys
import inspect
import itertools

import pytest

from duck_eyes import params as P
from duck_eyes.status import (
    CONVERSATION_STYLES,
    PALETTE_HUE_MARGIN_DEG,
    PALETTES,
    RING_LEVEL_MIN,
    RING_WIDTH_MIN,
    STANDBY_STYLES,
    RingStyle,
)
from duck_eyes.status import CAMERA_MIN_LEVEL, CAMERA_NIGHT_FLOOR, CYAN, GREEN, RED, WARM_WHITE, YELLOW, DeviceState, ring_spec


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"conversation_active": True},
        {"privacy_switch_off": True},  # 讀值矛盾也照樣顯示青色（寧可多提示）
        {"privacy_switch_off": True, "conversation_active": True},
    ],
)
def test_camera_on_always_cyan(extra):
    for t in (0.0, 0.3, 0.7, 12.4):
        r = ring_spec(DeviceState(camera_streaming=True, **extra), t)
        assert r.color == CYAN and r.level == 1.0


def test_camera_on_with_help_alternates_cyan_yellow():
    s = DeviceState(camera_streaming=True, needs_help=True)
    assert ring_spec(s, 0.2).color == CYAN
    assert ring_spec(s, 0.7).color == YELLOW
    assert ring_spec(s, 1.2).color == CYAN


def test_priority_when_camera_off():
    assert ring_spec(DeviceState(False, privacy_switch_off=True, needs_help=True, conversation_active=True), 5).color == RED
    assert ring_spec(DeviceState(False, needs_help=True, conversation_active=True), 0.2).color == YELLOW
    assert ring_spec(DeviceState(False, conversation_active=True), 1.0).color == GREEN
    assert ring_spec(DeviceState(False), 1.0).color == WARM_WHITE


def test_privacy_switch_short_flash_then_dim():
    s = DeviceState(False, privacy_switch_off=True, privacy_switch_changed_at=10.0)
    assert ring_spec(s, 10.1).level == 1.0
    assert ring_spec(s, 11.0).level == pytest.approx(0.3)


def test_night_dims_but_camera_stays_visible():
    day = ring_spec(DeviceState(True), 0.0)
    night = ring_spec(DeviceState(True, night=True), 0.0)
    assert night.color == CYAN and night.level >= CAMERA_NIGHT_FLOOR and night.level < day.level
    assert ring_spec(DeviceState(False, night=True), 0.0).level < ring_spec(DeviceState(False), 0.0).level


@pytest.mark.parametrize("night", [False, True])
@pytest.mark.parametrize("dim", [1.0, 0.5, 0.1, 0.0])
def test_brightness_setting_never_hides_camera_ring(dim, night):
    """設定頁的畫面亮度（最低 0.1）連同夜間一起調暗，鏡頭開著的青色環仍不低於 CAMERA_MIN_LEVEL。"""
    r = ring_spec(DeviceState(True, night=night), 0.0, dim)
    assert r.color == CYAN and r.level >= CAMERA_MIN_LEVEL
    off = ring_spec(DeviceState(False, night=night), 0.0, dim)
    assert off.level == pytest.approx(ring_spec(DeviceState(False, night=night), 0.0).level * dim)


def test_ring_has_no_expression_input():
    """狀態環只吃裝置狀態、時間與整體亮度倍率，沒有任何讓表情或 Nous 改顏色的參數。"""
    assert list(inspect.signature(ring_spec).parameters) == ["s", "t", "dim", "style"]
    assert set(RingStyle.__dataclass_fields__) == {"width_px", "level", "palette", "conversation", "standby"}


ALL_STYLES = [
    RingStyle.make(w, lv, pal, conv, sb)
    for w, lv, pal, conv, sb in itertools.product((4, 7), (0.3, 1.0), PALETTES, CONVERSATION_STYLES, STANDBY_STYLES)
]
DEVICES = [
    DeviceState(True), DeviceState(True, needs_help=True), DeviceState(True, night=True),
    DeviceState(False), DeviceState(False, conversation_active=True), DeviceState(False, needs_help=True),
    DeviceState(False, privacy_switch_off=True), DeviceState(False, night=True, conversation_active=True),
]


@pytest.mark.parametrize("style", ALL_STYLES, ids=lambda st: f"{st.width_px}-{st.level}-{st.palette}-{st.conversation}-{st.standby}")
def test_no_style_can_hide_or_change_the_camera_ring(style):
    """設定頁的任何組合：鏡頭開著仍是青色實心、亮度與寬度不低於下限。"""
    for t in (0.1, 0.6, 1.3, 2.9):
        for dim in (1.0, 0.1):
            r = ring_spec(DeviceState(True), t, dim, style)
            assert r.color == CYAN and r.level >= CAMERA_MIN_LEVEL and r.width_px >= RING_WIDTH_MIN
            assert r.name == "camera_on"


@pytest.mark.parametrize("style", ALL_STYLES, ids=lambda st: f"{st.palette}-{st.conversation}-{st.standby}-{st.level}")
def test_camera_off_states_never_look_cyan(style):
    """鏡頭沒開時的外環（每一組配色、每一種狀態）都不在保留的青色色相附近：看到青色就一定是鏡頭開著。"""
    lo, hi = P.RESERVED_HUE_DEG
    for dev in DEVICES:
        if dev.camera_streaming:
            continue
        for t in (0.1, 0.6, 1.3):
            r = ring_spec(dev, t, 1.0, style)
            h, sat, _ = colorsys.rgb_to_hsv(*r.color)
            if sat > 0.15:
                assert not (lo - PALETTE_HUE_MARGIN_DEG <= h * 360 <= hi + PALETTE_HUE_MARGIN_DEG), (dev, r)


@pytest.mark.parametrize("name", list(PALETTES))
def test_every_palette_color_is_clear_of_reserved_cyan(name):
    lo, hi = P.RESERVED_HUE_DEG
    for state, c in PALETTES[name][1].items():
        h, sat, _ = colorsys.rgb_to_hsv(*c)
        assert sat <= 0.3 or not (lo - PALETTE_HUE_MARGIN_DEG <= h * 360 <= hi + PALETTE_HUE_MARGIN_DEG), (name, state)
        assert c != CYAN


def test_style_options_change_camera_off_appearance():
    conv = DeviceState(False, conversation_active=True)
    breathe = {round(ring_spec(conv, t, 1.0, RingStyle.make(conversation="breathe")).level, 3) for t in (0.0, 0.75, 1.5)}
    solid = {ring_spec(conv, t, 1.0, RingStyle.make(conversation="solid")).level for t in (0.0, 0.75, 1.5)}
    assert len(breathe) == 3 and len(solid) == 1
    assert ring_spec(DeviceState(False), 0, 1.0, RingStyle.make(standby="off")).level == 0.0
    assert ring_spec(DeviceState(False), 0, 1.0, RingStyle.make(level=0.5)).level == pytest.approx(0.125)
    assert ring_spec(conv, 0, 1.0, RingStyle.make(palette="warm")).color == PALETTES["warm"][1]["conversation"]
    assert ring_spec(DeviceState(False), 0, 1.0, RingStyle.make(width_px=12)).width_px == 12


def test_style_make_clamps_and_rejects_bad_values():
    st = RingStyle.make(width_px=1, level=0.01, palette="cyan", conversation="strobe", standby=None)
    assert st == RingStyle(width_px=RING_WIDTH_MIN, level=RING_LEVEL_MIN)
    assert RingStyle.make(width_px=99, level=5).width_px == 15 and RingStyle.make(level=5).level == 1.0
    assert RingStyle.make(width_px=True) == RingStyle()  # bool 不算數字
