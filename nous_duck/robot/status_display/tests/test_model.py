"""每一頁的內容、插播、門檻；誠實（沒有讀值不顯示數字）與隱私（只有固定字串與數字）。"""
import copy
import re
from pathlib import Path

from duck_status_display import fixtures, model
from duck_status_display import texts as T
from duck_status_display.sources import Snapshot

ROBOT = Path(__file__).resolve().parents[2]
SNAPS = fixtures.snapshots()


def _const(path: Path, name: str) -> float:
    m = re.search(rf"^{name} = ([\d.]+)", path.read_text(encoding="utf-8"), re.M)
    assert m, (path, name)
    return float(m.group(1))


def test_thresholds_match_duckd_and_servo_console():
    """和 duckd、舵機控制台用同一套數字（E 線設定頁 sysinfo 也是這一套）。"""
    limits = ROBOT / "duckd" / "duckd" / "limits.py"
    console = ROBOT / "servo_console" / "servo_console" / "controller.py"
    assert model.VOLT_WARN_V == _const(limits, "VOLT_REFUSE_V") == _const(console, "VOLT_WARN_V")
    assert model.VOLT_STOP_V == _const(console, "VOLT_STOP_V")
    assert model.TEMP_WARN_C == _const(limits, "TEMP_REFUSE_C") == _const(console, "TEMP_WARN_C")
    assert model.TEMP_STOP_C == _const(console, "TEMP_STOP_C")
    assert (model.CPU_SOFT_C, model.CPU_HARD_C) == (80, 85)


def test_walk_states_match_settings_page():
    walk = (ROBOT / "settings" / "duck_settings" / "walk.py").read_text(encoding="utf-8")
    states = re.search(r"^STATES = \(([^)]*)\)", walk, re.M).group(1)
    names = re.findall(r'"(\w+)"', states)
    assert set(model.WALK_ACTIVE) | {"idle", "failed"} == set(names)
    assert set(names) <= set(T.WALK)


def test_normal_pages():
    s = SNAPS["normal"]
    assert model.page_lines("power", s) == ["舵機 7.9V 正常", "", "Pi供電 正常"]
    assert model.page_lines("temp", s) == ["Pi 52°C 正常", "舵機 41°C 正常", "降頻 沒有"]
    assert model.page_lines("net", s) == ["WiFi -55dBm", "192.0.2.53", "Nous 已連上"]
    assert model.page_lines("net", s, show_ip=False)[1] == "IP 已隱藏"
    assert model.page_lines("state", s) == ["對話 聆聽中", "頭 出力中", "走路 沒有"]
    assert model.alerts(s) == []


def test_no_reading_never_shows_a_number_and_says_why():
    for name, reason in (("head_relaxed", "頭沒出力"), ("duckd_down", "duckd連不上"), ("walking", "走路交接中")):
        s = SNAPS[name]
        assert model.servo_voltage(s) is None and model.servo_temp(s) is None, name
        power = model.page_lines("power", s)
        assert power[:2] == ["舵機 沒有讀值", reason], name
        assert "舵機 沒有讀值" in model.page_lines("temp", s), name
        assert not re.search(r"\d+\.\dV", " ".join(power)), name


def test_console_lend_and_resting_reasons():
    s = copy.deepcopy(SNAPS["head_relaxed"])
    s.duckd["bus_lent"] = {"holder": "duck-console", "pid": 1234}
    assert model.no_reading_reason(s) == "lent_console"
    s.duckd["bus_lent"] = None
    s.duckd["hold_watch"] = {"state": "resting"}
    assert model.no_reading_reason(s) == "resting"


def test_voltage_only_from_servo_bus_source():
    s = copy.deepcopy(SNAPS["normal"])
    s.duckd["state"]["battery"] = {"voltage_v": 7.9, "source": "none"}
    assert model.servo_voltage(s) is None


def test_alerts_low_voltage_and_hot_servo():
    a = model.alerts(SNAPS["low_voltage"])
    assert [(x.key, x.level, x.text) for x in a] == [("servo_v", "warn", "舵機電壓 6.4V"), ("servo_t", "warn", "舵機溫度 58°C")]
    s = copy.deepcopy(SNAPS["low_voltage"])
    s.duckd["state"]["battery"]["voltage_v"] = 5.9
    s.duckd["state"]["faults"] = ["low_voltage"]
    a = model.alerts(s)
    assert a[0].key == "servo_v" and a[0].level == "bad" and "low_voltage" not in [x.key for x in a]


def test_alerts_estop_and_pi_power():
    assert [x.text for x in model.alerts(SNAPS["estop"])] == ["舵機通訊失敗", "緊急停止中"]
    a = model.alerts(SNAPS["pi_undervolt"])
    assert [x.key for x in a] == ["pi_power", "pi_t", "pi_throttle"]
    assert model.page_lines("power", SNAPS["pi_undervolt"])[2] == "Pi供電 電壓不足"


def test_duckd_down_alert_waits_30_s():
    s = copy.deepcopy(SNAPS["duckd_down"])
    s.duckd_down_s = 5.0
    assert model.alerts(s) == []
    s.duckd_down_s = 30.0
    assert [x.key for x in model.alerts(s)] == ["duckd_down"]


def test_more_than_three_alerts_are_summarised():
    items = [model.Alert(str(i), "bad", f"x{i}") for i in range(5)]
    assert model.alert_lines(items) == ["x0", "x1", "還有3項"]


def test_moving_detection():
    assert model.moving(SNAPS["walking"])
    assert not model.moving(SNAPS["normal"])
    for st in model.WALK_ACTIVE:
        s = copy.deepcopy(SNAPS["normal"])
        s.walk = {"ok": True, "state": st}
        assert model.moving(s), st
    s = copy.deepcopy(SNAPS["normal"])
    s.imu_users = ["imu_tilt_check"]
    assert model.moving(s)
    s = copy.deepcopy(SNAPS["normal"])
    s.walk = {"ok": False, "error": "這個 duckd 沒有用 --legs 啟動"}
    assert not model.moving(s) and model.page_lines("state", s)[2] == "走路 沒啟用"


# 每一行只能是：固定字串，或「固定字串 + 數字／IP」。不可能出現對話文字、人名（ADR-0025 §2.6）
NUM = r"(-?\d+(\.\d)?(V|°C|dBm)?)"


def _allowed_line(line: str) -> bool:
    if line == "":
        return True
    words = set(T.all_fixed_strings()) | {f"{a} {b}" for a in T.LABEL.values() for b in T.all_fixed_strings()}
    if line in words or re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", line) or re.fullmatch(r"\d+/\d+", line):
        return True
    parts = line.split(" ")
    return all(p in T.all_fixed_strings() or re.fullmatch(NUM, p) for p in parts) or bool(re.fullmatch(r"還有\d+項", line))


def test_every_possible_line_is_fixed_text_or_numbers():
    for name, s in SNAPS.items():
        for page in model.PAGES:
            for line in model.page_lines(page, s):
                assert _allowed_line(line), (name, page, line)
        for line in model.alert_lines(model.alerts(s)):
            assert _allowed_line(line), (name, line)


def test_presence_shows_only_state_names():
    s = copy.deepcopy(SNAPS["normal"])
    s.duckd["state"]["presence"] = "我是一段對話文字"
    assert model.page_lines("state", s)[0] == "對話 不知道"
    s.duckd["state"]["faults"] = ["某個新故障"]
    assert [a.text for a in model.alerts(s)] == ["其他故障"]


def test_empty_snapshot_is_all_unknown():
    s = Snapshot(wall=0.0)
    for page in model.PAGES:
        model.page_lines(page, s)
    assert model.page_lines("power", s)[2] == "Pi供電 不知道"
    assert model.page_lines("temp", s) == ["Pi 沒有讀值", "舵機 沒有讀值", "降頻 不知道"]
