"""BNO055 重新初始化後，靜止就要能重估零點偏差、再開車（J 線 2026-12-24 複查 #363 找到的卡死）。

轉完的 `TrackCore.turn` 會留著結果；`idle()` 原本只看 `turn is None`，重置清掉偏差之後就永遠估不回來。
假陀螺儀（`FakeGyro`）與模擬匯流排，mock；不代表真實 BNO055。
"""
import pytest
from test_tracks_heading import run, started


def reset_and_recover(t, g, now):
    g.dead = True
    now = run(t, now, 1.0)  # 沒有有效值超過看門狗 0.3 s：停車、關扭力，走到 idle()
    assert t.state == "off"
    g.epoch = 1  # 重新初始化
    now = run(t, now, 5.0)  # 等穩定的時間
    g.dead = False
    now = run(t, now, 0.2)
    assert t.start(now)["reason"] == "imu_bias_not_ready"  # 舊的偏差不能沿用
    return run(t, now, 2.0)  # 靜止 1 s 就估得好


@pytest.mark.parametrize("case", ["never_turned", "reset_while_turning", "reset_after_turn_and_release"])
def test_can_drive_again_after_reinit(tmp_path, case):
    t, bus, g, now = started(tmp_path)
    if case != "never_turned":
        assert t.turn(20, "a", 1.0, None, now)["ok"]

        def beat(n):
            if t.core.turn.active:
                t.turn(20, "a", 1.0, None, n)
        now = run(t, now, 0.3, beat)
        if case == "reset_after_turn_and_release":
            now = run(t, now, 90.0, beat)
            assert t.core.turn.result == "reached" and t.state == "off"
    now = reset_and_recover(t, g, now)
    res = t.start(now)
    assert res["ok"], res
