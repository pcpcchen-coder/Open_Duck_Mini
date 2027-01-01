"""拆腿版「點地圖出發」（navgo.py＋server，ADR-0030 §4.3）。

兩組：
- 假的 duck_nav.tapgo（tests/fixtures/fake_nav，mock）＋假 duckd（mock）：開關、state 沒有座標、位姿、點選、出發前抬頭與
  電壓／降頻檢查、續約、停止的順序、子行程沒回結果、同時只能一個任務、log 沒有座標；假 duckd 的抬頭與行駛中低電壓停車。
- 真的 duck_nav.tapgo（C 線）＋合成地圖＋假 duckd 的 unix socket：repo 的 navigation 有 `duck_nav/tapgo.py` 才跑。
"""
import json
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from servo_console.controller import CommandError  # noqa: E402
from servo_console.fake_duckd import FakeDuckd  # noqa: E402
from servo_console.homebase import OFF, SYNTHETIC_MAP, Homebase, HomebaseError  # noqa: E402
from servo_console.navgo import NavGo, power_check, rise_text, veto_text  # noqa: E402
from servo_console.server import ConsoleApp  # noqa: E402
from servo_console.system import Sensors, SoundPlayer  # noqa: E402
from test_controller import config_file, joints_file  # noqa: E402,F401
from test_homebase import FAKE_NAV, MAP_WORDS, REAL_NAV  # noqa: E402
from test_operate_duckd import Rig  # noqa: E402

OK = {"watching": True, "clear": True, "doors": True}


def make_navgo(tmp_path, nav=FAKE_NAV, **kw) -> NavGo:
    copy = tmp_path / "home.duckmap.json"
    copy.write_bytes(SYNTHETIC_MAP.read_bytes())
    home = Homebase(copy, sys.executable, nav, fixture=True, duckd_socket="/fake/duckd.sock")
    state = tmp_path / "state"
    return NavGo(home, state, **{"settle_s": 0.01, "renew_s": 0.05, "stop_wait_s": 1.0, **kw})


@pytest.fixture
def rig(joints_file, config_file, tmp_path):  # noqa: F811
    r = Rig(joints_file, config_file, tmp_path)
    g = make_navgo(tmp_path)
    r.app.navgo = g
    r.app.home = g.home
    g.tracks, g.log = r.t, r.app.controller.log
    r.run(1.5)
    yield r
    g.close()
    g.home.close()


def ng(rig, op, **body):
    return rig.app.command("navgo", {"op": op, **body})["result"]


def wait_done(rig, timeout=10.0):
    end = time.monotonic() + timeout
    while rig.app.navgo.running():
        assert time.monotonic() < end, "任務沒有結束"
        time.sleep(0.02)
    return rig.app.navgo.status()["mission"]


def wait_for(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "等不到"
        time.sleep(0.02)


def wait_event(rig, match) -> list[str]:
    """等事件紀錄出現。navgo 先寫任務狀態、放開鎖之後才記事件，所以看到「結束」時事件可能還沒進來。"""
    found = []

    def look_up():
        found[:] = [e["message"] for e in rig.app.state()["events"] if match(e)]
        return bool(found)

    wait_for(look_up)
    return found


def test_off_by_default_and_biped(joints_file, config_file, tmp_path):  # noqa: F811
    r = Rig(joints_file, config_file, tmp_path)  # 沒有給 navgo
    assert r.app.state()["navgo"] == {"enabled": False, "running": False, "phase": None}
    with pytest.raises(CommandError, match="沒有設定地圖"):
        r.app.command("navgo", {"op": "pose"})
    app = ConsoleApp(r.app.controller, Sensors(mock=True), SoundPlayer(None, mock=True), None, b"x", navgo=make_navgo(tmp_path))
    assert "navgo" not in app.state()
    with pytest.raises(KeyError):
        app.command("navgo", {"op": "pose"})
    assert OFF


def test_pose_and_check(rig, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    p = ng(rig, "pose")
    assert p["known"] is False and p["code"] == "pose_unknown" and p["mock"]
    with pytest.raises(CommandError, match="要有方向"):
        ng(rig, "pose_set", at=[0.5, 0.5])
    w = ng(rig, "pose_set", at=[0.5, 0.5, 0.0])
    assert w["written"] and w["source"] == "user_set"
    assert (tmp_path / "state" / "pose.json").exists()  # --state-dir 照給的目錄（mock 不寫 ~/duck/nav/state）
    assert ng(rig, "pose")["known"]
    c = ng(rig, "check", at=[1.0, 1.0])
    assert c["ok"] and c["path"][-1] == [1.0, 1.0] and "id" not in c
    proc = rig.app.navgo._serve.proc
    far = ng(rig, "check", at=[-1.0, 1.0])  # 負數開頭也行；走常駐的 serve
    assert far["code"] == "too_far_uncertain" and far["reach_at"] == [0.1, 1.0] and rig.app.navgo._serve.proc is proc
    assert ng(rig, "pose_home")["source"] == "home"
    with pytest.raises(HomebaseError, match="地圖讀不了"):  # serve 壞掉時改用的一次性 check：用法錯照實回
        rig.app.navgo._invoke(["check"], [97.0, 1.0])
    # state 只有開關與階段，沒有座標；log 與紀錄裡也沒有
    s = rig.app.state()
    assert s["navgo"] == {"enabled": True, "running": False, "phase": None}
    text = json.dumps(s, ensure_ascii=False)
    assert not any(w in text for w in MAP_WORDS) and "pose.json" not in text
    assert "0.5" not in caplog.text and not any(w in caplog.text for w in MAP_WORDS)


def test_start_needs_all_three_conditions(rig):
    ng(rig, "pose_home")
    for bad in (None, {}, {"watching": True, "clear": True}, {**OK, "doors": "yes"}):
        with pytest.raises(CommandError, match="三條使用條件"):
            ng(rig, "start", at=[1.0, 1.0], confirm=bad)
    assert not rig.app.navgo.running()


def test_full_trip(rig, caplog):
    caplog.set_level(logging.DEBUG)
    ng(rig, "pose_home")
    st = ng(rig, "start", at=[1.0, 1.2], confirm=OK)
    assert st["running"] and st["mission"]["stage"] in ("head_up", "power", "starting", "running")
    with pytest.raises(CommandError, match="已經有任務在跑"):
        ng(rig, "start", at=[1.0, 1.2], confirm=OK)
    m = wait_done(rig)
    assert m["error"] is None and m["result"]["ok"] and m["accepted"]["time_limit_s"] == 60.0
    assert m["progress"]["phase"] == "navigating" and m["events"][-1]["event"] == "mission_done"
    assert m["head"]["reached"] is True and m["power"]["filtered_v"] == 8.1 and m["exit_code"] == 0
    rises = [r for r in rig.sent if r["cmd"] == "rise"]
    assert rises[0] == {"cmd": "rise", "auto": True, "hold_s": 60.0} and len(rises) >= 2  # 抬頭＋讀電壓的續約
    assert not any(r["cmd"] == "drive-stop" for r in rig.sent)  # 正常到達：控制台不送停止
    msgs = " ".join(e["message"] for e in rig.app.state()["events"])
    assert "點地圖出發" in msgs and "1.2" not in msgs and "1.2" not in caplog.text


def test_mission_fields_are_fixed_from_the_start(rig, monkeypatch):
    """status() 逐欄讀的時候，另一個執行緒不能加新欄位（RuntimeError: dictionary changed size during iteration）。"""
    born, real = [], threading.Thread

    def thread(*a, args=(), **kw):  # 開任務執行緒的那一刻，欄位就要齊
        if kw.get("name") == "navgo-mission":
            born.append((args[0], set(args[0])))
        return real(*a, args=args, **kw)

    monkeypatch.setattr("servo_console.navgo.threading.Thread", thread)
    ng(rig, "start", at=[1.0, 1.2], confirm=OK)
    wait_done(rig)
    (m, at_start), = born
    assert set(m) == at_start


@pytest.mark.parametrize("setup, why", [
    ({"cmd": "fake-head", "auto_engage": False}, "對話時讓頭出力"),
    ({"cmd": "fake-head", "rise_stuck": True}, "抬不到"),
    ({"cmd": "fake-power", "pack_v": 7.6}, "低於 7.8 V"),
    ({"cmd": "fake-power", "throttled": 0x4}, "欠壓或降頻"),
    ({"cmd": "fake-power", "throttled": None}, "讀不到 Pi"),
    ({"cmd": "fake-presence", "state": "conversation"}, "對話"),
])
def test_does_not_depart(rig, setup, why):
    ng(rig, "pose_home")
    if setup["cmd"] == "fake-presence":
        rig.fake.handle({"cmd": "engage"})  # 頭出力中、在對話
    rig.fake.handle(setup)
    ng(rig, "start", at=[1.0, 1.0], confirm=OK)
    m = wait_done(rig)
    assert m["error"].startswith("沒有出發") and why in m["error"] and m["accepted"] is None
    assert rig.app.navgo._proc is None
    msgs = wait_event(rig, lambda e: e["message"].startswith("點地圖出發：沒有出發"))
    assert not any("沒有出發（沒有出發" in t for t in msgs)  # 紀錄不重複前綴


def test_history_throttle_does_not_block_but_is_flagged(rig):
    ng(rig, "pose_home")
    rig.fake.handle({"cmd": "fake-power", "throttled": 0x50000})  # 今天欠壓重開過一次的樣子
    ng(rig, "start", at=[1.0, 1.0], confirm=OK)
    m = wait_done(rig)
    assert m["result"]["ok"] and m["power"]["throttled_history"] is True


def test_head_taken_before_departure(rig):
    ng(rig, "pose_home")
    rig.fake.handle({"cmd": "look", "targets_deg": {"head_yaw": 10}, "hold_s": 30})  # 有人在操控頁動頭
    ng(rig, "start", at=[1.0, 1.0], confirm=OK)
    m = wait_done(rig)
    assert "沒有搶回來" in m["error"]


def test_stop_order_and_cancel(rig):
    ng(rig, "pose_home")
    ng(rig, "start", at=[99.0, 1.0], confirm=OK)  # 假 tapgo：一直跑到 stdin 關掉
    end = time.monotonic() + 5
    while (rig.app.navgo.status()["mission"]["progress"] is None) and time.monotonic() < end:
        time.sleep(0.02)
    n = len(rig.sent)
    out = ng(rig, "stop")
    assert out["stopped"] and out["message"] == "已停止"
    m = wait_done(rig)
    stops = [r for r in rig.sent[n:] if r["cmd"] == "drive-stop"]
    assert stops and stops[0]["source"] == "operator"  # 先用操作者身分停車，再關 stdin
    assert m["result"]["cause"] == "console_gone" and m["stop_requested"] == "你按了停止"
    assert ng(rig, "stop")["stopped"] is False


def test_cancel_before_departure(rig):
    rig.app.navgo.settle_s = 5.0
    ng(rig, "pose_home")
    ng(rig, "start", at=[1.0, 1.0], confirm=OK)
    end = time.monotonic() + 5
    while rig.app.navgo.status()["mission"]["stage"] != "power" and time.monotonic() < end:
        time.sleep(0.02)
    assert ng(rig, "stop")["message"] == "還沒出發，已取消"
    m = wait_done(rig)
    assert m["error"] == "還沒出發，已取消" and m["accepted"] is None


def test_no_result_is_reported_and_stopped(rig):
    ng(rig, "pose_home")
    ng(rig, "start", at=[98.0, 1.0], confirm=OK)  # 假 tapgo：印了 accepted 就結束
    m = wait_done(rig)
    assert m["result"] is None and m["exit_code"] == 3 and "沒有回結果（結束碼 3）" in m["error"] and "已補送停止" in m["error"]
    assert rig.last("drive-stop")["source"] == "operator"


def test_no_result_done_and_error_written_together(rig, monkeypatch):
    """子行程沒回結果時，「結束」和錯誤原因要一起寫（v2 eb1b3a0 的 CI 抓到：補送停止那段時間任務已結束但 error 是 None，
    頁面那一瞬間會顯示成沒有錯誤）。補送停止時卡住，這段時間任務要還沒結束；放行後結束與原因同時出現。"""
    entered, release = threading.Event(), threading.Event()
    orig = rig.t.stop_mission

    def slow_stop():
        entered.set()
        assert release.wait(5)
        return orig()

    monkeypatch.setattr(rig.t, "stop_mission", slow_stop)
    ng(rig, "pose_home")
    ng(rig, "start", at=[98.0, 1.0], confirm=OK)  # 假 tapgo：印了 accepted 就結束、沒有 result
    assert entered.wait(5)
    st = rig.app.navgo.status()
    assert st["running"] and st["mission"]["error"] is None  # 補送停止還沒回：任務還沒結束
    release.set()
    m = wait_done(rig)
    assert m["error"] and "沒有回結果（結束碼 3）" in m["error"] and "已補送停止" in m["error"]


class DoneProbe:
    """包住 NavGo 的任務鎖：每次放開鎖**之前**看一眼，記下別的執行緒第一次能看到「結束」時的 head_end。
    不能等 `_read` 返回後才看：鎖一放開 wait_done 就可能先回來（CI 上偶發 seen 是空的），那也看不到
    「結束」和 head_end 分兩次寫的空窗。"""

    def __init__(self, nav):
        self.nav, self.lock, self.depth, self.seen = nav, nav._lock, 0, []

    def __enter__(self):
        self.lock.acquire()
        self.depth += 1  # RLock：同一個執行緒會巢狀拿，最外層放開時別人才看得到

    def __exit__(self, *exc):
        self.depth -= 1
        m = self.nav._m
        if self.depth == 0 and not self.seen and m is not None and m["stage"] == "done":
            self.seen.append(m["head_end"])
        self.lock.release()


def test_head_end_waiting_written_with_done(rig, monkeypatch):
    """結束的那一刻 head_end 就要是 waiting（頁面看到結束時要知道還在等頭的結果，才會繼續問）。"""
    probe = DoneProbe(rig.app.navgo)
    monkeypatch.setattr(rig.app.navgo, "_lock", probe)
    ng(rig, "pose_home")
    ng(rig, "start", at=[1.0, 1.2], confirm=OK)
    wait_done(rig)
    assert probe.seen == [{"state": "waiting"}]


def test_prestart_failure_from_tapgo(rig):
    ng(rig, "pose_home")
    ng(rig, "start", at=[96.0, 1.0], confirm=OK)
    m = wait_done(rig)
    assert m["result"]["code"] == "busy" and m["accepted"] is None and m["error"] is None


def test_running_blocks_pose_and_home(rig):
    ng(rig, "pose_home")
    ng(rig, "start", at=[99.0, 1.0], confirm=OK)
    try:
        with pytest.raises(CommandError, match="任務進行中"):
            ng(rig, "pose_home")
        with pytest.raises(CommandError, match="點地圖出發的任務正在跑"):
            rig.app.command("homebase", {"op": "set", "at": [0.1, 2.0]})
        assert rig.app.state()["navgo"]["running"] is True
    finally:
        ng(rig, "stop")
        wait_done(rig)


def test_renew_superseded_keeps_mission(rig):
    ng(rig, "pose_home")
    ng(rig, "start", at=[99.0, 1.0], confirm=OK)
    end = time.monotonic() + 5
    while rig.app.navgo.status()["mission"]["stage"] != "running" and time.monotonic() < end:
        time.sleep(0.02)
    rig.fake.handle({"cmd": "look", "targets_deg": {"head_yaw": 10}, "hold_s": 30})
    end = time.monotonic() + 5
    while not rig.app.navgo.status()["mission"]["head_note"] and time.monotonic() < end:
        time.sleep(0.02)
    m = rig.app.navgo.status()["mission"]
    assert m["head_note"].startswith("頭正由操控頁的頭頸控制") and m["stage"] == "running" and not m["head_look"]
    ng(rig, "stop")
    wait_done(rig)


# ------------------------------------------------------------ 頭：行進中低頭看路、到了抬頭（A 線 #295；使用者 2026-12-21）
def look(rig, **kw):
    """模擬導航程式送看路請求（C 線之後的 runner；這裡由測試代送）。"""
    return rig.fake.handle({"cmd": "head-look", "source": "mission", **kw})


def start_running(rig, at=(99.0, 1.0)):
    ng(rig, "pose_home")
    ng(rig, "start", at=list(at), confirm=OK)
    wait_for(lambda: rig.app.navgo.status()["mission"]["stage"] == "running")


def test_nav_look_takes_head_and_renew_stops_quietly(rig):
    """導航在看路：續約拿到 superseded（owner nav_look）就停，不顯示「頭被接手」；控制台自己不送看路請求。"""
    start_running(rig)
    assert look(rig)["ok"]
    rig.run(0.3)
    wait_for(lambda: rig.app.navgo.status()["mission"]["head_look"])
    m = rig.app.navgo.status()["mission"]
    assert m["head_note"] is None and m["stage"] == "running"
    n = sum(1 for r in rig.sent if r["cmd"] == "rise")
    for _ in range(10):  # 之後不再續約
        look(rig)
        time.sleep(0.03)
    assert sum(1 for r in rig.sent if r["cmd"] == "rise") == n
    assert not any(r["cmd"] == "head-look" for r in rig.sent)  # 看路請求是導航程式送的，不是控制台
    st = rig.app.state()["tracks"]["head"]
    rig.t.tick(force=True)
    st = rig.app.state()["tracks"]["head"]
    assert st["owner"] == "nav_look" and st["look"]["requested"] and st["look"]["blocked"] is None
    ng(rig, "stop")
    wait_done(rig)


@pytest.mark.parametrize("setup, rise, veto", [
    (None, True, None),
    ({"cmd": "fake-power", "drive_v": 7.0}, False, "low_voltage"),
])
def test_head_end_after_mission(rig, setup, rise, veto):
    """結束後讀 look.last：一般結束抬回對話姿勢；行駛低電壓停車保持期間 duckd 不抬（原因照實給頁面）。"""
    start_running(rig)
    look(rig)
    rig.run(3.0, every=lambda i: look(rig))  # 低到看路姿勢
    assert abs(rig.fake.head_actual["head_pitch"] - (-38.0)) < 1
    if setup:
        assert rig.fake.handle({"cmd": "drive-start", "source": "mission"})["ok"]  # 假 tapgo 不開車：測試代開
        rig.fake.handle(setup)
        rig.run(1.0, every=lambda i: look(rig))  # 連續兩筆低電壓 → 停車
        assert rig.fake.lowv["hold_until"] is not None
    ng(rig, "stop")  # 導航程式結束：放開看路請求
    look(rig, release=True)
    wait_for(lambda: (rig.app.navgo.status()["mission"]["head_end"] or {}).get("state") == "done")
    he = rig.app.navgo.status()["mission"]["head_end"]
    assert he["rise"] is rise and he["rise_veto"] == veto
    if veto:
        assert "低電壓" in he["veto_text"]
        wait_event(rig, lambda e: "頭沒有抬回" in e["message"])
    else:
        rig.run(5.0)
        assert abs(rig.fake.head_actual["head_pitch"]) < 1  # 抬回對話姿勢（mock 的角度）


def test_no_look_request_means_head_stays_up(rig):
    """導航程式還沒送看路請求（C 線合併前）：頭整趟抬著、續約照送，head_end 是 none（頁面照實說，不寫死會低頭）。"""
    rig.app.navgo.head_end_wait_s = 0.3
    start_running(rig)
    time.sleep(0.2)
    m = rig.app.navgo.status()["mission"]
    assert not m["head_look"] and m["head_note"] is None
    ng(rig, "stop")
    wait_for(lambda: (rig.app.navgo.status()["mission"]["head_end"] or {}).get("state") == "none")


def test_old_duckd_without_look_skips_head_end(rig, monkeypatch):
    monkeypatch.setattr(rig.t, "head_status", lambda: {"owner": "conversation"})  # #295 之前：沒有 head.look
    start_running(rig)
    ng(rig, "stop")
    time.sleep(0.2)
    assert rig.app.navgo.status()["mission"]["head_end"] is None


def test_rise_and_power_texts():
    assert "設定頁" in rise_text({"ok": False, "reason": "auto_engage_off"})
    assert "接手失敗（busy）" in rise_text({"ok": False, "reason": "engage_failed:busy"})
    assert "導航任務正在看路" in rise_text({"ok": True, "reason": "superseded", "owner": "nav_look"})
    assert rise_text({"ok": True, "reason": "superseded", "owner": "gesture"}) == "頭正由手勢動作控制，沒有搶回來"
    assert veto_text("battery_critical").startswith("電池電壓危險") and "temp" in veto_text("head_block:temp")
    assert power_check({"filtered_v": 8.0, "filtered_v_age_s": 3.0, "throttled": 0})[0].startswith("讀不到夠新的")
    assert power_check({"filtered_v": 8.0, "filtered_v_age_s": 0.5, "throttled": 0})[0] is None


def test_start_voltage_comes_from_duckd_and_old_duckd_keeps_7_8():
    r = {"filtered_v": 7.1, "filtered_v_age_s": 0.5, "throttled": 0}
    why, view = power_check({**r, "start_min_v": 7.0})
    assert why is None and view["min_v"] == 7.0
    for old in ({}, {"start_min_v": None}, {"start_min_v": True}):
        why, view = power_check({**r, **old})
        assert "低於 7.8 V" in why and view["min_v"] == 7.8


def test_fake_duckd_low_voltage_stop(rig):
    """假 duckd 的行駛中低電壓停車（A 線 #288 的規則；電壓是 mock）：操控頁顯示原因，不是「被人接手」。"""
    rig.app.command("drive_torque", {"on": True})
    rig.app.command("drive", {"vx": 0.05, "yaw": 0.0})
    rig.fake.handle({"cmd": "fake-power", "drive_v": 7.0})
    rig.run(0.6)
    ds = rig.fake.handle({"cmd": "drive-status"})
    assert ds["last_stop"]["cause"] == "low_voltage" and ds["low_voltage"]["hold_remaining_s"] > 0
    assert ds["owner"] is None and any(f.startswith("low_voltage") for f in ds["fault"])
    r = rig.fake.handle({"cmd": "drive-start", "source": "mission"})
    assert r["reason"] == "low_voltage" and r["retry_after_s"] > 0
    rig.run(0.3)
    with pytest.raises(CommandError, match="驅動電壓太低"):
        rig.app.command("drive_torque", {"on": True})
    assert rig.app.state()["tracks"]["low_voltage"]["last_trip"]["threshold_v"] == 7.3
    rig.fake.handle({"cmd": "fake-power", "drive_v": 8.0})
    rig.run(10.5)
    assert rig.fake.handle({"cmd": "drive-start"})["ok"]


# ------------------------------------------------------------ 真的 duck_nav.tapgo（C 線）
REAL_TAPGO = REAL_NAV / "duck_nav" / "tapgo.py"


@pytest.mark.skipif(not REAL_TAPGO.exists(), reason="repo 的 navigation 還沒有 duck_nav/tapgo.py")
def test_real_tapgo_with_synthetic_map(tmp_path):
    pytest.importorskip("numpy")  # duck_nav 要 numpy；CI 的控制台工作沒裝，和 test_homebase 一樣略過（本機與導航的 CI 會跑）
    d = tempfile.mkdtemp(prefix="dk")  # unix socket 路徑不能太長
    fake = FakeDuckd()
    fake.serve_unix(Path(d) / "duckd.sock")
    fake.start()
    end = time.monotonic() + 5  # 假 duckd 的陀螺儀零偏要靜止約 1 s 才估好；之前 heading.ok 是 false，tapgo 記不了位置
    while not (fake.handle({"cmd": "drive-status"}).get("heading") or {}).get("ok") and time.monotonic() < end:
        time.sleep(0.05)
    copy = tmp_path / "home.duckmap.json"
    copy.write_bytes(SYNTHETIC_MAP.read_bytes())
    home = Homebase(copy, sys.executable, REAL_NAV, fixture=True, duckd_socket=str(Path(d) / "duckd.sock"))
    g = NavGo(home, tmp_path / "state", timeout=30.0, serve_timeout=30.0)
    try:
        p = g.call("pose", {})
        assert p["known"] is False and p["mock"] is True
        c = g.call("check", {"at": [1.0, 1.0]})
        assert c["ok"] is False and c["code"] == "pose_unknown"
        with pytest.raises(HomebaseError, match="起點"):  # 合成地圖本身沒有起點：要先放鴨子的家
            g.call("pose_home", {})
        assert home.call("set", [0.3, 2.2])["written"]
        w = g.call("pose_home", {})
        assert w["written"] and w["source"] == "home"
        assert os.stat(tmp_path / "state").st_mode & 0o777 == 0o700
        assert g.call("pose", {})["known"]
        start = w["pose"]
        c = g.call("check", {"at": [start[0] + 0.6, start[1]]})
        assert c["ok"] is True and c["path"] and c["predicted_sigma_m"] <= c["limit_sigma_m"], c.get("message")
        far = g.call("check", {"at": [5.5, 1.5]})
        assert far["ok"] is False and far["message"]
    finally:
        g.close()
        fake.close()
        shutil.rmtree(d, ignore_errors=True)


@pytest.mark.skipif(not (REAL_TAPGO.exists() and "def run_mission" in REAL_TAPGO.read_text(encoding="utf-8")),
                    reason="repo 的 duck_nav.tapgo 還沒有 run（C 線 #287）")
def test_real_tapgo_run_end_to_end(joints_file, config_file, tmp_path):  # noqa: F811
    """控制台的 start（抬頭、電壓檢查、續約）→ 真的 tapgo run → 假 duckd（mock，有迴圈與 unix socket）開到合成地圖上的點；
    再跑一趟中途按停止。路徑、里程都是假 duckd 模擬的，不代表實機。"""
    pytest.importorskip("numpy")
    from servo_console.handoff import duckd_request  # noqa: PLC0415

    d = tempfile.mkdtemp(prefix="dk")
    sock = str(Path(d) / "duckd.sock")
    fake = FakeDuckd()
    fake.serve_unix(sock)
    fake.start()
    end = time.monotonic() + 5
    while not (fake.handle({"cmd": "drive-status"}).get("heading") or {}).get("ok") and time.monotonic() < end:
        time.sleep(0.05)
    r = Rig(joints_file, config_file, tmp_path)
    r.t._request = lambda path, req, timeout: duckd_request(sock, req, timeout)  # 控制台改問有迴圈的假 duckd
    copy = tmp_path / "home.duckmap.json"
    copy.write_bytes(SYNTHETIC_MAP.read_bytes())
    home = Homebase(copy, sys.executable, REAL_NAV, fixture=True, duckd_socket=sock)
    g = NavGo(home, tmp_path / "state", timeout=30.0, serve_timeout=30.0, settle_s=0.2)
    g.tracks, g.log = r.t, r.app.controller.log
    try:
        assert home.call("set", [0.3, 2.2])["written"]
        start = g.call("pose_home", {})["pose"]
        goal = [start[0] + 0.5, start[1]]
        assert g.call("check", {"at": goal})["ok"]
        g.call("start", {"at": goal, "confirm": OK})
        end = time.monotonic() + 90
        while g.running():
            assert time.monotonic() < end, g.status()
            time.sleep(0.2)
        m = g.status()["mission"]
        assert m["error"] is None and m["result"]["ok"] is True, m["result"]
        assert m["head"]["reached"] is True and m["accepted"]["length_m"] > 0.3
        p = g.call("pose", {})
        assert p["known"] and p["source"] == "mission_end" and abs(p["pose"][0] - goal[0]) < 0.2
        # 第二趟：出發後按停止 → 停車、任務結束、位置照樣寫
        g.call("start", {"at": [start[0] + 1.2, start[1]], "confirm": OK})
        end = time.monotonic() + 30
        while (g.status()["mission"]["progress"] is None) and time.monotonic() < end:
            time.sleep(0.1)
        assert g.call("stop", {})["stopped"]
        assert not g.running()
        m = g.status()["mission"]
        assert m["result"] is not None and m["result"]["ok"] is False and m["stop_requested"] == "你按了停止"
    finally:
        g.close()
        home.close()
        fake.close()
        shutil.rmtree(d, ignore_errors=True)


# ------------------------------------------------------------ 任務執行緒的兜底（整合線 #292 審查）
def test_crash_before_departure_ends_mission(rig, monkeypatch):
    """出發前（抬頭）丟出沒預料到的例外：任務標成結束、寫原因，之後還能再出發、改位置。"""
    ng(rig, "pose_home")
    real = rig.t.rise
    monkeypatch.setattr(rig.t, "rise", lambda hold_s: (_ for _ in ()).throw(ValueError("壞掉的回覆")))
    ng(rig, "start", at=[1.0, 1.0], confirm=OK)
    m = wait_done(rig)
    assert m["error"] == "控制台內部錯誤（ValueError）；還沒開車" and m["accepted"] is None
    assert rig.app.navgo._proc is None and not rig.app.navgo.running()
    wait_event(rig, lambda e: e["level"] == "error" and "ValueError" in e["message"])
    monkeypatch.setattr(rig.t, "rise", real)
    assert ng(rig, "pose_home")["written"]  # 不再被「任務進行中」擋
    ng(rig, "start", at=[1.0, 1.0], confirm=OK)
    assert wait_done(rig)["result"]["ok"]


def test_crash_while_reading_stops_and_ends_child(rig, monkeypatch):
    """讀導航程式輸出時丟例外：先送操作者的 drive-stop、結束子行程、任務標成結束，之後還能再出發。"""
    import servo_console.navgo as navgo_mod  # noqa: PLC0415

    ng(rig, "pose_home")
    ng(rig, "start", at=[99.0, 1.0], confirm=OK)  # 假 tapgo：一直跑到 stdin 關掉
    end = time.monotonic() + 5
    while rig.app.navgo.status()["mission"]["progress"] is None and time.monotonic() < end:
        time.sleep(0.02)
    proc = rig.app.navgo._proc
    assert proc is not None and proc.poll() is None
    n = len(rig.sent)
    real = navgo_mod._json_obj

    def broken(raw):
        raise RuntimeError("讀取壞掉")

    monkeypatch.setattr(navgo_mod, "_json_obj", broken)
    m = wait_done(rig)
    assert m["error"] == "控制台內部錯誤（RuntimeError）；已送停止"
    stops = [r for r in rig.sent[n:] if r["cmd"] == "drive-stop"]
    assert stops and stops[0]["source"] == "operator"
    assert proc.poll() is not None and rig.app.navgo._proc is None
    monkeypatch.setattr(navgo_mod, "_json_obj", real)
    ng(rig, "start", at=[1.0, 1.0], confirm=OK)
    assert wait_done(rig)["result"]["ok"]
