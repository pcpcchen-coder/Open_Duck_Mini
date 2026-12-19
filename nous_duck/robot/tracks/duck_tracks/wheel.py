"""STS3215 輪模式（定速模式）：位址、速度編碼、進出輪模式、回讀解碼、位置展開。

**沒有在實機上核對的地方**（2026-12-07 舵機到貨前寫的；速度單位與方向位元 2026-12-19 實機 T3 核對過，見 README「沒有核對的地方」）：
- 輪模式的速度單位：這裡假設目標速度（位址 46）與目前速度（位址 58）的單位都是 steps/s
  （4096 steps＝一圈，也就是約 0.0146 rpm）。依據是記憶中的 Feetech SCServo SDK（SMS_STS）寫法，
  本次沒有重新查證，也沒有在 STS3215-C001 上量過。台架第一步用 `calibrate` 核對；
  若不符，改 `SPEED_UNIT_STEPS_PER_S`。
- 方向位元：假設 bit 15 是方向（sign-magnitude），哪個方向算正、正速度時位置往哪邊走都沒核對。
  `calibrate` 會印出「下正速度時位置增加或減少」；若是減少，改 `POS_DIR_PER_SPEED_SIGN`。
- 位置回讀在輪模式下假設在 0–4095 繞回（使用者提供）；用 `Unwrapper` 展開。
- 改模式的流程（扭力關 → 解鎖 → 寫模式 → 上鎖 → 讀回）是保守做法；C001 是否一定要解鎖才能改
  位址 33 沒核對。
- 位址 41（加速度）沒有寫：舵機自己的加速度設定會疊加在軟體斜坡上，`setup` 會印出目前值。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .sts import Bus, BusError

# 記憶體表（位址同 nous_duck/tools/servo_bench.py；電流、負載解碼同 servo_console/bus.py）
ADDR_MODEL = 3  # 2 bytes
ADDR_ID = 5
ADDR_MODE = 33  # EEPROM：0 位置、1 定速輪模式
ADDR_TORQUE = 40
ADDR_ACCEL = 41
ADDR_GOAL_POS = 42  # 2 bytes
ADDR_GOAL_SPEED = 46  # 2 bytes，sign-magnitude
ADDR_LOCK = 55  # 0 解鎖 EEPROM、1 上鎖
ADDR_PRESENT_POS = 56  # 2 bytes
ADDR_PRESENT_SPEED = 58  # 2 bytes，sign-magnitude
ADDR_PRESENT_LOAD = 60  # 2 bytes，bit 10 方向，0–1000 千分比
ADDR_VOLTAGE = 62  # 0.1 V
ADDR_TEMP = 63  # °C
ADDR_STATUS = 65
ADDR_MOVING = 66
ADDR_CURRENT = 69  # 2 bytes，每單位 6.5 mA，bit 15 方向

# 一次讀 56–70（15 bytes）：位置、速度、負載、電壓、溫度、狀態、移動中、電流。
# 和 Feetech SDK 的 FeedBack() 讀同一段（記憶中的寫法，未在實機核對）。
TELEMETRY_ADDR = ADDR_PRESENT_POS
TELEMETRY_LEN = ADDR_CURRENT + 2 - ADDR_PRESENT_POS

MODE_POSITION = 0
MODE_WHEEL = 1
MODEL_STS3215 = 777

STEPS_PER_REV = 4096
SIGN_BIT = 0x8000  # 速度、電流的方向位元（待實機核對）
LOAD_SIGN_BIT = 0x400

# 速度暫存器每單位等於幾 steps/s。假設 1（待 `calibrate` 核對）。
SPEED_UNIT_STEPS_PER_S = 1.0
# 下正速度時位置往哪邊走：+1＝增加（假設，待 `calibrate` 核對）。里程用。
POS_DIR_PER_SPEED_SIGN = +1

# 預設速度上限：3400 steps/s ≈ 49.8 rpm。STS3215 7.4 V 空載約 52 rpm（Waveshare 規格頁，
# 見 nous_duck/hardware/tracks/README.md §5），留一點餘裕。有負載時實際會更慢。
DEFAULT_MAX_STEPS = 3400
REG_MAX = 0x7FFF

CURRENT_MA_PER_UNIT = 6.5  # 沒有用電表校正（同 servo_console）

# 狀態位元（位址 65；遮罩值，同 servo_console/bus.py 與 servo_bench 的位元編號）
STATUS_VOLTAGE = 1
STATUS_ANGLE_SENSOR = 2
STATUS_OVERHEAT = 4
STATUS_CURRENT = 8
STATUS_ANGLE = 16
STATUS_OVERLOAD = 32
STATUS_TEXT = {
    STATUS_VOLTAGE: "電壓",
    STATUS_ANGLE_SENSOR: "角度感測器",
    STATUS_OVERHEAT: "過熱",
    STATUS_CURRENT: "電流",
    STATUS_ANGLE: "角度",
    STATUS_OVERLOAD: "過載",
}


class WheelModeError(BusError):
    """進出輪模式失敗（回讀不符或通訊失敗）。"""


# ---------------------------------------------------------------------------
# 編碼與換算
# ---------------------------------------------------------------------------


def encode_signed(value: int, sign_bit: int = SIGN_BIT) -> int:
    """sign-magnitude 編碼：大小放低位，負數加上方向位元。"""
    mag = abs(int(value))
    if mag >= sign_bit:
        raise ValueError(f"{value} 超出可編碼範圍（< {sign_bit}）")
    return mag | sign_bit if value < 0 else mag


def decode_signed(raw: int, sign_bit: int = SIGN_BIT) -> int:
    mag = raw & (sign_bit - 1)
    return -mag if raw & sign_bit else mag


def steps_to_reg(steps_per_s: float) -> int:
    """steps/s → 速度暫存器值（sign-magnitude）。"""
    units = int(round(steps_per_s / SPEED_UNIT_STEPS_PER_S))
    units = max(-REG_MAX, min(REG_MAX, units))
    return encode_signed(units)


def reg_to_steps(raw: int) -> float:
    return decode_signed(raw) * SPEED_UNIT_STEPS_PER_S


def rpm_to_steps(rpm: float) -> float:
    return rpm * STEPS_PER_REV / 60.0


def steps_to_rpm(steps_per_s: float) -> float:
    return steps_per_s * 60.0 / STEPS_PER_REV


def clamp_steps(steps_per_s: float, limit: float = DEFAULT_MAX_STEPS) -> float:
    return max(-limit, min(limit, steps_per_s))


def decode_load_pct(raw: int) -> float:
    """位址 60：bit 10 是方向，0–1000 是千分比。回傳帶正負號的百分比。"""
    value = (raw & 0x3FF) / 10.0
    return -value if raw & LOAD_SIGN_BIT else value


def decode_current_ma(raw: int) -> float:
    """位址 69：bit 15 是方向，每單位 6.5 mA。回傳帶正負號的 mA。"""
    return decode_signed(raw) * CURRENT_MA_PER_UNIT


def decode_status(raw: int) -> list[str]:
    return [text for bit, text in STATUS_TEXT.items() if raw & bit]


def decode_position(raw: int) -> int:
    """同 servo_bench：bit 15 當符號。輪模式下預期是 0–4095。"""
    return decode_signed(raw)


# ---------------------------------------------------------------------------
# 回讀
# ---------------------------------------------------------------------------


@dataclass
class Telemetry:
    sid: int
    position_raw: int
    speed_steps: float  # 帶正負號，steps/s（依 SPEED_UNIT_STEPS_PER_S 換算）
    load_pct: float
    voltage_v: float
    temp_c: int
    status: int
    moving: int
    current_ma: float

    @property
    def status_text(self) -> list[str]:
        return decode_status(self.status)


def parse_telemetry(sid: int, data: bytes) -> Telemetry:
    if len(data) != TELEMETRY_LEN:
        raise BusError(f"ID {sid} 回讀長度 {len(data)}，期望 {TELEMETRY_LEN}")

    def u16(addr: int) -> int:
        i = addr - TELEMETRY_ADDR
        return data[i] | (data[i + 1] << 8)

    def u8(addr: int) -> int:
        return data[addr - TELEMETRY_ADDR]

    return Telemetry(
        sid=sid,
        position_raw=decode_position(u16(ADDR_PRESENT_POS)),
        speed_steps=reg_to_steps(u16(ADDR_PRESENT_SPEED)),
        load_pct=decode_load_pct(u16(ADDR_PRESENT_LOAD)),
        voltage_v=u8(ADDR_VOLTAGE) / 10.0,
        temp_c=u8(ADDR_TEMP),
        status=u8(ADDR_STATUS),
        moving=u8(ADDR_MOVING),
        current_ma=decode_current_ma(u16(ADDR_CURRENT)),
    )


def read_telemetry(bus: Bus, sid: int) -> Telemetry:
    return parse_telemetry(sid, bus.read(sid, TELEMETRY_ADDR, TELEMETRY_LEN))


def read_mode(bus: Bus, sid: int) -> int:
    return bus.read_u8(sid, ADDR_MODE)


# ---------------------------------------------------------------------------
# 設定快照（給「拿拆下來的關節舵機當履帶」用：不假設是出廠值，先讀出來看）
# ---------------------------------------------------------------------------

#: (名稱, 位址, 位元組數, 中文說明)。位址依記憶中的 Feetech STS 記憶體表（SMS_STS），
#: 和 servo_bench.py／pypot 對得上的只有 P、D、I、模式、加速度、85；其他**沒有在實機核對**。
SNAPSHOT_REGS: tuple[tuple[str, int, int, str], ...] = (
    ("baud", 6, 1, "鮑率代碼"),
    ("return_delay", 7, 1, "回應延遲"),
    ("status_return_level", 8, 1, "回應等級"),
    ("min_angle_limit", 9, 2, "角度下限"),
    ("max_angle_limit", 11, 2, "角度上限"),
    ("max_temp", 13, 1, "溫度上限 °C"),
    ("max_voltage", 14, 1, "電壓上限 0.1 V"),
    ("min_voltage", 15, 1, "電壓下限 0.1 V"),
    ("max_torque", 16, 2, "最大扭力 /1000"),
    ("phase", 18, 1, "相位（特殊功能位元）"),
    ("unload_condition", 19, 1, "卸載條件"),
    ("led_alarm", 20, 1, "LED 警示條件"),
    ("p", 21, 1, "位置 P"),
    ("d", 22, 1, "位置 D"),
    ("i", 23, 1, "位置 I"),
    ("min_startup_force", 24, 2, "最小啟動力"),
    ("cw_dead_zone", 26, 1, "順時針死區"),
    ("ccw_dead_zone", 27, 1, "逆時針死區"),
    ("protection_current", 28, 2, "保護電流"),
    ("angular_resolution", 30, 1, "角度解析度"),
    ("position_offset", 31, 2, "位置偏移（bit 11 符號）"),
    ("mode", 33, 1, "運轉模式"),
    ("protective_torque", 34, 1, "保護扭力"),
    ("protection_time", 35, 1, "保護時間"),
    ("overload_torque", 36, 1, "過載扭力"),
    ("speed_p", 37, 1, "速度環 P"),
    ("overcurrent_time", 38, 1, "過電流保護時間"),
    ("speed_i", 39, 1, "速度環 I"),
    ("torque_enable", 40, 1, "扭力開關（RAM）"),
    ("acceleration", 41, 1, "加速度（RAM）"),
    ("torque_limit", 48, 2, "扭力限制 /1000（RAM）"),
    ("max_acceleration", 85, 1, "最大加速度（85，pypot 註明不在官方表）"),
)
SNAPSHOT_EEPROM = (6, 34)  # 一次讀 6–39
SNAPSHOT_RAM = (40, 10)  # 一次讀 40–49
OFFSET_SIGN_BIT = 0x800
FULL_RANGE = (0, STEPS_PER_REV - 1)
TORQUE_FULL = 1000


def read_snapshot(bus: Bus, sid: int) -> dict[str, int]:
    """只讀不寫：讀回 `SNAPSHOT_REGS` 列的每個暫存器（原始值）。"""
    blocks = {}
    for start, n in (SNAPSHOT_EEPROM, SNAPSHOT_RAM):
        data = bus.read(sid, start, n)
        for i, b in enumerate(data):
            blocks[start + i] = b
    blocks[85] = bus.read_u8(sid, 85)
    out = {}
    for name, addr, size, _ in SNAPSHOT_REGS:
        out[name] = blocks[addr] if size == 1 else blocks[addr] | (blocks[addr + 1] << 8)
    return out


def decode_offset(raw: int) -> int:
    return decode_signed(raw, OFFSET_SIGN_BIT)


def snapshot_problems(snap: dict[str, int], voltage_v: float | None = None) -> tuple[list[str], list[str]]:
    """看快照有沒有不適合直接改輪模式的地方。回傳 (拒絕的理由, 警告)。

    拿拆下來的腳踝舵機時，這些值可能被上游 configure_motor.py、servo_bench 或之前台架改過，
    不能當成出廠值。只有「模式不是 0／1」會拒絕；其他印出來讓人判斷，工具不自己改。
    """
    refuse: list[str] = []
    warn: list[str] = []
    mode = snap["mode"]
    if mode not in (MODE_POSITION, MODE_WHEEL):
        refuse.append(f"模式暫存器（33）是 {mode}，不是 0（位置）或 1（輪）。可能被設成 PWM 或步進模式，"
                      "工具不知道從這個狀態改過來會怎樣，先停下來問。")
    lo, hi = snap["min_angle_limit"], snap["max_angle_limit"]
    if (lo, hi) != FULL_RANGE:
        warn.append(f"角度上下限是 {lo}–{hi}，不是 0–4095（當腳踝時可能設過）。輪模式會不會忽略上下限**沒有查證**："
                    "T3 `calibrate` 要確認位置能整圈繞回；轉不過去就停下來，不要自己改 EEPROM。")
    off = decode_offset(snap["position_offset"])
    if off != 0:
        warn.append(f"位置偏移（31）是 {off}。輪模式只用位置的差，不影響速度和里程；"
                    "換回關節時它還在，記下來，不要清掉。")
    for key, text in (("max_torque", "最大扭力（16）"), ("torque_limit", "扭力限制（48）")):
        if snap[key] < TORQUE_FULL:
            warn.append(f"{text}是 {snap[key]}/1000，履帶出力會被限制。上坡、原地轉可能推不動。")
    if snap["status_return_level"] != 1:
        warn.append(f"回應等級（8）是 {snap['status_return_level']}，不是 1。工具的寫入都等回應，"
                    "不是 1 的話寫入可能被判成沒回應而中止（中止時會報錯，不會假裝成功）。")
    if snap["acceleration"] != 0:
        warn.append(f"加速度（41）是 {snap['acceleration']}：舵機自己的加速度會疊在軟體斜坡上，停車距離可能比算的長。")
    if voltage_v is not None:
        vmax, vmin = snap["max_voltage"] / 10.0, snap["min_voltage"] / 10.0
        if vmax and voltage_v >= vmax - 0.3:
            warn.append(f"電壓 {voltage_v:.1f} V 接近電壓上限 {vmax:.1f} V，電池充飽時可能觸發電壓保護。")
        if vmin and voltage_v <= vmin + 0.3:
            warn.append(f"電壓 {voltage_v:.1f} V 接近電壓下限 {vmin:.1f} V。")
    return refuse, warn


def format_snapshot(snap: dict[str, int]) -> str:
    parts = []
    for name, addr, _, text in SNAPSHOT_REGS:
        v = snap[name]
        shown = f"{decode_offset(v)}" if name == "position_offset" else f"{v}"
        parts.append(f"{text}[{addr}]={shown}")
    rows = ["，".join(parts[i:i + 6]) for i in range(0, len(parts), 6)]
    return "\n    ".join(rows)


# ---------------------------------------------------------------------------
# 寫速度
# ---------------------------------------------------------------------------


def write_speed(bus: Bus, sid: int, steps_per_s: float, limit: float = DEFAULT_MAX_STEPS) -> int:
    """寫目標速度（有回應＝舵機收到；有沒有真的轉要看回讀）。回傳寫入的暫存器值。"""
    reg = steps_to_reg(clamp_steps(steps_per_s, limit))
    bus.write_u16(sid, ADDR_GOAL_SPEED, reg)
    return reg


def write_speeds(bus: Bus, speeds: dict[int, float], limit: float = DEFAULT_MAX_STEPS,
                 sync: bool = False) -> dict[int, int]:
    """寫多顆的目標速度。sync=True 用 SYNC_WRITE（一個封包，沒有回應、沒有確認）。"""
    regs = {sid: steps_to_reg(clamp_steps(v, limit)) for sid, v in speeds.items()}
    if sync:
        bus.sync_write(ADDR_GOAL_SPEED, {sid: bytes([r & 0xFF, r >> 8]) for sid, r in regs.items()})
    else:
        # 一顆失敗不影響另一顆（例如一顆不回應時，另一顆還是要能照斜坡停下）
        errors = []
        for sid, r in regs.items():
            try:
                bus.write_u16(sid, ADDR_GOAL_SPEED, r)
            except BusError as e:
                errors.append(f"ID {sid}：{e}")
        if errors:
            raise BusError("寫速度失敗：" + "；".join(errors))
    return regs


def set_torque(bus: Bus, sid: int, on: bool) -> None:
    bus.write_u8(sid, ADDR_TORQUE, 1 if on else 0)


# ---------------------------------------------------------------------------
# 進出輪模式
# ---------------------------------------------------------------------------


@dataclass
class ModeChange:
    sid: int
    previous_mode: int
    new_mode: int
    lock: int
    torque: int
    steps: list[str] = field(default_factory=list)  # 實際做過的步驟（給紀錄與測試看）


def set_mode(bus: Bus, sid: int, mode: int) -> ModeChange:
    """改運轉模式：讀回原本模式 → 速度 0 → 扭力關 → 解鎖 → 寫模式 → 上鎖 → 讀回確認。

    讀回的模式或鎖不符就丟 WheelModeError，不假裝成功。結束時扭力是關的。
    """
    steps: list[str] = []
    try:
        previous = read_mode(bus, sid)
        steps.append(f"read mode={previous}")
        bus.write_u16(sid, ADDR_GOAL_SPEED, 0)
        steps.append("goal_speed=0")
        set_torque(bus, sid, False)
        steps.append("torque=0")
        bus.write_u8(sid, ADDR_LOCK, 0)
        steps.append("lock=0")
        bus.write_u8(sid, ADDR_MODE, mode)
        steps.append(f"mode={mode}")
        bus.write_u8(sid, ADDR_LOCK, 1)
        steps.append("lock=1")
        got_mode = read_mode(bus, sid)
        got_lock = bus.read_u8(sid, ADDR_LOCK)
        got_torque = bus.read_u8(sid, ADDR_TORQUE)
        steps.append(f"readback mode={got_mode} lock={got_lock} torque={got_torque}")
    except BusError as e:
        raise WheelModeError(f"ID {sid} 改模式途中通訊失敗（已做：{', '.join(steps) or '無'}）：{e}") from e
    result = ModeChange(sid, previous, got_mode, got_lock, got_torque, steps)
    if got_mode != mode:
        raise WheelModeError(f"ID {sid} 寫入模式 {mode} 後讀回 {got_mode}（原本 {previous}）")
    if got_lock != 1:
        raise WheelModeError(f"ID {sid} 模式已改成 {mode}，但 EEPROM 讀回沒有上鎖（lock={got_lock}）")
    if got_torque != 0:
        raise WheelModeError(f"ID {sid} 改模式後扭力讀回 {got_torque}，應該是 0")
    return result


def enter_wheel_mode(bus: Bus, sid: int) -> ModeChange:
    return set_mode(bus, sid, MODE_WHEEL)


def exit_wheel_mode(bus: Bus, sid: int) -> ModeChange:
    """回位置模式（0）。另外把目標位置設成目前位置，之後別的程式開扭力時不會突然跳。

    目標速度維持 0（位置模式下 0＝不限速，和 Runtime 預期的狀態一樣，見 servo_bench 的 move_to）。
    """
    change = set_mode(bus, sid, MODE_POSITION)
    try:
        pos = bus.read_u16(sid, ADDR_PRESENT_POS) & 0x0FFF
        bus.write_u16(sid, ADDR_GOAL_POS, pos)
        got = bus.read_u16(sid, ADDR_GOAL_POS)
    except BusError as e:
        raise WheelModeError(f"ID {sid} 已回位置模式，但設定目標位置時通訊失敗：{e}") from e
    if got != pos:
        raise WheelModeError(f"ID {sid} 已回位置模式，但目標位置讀回 {got}，寫入的是 {pos}")
    change.steps.append(f"goal_pos={pos}")
    return change


# ---------------------------------------------------------------------------
# 位置展開
# ---------------------------------------------------------------------------


class Unwrapper:
    """把 0–4095 繞回的位置展開成連續的步數（給里程與 calibrate 用）。

    每次取最短路徑的增量，所以兩次讀取之間轉動要小於半圈（2048 steps）。
    3400 steps/s 時要每 0.6 秒內至少讀一次；台架迴圈 20 Hz（每 0.05 s）綽綽有餘。
    增量超過 `AMBIGUOUS_STEPS` 時 `last_ambiguous` 設成 True（可能讀太慢，結果不可靠）。
    """

    AMBIGUOUS_STEPS = 1024

    def __init__(self, modulo: int = STEPS_PER_REV):
        self.modulo = modulo
        self.prev: int | None = None
        self.total = 0
        self.last_delta = 0
        self.last_ambiguous = False

    def update(self, raw: int) -> int:
        raw %= self.modulo
        if self.prev is None:
            self.prev = raw
            self.total = 0
            self.last_delta = 0
            return self.total
        half = self.modulo // 2
        delta = (raw - self.prev + half) % self.modulo - half
        self.prev = raw
        self.total += delta
        self.last_delta = delta
        self.last_ambiguous = abs(delta) > self.AMBIGUOUS_STEPS
        return self.total
