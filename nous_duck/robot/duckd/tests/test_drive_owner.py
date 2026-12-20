"""開車指令的來源與優先序（ADR-0028 §2.3、§5 第 1 項，A 線 2026-12-19）。

規則（「人優先、導航讓」是 ADR-0028 §6 第 2 項，使用者 2026-12-20 已確認）：
- source：operator（控制台、duckd-ctl）＞ mission（導航）；沒帶當 operator（舊客戶端照舊）。
- 擁有權到指令期限後再留 0.5 s；轉向進行中一直屬於發起的來源。
- 低優先來源碰到高優先擁有者：drive-cmd／drive-turn／drive-stop 回 reason preempted，沒有效果。
- 高優先接手低優先：低優先的轉向以 preempted 結束；之後低優先的指令回 preempted，直到擁有權到期。
- 人（operator）的 drive-stop：之後保留 STOP_HOLD_S（停穩關扭力後重算）的 operator 擁有權，
  這段時間導航的 drive-start／drive-cmd／drive-turn 回 preempted；導航收尾的 drive-stop 照樣成功。
- drive-start 也帶 source、檢查擁有權。
- 緊急停止不看來源。drive-status 的 last_stop {source, why, t} 記上一次停止是誰、為什麼。

驗證層級：單元測試（SpyBus、假陀螺儀，mock）。
"""
from conftest import make_harness
from test_tracks import DRIVE_IDS
from test_tracks_heading import rig, run, started
from test_tracks import DT

from duckd.localctl import handle
from duckd.tracks import LEASE_GRACE_S, STOP_HOLD_S
from servo_console.body_profile import load_body_profile


def test_legacy_client_without_source_is_operator(tmp_path):
    t, bus, g, now = started(tmp_path)
    r = t.command(0.05, 0.0, 0.0, 0.5, now)
    assert r["ok"] and r["owner"]["source"] == "operator"
    assert t.snapshot(now)["owner"]["until_s"] == 0.5 + LEASE_GRACE_S


def test_mission_drives_until_operator_takes_over(tmp_path):
    t, bus, g, now = started(tmp_path)
    assert t.command(0.08, 0.0, 0.0, 0.3, now, source="mission")["ok"]
    now = run(t, now, 0.1)
    assert t.command(0.08, 0.0, 0.0, 0.3, now, source="mission")["ok"]  # 同一來源續送
    # 人接手（例如控制台按停或推搖桿）
    r = t.command(0.0, 0.0, 0.2, 0.5, now, source="operator")
    assert r["ok"] and r["owner"]["source"] == "operator"
    now = run(t, now, 0.05)
    r = t.command(0.08, 0.0, 0.0, 0.3, now, source="mission")
    assert not r["ok"] and r["reason"] == "preempted" and r["owner"]["source"] == "operator"
    assert t.core.vx_requested == 0.0  # 導航那筆沒有效果
    # 導航結束任務送的停止也不能停掉人的操作
    r = t.stop(now, "nav done", source="mission")
    assert r["reason"] == "preempted" and t.state == "ready"
    st = t.snapshot(now)
    assert st["preempted_count"] == 2 and st["last_preempted"]["by"] == "operator"
    # 人不再送：擁有權到期後導航可以再取得（導航收到 preempted 時本來就該結束任務，ADR-0028 §2.3）
    now = run(t, now, 0.5 + LEASE_GRACE_S + 0.05)
    assert t.snapshot(now)["owner"] is None
    assert t.command(0.05, 0.0, 0.0, 0.3, now, source="mission")["ok"]


def test_operator_takes_over_mission_turn(tmp_path):
    t, bus, g, now = started(tmp_path)
    assert t.turn(90, "nav-1", 0.5, None, now, source="mission")["ok"]
    now = run(t, now, 0.3)
    assert t.command(0.0, 0.0, 0.0, 0.5, now, source="operator")["ok"]
    assert t.snapshot(now)["turn"]["result"] == "preempted"
    hb = t.turn(90, "nav-1", 0.5, None, now, source="mission")  # 導航的心跳不能把轉向搶回來
    assert hb["ok"] and hb["turn"]["result"] == "preempted" and not t.core.turn.active


def test_mission_cannot_take_over_operator_turn(tmp_path):
    t, bus, g, now = started(tmp_path)
    assert t.turn(90, "op-1", 0.5, None, now, source="operator")["ok"]
    for _ in range(6):  # 舊客戶端（duckd-ctl 舊版、控制台）的心跳：沒帶 source
        now = run(t, now, 0.15)
        assert t.turn(90, "op-1", 0.5, None, now)["ok"]
    r = t.command(0.1, 0.0, 0.0, 0.3, now, source="mission")
    assert r["reason"] == "preempted" and t.core.turn.active
    r = t.turn(-45, "nav-2", 0.5, None, now, source="mission")
    assert r["reason"] == "preempted"


def test_operator_stop_always_works(tmp_path):
    t, bus, g, now = started(tmp_path)
    assert t.command(0.08, 0.0, 0.0, 0.3, now, source="mission")["ok"]
    r = t.stop(now, "console stop")  # 沒帶 source＝operator
    st = t.snapshot(now)
    assert r["ok"] and t.state == "stopping" and st["owner"]["source"] == "operator" and st["owner"]["hold"] == "stop"
    assert st["last_stop"] == {"source": "operator", "why": "console stop", "t": round(now, 3)}
    now = run(t, now, 1.5)
    assert t.state == "off" and not any(bus.torque[i] for i in DRIVE_IDS)


def _mission_driving_then_operator_stop(tmp_path):
    t, bus, g, now = started(tmp_path)
    assert t.command(0.08, 0.0, 0.0, 0.5, now, source="mission")["ok"]
    now = run(t, now, 0.3)
    assert t.stop(now, "console stop", source="operator")["ok"]
    stop_t = now
    off_t = None
    for _ in range(200):  # 等停穩關扭力
        now = run(t, now, DT)
        if t.state == "off":
            off_t = now
            break
    assert off_t is not None and not any(bus.torque[i] for i in DRIVE_IDS)
    return t, bus, now, stop_t, off_t



def test_mission_cannot_restart_during_operator_stop_hold(tmp_path):
    t, bus, now, stop_t, off_t = _mission_driving_then_operator_stop(tmp_path)
    # 保留期從關扭力那一刻重算
    assert abs(t.snapshot(now)["owner"]["until_s"] - (off_t + STOP_HOLD_S - now)) < 1e-3
    n0 = t.preempted_count
    r = t.start(now, source="mission")
    assert not r["ok"] and r["reason"] == "preempted" and r["owner"]["hold"] == "stop"
    assert t.state == "off" and not any(bus.torque[i] for i in DRIVE_IDS)  # 沒有重新開扭力
    r = t.command(0.08, 0.0, 0.0, 0.5, now, source="mission")
    assert not r["ok"] and r["reason"] == "preempted"
    assert t.turn(30, "m1", 0.5, None, now, source="mission")["reason"] == "preempted"
    # 導航收尾送的停止照樣成功，不動保留期
    r = t.stop(now, "nav end", source="mission")
    assert r["ok"] and r["owner"]["source"] == "operator"
    assert t.preempted_count == n0 + 3  # start、cmd、turn；收尾的停止不算
    assert t.last_stop["source"] == "operator"
    # 保留期快到之前還是不行
    now = off_t + STOP_HOLD_S - 0.05
    assert t.start(now, source="mission")["reason"] == "preempted"
    assert t.state == "off"
    # 保留期過了：導航才能再 start
    now = off_t + STOP_HOLD_S + 0.05
    assert t.snapshot(now)["owner"] is None
    assert t.start(now, source="mission")["ok"] and t.state == "ready"
    assert t.command(0.05, 0.0, 0.0, 0.3, now, source="mission")["ok"]


def test_operator_can_restart_during_own_hold(tmp_path):
    t, bus, now, stop_t, off_t = _mission_driving_then_operator_stop(tmp_path)
    assert t.start(now)["ok"] and t.state == "ready"  # 人自己的指令不受保留期影響
    r = t.command(0.05, 0.0, 0.0, 0.3, now)
    assert r["ok"] and r["owner"]["source"] == "operator" and r["owner"]["hold"] is None


def test_mission_start_preempted_while_operator_drives(tmp_path):
    t, bus, g, now = started(tmp_path)
    assert t.command(0.05, 0.0, 0.0, 0.5, now, source="operator")["ok"]
    r = t.start(now, source="mission")
    assert not r["ok"] and r["reason"] == "preempted"
    assert t.state == "ready"


def test_mission_stop_has_no_hold(tmp_path):
    t, bus, g, now = started(tmp_path)
    assert t.command(0.05, 0.0, 0.0, 0.5, now, source="mission")["ok"]
    assert t.stop(now, "nav done", source="mission")["ok"]
    assert t.snapshot(now)["owner"] is None and t.last_stop["source"] == "mission"


def test_start_when_ready_is_ok_and_bad_source_refused(tmp_path):
    t, bus, g, now = started(tmp_path)
    r = t.start(now)
    assert r["ok"] and r["already"] is True
    assert t.command(0.05, 0.0, 0.0, 0.3, now, source="nav")["reason"] == "invalid"
    assert t.turn(10, "x", 0.5, None, now, source=None)["reason"] == "invalid"


def test_estop_ignores_owner(tmp_path):
    t, bus, g, now = started(tmp_path)
    assert t.command(0.08, 0.0, 0.0, 0.3, now, source="operator")["ok"]
    t.estop("test", now)
    st = t.snapshot(now)
    assert t.state == "stopping" and st["owner"] is None
    assert st["last_stop"] == {"source": None, "why": "estop: test", "t": round(now, 3)}


def test_local_control_passes_source(tmp_path):
    t, bus, g = rig(tmp_path)
    h = make_harness(body=None, engage=False)
    h.core.body_profile = load_body_profile(override="legless")
    h.core.tracks = t
    now = run(t, 0.0, 1.2)
    assert handle(h.core, None, {"cmd": "drive-start", "source": "mission"}, now=now)["ok"]
    r = handle(h.core, None, {"cmd": "drive-cmd", "vx": 0.0, "yaw": 0.2, "duration": 0.5}, now=now)
    assert r["ok"] and r["owner"]["source"] == "operator"
    r = handle(h.core, None, {"cmd": "drive-cmd", "vx": 0.05, "duration": 0.3, "source": "mission"}, now=now)
    assert r["reason"] == "preempted"
    r = handle(h.core, None, {"cmd": "drive-stop", "source": "mission"}, now=now)
    assert r["reason"] == "preempted"
    st = handle(h.core, None, {"cmd": "drive-status"}, now=now)
    assert st["owner"]["source"] == "operator" and st["preempted_count"] == 2
