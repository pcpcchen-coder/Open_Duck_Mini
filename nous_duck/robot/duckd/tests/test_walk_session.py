"""走路時的匯流排交接，duckd 這一端（walk_session.WalkSession，ADR-0022）。

MockBody（有腿）、假的步態 host 程序、假通道（mock），**不是實機驗證**。
"""
import math

import pytest
from conftest import make_harness

from duckd.body import EngageError, MockBody
from duckd.localctl import handle
from duckd.posture import load_postures
from duckd.walk_session import WalkSession

STAND = load_postures()["stand"]


class FakeProc:
    def __init__(self, pid=4242):
        self.pid, self.code, self.terminated, self.killed = pid, None, False, False
        self.ignore_term = False

    def poll(self):
        return self.code

    def terminate(self):
        self.terminated = True
        if not self.ignore_term:
            self.code = -15

    def kill(self):
        self.killed, self.code = True, -9


class FakeEndpoint:
    def __init__(self):
        self.inbox, self.sent, self.closed = [], [], False

    def recv_all(self):
        out, self.inbox = self.inbox, []
        return out

    def send(self, msg):
        self.sent.append(msg)
        return True

    def close(self):
        self.closed = True


class Rig:
    def __init__(self, *, standing=True, port_free=True, spawn_error=None):
        body = MockBody(legs=True, legs_start=STAND)
        self.h = make_harness(body=body)
        self.body, self.core = body, self.h.core
        self.core.engage_legs(self.h.t)
        self.h.run(0.1)
        if not standing:
            self.core.posture.state = "crouched"
        self.proc, self.ep = FakeProc(), FakeEndpoint()
        self.port = [port_free]

        def spawn():
            if spawn_error:
                raise spawn_error
            return self.proc

        self.w = WalkSession(self.core, "/tmp", spawn=spawn, endpoint_factory=lambda: self.ep, port_free=lambda: self.port[0])
        self.core.walk = self.w

    def run(self, s, status=None):
        n = round(s / 0.02)
        for i in range(n):
            if status is not None and i % 5 == 0:
                self.ep.inbox.append({"kind": "status", **status})
            self.h.run(0.02)

    def to_walking(self):
        assert self.w.start(self.h.t)["ok"]
        self.run(2.0)  # 頭回正
        assert self.w.state == "launching", self.w.status()
        self.run(0.3, status={"paused": True, "fallen": False})
        assert self.w.state == "walking"


def test_start_recenters_head_then_lends_bus_and_spawns():
    r = Rig()
    r.core.arbiter.local_head_goal({"head_yaw": 0.4})
    r.h.run(2.0)
    assert r.w.start(r.h.t)["ok"] and r.w.state == "preparing"
    r.run(3.0)
    assert r.w.state == "launching"
    assert abs(r.body.head["head_yaw"]) < math.radians(2)  # 先回正才交出去（ADR-0016）
    assert not r.body.engaged and not r.body.relaxed  # 匯流排放開、扭力保持
    assert r.core.bus_lent["kind"] == "gait" and r.core.bus_lent["pid"] == 4242
    with pytest.raises(EngageError):
        r.core.engage(r.h.t)  # 借出期間不接手


def test_walk_commands_are_forwarded_only_when_walking():
    r = Rig()
    assert not r.w.forward_walk(0.1, 0, 0, 1000, r.h.t)["ok"]
    r.to_walking()
    assert r.w.forward_walk(0.08, 0.0, 0.0, 1000, r.h.t)["ok"]
    assert r.ep.sent[-1] == {"kind": "walk", "vx": 0.08, "vy": 0.0, "yaw": 0.0, "ttl_ms": 1000}
    assert not r.w.forward_walk(0.08, 0.0, 0.0, 9000, r.h.t)["ok"]  # ttl 超過 3 s
    assert any(m["kind"] == "lease" for m in r.ep.sent)


def test_normal_finish_reclaims_and_reengages_head_and_legs():
    r = Rig()
    r.to_walking()
    assert r.w.finish(r.h.t)["ok"] and r.ep.sent[-1]["kind"] == "finish"
    r.ep.inbox.append({"kind": "bye", "reason": "walk-stop", "settled": True})
    r.proc.code = 0
    r.run(0.2)
    assert r.w.state == "idle" and r.w.result["ok"] and r.w.result["settled"]
    assert r.core.bus_lent is None and r.core.engaged and r.body.engaged and r.core.reading.legs_engaged
    assert r.ep.closed


def test_crash_reclaims_and_marks_fallen_from_last_status():
    r = Rig()
    r.to_walking()
    r.ep.inbox.append({"kind": "status", "paused": True, "fallen": True})
    r.h.run(0.04)
    r.proc.code = -11  # 當掉
    r.run(0.2)
    assert r.w.state == "idle" and r.w.result["fallen"] and r.core.arbiter.fallen
    assert "exit -11" in r.w.reason and r.core.engaged


def test_confirmed_fall_relaxes_legs_on_reclaim():
    """2026-12-11 實機：倒地後 walk-stop 收回又把腿開扭力，躺著時腿一直出力。"""
    r = Rig()
    r.to_walking()
    r.ep.inbox.append({"kind": "status", "paused": True, "fallen": True})
    r.h.run(0.04)
    r.proc.code = 0
    r.run(0.2)
    assert r.w.state == "idle" and r.w.result["fallen"] is True and r.core.arbiter.fallen
    assert r.core.engaged  # 頭照舊接手
    assert r.body.legs_relaxed and not r.core.reading.legs_engaged and not r.core.reading.legs_torque
    assert r.w.result["legs_relaxed"]["torque_off_confirmed"] is True
    assert r.core.posture.state == "unknown"
    assert any("腿的扭力已關" in x for x in r.w.result["reasons"])
    assert any(e["event"] == "legs_relaxed" for e in r.core.posture_events)


def test_confirmed_fall_reports_unconfirmed_leg_relax():
    r = Rig()
    r.body.legs_torque_stuck = True
    r.to_walking()
    r.ep.inbox.append({"kind": "status", "paused": True, "fallen": True})
    r.h.run(0.04)
    r.proc.code = 0
    r.run(0.2)
    assert r.w.result["legs_relaxed"]["torque_off_confirmed"] is False
    assert any("沒有確認成功" in x for x in r.w.result["reasons"])


def test_not_fallen_reclaim_keeps_legs_engaged():
    r = Rig()
    r.to_walking()
    r.ep.inbox.append({"kind": "status", "paused": True, "fallen": False})
    r.h.run(0.04)
    r.proc.code = 0
    r.run(0.2)
    assert r.w.result["fallen"] is False and r.core.reading.legs_engaged and not r.body.legs_relaxed
    assert "legs_relaxed" not in r.w.result


def test_hung_host_is_terminated_then_killed_then_reclaimed():
    r = Rig()
    r.to_walking()
    r.proc.ignore_term = True
    r.run(0.7)  # 0.5 s 沒有 status
    assert r.proc.terminated and r.w.state == "walking"
    r.run(1.2)
    assert r.proc.killed
    r.run(0.2)
    assert r.w.state == "idle" and r.core.engaged


def test_hang_while_walking_locks_fallen_because_last_status_is_stale():
    """2026-12-05 晚實機：步態 host 兩次在快倒時卡住，最後一份 status 寫沒倒，實際上倒了。"""
    r = Rig()
    r.to_walking()
    r.run(0.3, status={"paused": False, "fallen": False})  # 策略在跑
    r.run(1.0)  # 之後沒有 status：卡住 → SIGTERM → 收回
    assert r.proc.terminated and r.w.state == "idle"
    assert r.w.result["fallen"] is None and r.core.arbiter.fallen
    assert any("reset-fallen" in x for x in r.w.result["reasons"])
    # 不知道倒沒倒：可能還站著，腿照舊接手、不放鬆
    assert r.core.reading.legs_engaged and not r.body.legs_relaxed
    assert handle(r.core, None, {"cmd": "reset-fallen"}, now=r.h.t)["reset"]


def test_hang_while_paused_does_not_lock_fallen():
    r = Rig()
    r.to_walking()  # status 都是 paused
    r.run(1.0)
    assert r.proc.terminated and r.w.state == "idle"
    assert r.w.result["fallen"] is False and not r.core.arbiter.fallen


def test_launch_timeout_reclaims():
    r = Rig()
    assert r.w.start(r.h.t)["ok"]
    r.run(2.0)
    r.run(26.0)  # 步態 host 一直沒回報
    assert r.proc.terminated and r.w.state == "idle" and r.core.engaged


def test_port_never_freed_is_reported_not_hidden():
    r = Rig()
    r.to_walking()
    r.port[0] = False
    r.proc.code = 0
    r.run(4.0)
    assert r.w.state == "failed" and not r.w.result["ok"] and "可能還開著" in r.w.result["torque"]


def test_spawn_failure_reclaims():
    r = Rig(spawn_error=OSError("no python"))
    assert r.w.start(r.h.t)["ok"]
    r.run(3.0)
    assert r.w.state == "idle" and r.core.engaged and "no python" in r.w.reason


@pytest.mark.parametrize("case,expect", [
    ("crouched", "要先站好"), ("no_legs", "頭與腿"), ("estop", "緊急停止"), ("fallen", "跌倒"), ("lent", "借給"),
])
def test_preconditions(case, expect):
    r = Rig(standing=case != "crouched")
    if case == "no_legs":
        r.core.reading.legs_engaged = False
    elif case == "estop":
        r.core.local_estop("test", r.h.t)
    elif case == "fallen":
        r.core.arbiter.fallen = True
    elif case == "lent":
        r.core.bus_lent = {"holder": "舵機控制台", "pid": 1}
    res = r.w.start(r.h.t)
    assert not res["ok"] and expect in res["error"], res


def test_suspended_skips_standing_check():
    r = Rig(standing=False)
    assert r.w.start(r.h.t, suspended=True)["ok"]


def test_throttled_pi_refuses_on_real_body():
    r = Rig()
    r.body.mock = False
    r.w._throttled = lambda: 0x50005
    assert "欠壓" in r.w.start(r.h.t)["error"]
    r.w._throttled = lambda: None
    assert "讀不到" in r.w.start(r.h.t)["error"]
    r.w._throttled = lambda: 0x50000  # 只有「曾經發生過」的位元：現在沒問題，可以開始
    assert r.w.start(r.h.t)["ok"]


def test_local_control_commands():
    r = Rig()
    assert handle(r.core, None, {"cmd": "walk-start", "suspended": True}, now=r.h.t)["ok"]
    st = handle(r.core, None, {"cmd": "walk-status"}, now=r.h.t)
    assert st["ok"] and st["state"] == "preparing" and st["suspended"]
    assert not handle(r.core, None, {"cmd": "walk-cmd", "vx": "x"}, now=r.h.t)["ok"]


def test_local_estop_is_forwarded_to_gait_host():
    r = Rig()
    r.to_walking()
    r.core.local_estop("operator", r.h.t)
    assert {"kind": "estop", "reason": "operator"} in r.ep.sent


def test_fake_flag_is_passed_to_spawn_and_status():
    r = Rig()
    assert r.w.start(r.h.t, suspended=True, fake=True)["fake"]
    assert r.w.status()["fake"]


def test_hold_to_walk_uses_short_ttl_and_release_sends_zero():
    r = Rig()
    r.to_walking()
    assert handle(r.core, None, {"cmd": "walk-hold", "vx": 0.15}, now=r.h.t)["ok"]
    assert r.ep.sent[-1] == {"kind": "walk", "vx": 0.15, "vy": 0.0, "yaw": 0.0, "ttl_ms": 300}
    assert r.w.status()["owner"] == "operator_page"
    assert handle(r.core, None, {"cmd": "walk-release"}, now=r.h.t)["ok"]
    assert r.ep.sent[-1]["vx"] == 0.0 and r.w.owner is None


def test_source_priority_and_preemption():
    r = Rig()
    r.to_walking()
    t = r.h.t
    assert r.w.forward_walk(0.15, 0, 0, 1000, t, source="mission")["ok"]
    assert not r.w.forward_walk(0.15, 0, 0, 1000, t + 0.1, source="duck_link")["ok"]  # 低的不能搶
    assert r.w.hold(0.0, 0.0, 0.6, t + 0.2)["ok"]  # 操作頁搶占任務
    assert r.w.preempted[-1] == {"t": round(t + 0.2, 2), "by": "operator_page", "from": "mission"}
    assert not r.w.forward_walk(0.15, 0, 0, 1000, t + 0.3, source="mission")["ok"]  # 任務不能搶回
    assert r.w.forward_walk(0.15, 0, 0, 1000, t + 1.5, source="mission")["ok"]  # 操作頁 1 s 沒送：讓出
    assert not r.w.forward_walk(0.1, 0, 0, 1000, t, source="nope")["ok"]


def test_failed_can_be_recovered_without_restarting_duckd():
    r = Rig()
    r.to_walking()
    r.port[0] = False
    r.proc.code = 0
    r.run(4.0)
    assert r.w.state == "failed" and r.core.bus_lent["kind"] == "gait"
    assert not r.w.start(r.h.t)["ok"]  # 借出中：不能直接再開始
    res = r.w.recover(r.h.t)
    assert not res["ok"] and "占用" in res["error"]
    r.port[0] = True
    res = handle(r.core, None, {"cmd": "walk-recover"}, now=r.h.t)
    assert res["ok"] and r.w.state == "idle" and r.core.bus_lent is None and r.core.engaged


def test_recover_terminates_a_still_running_host_first():
    r = Rig()
    r.to_walking()
    r.w._enter("failed", r.h.t, None, "test")
    res = r.w.recover(r.h.t)
    assert not res["ok"] and r.proc.terminated


def test_source_is_decided_by_the_entry_not_the_request():
    r = Rig()
    r.to_walking()
    handle(r.core, None, {"cmd": "walk-hold", "vx": 0.15, "source": "mission"}, now=r.h.t)
    assert r.w.owner == "operator_page"


def test_missing_walk_session_explains_why():
    r = Rig()
    r.core.walk = None
    assert "模擬身體" in handle(r.core, None, {"cmd": "walk-status"}, now=r.h.t)["error"]
    from conftest import make_harness
    h = make_harness()
    assert "--legs" in handle(h.core, None, {"cmd": "walk-status"}, now=h.t)["error"]


def test_tilt_stop_deg_is_passed_to_gait_host():
    r = Rig()
    res = handle(r.core, None, {"cmd": "walk-start", "tilt_stop_deg": 10}, now=r.h.t)
    assert res["ok"] and res["tilt_stop_deg"] == 10.0
    assert r.w._spawn_extra() == ["--tilt-stop-deg", "10"]
    r2 = Rig()
    assert "5～15" in r2.w.start(r2.h.t, tilt_stop_deg=20)["error"]
    assert not handle(r2.core, None, {"cmd": "walk-start", "tilt_stop_deg": "x"}, now=r2.h.t)["ok"]


@pytest.mark.parametrize("sag_deg, hands_over", [(3.7, True), (6.0, False)])
def test_head_sag_within_5_deg_still_hands_over(sag_deg, hands_over):
    """2026-12-05 晚實機：新頭殼在 7.7 V 時撐不到 0，neck 停在 −3.7°。5° 以內照樣交接；超過就逾時、不交出匯流排。"""
    r = Rig()
    orig = r.body.read

    def sagging(now):
        reading = orig(now)
        if reading.head:
            reading.head["neck_pitch"] -= math.radians(sag_deg)
        return reading

    r.body.read = sagging
    assert r.w.start(r.h.t)["ok"]
    r.run(7.0)
    if hands_over:
        assert r.w.state in ("launching", "walking"), r.w.status()
    else:
        assert r.w.state == "idle" and "頭回正逾時" in r.w.status()["reason"]
