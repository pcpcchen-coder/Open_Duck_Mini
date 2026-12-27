"""「操控」頁的三種移動速度（假 duckd、暫存的設定資料夾；沒有碰鴨子）。"""
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
for p in (HERE.parent, HERE, HERE.parents[1] / "settings"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from servo_console.controller import CommandError  # noqa: E402
from servo_console.motion_settings import JOYSTICK, KEYS, MotionSettings, clamp_cm_s  # noqa: E402
from test_controller import config_file, joints_file  # noqa: E402,F401
from test_operate_duckd import rig  # noqa: E402,F401

from duck_settings import schema  # noqa: E402
from duck_settings.reader import Watcher  # noqa: E402
from duck_settings.store import Store  # noqa: E402

VOICE, NAV = KEYS[1:]


@pytest.fixture
def motion(rig, tmp_path):  # noqa: F811
    d = tmp_path / "settings"
    rig.app.motion = MotionSettings(rig.t.controller, rig.t, Watcher(d, "duck-console"), {"legs.limit.x": 1.0}, {})
    return rig.app.motion


def applied(motion):
    return json.loads((motion.watcher.directory / "applied" / "duck-console.json").read_text(encoding="utf-8"))["values"]


def test_defaults_keep_the_old_speed(rig, motion):  # noqa: F811
    assert rig.t.speed_mps == 0.06
    items = {i["key"]: i for i in rig.app.state()["motion"]["items"]}
    assert list(items) == list(KEYS) and all(i["value"] == 6 for i in items.values())
    assert applied(motion) == {"legs.limit.x": 1.0, JOYSTICK: 6}  # 腿部的回報不能被蓋掉


@pytest.mark.parametrize("cm", range(3, 12))
def test_every_step_is_saved_and_used_by_the_joystick_at_once(rig, motion, cm):  # noqa: F811
    rig.app.command("drive_torque", {"on": True})
    rig.app.command("motion_speed", {"key": JOYSTICK, "cm_s": cm})
    rig.app.command("drive", {"vx": 1.0, "yaw": 0.0})
    assert rig.last("drive-cmd")["vx"] == pytest.approx(cm / 100)
    assert Store(motion.watcher.directory).load()[JOYSTICK] == cm and applied(motion)[JOYSTICK] == cm


def test_change_from_settings_page_is_followed(rig, motion):  # noqa: F811
    Store(motion.watcher.directory).apply({JOYSTICK: 9}, "web")
    motion.poll()
    assert rig.t.speed_mps == 0.09 and motion.view()["items"][0]["value"] == 9


def test_survives_console_restart(rig, motion):  # noqa: F811
    motion.save(JOYSTICK, 4)
    rig.t.set_speed(0.06)
    MotionSettings(rig.t.controller, rig.t, Watcher(motion.watcher.directory, "duck-console"))
    assert rig.t.speed_mps == 0.04


@pytest.mark.parametrize("bad", [2, 12, 6.5, 100, -6])
def test_out_of_range_is_refused_and_nothing_changes(rig, motion, bad):  # noqa: F811
    with pytest.raises(CommandError):
        rig.app.command("motion_speed", {"key": JOYSTICK, "cm_s": bad})
    assert rig.t.speed_mps == 0.06 and JOYSTICK not in Store(motion.watcher.directory).load().stored


def test_only_the_three_speeds_can_be_written_here(rig, motion):  # noqa: F811
    for key in ("audio.speaker_volume", "legs.limit.left_knee.max_deg", "", "None"):
        with pytest.raises(CommandError):
            rig.app.command("motion_speed", {"key": key, "cm_s": 6})


def test_voice_and_navigation_are_saved_without_touching_the_joystick(rig, motion):  # noqa: F811
    rig.app.command("motion_speed", {"key": VOICE, "cm_s": 11})
    rig.app.command("motion_speed", {"key": NAV, "cm_s": 10})
    view = Store(motion.watcher.directory).load()
    assert (view[VOICE], view[NAV], view[JOYSTICK]) == (11, 10, 6) and rig.t.speed_mps == 0.06
    assert [i["value"] for i in motion.view()["items"]] == [6, 11, 10] and all(i["writable"] for i in motion.view()["items"])
    assert VOICE not in applied(motion) and NAV not in applied(motion)  # 不是控制台在用，不替別人回報
    for key, cm in ((NAV, 3), (NAV, 11), (VOICE, 2), (VOICE, 12)):
        with pytest.raises(CommandError):
            rig.app.command("motion_speed", {"key": key, "cm_s": cm})


def test_hard_range_does_not_depend_on_the_settings_file(rig, motion):  # noqa: F811
    assert [clamp_cm_s(x) for x in (0, -5, 50, 1e9, None, "9", True, float("nan"))] == [3, 3, 11, 11, 6, 6, 6, 6]
    motion.watcher.view.values[JOYSTICK] = 50
    motion.watcher.poll = lambda force=False: motion.watcher.view
    motion.poll()
    assert rig.t.speed_mps == 0.11


def test_old_drive_speed_action_saves_the_same_value(rig, motion):  # noqa: F811
    rig.app.command("drive_speed", {"mps": 0.07})
    assert rig.t.speed_mps == 0.07 and motion.view()["items"][0]["value"] == 7


def test_without_settings_the_joystick_still_works_but_says_not_saved(rig):  # noqa: F811
    rig.app.motion = MotionSettings(rig.t.controller, rig.t, None)
    assert not rig.app.state()["motion"]["saved"]
    assert "沒有存" in rig.app.command("motion_speed", {"key": JOYSTICK, "cm_s": 8})["message"]
    assert rig.t.speed_mps == 0.08
    for key, cm in ((JOYSTICK, 12), (VOICE, 6)):
        with pytest.raises(CommandError):
            rig.app.command("motion_speed", {"key": key, "cm_s": cm})


def test_schema_range_matches_the_hard_range():
    s = schema.BY_KEY[JOYSTICK]
    assert (s.min, s.max, s.default) == (3, 11, 6) and s.consumer == "duck-console" and s.apply == "live"
