"""鏡頭開著 → 眼睛外環青色（ADR-0006 §4.2.2）：duckd 用感知（D 線）每秒送的 `face` 來源狀態判斷鏡頭是否在串流。"""
import json

from conftest import make_harness

from duckd.core import CAMERA_STATUS_FRESH_S
from duckd.eyes_out import EyesOutput
from duckd.percept import PerceptInput


def status(ok=True, mock=False, source="face", detail="camera test run (user present)"):
    # 和 duck_perception.link.encode_status 的輸出同一格式
    return json.dumps({"v": 1, "kind": "status", "source": source, "ok": ok, "mock": mock, "detail": detail}).encode()


def make():
    eyes = EyesOutput(None)
    h = make_harness(eyes=eyes)
    p = PerceptInput(lambda: h.t)
    h.core.percept = p
    h.tick()
    return h, p, eyes


def ring(eyes):
    eyes.render_once()
    return eyes.ring


def test_no_camera_status_means_no_cyan_ring():
    h, p, eyes = make()
    assert eyes._device.camera_streaming is False and ring(eyes) == "standby"


def test_camera_streaming_status_turns_ring_cyan_and_stale_turns_it_off():
    h, p, eyes = make()
    p.feed(status())
    h.tick()
    assert eyes._device.camera_streaming is True and ring(eyes) == "camera_on"
    assert eyes.stats()["camera_streaming"] is True and eyes.stats()["ring"] == "camera_on"
    h.run(CAMERA_STATUS_FRESH_S - 0.5)  # 還在期限內（感知每秒送一次）
    assert eyes._device.camera_streaming is True
    h.run(1.0)  # 過期：沒再收到就當作沒開
    assert eyes._device.camera_streaming is False and ring(eyes) == "standby"


def test_camera_off_status_clears_ring_immediately():
    h, p, eyes = make()
    p.feed(status())
    h.tick()
    p.feed(status(ok=False, detail="camera off"))
    h.tick()
    assert eyes._device.camera_streaming is False


def test_synthetic_source_and_sound_source_do_not_count_as_camera():
    h, p, eyes = make()
    p.feed(status(mock=True))
    p.feed(status(source="sound"))
    h.tick()
    assert eyes._device.camera_streaming is False


def test_camera_ring_wins_over_conversation_and_expression():
    h, p, eyes = make()
    p.feed(status())
    h.cmd("presence", {"state": "speaking", "speech_level": 0.5})
    h.cmd("express", {"name": "happy"})
    h.tick()
    assert eyes._device.conversation_active is True and ring(eyes) == "camera_on"


def test_camera_streaming_keeps_eyes_open_when_sleeping():
    h, p, eyes = make()
    p.feed(status())
    h.cmd("presence", {"state": "sleeping"})
    h.tick()
    assert eyes.expression != "sleeping"  # 鏡頭開著不顯示閉眼睡著（眼睛設計 §6）
