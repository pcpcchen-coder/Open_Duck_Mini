"""拆腿版「鴨子的家」（homebase.py＋server）。

兩組：
- 假的 duck_nav.homebase（tests/fixtures/fake_nav，mock）：沒有真的規則，只照 C 線定稿的介面回 JSON；
  測控制台這邊的開關、serve、逾時、錯誤、存檔擋導航、log 裡沒有地圖內容。
- 真的 duck_nav.homebase（C 線，PR #267）＋合成地圖：repo 的 navigation 裡有 `duck_nav/homebase.py` 才跑
  （或用環境變數 HOMEBASE_NAV_DIR 指到別的 navigation 資料夾）；要能 import numpy。
"""
import json
import logging
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from servo_console.controller import CommandError  # noqa: E402
from servo_console.homebase import NAV_DIR_REPO, OFF, SYNTHETIC_MAP, Homebase, HomebaseError  # noqa: E402
from servo_console.server import ConsoleApp  # noqa: E402
from servo_console.system import Sensors, SoundPlayer  # noqa: E402
from test_controller import config_file, joints_file  # noqa: E402,F401
from test_operate_duckd import Rig  # noqa: E402

FAKE_NAV = Path(__file__).resolve().parent / "fixtures" / "fake_nav"
REAL_NAV = Path(os.environ.get("HOMEBASE_NAV_DIR") or NAV_DIR_REPO)
#: 合成地圖裡才有的字（房間 id）：用來檢查地圖內容沒有跑進 log、state、紀錄
MAP_WORDS = ("brother_room", "study_room", "cable_corner")


def fixture_home(tmp_path, nav=FAKE_NAV, **kw) -> Homebase:
    copy = tmp_path / "home.duckmap.json"
    copy.write_bytes(SYNTHETIC_MAP.read_bytes())
    return Homebase(copy, sys.executable, nav, fixture=True, **kw)


@pytest.fixture
def rig(joints_file, config_file, tmp_path):  # noqa: F811
    r = Rig(joints_file, config_file, tmp_path)
    r.app.home = fixture_home(tmp_path, duckd_socket="/fake/duckd.sock")
    r.run(1.5)
    yield r
    r.app.home.close()


def hb(rig, op, at=None):
    return rig.app.command("homebase", {"op": op, **({"at": at} if at is not None else {})})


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
    assert r["op"] == "show" and r["fixture"] and r["result"]["geometry"]["synthetic"] and r["result"]["home"] is None
    bad = hb(rig, "check", [-0.05, 1.0])["result"]  # 負數開頭：命令列要用 --at=…
    assert bad["ok"] is False and bad["errors"][0]["code"] == "unreachable"
    good = hb(rig, "check", [0.1, 2.0, 0.0])["result"]
    assert good["ok"] and all(good["reachable"].values()) and "id" not in good
    done = hb(rig, "set", [0.1, 2.0, 0.0])["result"]
    assert done["written"] and done["changed"] and done["dock_wall"] == [0.1, 2.0, 0.0]
    assert done["socket"] == "/fake/duckd.sock"  # set 時 duck_nav 也拿到 duckd 的 socket，自己再問一次
    assert hb(rig, "show")["result"]["home"]["dock_wall"] == [0.1, 2.0, 0.0]  # 回讀
    # 地圖內容不進 log、不進控制台紀錄（紀錄只寫「已存」）
    assert not any(w in caplog.text for w in MAP_WORDS)
    msgs = " ".join(e["message"] for e in rig.app.state()["events"])
    assert "鴨子的家" in msgs and not any(w in msgs for w in MAP_WORDS) and "2.0" not in msgs


def test_check_uses_serve_and_falls_back(tmp_path):
    home = fixture_home(tmp_path)
    try:
        assert home.call("check", [0.1, 2.0])["ok"]
        proc = home._serve.proc
        assert home.call("check", [0.2, 2.0])["dock_wall"][0] == 0.2 and home._serve.proc is proc  # 同一個常駐行程
        # serve 死掉：這一筆改用一次性 check，下一筆重開 serve
        assert home.call("check", [96.0, 2.0])["dock_wall"][0] == 96.0
        assert home.call("check", [0.3, 2.0])["ok"] and home._serve.proc is not proc
        # 地圖檔換了：serve 重開（它只在啟動時載入一次）
        proc = home._serve.proc
        os.utime(home.map_path, (1, 1))
        home.call("check", [0.3, 2.0])
        assert home._serve.proc is not proc
    finally:
        home.close()
    assert home._serve is None


def test_mock_uses_a_copy_never_the_repo_file(tmp_path):
    before = SYNTHETIC_MAP.read_bytes()
    home = Homebase.from_args(None, sys.executable, FAKE_NAV, mock=True, duckd_socket="/x.sock")
    try:
        assert home.fixture and home.map_path != SYNTHETIC_MAP and home.map_path.read_bytes() == before
        home.call("set", [0.1, 2.5, 0.0])
        assert SYNTHETIC_MAP.read_bytes() == before
        tmp = home.map_path.parent
        assert any(p.name.endswith(".home.json") for p in tmp.iterdir())
        assert not any(p.name.endswith(".home.json") for p in SYNTHETIC_MAP.parent.iterdir())
    finally:
        home.close()
    assert not tmp.exists()


def test_set_blocked_while_mission_drives(rig):
    assert rig.fake.handle({"cmd": "fake-mission", "action": "start", "vx": 0.04, "yaw": 0.1, "seconds": 30})["ok"]
    rig.run(1.0)
    assert rig.app.state()["tracks"]["owner"]["source"] == "mission"
    assert hb(rig, "check", [0.1, 2.0, 0.0])["result"]["ok"]  # 看與檢查可以
    with pytest.raises(CommandError, match="導航任務正在開車"):
        hb(rig, "set", [0.1, 2.0, 0.0])
    assert hb(rig, "show")["result"]["home"] is None  # 沒有寫入
    rig.app.command("drive_stop_mission", {})
    rig.run(4.0)  # 人按停的保留期（3 s）過了：擁有者是人或沒有人，可以存
    assert hb(rig, "set", [0.1, 2.0, 0.0])["result"]["written"]


def test_set_blocked_when_duckd_cannot_say(rig):
    rig.t._request = lambda path, req, timeout: None  # 連不上 duckd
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
        hb(rig, "set", [98.0, 1.0, 0.0])
    with pytest.raises(CommandError, match="假的：地圖讀不了"):
        hb(rig, "set", [97.0, 1.0, 0.0])
    with pytest.raises(CommandError, match="不認得的操作"):
        hb(rig, "delete")
    for at in (None, [1], [1, 2, 3, 4], [1, "a"], [1, float("nan")], [True, 1]):
        with pytest.raises(CommandError, match="位置要是"):
            hb(rig, "check", at)
    rig.app.home = fixture_home(tmp_path, timeout=1.0)
    with pytest.raises(CommandError, match="超過 1 秒沒有回應；有沒有寫入不知道"):
        hb(rig, "set", [99.0, 1.0, 0.0])
    missing = Homebase(tmp_path / "home.duckmap.json", str(tmp_path / "no-python"), FAKE_NAV)
    with pytest.raises(HomebaseError, match="叫不起 nav 的 python"):
        missing.call("show")
    with pytest.raises(HomebaseError, match="叫不起 nav 的 python"):
        missing.call("check", [1.0, 1.0])  # serve 叫不起來 → 改用一次性 check，照實回錯


def test_one_at_a_time(tmp_path):
    home = fixture_home(tmp_path, timeout=0.2)
    assert home._busy.acquire()
    try:
        with pytest.raises(HomebaseError, match="還沒做完"):
            home.call("show")
    finally:
        home._busy.release()
    assert home.call("show")["ok"]


# ------------------------------------------------------------ 真的 duck_nav（C 線）＋合成地圖

needs_real = pytest.mark.skipif(not (REAL_NAV / "duck_nav" / "homebase.py").exists(),
                                reason="navigation 裡還沒有 duck_nav/homebase.py（C 線 PR #267 合併後才有）")


@needs_real
def test_real_duck_nav_with_synthetic_map(tmp_path):
    pytest.importorskip("numpy")
    home = fixture_home(tmp_path, nav=REAL_NAV, duckd_socket=str(tmp_path / "none.sock"))
    try:
        show = home.call("show")
        geo = show["geometry"]
        assert geo["synthetic"] and geo["grid"]["encoding"] == "rows-bottom-up" and show["home"] is None
        # 客廳西牆中段：自動背牆
        c = home.call("check", [0.3, 2.2])
        assert c["ok"], c["errors"]
        assert c["dock_wall"] and len(c["dock_outline"]) == 4 and c["start"] and c["home_spot"] and c["reachable"]
        # 地圖 dock 段指到的舊充電座地點不列（家搬走後使用者看不懂；C 線在 #267 改的）
        dock_place = json.loads((tmp_path / "home.duckmap.json").read_text(encoding="utf-8"))["dock"]["place"]
        assert dock_place not in c["reachable"]
        once = home._invoke("check", [0.3, 2.2])  # serve 和一次性 check 結果一樣
        assert {k: once[k] for k in ("ok", "dock_wall", "start", "home_spot", "reachable")} == \
               {k: c[k] for k in ("ok", "dock_wall", "start", "home_spot", "reachable")}
        bad = home.call("check", [5.5, 1.5])  # 合成地圖右下角沒有房間（牆或空白）
        assert bad["ok"] is False and bad["errors"][0]["message"]
        # set：問不到 duckd（socket 不存在）→ duck_nav 自己拒絕、不寫
        s = home.call("set", [0.3, 2.2])
        assert s["written"] is False and any(e["code"] == "duckd_unreachable" for e in s["errors"])
        assert home.call("show")["home"] is None
        # 覆蓋檔壞掉：show 照樣給地圖、home 是 null、帶 home_file_unreadable（頁面照顯示，讓使用者重放）
        (tmp_path / "home.home.json").write_text("", encoding="utf-8")
        broken = home.call("show")
        assert broken["home"] is None and broken["geometry"]["grid"]
        assert [w["code"] for w in broken["warnings"]] == ["home_file_unreadable"] and broken["warnings"][0]["message"]
        assert home.call("check", [0.3, 2.2])["ok"]  # check／serve 不受影響
    finally:
        home.close()
