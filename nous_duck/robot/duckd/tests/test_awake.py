"""醒著時段（ADR-0031，草案）：時段與對時、醒著閒置＝對話姿勢＋東張西望、座上整天抬頭的保護。MockBody，單元測試，沒有實機。"""
import logging
import math
import random
import time
from collections import deque
from dataclasses import replace
from types import SimpleNamespace

import pytest
from conftest import make_harness
from test_nav_look import _stub_tracks

from duckd.awake import AwakeSchedule, Glance, in_window, parse_hhmm
from duckd.body import MockBody
from duckd.body import EngageError
from duckd.core import AWAKE_TEMP_COOL_S, RISE_AGAIN_GAP_S, RISE_AGAIN_MAX, RISE_AGAIN_WAIT_S, RISE_EXTRA_S, RISE_RETRY_S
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


def test_docked_rests_on_battery_warn_and_resumes():
    h, _ = _harness(engage=False)
    h.core.docked_charging = True
    h.run(10.0)
    h.core.battery._warn.on = True
    h.run(15.0)
    assert not h.core.arbiter.head_enabled and h.core.awake_last_rest["why"] == "battery_warn"
    h.core.battery._warn.on = False
    h.run(10.0)
    assert h.core.arbiter.head_enabled


@pytest.mark.parametrize("docked", [True, False])
def test_awake_head_stays_up_however_long_but_protection_still_works(docked):
    """抬了多久都不自己放下（2026-12-27 拿掉「連續 2 小時休 10 分鐘」）；過熱照舊放下。"""
    h, body = _harness(engage=False)
    h.core.docked_charging = docked
    h.run(10.0)
    assert h.core.arbiter.head_enabled
    h.core._awake_engaged_since = h.t - 17 * 3600.0  # 整個醒著時段（06:00～23:00）
    h.run(60.0)
    day = h.core.awake_view(h.t)["all_day"]
    assert h.core.arbiter.head_enabled and not h.core.parked and h.core.awake_last_rest is None
    assert day["veto"] is None and day["engaged_s"] > 17 * 3600 and day["break_remaining_s"] is None
    body.temp_c = 56
    h.run(15.0)
    assert not h.core.arbiter.head_enabled and h.core.awake_last_rest["why"] == "temperature"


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


# ------------------------------------------------------------------ 抬頭被斷線打斷就再抬（使用者 2026-12-25）
def _stall(h, seconds=1.6):
    """控制迴圈卡住：這段時間沒有跑，也沒有收到心跳（2026-12-25 07:12 開機後的情況）。之後心跳照常。"""
    h.t += seconds
    h.tick()  # 這一圈判定斷線
    h.t += 0.02
    h._next_hb = h.t


def _cut(hour=10, at=0.0, **kw):
    """自動接手、開始抬頭後 `at` 秒被斷線打斷，頭還在低處。"""
    h, body = _harness(hour=hour, neck=-56.0, head=-37.0, engage=False, **kw)
    for _ in range(100):
        if h.core._rise is not None:
            break
        h.run(0.02)
    assert h.core._rise is not None and body.engaged
    h.run(at)
    _stall(h)
    h.run(0.1)
    assert h.core._rise is None and h.core.rise_last["reason"] == "link_lost" and h.arbiter.lease_ok
    return h, body


def _stick(body):
    """舵機卡住：指令照走，讀回來的角度不變。"""
    read, stuck = body.read, dict(body.head)

    def stuck_read(now):
        r = read(now)
        return replace(r, head=dict(stuck)) if r.head is not None else r

    body.read = stuck_read


def _rising(h):
    """跑到開始抬為止。"""
    for _ in range(round((RISE_AGAIN_GAP_S + 1.0) / 0.02)):
        if h.core._rise is not None:
            return
        h.run(0.02)
    raise AssertionError("沒有開始抬")


def _neck(body):
    return math.degrees(body.head["neck_pitch"])


@pytest.mark.parametrize("at", [0.0, 2.0])
def test_rise_cut_by_a_stall_is_tried_again(at):
    h, body = _cut(at=at)
    low = _neck(body)
    h.run(RISE_AGAIN_GAP_S - 1.0)
    assert _neck(body) == pytest.approx(low, abs=0.1)  # 還沒到時間：不動
    h.run(8.0)
    assert _neck(body) == pytest.approx(5.0, abs=1.0) and h.core.rise_last["reached"] is True
    assert h.core.rise_again_view(h.t) is None and h.core.auto_engage["engages"] == 1


def test_rise_cut_and_nous_really_gone_is_tried_again():
    """真的斷線：抬頭是本機的事，不需要 Nous（自動接手本來就不看連線）。"""
    h, body = _harness(neck=-56.0, head=-37.0, engage=False)
    h.run(1.0)
    h.heartbeats = False
    h.arbiter.link_down(h.t)
    h.run(RISE_AGAIN_GAP_S + 8.0)
    assert not h.arbiter.lease_ok and _neck(body) == pytest.approx(5.0, abs=1.0)


def test_rise_again_has_a_limit():
    h, body = _cut()
    starts = 0
    for _ in range(RISE_AGAIN_MAX + 3):
        t0 = h.t
        while h.core._rise is None and h.t - t0 < RISE_AGAIN_GAP_S + 5:
            h.run(0.02)
        if h.core._rise is None:
            break
        assert h.t - t0 >= RISE_AGAIN_GAP_S - 0.2
        starts += 1
        _stall(h)
        h.run(0.1)
    assert starts == RISE_AGAIN_MAX
    assert h.core.rise_again_view(h.t) == {"retries": RISE_AGAIN_MAX, "max": RISE_AGAIN_MAX, "waiting": "gave_up", "next_in_s": None}
    h.run(300.0)
    assert h.core._rise is None and _neck(body) < -40


def test_stuck_servo_is_relaxed_not_pushed_again_and_again():
    """再抬時舵機卡住：照原本的時限放回休息姿勢、關扭力，不算進這裡的重試。"""
    h, body = _cut()
    _stick(body)
    h.run(RISE_AGAIN_GAP_S + 30.0)
    assert h.core.rise_last["reached"] is False and not body.engaged
    assert h.core.rise_again_view(h.t) is None and h.core.auto_engage["engages"] == 1
    assert h.core._auto_next_try - h.t > RISE_RETRY_S / 2


@pytest.mark.parametrize("how,forever", [
    (lambda h: h.cmd("stop"), True),
    (lambda h: (h.core.local_estop("test", h.t), h.core.arbiter.clear_estop_local()), True),
    (lambda h: h.core.lend_bus("console", 1, h.t), False),
])
def test_stop_estop_or_lent_bus_cancels_the_retry(how, forever):
    h, body = _cut()
    how(h)
    h.run(0.1)
    assert h.core.rise_again_view(h.t) is None
    if forever:
        h.run(60.0)
        assert h.core._rise is None and _neck(body) < -50


@pytest.mark.parametrize("name,block,clear", [
    ("rest_period", lambda h: setattr(h.core, "awake", AwakeSchedule(wall=wall_at(23, 30), synced=lambda: True)),
     lambda h: setattr(h.core, "awake", AwakeSchedule(wall=wall_at(10), synced=lambda: True))),
    ("under_voltage", lambda h: setattr(h.core, "read_throttled", lambda: 0x1), lambda h: setattr(h.core, "read_throttled", lambda: 0x0)),
    # 保護擋著時平常會先放下頭；履帶在動時才會延後，這裡也不能抬
    ("temperature", lambda h: (setattr(h.core, "_awake_veto", lambda now, r: "temperature"), setattr(h.core, "tracks_active", lambda: True)),
     lambda h: (setattr(h.core, "_awake_veto", lambda now, r: None), setattr(h.core, "tracks_active", lambda: False))),
    ("driving", lambda h: setattr(h.core, "tracks_active", lambda: True), lambda h: setattr(h.core, "tracks_active", lambda: False)),
    ("head_in_use", lambda h: setattr(h.core, "tracking", "sound"), lambda h: setattr(h.core, "tracking", "none")),
])
def test_retry_waits_while_the_head_should_not_rise(name, block, clear):
    h, body = _cut()
    block(h)
    h.run(RISE_AGAIN_GAP_S + 5.0)
    assert h.core._rise is None and _neck(body) < -50 and h.core.rise_again_view(h.t)["waiting"] == name
    clear(h)
    h.run(8.0)
    assert _neck(body) == pytest.approx(5.0, abs=1.0)


def test_released_by_hand_is_not_retried():
    h, body = _cut()
    h.core.features["head_auto_engage"] = False  # 看得出是不是這裡抬的，不是自動接手
    h.core.rest(h.t, "local")
    assert h.core.rise_again_view(h.t) is None
    h.run(60.0)
    assert not body.engaged


def test_manual_head_is_not_raised_after_a_cut():
    h, body = _harness(neck=-56.0, head=-37.0)
    h.core.local_rise(h.t)
    assert h.core._rise is not None and not h.core._auto_engaged
    _stall(h)
    h.run(RISE_AGAIN_GAP_S + 8.0)
    assert h.core.rise_again_view(h.t) is None and _neck(body) < -50


def test_look_taking_over_is_not_a_cut():
    h, body = _harness(neck=-56.0, head=-37.0, engage=False)
    h.run(1.0)
    assert h.core._rise is not None
    h.cmd("look", {"head_yaw": 0.1})
    h.run(0.1)
    assert h.core.rise_last["reason"] == "superseded" and h.core.rise_again_view(h.t) is None


def test_head_already_up_is_left_alone():
    """最後幾度才被打斷：頭不低，不用再抬。"""
    h, body = _harness(neck=-10.0, head=5.0, engage=False)
    for _ in range(500):
        if h.core._rise is not None and _neck(body) >= 1.0:
            break
        h.run(0.02)
    assert h.core._rise is not None
    _stall(h)
    h.run(0.1)
    n = h.core.rise_last["at"]
    h.run(RISE_AGAIN_GAP_S + 3.0)
    assert h.core.rise_again_view(h.t) is None and h.core.rise_last["at"] == n


@pytest.mark.parametrize("why", ["stopping", "parked"])
def test_stopping_or_parked_is_not_retried(why):
    h, body = _cut()
    r = h.core.reading
    if why == "stopping":
        h.core.stopping = True
    else:
        h.core.begin_release(h.t)
        h.core.features["awake_head_up"] = False
        h.run(3.0)
        assert h.core.parked
    h.core._rise_again = {"n": 0, "at": h.t, "waiting": None}
    h.arbiter.halted_by_link = True
    h.core._rise_again_step(h.t, r)
    assert h.core.rise_again_view(h.t) is None and h.core._rise is None


def test_look_taking_over_the_retry_ends_it():
    """再抬途中 Nous 用頭看別的地方：不再自己抬。"""
    h, body = _cut()
    for _ in range(round((RISE_AGAIN_GAP_S + 1.0) / 0.02)):
        if h.core._rise is not None:
            break
        h.run(0.02)
    assert h.core._rise is not None
    h.cmd("look", {"head_yaw": 0.1})
    h.run(0.1)
    assert h.core._rise is None and h.core.rise_last["reason"] == "superseded" and h.core.rise_again_view(h.t) is None


@pytest.mark.parametrize("before", [1.5, 4.6])
def test_stuck_servo_cut_while_pushing_is_relaxed_soon(before, caplog):
    """審查（2026-12-25）：舵機卡住，指令已經走遠或走到目標才被斷線打斷。3 秒內放回休息姿勢、關扭力，不能一直出力。"""
    caplog.set_level(logging.INFO)
    h, body = _harness(neck=-56.0, head=-37.0, engage=False)
    _rising(h)
    _stick(body)
    h.run(before)
    assert h.core._rise is not None and h.arbiter.head_settled() is (before > 4.0)
    _stall(h)
    h.run(0.1)
    assert h.core.rise_again_view(h.t)["retries"] == 0
    caplog.clear()
    h.run(RISE_EXTRA_S + 0.1)
    assert h.core.hold_watch["state"] == "resting" and h.core.rise_again_view(h.t) is None
    assert h.core.rise_last["reason"] == "stuck" and h.core.rise_last["reached"] is False
    h.run(20.0)
    assert not body.engaged and h.core.rise_again_view(h.t) is None and h.core.auto_engage["engages"] == 1
    assert len([r for r in caplog.records if "再抬（第" in r.getMessage()]) == 0
    h.run(RISE_RETRY_S - 40.0)
    assert not body.engaged


def test_retry_that_does_not_start_is_dropped(monkeypatch, caplog):
    """仲裁器沒有接受抬頭：收掉，不是每一圈再試、再記一行。"""
    caplog.set_level(logging.INFO)
    h, body = _cut()
    monkeypatch.setattr(h.arbiter, "rise_goal", lambda *a: False)
    h.run(RISE_AGAIN_GAP_S + 5.0)
    assert h.core.rise_again_view(h.t) is None
    assert len([r for r in caplog.records if "再抬（第" in r.getMessage()]) == 1


def _stop(h):
    h.cmd("stop")


def _estop(h):
    h.core.local_estop("test", h.t)


@pytest.mark.parametrize("halt", [_stop, _estop])
@pytest.mark.parametrize("when", ["waiting", "rising", "rising_again"])
def test_stopped_then_link_closed_in_the_same_tick(halt, when):
    """審查（2026-12-25）：停止或急停之後，同一圈內連線關閉。斷線不能改寫「被叫停」，解除之後也不能自己抬。"""
    if when == "rising":
        h, body = _harness(neck=-56.0, head=-37.0, engage=False)
        _rising(h)
        h.run(0.5)
    else:
        h, body = _cut()
        if when == "rising_again":
            _rising(h)
            h.run(0.5)
    halt(h)
    h.core.on_close(h.t)
    h.heartbeats = False
    h.run(0.1)
    assert h.core.rise_again_view(h.t) is None and h.core._rise is None and h.core.rise_last["reached"] is None
    neck = _neck(body)
    if halt is _estop:
        h.core.local_clear_estop()
    h.run(RISE_AGAIN_GAP_S + 20.0)
    assert _neck(body) <= neck + 1.0 and h.core.rise_again_view(h.t) is None


@pytest.mark.parametrize("when", ["rising", "rising_again"])
def test_manual_engage_while_rising_is_not_a_cut(when):
    if when == "rising":
        h, body = _harness(neck=-56.0, head=-37.0, engage=False)
    else:
        h, body = _cut()
    _rising(h)
    h.run(0.5)
    h.core.engage(h.t)
    h.run(0.1)
    neck = _neck(body)
    assert h.core.rise_last["reason"] == "superseded" and h.core.rise_again_view(h.t) is None
    h.run(RISE_AGAIN_GAP_S + 8.0)
    assert _neck(body) == pytest.approx(neck, abs=1.0)


def test_retry_expires_instead_of_rising_much_later():
    h, body = _cut()
    h.core.read_throttled = lambda: 0x1
    h.run(RISE_AGAIN_GAP_S + RISE_AGAIN_WAIT_S - 1.0)
    assert h.core.rise_again_view(h.t)["waiting"] == "under_voltage"
    h.run(2.0)
    assert h.core.rise_again_view(h.t) == {"retries": 0, "max": RISE_AGAIN_MAX, "waiting": "expired", "next_in_s": None}
    h.core.read_throttled = lambda: 0x0
    h.run(120.0)
    assert h.core._rise is None and _neck(body) < -50


@pytest.mark.parametrize("kind", ["nav", "look_up"])
def test_only_rises_to_the_talk_pose_are_retried(kind):
    h, body = _harness(neck=5.0, head=17.0, engage=False)
    h.run(8.0)
    goal = {"neck_pitch": math.radians(-15.0), "head_pitch": math.radians(-10.0)}
    h.core._begin_rise(h.t, goal=goal, kind=kind, force=True)
    if kind == "look_up":
        h.core.nav_look_last = {}
    h.run(0.1)
    assert h.core._rise["kind"] == kind
    _stall(h)
    h.run(0.1)
    assert h.core._rise is None and h.core.rise_again_view(h.t) is None


def test_retry_waits_for_a_local_look():
    h, body = _cut()
    h.core._set_hold("look", h.t + 20.0, "local")
    h.run(RISE_AGAIN_GAP_S + 2.0)
    assert h.core._rise is None and h.core.rise_again_view(h.t)["waiting"] == "head_in_use"


@pytest.mark.parametrize("how", [
    lambda h: h.core.local_head_look(h.t),
    lambda h: setattr(h.core, "_look_up_held", True),
])
def test_navigation_looking_cancels_the_retry(how):
    """看路結束時抬不抬由看路決定（安全原因時不抬）：這裡不能之後又抬起來。"""
    h, body = _cut()
    how(h)
    h.core._rise_again_step(h.t, h.core.reading)
    assert h.core.rise_again_view(h.t) is None


def test_reached_clears_the_retry_at_once():
    h, body = _cut()
    _rising(h)
    assert h.core.rise_again_view(h.t)["retries"] == 1
    while h.core._rise is not None:  # 有時限（`_rise_step`），不會無限等
        h.run(0.02)
    assert h.core.rise_last["reached"] is True and h.core.rise_again_view(h.t) is None


def test_error_in_the_retry_check_does_not_break_the_loop(caplog):
    h, body = _cut()

    def boom(now, source):
        raise RuntimeError("test")

    _stub_tracks(h)
    h.core.tracks._low_v_held = boom
    h.run(RISE_AGAIN_GAP_S + 1.0)
    assert h.core.rise_again_view(h.t) is None and h.core._rise is None and h.core.reading.engaged
    assert sum("再抬的檢查出錯" in r.getMessage() for r in caplog.records) == 1
    assert h.core.loop_hz > 40


def test_link_lost_again_while_waiting_keeps_the_retry():
    h, body = _cut()
    h.run(2.0)
    _stall(h)
    h.run(RISE_AGAIN_GAP_S + 8.0)
    assert _neck(body) == pytest.approx(5.0, abs=1.0)


def test_expired_look_down_that_was_cut_goes_back_up():
    """看路途中控制迴圈卡住：看路請求同時過期，本來就要抬回對話姿勢，這次抬頭又被斷線打斷 → 一樣再抬。
    導航還活著、又送看路請求就取消，由看路決定。"""
    for nav_alive in (False, True):
        h, body = _harness(neck=5.0, head=17.0, engage=False)
        h.run(8.0)
        assert h.core.local_head_look(h.t)["ok"]
        h.run(1.0)
        _stall(h, 3.0)
        h.run(0.1)
        assert h.core.rise_last["reason"] == "link_lost" and h.core.rise_again_view(h.t) is not None
        if nav_alive:
            h.core.local_head_look(h.t)
            h.run(0.1)
            assert h.core.rise_again_view(h.t) is None
        else:
            h.run(RISE_AGAIN_GAP_S + 8.0)
            assert math.degrees(body.head["head_pitch"]) == pytest.approx(17.0, abs=2.0)


def test_old_track_fault_does_not_block_the_retry():
    """上一趟留下的停車原因要到下次出發才清：不能讓頭一直低著出力。"""
    h, body = _cut()
    _stub_tracks(h, fault=["上一趟：堵轉"])
    h.run(RISE_AGAIN_GAP_S + 8.0)
    assert _neck(body) == pytest.approx(5.0, abs=1.0)


def test_retry_waits_for_the_track_low_voltage_hold():
    h, body = _cut()
    _stub_tracks(h, held=True)
    h.run(RISE_AGAIN_GAP_S + 5.0)
    assert h.core.rise_again_view(h.t)["waiting"] == "low_voltage" and h.core._rise is None
    _stub_tracks(h)
    h.run(8.0)
    assert _neck(body) == pytest.approx(5.0, abs=1.0)


def test_retry_waits_for_a_gesture():
    h, body = _cut()
    h.core.player = SimpleNamespace(active=True)
    h.t += RISE_AGAIN_GAP_S
    h.core._rise_again_step(h.t, h.core.reading)
    assert h.core.rise_again_view(h.t)["waiting"] == "head_in_use" and h.core._rise is None


def _lag(body, lag_s):
    """讀回比指令晚 `lag_s` 秒。實機落後多少沒有量過。"""
    read, hist = body.read, deque()

    def lagged(now):
        r = read(now)
        if r.head is None:
            return r
        hist.append((now, dict(r.head)))
        while len(hist) > 1 and hist[1][0] <= now - lag_s:
            hist.popleft()
        return replace(r, head=dict(hist[0][1]))

    body.read = lagged


@pytest.mark.parametrize("lag_s", [0.1, 0.3, 1.0, 2.0])
def test_lagging_readback_is_not_a_stuck_servo(lag_s):
    """不再試之後，頭在動時又斷線：讀回只是慢一點，不能當成卡住。"""
    h, body = _cut()
    h.core._rise_again.update(n=RISE_AGAIN_MAX, at=None, waiting="gave_up")
    _lag(body, lag_s)
    h.run(5.0)
    assert h.core.local_look({"head_pitch": math.radians(10.0)}, 5.0, h.t)["ok"]
    h.run(0.8)
    h.core.on_close(h.t)
    h.run(10.0)
    assert h.core.rise_last["reason"] == "link_lost" and h.core.hold_watch["state"] == "active" and body.engaged


def test_first_retry_works_with_a_lagging_readback():
    """今早那種開機情境：讀回慢 1 秒也要抬得起來，不能放回休息再等兩分鐘。"""
    h, body = _harness(neck=-56.0, head=-37.0, engage=False)
    _lag(body, 1.0)
    _rising(h)
    h.run(1.5)
    _stall(h)
    h.run(RISE_AGAIN_GAP_S + 9.0)
    assert _neck(body) == pytest.approx(5.0, abs=1.0) and h.core.auto_engage["failures"] == 0


def _feeder():
    """等在低處（不再試），直接餵讀回：`feed(差幾度, 幾秒)`。"""
    h, body = _cut()
    h.core._rise_again.update(at=None, waiting="gave_up")
    step, r = h.core._rise_again_step, h.core.reading

    def feed(deg, seconds=0.02, dt=0.02):
        head = {**r.head, "neck_pitch": h.arbiter.head_cmd["neck_pitch"] + math.radians(deg)}
        for _ in range(round(seconds / dt)):
            h.t += dt
            step(h.t, replace(r, head=head))
        return h.core.rise_again_view(h.t) is None  # 判定卡住、放回休息

    return h, feed


def test_stuck_takes_three_seconds_and_loop_stalls_do_not_count():
    h, feed = _feeder()
    assert not feed(8.0, 2.5)
    assert not feed(8.0, 5.0, dt=5.0)  # 控制迴圈卡 5 秒：最多算 0.1 秒
    assert not feed(8.0, 0.3)
    assert feed(8.0, 0.2) and h.core.rise_last["reason"] == "stuck" and h.core.hold_watch["state"] == "resting"


@pytest.mark.parametrize("on,off,limit", [(0.02, 0.02, 9.0), (0.1, 0.1, 9.0), (0.5, 0.5, 9.0), (0.1, 0.2, 18.0)])
def test_readback_jumping_around_the_tolerance_still_lets_go(on, off, limit):
    """審查（2026-12-25）：誤差在 6° 上下跳，永遠累不到連續 3 秒，會一直出力。"""
    h, feed = _feeder()
    t0, gone = h.t, False
    while not gone and h.t - t0 < 60.0:
        gone = feed(6.5, on) or feed(5.5, off)
    assert gone and h.t - t0 < limit


def test_short_mismatches_far_apart_are_forgotten():
    h, feed = _feeder()
    for _ in range(20):
        assert not feed(8.0, 1.0) and not feed(0.0, 6.0)
    assert not feed(0.0, 300.0)
    assert feed(8.0, 3.2)  # 正常很久之後才卡住，一樣 3 秒


def test_head_moved_by_others_is_not_judged_here():
    """別的來源在動頭時對不上，不歸這裡管。"""
    h, body = _cut()
    h.core._rise_again.update(at=None, waiting="gave_up")
    _stick(body)
    assert h.core.local_look({"head_pitch": math.radians(10.0)}, 9.0, h.t)["ok"]
    h.run(RISE_EXTRA_S + 3.0)
    assert h.arbiter.head_source != "none" and h.core.rise_last["reason"] == "link_lost" and body.engaged
    assert h.core._rise_again["off_s"] == 0.0


def test_missing_readback_keeps_the_retry():
    h, body = _cut()
    read = body.read
    body.read = lambda now: replace(read(now), head=None)
    h.core._rise_again_step(h.t, replace(h.core.reading, head=None))
    assert h.core.rise_again_view(h.t)["retries"] == 0
    body.read = read
    h.run(RISE_AGAIN_GAP_S + 8.0)
    assert _neck(body) == pytest.approx(5.0, abs=1.0)


def test_a_rise_for_another_reason_starts_the_count_again():
    h, body = _cut()
    h.core._rise_again["n"] = RISE_AGAIN_MAX
    h.core._begin_rise(h.t)  # 例如對話開始
    assert h.core._rise is not None and h.core.rise_again_view(h.t) is None
    h.run(0.5)
    _stall(h)
    h.run(0.1)
    assert h.core.rise_again_view(h.t)["retries"] == 0


def test_engaging_clears_the_retry_at_once():
    h, body = _cut()
    h.core.engage(h.t)
    assert h.core.rise_again_view(h.t) is None
