"""機體設定（拆腿版）：設定檔讀取，以及控制台在拆腿版時的行為。模擬匯流排（mock），不需要硬體。"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from servo_console.body_profile import (  # noqa: E402
    LEGLESS_REMOVED,
    LEGLESS_REMOVED_IDS,
    LEGLESS_TORQUE_LOCKED,
    LEGLESS_TORQUE_LOCKED_IDS,
    BodyProfileError,
    filter_joints,
    load_body_profile,
)
from servo_console.bus import MockBus  # noqa: E402
from servo_console.controller import CommandError, Controller  # noqa: E402
from servo_console.joints import JOINT_TABLE, load_joints  # noqa: E402
from test_controller import Clock, config_file, joints_file, tick  # noqa: E402,F401  共用 fixture


def test_profile_ids_match_joint_table():
    ids = {n: i for n, i, *_ in JOINT_TABLE}
    assert {ids[n] for n in LEGLESS_REMOVED} == LEGLESS_REMOVED_IDS
    assert {ids[n] for n in LEGLESS_TORQUE_LOCKED} == LEGLESS_TORQUE_LOCKED_IDS
    assert not LEGLESS_REMOVED & LEGLESS_TORQUE_LOCKED


def test_missing_file_is_biped(tmp_path):
    p = load_body_profile(tmp_path / "nope.json")
    assert p.name == "biped" and not p.legless and p.biped_gait_allowed
    assert p.legs_unavailable_reason() is None and not p.removed and not p.torque_locked


def test_file_and_override(tmp_path):
    f = tmp_path / "body_profile.json"
    f.write_text(json.dumps({"body": "legless", "note": "2026-12-11 拆腿版"}))
    p = load_body_profile(f)
    assert p.legless and p.source == str(f) and not p.biped_gait_allowed
    assert p.removed == LEGLESS_REMOVED and p.torque_locked == LEGLESS_TORQUE_LOCKED
    assert "拆腿版" in p.legs_unavailable_reason()
    assert load_body_profile(f, override="biped").name == "biped"  # 命令列優先
    assert load_body_profile(tmp_path / "nope.json", override="legless").source == "命令列"


@pytest.mark.parametrize("text", ["{", "[]", "{}", '{"body": "tracks"}'])
def test_broken_file_refuses_instead_of_guessing(tmp_path, text):
    f = tmp_path / "body_profile.json"
    f.write_text(text)
    with pytest.raises(BodyProfileError):
        load_body_profile(f)


def legless_setup(joints_file, config_file, tmp_path, hips_torque=False):
    profile = load_body_profile(override="legless")
    joints = filter_joints(load_joints(joints_file), profile)
    bus = MockBus([j.servo_id for j in joints], start_deg={j.servo_id: 5.0 for j in joints})  # 匯流排上沒有 12～14、22～24
    for i in LEGLESS_TORQUE_LOCKED_IDS:
        bus.torque[i] = hips_torque
    clock = Clock()
    c = Controller(joints, lambda: bus, config_file, tmp_path / "poses.json", clock=clock, mock=True,
                   torque_locked=profile.torque_locked)
    return c, bus, clock


def test_legless_connects_without_removed_servos(joints_file, config_file, tmp_path):
    c, bus, clock = legless_setup(joints_file, config_file, tmp_path)
    c.connect()  # 雙足時少了 6 顆會「沒有回應的舵機 ID」；拆腿版不 ping 它們
    snap = c.snapshot()
    assert sorted(j["id"] for j in snap["joints"]) == [10, 11, 20, 21, 30, 31, 32, 33]
    assert snap["torque_locked"] == sorted(LEGLESS_TORQUE_LOCKED)
    assert not c.alarms


def test_legless_never_enables_hip_torque(joints_file, config_file, tmp_path):
    c, bus, clock = legless_setup(joints_file, config_file, tmp_path)
    c.connect()
    c.set_torque(list(c.joints), True)  # 頁面的「全部出力」
    assert all(not bus.torque[i] for i in LEGLESS_TORQUE_LOCKED_IDS)
    assert all(bus.torque[i] for i in (30, 31, 32, 33))
    with pytest.raises(CommandError, match="鎖定關扭力"):
        c.set_torque(["right_hip_roll"], True)
    notes = c.apply_pose("stance")  # 站姿：髖部沒出力 → 略過；拆掉的關節不在表上
    assert any("ID 10" in n for n in notes)
    tick(c, clock, 30)
    assert all(not bus.torque[i] for i in LEGLESS_TORQUE_LOCKED_IDS)
    assert not set(bus.goal) & LEGLESS_REMOVED_IDS


def test_legless_turns_hip_torque_off_on_connect_and_while_running(joints_file, config_file, tmp_path):
    c, bus, clock = legless_setup(joints_file, config_file, tmp_path, hips_torque=True)
    c.connect()
    assert all(not bus.torque[i] for i in LEGLESS_TORQUE_LOCKED_IDS)
    assert all(not c.joints[n].torque for n in LEGLESS_TORQUE_LOCKED)
    assert not c.alarms
    bus.torque[11] = True  # 之後被別的東西打開
    tick(c, clock, 40)  # 定期讀狀態時會再關掉
    assert not bus.torque[11]


def test_legless_hip_torque_stuck_raises_stop_alarm(joints_file, config_file, tmp_path):
    c, bus, clock = legless_setup(joints_file, config_file, tmp_path, hips_torque=True)
    real = bus.set_torque
    bus.set_torque = lambda ids, on: real([i for i in ids if i != 20], on)  # ID 20 關不掉
    c.connect()
    assert c.alarms["torque_locked"][0] == "stop"
    assert "20" in c.alarms["torque_locked"][1]


def test_biped_default_unchanged(joints_file, config_file, tmp_path):
    profile = load_body_profile(tmp_path / "nope.json")
    joints = filter_joints(load_joints(joints_file), profile)
    assert len(joints) == 14
    bus = MockBus([j.servo_id for j in joints])
    c = Controller(joints, lambda: bus, config_file, tmp_path / "poses.json", clock=Clock(), mock=True)
    c.connect()
    c.set_torque(list(c.joints), True)
    assert all(bus.torque.values())
