"""duck-link v0 schema 測試：examples/valid.jsonl 全部通過、invalid.jsonl 全部被拒絕。

執行：uv run --with jsonschema --with pytest python -m pytest nous_duck/protocol/tests -q
"""
import json
import pathlib

import jsonschema
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "schemas" / "duck-link.v0.schema.json").read_text(encoding="utf-8"))
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA)


def _lines(name):
    text = (ROOT / "examples" / name).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def test_schema_itself_is_valid():
    jsonschema.Draft202012Validator.check_schema(SCHEMA)


@pytest.mark.parametrize("msg", _lines("valid.jsonl"), ids=lambda m: f"{m['type']}:{m.get('action', m.get('event', ''))}")
def test_valid_examples(msg):
    errors = list(VALIDATOR.iter_errors(msg))
    assert not errors, [e.message for e in errors]


@pytest.mark.parametrize("msg", _lines("invalid.jsonl"), ids=lambda m: f"{m['type']}:{m.get('action', m.get('event', m.get('mode', '')))}")
def test_invalid_examples(msg):
    assert list(VALIDATOR.iter_errors(msg)), "應該被 schema 拒絕"


def test_every_action_has_a_valid_example_or_is_listed():
    actions = set(SCHEMA["$defs"]["action"]["enum"])
    assert {"status", "stop", "walk", "look", "gesture"} <= actions
    # 刻意不提供的操作（ADR-0001 §4）不能出現在協定裡
    assert not actions & {"torque_off", "reboot", "shutdown", "set_offset", "set_id", "joint_stream", "estop_clear"}


def test_moves_carry_no_motion_details():
    # 0.2：具名動作只把「名稱＋說法」交給 Nous；角度與時間留在鴨子（ADR-0001：Nous 不送關節角度）
    item = SCHEMA["$defs"]["moves"]["items"]
    assert set(item["properties"]) == {"name", "label", "phrases"}
    assert item["additionalProperties"] is False



def test_moves_are_additive_to_v0_1():
    # 具名動作不升版號：舊的一端遇到不認得的版本會丟訊息或斷線（duckd 丟掉 heartbeat 會因租約到期而停下），
    # 所以只加「舊的一端會忽略」的 hello 欄位；對應表改了就重送 hello
    assert SCHEMA["properties"]["protocol_version"] == {"const": "0.1"}
    assert "moves" in SCHEMA["$defs"]["hello"]["properties"]
    assert "moves" not in SCHEMA["$defs"]["capabilities"]["propertyNames"]["enum"]
    assert "moves_changed" not in SCHEMA["$defs"]["event"]["properties"]["event"]["enum"]


MOVE_TEXT = json.loads((ROOT / "examples" / "move-text.json").read_text(encoding="utf-8"))


def _hello_with(text):
    return {"protocol_version": "0.1", "type": "hello", "sent_at_ms": 1, "role": "duck", "software": "t",
            "moves": [{"name": "m", "label": "抬頭", "phrases": [text]}]}


def test_move_text_rule_matches_shared_file():
    # 三層（設定頁、schema、AIOS）用同一份規則：schema 的 pattern 與長度要和 examples/move-text.json 一字不差
    d = SCHEMA["$defs"]["move_text"]
    assert d["pattern"] == MOVE_TEXT["pattern"]
    assert (d["minLength"], d["maxLength"]) == (MOVE_TEXT["min_length"], MOVE_TEXT["max_length"])


@pytest.mark.parametrize("text", MOVE_TEXT["accept"])
def test_move_text_accepted(text):
    assert not list(VALIDATOR.iter_errors(_hello_with(text)))
    hello = _hello_with("抬頭")
    hello["moves"][0]["label"] = text
    assert not list(VALIDATOR.iter_errors(hello))


@pytest.mark.parametrize("sample", MOVE_TEXT["reject"], ids=lambda s: s["why"])
def test_move_text_rejected(sample):
    assert list(VALIDATOR.iter_errors(_hello_with(sample["text"]))), sample["why"]
    hello = _hello_with("抬頭")
    hello["moves"][0]["label"] = sample["text"]
    assert list(VALIDATOR.iter_errors(hello)), sample["why"]


# ------------------------------------------------------------ 用說的改設定（2026-12-04，ADR-0021）
def test_voice_settings_are_additive_to_v0_1():
    # 不升版號、不放進 capabilities：只加舊的一端會忽略的 hello 欄位，加兩個新的 action（舊的 Nous 不會送）
    hello = SCHEMA["$defs"]["hello"]["properties"]
    assert {"voice_settings", "voice_expressions"} <= set(hello)
    assert not {"voice_settings", "voice_expressions", "settings"} & set(SCHEMA["$defs"]["capabilities"]["propertyNames"]["enum"])
    assert {"settings_get", "settings_change"} <= set(SCHEMA["$defs"]["action"]["enum"])
    assert "not_allowed" in SCHEMA["$defs"]["reason"]["enum"]


def test_voice_settings_carry_no_current_value():
    # hello 只說「能改哪些、往哪個方向、怎麼說」；目前的值要用 settings_get 讀（回讀確認），hello 不能拿來當值
    item = SCHEMA["$defs"]["voice_settings"]["items"]
    assert "value" not in item["properties"] and item["additionalProperties"] is False


def test_settings_change_has_no_source_or_force_field():
    # 來源固定是 duck_link（鴨子端決定），Nous 不能自稱 local_cli 或要求放寬
    then = next(c["then"] for c in SCHEMA["$defs"]["command"]["allOf"] if c["if"]["properties"]["action"].get("const") == "settings_change")
    assert set(then["properties"]["params"]["properties"]) == {"key", "direction", "value"}


@pytest.mark.parametrize("sample", MOVE_TEXT["reject"], ids=lambda s: s["why"])
def test_voice_phrases_use_move_text_rule(sample):
    base = {"protocol_version": "0.1", "type": "hello", "sent_at_ms": 1, "role": "duck", "software": "t"}
    setting = {**base, "voice_settings": [{"key": "audio.speaker_volume", "label": "喇叭音量", "type": "number",
                                           "directions": [{"direction": "down", "phrases": [sample["text"]]}]}]}
    expr = {**base, "voice_expressions": [{"name": "love", "label": "愛心", "phrases": [sample["text"]]}]}
    assert list(VALIDATOR.iter_errors(setting)), sample["why"]
    assert list(VALIDATOR.iter_errors(expr)), sample["why"]


# ------------------------------------------------------------ 說話時的情緒表情（2026-12-04，ADR-0023）
def test_speech_emotions_are_additive_to_v0_1():
    # 不升版號、不放進 capabilities：hello 多一個舊的一端會忽略的欄位；express 多一個可省略的 until。
    # 舊的 duckd 會拒收帶 until 的 express（params 不收多的欄位），所以 Nous 只對 hello 帶 speech_emotions 的鴨子送 until。
    assert SCHEMA["properties"]["protocol_version"] == {"const": "0.1"}
    assert "speech_emotions" in SCHEMA["$defs"]["hello"]["properties"]
    assert "speech_emotions" not in SCHEMA["$defs"]["capabilities"]["propertyNames"]["enum"]
    then = next(c["then"] for c in SCHEMA["$defs"]["command"]["allOf"] if c["if"]["properties"]["action"].get("const") == "express")
    params = then["properties"]["params"]
    assert set(params["properties"]) == {"expression", "duration_s", "until"}
    assert params["properties"]["until"] == {"const": "speech_end", "description": params["properties"]["until"]["description"]}
    assert params["required"] == ["expression"] and params["additionalProperties"] is False


# ------------------------------------------------------------ 喚醒後等你開口的時間（2026-12-04）
def test_wake_silence_is_additive_integer_10_to_60():
    # 不升版號、不放進 capabilities：兩端的 hello 都可以帶；鴨子送設定值，Nous 回報在用的值（回讀）。
    assert SCHEMA["properties"]["protocol_version"] == {"const": "0.1"}
    prop = SCHEMA["$defs"]["hello"]["properties"]["wake_silence_s"]
    assert (prop["type"], prop["minimum"], prop["maximum"]) == ("integer", 10, 60)
    base = {"protocol_version": "0.1", "type": "hello", "sent_at_ms": 1, "software": "t"}
    for role in ("duck", "nous"):
        assert not list(VALIDATOR.iter_errors({**base, "role": role, "wake_silence_s": 10}))
        assert not list(VALIDATOR.iter_errors({**base, "role": role, "wake_silence_s": 60}))
        for bad in (9, 61, 12.5, "10"):
            assert list(VALIDATOR.iter_errors({**base, "role": role, "wake_silence_s": bad})), bad


# ADR-0032「用說的叫鴨子去家裡某處（在場版）」的 ack 原因（2026-12-21，不升版號，見 README「版本規則」）。
VOICE_GO_TO_REASONS = ("not_present", "voice_not_listening", "no_path", "forbidden", "too_far_distance",
                       "too_far_uncertain", "dock_not_installed", "no_dock", "already_there", "cancelled")
V0_1_REASONS = ("unsupported", "invalid", "expired", "out_of_range", "estop_latched", "fallen", "not_standing",
                "paused", "controller_active", "link_degraded", "busy_mission", "no_mission", "unknown_name",
                "privacy", "hardware_fault", "low_battery", "overheat", "not_localized", "internal", "not_allowed")


def test_voice_go_to_reasons_only_add_to_the_enum():
    # 只新增：原本的 20 個值一個不少、順序不變，新的 10 個接在後面；版本仍是 0.1。
    assert SCHEMA["properties"]["protocol_version"] == {"const": "0.1"}
    enum = SCHEMA["$defs"]["reason"]["enum"]
    assert tuple(enum) == V0_1_REASONS + VOICE_GO_TO_REASONS
    assert len(set(enum)) == len(enum)
    for reason in VOICE_GO_TO_REASONS:
        assert any(m.get("type") == "ack" and m.get("reason") == reason for m in _lines("valid.jsonl")), reason


def test_tapgo_codes_are_not_ack_reasons():
    # tapgo 的精確代碼（pose_unknown、too_far 這種沒對過的名字）不能直接當 reason，要放 detail。
    base = {"protocol_version": "0.1", "type": "ack", "sent_at_ms": 1, "request_id": "req_1", "status": "rejected"}
    for code in ("pose_unknown", "busy", "already_here", "too_far", "unknown_area", "operator_driving"):
        assert list(VALIDATOR.iter_errors({**base, "reason": code})), code
        assert not list(VALIDATOR.iter_errors({**base, "reason": "no_path", "detail": code}))
