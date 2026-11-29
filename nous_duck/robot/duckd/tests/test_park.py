"""放開後保持扭力時的監看（ADR-0014 §G）：停放、閒置放鬆、低電壓／過熱／緊急停止、休息姿勢、再接手。

MockBody（mock），**不是實機驗證**。休息姿勢的角度是測試給的，實機的值要使用者在場找。
"""
import math

import pytest
from conftest import make_harness

from duckd.body import MockBody

D = math.radians


def parked_rig(**kw):
    body = MockBody(start={"head_pitch": 0.2})
    h = make_harness(body=body, **kw)
    h.core.park_idle_s = 60.0
    assert h.core.begin_release(h.t)
    h.run(2.0)
    assert h.core.parked and body.engaged and not h.core.engaged
    return h, body


def test_release_parks_and_keeps_monitoring():
    h, body = parked_rig()
    assert h.core.hold_watch["state"] == "parked"
    n = len(body.setpoints)
    h.run(5.0)
    assert h.core.reading.voltage_v == pytest.approx(8.0)  # 還在讀
    assert h.core.parked


def test_idle_timeout_rests_then_relaxes():
    h, body = parked_rig()
    h.core.rest_pose = {"neck_pitch": D(-10), "head_pitch": D(-20), "head_yaw": 0.0, "head_roll": 0.0}
    h.run(61.0)
    assert h.core.hold_watch["state"] in ("resting", "relaxed")
    h.run(10.0)
    assert not body.engaged and body.relaxed
    assert body.head["head_pitch"] == pytest.approx(D(-20), abs=0.03)  # 先放到休息姿勢才放鬆
    assert h.core.hold_watch["last_relax_reason"].startswith("idle")


def test_rest_is_slow():
    h, body = parked_rig()
    h.core.rest_pose = {"neck_pitch": 0.0, "head_pitch": D(-30), "head_yaw": 0.0, "head_roll": 0.0}
    start = body.head["head_pitch"]
    h.core.rest(h.t, "test")
    h.run(1.0)
    moved = abs(body.head["head_pitch"] - start)
    assert moved < D(17)  # 15°/s 加上 mock 的延遲：1 秒不到 17°


@pytest.mark.parametrize("fault", ["low_voltage", "overheat"])
def test_low_voltage_or_overheat_while_parked_rests(fault):
    h, body = parked_rig()
    h.core.rest_pose = {"neck_pitch": 0.0, "head_pitch": D(-10), "head_yaw": 0.0, "head_roll": 0.0}
    if fault == "low_voltage":
        body.voltage_v, body.block = 6.3, ("low_battery", "servo bus 6.3 V")
    else:
        body.temp_c, body.block = 58.0, ("overheat", "servo ID 31 58 C")
    h.run(12.0)
    assert not body.engaged and body.relaxed
    assert body.head["head_pitch"] == pytest.approx(D(-10), abs=0.03)  # 先放到休息姿勢才放鬆
    assert h.core.hold_watch["last_relax_reason"].split(":")[0] in ("low_battery", "overheat")


def test_estop_while_parked_relaxes_immediately():
    h, body = parked_rig()
    body.fault_estop = "servo bus 5.9 V"
    h.run(0.2)
    assert not body.engaged and body.relaxed
    assert "estop" in h.core.hold_watch["last_relax_reason"]


def test_conversation_reengages_from_parked():
    h, body = parked_rig()
    h.core.features["head_auto_engage"] = True
    h.cmd("presence", {"state": "listening"})
    h.run(0.5)
    assert h.core.engaged and not h.core.parked
    assert h.core.hold_watch["state"] == "active"


def test_no_idle_rest_during_conversation():
    h, body = parked_rig()
    h.cmd("presence", {"state": "listening"})  # 沒開自動接手：頭停放著，但對話中不算閒置
    h.run(70.0)
    assert body.engaged and h.core.parked


def test_parked_head_does_not_take_commands():
    h, body = parked_rig()
    assert h.cmd("look", {"head_yaw": 0.2})["reason"] == "unsupported"
    assert h.core.listed_gestures() == []


def test_rest_without_pose_uses_engage_position():
    h, body = parked_rig()
    assert h.core.rest_pose is None
    h.core.rest(h.t, "test")
    h.run(10.0)
    assert not body.engaged and body.head["head_pitch"] == pytest.approx(0.2, abs=0.03)


def test_rest_from_active_control():
    body = MockBody()
    h = make_harness(body=body)
    h.core.rest_pose = {"neck_pitch": 0.0, "head_pitch": D(-15), "head_yaw": 0.0, "head_roll": 0.0}
    h.core.rest(h.t, "duckd stopping")
    h.run(10.0)
    assert not body.engaged and body.relaxed
    assert body.head["head_pitch"] == pytest.approx(D(-15), abs=0.03)


def test_rest_may_go_below_normal_neck_limit_but_nothing_else_can():
    """休息姿勢（實機 −63.5°）在一般範圍（−18°）之外：只有 rest 可以到。"""
    from duckd.limits import REST_POSE_DEFAULT
    body = MockBody()
    h = make_harness(body=body)
    assert h.cmd("look", {"neck_pitch": D(-60)})["clamped"] is True  # 一般指令照舊夾在範圍內
    h.core.rest_pose = dict(REST_POSE_DEFAULT)
    h.core.rest(h.t, "test")
    h.run(12.0)
    assert not body.engaged and body.relaxed
    assert body.head["neck_pitch"] == pytest.approx(REST_POSE_DEFAULT["neck_pitch"], abs=0.03)


def test_controller_second_limit_allows_rest_pose():
    from duckd.head_real import head_joint_infos
    from duckd.limits import Limits
    neck = next(j for j in head_joint_infos(Limits()) if j.name == "neck_pitch")
    assert neck.lo <= D(-66.2) and Limits().head_range["neck_pitch"][0] > D(-20)


def test_rest_moves_all_joints_together():
    """使用者：「除了脖子 頭也要慢慢放」→ 各軸同時到位，頭不會比脖子先放到底。"""
    body = MockBody(lag=1.0)
    h = make_harness(body=body)
    h.core.rest_pose = {"neck_pitch": D(-60), "head_pitch": D(-15), "head_yaw": 0.0, "head_roll": 0.0}
    h.core.rest(h.t, "test")
    h.run(1.0)  # 最遠的脖子要 4 s（60° ÷ 15°/s）；1 s 時兩軸都大約走了 1/4
    assert body.head["neck_pitch"] == pytest.approx(D(-15), abs=D(2))
    assert body.head["head_pitch"] == pytest.approx(D(-3.75), abs=D(1))


def test_rest_pose_from_settings_page():
    """設定頁「機體量測值」的休息姿勢：即時生效、回報已生效、夾在 rest_range 內。"""
    body = MockBody()
    h = make_harness(body=body)
    applied = h.core.apply_settings({"calibration.rest.neck_pitch_deg": -50.0, "calibration.rest.head_pitch_deg": -20.0})
    assert applied["calibration.rest.neck_pitch_deg"] == -50.0 and applied["calibration.rest.head_pitch_deg"] == -20.0
    h.core.rest(h.t, "test")
    h.run(12.0)
    assert body.head["neck_pitch"] == pytest.approx(D(-50), abs=0.03)
    assert body.head["head_pitch"] == pytest.approx(D(-20), abs=0.03)
    h.core.apply_settings({"calibration.rest.neck_pitch_deg": -90.0, "calibration.rest.head_pitch_deg": -20.0})
    assert h.core.rest_pose["neck_pitch"] == pytest.approx(D(-68), abs=1e-6)  # 檔案被改壞也夾住
