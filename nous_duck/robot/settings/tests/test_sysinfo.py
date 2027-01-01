"""頂端系統資訊（duck_settings/sysinfo.py）：門檻照抄程式裡現成的、沒讀值就說沒讀值（不拿舊數字）、Pi 的 /proc 與 /sys 讀法。"""
import re
import tempfile
import time
from pathlib import Path

import pytest

from duck_settings import sysinfo as si

ROBOT = Path(__file__).resolve().parents[2]


def _const(path: Path, name: str) -> float:
    m = re.search(rf"^{name}\s*=\s*([0-9.]+)", path.read_text(), re.M)
    assert m, f"{path} 找不到 {name}"
    return float(m.group(1))


def test_thresholds_are_the_existing_constants():
    limits = ROBOT / "duckd/duckd/limits.py"
    console = ROBOT / "servo_console/servo_console/controller.py"
    assert si.VOLT_WARN_V == _const(limits, "VOLT_REFUSE_V") == _const(console, "VOLT_WARN_V")
    assert si.VOLT_STOP_V == _const(console, "VOLT_STOP_V")
    assert si.TEMP_WARN_C == _const(limits, "TEMP_REFUSE_C") == _const(console, "TEMP_WARN_C")
    assert si.TEMP_STOP_C == _const(console, "TEMP_STOP_C")


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def duck(**kw):
    base = {"reachable": True, "engaged": True, "hub_connected": True, "mode": "holding", "presence": "idle", "faults": [],
            "head": {"state": "active"}, "bus_lent": None, "servo_voltage_v": 7.9, "servo_temp_max_c": 41.0}
    base.update(kw)
    return base


def by_key(items):
    return {i["key"]: i for i in items}


@pytest.mark.parametrize("v, level", [(7.9, "ok"), (7.2, "ok"), (7.1, "warn"), (6.6, "warn"), (6.5, "warn"), (6.0, "warn"), (5.9, "bad")])
def test_servo_voltage_levels(v, level):
    it = by_key(si.view(duck(servo_voltage_v=v), {}, si.ServoSeen(Clock())))["servo_v"]
    assert (it["value"], it["level"]) == (f"{v:.1f} V", level)


@pytest.mark.parametrize("t, level", [(41, "ok"), (55, "warn"), (64, "warn"), (65, "bad")])
def test_servo_temp_levels(t, level):
    it = by_key(si.view(duck(servo_temp_max_c=t), {}, si.ServoSeen(Clock())))["servo_temp"]
    assert (it["value"], it["level"]) == (f"{t:g} °C", level)


@pytest.mark.parametrize("c, level", [(52.1, "ok"), (80.0, "warn"), (85.2, "bad")])
def test_pi_temp_levels(c, level):
    it = by_key(si.view(duck(), {"cpu_temp_c": c}, si.ServoSeen(Clock())))["cpu_temp"]
    assert (it["value"], it["level"]) == (f"{c:g} °C", level)


def test_no_reading_never_shows_the_old_number():
    clock = Clock()
    seen = si.ServoSeen(clock)
    first = duck(servo_voltage_v=7.3, servo_temp_max_c=47.0)
    seen.update(first)
    assert by_key(si.view(first, {}, seen))["servo_v"]["value"] == "7.3 V"
    clock.t += 185
    later = duck(servo_voltage_v=None, servo_temp_max_c=None, engaged=False, head={"state": "relaxed"})
    seen.update(later)
    items = by_key(si.view(later, {}, seen))
    for key in ("servo_v", "servo_temp"):
        it = items[key]
        assert it["value"] == "沒有讀值" and it["level"] == "none"
        assert "7.3" not in it["detail"] and "47" not in it["detail"]
        assert "頭部沒出力" in it["detail"] and "設定頁上次看到讀值" in it["detail"] and "3 分鐘前" in it["detail"]


def test_never_seen_says_so():
    it = by_key(si.view(duck(servo_voltage_v=None), {}, si.ServoSeen(Clock())))["servo_v"]
    assert "還沒看到讀值" in it["detail"]


@pytest.mark.parametrize("d, walk, words", [
    (duck(reachable=False), None, "duckd 沒在跑"),
    (duck(bus_lent={"holder": "console"}), None, "舵機控制台"),
    (duck(engaged=False, head={"state": "relaxed"}), "walking", "走路交接中"),
    (duck(engaged=False, head={"state": "relaxed"}), "idle", "頭部沒出力"),
    (duck(engaged=False, head={"state": "resting"}), None, "休息姿勢"),
    (duck(engaged=True, head={"state": "active"}), None, "這一刻沒有讀到"),
])
def test_reasons_follow_duckd(d, walk, words):
    assert words in si.no_reading_reason(d, walk)


def test_unreachable_duckd_hides_nous_and_talk():
    items = by_key(si.view({"reachable": False}, {}, si.ServoSeen(Clock())))
    assert items["duckd"]["level"] == "bad" and "nous" not in items and "talk" not in items
    assert items["servo_v"]["value"] == "沒有讀值"


def test_faults_nous_and_talk():
    items = by_key(si.view(duck(faults=["low_voltage", "estop_latched"], mode="estop", hub_connected=False, presence="listening"),
                           {}, si.ServoSeen(Clock())))
    assert items["faults"]["value"] == "舵機電壓過低、緊急停止中" and items["faults"]["level"] == "bad"
    assert (items["nous"]["value"], items["nous"]["level"]) == ("沒連上", "warn")
    assert items["talk"]["value"] == "聆聽中"
    ok = by_key(si.view(duck(), {}, si.ServoSeen(Clock())))
    assert (ok["faults"]["value"], ok["faults"]["level"], ok["nous"]["value"]) == ("沒有", "ok", "已連上")


def test_problems_go_first_on_the_strip():
    items = si.strip_view(si.view(duck(servo_voltage_v=6.3, hub_connected=False, faults=["servo_comm"]), {}, si.ServoSeen(Clock())))
    assert [i["level"] for i in items[:3]] == ["bad", "warn", "warn"]
    assert items[0]["key"] == "faults"


# ---------------------------------------------------------------- Pi 本機（假的 / 根目錄）
def fake_root(files: dict) -> Path:
    root = Path(tempfile.mkdtemp())
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return root


THR = "sys/devices/platform/soc/soc:firmware/get_throttled"


def test_throttled_from_sysfs():
    r = si.throttled(fake_root({THR: "50005\n"}), runner=lambda: None)
    assert r["known"] and r["source"] == "sysfs" and r["value"] == "0x50005"
    assert r["now"] == ["電壓不足", "正在降頻"] and r["since_boot"] == ["電壓不足", "正在降頻"]
    ok = si.throttled(fake_root({THR: "0"}), runner=lambda: None)
    assert ok["known"] and ok["now"] == [] and ok["since_boot"] == []


def test_throttled_from_vcgencmd_then_hwmon_then_unknown():
    r = si.throttled(fake_root({}), runner=lambda: "throttled=0x50000")
    assert r["source"] == "vcgencmd" and r["now"] == [] and r["since_boot"] == ["電壓不足", "正在降頻"]
    hw = si.throttled(fake_root({"sys/class/hwmon/hwmon1/name": "rpi_volt", "sys/class/hwmon/hwmon1/in0_lcrit_alarm": "1"}), runner=lambda: None)
    assert hw["source"] == "hwmon" and hw["now"] == ["電壓不足"] and hw["since_boot"] is None
    assert si.throttled(fake_root({}), runner=lambda: None)["known"] is False


@pytest.mark.parametrize("th, value, level", [
    ({"known": True, "source": "sysfs", "value": "0x0", "now": [], "since_boot": []}, "正常", "ok"),
    ({"known": True, "source": "sysfs", "value": "0x50000", "now": [], "since_boot": ["電壓不足"]}, "開機後發生過問題", "warn"),
    ({"known": True, "source": "sysfs", "value": "0x1", "now": ["電壓不足"], "since_boot": []}, "電壓不足", "bad"),
    ({"known": False, "now": []}, "不知道", "none"),
])
def test_power_item(th, value, level):
    it = by_key(si.view(duck(), {"throttled": th}, si.ServoSeen(Clock())))["power"]
    assert (it["value"], it["level"]) == (value, level)


def test_proc_readers():
    root = fake_root({
        "proc/net/wireless": "Inter-| sta-|   Quality        |   Discarded packets               | Missed | WE\n"
                             " face | tus | link level noise |  nwid  crypt   frag  retry   misc | beacon | 22\n"
                             " wlan0: 0000   52.  -58.  -256        0      0      0      0     11        0\n",
        "proc/uptime": "11520.55 40000.1\n",
        "proc/meminfo": "MemTotal:        3884136 kB\nMemFree:  100 kB\nMemAvailable:    2516484 kB\n",
    })
    assert si.wifi(root) == {"iface": "wlan0", "level_dbm": -58}
    assert si.uptime_s(root) == pytest.approx(11520.55)
    assert si.memory_mb(root) == {"total": 3793, "available": 2457}
    empty = fake_root({"proc/net/wireless": "a\nb\n"})
    assert si.wifi(empty) is None and si.uptime_s(empty) is None and si.memory_mb(empty) is None
    items = by_key(si.view(duck(), {"wifi": si.wifi(root), "uptime_s": 11520.5, "memory_mb": si.memory_mb(root), "load1": 0.42, "cores": 4,
                                    "disk_free_gb": 12.3}, si.ServoSeen(Clock())))
    assert items["wifi"]["value"] == "-58 dBm" and items["wifi"]["level"] == "info"
    assert items["uptime"]["value"] == "3 小時 12 分" and items["load"]["value"] == "0.42／4 核"
    assert items["mem"]["value"] == "剩 2.4 GB" and items["disk"]["value"] == "剩 12.3 GB"


def test_build_info(tmp_path):
    assert si.build_info(tmp_path / "missing.json") is None
    assert "沒有部署紀錄" in by_key(si.view(duck(), {}, si.ServoSeen(Clock()), version="0.1.0"))["build"]["detail"]
    f = tmp_path / "_build.json"
    f.write_text('{"commit": "0123456789abcdef0123", "dirty": true, "deployed_at": "2026-12-04T12:00:00Z"}')
    b = si.build_info(f)
    assert b == {"commit": "0123456789ab", "dirty": True, "deployed_at": "2026-12-04T12:00:00Z"}
    assert by_key(si.view(duck(), {"build": b}, si.ServoSeen(Clock())))["build"]["value"] == "0123456＋未提交改動"


# ---------------------------------------------------------------- 整合：設定頁對假 duckd
def test_state_carries_sysinfo_and_only_reads_duckd(served, tmp_path):
    from fake_duckd_moves import FakeDuckd
    fake = FakeDuckd(str(Path(tempfile.mkdtemp(dir="/tmp")) / "d.sock"))
    try:
        c, app = served(duckd_sockets=(Path(fake.path),))
        app.pi_extra = lambda: {"throttled": {"known": True, "source": "sysfs", "value": "0x0", "now": [], "since_boot": []}}
        fake.mode_override = "engaged"
        fake.state_extra = {"battery": {"voltage_v": 7.8, "source": "servo_bus"}, "temperature_c": {"servo_max": 44, "cpu": 50.0},
                            "connected": True, "presence": "speaking"}
        _, st = c.call("/api/state")
        items = by_key(st["sysinfo"])
        assert items["servo_v"]["value"] == "7.8 V" and items["servo_temp"]["value"] == "44 °C"
        assert items["nous"]["value"] == "已連上" and items["talk"]["value"] == "說話中" and items["power"]["value"] == "正常"
        # 頭放鬆了：duckd 不再給電壓 → 沒有讀值，不留舊數字
        fake.mode_override = "ok"
        fake.state_extra = {}
        app._status = None
        _, st = c.call("/api/state")
        it = by_key(st["sysinfo"])["servo_v"]
        assert it["value"] == "沒有讀值" and "7.8" not in it["detail"] and "設定頁上次看到讀值" in it["detail"]
        assert {r.get("cmd") for r in fake.requests} <= {"status", "walk-status"}  # 只問，不叫 duckd 接手或開扭力
    finally:
        fake.close()


def test_state_without_duckd(served):
    c, app = served(duckd_sockets=(Path("/nonexistent/duckd.sock"),))
    _, st = c.call("/api/state")
    items = by_key(st["sysinfo"])
    assert items["duckd"]["value"] == "連不上" and items["servo_v"]["value"] == "沒有讀值"
    assert st["sysinfo"][0]["level"] == "bad"
    time.sleep(0)


def test_low_battery_line_follows_setting_and_explains():
    """快沒電預警線（設定頁 eyes.low_battery_warn_v）：低於它是警告等級，說明寫出是預警線、不是安全門檻。"""
    it = by_key(si.view(duck(servo_voltage_v=7.3), {}, si.ServoSeen(Clock()), low_battery_v=7.4))["servo_v"]
    assert it["level"] == "warn" and "快沒電預警線 7.4 V" in it["detail"]
    it = by_key(si.view(duck(servo_voltage_v=6.5), {}, si.ServoSeen(Clock()), low_battery_v=7.4))["servo_v"]
    assert it["level"] == "warn" and "duckd 不接新動作" in it["detail"]
    it = by_key(si.view(duck(servo_voltage_v=7.5), {}, si.ServoSeen(Clock()), low_battery_v=7.4))["servo_v"]
    assert it["level"] == "ok"


def test_refuse_line_follows_setting():
    """安全門檻（設定頁 power.refuse_volt）改了，頁面頂端的說明跟著改。"""
    it = by_key(si.view(duck(servo_voltage_v=6.9), {}, si.ServoSeen(Clock()), low_battery_v=6.8, refuse_v=7.0))["servo_v"]
    assert it["level"] == "warn" and "低於 7 V：duckd 不接新動作" in it["detail"]
