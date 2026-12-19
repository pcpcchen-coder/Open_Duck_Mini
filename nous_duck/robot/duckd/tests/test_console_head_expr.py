"""控制台操控頁用到的 duckd 本機指令（A 線 A2b，2026-12-19）：頭頸 look 自動接手、status.head、表情清單與來源、
手動表情的音效回報。

驗證層級：單元測試（模擬身體 MockBody、虛擬眼睛、假的 duck-voice 端點，mock）；沒有舵機、沒有喇叭。
duck-voice 那一端（回 expression_sound_result）的測試在 robot/audio/tests/test_expression_sound.py。
"""
import json
import socket
import threading
import time

from conftest import make_harness

from duckd.eyes_out import EyesOutput
from duckd.localctl import handle
from duckd.voice_out import PresenceRelay


def look(h, hold=2.0, **deg):
    return handle(h.core, None, {"cmd": "look", "targets_deg": deg, "hold_s": hold}, now=h.t)


def head_harness():
    """頭沒出力、「對話時讓頭出力」開著（Pi 上的設定；harness 預設關）。"""
    h = make_harness(engage=False)
    h.core.features["head_auto_engage"] = True
    return h


def status(h):
    return handle(h.core, None, {"cmd": "status"}, now=h.t)


# ------------------------------------------------------------ 頭頸
def test_local_look_auto_engages_like_conversation():
    h = head_harness()
    assert status(h)["head"]["owner"] == "relaxed"
    r = look(h, head_yaw=10)
    assert r["ok"] and r["auto_engaged"] is True
    assert h.core.auto_engage["state"] == "engaged" and h.core.auto_engage["reason"] == "local look"
    head = status(h)["head"]
    assert head["owner"] == "local" and head["hold_until_s"] > 0
    assert head["goal_deg"]["head_yaw"] == 10.0 and head["max_speed_deg_s"] > 0
    assert set(head["bounds_deg"]) == {"neck_pitch", "head_pitch", "head_yaw", "head_roll"}
    # 已經接手時再送：不再算一次接手
    assert look(h, head_yaw=5)["auto_engaged"] is False


def test_local_hold_is_not_idle_then_releases_like_conversation():
    h = head_harness()
    h.core.auto_release_idle_s = 1.0
    assert look(h, hold=3.0, head_yaw=8)["ok"]
    h.run(2.5)  # 停留中：不算閒置，不放開
    assert h.core.engaged and status(h)["head"]["owner"] == "local"
    h.run(2.0)  # 停留到期（交還對話）
    assert status(h)["head"]["owner"] in ("conversation", "rest", "parked")
    h.run(5.0)  # 閒置 1 s 之後照自動接手的規則放開、停放
    assert not h.core.engaged
    assert status(h)["head"]["owner"] in ("parked", "rest", "relaxed")


def test_local_look_from_parked_reengages():
    h = head_harness()
    h.core.auto_release_idle_s = 0.5
    assert look(h, hold=0.5, head_yaw=4)["ok"]
    h.run(6.0)
    assert h.core.parked
    r = look(h, head_yaw=-4)
    assert r["ok"] and r["auto_engaged"] is True and h.core.engaged


def test_local_look_refused_when_auto_engage_switched_off():
    h = make_harness(engage=False)  # 「對話時讓頭出力」關著
    r = look(h, head_yaw=10)
    assert not r["ok"] and "對話時讓頭出力" in r["error"]
    assert not h.core.engaged


def test_local_look_refused_under_estop():
    h = head_harness()
    h.core.arbiter.estop("test", h.t)
    r = look(h, head_yaw=10)
    assert not r["ok"] and "estop" in r["error"]
    assert status(h)["head"]["owner"] == "estop"


# ------------------------------------------------------------ 表情
class FakeRelay:
    def __init__(self, result=None):
        self.cues, self.waits = [], []
        self.result = result or {"cue_sent": True, "played": True, "reason": None, "waited_ms": 12}

    def presence(self, state, now):
        return True

    def expression_sound(self, sound, expression, cause):
        self.cues.append((sound, expression, cause))
        return True

    def expression_sound_wait(self, sound, expression, cause, timeout=0.3):
        self.waits.append((sound, expression, cause))
        return dict(self.result)


def eyes_harness(relay=None):
    return make_harness(eyes=EyesOutput(None), voice=relay)


def test_expressions_catalog_and_source():
    h = eyes_harness()
    r = handle(h.core, None, {"cmd": "expressions"}, now=h.t)
    assert r["ok"] and r["expression_source"] == "presence"
    by = {e["id"]: e for e in r["expressions"]}
    assert by["happy"]["sound"] == "quack_happy" and by["happy"]["nous_allowed"] is True and by["happy"]["name_zh"]
    assert any(not e["nous_allowed"] for e in r["expressions"])  # 本機專用（反映真實狀態）的也列出來，頁面自己過濾
    assert handle(h.core, None, {"cmd": "express", "name": "happy", "duration_s": 5}, now=h.t)["ok"]
    eyes = status(h)["eyes"]
    assert eyes["expression"] == "happy" and eyes["expression_source"] == "local"
    assert 0 < eyes["expression_until_s"] <= 5
    h.cmd("express", {"expression": "love", "duration_s": 3})  # Nous 後送：最後一個指令贏
    eyes = status(h)["eyes"]
    assert eyes["expression"] == "love" and eyes["expression_source"] == "nous"
    h.core.eyes.show_alert("low_battery", 2.0)
    assert status(h)["eyes"]["expression_source"] == "alert"


def test_local_express_sound_only_when_asked():
    relay = FakeRelay()
    h = eyes_harness(relay)
    r = handle(h.core, None, {"cmd": "express", "name": "happy"}, now=h.t)  # 設定頁預覽：不出聲
    assert r["ok"] and "sound" not in r and relay.waits == [] and relay.cues == []
    r = handle(h.core, None, {"cmd": "express", "name": "happy", "sound": True}, now=h.t)
    assert r["sound"] == {"requested": True, "sound": "quack_happy", "cue_sent": True, "played": True,
                          "reason": None, "waited_ms": 12}
    assert relay.waits == [("quack_happy", "happy", "local_express")]
    r = handle(h.core, None, {"cmd": "express", "name": "thinking", "sound": True}, now=h.t)  # 沒有音效的表情
    assert r["sound"]["played"] is False and r["sound"]["reason"] == "no_sound" and r["sound"]["cue_sent"] is False


def test_local_express_sound_without_voice_relay():
    h = eyes_harness(None)
    r = handle(h.core, None, {"cmd": "express", "name": "happy", "sound": True}, now=h.t)
    assert r["sound"]["played"] is False and r["sound"]["reason"] == "voice_relay_off"


def _responder(reply):
    """假的 duck-voice：收到帶 id 的提示就照 `reply(id)` 回（None＝不回）。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    sock.settimeout(2.0)
    got = []

    def serve():
        try:
            data, addr = sock.recvfrom(4096)
        except OSError:
            return
        m = json.loads(data)
        got.append(m)
        out = reply(m.get("id"))
        if out is not None:
            sock.sendto(json.dumps(out).encode(), addr)
    t = threading.Thread(target=serve, daemon=True)
    t.start()
    return sock, got, t


def test_presence_relay_waits_for_matching_result():
    def reply(rid):
        return {"v": 1, "kind": "expression_sound_result", "id": rid, "played": False, "reason": "night_quiet"}
    sock, got, t = _responder(reply)
    relay = PresenceRelay(addr=sock.getsockname())
    r = relay.expression_sound_wait("quack_happy", "happy", "local_express")
    t.join(1)
    assert got[0]["id"] and got[0]["cause"] == "local_express"
    assert r["cue_sent"] and r["played"] is False and r["reason"] == "night_quiet" and r["waited_ms"] < 300
    sock.close()
    relay.close()


def test_presence_relay_no_reply_is_unknown_not_success():
    sock, got, t = _responder(lambda rid: None)  # 舊版 duck-voice：不回
    relay = PresenceRelay(addr=sock.getsockname())
    t0 = time.monotonic()
    r = relay.expression_sound_wait("quack_happy", "happy", "local_express", timeout=0.2)
    assert r["played"] is None and r["reason"] == "no_reply" and r["cue_sent"] is True
    assert 0.15 <= time.monotonic() - t0 < 1.0
    sock.close()
    relay.close()


def test_waiting_for_sound_result_does_not_block_control_loop():
    """等 duck-voice 回覆（最多 0.3 s）時：沒拿 core.lock，控制迴圈（tick）照常跑。"""
    sock, got, t = _responder(lambda rid: None)
    relay = PresenceRelay(addr=sock.getsockname())
    h = make_harness(eyes=EyesOutput(None), voice=relay)
    result = {}

    def ask():
        result.update(handle(h.core, None, {"cmd": "express", "name": "happy", "sound": True}))
    worker = threading.Thread(target=ask)
    t0 = time.monotonic()
    worker.start()
    ticks = 0
    while worker.is_alive() and time.monotonic() - t0 < 2.0:
        assert h.core.lock.acquire(timeout=0.05), "core.lock 被等待佔住"
        h.core.lock.release()
        h.tick()
        h.t += 0.02
        ticks += 1
        time.sleep(0.01)
    worker.join(1)
    assert result["sound"]["played"] is None and result["sound"]["reason"] == "no_reply"
    assert result["sound"]["waited_ms"] >= 250
    assert ticks >= 10  # 等待的 0.3 s 裡控制迴圈跑了很多圈
    sock.close()
    relay.close()
