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


def test_speed_caps_follow_c_line_sim():
    """前進 0.15（0.10 時現在的頭起不了步）、第一次不側移、轉向 0.6（C 線 walk-weekend-sim-2026-12-04 §6）。"""
    r = Rig()
    r.poll(5)
    r.ep.inbox.append({"kind": "resume"})
    r.poll(2)
    r.ep.inbox.append({"kind": "walk", "vx": 0.3, "vy": 0.2, "yaw": 1.0, "ttl_ms": 3000})
    cmd = r.poll(60)
    assert cmd[0] == pytest.approx(0.15) and cmd[1] == 0.0 and cmd[2] == pytest.approx(0.6)


def _imu_roll(deg, w=0.0):
    import math
    a = math.radians(deg)
    return {"accelero": [0.0, -9.81 * math.sin(a), 9.81 * math.cos(a)], "gyro": [w, 0.0, 0.0]}


def test_relative_tilt_over_15_deg_stops_walking():
    import math
    r = Rig()
    r.rl.imu.last_imu_data = _imu_roll(5)
    r.poll(5)
    r.ep.inbox.append({"kind": "resume"})
    r.poll(2)
    assert r.statuses()[-1]["tilt_baseline"] == "pending" and r.statuses()[-1]["rel_tilt_deg"] is None
    r.ep.inbox.append({"kind": "walk", "vx": 0.15, "vy": 0.0, "yaw": 0.0, "ttl_ms": 3000})
    for _ in range(10):  # 策略在跑：每圈一筆新的 IMU（新的 dict）；站著本來就有 5° roll，基準取這幾筆
        r.rl.imu.last_imu_data = _imu_roll(5)
        r.poll()
    assert not r.rl.paused and r.statuses()[-1]["rel_tilt_deg"] == pytest.approx(0, abs=0.1)
    assert r.statuses()[-1]["tilt_baseline"] == "ready"
    w = -math.radians(18) / (10 * 0.02)  # 0.2 秒內相對多傾 18°（總共 23°，還沒到 45° 的跌倒）
    for i in range(1, 11):
        r.rl.imu.last_imu_data = _imu_roll(5 + 1.8 * i, w)
        r.poll()
    for _ in range(15):
        r.rl.imu.last_imu_data = _imu_roll(23)
        r.poll()
    st = r.statuses()[-1]
    assert st["tilt_stop"] and not st["fallen"] and st["rel_tilt_deg"] == pytest.approx(18, abs=1.0)
    assert st["rel_tilt_raw_deg"] == pytest.approx(18, abs=0.2)
    cmd = r.poll(40)  # 照加速度限制減速，兩腳著地 0.3 s 後暫停
    assert cmd[0] == pytest.approx(0.0) and r.rl.paused


def test_frozen_imu_while_paused_is_not_integrated():
    """暫停時上游不換 IMU 的 dict：同一個物件不算新讀值，凍結的 ω 不會讓傾角一直漂。"""
    r = Rig()
    for _ in range(8):
        r.rl.imu.last_imu_data = _imu_roll(0)
        r.poll()
    r.rl.imu.last_imu_data = _imu_roll(0, w=0.5)  # 停在一筆有角速度的讀值
    r.poll(100)
    assert r.statuses()[-1]["rel_tilt_deg"] == pytest.approx(0, abs=1.0)


def test_imu_log_writes_one_line_per_fresh_sample():
    import io
    import json
    r = Rig()
    r.bridge.imu_log = io.StringIO()
    for i in range(3):
        r.rl.imu.last_imu_data = _imu_roll(i)
        r.poll()
    r.poll(5)  # 同一筆：不再記
    lines = [json.loads(x) for x in r.bridge.imu_log.getvalue().splitlines()]
    assert len(lines) == 3 and set(lines[0]) == {"t", "a", "w", "feet", "rel", "raw", "paused", "q_tgt", "q", "cmd", "loop_dt", "vbus"}
    assert lines[0]["q_tgt"] is None and lines[0]["q"] is None and lines[0]["vbus"] is None  # 假的 RL 沒有目標、還沒包住讀角度
    assert lines[1]["loop_dt"] == 0.02 and lines[1]["cmd"] == [0.0, 0.0, 0.0]


def test_imu_log_records_leg_targets_and_present_positions():
    """C 線要對照每顆腿部舵機的目標與實際角度（右膝是不是追不上）。只取腿的 10 個（頭的索引 5～8 不記）。"""
    import io
    import json
    r = Rig()
    r.bridge.imu_log = io.StringIO()
    r.rl.motor_targets = [float(i) for i in range(14)]
    calls = []
    r.rl.hwi = type("H", (), {"get_present_positions": lambda self, ignore=(): calls.append(1) or [i / 10 for i in range(14)]})()
    r.bridge.watch_positions(r.rl)
    assert r.rl.hwi.get_present_positions(ignore=["left_antenna"])[13] == 1.3  # 上游照常拿到回傳值
    r.rl.imu.last_imu_data = _imu_roll(0)
    r.poll()
    rec = json.loads(r.bridge.imu_log.getvalue().splitlines()[-1])
    assert rec["q_tgt"] == [float(i) for i in range(14)]  # 14 顆全記（C 線 #166）
    assert rec["q"] == [i / 10 for i in range(14)]
    assert len(calls) == 1  # 記錄不會多讀匯流排


def test_vbus_is_read_round_robin_every_half_second_and_logged_once():
    import io
    import json
    r = Rig()
    r.bridge.imu_log = io.StringIO()
    reads = []
    r.bridge.vbus_read = lambda sid: reads.append(sid) or 7.9
    for i in range(60):  # 1.2 s
        r.rl.imu.last_imu_data = _imu_roll(0)
        r.poll()
    assert reads == [20, 21, 22]  # 0.5 s 一顆、輪流
    recs = [json.loads(x) for x in r.bridge.imu_log.getvalue().splitlines()]
    vb = [x["vbus"] for x in recs if x["vbus"] is not None]
    assert vb == [[20, 7.9], [21, 7.9], [22, 7.9]]
    r.bridge.vbus_read = lambda sid: 1 / 0  # 讀失敗：寫 null，不影響
    r.poll(30)


def test_vbus_reader_converts_raw_units_and_skips_missing_function():
    from duckd.gait_host_main import make_vbus_reader
    rl = type("R", (), {})()
    rl.hwi = type("H", (), {})()
    rl.hwi.io = type("IO", (), {"read_present_voltage": lambda self, ids: [79]})()
    assert make_vbus_reader(rl)(12) == 7.9
    rl.hwi.io = type("IO", (), {"read_present_voltage": lambda self, ids: [8.05]})()
    assert make_vbus_reader(rl)(12) == 8.05
    rl.hwi.io = object()
    assert make_vbus_reader(rl) is None


def test_leg_target_far_from_stance_estops():
    r = Rig()
    r.rl.init_pos = [0.0] * 14
    r.rl.motor_targets = [0.0] * 14
    r.poll(5)
    assert not r.statuses()[-1]["estop"]
    r.rl.motor_targets[3] = 0.35  # 左膝偏離站姿 0.35 rad
    r.poll(5)
    st = r.statuses()[-1]
    assert st["estop"] and "觀測" in st["leg_target_fault"] and r.rl.paused
    r2 = Rig()
    r2.rl.init_pos, r2.rl.motor_targets = [0.0] * 14, [0.0] * 14
    r2.rl.motor_targets[6] = 0.5  # 頭（索引 5～8）不算
    r2.poll(5)
    assert not r2.statuses()[-1]["estop"]


def test_feet_counter_debounces_and_counts_touchdowns():
    from duckd.gait_host_main import FeetCounter
    c, t = FeetCounter(), 0.0
    seq = [(True, True)] * 5 + [(False, True)] * 8 + [(True, True)] * 8 + [(True, False)] * 1 + [(True, True)] * 5  # 單拍彈跳不算
    for f in seq:
        c.update(t, f)
        t += 0.02
    assert c.touchdowns == [1, 0] and c.both_off_max == 0.0
    for f in [(False, False)] * 10 + [(True, True)] * 5:
        c.update(t, f)
        t += 0.02
    assert c.both_off_max >= 0.15 and c.touchdowns == [2, 1]


def test_first_resume_keeps_clean_samples_second_resume_drops_stale():
    """2026-12-05 晚實機：第一次 resume 前面的讀值是乾淨的，不能丟（丟了之後鴨子已經在動，基準只能走退路）。
    策略跑過、暫停過之後再 resume，最先的 2 筆才是暫停前的舊讀值（整合線審 PR #161）。"""
    r = Rig()
    r.ep.inbox.append({"kind": "resume"})
    r.poll(2)
    r.ep.inbox.append({"kind": "walk", "vx": 0.15, "vy": 0.0, "yaw": 0.0, "ttl_ms": 3000})
    for _ in range(5):  # 剛好 5 筆靜止的：第一次 resume 不丟，基準馬上建立
        r.rl.imu.last_imu_data = _imu_roll(0)
        r.poll()
    r.poll(6)
    assert r.statuses()[-1]["tilt_baseline"] == "ready"
    # 暫停（同一筆不換）後再 resume：先來 2 筆暫停前的舊讀值（歪 8°），之後才是現在的
    r.ep.inbox.append({"kind": "resume"})
    r.poll()
    for _ in range(2):
        r.rl.imu.last_imu_data = _imu_roll(8)
        r.poll()
    for _ in range(5):
        r.rl.imu.last_imu_data = _imu_roll(0)
        r.poll()
    r.poll(6)  # 狀態每 0.1 s 送一次：等下一筆（同一個 dict，不算新讀值）
    st = r.statuses()[-1]
    assert st["tilt_baseline"] == "ready" and st["rel_tilt_deg"] == pytest.approx(0, abs=0.1)


def test_hang_dump_timer_is_rearmed_every_poll(monkeypatch):
    """主迴圈每圈重設計時；下一圈沒在 0.3 s 內來，faulthandler 就把卡在哪裡寫進 journal（2026-12-05 晚兩次卡住）。"""
    import faulthandler
    calls = []
    monkeypatch.setattr(faulthandler, "dump_traceback_later", lambda t, **kw: calls.append((t, kw)))
    r = Rig()
    r.poll(3)
    assert calls == []  # 測試與預設：不設
    r.bridge.hang_dump_s = 0.3
    r.poll(3)
    assert len(calls) == 3 and calls[0] == (0.3, {"repeat": False, "exit": False})
