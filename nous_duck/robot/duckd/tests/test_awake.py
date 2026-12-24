"""醒著時段（ADR-0031，草案）：時段與對時、醒著閒置＝對話姿勢＋東張西望、座上整天抬頭的保護。MockBody，單元測試，沒有實機。"""
import math
import random
import time

import pytest
from conftest import make_harness

from duckd.awake import AwakeSchedule, Glance, in_window, parse_hhmm
from duckd.body import MockBody
from duckd.body import EngageError
from duckd.core import AWAKE_BREAK_S, AWAKE_MAX_ENGAGED_S, AWAKE_TEMP_COOL_S
from duckd.limits import Limits


def wall_at(hh, mm=0):
    lt = time.localtime()
    return lambda: time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, 0, 0, 0, -1))


def test_window_and_parse():
    assert parse_hhmm("06:00") == 360 and parse_hhmm("23:30") == 1410
    for bad in ("24:00", "6", "aa:bb"):
        with pytest.raises(ValueError):
            parse_hhmm(bad)
    assert in_window(600, 360, 1380) and not in_window(1385, 360, 1380)
    assert in_window(30, 1380, 360) and not in_window(600, 1380, 360)  # 跨午夜
    assert not in_window(600, 600, 600)  # 一樣＝沒有醒著時段


def test_schedule_and_unsynced_clock_is_rest():
    s = AwakeSchedule(wall=wall_at(10), synced=lambda: True)
    assert s.period(0.0) == ("awake", "schedule")
    s = AwakeSchedule(wall=wall_at(23, 30), synced=lambda: True)
    assert s.period(0.0) == ("rest", "schedule")
    for unknown in (False, None):  # 不知道幾點：當成休息時段（保守）
        s = AwakeSchedule(wall=wall_at(10), synced=lambda u=unknown: u)
        assert s.period(0.0) == ("rest", "clock_unsynced")


def test_glance_is_small_smooth_and_bounded():
    g = Glance(random.Random(1))
    t, prev, seen = 0.0, None, []
    while t < 600:
        p, y = g.offset(t)
        assert abs(math.degrees(y)) <= 10 + 1e-6 and abs(math.degrees(p)) <= 5 + 1e-6
        if prev is not None:  # 平滑：每 0.05 s 變化不到 0.5°
            assert abs(math.degrees(y - prev[1])) < 0.7 and abs(math.degrees(p - prev[0])) < 0.7  # ≤ 約 13°/s
        prev = (p, y)
        seen.append(y)
        t += 0.05
    assert max(seen) - min(seen) > math.radians(5)  # 真的有在看
    g.set_amplitude(yaw_deg=0, pitch_deg=0)
    assert g.offset(t) == (0.0, 0.0)


def _harness(hour=10, synced=True, neck=5.0, head=17.0, engage=True):
    body = MockBody(start={"neck_pitch": math.radians(neck), "head_pitch": math.radians(head)})
    h = make_harness(body=body, engage=engage, limits=Limits(head_window=math.radians(15)))
    h.core.apply_settings({"head.talk_neck_pitch_deg": 5, "head.talk_pitch_deg": 20,
                           "features.head_auto_engage": True})
    h.core.awake = AwakeSchedule(wall=wall_at(hour), synced=lambda: synced)
    h.core.glance = Glance(random.Random(2))
    return h, body


def test_awake_idle_holds_talk_pose_with_glances():
    h, body = _harness()
    h.core.presence_motion = True
    pitches, yaws = [], []
    for _ in range(int(120 / 0.5)):
        h.run(0.5)
        pitches.append(math.degrees(body.head["head_pitch"]))
        yaws.append(math.degrees(body.head["head_yaw"]))
    hi = math.degrees(h.core.arbiter.limits.head_range["head_pitch"][1])
    assert min(pitches) > hi - 5 - 3  # 對話姿勢（17.2°）上下 5° 以內，不是平視 0°
    assert max(abs(y) for y in yaws) <= 10 + 1 and max(yaws) - min(yaws) > 3
    v = h.core.awake_view(h.t)
    assert v["period"] == "awake" and v["idle_pose"] == "talk"


def test_rest_period_idle_is_level_as_before():
    h, body = _harness(hour=2)
    h.core.presence_motion = True
    h.run(30.0)
    assert abs(math.degrees(body.head["head_pitch"])) < 3  # 休息時段：和以前一樣平視
    assert h.core.awake_view(h.t)["idle_pose"] == "level"


def test_feature_off_is_old_behaviour():
    h, body = _harness()
    h.core.apply_settings({"features.awake_head_up": False})
    h.core.presence_motion = True
    h.run(30.0)
    assert abs(math.degrees(body.head["head_pitch"])) < 3


def test_rest_period_still_releases_after_idle():
    h, _ = _harness(hour=2, neck=-58, head=-33, engage=False)
    h.core.auto_release_idle_s = 5.0
    h.cmd("presence", {"state": "listening"})
    h.run(8.0)
    h.cmd("presence", {"state": "idle"})
    h.run(10.0)
    assert h.core.parked  # 休息時段：照舊放開


def test_awake_holds_without_dock_until_battery_warn_and_reraises_only_after_fresh_ok():
    h, body = _harness(neck=-58, head=-33, engage=False)
    h.core.auto_release_idle_s = 5.0
    assert h.core.docked_charging is None  # 不知道在不在充電：照樣整天抬頭（使用者「抬到電壓偏低才放下」）
    h.run(15.0)
    assert h.core.arbiter.head_enabled and math.degrees(body.head["head_pitch"]) > 8
    h.run(60.0)
    assert h.core.arbiter.head_enabled and not h.core.parked
    h.core.battery._warn.on = True
    h.run(15.0)
    assert not h.core.arbiter.head_enabled and h.core.awake_last_rest["why"] == "battery_warn"
    h.run(60.0)
    assert not h.core.arbiter.head_enabled  # 預警還在（放鬆後讀不到電壓，等級保留）：不再自己抬
    assert h.core.awake_view(h.t)["all_day"]["veto"] == "battery_warn"


def test_awake_all_day_engages_and_stays_on_dock_too():
    h, body = _harness(neck=-58, head=-33, engage=False)
    h.core.auto_release_idle_s = 5.0
    h.core.docked_charging = True
    h.run(15.0)
    assert h.core.arbiter.head_enabled and not h.core.parked  # 沒對話也自己接手、抬頭
    h.run(60.0)
    assert h.core.arbiter.head_enabled and not h.core.parked  # 閒置也不放開
    assert math.degrees(body.head["head_pitch"]) > 8


def test_docked_rests_when_hot_and_resumes_after_cooling():
    h, body = _harness(engage=False)
    h.core.docked_charging = True
    h.run(10.0)
    assert h.core.arbiter.head_enabled
    body.temp_c = 56
    h.run(15.0)
    assert not h.core.arbiter.head_enabled and h.core.awake_last_rest["why"] == "temperature"
    # 頭放鬆後讀不到溫度：等 AWAKE_TEMP_COOL_S 才再試；再接手時還 > 45 °C 就再休息
    body.temp_c = 50
    h.core._awake_hot_since = h.t - AWAKE_TEMP_COOL_S
    h.run(15.0)
    assert not h.core.arbiter.head_enabled and h.core._awake_temp_hot  # 50 °C：遲滯，再休息
    body.temp_c = 40
    h.core._awake_hot_since = h.t - AWAKE_TEMP_COOL_S
    h.run(15.0)
    assert h.core.arbiter.head_enabled and not h.core._awake_temp_hot


def test_docked_rests_on_battery_warn_and_break_after_max():
    h, _ = _harness(engage=False)
    h.core.docked_charging = True
    h.run(10.0)
    h.core.battery._warn.on = True
    h.run(15.0)
    assert not h.core.arbiter.head_enabled and h.core.awake_last_rest["why"] == "battery_warn"
    h.core.battery._warn.on = False
    h.run(10.0)
    assert h.core.arbiter.head_enabled
    h.core._awake_engaged_since = h.t - AWAKE_MAX_ENGAGED_S - 1
    h.run(15.0)
    assert not h.core.arbiter.head_enabled and h.core.awake_last_rest["why"] == "max_engaged"
    h.run(30.0)
    assert not h.core.arbiter.head_enabled  # 休息 AWAKE_BREAK_S 內不抬
    h.core._awake_break_until = h.t
    h.run(15.0)
    assert h.core.arbiter.head_enabled and AWAKE_BREAK_S == 600


def test_docked_but_rest_period_does_not_engage():
    h, _ = _harness(hour=2, engage=False)
    h.core.docked_charging = True
    h.run(20.0)
    assert not h.core.arbiter.head_enabled


def test_awake_idle_from_rest_pose_rises_slowly_and_no_window_is_safe():
    h, body = _harness(neck=-58, head=-33)  # 從休息姿勢附近交給 presence：先同步慢慢抬，不會被接手視窗卡住
    h.core.presence_motion = True
    h.run(15.0)
    assert math.degrees(body.head["head_pitch"]) > 8 and math.degrees(body.head["neck_pitch"]) > 0
    h2 = make_harness(body=MockBody(), engage=True)  # 沒有接手視窗（沒有設定來源）也不會出錯
    h2.core.awake = AwakeSchedule(wall=wall_at(10), synced=lambda: True)
    h2.core.presence_motion = True
    h2.run(5.0)


def test_manual_engage_alone_does_not_move_head():
    h, body = _harness(neck=-58, head=-33)  # 手動出力當下：presence 還沒接手，頭停在原地（和以前一樣）
    h.run(10.0)
    assert math.degrees(body.head["head_pitch"]) < -30


# ---------------------------------------------------------------- 匯流排借給控制台再歸還（2026-12-24 實機看到頭停在低處）
def pitch(body):
    return math.degrees(body.head["head_pitch"])


def _lend(h, lent_s=8.0):
    h.core.rest_pose = {"neck_pitch": math.radians(-58), "head_pitch": math.radians(-33),
                        "head_yaw": 0.0, "head_roll": 0.0}
    assert h.core.lend_bus("舵機控制台", 4242, h.t)["ok"]
    h.core._lend_check_at = math.inf  # 測試的 PID 是假的，不檢查行程還在不在
    h.run(lent_s)
    assert not h.core.body.engaged and pitch(h.core.body) < -20  # 借出時放到休息姿勢、放鬆


def _lend_and_reclaim(h):
    _lend(h)
    return h.core.reclaim_bus(h.t, pid=4242)


def test_reclaim_in_awake_hours_raises_head_again():
    h, body = _harness(engage=False)
    h.run(8.0)
    assert h.core.auto_engage["state"] == "engaged" and pitch(body) > 5
    assert _lend_and_reclaim(h) == {"ok": True, "lent": True, "reengaged": True}
    h.run(8.0)
    assert pitch(body) > 5 and h.core.auto_engage["state"] == "engaged"


def test_reclaim_does_not_raise_when_parked_estop_or_battery():
    # 借出前是停放：照舊只接手，不抬
    h, body = _harness(engage=False)
    h.run(8.0)
    h.core.begin_release(h.t)
    h.core.features["head_auto_engage"] = False  # 停放期間不要被醒著時段又接手，才測得到「停放中借出」
    h.run(3.0)
    assert h.core.parked
    _lend_and_reclaim(h)
    h.core.features["head_auto_engage"] = True
    h.run(8.0)
    assert pitch(body) < -20
    # 借出期間按了緊急停止：不接手
    h, body = _harness(engage=False)
    h.run(8.0)
    _lend(h)
    h.core.local_estop("operator", h.t)
    r = h.core.reclaim_bus(h.t, pid=4242)
    h.run(8.0)
    assert r["ok"] is False and r["reengaged"] is False and not body.engaged and pitch(body) < -20
    # 電池預警：不抬
    h, body = _harness(engage=False)
    h.run(8.0)
    _lend(h)
    h.core.battery._warn.on = True
    h.core.reclaim_bus(h.t, pid=4242)
    assert h.core._rise is None


def test_reclaim_of_manually_engaged_head_does_not_raise():
    h, body = _harness()  # 本機 engage（手動）
    h.run(2.0)
    assert h.core.auto_engage["state"] == "manual"
    _lend_and_reclaim(h)
    assert h.core._rise is None and h.core._auto_engaged is False


def test_reclaim_in_rest_period_does_not_raise_and_still_releases_after_idle():
    """休息時段：不抬；原本是自動接手的，歸還後照樣閒置就放開（不會一直出力）。"""
    h, body = _harness(engage=False)
    h.core.auto_release_idle_s = 5.0
    h.run(8.0)
    _lend(h)
    h.core.awake = AwakeSchedule(wall=wall_at(23, 30), synced=lambda: True)
    h.core.reclaim_bus(h.t, pid=4242)
    assert h.core._rise is None
    h.run(20.0)
    assert h.core.parked or not body.engaged
    assert pitch(body) < -20


@pytest.mark.parametrize("presence", ["idle", "listening"])
def test_shutdown_in_awake_hours_leaves_head_relaxed(presence):
    """2026-12-24 實機：停止服務時頭放鬆 0.3 s 後，醒著時段的自動抬頭又接手，程式結束時扭力還開著。"""
    h, body = _harness(engage=False)
    h.run(8.0)
    assert body.engaged  # 醒著時段自己接手
    if presence != "idle":
        h.heartbeat()
        h.cmd("presence", {"state": presence})
        h.run(0.2)
    engages = h.core.auto_engage["engages"]
    assert h.core.begin_shutdown(h.t)
    seen_released = False
    for _ in range(600):  # 放下之後控制迴圈還會再跑：30 s 內不能又接手
        h.run(0.05)
        seen_released = seen_released or not body.engaged
        assert not (seen_released and body.engaged)
    assert seen_released and h.core.auto_engage["engages"] == engages
    with pytest.raises(EngageError):
        h.core.engage(h.t)  # 本機指令也不行


def test_shutdown_when_already_relaxed_does_not_engage():
    h, body = _harness(engage=False)
    assert not h.core.begin_shutdown(h.t)
    h.run(10.0)
    assert not body.engaged


def test_rest_without_shutdown_still_comes_back():
    """不是要結束的放鬆（例如匯流排讀取失敗後）照舊會再抬起來：只有結束時才不接手。"""
    h, body = _harness(engage=False)
    h.run(8.0)
    h.core.rest(h.t, "fixture")
    h.run(40.0)
    assert body.engaged
