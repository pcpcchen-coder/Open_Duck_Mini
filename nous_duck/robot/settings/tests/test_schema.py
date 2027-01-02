"""schema：每一項都有預設值與範圍、未實作的不能寫、安全項目不在裡面、和其他模組的常數一致。"""
import json
import re
from pathlib import Path

import pytest

from duck_settings import schema
from duck_settings.schema import BY_KEY, SETTINGS, SettingError

ROBOT = Path(__file__).resolve().parents[2]


def test_keys_are_unique_and_every_default_is_valid():
    assert len(BY_KEY) == len(SETTINGS)
    sections = {s[0] for s in schema.SECTIONS}
    for s in SETTINGS:
        assert re.fullmatch(r"[a-z_]+(\.[a-z_]+)+", s.key), s.key
        # 「舵機」區集中頭與腿的舵機設定：代號開頭可以是 head 或 legs（不改名，Pi 上存的值才不會不見）
        assert s.section in sections and (s.key.split(".")[0] == s.section or (s.section == "servos" and s.key.split(".")[0] in ("head", "legs")))
        assert s.validate(s.default) == s.default, s.key
        assert s.label and s.description
        if s.type in ("number", "int"):
            assert s.min is not None and s.max is not None and s.min <= s.default <= s.max, s.key


def test_unimplemented_settings_say_why_and_have_no_consumer():
    for s in SETTINGS:
        if s.status == "implemented":
            assert s.consumer in ("duckd", "duck-doa", "duck-voice", "duck-console", "duck-nav", "duck-camera") and not s.blocked_by, s.key
        else:
            assert s.status in ("planned", "hardware_missing") and s.consumer is None and s.blocked_by and not s.writable, s.key
    assert sum(s.writable for s in SETTINGS) >= 20


def test_no_safety_items_can_be_settings():
    """關安全保護、安全上限、扭力、緊急停止不上設定頁（ADR-0019 §2.6）。

    例外（ADR-0019 補充，使用者 2026-12-01）：腿的**上下限**可以在設定頁「只收緊」（`legs.limit.*`）；
    腿的扭力、kp、零點偏移仍然只在舵機控制台。
    第二個例外（使用者 2027-01-01 四個、01-02 加自動關機）：五個電壓門檻（`VOLT_KEYS`），一項都不能多。
    第三個例外（同一天）：用說的移動每次的上限（`MOVE_LIMIT_KEYS`），只有三項。"""
    assert [s.key for s in SETTINGS if "limit_" in s.key] == list(schema.MOVE_LIMIT_KEYS) and len(schema.MOVE_LIMIT_KEYS) == 3
    assert [s.key for s in SETTINGS if "volt" in s.key] == list(schema.VOLT_KEYS) and len(schema.VOLT_KEYS) == 5
    for s in SETTINGS:
        for part in schema.FORBIDDEN_KEY_PARTS:
            if part == "leg" and s.key.startswith("legs.limit."):
                continue
            if part == "volt" and s.key in schema.VOLT_KEYS:
                continue
            if part == "limit_" and s.key in schema.MOVE_LIMIT_KEYS:
                continue
            assert part not in s.key, (s.key, part)
    text = " ".join(s.key for s in SETTINGS if not s.key.startswith("legs.limit.") and s.key not in schema.VOLT_KEYS)
    for word in ("estop", "torque", "leg", "safety", "temp", "volt"):
        assert word not in text
    for s in SETTINGS:  # 上下限：範圍的兩端是機構模型的極限；腿的預設＝極限，頭的預設＝原本的安全值（2026-12-01 起可以放大）
        if ".limit." in s.key:
            assert s.min <= s.default <= s.max and s.apply == "restart", s.key
            if s.key.startswith("legs."):
                assert s.default == (s.min if s.key.endswith(".min_deg") else s.max), s.key


def test_head_ranges_stay_inside_duckd_hard_limits():
    """設定的上限不能超過 duckd 的硬上限；讀不到設定時的保守值等於預設值。"""
    src = (ROBOT / "duckd" / "duckd" / "limits.py").read_text(encoding="utf-8")
    hard_cap = float(re.search(r"head_speed_hard_cap: float = math\.radians\(([\d.]+)\)", src).group(1))
    assert BY_KEY["head.speed_deg_s"].max < hard_cap
    assert BY_KEY["head.presence_amplitude"].max == 1.0  # 只能調小
    fallback = (ROBOT / "duckd" / "duckd" / "settings_in.py").read_text(encoding="utf-8")
    m = re.search(r'CONSERVATIVE = \{"head.speed_deg_s": ([\d.]+), "head.window_deg": ([\d.]+)\}', fallback)
    assert (float(m.group(1)), float(m.group(2))) == (BY_KEY["head.speed_deg_s"].default, BY_KEY["head.window_deg"].default)


def test_values_out_of_range_are_rejected_not_clamped():
    s = BY_KEY["head.speed_deg_s"]
    for bad in (61, 4.9, 90, 1e9, -1, float("nan"), float("inf"), "30", True, None):
        with pytest.raises(SettingError):
            s.validate(bad)
    assert s.validate(60) == 60.0 and s.validate(5) == 5.0
    assert s.clamp(500) == 60.0 and s.clamp(-3) == 5.0 and s.clamp("x") == 30.0
    with pytest.raises(SettingError):
        BY_KEY["hearing.min_speech_samples"].validate(3.5)
    with pytest.raises(SettingError):
        BY_KEY["features.track_sound"].validate(1)
    with pytest.raises(SettingError):
        BY_KEY["calibration.mic.mount"].validate("ceiling")
    with pytest.raises(SettingError):
        BY_KEY["audio.night_start"].validate("25:00")


def test_cross_rule_settle_longer_than_doa_window():
    v = schema.defaults()
    assert schema.check_cross_rules(v) == []
    v["hearing.settle_s"], v["hearing.window_s"] = 0.6, 0.6
    assert len(schema.check_cross_rules(v)) == 1


def test_privacy_settings_declare_which_way_is_tighter():
    privacy = [s for s in SETTINGS if s.section == "privacy"]
    assert privacy and all(s.tighten and s.tighten[0] == s.default for s in privacy)
    s = BY_KEY["privacy.sound_direction"]
    assert s.is_looser(False, True) and not s.is_looser(True, False) and not s.is_looser(True, True)
    m = BY_KEY["privacy.mode"]
    assert m.is_looser("full", "guest") and not m.is_looser("guest", "night")
    # 鏡頭分區只有「鏡頭什麼時候會開、照片會不會離開鴨子」這三項算隱私，而且預設都是最嚴的
    memory = [s for s in SETTINGS if s.section == "memory"]  # 預設開（使用者 2027-01-01 決定），用說的只能關
    assert {s.key for s in memory} == {"memory.use", "memory.write"} and all(s.tighten == (True, False) and s.default is True for s in memory)
    others = {s.key: s for s in SETTINGS if s.tighten and s.section not in ("privacy", "memory")}
    assert set(others) == {"camera.photo", "camera.face", "camera.face_resting"}
    assert all(s.default == s.tighten[-1] for s in others.values())


def test_expression_lists_match_duck_eyes_and_duckd():
    import duck_eyes

    assert set(schema.EXPRESSIONS) == set(duck_eyes.EXPRESSIONS)
    assert set(schema.SOCIAL_EXPRESSIONS) == set(duck_eyes.NOUS_ALLOWED)
    src = (ROBOT / "duckd" / "duckd" / "presence.py").read_text(encoding="utf-8")
    block = src[src.index("EXPRESSION = {"):src.index("}", src.index("EXPRESSION = {"))]
    assert dict(re.findall(r'"(\w+)": "(\w+)"', block)) == schema.PRESENCE_DEFAULT_EXPRESSION
    for state, default in schema.PRESENCE_DEFAULT_EXPRESSION.items():
        allowed = {c[0] for c in BY_KEY[f"eyes.presence.{state}"].choices}
        assert default in allowed and allowed <= set(schema.SOCIAL_EXPRESSIONS) | {default}
    # 代表實際狀態的表情不能指給別的狀態
    assert "low_battery" not in {c[0] for c in BY_KEY["eyes.presence.idle"].choices}


def test_ring_settings_match_duck_eyes():
    """外環的範圍、選項、預設值和 duck_eyes.status 一致；「鏡頭開著」的提示沒有任何設定可以關。"""
    from duck_eyes import status as st

    assert (schema.RING_WIDTH_MIN, schema.RING_WIDTH_MAX, schema.RING_LEVEL_MIN) == (st.RING_WIDTH_MIN, st.RING_WIDTH_MAX, st.RING_LEVEL_MIN)
    assert dict(schema.RING_PALETTES) == {k: v[0] for k, v in st.PALETTES.items()}
    assert {c[0] for c in BY_KEY["eyes.ring.conversation"].choices} == set(st.CONVERSATION_STYLES)
    assert {c[0] for c in BY_KEY["eyes.ring.standby"].choices} == set(st.STANDBY_STYLES)
    d = st.RingStyle()
    defaults = {"eyes.ring.width": d.width_px, "eyes.ring.level": d.level, "eyes.ring.palette": d.palette,
                "eyes.ring.conversation": d.conversation, "eyes.ring.standby": d.standby}
    assert {k: BY_KEY[k].default for k in defaults} == defaults
    w = BY_KEY["eyes.ring.width"]
    assert (w.min, w.max, w.default) == (7, 15, 7) and BY_KEY["eyes.ring.level"].min > 0
    assert not [s.key for s in SETTINGS if "camera" in s.key and s.section == "eyes"]
    for k in defaults:
        assert "鏡頭開著" in BY_KEY[k].description or k == "eyes.ring.width"


def test_defaults_match_the_values_other_modules_ship_with():
    doa_json = json.loads((ROBOT / "audio" / "config" / "doa.json").read_text(encoding="utf-8"))
    from duck_settings.cli import DOA_JSON_KEYS

    for field, key in DOA_JSON_KEYS.items():
        if field in doa_json:
            assert BY_KEY[key].default == doa_json[field], key
    track = (ROBOT / "duckd" / "duckd" / "track.py").read_text(encoding="utf-8")
    assert f"settle_s: float = {BY_KEY['hearing.settle_s'].default}" in track
    assert f"recenter_s: float = {BY_KEY['hearing.recenter_s'].default}" in track
    assert f"deadzone: float = math.radians({BY_KEY['hearing.deadzone_deg'].default})" in track
    assert f"min_confidence: float = {BY_KEY['hearing.min_confidence'].default}" in track
    from duck_audio.doa import DoaConfig, SETTINGS_FIELDS

    for key, field in SETTINGS_FIELDS.items():
        assert key in BY_KEY and BY_KEY[key].consumer == "duck-doa" and field in DoaConfig.__dataclass_fields__
    for key in ("hearing.window_s", "hearing.min_speech_samples", "hearing.cluster_tolerance_deg"):
        assert BY_KEY[key].default == getattr(DoaConfig(), SETTINGS_FIELDS[key])


def test_public_view_has_what_the_page_needs():
    d = BY_KEY["head.speed_deg_s"].public()
    assert d["apply"] == "restart" and d["consumer"] == "duckd" and (d["min"], d["max"], d["default"]) == (5.0, 60.0, 30.0)
    b = BY_KEY["features.track_face"].public()
    assert b["writable"] is False and b["status_label"] == "規劃中" and b["blocked_by"]


def test_speaker_volume_is_read_by_the_voice_service():
    """對話音量只能調喇叭的硬體音量（Chromium 直接播）：設定要有程式在讀，而且部署時不會改變現況。"""
    s = BY_KEY["audio.speaker_volume"]
    assert (s.type, s.min, s.max, s.default, s.consumer, s.apply, s.writable) == ("int", 0, 100, 100, "duck-voice", "live", True)
    src = (ROBOT / "audio" / "duck_audio" / "voice_service.py").read_text(encoding="utf-8")
    keys = re.search(r"KEYS = \((.*?)\n\)", src, re.S).group(1)
    voice_keys = set(re.findall(r'"([a-z_.]+)"', keys))
    # 設定頁上歸語音服務的每一項，服務都有讀（服務另外也讀「夜間音量上限」這種還不能設定、只會是預設值的項目）
    assert {x.key for x in SETTINGS if x.consumer == "duck-voice"} <= voice_keys and "audio.speaker_volume" in voice_keys


def test_counts_match_readme():
    """README 寫的項目數要和 schema 一致（2026-11-29：61 項、49 項可以設定）。"""
    from collections import Counter
    from pathlib import Path
    writable = [s for s in schema.SETTINGS if s.writable]
    by = Counter(s.consumer for s in writable)
    line = f"共 {len(schema.SETTINGS)} 項，其中 {len(writable)} 項可以設定（有程式在讀：duckd {by['duckd']}、duck-doa {by['duck-doa']}、duck-voice {by['duck-voice']}、duck-console {by['duck-console']}、導航 {by['duck-nav']}、鏡頭服務 {by['duck-camera']}）、{len(schema.SETTINGS) - len(writable)} 項顯示但停用"
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    assert line in readme, line


def test_panel_refresh_settings_match_duckd_defaults_and_range():
    """設定頁的預設與範圍和 duckd.eyes_out 一致：0＝不做，其他夾在 5～600。"""
    src = (ROBOT / "duckd" / "duckd" / "eyes_out.py").read_text(encoding="utf-8")
    assert "REFRESH_S = 30.0" in src and "HARD_REFRESH_S = 60.0" in src and "REFRESH_RANGE = (5.0, 600.0)" in src
    soft, hard = BY_KEY["eyes.panel.refresh_s"], BY_KEY["eyes.panel.hard_refresh_s"]
    assert (soft.default, hard.default) == (30, 60)
    for s in (soft, hard):
        assert (s.min, s.max, s.type, s.consumer) == (0, 600, "int", schema.DUCKD)
        s.validate(0)
        with pytest.raises(SettingError):
            s.validate(601)


def test_page_text_has_no_markdown_bold():
    """設定頁把說明當純文字顯示，不解析 markdown：寫 `**粗體**` 會原樣露出星號（2026-12-24 截圖時發現）。"""
    import json
    from dataclasses import asdict
    bad = [s.key for s in SETTINGS if "**" in json.dumps(asdict(s), ensure_ascii=False, default=str)]
    bad += [f"分區 {x}" for x in schema.SECTIONS if "**" in str(x)]
    assert not bad, bad


def test_motion_speeds_default_to_the_speed_that_was_hard_coded():
    """不改就和以前一樣快；範圍不超過使用者訂的最高速 0.11 m/s（ADR-0027 §1）。"""
    speeds = [s for s in SETTINGS if s.section == "motion" and s.key not in schema.MOVE_LIMIT_KEYS]
    assert [s.key for s in speeds] == ["motion.joystick_speed_cm_s", "motion.voice_speed_cm_s", "motion.nav_speed_cm_s"]
    for s in speeds:
        assert (s.type, s.default) == ("int", 6), s.key
    assert [(s.min, s.max) for s in speeds] == [(3, 11), (3, 11), (4, 10)]
    assert [(s.consumer, s.apply, s.writable) for s in speeds] == [("duck-console", "live", True), ("duckd", "next", True), ("duck-nav", "next", True)]


def test_motion_speed_ranges_match_the_programs_that_read_them():
    """頁面能選的值，duckd 與導航都要照用，不能被它們默默夾掉。"""
    nav = (ROBOT / "navigation" / "duck_nav" / "speed.py").read_text(encoding="utf-8")
    assert 'SPEED_KEY = "motion.nav_speed_cm_s"' in nav and "DEFAULT_SPEED = 0.06" in nav and "SPEED_MIN, SPEED_MAX = 0.04, 0.10" in nav
    voice = (ROBOT / "duckd" / "duckd" / "voice_move.py").read_text(encoding="utf-8")
    assert 'SPEED_KEY = "motion.voice_speed_cm_s"' in voice
    lo, hi = (round(100 * float(re.search(rf"^{n} = ([\d.]+)", voice, re.M).group(1))) for n in ("SPEED_MIN_MPS", "SPEED_CAP_MPS"))
    assert (lo, hi) == (BY_KEY["motion.voice_speed_cm_s"].min, BY_KEY["motion.voice_speed_cm_s"].max)


def test_voice_move_limits_default_to_the_hard_coded_values_and_match_duckd():
    """不改就和以前一樣；頁面能選的值 duckd 都照用，而且在協定的格式界限內。"""
    items = [BY_KEY[k] for k in schema.MOVE_LIMIT_KEYS]
    assert [(s.min, s.max, s.default) for s in items] == [(10, 180, 50), (10, 100, 20), (45, 360, 180)]
    voice = (ROBOT / "duckd" / "duckd" / "voice_move.py").read_text(encoding="utf-8")
    assert all(f'"{s.key}"' in voice for s in items)
    assert "{FORWARD_KEY: (10, 180, 50), BACKWARD_KEY: (10, 100, 20), TURN_KEY: (45, 360, 180)}" in voice
    link = json.loads((ROBOT.parent / "protocol" / "schemas" / "duck-link.v0.schema.json").read_text(encoding="utf-8"))
    caps = link["$defs"]["hello"]["properties"]["move_limits"]["properties"]
    assert items[0].max / 100 <= caps["forward_m"]["maximum"] and items[1].max / 100 <= caps["backward_m"]["maximum"]
    assert items[2].max <= caps["turn_deg"]["maximum"]
    for s in items:
        assert (s.type, s.consumer, s.apply, s.writable) == ("int", "duckd", "live", True) and "自訂" in s.description and "不會避開" in s.description
    assert "看不到後面" in items[1].description


def test_navigation_speed_never_claims_to_be_applied(tmp_path):
    from duck_settings import status
    from duck_settings.reader import load

    assert status.effects(load(tmp_path), tmp_path, {})["motion.nav_speed_cm_s"]["state"] == "next_run"


def test_nothing_claims_the_camera_is_missing():
    """雙目鏡頭裝好了（2026-12-26 開過）：頁面不能再說還沒裝。"""
    text = json.dumps([s.public() for s in SETTINGS], ensure_ascii=False)
    assert "鏡頭還沒裝" not in text and not [s.key for s in SETTINGS if s.status == "hardware_missing"]


def test_camera_switch_matches_the_programs_it_describes():
    """說明裡的「約 1 秒」「10 秒」要和鏡頭服務、導航的數字一致；預設和更新前鏡頭服務自己補的值一樣（開）。"""
    s = BY_KEY["privacy.camera"]
    assert (s.consumer, s.apply, s.default, s.writable) == ("duck-camera", "live", True, True)
    cam = (ROBOT / "perception" / "duck_perception" / "camera_service.py").read_text(encoding="utf-8")
    assert '"privacy.camera"' in cam and "privacy_every_s: float = 1.0" in cam and "約 1 秒" in s.description
    nav = (ROBOT / "navigation" / "duck_nav" / "navigator.py").read_text(encoding="utf-8")
    assert "front_blind_fail_s: float = 10.0" in nav and "10 秒" in s.description


@pytest.mark.parametrize("state, says", [("active", "舊版"), ("inactive", "沒在跑"), ("unknown", "讀不到")])
def test_camera_setting_never_claims_to_be_applied_without_a_report(tmp_path, state, says):
    from duck_settings import status
    from duck_settings.reader import load

    e = status.effects(load(tmp_path), tmp_path, {"duck-camera": {"state": state}})["privacy.camera"]
    assert e["state"] == "no_report" and says in e["label"]


def test_camera_section_does_not_pretend_to_work_yet():
    """還沒有程式讀的項目一律停用並說原因；接好的 PR 才打開（那時這個測試要跟著改）。拍照的四項由鏡頭服務與 duckd 讀。"""
    cam = [s for s in SETTINGS if s.section == "camera"]
    ready = {s.key for s in cam if s.writable}
    assert {k: (BY_KEY[k].consumer, *BY_KEY[k].also) for k in ready} == {
        "camera.photo": ("duck-camera", "duckd"), "camera.photo_idle_s": ("duck-camera",),
        "camera.photo_open_max_s": ("duck-camera",), "camera.photo_per_talk": ("duckd",)}
    assert len(cam) == 13 and all(s.basis and (s.writable or (s.status == "planned" and s.blocked_by)) for s in cam)
    # 沒寫時照啟動參數的只有開關類；寫壞了要當成關，所以預設一定是關
    assert {s.key for s in SETTINGS if s.args_fallback} == {f"camera.{k}" for k in ("photo", "tags", "door_view", "face", "face_resting")}
    assert all(s.type == "bool" and s.default is False for s in SETTINGS if s.args_fallback)
    for key in ("photo_idle_s", "photo_open_max_s", "photo_per_talk"):
        assert "不是你的決定" in BY_KEY["camera." + key].basis


def test_camera_defaults_match_the_constants_in_the_programs():
    def const(path, pattern):
        return float(re.search(pattern, (ROBOT / path).read_text(encoding="utf-8"), re.M).group(1))
    p = "perception/duck_perception/"
    for key, path, pattern in (
        ("photo_idle_s", p + "photo.py", r"^IDLE_S = ([\d.]+)"), ("photo_open_max_s", p + "photo.py", r"^OPEN_MAX_S = ([\d.]+)"),
        ("photo_per_talk", "duckd/duckd/voice_photo.py", r"^PHOTO_LIMIT = (\d+)"), ("face_width", p + "uvc.py", r"^DETECT_WIDTH = (\d+)"),
        ("face_hz", p + "camera_service.py", r"^    detect_hz: float = ([\d.]+)"), ("face_score", p + "face_detect.py", r"score_threshold: float = ([\d.]+)"),
        ("face_miss_s", p + "face_state.py", r"^    miss_s: float = ([\d.]+)"), ("face_center_deg", p + "face_state.py", r"^    center_deg: float = ([\d.]+)"),
    ):
        assert float(BY_KEY["camera." + key].default) == const(path, pattern), key


# ------------------------------------------------------------ 電壓門檻（使用者 2027-01-01；ADR-0019 補充）
def test_voltage_thresholds_match_duckd_defaults_and_ranges():
    """預設值＝原本寫死的數字，範圍＝duckd 自己會再夾一次的範圍。"""
    d = ROBOT / "duckd" / "duckd"
    num = lambda name, pat: tuple(map(float, re.search(pat, (d / name).read_text(encoding="utf-8"), re.M).groups()))  # noqa: E731
    rng = lambda k: (BY_KEY[k].min, BY_KEY[k].max)  # noqa: E731
    voice, nav, stop, refuse, off = schema.VOLT_KEYS
    assert (BY_KEY[voice].default,) == num("voice_move.py", r"^START_MIN_V = ([\d.]+)") == (7.2,)
    assert (BY_KEY[nav].default,) == num("voice_mission.py", r"^START_MIN_V = ([\d.]+)") == (7.8,)
    assert (BY_KEY[stop].default,) == num("tracks.py", r"^LOW_V_STOP_DEFAULT_V = ([\d.]+)") == (7.3,)
    assert (BY_KEY[refuse].default,) == num("limits.py", r"^VOLT_REFUSE_V = ([\d.]+)") == (6.6,)
    assert rng(voice) == rng(nav) == num("volt_limits.py", r"^START_RANGE_V = \(([\d.]+), ([\d.]+)\)")
    assert rng(stop) == num("tracks.py", r"^LOW_V_RANGE_V = \(([\d.]+), ([\d.]+)\)")
    assert rng(refuse) == num("volt_limits.py", r"^REFUSE_RANGE_V = \(([\d.]+), ([\d.]+)\)")
    stop_v = num("../../servo_console/servo_console/controller.py", r"^VOLT_STOP_V = ([\d.]+)")[0]
    assert BY_KEY[refuse].min >= stop_v + 0.4 - 1e-9  # 一定比「自動關掉出力」早，頭才放得下來
    assert (BY_KEY[off].default,) == num("auto_off.py", r"^DEFAULT_V = ([\d.]+)") == (6.2,)
    assert rng(off) == num("auto_off.py", r"^RANGE_V = \(([\d.]+), ([\d.]+)\)")
    assert stop_v <= BY_KEY[off].min and BY_KEY[off].max <= BY_KEY[refuse].min  # 一定是頭先放下，才可能關機
    sw = BY_KEY["power.auto_off"]
    assert sw.default is True and sw.section == "power" and sw.consumer == "duckd" and "不會自己開機" in sw.description
    for k in schema.VOLT_KEYS:
        s = BY_KEY[k]
        assert s.section == "power" and s.consumer == "duckd" and s.apply == "live" and s.unit == " V" and "自訂" in s.description
        assert s.validate(s.max) == s.max
