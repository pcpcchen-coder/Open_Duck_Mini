"""拆腿版「鴨子的家」（homebase.py＋server）：用**假的** duck_nav.homebase（tests/fixtures/fake_nav，mock）測。

假的命令列沒有任何真的規則，只照 J 線向 C 線提的欄位回 JSON；這裡測的是控制台這邊：
- 預設關閉：沒給地圖與 nav python 時頁面拿不到地圖，state 也沒有地圖內容。
- --mock 用合成地圖的暫存複本：存檔不動 repo 的檔案。
- 導航在開車（duckd owner 是 mission）時不准存；問不到 duckd、舊版 duckd 也不存。
- 逾時、非 JSON、ok:false 照實回錯誤；同一時間只做一件事。
- 地圖內容不進 log、不進控制台的紀錄。
"""
import json
import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from servo_console.controller import CommandError  # noqa: E402
from servo_console.homebase import OFF, SYNTHETIC_MAP, Homebase, HomebaseError  # noqa: E402
from servo_console.server import ConsoleApp  # noqa: E402
from servo_console.system import Sensors, SoundPlayer  # noqa: E402
from test_controller import config_file, joints_file  # noqa: E402,F401
from test_operate_duckd import Rig  # noqa: E402

FAKE_NAV = Path(__file__).resolve().parent / "fixtures" / "fake_nav"
#: 合成地圖裡才有的字（房間 id）：用來檢查地圖內容沒有跑進 log、state、紀錄
MAP_WORDS = ("brother_room", "study_room", "cable_corner")


def fixture_home(tmp_path, **kw) -> Homebase:
    copy = tmp_path / "home.duckmap.json"
    copy.write_bytes(SYNTHETIC_MAP.read_bytes())
    return Homebase(copy, sys.executable, FAKE_NAV, fixture=True, **kw)


@pytest.fixture
def rig(joints_file, config_file, tmp_path):  # noqa: F811
    r = Rig(joints_file, config_file, tmp_path)
    r.app.home = fixture_home(tmp_path)
    r.run(1.5)
    return r


def hb(rig, op, pose=None):
    return rig.app.command("homebase", {"op": op, **({"pose": pose} if pose is not None else {})})


def test_off_by_default_no_map_anywhere(joints_file, config_file, tmp_path):  # noqa: F811
    r = Rig(joints_file, config_file, tmp_path)  # 沒有給 home
    s = r.app.state()
    assert s["homebase"] == {"enabled": False, "fixture": False, "reason": OFF}
    with pytest.raises(CommandError, match="沒有設定地圖"):
        hb(r, "show")
    # 實機參數只給一半也是關的
    assert not Homebase.from_args(tmp_path / "x.json", None, None, mock=False).enabled
    assert not Homebase.from_args(None, sys.executable, None, mock=False).enabled
    assert Homebase.from_args(tmp_path / "x.json", sys.executable, None, mock=False).enabled


def test_biped_has_no_homebase(joints_file, config_file, tmp_path):  # noqa: F811
    r = Rig(joints_file, config_file, tmp_path)
    app = ConsoleApp(r.app.controller, Sensors(mock=True), SoundPlayer(None, mock=True), None, b"x", home=fixture_home(tmp_path))
    assert "homebase" not in app.state()
    with pytest.raises(KeyError):
        app.command("homebase", {"op": "show"})


def test_state_has_switch_only(rig):
    s = rig.app.state()
    assert s["homebase"] == {"enabled": True, "fixture": True, "reason": None}
    text = json.dumps(s, ensure_ascii=False)
    assert not any(w in text for w in MAP_WORDS) and "duckmap" not in text


def test_show_check_set_roundtrip(rig, caplog):
    caplog.set_level(logging.DEBUG)
    r = hb(rig, "show")
    assert r["op"] == "show" and r["fixture"] and r["result"]["synthetic"] and r["result"]["map"]["grid"]["width"] == 144
    bad = hb(rig, "check", [-1.0, 1.0, 0.0])["result"]
    assert bad["pass"] is False and bad["reasons"]
    good = hb(rig, "check", [0.1, 2.0, 0.0])["result"]
    assert good["pass"] and all(x["ok"] for x in good["routes"])
    done = hb(rig, "set", [0.1, 2.0, 0.0])["result"]
    assert done["written"] == [0.1, 2.0, 0.0] and done["changed"]
    assert hb(rig, "show")["result"]["dock"]["pose"] == [0.1, 2.0, 0.0]  # 回讀
    # 地圖內容不進 log、不進控制台紀錄（紀錄只寫「已存」）
    assert not any(w in caplog.text for w in MAP_WORDS)
    msgs = " ".join(e["message"] for e in rig.app.state()["events"])
    assert "鴨子的家" in msgs and not any(w in msgs for w in MAP_WORDS) and "2.0" not in msgs


def test_mock_uses_a_copy_never_the_repo_file(tmp_path):
    before = SYNTHETIC_MAP.read_bytes()
    home = Homebase.from_args(None, sys.executable, FAKE_NAV, mock=True)
    try:
        assert home.fixture and home.map_path != SYNTHETIC_MAP and home.map_path.read_bytes() == before
        home.call("set", [0.1, 2.5, 0.0])
        assert SYNTHETIC_MAP.read_bytes() == before and home.map_path.read_bytes() != before
        tmp = home.map_path.parent
    finally:
        home.close()
    assert not tmp.exists()


def test_set_blocked_while_mission_drives(rig):
    assert rig.fake.handle({"cmd": "fake-mission", "action": "start", "vx": 0.04, "yaw": 0.1, "seconds": 30})["ok"]
    rig.run(1.0)
    assert rig.app.state()["tracks"]["owner"]["source"] == "mission"
    assert hb(rig, "check", [0.1, 2.0, 0.0])["result"]["pass"]  # 看與檢查可以
    with pytest.raises(CommandError, match="導航任務正在開車"):
        hb(rig, "set", [0.1, 2.0, 0.0])
    assert hb(rig, "show")["result"]["dock"]["pose"] != [0.1, 2.0, 0.0]  # 沒有寫入
    rig.app.command("drive_stop_mission", {})
    rig.run(4.0)  # 人按停的保留期（3 s）過了：擁有者是人或沒有人，可以存
    assert hb(rig, "set", [0.1, 2.0, 0.0])["result"]["written"] == [0.1, 2.0, 0.0]


def test_set_blocked_when_duckd_cannot_say(rig):
    rig.request = lambda path, req, timeout: None  # 連不上 duckd
    rig.t._request = rig.request
    with pytest.raises(CommandError, match="問不到 duckd"):
        hb(rig, "set", [0.1, 2.0, 0.0])
    rig.t._request = lambda path, req, timeout: {"ok": True, "state": "off"}  # 舊版：沒有 owner
    with pytest.raises(CommandError, match="不回報誰在開車"):
        hb(rig, "set", [0.1, 2.0, 0.0])
    rig.app.tracks = None  # 沒有經 duckd
    with pytest.raises(CommandError, match="沒有經 duckd"):
        hb(rig, "set", [0.1, 2.0, 0.0])


def test_errors_are_reported_as_they_are(rig, tmp_path):
    with pytest.raises(CommandError, match="ValueError: 假的錯誤"):
        hb(rig, "check", [98.0, 1.0, 0.0])
    with pytest.raises(CommandError, match="假的：地圖檔寫不進去"):
        hb(rig, "set", [97.0, 1.0, 0.0])
    with pytest.raises(CommandError, match="不認得的操作"):
        hb(rig, "delete")
    for pose in (None, [1, 2], [1, "a", 0], [1, float("nan"), 0], [True, 1, 0]):
        with pytest.raises(CommandError, match="位置要是"):
            hb(rig, "check", pose)
    rig.app.home = fixture_home(tmp_path, timeout=1.0)
    with pytest.raises(CommandError, match="超過 1 秒沒有回應；有沒有寫入不知道"):
        hb(rig, "set", [99.0, 1.0, 0.0])
    missing = Homebase(tmp_path / "home.duckmap.json", str(tmp_path / "no-python"), FAKE_NAV)
    with pytest.raises(HomebaseError, match="叫不起 nav 的 python"):
        missing.call("show")


def test_one_at_a_time(tmp_path):
    home = fixture_home(tmp_path)
    assert home._busy.acquire()
    try:
        with pytest.raises(HomebaseError, match="還沒做完"):
            home.call("show")
    finally:
        home._busy.release()
    assert home.call("show")["ok"]
