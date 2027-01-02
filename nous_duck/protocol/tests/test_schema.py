"""duck-link v0 schema 測試：examples/valid.jsonl 全部通過、invalid.jsonl 全部被拒絕。

執行：uv run --with jsonschema --with pytest python -m pytest nous_duck/protocol/tests -q
"""
import importlib.util
import json
import pathlib
import re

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


# ------------------------------------------------------------ 記憶的開關（2027-01-01）
def test_memory_is_additive_two_switches_and_open_status():
    assert SCHEMA["properties"]["protocol_version"] == {"const": "0.1"}
    base = {"protocol_version": "0.1", "type": "hello", "sent_at_ms": 1, "software": "t"}

    def errors(role, memory):
        return list(VALIDATOR.iter_errors({**base, "role": role, "memory": memory}))

    for role in ("duck", "nous"):
        assert not errors(role, {"use": False, "write": True})
        for bad in ({"use": True}, {"write": True}, {"use": 1, "write": True}, {"use": True, "write": None}, True, []):
            assert errors(role, bad), bad
    for status in ("ready", "no_layer", "route_off", "not_setup", "disabled", "no_account", "no_consent", "route_disabled", "unavailable", "added_later"):
        assert not errors("nous", {"use": True, "write": True, "status": status}), status
    assert errors("nous", {"use": True, "write": True, "status": "有空白 的字"})
    assert not errors("nous", {"use": True, "write": True, "added_later": 1})  # 開放物件：之後加欄位，舊的一端忽略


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


# ------------------------------------------------------------ 充電座插座與電量回報（2026-12-24，ADR-0033 提議，不升版號）
V0_1_ACTIONS = ("status", "stop", "resume", "walk", "look", "track", "gesture", "express", "antennas", "sound", "presence",
                "where", "places", "mission_status", "settings_get", "settings_change", "go_to", "find_person",
                "return_home", "follow_me", "wait_here", "cancel_mission")


def _dock_power(**params):
    return {"protocol_version": "0.1", "type": "command", "sent_at_ms": 1, "request_id": "req_dock_0001",
            "action": "dock_power", "ttl_ms": 5000, "params": params}


def test_dock_power_only_adds_to_v0_1():
    # 只新增：原本的指令一個不少、順序不變，dock_power 接在最後；版本仍是 0.1；不放進 capabilities。
    # 舊的 duckd 收到 dock_power 驗不過 schema，回 ack rejected invalid（不是假成功）；Nous 只送給 hello 帶 dock_power 的鴨子。
    assert SCHEMA["properties"]["protocol_version"] == {"const": "0.1"}
    assert tuple(SCHEMA["$defs"]["action"]["enum"]) == V0_1_ACTIONS + (
        "dock_power", "move", "errand_list", "errand_create", "errand_cancel", "errand_notice", "errand_unattended_off",
        "errand_call_voice", "photo", "light", "show", "show_off")
    assert SCHEMA["$defs"]["hello"]["properties"]["dock_power"]["type"] == "boolean"
    assert "dock_power" not in SCHEMA["$defs"]["capabilities"]["propertyNames"]["enum"]


def test_dock_power_states_and_unknown_needs_why():
    # 「不知道」一定要說為什麼；有分類的讀值一定要帶讀值多舊，而且不能帶 why（避免「drawing 但其實過期」這種矛盾）
    states = SCHEMA["$defs"]["dock_power_params"]["properties"]["state"]["enum"]
    assert states == ["drawing", "idle", "plug_off", "foreign_load", "unknown"]
    assert not list(VALIDATOR.iter_errors(_dock_power(state="unknown", why="hub_unreachable")))
    assert list(VALIDATOR.iter_errors(_dock_power(state="unknown")))
    for s in ("drawing", "idle", "plug_off", "foreign_load"):
        assert not list(VALIDATOR.iter_errors(_dock_power(state=s, reading_age_s=3, valid_s=90))), s
        assert list(VALIDATOR.iter_errors(_dock_power(state=s))), s
        assert list(VALIDATOR.iter_errors(_dock_power(state=s, reading_age_s=3))), s  # 缺 valid_s
        assert list(VALIDATOR.iter_errors(_dock_power(state=s, reading_age_s=3, valid_s=90, why="stale"))), s


def test_dock_power_carries_no_device_identity():
    # 隱私：插座的設備 ID、名稱、中控位址只留在 Nous 本機設定，協定裡沒有位置放它們
    props = set(SCHEMA["$defs"]["dock_power_params"]["properties"])
    assert props == {"state", "watts", "plug_on", "reading_age_s", "source", "valid_s", "evidence_age_s", "why"}
    assert SCHEMA["$defs"]["dock_power_params"]["additionalProperties"] is False
    assert list(VALIDATOR.iter_errors(_dock_power(state="idle", reading_age_s=1, valid_s=90, name="plug")))


def test_pi_power_has_no_voltage_field():
    # Pi 4 沒有 5 V 輸入的電壓讀值，只有 get_throttled 旗標：schema 刻意不給電壓欄位，免得有人填估計值
    pi = SCHEMA["$defs"]["pi_power"]
    assert pi["additionalProperties"] is False
    assert set(pi["properties"]) == {"undervoltage_now", "undervoltage_since_boot", "throttled_now", "throttled_since_boot",
                                     "raw", "source", "age_s", "supply"}
    assert list(VALIDATOR.iter_errors({"protocol_version": "0.1", "type": "state", "sent_at_ms": 1, "mode": "holding",
                                       "control_source": "none", "capabilities": {}, "faults": [],
                                       "pi_power": {"voltage_v": 5.0}}))
    assert set(pi["properties"]["supply"]["enum"]) == {"shared_servo_battery", "separate_unmetered", "unknown"}


def test_battery_fields_are_additive_and_charging_stays_tri_state():
    # 原本的三個欄位不變；charging 仍是 true／false／null（null＝不知道，不是沒在充）
    props = SCHEMA["$defs"]["state"]["properties"]["battery"]["properties"]
    assert props["voltage_v"] == {"type": "number"}
    assert props["source"] == {"enum": ["servo_bus", "sensor", "none"]}
    assert props["charging"] == {"type": ["boolean", "null"]}
    # 電量預警叫 alert_level，不叫 level：ADR-0012 §8 的 level 是 L0～L4 回家等級，那還沒有
    assert "level" not in props and props["alert_level"]["enum"] == ["ok", "warn", "critical", None]
    assert "charge_percent" not in props and "percent" not in props


def test_rest_reading_fields_come_together_and_never_empty():
    rows = (ROOT / "examples" / "valid.jsonl").read_text(encoding="utf-8").splitlines()
    msg = next(m for m in map(json.loads, rows) if "rest_voltage_v" in (m.get("battery") or {}))
    assert not list(VALIDATOR.iter_errors(msg)) and "voltage_v" not in msg["battery"]
    for key in ("rest_voltage_v", "rest_reading_age_s"):
        alone = {**msg, "battery": {k: v for k, v in msg["battery"].items() if k != key}}
        assert list(VALIDATOR.iter_errors(alone)), key
        assert list(VALIDATOR.iter_errors({**msg, "battery": {**msg["battery"], key: None}})), key
    assert list(VALIDATOR.iter_errors({**msg, "battery": {**msg["battery"], "rest_voltage_v": 0}}))
    # 太舊也照實帶，由 Nous 判斷
    assert not list(VALIDATOR.iter_errors({**msg, "battery": {**msg["battery"], "rest_reading_age_s": 36000}}))


def test_dock_power_classified_reading_needs_numeric_age():
    # 有分類的讀值，鴨子要用 reading_age_s 算 charging_age_s：不能是 null；unknown 時可以是 null
    for s in ("drawing", "idle", "plug_off", "foreign_load"):
        assert list(VALIDATOR.iter_errors(_dock_power(state=s, reading_age_s=None, valid_s=90))), s
        assert list(VALIDATOR.iter_errors(_dock_power(state=s, reading_age_s=-1, valid_s=90))), s
    assert not list(VALIDATOR.iter_errors(_dock_power(state="unknown", why="stale", reading_age_s=None)))


def test_dock_power_validity_window_by_path():
    # 雲端讀值稀疏（中控背景至少 300 s 一次），固定 90 s 過期會讓 charging 一直跳成 null：有效時間由 Nous 依路徑給，10～900 s
    for v in (90, 360, 900, 10):
        assert not list(VALIDATOR.iter_errors(_dock_power(state="drawing", reading_age_s=3, valid_s=v))), v
    for v in (9, 901, None, "90"):
        assert list(VALIDATOR.iter_errors(_dock_power(state="drawing", reading_age_s=3, valid_s=v))), v


def test_move_and_relative_look_are_additive_to_v0_1():
    # ADR-0034（2026-12-24）：只新增 move、look.relative、hello.move_limits／look_relative、ack.cause；版本仍是 0.1。
    assert SCHEMA["properties"]["protocol_version"] == {"const": "0.1"}
    actions = SCHEMA["$defs"]["action"]["enum"]
    assert "move" in actions and len(set(actions)) == len(actions)
    hello = SCHEMA["$defs"]["hello"]
    assert "move_limits" not in hello.get("required", []) and "look_relative" not in hello.get("required", [])
    assert "relative" not in SCHEMA["$defs"]["look_params"].get("required", [])
    # 一則沒有新欄位的舊 look 照樣合法
    old_look = {"protocol_version": "0.1", "type": "command", "sent_at_ms": 1, "request_id": "req_00000001", "action": "look", "ttl_ms": 3000, "params": {"head_yaw": 0.3}}
    assert not list(VALIDATOR.iter_errors(old_look))


def test_move_has_no_velocity_or_duration_stream():
    # move 只給距離或角度，不收速度向量、時間或關節（Nous 不串流控制量，ADR-0001 §4）。
    props = set(SCHEMA["$defs"]["move_params"]["properties"])
    assert props == {"distance_m", "turn_deg", "speed_mps"}
    assert SCHEMA["$defs"]["move_params"]["additionalProperties"] is False


def test_move_result_uses_existing_walk_done_event():
    assert "walk_done" in SCHEMA["$defs"]["event"]["properties"]["event"]["enum"]
    assert any(m.get("event") == "walk_done" and m.get("data", {}).get("kind") == "move" for m in _lines("valid.jsonl"))


def test_dock_power_evidence_age_is_optional_and_numeric():
    """ADR-0033 §6 修訂：分類所依據的最舊讀值有多舊。沒帶仍合法（舊的送出端），unknown 不能帶。"""
    ok = dict(state="drawing", reading_age_s=2, valid_s=90)
    assert not list(VALIDATOR.iter_errors(_dock_power(**ok)))
    for v in (0, 17.5, 400):
        assert not list(VALIDATOR.iter_errors(_dock_power(**ok, evidence_age_s=v))), v
    for v in (-1, None, "17"):
        assert list(VALIDATOR.iter_errors(_dock_power(**ok, evidence_age_s=v))), v
    assert list(VALIDATOR.iter_errors(_dock_power(state="unknown", why="stale", evidence_age_s=17)))


def test_battery_charging_why_is_open_name():
    """charging_why 只是說明用：多一個原因不能讓舊的 Nous 丟掉整則 state（ADR-0033 §10）。"""
    rows = (ROOT / "examples" / "valid.jsonl").read_text(encoding="utf-8").splitlines()
    msg = next(m for m in map(json.loads, rows) if (m.get("battery") or {}).get("charging_why"))
    for why, ok in (("in_mission", True), ("away_from_dock", True), (None, True), ("future_reason", True), ("Not A Name", False), (3, False)):
        msg["battery"]["charging_why"] = why
        assert (not list(VALIDATOR.iter_errors(msg))) is ok, why


# ------------------------------------------------------------ 隱私模式回報（2026-12-24，ADR-0006、ADR-0011，不升版號）
def test_privacy_mode_is_optional_open_and_state_only():
    # 選填、只在 state（鴨子 → Nous）；不是列舉：以後多一個模式時，舊的 Nous 不會丟掉整則 state。
    assert SCHEMA["properties"]["protocol_version"] == {"const": "0.1"}
    state = SCHEMA["$defs"]["state"]
    assert state["properties"]["privacy_mode"]["$ref"] == "#/$defs/name"
    assert "enum" not in state["properties"]["privacy_mode"] and "privacy_mode" not in state["required"]
    holders = [k for k, d in SCHEMA["$defs"].items() if "privacy_mode" in json.dumps(d)]
    assert holders == ["state"]
    base = {"protocol_version": "0.1", "type": "state", "sent_at_ms": 1, "mode": "docked", "control_source": "none",
            "capabilities": {}, "faults": []}
    for mode in ("normal", "guest", "night", "full", "a_later_mode"):
        assert not list(VALIDATOR.iter_errors({**base, "privacy_mode": mode})), mode
    assert not list(VALIDATOR.iter_errors(base))


# ------------------------------------------------------------ 委託單（2026-12-24，ADR-0035，不升版號）
ERRAND_ACTIONS = {"errand_list", "errand_create", "errand_cancel", "errand_notice", "errand_unattended_off"}


def _sub(name):
    return jsonschema.Draft202012Validator({"$ref": f"#/$defs/{name}", "$defs": SCHEMA["$defs"]})


def test_errands_are_additive_to_v0_1():
    assert SCHEMA["properties"]["protocol_version"] == {"const": "0.1"}
    assert "errands" not in SCHEMA["$defs"]["hello"]["required"]
    assert "additionalProperties" not in SCHEMA["$defs"]["hello"]["properties"]["errands"]
    # 沒有新的 ack reason：舊的 Nous 不會因此丟掉 ack；細的原因放 cause（開放的 name）
    assert not [r for r in SCHEMA["$defs"]["reason"]["enum"] if r.startswith("errand")]


def test_nous_cannot_start_an_errand_or_open_the_switch():
    # 只有這六個指令：沒有「執行」，總開關只能關（ADR-0035 §3.1、§10.1）。errand_call_voice 只能回應鴨子發起的那一次叫人
    assert {a for a in SCHEMA["$defs"]["action"]["enum"] if "errand" in a} == ERRAND_ACTIONS | {"errand_call_voice"}


def test_errands_carry_no_person():
    # 沒有姓名、稱呼、備註欄（ADR-0035 §3.2）
    assert set(SCHEMA["$defs"]["errand_create_params"]["properties"]) == {"kind", "place", "due_at_ms"}
    assert SCHEMA["$defs"]["errand_create_params"]["additionalProperties"] is False
    assert set(SCHEMA["$defs"]["errand"]["properties"]) == {
        "errand_id", "kind", "place", "due_at_ms", "state", "source", "notice_accepted", "reason", "call"}


def test_errand_state_and_source_are_open_names():
    # 以後多一個狀態時，舊的 Nous 不會丟掉整則事件；不認得的狀態也不能當成完成（說明在 README）
    for key in ("kind", "state", "source", "reason"):
        spec = SCHEMA["$defs"]["errand"]["properties"][key]
        assert spec["$ref"] == "#/$defs/name" and "enum" not in spec, key


def test_errand_states_match_duckd_store():
    # duckd 存 ended＋result，送出時把 result 直接當 state（README 的對照表）。兩邊的名稱改了一邊就會在這裡失敗
    spec = importlib.util.spec_from_file_location("duckd_errands", ROOT.parent / "robot" / "duckd" / "duckd" / "errands.py")
    duckd = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(duckd)
    expected = (set(duckd.STATES) - {duckd.ENDED}) | set(duckd.RESULTS)
    listed = SCHEMA["$defs"]["errand"]["properties"]["state"]["description"].split("Known values: ")[1].split(". ")[0]
    assert set(re.findall(r"[a-z]+", listed)) - {"not", "ended"} == expected
    for name in ("README.md", "README.en.md"):
        row = next(line for line in (ROOT / name).read_text(encoding="utf-8").splitlines() if line.startswith("| `state` |"))
        assert {s for s in expected if f"`{s}`" in row} == expected, name


def test_errand_ack_data_examples_match_their_definitions():
    # ack 沒有寫是哪個指令，整則驗證管不到 data，所以範例另外照子定義驗
    asked = {m["request_id"]: m["action"] for m in _lines("valid.jsonl") if m["type"] == "command" and m["action"] in ERRAND_ACTIONS}
    seen = set()
    for msg in _lines("valid.jsonl"):
        action = asked.get(msg.get("request_id")) if msg["type"] == "ack" else None
        if action is None:
            continue
        seen.add(action)
        data = msg.get("data")
        if action == "errand_list":
            assert not list(_sub("errand_list_data").iter_errors(data))
        elif action in ("errand_create", "errand_cancel"):
            assert not list(_sub("errand").iter_errors(data["errand"]))
        elif action == "errand_unattended_off":
            assert data["unattended"]["enabled"] is False and not list(_sub("errand_unattended").iter_errors(data["unattended"]))
    assert seen == ERRAND_ACTIONS


def test_fifty_errands_fit_in_one_frame():
    # 兩端的 WebSocket 一框上限都是 64 KiB：50 張待執行＋最近 50 張已結束，每個欄位都取最長仍放得下
    n = 9_999_999_999_999
    errand = {"errand_id": "e" * 64, "kind": "k" * 48, "place": "p" * 48, "due_at_ms": n, "state": "s" * 48,
              "source": "s" * 48, "notice_accepted": False, "reason": "r" * 48,
              "call": {"result": "c" * 48, "calls": 20, "where": "w" * 48}}
    data = {"errands": [errand] * 100, "unattended": {"enabled": False, "changed_at_ms": n}}
    assert not list(_sub("errand_list_data").iter_errors(data))
    ack = {"protocol_version": "0.1", "type": "ack", "sent_at_ms": n, "request_id": "r" * 64, "status": "accepted", "data": data}
    assert len(json.dumps(ack).encode()) < 64 * 1024


# ------------------------------------------------------------ 叫人時由 Nous 說名字（2026-12-25，提案，不升版號）
def test_errand_call_voice_is_additive_and_carries_no_person_or_text():
    assert SCHEMA["properties"]["protocol_version"] == {"const": "0.1"}
    assert "required" not in SCHEMA["$defs"]["hello"]["properties"]["errands"]
    assert "call" not in SCHEMA["$defs"]["errand"]["required"]
    # 沒有姓名，也沒有要說的句子；指令的欄位是封閉的，多帶會被拒
    params = SCHEMA["$defs"]["errand_call_voice_params"]
    assert set(params["properties"]) == {"errand_id", "call_id", "n", "phase"} and params["additionalProperties"] is False
    assert set(SCHEMA["$defs"]["errand_call"]["properties"]) == {
        "errand_id", "call_id", "n", "place", "where", "reply_within_ms", "finish_within_ms"}
    assert set(SCHEMA["$defs"]["errand_call_result"]["properties"]) == {"result", "calls", "where"}


def test_errand_call_results_match_duckd():
    # duckd 的 CALL_RESULTS 改了，這裡就會失敗。只讀那一行，不載入整個模組。unconfirmed 是提案，duckd 還沒加（加了也通過）
    source = (ROOT.parent / "robot" / "duckd" / "duckd" / "errand_launch.py").read_text(encoding="utf-8")
    codes = set(re.findall(r'"([a-z_]+)"', re.search(r"^CALL_RESULTS = \((.*)\)$", source, re.M).group(1))) | {"unconfirmed"}
    spec = SCHEMA["$defs"]["errand_call_result"]["properties"]["result"]
    assert "enum" not in spec
    assert set(re.findall(r"[a-z_]+", spec["description"].split("Known values: ")[1])) == codes
    for name in ("README.md", "README.en.md"):
        line = next(l for l in (ROOT / name).read_text(encoding="utf-8").splitlines() if l.startswith("- `result` "))
        assert all(f"`{c}`" in line for c in codes), name


# ------------------------------------------------------------ 對話裡拍一張（2026-12-26，不升版號，ADR-0039）
def _photo(**extra):
    return {"protocol_version": "0.1", "type": "photo", "sent_at_ms": 9_999_999_999_999, "request_id": "r" * 64, "want": "photo", "ok": True,
            "mock": True, "jpeg_b64": "A" * 58668, "width": 640, "height": 360, "age_s": 12.345, "luma": 141.2, "chroma": 123.4, **extra}


def test_photo_is_additive_to_v0_1():
    assert SCHEMA["properties"]["protocol_version"] == {"const": "0.1"}
    assert "photo" not in SCHEMA["$defs"]["hello"]["required"]
    # 照片不走會被快取、重送或記錄的 ack 與 event
    assert "photo" not in SCHEMA["$defs"]["event"]["properties"]["event"]["enum"]


def test_largest_photo_fits_in_one_frame_and_larger_is_rejected():
    assert not list(VALIDATOR.iter_errors(_photo()))
    assert len(json.dumps(_photo()).encode()) < 64 * 1024
    assert list(VALIDATOR.iter_errors(_photo(jpeg_b64="A" * 58672)))


def test_photo_size_limit_matches_camera_service():
    source = (ROOT.parent / "robot" / "perception" / "duck_perception" / "photo.py").read_text(encoding="utf-8")
    jpeg = int(re.search(r"^MAX_JPEG_BYTES = ([0-9_]+)$", source, re.M).group(1))
    assert SCHEMA["$defs"]["photo"]["properties"]["jpeg_b64"]["maxLength"] == -(-jpeg // 3) * 4


def test_photo_reasons_are_open_and_documented():
    source = (ROOT.parent / "robot" / "perception" / "duck_perception" / "photo.py").read_text(encoding="utf-8")
    codes = set(re.findall(r'"([a-z_]+)"', re.search(r"^REASONS = \((.*)\)$", source, re.M).group(1))) | {"cancelled", "moving"}  # 後兩個由 duckd 給
    spec = SCHEMA["$defs"]["photo"]["properties"]["reason"]
    assert "enum" not in spec and set(re.findall(r"[a-z_]+", spec["description"].split("Known values: ")[1])) == codes
    for name in ("README.md", "README.en.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert all(f"| `{c}` |" in text for c in codes), name


def test_validation_message_would_leak_the_picture():
    """為什麼文件要求「驗證失敗只記欄位名稱與原因」：jsonschema 的 message 會帶著照片內容。"""
    [error] = [e for e in VALIDATOR.iter_errors(_photo(jpeg_b64="A" * 58672)) for e in ([e] if not e.context else e.context) if "jpeg_b64" in e.absolute_path]
    assert "AAAA" in error.message
    assert (list(error.absolute_path), error.validator) == (["jpeg_b64"], "maxLength")


# ------------------------------------------------------------ 鴨子燈（2026-12-27，不升版號）
def test_light_is_additive_and_stays_open():
    assert SCHEMA["properties"]["protocol_version"] == {"const": "0.1"}
    hello, state = (SCHEMA["$defs"][k] for k in ("hello", "state"))
    assert "light" not in hello["required"] and "light" not in state["required"]
    # 不放進 capabilities：項目名稱是封閉的，多一項會讓舊的 Nous 丟掉整則 hello 與 state
    assert "light" not in SCHEMA["$defs"]["capabilities"]["propertyNames"]["enum"]
    # 兩個物件保持開放，以後加欄位不會讓舊的 Nous 丟掉整則；指令的欄位是封閉的
    for spec in (hello["properties"]["light"], state["properties"]["light"]):
        assert "additionalProperties" not in spec
    assert SCHEMA["$defs"]["light_params"]["additionalProperties"] is False


def test_state_move_is_additive_open_and_explains_only():
    state = SCHEMA["$defs"]["state"]
    spec = state["properties"]["move"]
    assert "move" not in state["required"] and "additionalProperties" not in state and "additionalProperties" not in spec
    assert "always decided by the duck" in spec["description"]
    # 不是列舉：以後多一個原因，舊的 Nous 不會因此丟掉整則 state
    assert spec["properties"]["reason"]["$ref"] == "#/$defs/name"


def test_state_move_reasons_are_documented_in_both_languages():
    root = ROOT.parent
    zh, en = ((ROOT / n).read_text(encoding="utf-8") for n in ("README.md", "README.en.md"))
    src = (root / "robot/duckd/duckd/voice_move.py").read_text(encoding="utf-8")
    body = src.split("def _blocked_code")[1].split("def _busy_code")[0]
    codes = set(re.findall(r'return "([a-z_]+)"', body))
    assert codes == {"move_not_available", "move_disabled", "estop_latched", "fallen", "head_not_engaged"}
    # 其餘來自 _body_code、傾角、開履帶的檢查與本機保護
    codes |= {"low_voltage", "voltage_unknown", "throttled", "tilt", "tilt_unknown", "imu_unavailable", "imu_bias_not_ready",
              "imu_calibration_invalid", "low_battery", "overheat", "hardware_fault"}
    tables = [{c for l in t.split("**`state.move`**")[1].splitlines()[:25] if l.startswith("    | `")
               for c in re.findall(r"`([a-z_]+)`", l.split("|")[1])} - {"reason"} for t in (zh, en)]
    assert tables[0] == tables[1] == codes


def test_light_causes_match_duckd_and_docs():
    duckd = ROOT.parent / "robot" / "duckd" / "duckd"
    source = "".join((duckd / n).read_text(encoding="utf-8") for n in ("light.py", "core.py"))
    codes = set(re.findall(r'"(light_(?:disabled|closed|[a-z]+_failed|[a-z]+_mismatch))"', source))
    assert codes == {"light_disabled", "light_closed", "light_open_failed", "light_write_failed", "light_readback_mismatch"}
    for name in ("README.md", "README.en.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert all(f"| `{c}` |" in text for c in codes), name


# ------------------------------------------------------------ 投影在地面上（2026-12-30，不升版號，ADR-0040）
PROJECTOR = ROOT.parent / "robot" / "projector" / "duck_projector"


def _show(**params):
    return {"protocol_version": "0.1", "type": "command", "sent_at_ms": 1, "request_id": "req_show_0001", "action": "show", "ttl_ms": 5000, "params": params}


def test_projector_is_additive_and_stays_open():
    assert SCHEMA["properties"]["protocol_version"] == {"const": "0.1"}
    hello, state = (SCHEMA["$defs"][k] for k in ("hello", "state"))
    assert "projector" not in hello["required"] and "projector" not in state["required"]
    assert "projector" not in SCHEMA["$defs"]["capabilities"]["propertyNames"]["enum"]
    for spec in (hello["properties"]["projector"], state["properties"]["projector"], SCHEMA["$defs"]["show_result"]):
        assert "additionalProperties" not in spec
    # 停留、方向、亮度是鴨子的設定，不在指令裡
    assert [set(v["properties"]) for v in SCHEMA["$defs"]["show_params"]["oneOf"]] == [{"kind", "title", "lines", "icon"}, {"kind", "jpeg_b64"}, {"kind"}]
    assert all(v["additionalProperties"] is False for v in SCHEMA["$defs"]["show_params"]["oneOf"])


def test_projector_codes_match_the_module_and_both_readmes():
    """模組會送出的代號、中英文件的表格，三邊要一樣。"""
    content, control = ((PROJECTOR / n).read_text(encoding="utf-8") for n in ("content.py", "controller.py"))
    src = content + control + "".join((PROJECTOR / n).read_text(encoding="utf-8") for n in ("render.py", "output.py", "stage.py"))
    causes = set(re.findall(r'ContentError\("([a-z_]+)"', src)) | {"projector_disabled", "projector_closed", "low_battery", "renderer_missing", "font_missing", "hdmi_disconnected", "hdmi_unknown", "screen_unavailable"}
    for name, key in (("README.md", "把畫面投影在地面上"), ("README.en.md", "Projecting a picture on the floor")):
        text = (ROOT / name).read_text(encoding="utf-8").split(f"## {key}")[1].split("\n## ")[0]
        ack, result, ended = (re.findall(r"^\| `([a-z_]+)` \|(?: `([a-z_]+)` \|)?", part, re.M) for part in
                              (text.split("**`ack`**")[1].split("- **`show_result`**")[0], text.split("- **`show_result`**")[1].split("- **`show_ended`**")[0],
                               text.split("- **`show_ended`**")[1].split("**`state.projector`**")[0]))
        ack = [row for row in ack if row[0] != "reason"]  # 表頭
        result, ended = ([row for row in t if row[0] != "reason"] for t in (result, ended))
        assert {c for _, c in ack} == causes, name
        for reason, _ in ack:
            assert reason in SCHEMA["$defs"]["reason"]["enum"]
        for code, _ in (*result, *ended):
            assert f'"{code}"' in src or code in ("requested", "local"), (name, code)
        assert {c for c, _ in result} == {"superseded", "cancelled", "power_failed", "render_failed", "screen_unavailable", "screen_write_failed", "hdmi_disconnected", "timeout", "low_battery"}
        assert {c for c, _ in ended} == {"hold", "requested", "local", "max_on", "hdmi_disconnected", "disabled", "screen_failed", "shutdown", "low_battery"}


def test_show_image_limit_is_the_photo_limit_and_fits_one_frame():
    limit = SCHEMA["$defs"]["show_params"]["oneOf"][1]["properties"]["jpeg_b64"]["maxLength"]
    assert limit == SCHEMA["$defs"]["photo"]["properties"]["jpeg_b64"]["maxLength"]
    assert int(re.search(r"^JPEG_BYTES = ([0-9_]+)", (PROJECTOR / "content.py").read_text(encoding="utf-8"), re.M).group(1)) == limit // 4 * 3 - 1
    assert not list(VALIDATOR.iter_errors(_show(kind="image", jpeg_b64="A" * limit)))
    assert len(json.dumps(_show(kind="image", jpeg_b64="A" * limit)).encode()) < 64 * 1024


def test_show_text_samples_count_code_points():
    data = json.loads((ROOT / "examples" / "show-text.json").read_text(encoding="utf-8"))["samples"]
    assert all(len(s["text"]) == s["code_points"] for s in data)  # Python 的 len 就是 code point
    assert any(len(s["text"].encode("utf-16-le")) // 2 != s["code_points"] for s in data)  # 至少一個會抓到 JavaScript 的 length
    # schema 的長度只是訊息的上限，比鴨子的限制寬；真正的限制在 hello.projector.card
    card = SCHEMA["$defs"]["show_params"]["oneOf"][0]["properties"]
    src = (PROJECTOR / "content.py").read_text(encoding="utf-8")
    title, lines, line = map(int, re.search(r"^TITLE_CHARS, LINES, LINE_CHARS = (\d+), (\d+), (\d+)", src, re.M).groups())
    assert card["title"]["maxLength"] > title and card["lines"]["maxItems"] > lines and card["lines"]["items"]["maxLength"] > line
