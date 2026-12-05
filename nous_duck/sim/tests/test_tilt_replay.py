"""傾角估計（walk_sim.tilt_replay.TiltEstimators）的測試。

驗證層級：單元測試（合成 IMU 資料）與模擬（`--runslow` 的一次左轉重現）。
"""

import math

import numpy as np
import pytest

from walk_sim.tilt_replay import TiltEstimators

G = 9.81
DT = 0.02


def _rot_x(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]])


def test_pure_sideways_acceleration_fools_raw_but_not_complementary():
    """機身沒轉、只有側向加速度 3 m/s²（例如落地被推一下）0.3 秒：只用加速度計會算出約 17°，互補濾波要小很多。"""
    up = np.array([0.0, 0.0, G])
    est = TiltEstimators(up)
    peaks = {}
    for i in range(50):
        acc = up + (np.array([0.0, 3.0, 0.0]) if 5 <= i < 20 else 0.0)
        out = est.update(acc, np.zeros(3))
        for k, v in out.items():
            peaks[k] = max(peaks.get(k, 0.0), v)
    assert peaks["accel_raw"] == pytest.approx(math.degrees(math.atan2(3.0, G)), abs=0.1)
    # |a| 和 g 差不到 25%，所以這一段還是會被拿來修正；0.3 秒、時間常數 0.5 s → 約 17° × (1 − e^(−0.6)) ≈ 7.5°
    assert peaks["comp_0.5"] < 8.0
    assert peaks["comp_1"] < 5.0


def test_real_tilt_tracked_by_gyro():
    """機身真的往左倒 20°（0.5 秒內轉完）：互補濾波靠陀螺儀跟上，誤差 < 1°。"""
    est = TiltEstimators(np.array([0.0, 0.0, G]))
    rate = math.radians(20) / 0.5
    ang = 0.0
    for _ in range(25):
        ang += rate * DT
        g_body = _rot_x(ang).T @ np.array([0.0, 0.0, G])
        out = est.update(g_body, np.array([rate, 0.0, 0.0]))
    assert out["comp_0.5"] == pytest.approx(20.0, abs=1.0)
    assert out["accel_raw"] == pytest.approx(20.0, abs=0.1)


def test_impact_spike_is_gated():
    """落地衝擊 |a| = 2g 的一筆：不拿來修正，互補濾波不動。"""
    est = TiltEstimators(np.array([0.0, 0.0, G]))
    out = est.update(np.array([0.0, 8.0, 2 * G]), np.zeros(3))
    assert out["accel_raw"] > 10.0
    assert out["comp_0.5"] < 0.01


@pytest.mark.slow
def test_left_turn_replay_true_tilt_small():
    """實測 2560 g、左轉 0.6：模擬裡真傾角 < 10°、只用加速度計的峰值 > 15°、互補濾波 < 10°。"""
    from walk_sim.tilt_replay import mass_cases, replay_one

    r = replay_one((mass_cases()[0], 1.0, (0.0, 0.0, 0.6), 0, 2.0, 0.5, False))
    assert not r["fallen"]
    assert r["peak_first2s"]["true"] < 10.0
    assert r["peak_first2s"]["accel_raw"] > 15.0
    assert r["peak_first2s"]["comp_0.5"] < 10.0


def test_attitude_from_log_backward_tilt(tmp_path):
    """合成紀錄：靜止 → 繞 −y 轉（抬頭、往後仰）30°：pitch 要是 −30°（低頭為正），roll ≈ 0。"""
    import json

    from walk_sim.straight_check import attitude_from_log

    rows, t, ang = [], 0.0, 0.0
    for i in range(100):
        rate = -math.radians(30) / 0.5 if 20 <= i < 45 else 0.0
        ang += rate * DT
        c, s = math.cos(ang), math.sin(ang)
        # 機身繞 y 轉 ang：世界的「上」在機身座標是 (−sin, 0, cos)·g
        a = [-s * G, 0.0, c * G]
        rows.append({"t": t, "a": a, "w": [0.0, rate, 0.0], "feet": [True, True], "rel": None, "raw": None, "paused": False})
        t += DT
    p = tmp_path / "log.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows))
    att = attitude_from_log(p)
    assert att[-1]["pitch"] == pytest.approx(-30.0, abs=1.0)
    assert abs(att[-1]["roll"]) < 0.5
