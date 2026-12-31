"""醒著閒置時的東張西望要自己開始，不必先有一次對話（2026-12-31 使用者：「東張西望 好像沒作用」）。MockBody，單元測試，沒有實機。"""
import math
import random

import pytest
from conftest import make_harness
from test_awake import wall_at

from duckd.awake import AwakeSchedule, Glance
from duckd.body import MockBody
from duckd.limits import Limits


def boot(hour=10, neck=-58.0, head=-33.0, yaw=0.0, engage=False, **kw):
    """像開機：頭在休息姿勢、沒有出力，照使用者的設定左右 30°、上下 0°。沒有任何對話。"""
    body = MockBody(start={"neck_pitch": math.radians(neck), "head_pitch": math.radians(head), "head_yaw": math.radians(yaw)})
    h = make_harness(body=body, engage=engage, limits=Limits(head_window=math.radians(35)), **kw)
    h.core.apply_settings({"head.talk_neck_pitch_deg": 5, "head.talk_pitch_deg": 20, "features.head_auto_engage": True,
                           "head.glance_yaw_deg": 30, "head.glance_pitch_deg": 0})
    h.core.awake = AwakeSchedule(wall=wall_at(hour), synced=lambda: True)
    h.core.glance = Glance(random.Random(2))
    h.core.glance.set_amplitude(yaw_deg=30, pitch_deg=0)
    return h, body


def yaws(h, body, seconds=150.0):
    out = []
    for _ in range(int(seconds / 0.5)):
        h.run(0.5)
        out.append(math.degrees(body.head["head_yaw"]))
    return out


def swing(h, body, seconds=150.0):
    y = yaws(h, body, seconds)
    return max(y) - min(y)


def state(h):
    return h.core.awake_view(h.t)["glance"]["state"]


def pitch(body):
    return math.degrees(body.head["head_pitch"])


@pytest.mark.parametrize("first_presence", [None, "idle"])  # Nous 連上後第一個 presence 是 idle，和初始狀態一樣
def test_boot_without_any_conversation(first_presence):
    h, body = boot()
    h.run(10.0)
    if first_presence:
        h.cmd("presence", {"state": first_presence})
    assert h.core.rise_last["reached"]
    assert swing(h, body) > 10 and pitch(body) > 8


def test_boot_with_head_already_up():
    h, body = boot(neck=5, head=17.2)  # 不需要抬：`_begin_rise` 直接返回
    assert swing(h, body) > 10


def test_boot_without_nous():
    h, body = boot(connect=False)
    h.heartbeats = False
    assert swing(h, body) > 10


def test_after_battery_warn_rest():
    h, body = boot()
    h.run(10.0)
    h.core.battery._warn.on = True
    h.run(15.0)
    assert not body.engaged
    h.core.battery._warn.on = False
    h.run(15.0)
    assert body.engaged and swing(h, body) > 10


def test_after_bus_lent_and_returned():
    h, body = boot()
    h.run(10.0)
    h.core.rest_pose = {"neck_pitch": math.radians(-58), "head_pitch": math.radians(-33), "head_yaw": 0.0, "head_roll": 0.0}
    assert h.core.lend_bus("舵機控制台", 4242, h.t)["ok"]
    h.core._lend_check_at = math.inf
    h.run(8.0)
    assert h.core.reclaim_bus(h.t, pid=4242)["reengaged"]
    assert swing(h, body) > 10


def test_link_lost_holds_still_then_resumes_after_reconnect():
    h, body = boot()
    h.run(60.0)
    h.heartbeats = False
    h.run(5.0)
    assert swing(h, body, 90.0) < 0.5 and state(h) == "link_lost"  # 斷線照舊停在原地
    h.heartbeats, h._next_hb = True, h.t
    assert swing(h, body) > 10


def test_after_tracking_ends():
    h, body = boot()
    h.run(10.0)
    h.core.tracking, h.core.presence_motion = "face", False
    assert state(h) == "tracking"
    h.core._end_tracking()
    assert swing(h, body) > 10


# ---------------------------------------------------------------- 不該自己動的時候照舊不動
def test_stop_stays_still_until_next_conversation():
    h, body = boot()
    h.run(60.0)
    h.cmd("stop")
    assert swing(h, body, 90.0) < 0.5 and state(h) == "stopped"
    h.cmd("presence", {"state": "listening"})
    h.run(2.0)
    h.cmd("presence", {"state": "idle"})
    assert swing(h, body) > 10


def test_stop_then_link_lost_is_still_stopped():
    h, body = boot()
    h.run(60.0)
    h.cmd("stop")
    h.heartbeats = False
    h.run(5.0)
    h.heartbeats, h._next_hb = True, h.t
    assert swing(h, body, 90.0) < 0.5 and state(h) == "stopped"


def test_manual_engage_rest_period_and_feature_off():
    h, body = boot(engage=True)
    assert swing(h, body, 90.0) < 0.5 and pitch(body) < -30 and state(h) == "manual"
    h, body = boot(hour=2)
    assert swing(h, body, 90.0) < 0.5 and not body.engaged and state(h) == "not_engaged"
    h, body = boot(hour=2, engage=True)
    assert swing(h, body, 90.0) < 0.5 and state(h) == "rest_period"
    h, body = boot()
    h.core.apply_settings({"features.presence_head_motion": False})
    assert swing(h, body, 90.0) < 0.5 and pitch(body) > 8 and state(h) == "feature_off"


def test_hold_and_nav_look_keep_priority():
    h, body = boot()
    h.run(10.0)
    r = h.core.local_look({"head_yaw": math.radians(20)}, 8.0, h.t)
    assert r["ok"]
    h.run(3.0)
    assert swing(h, body, 4.0) < 0.5 and state(h) == "hold"
    h.run(3.0)
    assert swing(h, body) > 10
    for _ in range(60):
        h.core.local_head_look(h.t)
        h.run(1.0)
    assert state(h) == "nav_look" and pitch(body) < 8


def test_does_not_bypass_the_retry_limit_of_a_cut_rise():
    """抬頭被斷線打斷：什麼時候再抬、最多幾次由 `_rise_again_step` 決定，這裡不能搶先抬。"""
    h, body = boot()
    for _ in range(100):
        if h.core._rise is not None:
            break
        h.run(0.02)
    h.run(0.5)
    h.t += 1.6
    h.tick()
    h.t += 0.02
    h._next_hb = h.t
    h.run(3.0)
    assert h.core._rise_again is not None and h.core._rise is None and pitch(body) < -20 and state(h) == "rise_retry"
    h.run(20.0)
    assert pitch(body) > 8 and swing(h, body) > 10


# ---------------------------------------------------------------- 轉得到多少
def test_thirty_degrees_is_reachable_after_auto_engage():
    h, body = boot(yaw=-1.9)  # 12-31 實機讀到的接手位置
    h.run(10.0)
    assert h.core.awake_view(h.t)["glance"]["reach_deg"] == [-30.0, 30.0]
    y = yaws(h, body, 1500.0)
    assert min(y) < -24 and max(y) > 24


def test_reach_is_reported_when_the_window_is_narrower():
    h, body = boot(yaw=-12)  # 接手時頭偏左：視窗以接手位置為中心，右邊會被夾小；照實顯示
    h.run(10.0)
    assert h.core.awake_view(h.t)["glance"]["reach_deg"] == [-30.0, 23.0]
