"""步態 host 端的通道（gait_host_main.GaitBridge）：假通道、假時鐘、真的仲裁器（mock），**不是實機驗證**。"""
import pytest

from duckd.arbiter import SafetyArbiter
from duckd.gait_host import ArbiterCommandSource
from duckd.gait_host_main import GaitBridge, StopGait, gait_limits


class FakeEndpoint:
    def __init__(self):
        self.inbox, self.sent = [], []

    def recv_all(self):
        out, self.inbox = self.inbox, []
        return out

    def send(self, msg):
        self.sent.append(msg)
        return True


class FakeRL:
    def __init__(self):
        self.paused = False
        self.imu = type("I", (), {"last_imu_data": {"accelero": [0.0, 0.0, 9.81], "gyro": [0.0, 0.0, 0.0]}})()
        self.feet_contacts = type("F", (), {"get": lambda self: [True, True]})()


class Rig:
    def __init__(self):
        self.t = 0.0
        self.arb = SafetyArbiter(gait_limits(), walk_supported=True)
        self.ep = FakeEndpoint()
        self.bridge = GaitBridge(self.arb, self.ep, clock=lambda: self.t)
        self.src = ArbiterCommandSource(self.arb, buttons=None, clock=lambda: self.t, bridge=self.bridge)
        self.rl = FakeRL()
        self.src.bind(self.rl)

    def poll(self, n=1, lease=True):
        cmd = None
        for _ in range(n):
            self.t += 0.02
            if lease and round(self.t / 0.02) % 5 == 0:
                self.ep.inbox.append({"kind": "lease"})
            cmd = self.src.get_last_command()[0]
        return cmd

    def statuses(self):
        return [m for m in self.ep.sent if m["kind"] == "status"]


def test_starts_paused_and_rejects_walk_before_resume():
    r = Rig()
    r.poll(10)
    assert r.rl.paused and r.statuses()[-1]["paused"]
    r.ep.inbox.append({"kind": "walk", "vx": 0.1, "vy": 0.0, "yaw": 0.0, "ttl_ms": 1000})
    r.poll()
    assert r.bridge.rejected == 1 and "paused" in r.bridge.last_reject


def test_resume_then_walk_moves_and_ttl_stops():
    r = Rig()
    r.poll(5)
    r.ep.inbox.append({"kind": "resume"})
    r.poll(2)
    r.ep.inbox.append({"kind": "walk", "vx": 0.08, "vy": 0.0, "yaw": 0.0, "ttl_ms": 1000})
    cmd = r.poll(40)
    assert cmd[0] == pytest.approx(0.08, abs=1e-6) and not r.rl.paused
    assert cmd[3:] == [0.0, 0.0, 0.0, 0.0]  # 走路時頭固定在 0（ADR-0022 §2.6）
    r.poll(60)  # ttl 到期 → 停下
    assert r.poll()[0] == pytest.approx(0.0, abs=1e-6)


def test_lost_duckd_lease_stops_walking_but_keeps_running():
    r = Rig()
    r.poll(5)
    r.ep.inbox.append({"kind": "resume"})
    r.poll(2)
    r.ep.inbox.append({"kind": "walk", "vx": 0.08, "vy": 0.0, "yaw": 0.0, "ttl_ms": 3000})
    r.poll(20)
    cmd = r.poll(60, lease=False)  # duckd 不在了 0.5 s 以上
    assert cmd[0] == pytest.approx(0.0, abs=1e-6)
    assert r.statuses()[-1]["lease_ok"] is False  # 主迴圈還在跑、還在回報


def test_finish_stops_then_raises_stopgait_with_bye():
    r = Rig()
    r.poll(5)
    r.ep.inbox.append({"kind": "finish", "reason": "walk-stop"})
    with pytest.raises(StopGait):
        r.poll(200)
    bye = [m for m in r.ep.sent if m["kind"] == "bye"][-1]
    assert bye["reason"] == "walk-stop" and bye["settled"] is True


def test_estop_from_duckd_latches():
    r = Rig()
    r.poll(5)
    r.ep.inbox.append({"kind": "estop", "reason": "test"})
    r.poll(5)
    assert r.statuses()[-1]["estop"] and r.rl.paused


def test_fall_reported_from_imu():
    r = Rig()
    r.poll(5)
    r.rl.imu.last_imu_data = {"accelero": [-9.0, 0.0, 3.0], "gyro": [0.0, 3.0, 0.0]}
    r.poll(20)
    st = r.statuses()[-1]
    assert st["fallen"] and st["tilt_deg"] > 45 and r.rl.paused
    assert st["fall_direction"] == "forward"


def test_status_is_rate_limited():
    r = Rig()
    r.poll(50)  # 1 s
    assert 8 <= len(r.statuses()) <= 11
