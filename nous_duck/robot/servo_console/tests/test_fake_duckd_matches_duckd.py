"""假 duckd（fake_duckd.py，mock）的回覆欄位要和真的 duckd 一樣（ADR-0028 §5 第 6 項）。

導航執行器（duck_nav/runner.py）和控制台都拿假 duckd 當閉迴路測試的對手，欄位越像真的越好。
這裡直接 import 真的 duckd 程式（`duckd/tracks.py` 的 TrackDrive、`duckd/imu.py` 的 DuckdImu，都用模擬匯流排／假 BNO055，
不開硬體）取欄位名稱來比，duckd 加了欄位、假 duckd 沒跟上，這裡會失敗。驗證層級：單元測試。
"""
from __future__ import annotations

import math
import sys
import threading
from pathlib import Path

import pytest

ROBOT = Path(__file__).resolve().parents[2]
for p in (ROBOT / "duckd", ROBOT / "servo_console", ROBOT / "tracks"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from duckd.dock_plug import DockPlug  # noqa: E402
from duckd.imu import DuckdImu  # noqa: E402
from duckd.light import Light, MockPin  # noqa: E402
from duckd.localctl import light_command  # noqa: E402
from duckd.tracks import TrackDrive  # noqa: E402
from servo_console.bus import MockBus  # noqa: E402
from servo_console.fake_duckd import IMU_STALE_S, MOCK_CAL, FakeDuckd  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class TinyBno:
    """假 BNO055（fixture）：只給 DuckdImu 讀得到的屬性。"""
    gyro = (0.0, 0.0, 0.01)
    euler = (10.0, 0.0, 0.0)
    acceleration = (0.0, 0.0, 9.8)
    calibration_status = (0, 3, 1, 0)
    temperature = 30


def real_drive_status() -> dict:
    bus = MockBus([40, 41])
    bus.open()
    bus._wheel_init()
    bus.mode.update({40: 1, 41: 1})
    td = TrackDrive(lambda: (threading.Lock(), bus), calibration=MOCK_CAL)
    return {"ok": True, **td.snapshot(100.0)}


def real_imu_status(fresh: bool) -> dict:
    clock = Clock()
    imu = DuckdImu(opener=lambda: (TinyBno(), lambda: None, "fixture"), calibration_path=Path("/nonexistent/imu.json"),
                   clock=clock, start_thread=False)
    for _ in range(12):
        clock.t += 0.02
        imu.gyro.sample_once()
    if not fresh:
        clock.t += 2.0
    return imu.status(clock.t, {"bias_ready": True})


def fake_rig():
    clock = Clock()
    fake = FakeDuckd(expressions=[], clock=clock)

    def run(seconds, every=None):
        for i in range(int(round(seconds / 0.05))):
            clock.t += 0.05
            fake.step(clock.t)
            if every:
                every(i)
    run(1.5)  # 靜止 > 1 s：零偏估好
    return fake, clock, run


def test_drive_status_has_every_real_field():
    real = real_drive_status()
    fake, _, _ = fake_rig()
    got = fake.handle({"cmd": "drive-status"})
    missing = set(real) - set(got)
    assert not missing, f"真 duckd 有、假 duckd 沒有：{sorted(missing)}"
    for k in ("limits", "odometry", "drive", "ids"):
        assert set(got[k]) == set(real[k]), k
    assert got["mock"] is True  # 假的要自己標


def test_imu_status_shape_matches_real():
    fake, clock, run = fake_rig()
    ok_real, ok_fake = real_imu_status(True), fake.handle({"cmd": "imu-status"})
    assert ok_real["ok"] and ok_fake["ok"]
    assert set(ok_fake) - {"mock"} == set(ok_real), (sorted(set(ok_fake) ^ set(ok_real)))
    fake.gyro.dead = True
    run(IMU_STALE_S + 0.2)
    stale_real, stale_fake = real_imu_status(False), fake.handle({"cmd": "imu-status"})
    assert not stale_real["ok"] and not stale_fake["ok"]
    assert set(stale_fake) - {"mock"} == set(stale_real)
    assert stale_fake["age_s"] > IMU_STALE_S and "過期" in stale_fake["error"]


def test_odometry_counts_chain_and_turns_with_gyro():
    fake, clock, run = fake_rig()
    assert fake.handle({"cmd": "drive-start"})["ok"]
    cmd = lambda i: i % 4 == 0 and fake.handle({"cmd": "drive-cmd", "vx": 0.08, "vy": 0, "yaw": 0.0, "duration": 0.5})  # noqa: E731
    run(3.0, cmd)
    od = fake.handle({"cmd": "drive-status"})["odometry"]
    assert od["yaw_source"] == "gyro" and od["yaw_reliable"]
    assert 0.15 < od["distance_m"] < 0.25 and od["x_m"] > 0.15 and abs(od["y_m"]) < 0.02
    # 讀值時間（和 duckd 一樣）：最後一次更新里程的時間＋距今秒數，和 heading.t 同一個時鐘
    st = fake.handle({"cmd": "drive-status"})
    assert st["odometry"]["t"] is not None and 0 <= st["odometry"]["age_s"] < 0.2
    assert abs(st["odometry"]["t"] - st["heading"]["t"]) < 0.5
    turn = lambda i: i % 4 == 0 and fake.handle({"cmd": "drive-cmd", "vx": 0, "vy": 0, "yaw": 0.4, "duration": 0.5})  # noqa: E731
    run(2.0, turn)
    st = fake.handle({"cmd": "drive-status"})
    # 轉角用陀螺儀（有效比例 0.61 的模擬），和航向一致，不是鏈輪左右差
    assert math.degrees(st["odometry"]["theta_rad"]) == pytest.approx(st["heading"]["yaw_deg"], abs=2.0)


def test_last_is_the_drive_output_not_the_request():
    """last.cmd 和真 duckd 一樣：斜坡、內迴路之後給運動學的 vx、yaw（不是客戶端送的值）。"""
    fake, clock, run = fake_rig()
    fake.handle({"cmd": "drive-start"})
    turn = lambda i: i % 4 == 0 and fake.handle({"cmd": "drive-cmd", "vx": 0, "vy": 0, "yaw": 0.3, "duration": 0.5})  # noqa: E731
    run(3.0, turn)
    st = fake.handle({"cmd": "drive-status"})
    assert st["applied"]["yaw"] == pytest.approx(0.3, abs=1e-3)
    assert st["last"]["cmd"][1] > 0.4  # 有效比例 0.61：內迴路給輪子的轉速比要求大
    assert set(st["last"]) == {"t", "cmd", "tracks_mps", "steps", "clamped", "deadman"}


def test_torque_off_reason_reported():
    fake, clock, run = fake_rig()
    fake.handle({"cmd": "drive-start"})
    run(10.5)  # 停著超過 10 s：關扭力
    st = fake.handle({"cmd": "drive-status"})
    assert st["state"] == "off" and "10" in st["torque_off"]["why"] and st["torque_off"]["confirmed"]


def test_interface_used_by_navigation_tests_is_kept():
    """duck_nav 的閉迴路測試（#254）用到的介面。"""
    fake, clock, _ = fake_rig()
    assert callable(fake.handle) and callable(fake.step) and callable(fake.serve_unix) and callable(fake.close)
    assert hasattr(fake.gyro, "true_yaw") and hasattr(fake.gyro, "dead")
    assert hasattr(fake.core, "last_out") and hasattr(fake.core.drive, "left") and hasattr(fake.core.drive, "right")


# ---------------------------------------------------------------- 開車擁有權（ADR-0028 §2.3 第 3 點、§5 第 7 項）
def real_drive():
    """真的 TrackDrive（duckd #258），MockBus＋和假 duckd 同一種模擬陀螺儀（mock）。"""
    from duck_tracks.imu_calibration import ImuCalibration, ImuCalibrationStatus  # noqa: PLC0415
    from servo_console.fake_duckd import LOOP_S, SimGyro  # noqa: PLC0415

    bus = MockBus([40, 41])
    bus.open()
    bus._wheel_init()
    bus.mode.update({40: 1, 41: 1})
    bus.drive_dt = LOOP_S
    td = TrackDrive(lambda: (threading.Lock(), bus), calibration=MOCK_CAL)
    td.core.set_heading(SimGyro(td.core, bus), calibration=ImuCalibrationStatus("mock", ImuCalibration(1.0, "mock")),
                        required=True)
    return td


def real_handle(td, req: dict, now: float) -> dict:
    """照 duckd/localctl.py 的 drive-* 分派（沒有 estop／借匯流排那幾行：這串指令用不到）。"""
    cmd, source = req["cmd"], req.get("source", "operator")
    if cmd == "drive-status":
        return {"ok": True, **td.snapshot(now)}
    if cmd == "drive-stop":
        return td.stop(now, "test", source=source)
    if cmd == "drive-start":
        return td.start(now, source=source)
    if cmd == "drive-turn":
        return td.turn(req.get("deg"), req.get("turn_id"), req.get("duration", 0.5), req.get("max_yaw"), now, source=source)
    vals = [float(req.get(k, 0.0)) for k in ("vx", "vy", "yaw")] + [float(req.get("duration", 1.0))]
    return td.command(*vals, now, source=source)


def essence(rep: dict) -> dict:
    """要一樣的部分：ok、reason、擁有者的來源與 turn_id、轉向結果、被搶的計數與最後一次。"""
    owner, turn, lp, ls = rep.get("owner"), rep.get("turn"), rep.get("last_preempted"), rep.get("last_stop")
    out = {"ok": rep.get("ok"), "reason": rep.get("reason"), "already": rep.get("already"),
           "owner": None if owner is None else (owner["source"], owner.get("turn_id"), owner.get("hold")),
           "turn": None if turn is None else (turn.get("turn_id"), turn.get("active"), turn.get("result"))}
    if "preempted_count" in rep:
        out.update(state=rep.get("state"), preempted_count=rep["preempted_count"],
                   last_preempted=None if lp is None else (lp["source"], lp["by"]),
                   last_stop=None if ls is None else ls["source"])
    return out


# (要等幾秒再送, 指令)
SCRIPT = [
    (0.0, {"cmd": "drive-start"}),
    (0.0, {"cmd": "drive-start", "source": "mission"}),  # ready 時：ok＋already
    (0.0, {"cmd": "drive-cmd", "vx": 0.06, "yaw": 0.0, "duration": 0.5, "source": "mission"}),
    (0.1, {"cmd": "drive-cmd", "vx": 0.06, "yaw": 0.0, "duration": 0.5, "source": "mission"}),  # 同一來源續送
    (0.1, {"cmd": "drive-status"}),
    (0.0, {"cmd": "drive-cmd", "vx": 0.0, "yaw": 0.2, "duration": 0.5, "source": "operator"}),  # 人接手
    (0.05, {"cmd": "drive-cmd", "vx": 0.06, "yaw": 0.0, "duration": 0.5, "source": "mission"}),  # preempted
    (0.0, {"cmd": "drive-stop", "source": "mission"}),  # 導航的停止停不掉人的操作
    (0.0, {"cmd": "drive-status"}),
    (1.1, {"cmd": "drive-status"}),  # 租約到期：沒有擁有者
    (0.0, {"cmd": "drive-turn", "deg": 60, "turn_id": "nav-0", "duration": 0.3, "source": "mission"}),
    (0.6, {"cmd": "drive-status"}),  # 心跳斷了：轉向結束
    (0.0, {"cmd": "drive-turn", "deg": 60, "turn_id": "nav-0", "duration": 0.3, "source": "mission"}),  # 只回結果
    (1.0, {"cmd": "drive-status"}),
    (0.0, {"cmd": "drive-turn", "deg": 90, "turn_id": "nav-1", "duration": 0.5, "source": "mission"}),
    (0.3, {"cmd": "drive-turn", "deg": 90, "turn_id": "nav-1", "duration": 0.5, "source": "mission"}),  # 心跳
    (0.1, {"cmd": "drive-cmd", "vx": 0.0, "yaw": 0.0, "duration": 0.5}),  # 沒帶 source＝operator：接手轉向
    (0.0, {"cmd": "drive-status"}),  # turn.result preempted
    (0.05, {"cmd": "drive-turn", "deg": 90, "turn_id": "nav-1", "duration": 0.5, "source": "mission"}),  # 搶不回來
    (0.0, {"cmd": "drive-turn", "deg": 45, "turn_id": "op-1", "duration": 0.5, "source": "operator"}),
    (0.2, {"cmd": "drive-turn", "deg": 45, "turn_id": "op-1", "duration": 0.5}),  # 舊客戶端心跳沒帶 source
    (0.0, {"cmd": "drive-cmd", "vx": 0.06, "yaw": 0.0, "duration": 0.5, "source": "mission"}),  # 人在轉：preempted
    (0.0, {"cmd": "drive-turn", "deg": -30, "turn_id": "nav-2", "duration": 0.5, "source": "mission"}),  # preempted
    (0.0, {"cmd": "drive-cmd", "vx": 0.06, "yaw": 0.0, "duration": 0.5, "source": "nav"}),  # 不認得的來源
    (0.0, {"cmd": "drive-cmd", "vx": 0.1, "yaw": 0.0, "duration": 0.5}),  # 人開快一點：停的時候要減速一段時間
    (0.4, {"cmd": "drive-cmd", "vx": 0.1, "yaw": 0.0, "duration": 0.5}),
    (0.4, {"cmd": "drive-cmd", "vx": 0.1, "yaw": 0.0, "duration": 0.5}),
    (0.0, {"cmd": "drive-stop"}),  # 人的停止一律有效，擁有權留在人身上（保留期，duckd #263）
    (0.0, {"cmd": "drive-status"}),
    # 人停車後的保留期：導航不能重新開，收尾的停止照樣成功
    (0.0, {"cmd": "drive-start", "source": "mission"}),  # preempted
    (0.0, {"cmd": "drive-cmd", "vx": 0.06, "yaw": 0.0, "duration": 0.5, "source": "mission"}),  # 先看擁有權：preempted
    (0.0, {"cmd": "drive-turn", "deg": 30, "turn_id": "nav-3", "duration": 0.5, "source": "mission"}),  # preempted
    (0.0, {"cmd": "drive-stop", "source": "mission"}),  # 收尾的停止：ok，不算被搶
    (2.0, {"cmd": "drive-status"}),  # 已經停穩關扭力：保留期從那一刻重算，還在
    (0.0, {"cmd": "drive-start", "source": "mission"}),  # preempted
    # 停止後 3.1 s：車在停止後 0.15 s 停穩關扭力（減速度 1.0 m/s²），保留期從那一刻重算到 3.15 s，所以還在；
    # 沒有重算的話 3.0 s 就到期（時鐘是確定的，每拍 0.05 s）
    (1.1, {"cmd": "drive-status"}),
    (2.4, {"cmd": "drive-status"}),  # 保留期過了
    (0.0, {"cmd": "drive-cmd", "vx": 0.06, "yaw": 0.0, "duration": 0.5, "source": "mission"}),  # off：not_ready
    (0.0, {"cmd": "drive-start", "source": "mission"}),  # 可以開了
    (0.0, {"cmd": "drive-stop", "source": "mission"}),  # 導航自己的停止：沒有保留期
    (0.0, {"cmd": "drive-status"}),
]


def test_arbitration_matches_real_duckd_for_the_same_commands():
    """同一串指令、同一個時鐘，分別餵真的 TrackDrive 和假 duckd：ok／reason／owner／turn.result／計數都要一樣。"""
    fake, clock, run = fake_rig()
    td = real_drive()
    t_real = 100.0  # fake_rig 的時鐘從 100 開始
    for _ in range(30):  # 真的那台也先靜止 1.5 s 估零偏（和 fake_rig 一樣）
        t_real += 0.05
        td.step(t_real)
    assert abs(t_real - clock.t) < 1e-9

    def advance(seconds):
        for _ in range(int(round(seconds / 0.05))):
            clock.t += 0.05
            fake.step(clock.t)
            td.step(clock.t)

    seen = []
    for wait, req in SCRIPT:
        advance(wait)
        a, b = essence(real_handle(td, req, clock.t)), essence(fake.handle(req))
        assert a == b, f"{req} → 真 duckd {a}，假 duckd {b}"
        seen.append(a)
    # 這串指令真的走過各種情況（不是兩邊都一直回錯誤）
    reasons = [s["reason"] for s in seen]
    assert reasons.count("preempted") == 8 and "invalid" in reasons and "not_ready" in reasons
    assert any(s["turn"] and s["turn"][2] == "preempted" for s in seen)
    assert any(s["turn"] and s["turn"][0] == "nav-0" and s["turn"][2] not in (None, "preempted") for s in seen)
    assert seen[1]["already"] is True
    held = [s for s in seen if s["owner"] and s["owner"][2] == "stop"]
    assert held and all(s["owner"][0] == "operator" for s in held)
    assert any(s.get("state") == "off" and s["owner"] and s["owner"][2] == "stop" for s in seen)  # 停穩後保留期還在
    assert SCRIPT[-6][0] == 1.1 and seen[-6]["owner"] == ("operator", None, "stop")  # 停止後 3.1 s 還在：證明是從停穩關扭力那一刻重算
    assert seen[-1]["owner"] is None and seen[-1]["last_stop"] == "mission" and seen[-1]["preempted_count"] == 0


def test_fake_mission_drives_as_mission_and_yields_to_operator():
    """模擬導航（mock）：用 source mission 開車；人一接手就結束任務、不搶回來。"""
    fake, clock, run = fake_rig()
    r = fake.handle({"cmd": "fake-mission", "action": "start", "vx": 0.05, "yaw": 0.1, "seconds": 20})
    assert r["ok"] and r["mock"] and r["mission"]["running"]
    run(1.0)
    st = fake.handle({"cmd": "drive-status"})
    assert st["owner"]["source"] == "mission" and st["mock_mission"]["running"]
    assert st["vx_requested"] == 0.05
    assert fake.handle({"cmd": "drive-cmd", "vx": 0.0, "yaw": 0.0, "duration": 0.5, "source": "operator"})["ok"]
    run(0.5)
    st = fake.handle({"cmd": "drive-status"})
    assert st["owner"]["source"] == "operator"
    assert st["mock_mission"]["running"] is False and st["mock_mission"]["last"]["result"] == "preempted"
    assert st["last_preempted"] == {"source": "mission", "by": "operator", "t": st["last_preempted"]["t"]}
    run(2.0)
    assert fake.handle({"cmd": "drive-status"})["owner"] is None  # 任務結束了，沒有再搶回來


def test_fake_mission_repeats_and_its_stop_does_not_stop_the_operator():
    fake, clock, run = fake_rig()
    assert fake.handle({"cmd": "fake-mission", "action": "start", "seconds": 1.0, "repeat_s": 1.0, "delay_s": 0.5})["ok"]
    run(1.0)
    assert fake.handle({"cmd": "drive-status"})["owner"]["source"] == "mission"
    run(1.2)  # 任務時間到：送 mission 的 drive-stop，車停
    st = fake.handle({"cmd": "drive-status"})
    assert st["mock_mission"]["last"]["result"] == "done" and st["state"] in ("stopping", "off")
    run(0.6)  # 結束後 1 s 再來一次（時間軸：0.5 開始、1.5 結束、2.5 再開始）
    assert fake.handle({"cmd": "drive-status"})["mock_mission"]["running"]
    assert fake.handle({"cmd": "fake-mission", "action": "stop"})["mission"]["running"] is False
    assert fake.handle({"cmd": "fake-mission", "action": "jump"})["reason"] == "invalid"


# ------------------------------------------------------------ 看路請求 head-look（A 線 #295；ADR-0029 §2.1）
def _duckd_harness():
    """載入真的 duckd 的測試工具（duckd/tests/conftest.py 的 make_harness；MockBody，不開硬體）。"""
    import importlib.util  # noqa: PLC0415

    spec = importlib.util.spec_from_file_location("duckd_tests_conftest", ROBOT / "duckd" / "tests" / "conftest.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.make_harness()


def test_head_look_fields_match_real_duckd():
    """假 duckd 的看路請求：回覆、status head.look、look.last、rise 的 superseded 欄位和真的 duckd 一樣。"""
    pytest.importorskip("jsonschema")  # 真的 duckd 的 protocol 要用；CI 的控制台工作沒裝就略過
    h = _duckd_harness()
    real_look = h.core.local_head_look(h.t)
    h.run(0.5)
    real_rise = h.core.local_rise(h.t, auto=True, hold_s=30.0)
    real_view = h.core.head_view(h.t)
    h.core.local_head_look(h.t, release=True)
    real_last = h.core.head_view(h.t)["look"]["last"]

    clock = Clock()
    fake = FakeDuckd(clock=clock)
    fake.handle({"cmd": "engage"})
    fake_look = fake.handle({"cmd": "head-look", "source": "mission", "ttl_s": 1.0})
    clock.t += 0.5
    fake.step(clock.t)
    fake_rise = fake.handle({"cmd": "rise", "auto": True, "hold_s": 30.0})
    fake_view = fake.handle({"cmd": "status"})["head"]
    fake.handle({"cmd": "head-look", "source": "mission", "release": True})
    fake_last = fake.handle({"cmd": "status"})["head"]["look"]["last"]

    assert set(real_look) <= set(fake_look) and set(real_look["look"]) == set(fake_look["look"])
    assert real_rise["reason"] == fake_rise["reason"] == "superseded" and real_rise["owner"] == fake_rise["owner"] == "nav_look"
    assert real_view["owner"] == fake_view["owner"] == "nav_look"
    assert set(real_view["look"]) == set(fake_view["look"])
    assert set(real_last) == set(fake_last) and real_last["why"] == fake_last["why"] == "release"


def test_awake_fields_match_real_duckd():
    """假 duckd 的 status `awake`（A 線 #301，ADR-0031）欄位和真的 duckd 的 awake_view 一樣。"""
    pytest.importorskip("jsonschema")  # 真的 duckd 的 protocol 要用；CI 的控制台工作沒裝就略過
    h = _duckd_harness()
    real = h.core.awake_view(h.t)
    fake = FakeDuckd(clock=Clock()).handle({"cmd": "status"})["awake"]
    assert set(real) <= set(fake) and set(fake) - set(real) == {"mock"}
    assert set(real["glance"]) == set(fake["glance"]) and set(real["glance"]["now_deg"]) == set(fake["glance"]["now_deg"])
    assert set(real["all_day"]) == set(fake["all_day"])
    assert set(real["rest_guard"]) == set(fake["rest_guard"]) and set(real["rest_guard"]["blocked"]) == set(fake["rest_guard"]["blocked"])
    assert real["docked_charging"] is None and fake["docked_charging"] is None
    assert real["window"] == fake["window"] == ["06:00", "23:00"]


def test_battery_alert_fields_match_real_duckd():
    """假 duckd 的 status `battery_alert` 欄位和真的 duckd（localctl：battery.status＋alerts）一樣，預設門檻也一樣。"""
    pytest.importorskip("jsonschema")  # 真的 duckd 的 protocol 要用；CI 的控制台工作沒裝就略過
    h = _duckd_harness()
    real = {**h.core.battery.status(h.t), "alerts": 0}
    fake = FakeDuckd(clock=Clock()).handle({"cmd": "status"})["battery_alert"]
    assert set(fake) - set(real) == {"mock"} and set(real) <= set(fake)
    assert fake["warn_v"] == real["warn_v"] == 7.2 and fake["refuse_v"] == real["refuse_v"]


def test_dock_power_report_is_settable_and_marked_mock():
    """充電座插座的報告（ADR-0033 §10 第 10 項）：預設沒收過，測試設了就照樣給，標 mock。"""
    fake, _, _ = fake_rig()
    assert fake.handle({"cmd": "drive-status"})["dock_power"] is None
    fake.dock_power = {"state": "drawing", "watts": 13.0, "usable": True, "usable_why": None, "oldest_age_s": 3.0}
    got = fake.handle({"cmd": "drive-status"})["dock_power"]
    assert got["mock"] is True and got["state"] == "drawing" and got["oldest_age_s"] == 3.0


def test_battery_charging_fields_match_real_duckd():
    """`state.battery` 的充電欄位（控制台的充電紀錄讀這裡）和真的 duckd 的 dock_plug 一樣，沒報告、有報告都比。"""
    real, fake = DockPlug(), FakeDuckd(clock=Clock())
    assert real.battery_fields(0.0) == fake.handle({"cmd": "status"})["state"]["battery"]
    real.receive({"state": "drawing", "watts": 12.0, "plug_on": True, "source": "lan", "valid_s": 90, "reading_age_s": 2.0}, 0.0)
    fake.handle({"cmd": "fake-power", "plug_w": 12.0})
    a, b = real.battery_fields(1.0), fake.handle({"cmd": "status"})["state"]["battery"]
    assert set(a) == set(b) and set(b["dock_power"]) - set(a["dock_power"]) == {"mock"} and set(a["dock_power"]) <= set(b["dock_power"])


def test_light_replies_match():
    """鴨子燈：同一串指令餵真的 `light_command`（duckd 的 MockPin）和假 duckd，回覆要一模一樣。"""
    fake, _, _ = fake_rig()
    reqs = [None, True, True, False, "on", None]

    def ask(on):
        return fake.handle({"cmd": "light", **({} if on is None else {"on": on})})
    assert [ask(on) for on in reqs] == [light_command(None, on) for on in reqs]  # 沒啟用
    assert fake.handle({"cmd": "status"})["light"] is None
    real = Light(16, MockPin)
    real.open()
    fake.handle({"cmd": "fake-light", "enabled": True})
    for on in reqs:
        assert ask(on) == light_command(real, on), on
    assert fake.handle({"cmd": "status"})["light"] == real.view()


@pytest.mark.parametrize("fault", ["open", "write", "mismatch"])
def test_light_faults_match(fault):
    class Bad(MockPin):
        def __init__(self, pin):
            if fault == "open":
                raise OSError("fixture")
            super().__init__(pin)

        def write(self, on):
            if fault == "write":
                raise OSError("fixture")

    fake, _, _ = fake_rig()
    fake.handle({"cmd": "fake-light", "enabled": True, "fault": fault})
    real = Light(16, Bad)
    real.open()
    a, b = fake.handle({"cmd": "light", "on": True}), light_command(real, True)
    assert set(a) == set(b) and (a["ok"], a["cause"]) == (b["ok"], b["cause"])
    assert set(a["light"]) == set(b["light"])
    for k in ("on", "mock", "status"):
        assert a["light"][k] == b["light"][k], k
