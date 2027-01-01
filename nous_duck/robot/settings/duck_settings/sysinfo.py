"""設定頁最上方的「系統資訊」列（唯讀）：舵機電壓與溫度、Pi 溫度與供電、Nous 連線、對話狀態、異常、Wi-Fi、負載、開機多久、部署版本。

規則：
- **只讀**。不叫 duckd 接手匯流排、不開扭力、不啟停服務。舵機電壓與溫度只能從 duckd 的本機狀態拿
  （設定服務是 PrivateDevices，碰不到匯流排）。duckd 沒在讀匯流排時（頭放鬆、匯流排借給控制台或走路）照實寫
  「沒有讀值」和設定頁上次看到讀值的時間，**不拿舊數字當現在的**。
- 顏色只用程式裡現成的門檻（下面的常數，各自寫明出處）；沒有現成門檻的（Wi-Fi、負載、記憶體）只顯示數字，不上色。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

# ---- 門檻（照抄，出處見右邊；tests/test_sysinfo.py 會讀原檔核對沒有走樣）
VOLT_WARN_V = 6.6   # 預設值（設定頁 power.refuse_volt 可調）：duckd/limits.py VOLT_REFUSE_V（duckd 不接新動作）＝ servo_console VOLT_WARN_V
VOLT_STOP_V = 6.0   # servo_console/controller.py VOLT_STOP_V（控制台停機）
LOW_BATTERY_WARN_DEFAULT_V = 7.2  # 快沒電預警線預設（duckd/battery_watch.py WARN_DEFAULT_V；設定頁 eyes.low_battery_warn_v）
TEMP_WARN_C = 55    # duckd/limits.py TEMP_REFUSE_C（duckd 不接新動作）＝ servo_console TEMP_WARN_C
TEMP_STOP_C = 65    # servo_console/controller.py TEMP_STOP_C（控制台停機）
#: Pi 4 韌體：80 °C 開始降頻、85 °C 再降（Raspberry Pi 官方文件）。真正有沒有降頻看下面的 throttled 旗標。
CPU_SOFT_C = 80
CPU_HARD_C = 85

#: `get_throttled` 的位元（Raspberry Pi 韌體）：0–3 是「現在」，16–19 是「開機以來發生過」
THROTTLE_BITS = {0: "電壓不足", 1: "CPU 頻率被限制", 2: "正在降頻", 3: "溫度到軟上限"}

PRESENCE_LABEL = {"idle": "待機", "wake": "剛喚醒", "listening": "聆聽中", "thinking": "思考中", "speaking": "說話中",
                  "working": "工作中", "error": "錯誤", "sleeping": "睡覺"}

FAULT_LABEL = {"servo_comm": "舵機通訊失敗", "servo_overheat": "舵機過熱", "low_voltage": "舵機電壓過低", "estop_latched": "緊急停止中"}

BUILD_FILE = Path(__file__).with_name("_build.json")  # deploy_settings.sh 部署時寫入（commit、時間）；不進版控


# ================================================================ Pi 本機（/proc、/sys；不需要硬體裝置）
def _read(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except (OSError, UnicodeDecodeError):
        return None


def throttled(root: Path = Path("/"), runner: Callable[[], str | None] | None = None) -> dict:
    """Pi 供電／降頻旗標。依序試：sysfs 的 get_throttled、`vcgencmd get_throttled`、hwmon rpi_volt（只知道現在電壓夠不夠）。

    設定服務是 PrivateDevices（看不到 /dev/vchiq），vcgencmd 多半跑不了；sysfs 那條在 Pi OS 的核心上才有。都讀不到就說不知道。
    """
    raw = _read(root / "sys/devices/platform/soc/soc:firmware/get_throttled")
    source = "sysfs"
    if raw is None:
        raw, source = None, "vcgencmd"
        if runner is not None:
            raw = runner()
        elif shutil.which("vcgencmd"):
            try:
                r = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=1)
                raw = r.stdout.strip() if r.returncode == 0 else None
            except (OSError, subprocess.SubprocessError):
                raw = None
        if raw and "=" in raw:
            raw = raw.split("=", 1)[1]
    if raw:
        try:
            value = int(raw, 16)
        except ValueError:
            value = None
        if value is not None:
            now = [THROTTLE_BITS[b] for b in range(4) if value >> b & 1]
            ever = [THROTTLE_BITS[b] for b in range(4) if value >> (b + 16) & 1]
            return {"known": True, "source": source, "value": f"0x{value:x}", "now": now, "since_boot": ever}
    hw = root / "sys/class/hwmon"
    try:
        dirs = sorted(hw.iterdir())
    except OSError:
        dirs = []
    for d in dirs:
        if _read(d / "name") == "rpi_volt":
            alarm = _read(d / "in0_lcrit_alarm")
            if alarm in ("0", "1"):
                return {"known": True, "source": "hwmon", "value": None, "now": ["電壓不足"] if alarm == "1" else [],
                        "since_boot": None}
    return {"known": False, "source": None, "value": None, "now": [], "since_boot": None}


def wifi(root: Path = Path("/")) -> dict | None:
    """/proc/net/wireless：第一個無線網卡的訊號（dBm）。沒有無線網卡（例如插網路線）回 None。"""
    text = _read(root / "proc/net/wireless")
    if not text:
        return None
    for line in text.splitlines()[2:]:
        if ":" not in line:
            continue
        iface, rest = line.split(":", 1)
        parts = rest.split()
        try:
            level = float(parts[2].rstrip("."))
        except (IndexError, ValueError):
            continue
        return {"iface": iface.strip(), "level_dbm": int(level)}
    return None


def uptime_s(root: Path = Path("/")) -> float | None:
    text = _read(root / "proc/uptime")
    try:
        return float(text.split()[0]) if text else None
    except (ValueError, IndexError):
        return None


def memory_mb(root: Path = Path("/")) -> dict | None:
    text = _read(root / "proc/meminfo")
    if not text:
        return None
    vals = {}
    for line in text.splitlines():
        k, _, v = line.partition(":")
        if k in ("MemTotal", "MemAvailable"):
            try:
                vals[k] = int(v.split()[0]) // 1024
            except (ValueError, IndexError):
                pass
    if "MemTotal" not in vals or "MemAvailable" not in vals:
        return None
    return {"total": vals["MemTotal"], "available": vals["MemAvailable"]}


def disk_free_gb(path: Path) -> float | None:
    try:
        return round(shutil.disk_usage(path).free / 1e9, 1)
    except OSError:
        return None


def build_info(path: Path = BUILD_FILE) -> dict | None:
    """部署腳本寫的 commit 與時間。直接從原始碼跑（開發機）沒有這個檔，就回 None，不猜。"""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("commit"), str):
        return None
    return {"commit": data["commit"][:12], "dirty": bool(data.get("dirty")), "deployed_at": str(data.get("deployed_at") or "")[:32]}


def pi_extra(root: Path = Path("/"), data_dir: Path | None = None) -> dict:
    try:
        cores = os.cpu_count()
    except NotImplementedError:
        cores = None
    return {"throttled": throttled(root), "wifi": wifi(root), "uptime_s": uptime_s(root), "memory_mb": memory_mb(root),
            "disk_free_gb": disk_free_gb(data_dir or Path.home()), "cores": cores, "build": build_info()}


# ================================================================ 舵機讀值：記住「設定頁上次看到讀值」的時間
class ServoSeen:
    """duckd 回報裡有舵機電壓／溫度時記下時間（牆上時鐘）。只記時間，不拿舊數字出來顯示。

    這是**設定頁**看到的時間：只有有人開著設定頁時才會問 duckd，設定頁重啟後就忘了。
    """

    def __init__(self, clock: Callable[[], float] = time.time):
        self.clock = clock
        self.voltage_at: float | None = None
        self.temp_at: float | None = None

    def update(self, duckd: dict) -> None:
        now = self.clock()
        if isinstance(duckd.get("servo_voltage_v"), (int, float)):
            self.voltage_at = now
        if isinstance(duckd.get("servo_temp_max_c"), (int, float)):
            self.temp_at = now


def _num(x) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _ago(seconds: float) -> str:
    s = int(max(0, seconds))
    if s < 60:
        return f"{s} 秒前"
    if s < 3600:
        return f"{s // 60} 分鐘前"
    if s < 86400:
        return f"{s // 3600} 小時 {s % 3600 // 60} 分前"
    return f"{s // 86400} 天前"


def _duration(seconds: float) -> str:
    s = int(seconds)
    d, h, m = s // 86400, s % 86400 // 3600, s % 3600 // 60
    if d:
        return f"{d} 天 {h} 小時"
    if h:
        return f"{h} 小時 {m} 分"
    return f"{m} 分"


def _clock_text(ts: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(ts))


def no_reading_reason(duckd: dict, walk_state: str | None) -> str:
    """duckd 為什麼現在沒有舵機讀值（給人看的）。照 duckd 回報的狀態，不猜。"""
    if not duckd.get("reachable"):
        return "duckd 沒在跑或連不上"
    if duckd.get("bus_lent"):
        return "匯流排借給舵機控制台（調校模式）"
    if walk_state and walk_state not in ("idle", "failed"):
        return "走路交接中，匯流排借給步態主機"
    head = (duckd.get("head") or {}).get("state")
    if head in ("relaxed", "off"):
        return "頭部沒出力，duckd 沒在讀匯流排（有對話時會自動接手）"
    if head == "resting":
        return "頭正在放到休息姿勢"
    if duckd.get("engaged") or head in ("active", "parked"):
        return "duckd 接手了，但這一刻沒有讀到"
    return "duckd 沒有接手匯流排"


def _item(key: str, label: str, value: str, level: str = "info", detail: str = "") -> dict:
    return {"key": key, "label": label, "value": value, "level": level, "detail": detail[:300]}


def view(duckd: dict, pi: dict, seen: ServoSeen, walk_state: str | None = None, version: str = "",
         low_battery_v: float = LOW_BATTERY_WARN_DEFAULT_V, refuse_v: float = VOLT_WARN_V) -> list[dict]:
    """頁面最上方那一列，依固定順序。level：ok／warn／bad＝照現成門檻判斷；none＝沒有讀值；info＝沒有門檻、只顯示數字。"""
    now = seen.clock()
    items: list[dict] = []
    reach = bool(duckd.get("reachable"))

    # 舵機電壓
    v = _num(duckd.get("servo_voltage_v")) if reach else None
    if v is not None:
        lvl = "bad" if v < VOLT_STOP_V else "warn" if v < max(refuse_v, low_battery_v) else "ok"
        if lvl == "bad":
            note = f"低於 {VOLT_STOP_V:g} V：舵機控制台會停機，電池快沒電"
        elif v < refuse_v:
            note = f"低於 {refuse_v:g} V：duckd 不接新動作"
        elif lvl == "warn":
            note = (f"低於快沒電預警線 {low_battery_v:g} V（設定頁可調）：該充電了。"
                    "這裡是單次讀值；眼睛的「沒電了」用 10 秒中位數、持續 30 秒才觸發")
        else:
            note = f"正常（快沒電預警線 {low_battery_v:g} V 以上）"
        items.append(_item("servo_v", "舵機電壓", f"{v:.1f} V", lvl, f"頭部舵機各顆電壓的中位數（duckd 讀的）。{note}"))
    else:
        why = no_reading_reason(duckd, walk_state)
        last = f"設定頁上次看到讀值：{_clock_text(seen.voltage_at)}（{_ago(now - seen.voltage_at)}）" if seen.voltage_at else "設定頁開著的這段時間還沒看到讀值"
        items.append(_item("servo_v", "舵機電壓", "沒有讀值", "none", f"{why}。{last}"))

    # 舵機溫度（最熱的一顆）
    t = _num(duckd.get("servo_temp_max_c")) if reach else None
    if t is not None:
        lvl = "bad" if t >= TEMP_STOP_C else "warn" if t >= TEMP_WARN_C else "ok"
        note = {"bad": f"≥ {TEMP_STOP_C} °C：舵機控制台會停機", "warn": f"≥ {TEMP_WARN_C} °C：duckd 不接新動作"}.get(lvl, f"正常（低於 {TEMP_WARN_C} °C）")
        items.append(_item("servo_temp", "舵機最高溫", f"{t:g} °C", lvl, f"頭部舵機最熱的一顆，連續 3 次讀到才算（duckd 讀的）。{note}"))
    else:
        why = no_reading_reason(duckd, walk_state)
        last = f"設定頁上次看到讀值：{_clock_text(seen.temp_at)}（{_ago(now - seen.temp_at)}）" if seen.temp_at else "設定頁開著的這段時間還沒看到讀值"
        items.append(_item("servo_temp", "舵機最高溫", "沒有讀值", "none", f"{why}。{last}"))

    # Pi 溫度：設定服務自己讀 /sys（不需要 duckd）
    c = _num(pi.get("cpu_temp_c"))
    if c is not None:
        lvl = "bad" if c >= CPU_HARD_C else "warn" if c >= CPU_SOFT_C else "ok"
        note = {"bad": f"≥ {CPU_HARD_C} °C：韌體大幅降頻", "warn": f"≥ {CPU_SOFT_C} °C：韌體開始降頻"}.get(lvl, f"正常（低於 {CPU_SOFT_C} °C）")
        items.append(_item("cpu_temp", "Pi 溫度", f"{c:g} °C", lvl, f"Pi 4 CPU 溫度。{note}"))
    else:
        items.append(_item("cpu_temp", "Pi 溫度", "沒有讀值", "none", "讀不到 /sys/class/thermal/thermal_zone0/temp（不是 Pi？）"))

    # Pi 供電與降頻
    th = pi.get("throttled") or {}
    if th.get("known"):
        src = {"sysfs": "韌體 get_throttled", "vcgencmd": "vcgencmd get_throttled", "hwmon": "rpi_volt（只知道現在）"}.get(th.get("source"), "")
        raw = f"（{th['value']}）" if th.get("value") else ""
        if th.get("now"):
            items.append(_item("power", "Pi 供電", "、".join(th["now"]), "bad", f"現在：{'、'.join(th['now'])}。來源：{src}{raw}。電源或線材供電不夠，Pi 可能當機或 SD 卡損壞"))
        elif th.get("since_boot"):
            items.append(_item("power", "Pi 供電", "開機後發生過問題", "warn", f"現在正常；開機以來發生過：{'、'.join(th['since_boot'])}。來源：{src}{raw}"))
        else:
            ever = "" if th.get("since_boot") is None else "，開機以來也沒發生過"
            items.append(_item("power", "Pi 供電", "正常", "ok", f"沒有電壓不足或降頻{ever}。來源：{src}{raw}"))
    else:
        items.append(_item("power", "Pi 供電", "不知道", "none", "讀不到 get_throttled（設定服務看不到 /dev/vchiq，這台核心也沒有 sysfs 的 get_throttled）。可以在 Pi 上跑 vcgencmd get_throttled"))

    # 異常（duckd 回報的 faults＋模式）
    if reach:
        faults = [FAULT_LABEL.get(f, f) for f in duckd.get("faults") or []]
        mode = duckd.get("mode")
        if mode == "estop" and "緊急停止中" not in faults:
            faults.append("緊急停止中")
        if mode == "fallen":
            faults.append("跌倒")
        if faults:
            items.append(_item("faults", "異常", "、".join(faults), "bad", "duckd 回報的異常。緊急停止只能在鴨子本機解除（duckd-ctl clear-estop）"))
        else:
            items.append(_item("faults", "異常", "沒有", "ok", "duckd 沒有回報異常"))
        items.append(_item("nous", "Nous", "已連上" if duckd.get("hub_connected") else "沒連上",
                           "ok" if duckd.get("hub_connected") else "warn", "duckd 和 Nous（Mac mini）之間的 duck-link 連線"))
        p = duckd.get("presence")
        items.append(_item("talk", "對話", PRESENCE_LABEL.get(p, str(p or "不知道")), "info", f"duckd 收到的對話狀態（presence：{p}）"))
    else:
        items.append(_item("duckd", "duckd", "連不上", "bad", "duckd 沒在跑或本機 socket 連不上：舵機讀值、Nous 連線、對話狀態都看不到"))

    # 沒有現成門檻的：只顯示數字
    w = pi.get("wifi")
    if isinstance(w, dict):
        items.append(_item("wifi", "Wi-Fi", f"{w['level_dbm']} dBm", "info", f"{w['iface']} 的訊號強度（越接近 0 越強）"))
    load1, cores = _num(pi.get("load1")), pi.get("cores")
    if load1 is not None:
        items.append(_item("load", "負載", f"{load1:g}" + (f"／{cores} 核" if cores else ""), "info", "1 分鐘平均負載"))
    mem = pi.get("memory_mb")
    if isinstance(mem, dict):
        items.append(_item("mem", "記憶體", f"剩 {mem['available'] / 1024:.1f} GB", "info", f"可用 {mem['available']} MB／共 {mem['total']} MB"))
    disk = _num(pi.get("disk_free_gb"))
    if disk is not None:
        items.append(_item("disk", "儲存空間", f"剩 {disk:g} GB", "info", "設定資料所在的磁碟（SD 卡）剩餘空間"))
    up = _num(pi.get("uptime_s"))
    if up is not None:
        items.append(_item("uptime", "開機", _duration(up), "info", "Pi 這次開機到現在"))
    b = pi.get("build")
    if isinstance(b, dict):
        items.append(_item("build", "版本", b["commit"][:7] + ("＋未提交改動" if b["dirty"] else ""), "info",
                           f"設定頁部署時的 commit {b['commit']}{'（部署時有未提交的改動）' if b['dirty'] else ''}，部署於 {b['deployed_at']}。duckd 等其他服務各自部署，版本可能不同"))
    else:
        items.append(_item("build", "版本", f"v{version}" if version else "不知道", "info", "沒有部署紀錄（_build.json）：直接從原始碼跑，或用舊版部署腳本裝的"))
    return items


def strip_view(items: list[Any]) -> list[Any]:
    """手機上一列放不下：有問題的（bad、warn）排前面，其餘照原順序。"""
    rank = {"bad": 0, "warn": 1}
    return sorted(items, key=lambda i: rank.get(i["level"], 2))
