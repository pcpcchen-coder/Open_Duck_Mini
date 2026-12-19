"""模擬匯流排（mock）：模擬兩顆以上 STS3215 的記憶表與輪模式動態。

**這不是真實舵機的模型**。數字是為了讓測試與 `--sim` 跑得起來、讓安全規則有東西可以觸發而挑的；
而且模擬器和 `wheel.py` 用**同一套**速度單位與方向位元的假設，所以模擬通過**不能**證明單位或方向
是對的（那要靠實機 `calibrate`）。

模擬的內容：
- 記憶表 0–127；EEPROM 區（位址 < 40）在 lock=1 時寫入只進 RAM，`power_cycle()` 後會恢復成
  上次解鎖時寫入的值（依 Feetech 記憶表對 lock 的說明理解，未在實機核對）。
- 輪模式（位址 33＝1）且扭力開：實際速度一階追目標（時間常數 0.08 s），上限 3500 steps/s；
  扭力關：滑行，時間常數 0.3 s 降到 0。位置積分並在 0–4095 繞回。
- 電流 ≈ 0.08 A＋0.25 A × |速度|/3400＋堵轉 2.0 A；負載與 |速度| 成比例，堵轉時 95 %。
- 溫度往「環境溫度＋30 °C × 電流²」一階逼近（時間常數 180 s）；≥ 70 °C 時設過熱位元；
  堵轉超過 2 s 設過載位元。
- 可注入故障：`noreply`（不回應）、`stall`（堵轉）、`overheat`（溫度直接拉到 66 °C）、
  `voltblip`（下一次讀到的電壓是 6.4 V，之後恢復；模仿 2026-12-19 實機 T4b 的單筆低讀值）、
  `unplug`（整條匯流排：序列埠不見，之後讀寫都丟 `OSError(19, "No such device")`，模仿 12-19 傍晚
  run 中拔 USB；舵機照最後的目標速度繼續轉，和實機一樣）。
- 車身航向（`SimChassis`，ADR-0027）：由兩顆舵機的實際速度、安裝正負號與幾何算車身轉速，再乘上
  （1 − 打滑比例）；可以設右邊的有效速度比例（模仿直行偏）、陀螺儀零點偏差與雜訊、IMU 從某個時間起讀不到。
  打滑比例是一個常數，**不是**履帶與地面的模型（實際的打滑會隨速度、地面、負載變）。
"""
from __future__ import annotations

import json
import math
import random
import time
from dataclasses import dataclass

from .sts import BROADCAST, INST_PING, INST_READ, INST_SYNC_WRITE, INST_WRITE, checksum
from .wheel import (
    ADDR_CURRENT,
    ADDR_GOAL_SPEED,
    ADDR_ID,
    ADDR_LOCK,
    ADDR_MODE,
    ADDR_MODEL,
    ADDR_MOVING,
    ADDR_PRESENT_LOAD,
    ADDR_PRESENT_POS,
    ADDR_PRESENT_SPEED,
    ADDR_STATUS,
    ADDR_TEMP,
    ADDR_TORQUE,
    ADDR_VOLTAGE,
    CURRENT_MA_PER_UNIT,
    LOAD_SIGN_BIT,
    MODE_WHEEL,
    MODEL_STS3215,
    SPEED_UNIT_STEPS_PER_S,
    STATUS_OVERHEAT,
    STATUS_OVERLOAD,
    STEPS_PER_REV,
    decode_signed,
    encode_signed,
)

EEPROM_END = 40  # 位址 < 40 是 EEPROM（位址 55 lock 自己在 RAM 區）

SIM_MAX_SPEED = 3500.0
SIM_TAU_SPEED = 0.08
SIM_TAU_COAST = 0.3
SIM_AMBIENT_C = 28.0
SIM_TEMP_RISE_PER_A2 = 30.0
SIM_TAU_TEMP = 180.0
SIM_STALL_A = 2.0
SIM_SUBSTEP = 0.02

FAULT_KINDS = ("noreply", "stall", "overheat", "voltblip", "unplug")
VOLTBLIP_V = 6.4


class SimClock:
    """虛擬時鐘：sleep 只把時間往前推，不真的等（測試與非互動的 `--sim` 用）。"""

    def __init__(self, t0: float = 0.0):
        self.t = t0

    def now(self) -> float:
        return self.t

    def sleep(self, dt: float) -> None:
        if dt > 0:
            self.t += dt


class RealClock:
    def now(self) -> float:
        return time.monotonic()

    def sleep(self, dt: float) -> None:
        if dt > 0:
            time.sleep(dt)


class SimServo:
    def __init__(self, sid: int, mode: int = 0, supply_v: float = 7.4, temp_c: float = SIM_AMBIENT_C,
                 pos: int = 0):
        self.mem = bytearray(128)
        self.mem[ADDR_MODEL:ADDR_MODEL + 2] = bytes([MODEL_STS3215 & 0xFF, MODEL_STS3215 >> 8])
        self.mem[ADDR_ID] = sid
        self.mem[ADDR_MODE] = mode
        # 設定快照用的值：挑「看起來像出廠」的數字讓 setup 不會亂警告。**不是查證過的出廠值**。
        self.mem[8] = 1  # 回應等級
        self._put16(11, STEPS_PER_REV - 1)  # 角度上限（下限 0）
        self.mem[14], self.mem[15] = 84 + 6, 40  # 電壓上下限 0.1 V
        self._put16(16, 1000)  # 最大扭力
        self._put16(48, 1000)  # 扭力限制（RAM）
        self.mem[ADDR_LOCK] = 1
        self.eeprom = bytes(self.mem[:EEPROM_END])  # 斷電後會留下的值
        self.supply_v = supply_v
        self.speed = 0.0
        self.pos_f = float(pos % STEPS_PER_REV)
        self.temp_f = temp_c
        self.current_a = 0.0
        self.stalled = False
        self.no_reply = False
        self.stall_time = 0.0
        self._refresh()

    @property
    def sid(self) -> int:
        return self.mem[ADDR_ID]

    def _u16(self, addr: int) -> int:
        return self.mem[addr] | (self.mem[addr + 1] << 8)

    def _put16(self, addr: int, value: int) -> None:
        self.mem[addr] = value & 0xFF
        self.mem[addr + 1] = (value >> 8) & 0xFF

    def goal_steps(self) -> float:
        return decode_signed(self._u16(ADDR_GOAL_SPEED)) * SPEED_UNIT_STEPS_PER_S

    def write(self, addr: int, data: bytes) -> None:
        locked = self.mem[ADDR_LOCK] == 1
        self.mem[addr:addr + len(data)] = data
        if addr < EEPROM_END and not locked:
            e = bytearray(self.eeprom)
            end = min(addr + len(data), EEPROM_END)
            e[addr:end] = data[:end - addr]
            self.eeprom = bytes(e)

    def power_cycle(self) -> None:
        """斷電重開：EEPROM 恢復成上次解鎖時寫入的值，RAM 歸零（扭力關、速度 0、上鎖）。"""
        self.mem[:EEPROM_END] = self.eeprom
        self.mem[ADDR_TORQUE] = 0
        self._put16(ADDR_GOAL_SPEED, 0)
        self.mem[ADDR_LOCK] = 1
        self.speed = 0.0
        self.stall_time = 0.0

    def advance(self, dt: float) -> None:
        while dt > 1e-12:
            h = min(dt, SIM_SUBSTEP)
            self._step(h)
            dt -= h
        self._refresh()

    def _step(self, h: float) -> None:
        wheel = self.mem[ADDR_MODE] == MODE_WHEEL
        torque = self.mem[ADDR_TORQUE] == 1
        goal = max(-SIM_MAX_SPEED, min(SIM_MAX_SPEED, self.goal_steps())) if (wheel and torque) else 0.0
        pushing = wheel and torque and goal != 0.0
        if self.stalled:
            self.speed = 0.0
        elif wheel and torque:
            self.speed += (goal - self.speed) * (1 - math.exp(-h / SIM_TAU_SPEED))
        else:
            self.speed += (0.0 - self.speed) * (1 - math.exp(-h / SIM_TAU_COAST))
        if abs(self.speed) < 0.5:
            self.speed = 0.0
        self.pos_f = (self.pos_f + self.speed * h) % STEPS_PER_REV
        if torque:
            self.current_a = 0.08 + 0.25 * abs(self.speed) / 3400.0
            if self.stalled and pushing:
                self.current_a += SIM_STALL_A
        else:
            self.current_a = 0.0
        self.stall_time = self.stall_time + h if (self.stalled and pushing) else 0.0
        target_t = SIM_AMBIENT_C + SIM_TEMP_RISE_PER_A2 * self.current_a ** 2
        self.temp_f += (target_t - self.temp_f) * (1 - math.exp(-h / SIM_TAU_TEMP))

    def _refresh(self) -> None:
        self._put16(ADDR_PRESENT_POS, int(self.pos_f) % STEPS_PER_REV)
        units = int(round(self.speed / SPEED_UNIT_STEPS_PER_S))
        self._put16(ADDR_PRESENT_SPEED, encode_signed(max(-0x7FFF, min(0x7FFF, units))))
        torque = self.mem[ADDR_TORQUE] == 1
        if self.stalled and torque and self.goal_steps() != 0:
            load = 950
            direction = self.goal_steps() < 0
        elif torque:
            load = int(50 + 200 * abs(self.speed) / 3400.0)
            direction = self.speed < 0
        else:
            load, direction = 0, False
        self._put16(ADDR_PRESENT_LOAD, min(load, 1000) | (LOAD_SIGN_BIT if direction else 0))
        volt = self.supply_v - 0.2 * self.current_a
        self.mem[ADDR_VOLTAGE] = max(0, min(255, int(round(volt * 10))))
        self.mem[ADDR_TEMP] = max(0, min(255, int(round(self.temp_f))))
        status = 0
        if self.temp_f >= 70:
            status |= STATUS_OVERHEAT
        if self.stall_time > 2.0:
            status |= STATUS_OVERLOAD
        self.mem[ADDR_STATUS] = status
        self.mem[ADDR_MOVING] = 1 if abs(self.speed) > 0 else 0
        cur_units = int(round(self.current_a * 1000 / CURRENT_MA_PER_UNIT))
        self._put16(ADDR_CURRENT, encode_signed(min(cur_units, 0x7FFF) * (-1 if self.speed < 0 else 1)))

    def to_json(self) -> dict:
        return {"mem": self.mem.hex(), "eeprom": self.eeprom.hex(), "pos_f": self.pos_f,
                "temp_f": self.temp_f, "supply_v": self.supply_v}

    @classmethod
    def from_json(cls, d: dict) -> "SimServo":
        s = cls(0)
        s.mem = bytearray.fromhex(d["mem"])
        s.eeprom = bytes.fromhex(d["eeprom"])
        s.pos_f = float(d["pos_f"])
        s.temp_f = float(d["temp_f"])
        s.supply_v = float(d.get("supply_v", 7.4))
        # 新的行程：RAM 狀態當作斷電重開
        s.power_cycle()
        s._refresh()
        return s


@dataclass
class Fault:
    kind: str
    sid: int
    at: float  # 時鐘時間；到了才生效
    active: bool = False


class SimLink:
    """模擬的序列埠：收封包、更新模擬舵機、回狀態封包。介面同 pyserial（夠 `sts.Bus` 用的部分）。"""

    def __init__(self, servos: list[SimServo], clock=None, echo: bool = False):
        self.servos = servos
        self.clock = clock or RealClock()
        self.echo = echo
        self.rx = bytearray()
        self.log: list[tuple[int, int, int | None, bytes]] = []  # (sid, instr, addr, data)
        self.faults: list[Fault] = []
        self._last: float | None = None
        self.unplugged = False
        self.observers: list = []  # 每次時間往前走都呼叫 observer(dt)（SimChassis 用）

    def _check_plugged(self, what: str) -> None:
        self.advance()
        if self.unplugged:
            raise OSError(19, f"{what} failed: No such device（模擬拔 USB）")

    # pyserial 介面 -------------------------------------------------------

    @property
    def in_waiting(self) -> int:
        self._check_plugged("ioctl")
        return len(self.rx)

    def reset_input_buffer(self) -> None:
        self.rx.clear()

    def read(self, n: int) -> bytes:
        self._check_plugged("read")
        out = bytes(self.rx[:n])
        del self.rx[:n]
        return out

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass

    # 模擬控制 -----------------------------------------------------------

    def set_clock(self, clock) -> None:
        self.clock = clock
        self._last = None

    def servo(self, sid: int) -> SimServo:
        for s in self.servos:
            if s.sid == sid:
                return s
        raise KeyError(sid)

    def inject(self, kind: str, sid: int, after_s: float = 0.0) -> None:
        if kind not in FAULT_KINDS:
            raise ValueError(f"不認得的故障 {kind!r}（可用：{', '.join(FAULT_KINDS)}）")
        self.faults.append(Fault(kind, sid, self.clock.now() + after_s))
        self.advance()

    def power_cycle(self) -> None:
        for s in self.servos:
            s.power_cycle()
            s._refresh()

    def advance(self) -> None:
        now = self.clock.now()
        if self._last is not None and now > self._last:
            dt = now - self._last
            for s in self.servos:
                s.advance(dt)
            for obs in self.observers:
                obs(dt)
        self._last = now
        for f in self.faults:
            if not f.active and now >= f.at:
                f.active = True
                if f.kind == "unplug":  # 整條匯流排，不看 ID
                    self.unplugged = True
                    continue
                try:
                    s = self.servo(f.sid)
                except KeyError:
                    continue
                if f.kind == "noreply":
                    s.no_reply = True
                elif f.kind == "stall":
                    s.stalled = True
                elif f.kind == "overheat":
                    s.temp_f = max(s.temp_f, 66.0)
                    s._refresh()
                elif f.kind == "voltblip":  # 只改記憶表：時鐘再往前走、下一次 _refresh 就恢復
                    s.mem[ADDR_VOLTAGE] = int(round(VOLTBLIP_V * 10))

    def writes_to(self, addr: int) -> list[tuple[int, int]]:
        """測試用：寫到某位址的 (sid, 值) 依序列出（1 或 2 bytes）。"""
        out = []
        for sid, instr, a, data in self.log:
            if instr in (INST_WRITE, INST_SYNC_WRITE) and a == addr:
                out.append((sid, data[0] if len(data) == 1 else data[0] | (data[1] << 8)))
        return out

    # 封包 ---------------------------------------------------------------

    def write(self, pkt: bytes) -> int:
        self._check_plugged("write")
        pkt = bytes(pkt)
        if self.echo:
            self.rx += pkt
        if len(pkt) < 6 or pkt[:2] != b"\xff\xff" or checksum(pkt[2:-1]) != pkt[-1]:
            return len(pkt)  # 壞封包：真的舵機不會回應
        self.advance()
        sid, length, instr = pkt[2], pkt[3], pkt[4]
        params = pkt[5:5 + length - 2]
        if instr == INST_SYNC_WRITE and sid == BROADCAST:
            addr, n = params[0], params[1]
            body = params[2:]
            for i in range(0, len(body), n + 1):
                tid, data = body[i], body[i + 1:i + 1 + n]
                self.log.append((tid, instr, addr, bytes(data)))
                for s in self.servos:
                    if s.sid == tid and not s.no_reply:
                        s.write(addr, bytes(data))
                        s._refresh()
            return len(pkt)
        targets = [s for s in self.servos if s.sid == sid and not s.no_reply]
        if instr == INST_WRITE:
            self.log.append((sid, instr, params[0], bytes(params[1:])))
        elif instr == INST_READ:
            self.log.append((sid, instr, params[0], bytes(params[1:2])))
        else:
            self.log.append((sid, instr, None, b""))
        for s in targets:
            out = b""
            if instr == INST_READ:
                addr, n = params[0], params[1]
                out = bytes(s.mem[addr:addr + n])
            elif instr == INST_WRITE:
                s.write(params[0], bytes(params[1:]))
                s._refresh()
            elif instr != INST_PING:
                continue
            if sid == BROADCAST:
                continue
            body = bytes([s.sid, len(out) + 2, s.mem[ADDR_STATUS]]) + out
            self.rx += b"\xff\xff" + body + bytes([checksum(body)])
        return len(pkt)

    # 存檔（讓不同行程的 `--sim` 共用同一組模擬舵機）---------------------

    def save(self, path: str) -> None:
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"mock": True, "servos": [s.to_json() for s in self.servos]}, f, indent=1)

    @classmethod
    def load(cls, path: str, clock=None) -> "SimLink":
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return cls([SimServo.from_json(x) for x in d["servos"]], clock=clock)


class SimChassis:
    """模擬車身的真實航向（mock），給航向回饋的測試與 `--sim` 用。

    每次模擬時間往前走，用兩顆舵機的實際速度算履帶線速度（速度 × 安裝正負號 ÷ steps/m），
    右邊再乘 `right_scale`，車身轉速＝(右 − 左) ÷ 履帶中心距 × (1 − `slip`)。
    `slip` 0.37 大約是 2026-12-19 木地板原地轉的情況（鏈輪估 356°、陀螺儀 225°，有效約 63 %；陀螺儀乘過比例係數 0.972 後約 61 %，模擬裡的 0.37 只是 fixture）。
    """

    def __init__(self, link: SimLink, left_id: int, right_id: int, *, left_sign: int, right_sign: int,
                 steps_per_meter: float, track_width_m: float, slip: float = 0.0, right_scale: float = 1.0,
                 gyro_bias: float = 0.0, gyro_noise: float = 0.0, dropout_at: float | None = None, seed: int = 0,
                 gyro_gain: float = 1.0):
        if not 0.0 <= slip < 1.0:
            raise ValueError("打滑比例要在 0～1 之間（不含 1）")
        self.link = link
        self.left, self.right = link.servo(left_id), link.servo(right_id)
        self.left_sign, self.right_sign = left_sign, right_sign
        self.spm = steps_per_meter
        self.width = track_width_m
        self.slip = slip
        self.right_scale = right_scale
        self.gyro_bias = gyro_bias
        self.gyro_gain = gyro_gain  # 陀螺儀報的＝真的 × gain（晶片比例誤差；12-19 這台約 1/0.972 ≈ 1.029）
        self.gyro_noise = gyro_noise
        self.dropout_at = dropout_at
        self.rng = random.Random(seed)
        self.yaw = 0.0  # 真實的累積航向（rad，逆時針為正）
        self.rate = 0.0
        self.tracks_turned = 0.0  # 不打滑時鏈輪會估的轉角
        link.observers.append(self._advance)

    def _advance(self, dt: float) -> None:
        vl = self.left.speed * self.left_sign / self.spm
        vr = self.right.speed * self.right_sign / self.spm
        kin = (vr - vl) / self.width
        self.tracks_turned += kin * dt
        self.rate = (vr * self.right_scale - vl) / self.width * (1.0 - self.slip)
        self.yaw += self.rate * dt

    def _dropped(self) -> bool:
        return self.dropout_at is not None and self.link.clock.now() >= self.dropout_at

    def gyro_rate(self) -> float | None:
        """模擬的 z 軸角速度（rad/s）：真實轉速＋零點偏差＋雜訊；IMU 斷線後回傳 None。"""
        self.link.advance()
        if self._dropped():
            return None
        noise = self.rng.gauss(0.0, self.gyro_noise) if self.gyro_noise > 0 else 0.0
        return self.gyro_gain * self.rate + self.gyro_bias + noise

    def heading_angle(self) -> float | None:
        """模擬的融合方位角（rad，包在 −π～π，沒有漂移）；IMU 斷線後回傳 None。"""
        self.link.advance()
        if self._dropped():
            return None
        return math.atan2(math.sin(self.yaw), math.cos(self.yaw))


# 同一個行程裡多次呼叫 CLI（測試）共用同一組模擬舵機
_SHARED: dict[tuple[int, ...], SimLink] = {}


def shared_link(ids: list[int], clock=None) -> SimLink:
    key = tuple(ids)
    link = _SHARED.get(key)
    if link is None:
        link = SimLink([SimServo(i) for i in ids], clock=clock)
        _SHARED[key] = link
    elif clock is not None:
        link.set_clock(clock)
    return link


def reset_shared() -> None:
    _SHARED.clear()

