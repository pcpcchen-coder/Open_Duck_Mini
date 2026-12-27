"""髖舵機沒接線／拆掉（body_profile.json 的 hips）時的設定檔與控制台。模擬匯流排（mock），沒有在實機上跑過。"""
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from servo_console.body_profile import (  # noqa: E402
    LEGLESS_REMOVED_IDS,
    LEGLESS_TORQUE_LOCKED,
    BodyProfileError,
    filter_joints,
    load_body_profile,
    make_profile,
)
from servo_console.body_profile import LEGLESS_TORQUE_LOCKED_IDS as HIPS  # noqa: E402
from servo_console.bus import MockBus  # noqa: E402
from servo_console.controller import CommandError, Controller  # noqa: E402
from servo_console.joints import load_joints  # noqa: E402
from servo_console.server import ConsoleApp  # noqa: E402
from servo_console.system import Sensors, SoundPlayer  # noqa: E402
from servo_console.tracks import TrackDrive  # noqa: E402
from test_controller import Clock, config_file, joints_file, tick  # noqa: E402,F401
from test_legless_tracks import T3_CAL  # noqa: E402


def write(tmp_path, data):
    f = tmp_path / "body_profile.json"
    f.write_text(json.dumps(data))
    return f


def test_no_hips_field_is_the_current_behaviour(tmp_path):
    old = load_body_profile(write(tmp_path, {"body": "legless"}))
    assert old == load_body_profile(write(tmp_path, {"body": "legless", "hips": "wired"}))
    assert old.torque_locked_ids == HIPS and old.absent_ids == LEGLESS_REMOVED_IDS and not old.absent_hip_ids
    assert not load_body_profile(tmp_path / "none.json").absent_ids  # 雙足


@pytest.mark.parametrize("hips,removed,text", [("unwired", 6, "沒有接線"), ("removed", 10, "已經拆掉")])
def test_absent_states(tmp_path, hips, removed, text):
    p = load_body_profile(write(tmp_path, {"body": "legless", "hips": hips}))
    assert p.legless and p.name == "legless" and len(p.removed) == removed
    assert p.absent_ids == LEGLESS_REMOVED_IDS | HIPS and not p.torque_locked_ids
    assert text in p.legs_unavailable_reason() and "鎖定關扭力" not in p.legs_unavailable_reason()


@pytest.mark.parametrize("data", [{"body": "legless", "hips": "off"}, {"body": "legless", "hips": None},
                                  {"body": "legless", "hips": True}, {"body": "biped", "hips": "unwired"}])
def test_bad_or_contradicting_hips_refused(tmp_path, data):
    with pytest.raises(BodyProfileError):
        load_body_profile(write(tmp_path, data))


def setup(joints_file, config_file, tmp_path, hips, on_bus=()):  # noqa: F811
    prof = make_profile("legless", "測試", hips)
    joints = filter_joints(load_joints(joints_file), prof)
    ids = {30, 31, 32, 33, 40, 41} | set(on_bus)
    bus = MockBus(sorted(ids), start_deg={i: 0.0 for i in ids})
    bus._wheel_init()
    bus.mode.update({40: 1, 41: 1})
    clock = Clock()
    c = Controller(joints, lambda: bus, config_file, tmp_path / "poses.json", clock=clock, mock=True,
                   torque_locked=prof.torque_locked, absent_ids=prof.absent_hip_ids, builtin_poses={})
    return prof, c, bus, clock


def test_unwired_connects_and_state_says_so(joints_file, config_file, tmp_path):  # noqa: F811
    prof, c, bus, clock = setup(joints_file, config_file, tmp_path, "unwired")
    tracks = TrackDrive(c, T3_CAL, clock=clock, removed_ids=prof.absent_ids)
    app = ConsoleApp(c, Sensors(mock=True, feet=False), SoundPlayer(None, mock=True), None, b"<!doctype html>",
                     profile=prof, tracks=tracks)
    app.command("connect", {})
    assert c.ids == [30, 31, 32, 33] or sorted(c.ids) == [30, 31, 32, 33]
    s = app.state()
    assert s["torque_locked"] == [] and s["body"]["key"] == "legless" and s["body"]["hips"] == "unwired"
    assert s["body"]["unwired_ids"] == sorted(HIPS) and s["body"]["removed_ids"] == sorted(LEGLESS_REMOVED_IDS)
    assert not c.alarms and "設定與實機不符" not in (tracks.reason or "")
    with pytest.raises(CommandError, match="沒有這個關節"):
        c.set_torque(["right_hip_roll"], True)


def test_wired_setting_without_wires_cannot_connect(joints_file, config_file, tmp_path):  # noqa: F811
    """線拔了、設定沒改：控制台進不了調校模式，訊息列出四個 ID（這就是拔線前要先改程式的原因）。"""
    _, c, *_ = setup(joints_file, config_file, tmp_path, "wired")
    with pytest.raises(CommandError, match=r"沒有回應的舵機 ID") as e:
        c.connect()
    assert all(str(i) in str(e.value) for i in HIPS)


def test_unwired_but_still_answering_refused(joints_file, config_file, tmp_path):  # noqa: F811
    _, c, bus, _ = setup(joints_file, config_file, tmp_path, "unwired", on_bus=(10,))
    with pytest.raises(CommandError, match=r"\[10\].*設定與實機不符"):
        c.connect()
    assert not c.connected and not any(bus.torque.values())


def test_saving_offsets_keeps_the_hip_values(joints_file, config_file, tmp_path):  # noqa: F811
    """偏移檔裡髖的值要留著：裝回腿還要用。"""
    before = json.loads(config_file.read_text())
    before.setdefault("joints_offsets", {}).update({n: 0.1234 for n in LEGLESS_TORQUE_LOCKED})
    config_file.write_text(json.dumps(before))
    _, c, *_ = setup(joints_file, config_file, tmp_path, "unwired")
    c.connect()
    c.adjust_offset("head_yaw", 0.5)
    c.save_offsets()
    after = json.loads(config_file.read_text())["joints_offsets"]
    assert all(after[n] == 0.1234 for n in LEGLESS_TORQUE_LOCKED)
    assert after["head_yaw"] != before["joints_offsets"].get("head_yaw", 0.0)


def test_voltage_and_temperature_with_four_servos(joints_file, config_file, tmp_path):  # noqa: F811
    """控制台從 8 顆變 4 顆：正常值一樣、一顆讀錯拉不動中位數、真的低電壓與過熱照樣報。"""
    got = {}
    for hips, on in (("wired", HIPS), ("unwired", ())):
        _, c, bus, clock = setup(joints_file, config_file, tmp_path, hips, on_bus=on)
        c.connect()
        real, bad = bus.read_status, {"on": True}

        def read(ids, real=real, bad=bad):
            st = real(ids)
            if bad["on"] and 32 in ids:
                st["voltage"][list(ids).index(32)] = 3.0  # 一顆讀錯
            return st

        bus.read_status = read
        bus.voltage = 7.8
        tick(c, clock, 200)
        normal = (c.bus_voltage(), dict(c.alarms))
        bad["on"] = False
        bus.voltage = 5.5
        tick(c, clock, 200)
        low = (c.sustained_bus_voltage(), sorted(c.alarms))
        bus.voltage = 7.8
        bus.temp[31] = 75
        tick(c, clock, 200)
        got[hips] = (normal, low, c.sustained_temp_max(), sorted(c.alarms))
    assert got["wired"] == got["unwired"]
    (v, alarms), (low_v, low_alarms), hot, hot_alarms = got["unwired"]
    assert v == 7.8 and set(alarms) == {"volt_servo"}  # 只提醒讀錯的那一顆，不影響電源電壓
    assert low_v == 5.5 and low_alarms and hot[1] == 31 and "temp" in hot_alarms


@pytest.mark.parametrize("args,code", [([], 2), (["--expect", "30,31,32,33,40,41"], 0)])
def test_readonly_scan_expected_list(monkeypatch, capsys, args, code):
    """唯讀掃描工具：--expect 列出拔線後該有的 6 顆；沒給就照舊用上游 14 顆。"""
    class IO:
        def __init__(self, *a, **k): pass
        def ping(self, i): return i in (30, 31, 32, 33, 40, 41)
        def close(self): pass
        def __getattr__(self, name):
            assert name.startswith("get_present_")  # 只准讀
            return lambda ids: [1]

    fake = types.ModuleType("pypot.feetech")
    fake.FeetechSTS3215IO = IO
    monkeypatch.setitem(sys.modules, "pypot", types.ModuleType("pypot"))
    monkeypatch.setitem(sys.modules, "pypot.feetech", fake)
    path = Path(__file__).resolve().parents[2] / "deploy" / "pi4" / "servo_scan_readonly.py"
    spec = importlib.util.spec_from_file_location("scan_ro", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    monkeypatch.setattr(sys, "argv", ["scan", *args])
    assert m.main() == code
    assert ("缺少" in capsys.readouterr().out) == (code == 2)


def test_page_text_follows_the_hips_setting():
    """控制台上方的說明不能寫死「保持關扭力」：三種狀態各有一句，由 state 的 body.hips 決定。"""
    from servo_console.body_profile import HIPS_STATES

    web = Path(__file__).resolve().parents[3] / "assembly_viewer" / "web" / "src" / "console"
    notice = (web / "index.html").read_text(encoding="utf-8").split('id="legless-notice"', 1)[1].split("</p>", 1)[0]
    assert "保持關扭力" not in notice and 'id="legless-hips"' in notice
    notes = (web / "main.ts").read_text(encoding="utf-8").split("const HIPS_NOTE", 1)[1].split("};", 1)[0]
    assert [line.split(":")[0].strip() for line in notes.splitlines() if line.startswith("  ")] == list(HIPS_STATES)
