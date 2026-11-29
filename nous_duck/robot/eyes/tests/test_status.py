"""狀態環規則（ADR-0006 §4.2.2、§4.2.3）。"""

import inspect

import pytest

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
    assert list(inspect.signature(ring_spec).parameters) == ["s", "t", "dim"]
