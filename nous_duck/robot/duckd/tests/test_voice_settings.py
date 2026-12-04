"""用說的改設定與叫表情（ADR-0021）：hello.voice_settings／voice_expressions、settings_change、settings_get。

全部用 MockBody、暫存的設定資料夾與合成的說法表（mock），**不是實機驗證**，也沒有真的語音辨識。
規則與說法表的格式是 E 線的 `duck_settings.voice`（那邊另有自己的測試）。
"""
import json

from conftest import PROTOCOL, make_harness

from duckd.eyes_out import EyesOutput
from duckd.localctl import handle
from duckd.voice_in import VoicePhrases


def rig(tmp_path, eyes=True, voice_doc=None, moves=None):
    d = tmp_path / "settings"
    d.mkdir()
    if voice_doc is not None:
        (d / "voice.json").write_text(json.dumps({"schema_version": 1, "revision": 1, **voice_doc}, ensure_ascii=False))
    if moves is not None:
        (d / "moves.json").write_text(json.dumps({"schema_version": 1, "revision": 1, "moves": moves}, ensure_ascii=False))
    kw = {"eyes": EyesOutput(tmp_path / "eyes.png")} if eyes else {}
    h = make_harness(connect=False, **kw)
    h.core.voice_phrases = VoicePhrases(d)
    h.open()
    h.run(0.1)
    return h, d


def hellos(h):
    return [m for m in h.sent if m["type"] == "hello"]


def changes(d):
    return [json.loads(x) for x in (d / "changes.jsonl").read_text(encoding="utf-8").splitlines()]


# ------------------------------------------------------------ hello
def test_hello_lists_voice_settings_with_directions_and_no_values(tmp_path):
    h, _ = rig(tmp_path)
    hello = hellos(h)[0]
    assert PROTOCOL.errors(hello) == []
    by = {s["key"]: s for s in hello["voice_settings"]}
    vol = by["audio.speaker_volume"]
    assert [x["direction"] for x in vol["directions"]] == ["down", "up"] and vol["step"] == 10
    assert "小聲一點" in vol["directions"][0]["phrases"] and "value" not in vol
    assert [x["direction"] for x in by["features.track_sound"]["directions"]] == ["off"]
    assert [x["direction"] for x in by["privacy.wake_listening"]["directions"]] == ["off"]
    # 機體量測值、規劃中、各軸上下限不列
    assert not any(k.startswith(("calibration.", "head.limit.", "legs.limit.", "head.rest.")) for k in by)
    assert "audio.volume_cap_night" not in by and "features.track_face" not in by


def test_hello_voice_expressions_only_social_and_known(tmp_path):
    h, _ = rig(tmp_path, voice_doc={"expressions": {"love": ["眼睛給我愛心"], "happy": []}})
    hello = hellos(h)[0]
    exprs = {e["name"]: e["phrases"] for e in hello["voice_expressions"]}
    assert exprs["love"] == ["眼睛給我愛心"]
    assert "happy" not in exprs  # 使用者清掉了說法
    assert set(exprs) <= set(hello["expressions"])


def test_no_eyes_means_no_voice_expressions(tmp_path):
    h, _ = rig(tmp_path, eyes=False)
    assert "voice_expressions" not in hellos(h)[0]


def test_hello_without_settings_dir_has_no_voice_fields():
    h = make_harness()
    hello = hellos(h)[0]
    assert "voice_settings" not in hello and "voice_expressions" not in hello
    ack = h.cmd("settings_change", {"key": "audio.speaker_volume", "direction": "down"})
    assert ack["status"] == "rejected" and ack["reason"] == "unsupported"


def test_hello_is_resent_when_phrases_change(tmp_path):
    h, d = rig(tmp_path)
    n = len(hellos(h))
    (d / "voice.json").write_text(json.dumps({"schema_version": 1, "revision": 2, "expressions": {"love": ["給我愛心"]}}, ensure_ascii=False))
    h.core.voice_phrases.poll()
    h.run(1.2)
    assert len(hellos(h)) == n + 1
    assert {e["name"]: e["phrases"] for e in hellos(h)[-1]["voice_expressions"]}["love"] == ["給我愛心"]


def test_express_love_from_phrase_mapping(tmp_path):
    h, _ = rig(tmp_path)
    love = next(e for e in hellos(h)[0]["voice_expressions"] if e["name"] == "love")
    assert "眼睛給我愛心" in love["phrases"]
    ack = h.cmd("express", {"expression": love["name"], "duration_s": 5})
    assert ack["status"] == "accepted"
    assert h.core.eyes.expression == "love"


# ------------------------------------------------------------ settings_change
def test_volume_down_one_step_writes_duck_link_and_logs(tmp_path):
    h, d = rig(tmp_path)
    ack = h.cmd("settings_change", {"key": "audio.speaker_volume", "direction": "down"})
    assert ack["status"] == "accepted", ack
    assert ack["applied"] == {"key": "audio.speaker_volume", "direction": "down", "value": 90}
    assert ack["data"]["from"] == 100 and ack["data"]["to"] == 90 and ack["data"]["changed"] is True
    # 沒有語音服務在回報：不能說已生效（Nous 這時只能算 unconfirmed）
    assert ack["data"]["effective"] is False and ack["data"]["check_after_s"] == 2
    stored = json.loads((d / "settings.json").read_text(encoding="utf-8"))
    assert stored["values"]["audio.speaker_volume"] == 90 and stored["updated_by"] == "duck_link"
    last = changes(d)[-1]
    assert last["source"] == "duck_link" and last["changes"]["audio.speaker_volume"] == {"from": 100, "to": 90}


def test_volume_up_past_max_is_rejected_not_clamped(tmp_path):
    h, d = rig(tmp_path)
    ack = h.cmd("settings_change", {"key": "audio.speaker_volume", "direction": "up"})
    assert ack["status"] == "rejected" and ack["reason"] == "out_of_range"
    assert not (d / "settings.json").exists()


def test_explicit_value_must_match_direction(tmp_path):
    h, _ = rig(tmp_path)
    ok = h.cmd("settings_change", {"key": "audio.speaker_volume", "direction": "down", "value": 40})
    assert ok["status"] == "accepted" and ok["data"]["to"] == 40
    bad = h.cmd("settings_change", {"key": "audio.speaker_volume", "direction": "down", "value": 60})
    assert bad["status"] == "rejected" and bad["reason"] == "invalid"


def test_features_that_move_servos_only_turn_off(tmp_path):
    h, d = rig(tmp_path)
    on = h.cmd("settings_change", {"key": "features.track_sound", "direction": "on"})
    assert on["status"] == "rejected" and on["reason"] == "not_allowed"
    off = h.cmd("settings_change", {"key": "features.track_sound", "direction": "off"})
    assert off["status"] == "accepted" and off["data"]["to"] is False


def test_privacy_only_tightens(tmp_path):
    h, _ = rig(tmp_path)
    off = h.cmd("settings_change", {"key": "privacy.wake_listening", "direction": "off"})
    assert off["status"] == "accepted"
    on = h.cmd("settings_change", {"key": "privacy.wake_listening", "direction": "on"})
    assert on["status"] == "rejected" and on["reason"] == "privacy"


def test_safety_cap_only_goes_down(tmp_path):
    h, _ = rig(tmp_path)
    up = h.cmd("settings_change", {"key": "head.speed_deg_s", "direction": "up"})
    assert up["status"] == "rejected" and up["reason"] == "not_allowed"
    down = h.cmd("settings_change", {"key": "head.speed_deg_s", "direction": "down"})
    assert down["status"] == "accepted" and down["data"]["to"] == 25.0 and down["data"]["apply"] == "restart"


def test_measurements_planned_and_unknown_keys_are_rejected(tmp_path):
    h, d = rig(tmp_path)
    for key, reason in (("calibration.mic.front_angle_deg", "not_allowed"), ("head.limit.head_yaw.max_deg", "not_allowed"),
                        ("audio.volume_cap_night", "not_allowed"), ("audio.no_such_thing", "unknown_name")):
        ack = h.cmd("settings_change", {"key": key, "direction": "down"})
        assert ack["status"] == "rejected" and ack["reason"] == reason, (key, ack)
    assert not (d / "settings.json").exists()


# ------------------------------------------------------------ settings_get（回讀）
def test_settings_get_reports_value_effective_and_last_source(tmp_path):
    h, d = rig(tmp_path)
    h.cmd("settings_change", {"key": "eyes.brightness", "direction": "down"})
    ack = h.cmd("settings_get", {"keys": ["eyes.brightness", "calibration.mic.mount"]})
    assert ack["status"] == "accepted"
    item = ack["data"]["settings"]["eyes.brightness"]
    assert item["value"] == 0.9 and item["last_change"]["source"] == "duck_link"
    assert item["effective"] is False  # 這個測試裡 duckd 沒有回報它在用的值
    assert "voice_directions" not in ack["data"]["settings"]["calibration.mic.mount"]


def test_settings_get_effective_true_once_consumer_reports_new_value(tmp_path):
    import os

    h, d = rig(tmp_path)
    h.cmd("settings_change", {"key": "eyes.brightness", "direction": "down"})
    # 模擬 duckd 的設定回報（reader.Watcher.report 的格式）：值對了、行程還在
    (d / "applied").mkdir(exist_ok=True)
    (d / "applied" / "duckd.json").write_text(json.dumps({"service": "duckd", "pid": os.getpid(), "values": {"eyes.brightness": 0.9}}))
    ack = h.cmd("settings_get", {"keys": ["eyes.brightness"]})
    assert ack["data"]["settings"]["eyes.brightness"]["effective"] is True


def test_settings_get_default_lists_voice_keys_and_rejects_unknown(tmp_path):
    h, _ = rig(tmp_path)
    ack = h.cmd("settings_get")
    assert "audio.speaker_volume" in ack["data"]["settings"]
    bad = h.cmd("settings_get", {"keys": ["audio.nope"]})
    assert bad["status"] == "rejected" and bad["reason"] == "unknown_name"


def test_status_reports_voice_phrases(tmp_path):
    h, _ = rig(tmp_path)
    st = handle(h.core, None, {"cmd": "status"}, now=h.t)
    assert st["voice_phrases"]["settings"] > 0 and st["voice_phrases"]["problems"] == []
