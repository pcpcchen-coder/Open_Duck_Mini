"""休息時段的本機強制（ADR-0031 §2.11）：只有本機喚醒詞開始的對話才讓頭出力；Nous 主動開口不接手、頭部指令拒絕。
喚醒詞是合成的 UDP 資料（mock），MockBody，單元測試，沒有實機。"""
import math

import pytest

from conftest import make_harness
from test_awake import wall_at
from test_wake import wake

from duckd.awake import AwakeSchedule
from duckd.body import MockBody
from duckd.core import LOCAL_CONV_TAIL_S
from duckd.percept import PerceptInput

pytestmark = pytest.mark.rest_guard


class Rig:
    def __init__(self, hour=2, synced=True, engage=False):
        self.t = [100.0]
        self.p = PerceptInput(lambda: self.t[0])
        body = MockBody(start={"neck_pitch": math.radians(-58), "head_pitch": math.radians(-33)})
        self.h = make_harness(body=body, percept=self.p, engage=engage)
        self.h.core.apply_settings({"features.head_auto_engage": True})
        self.h.core.awake = AwakeSchedule(wall=wall_at(hour), synced=lambda: synced)
        self.core = self.h.core

    def feed(self, data):
        self.t[0] = self.h.t
        self.p.feed(data)

    def run(self, s):
        self.h.run(s)
        self.t[0] = self.h.t


def test_nous_initiated_conversation_at_night_does_not_engage_head():
    r = Rig()
    assert r.h.cmd("presence", {"state": "speaking"})["status"] == "accepted"  # Nous 主動開口（presence 照收：眼睛照樣變）
    r.run(5.0)
    assert not r.core.arbiter.head_enabled
    v = r.core.awake_view(r.h.t)["rest_guard"]
    assert v["active"] and not v["local_conversation"] and v["blocked"]["auto_engage"] == 1
    assert r.core.auto_engage["reason"] == "rest_period"
    ack = r.h.cmd("look", {"head_yaw": 0.1})
    assert ack["status"] == "rejected" and "rest period" in ack.get("detail", "")
    assert r.core.rest_guard_stats["look"] == 1


def test_local_wake_at_night_works_like_daytime_then_guard_returns_after_tail():
    r = Rig()
    r.feed(wake())
    r.run(0.5)
    assert r.core.local_conversation(r.h.t)
    r.h.cmd("presence", {"state": "listening"})
    r.run(5.0)
    assert r.core.arbiter.head_enabled  # 本機喚醒開始的對話：照白天接手
    ack = r.h.cmd("look", {"head_yaw": 0.1})
    assert "rest period" not in ack.get("detail", "")
    r.h.cmd("presence", {"state": "idle"})
    r.run(LOCAL_CONV_TAIL_S - 5)
    assert r.core.local_conversation(r.h.t)  # 尾巴內還算同一段對話
    r.run(10.0)
    assert not r.core.local_conversation(r.h.t)
    ack = r.h.cmd("look", {"head_yaw": 0.1})  # 對話結束、頭還沒放下的那幾分鐘：Nous 的頭部指令也擋
    assert ack["status"] == "rejected" and "rest period" in ack.get("detail", "")


def test_unsynced_clock_counts_as_rest_and_daytime_is_not_guarded():
    r = Rig(hour=10, synced=None)
    assert r.core.awake_view(r.h.t)["rest_guard"]["active"]
    r = Rig(hour=10, synced=True)
    assert not r.core.awake_view(r.h.t)["rest_guard"]["active"]
    r.h.cmd("presence", {"state": "speaking"})
    r.run(5.0)
    assert r.core.arbiter.head_enabled  # 白天：Nous 主動開口照舊接手


def test_local_ops_not_affected_at_night():
    r = Rig(engage=True)
    out = r.core.local_look({"head_yaw": 0.1}, 2.0, r.h.t)
    assert out.get("ok", True) is not False and "rest" not in str(out.get("reason", ""))


def test_engaged_head_does_not_follow_nous_conversation_motion_at_night():
    r = Rig(engage=True)
    r.core.presence_motion = True
    before = dict(r.h.body.head)
    r.h.cmd("presence", {"state": "thinking"})  # 思考會左右晃頭
    r.run(4.0)
    assert abs(r.h.body.head["head_yaw"] - before["head_yaw"]) < math.radians(1)
    assert r.core.rest_guard_stats["presence_motion"] >= 1


def test_nous_talking_after_the_local_conversation_ended_does_not_keep_the_head_up_all_night():
    """整合線 12-21 指出的漏洞：本機對話結束、尾巴過後頭還在出力時，Nous 持續送 speaking 不能讓閒置計時一直歸零。"""
    from duckd.core import AUTO_RELEASE_IDLE_S

    r = Rig()
    r.feed(wake())
    r.run(0.5)
    r.h.cmd("presence", {"state": "listening"})
    r.run(5.0)
    assert r.core.arbiter.head_enabled and r.core._auto_engaged
    r.h.cmd("presence", {"state": "idle"})
    r.run(LOCAL_CONV_TAIL_S + 1)
    assert not r.core.local_conversation(r.h.t)
    r.h.cmd("presence", {"state": "speaking"})  # Nous 自己開口，之後一直送對話狀態
    for _ in range(int(AUTO_RELEASE_IDLE_S // 10) + 2):
        r.h.cmd("presence", {"state": "speaking" if r.core.presence.state != "speaking" else "thinking"})
        r.run(10.0)
    assert r.core.auto_engage["releases"] >= 1  # 照閒置時間放下
    assert r.core.rest_guard_stats["auto_engage"] >= 1
