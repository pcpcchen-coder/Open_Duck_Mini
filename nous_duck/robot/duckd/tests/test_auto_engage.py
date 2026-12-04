"""「對話時讓頭出力」（ADR-0014 補充 §A）：全部用 mock（舵機控制台的模擬匯流排、假 hub），**不是實機驗證**。

最重要的一項：開關**預設關**，關著的時候不管 Nous 送什麼 presence，duckd 都**不會打開匯流排**。
"""
import json

import pytest
from conftest import make_harness

from duckd import core as core_mod
from duckd.head_real import HEAD_IDS, HeadBody
from duckd.limits import LEG_SERVO_IDS, Limits

from servo_console.bus import MockBus

ALL_IDS = sorted(LEG_SERVO_IDS | HEAD_IDS)


class Opens:
    """包住匯流排工廠：數有幾次打開匯流排。"""

    def __init__(self, head_torque=True, legs_torque=True):
        self.n = 0
        self.bus = MockBus(ALL_IDS)
        for i in HEAD_IDS:
            self.bus.torque[i] = head_torque
        for i in LEG_SERVO_IDS:
            self.bus.torque[i] = legs_torque
        orig = self.bus.open

        def counted_open():
            self.n += 1
            orig()

        self.bus.open = counted_open

    def __call__(self):
        return self.bus


def head_body(tmp_path, opens, port_users=lambda: []):
    cfg = tmp_path / "duck_config.json"
    cfg.write_text(json.dumps({"joints_offsets": {}}))
    return HeadBody(Limits(), opens, cfg, port_users=port_users, mock=True)


def harness(tmp_path, *, auto=None, opens=None, port_users=lambda: []):
    opens = opens or Opens()
    body = head_body(tmp_path, opens, port_users)
    h = make_harness(body=body, engage=False)
    h.core.apply_settings({"head.talk_neck_pitch_deg": 0})  # 這裡測接手／放開；抬到對話姿勢另外測（§H，用 MockBody）
    if auto is not None:
        h.core.apply_settings({"features.head_auto_engage": auto})
    return h, body, opens


def conversation(h, seconds_each=1.0):
    for state in ("wake", "listening", "thinking", "speaking"):
        ack = h.cmd("presence", {"state": state})
        assert ack["status"] == "accepted"
        h.run(seconds_each)


def test_default_off_never_opens_the_bus(tmp_path):
    h, body, opens = harness(tmp_path)  # 不套用設定＝內建預設
    assert h.core.features["head_auto_engage"] is False
    conversation(h)
    h.cmd("presence", {"state": "idle"})
    h.run(3.0)
    assert opens.n == 0  # 匯流排一次都沒打開
    assert not h.core.engaged
    assert h.core.auto_engage["state"] == "off"
    # 沒接手時，Nous 要求 look／gesture 一律明確拒絕（不是假成功）
    look = h.cmd("look", {"head_yaw": 0.1})
    assert look["status"] == "rejected" and look["reason"] == "unsupported" and "not engaged" in look["detail"]
    gesture = h.cmd("gesture", {"name": "nod"})
    assert gesture["status"] == "rejected" and gesture["reason"] == "unsupported"
    assert opens.n == 0


def test_explicit_off_setting_also_never_opens(tmp_path):
    h, body, opens = harness(tmp_path, auto=False)
    conversation(h)
    assert opens.n == 0 and not h.core.engaged


def test_on_engages_at_conversation_start_and_releases_after_idle(tmp_path):
    h, body, opens = harness(tmp_path, auto=True)
    h.run(1.0)
    assert opens.n == 0  # 開著但還沒有對話：不接手
    assert h.core.auto_engage["state"] == "waiting"
    h.cmd("presence", {"state": "listening"})
    h.run(0.2)
    assert opens.n == 1 and h.core.engaged
    assert h.core.auto_engage["state"] == "engaged"
    h.run(1.5)
    # listening：微微歪頭（presence 的頭部小動作）。模擬匯流排用真實時鐘限速，這裡只看目標與方向
    assert h.core.arbiter.head_goal["head_roll"] == pytest.approx(0.12, abs=0.01)
    assert h.core.reading.head["head_roll"] > 0.0
    h.cmd("presence", {"state": "idle"})
    h.run(core_mod.AUTO_RELEASE_IDLE_S - 5.0)
    assert h.core.engaged  # 對話結束後先留著（可能馬上又講話）
    h.run(15.0)
    assert not h.core.engaged
    assert h.core.auto_engage["releases"] == 1
    # 放開時恢復接手前的扭力狀態（這裡接手前頭部有出力，所以還是出力；不會突然垂下）
    assert all(opens.bus.torque[i] for i in HEAD_IDS)
    # 腿從頭到尾沒被寫過
    assert all(opens.bus.torque[i] for i in LEG_SERVO_IDS)


def test_head_was_limp_before_auto_engage_keeps_torque_after_release(tmp_path):
    """接手前頭沒出力：自動接手時才開扭力；放開時回到接手時的位置、**扭力保持**（2026-11-29 起；恢復成「關」頭會往前垂下）。"""
    opens = Opens(head_torque=False)
    h, body, _ = harness(tmp_path, auto=True, opens=opens)
    h.cmd("presence", {"state": "wake"})
    h.run(0.5)
    assert all(opens.bus.torque[i] for i in HEAD_IDS)
    h.cmd("presence", {"state": "idle"})
    h.run(core_mod.AUTO_RELEASE_IDLE_S + 10.0)
    assert not h.core.engaged
    assert all(opens.bus.torque[i] for i in HEAD_IDS)


def test_bus_busy_blocks_and_retries(tmp_path):
    users = [[(1070, "python -m servo_console")]]
    h, body, opens = harness(tmp_path, auto=True, port_users=lambda: users[0])
    h.cmd("presence", {"state": "listening"})
    h.run(0.5)
    assert not h.core.engaged and opens.n == 0
    st = h.core.auto_engage
    assert st["state"] == "blocked" and "servo_console" in st["reason"]
    inactive = h.core.settings_inactive()
    assert "自動接手失敗" in inactive["features.presence_head_motion"]
    users[0] = []  # 控制台放開了
    h.run(5.0)
    assert not h.core.engaged  # 還在等 AUTO_RETRY_S
    h.run(core_mod.AUTO_RETRY_S)
    assert h.core.engaged


def test_manual_engage_is_never_auto_released(tmp_path):
    h, body, opens = harness(tmp_path, auto=True)
    h.core.engage(h.t)
    h.cmd("presence", {"state": "idle"})
    h.run(core_mod.AUTO_RELEASE_IDLE_S + 10.0)
    assert h.core.engaged
    assert h.core.auto_engage["state"] == "manual"


def test_switching_off_releases_auto_engaged_head(tmp_path):
    h, body, opens = harness(tmp_path, auto=True)
    h.cmd("presence", {"state": "speaking"})
    h.run(0.5)
    assert h.core.engaged
    h.core.apply_settings({"features.head_auto_engage": False})
    h.run(3.0)
    assert not h.core.engaged


def test_inactive_reasons_for_settings_page(tmp_path):
    h, body, opens = harness(tmp_path, auto=False)
    out = h.core.settings_inactive()
    for k in ("features.presence_head_motion", "features.speaking_bob", "features.gestures", "features.track_sound"):
        assert "頭部沒有出力" in out[k]
    h.core.apply_settings({"features.head_auto_engage": True})
    h.cmd("presence", {"state": "speaking"})
    h.run(0.5)
    out = h.core.settings_inactive()
    assert "features.presence_head_motion" not in out
    assert "speech_level" in out["features.speaking_bob"]  # Nous 沒送音量
    assert "duck-doa" in out["features.track_sound"]  # 沒有聲音來源
    h.cmd("presence", {"state": "speaking", "speech_level": 0.5})
    h.run(0.2)
    assert "features.speaking_bob" not in h.core.settings_inactive()


def test_status_has_diagnostics(tmp_path):
    from duckd.localctl import handle

    h, body, opens = harness(tmp_path, auto=False)
    h.cmd("presence", {"state": "listening"})
    st = handle(h.core, None, {"cmd": "status"})
    assert st["commands_by_action"]["presence"] == 1
    assert st["presence_log"][-1]["state"] == "listening"
    assert st["auto_engage"]["state"] == "off"
    assert st["speech_level_seen"] == 0


# ---------------------------------------------------------------- ADR-0014 補充 §H：叫醒後抬到對話姿勢
# 用 MockBody（一階延遲追目標，**mock**）：模擬匯流排的控制器用真實時鐘限速，跟不上測試的模擬時間。
import math  # noqa: E402

from duckd.body import MockBody  # noqa: E402


def _rest_harness(neck=-60.0, head=-44.0):
    body = MockBody(start={"neck_pitch": math.radians(neck), "head_pitch": math.radians(head)})
    h = make_harness(body=body, engage=False, limits=Limits(head_window=math.radians(35)))
    h.core.apply_settings({"features.head_auto_engage": True, "head.talk_neck_pitch_deg": -16, "head.talk_pitch_deg": 10})
    return h, body


def test_wake_from_rest_rises_to_talk_pose():
    h, body = _rest_harness()
    h.cmd("presence", {"state": "wake"})
    h.run(0.2)
    assert h.core._rise is not None  # 開始抬
    assert math.degrees(h.core._rise["from"]["neck_pitch"]) == pytest.approx(-60, abs=1.5)
    h.run(8.0)
    assert h.core._rise is None
    assert h.core.rise_last["reached"] is True
    assert math.degrees(body.head["neck_pitch"]) == pytest.approx(-16, abs=3)
    # 頭是對話姿勢＋小動作，不再被「接手位置 ±35°」卡在 −9°
    assert math.degrees(body.head["head_pitch"]) > 5
    assert math.degrees(h.core._home["neck_pitch"]) == pytest.approx(-16, abs=0.5)  # 停放的位置也是對話姿勢


def test_rise_is_slow_and_synced():
    h, body = _rest_harness()
    h.cmd("presence", {"state": "wake"})
    h.run(0.02)
    a = h.core.arbiter
    assert h.core._rise is not None
    d_neck = abs(a.head_goal["neck_pitch"] - a.head_cmd["neck_pitch"])
    d_head = abs(a.head_goal["head_pitch"] - a.head_cmd["head_pitch"])
    assert math.degrees(max(a.head_speed["neck_pitch"], a.head_speed["head_pitch"])) == pytest.approx(15, abs=0.01)
    # 同步：兩軸同時到（速度和距離成比例）
    assert a.head_speed["neck_pitch"] / a.head_speed["head_pitch"] == pytest.approx(d_neck / d_head, rel=0.02)


def test_rise_gives_up_and_rests_when_servo_cannot_lift():
    h, body = _rest_harness()
    orig = body.step

    def stuck(head, velocity, now, legs=None):  # mock：脖子抬不動（新頭殼重、電壓掉），停在 −50°
        orig(head, velocity, now, legs)
        body.head["neck_pitch"] = min(body.head["neck_pitch"], math.radians(-50))

    body.step = stuck
    h.cmd("presence", {"state": "wake"})
    h.run(20.0)
    assert h.core.rise_last["reached"] is False and h.core.rise_last["reason"] == "timeout"
    assert body.relaxed is True and not h.core.engaged  # 放回休息姿勢、關扭力
    assert h.core.auto_engage["state"] == "blocked"
    h.cmd("presence", {"state": "listening"})
    h.run(5.0)
    assert not h.core.engaged  # RISE_RETRY_S 內不再自動接手


def test_no_rise_when_already_near_talk_pose():
    h, body = _rest_harness(neck=-15.0, head=9.0)
    h.cmd("presence", {"state": "wake"})
    h.run(0.5)
    assert h.core.engaged and h.core._rise is None and h.core.rise_last is None


def test_release_cancels_rise():
    h, body = _rest_harness()
    h.cmd("presence", {"state": "wake"})
    h.run(0.5)
    assert h.core._rise is not None
    h.core.begin_release(h.t)
    assert h.core._rise is None and h.core.rise_last["reason"] == "release"


# ---------------------------------------------------------------- 設定頁「沒有對話多久後頭放到休息姿勢」（總時間）
def test_rest_after_setting_splits_total_and_clamps():
    h = make_harness(engage=False)
    c = h.core
    assert c.auto_release_idle_s + c.park_idle_s == 720  # 預設 12 分鐘＝原本的 120＋600 秒
    c.apply_settings({"head.rest_after_min": 30})
    assert (c.auto_release_idle_s, c.park_idle_s) == (120, 1680)
    assert c.settings_applied()["head.rest_after_min"] == 30
    c.apply_settings({"head.rest_after_min": 1})
    assert (c.auto_release_idle_s, c.park_idle_s) == (60, 0)  # 比 2 分鐘短：到時間就放開，停放後直接休息
    c.apply_settings({"head.rest_after_min": 999})
    assert c.auto_release_idle_s + c.park_idle_s == 3600
    c.apply_settings({"head.rest_after_min": True})
    assert c.auto_release_idle_s + c.park_idle_s == 3600  # 不是數字：不改


def test_rest_after_one_minute_rests_after_one_minute():
    body = MockBody()
    h = make_harness(body=body, engage=False)
    h.core.apply_settings({"features.head_auto_engage": True, "head.rest_after_min": 1})
    h.cmd("presence", {"state": "wake"})
    h.run(1.0)
    assert h.core.engaged
    h.cmd("presence", {"state": "idle"})
    h.run(55.0)
    assert h.core.engaged and not body.relaxed  # 還沒到 1 分鐘
    h.run(20.0)
    assert body.relaxed is True and h.core.hold_watch["state"] == "relaxed"  # 放到休息姿勢、關扭力
