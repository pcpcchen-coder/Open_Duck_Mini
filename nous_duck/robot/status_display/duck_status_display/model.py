"""把讀到的資料（`sources.Snapshot`）變成每一頁要顯示的幾行字、以及要插播的異常。純函式，不碰硬體。

門檻（ADR-0025 §2.4）和 E 線設定頁「系統資訊」相同；`tests/test_model.py` 讀原始檔核對：
- 舵機電壓 6.6 V：duckd/limits.py VOLT_REFUSE_V（duckd 不接新動作）＝ servo_console VOLT_WARN_V
- 舵機電壓 6.0 V：servo_console/controller.py VOLT_STOP_V（控制台停機）
- 舵機溫度 55 °C：duckd/limits.py TEMP_REFUSE_C ＝ servo_console TEMP_WARN_C；65 °C：servo_console TEMP_STOP_C
- Pi CPU 80／85 °C：Pi 4 韌體開始降頻／大幅降頻
"""
from __future__ import annotations

from dataclasses import dataclass

from . import texts as T
from .sources import Snapshot

VOLT_WARN_V = 6.6
VOLT_STOP_V = 6.0
TEMP_WARN_C = 55
TEMP_STOP_C = 65
CPU_SOFT_C = 80
CPU_HARD_C = 85
#: duckd 連不上多久才插播（服務重啟約 3 秒，不要每次都閃一下）
DUCKD_DOWN_ALERT_S = 30.0

#: 這些 walk-status 狀態代表「正在走或正在交接」：螢幕不寫匯流排（ADR-0025 §2.3）
WALK_ACTIVE = ("preparing", "launching", "walking", "finishing", "reclaiming")

PAGES = ("power", "temp", "net", "state")


@dataclass(frozen=True)
class Alert:
    key: str
    level: str  # warn | bad
    text: str


def _num(x) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


# ================================================================ 讀值
def servo_voltage(s: Snapshot) -> float | None:
    """duckd 讀到的舵機電壓（14 顆中位數）。duckd 沒接手匯流排時 duckd 不會給 → None。"""
    st = (s.duckd or {}).get("state") or {}
    b = st.get("battery") or {}
    return _num(b.get("voltage_v")) if b.get("source") == "servo_bus" else None


def servo_temp(s: Snapshot) -> float | None:
    st = (s.duckd or {}).get("state") or {}
    return _num((st.get("temperature_c") or {}).get("servo_max"))


def walk_state(s: Snapshot) -> str | None:
    """walk-status 的 state；duckd 沒建立走路交接回 unsupported；連不上回 None。"""
    w = s.walk
    if w is None:
        return None
    if not w.get("ok"):
        return "unsupported"
    st = w.get("state")
    return st if isinstance(st, str) else None


def gait_has_bus(s: Snapshot) -> bool:
    lent = (s.duckd or {}).get("bus_lent")
    return isinstance(lent, dict) and lent.get("kind") == "gait"


def moving(s: Snapshot) -> bool:
    """走路中或交接中（walk-status，或匯流排借給步態 host），或有會讀 IMU 的程式在跑。"""
    return walk_state(s) in WALK_ACTIVE or gait_has_bus(s) or bool(s.imu_users)


def head_state(s: Snapshot) -> str | None:
    d = s.duckd
    if d is None:
        return None
    hw = d.get("hold_watch")
    if isinstance(hw, dict) and hw.get("state") in T.HEAD:
        return hw["state"]
    return "active" if d.get("engaged") else None


def no_reading_reason(s: Snapshot) -> str:
    """為什麼沒有舵機讀值。照 duckd 回報的狀態，不猜（和設定頁 sysinfo.no_reading_reason 同一套判斷）。"""
    d = s.duckd
    if d is None:
        return "duckd_down"
    if d.get("bus_lent"):
        return "walking" if gait_has_bus(s) or walk_state(s) in WALK_ACTIVE else "lent_console"
    if walk_state(s) in WALK_ACTIVE:
        return "walking"
    head = head_state(s)
    if head in ("relaxed", "off"):
        return "relaxed"
    if head == "resting":
        return "resting"
    if d.get("engaged") or head in ("active", "parked"):
        return "engaged_no_read"
    return "not_engaged"


def volt_level(v: float) -> str:
    return "bad" if v < VOLT_STOP_V else "warn" if v < VOLT_WARN_V else "ok"


def temp_level(t: float) -> str:
    return "bad" if t >= TEMP_STOP_C else "warn" if t >= TEMP_WARN_C else "ok"


def cpu_level(t: float) -> str:
    return "bad" if t >= CPU_HARD_C else "warn" if t >= CPU_SOFT_C else "ok"


def _v(v: float) -> str:
    return f"{v:.1f}V"


def _c(t: float) -> str:
    return f"{t:.0f}°C"


# ================================================================ 每一頁
def page_lines(page: str, s: Snapshot, show_ip: bool = True) -> list[str]:
    """一頁的 3 行內容（標題另外畫）。"""
    L = T.LABEL
    if page == "power":
        v = servo_voltage(s)
        if v is not None:
            servo = [f"{L['servo']} {_v(v)} {T.VOLT_LEVEL[volt_level(v)]}", ""]
        else:
            servo = [f"{L['servo']} {T.NO_READING}", T.NO_READING_REASON[no_reading_reason(s)]]
        th = s.throttled
        if not th.get("known"):
            p = "unknown"
        elif th.get("undervolt_now"):
            p = "now"
        elif th.get("undervolt_ever"):
            p = "since_boot"
        else:
            p = "ok"
        return [*servo, f"{L['pi_power']} {T.POWER[p]}"]
    if page == "temp":
        c = s.cpu_temp_c
        pi = f"{L['pi']} {_c(c)} {T.LEVEL[cpu_level(c)]}" if c is not None else f"{L['pi']} {T.NO_READING}"
        t = servo_temp(s)
        servo = f"{L['servo']} {_c(t)} {T.LEVEL[temp_level(t)]}" if t is not None else f"{L['servo']} {T.NO_READING}"
        th = s.throttled
        if not th.get("known") or th.get("throttle_now") is None:
            k = "unknown"
        else:
            k = "now" if th["throttle_now"] else "since_boot" if th.get("throttle_ever") else "ok"
        return [pi, servo, f"{L['throttle']} {T.THROTTLE[k]}"]
    if page == "net":
        w = s.wifi
        wifi = f"{L['wifi']} {w['level_dbm']}dBm" if w else f"{L['wifi']} {T.NONE}"
        if not show_ip:
            ip = f"{L['ip']} {T.IP_HIDDEN}"
        else:
            ip = s.ip if s.ip else f"{L['ip']} {T.NONE}"
        hub = None if s.duckd is None else bool(s.duckd.get("connected"))
        return [wifi, ip, f"{L['nous']} {T.NOUS[hub]}"]
    if page == "state":
        if s.duckd is None:
            talk = T.ALERT["duckd_down"]
            head = f"{L['head']} {T.UNKNOWN}"
        else:
            p = (s.duckd.get("state") or {}).get("presence")
            talk = f"{L['talk']} {T.PRESENCE.get(p, T.UNKNOWN)}"
            h = head_state(s)
            head = f"{L['head']} {T.HEAD.get(h, T.UNKNOWN)}"
        ws = walk_state(s)
        walk = f"{L['walk']} {T.WALK.get(ws, T.UNKNOWN)}" if ws else f"{L['walk']} {T.UNKNOWN}"
        return [talk, head, walk]
    raise ValueError(page)


# ================================================================ 插播
def alerts(s: Snapshot) -> list[Alert]:
    """要插播的異常，危險的排前面。沒有讀值不算異常（電源頁會照實寫「沒有讀值」）。"""
    out: list[Alert] = []
    if s.duckd is not None:
        st = s.duckd.get("state") or {}
        faults = [f for f in st.get("faults") or [] if isinstance(f, str)]
        mode = st.get("mode")
        if mode == "estop" and "estop_latched" not in faults:
            faults.append("estop")
        if mode == "fallen":
            faults.append("fallen")
        for f in faults:
            if f == "low_voltage" and servo_voltage(s) is not None:
                continue  # 下面用數字顯示
            out.append(Alert(f, "bad", T.ALERT.get(f, T.ALERT["other_fault"])))
    elif s.duckd_down_s >= DUCKD_DOWN_ALERT_S:
        out.append(Alert("duckd_down", "warn", T.ALERT["duckd_down"]))
    v = servo_voltage(s)
    if v is not None and volt_level(v) != "ok":
        out.append(Alert("servo_v", volt_level(v), f"{T.ALERT['servo_v']} {_v(v)}"))
    t = servo_temp(s)
    if t is not None and temp_level(t) != "ok":
        out.append(Alert("servo_t", temp_level(t), f"{T.ALERT['servo_t']} {_c(t)}"))
    c = s.cpu_temp_c
    if c is not None and cpu_level(c) != "ok":
        out.append(Alert("pi_t", cpu_level(c), f"{T.ALERT['pi_t']} {_c(c)}"))
    th = s.throttled
    if th.get("known") and th.get("undervolt_now"):
        out.append(Alert("pi_power", "bad", T.ALERT["pi_power"]))
    if th.get("known") and th.get("throttle_now"):
        out.append(Alert("pi_throttle", "warn", T.ALERT["pi_throttle"]))
    # 同一件事只留一行（例如 duckd 回報 servo_overheat，又有溫度數字）
    seen: set[str] = set()
    uniq = []
    for a in sorted(out, key=lambda a: 0 if a.level == "bad" else 1):
        if a.key == "servo_overheat" and any(x.key == "servo_t" for x in out):
            continue
        if a.key not in seen:
            seen.add(a.key)
            uniq.append(a)
    return uniq


def alert_lines(items: list[Alert]) -> list[str]:
    """插播頁的 3 行：超過 3 項時最後一行寫「還有 N 項」。"""
    if len(items) <= 3:
        return [a.text for a in items] + [""] * (3 - len(items))
    return [items[0].text, items[1].text, T.ALERT["more"].format(n=len(items) - 2)]
