"""舵機匯流排：真的（pypot FeetechSTS3215IO）與模擬（MockBus）。

角度單位：舵機角度（degree），2048 = 0°，跟 pypot 的換算一致；換成關節角度由 controller 處理。
pypot 讀取失敗時有時回傳空 tuple、有時丟 DxlCommunicationError／DxlTimeoutError（封包損壞，
2026-11-25 實機觀察到）；這裡一律轉成 BusError，並清掉序列埠緩衝區，讓上層的安全規則能接手。

電流：STS3215 位址 69「目前電流」，每單位 6.5 mA（Waveshare ST 舵機記憶表）；**沒有用電表校正**。
狀態：位址 65，位元 1 電壓、2 角度感測器、4 溫度、8 電流、32 過載（pypot 與 Waveshare 表；
STS3215 官方表沒有找到，未驗證）。
"""
from __future__ import annotations

import random
import threading


class BusError(RuntimeError):
    pass


CURRENT_MA_PER_UNIT = 6.5
STATUS_BITS = {1: "電壓", 2: "角度感測器", 4: "溫度", 8: "電流", 32: "過載"}


def decode_current_ma(raw: int) -> float:
    """位元 15 是方向；只取大小。"""
    return (raw & 0x7FFF) * CURRENT_MA_PER_UNIT


def decode_status(raw: int) -> list[str]:
    return [text for bit, text in STATUS_BITS.items() if raw & bit]


def decode_load(raw: int) -> float:
    """STS3215 present load：bit 10 是方向，0–1000 是千分比。回傳百分比（帶正負號）。"""
    value = (raw & 0x3FF) / 10.0
    return -value if raw & 0x400 else value


class FeetechBus:
    """真的匯流排。只在 Pi 上用（需要 runtime-venv 的 pypot）。"""

    mock = False

    def __init__(self, port: str = "/dev/ttyACM0"):
        self.port = port
        self.io = None
        self._lock = threading.Lock()

    @staticmethod
    def preload() -> None:
        """先載入 pypot（第一次要一陣子），`open()` 才會快。"""
        import pypot.feetech  # noqa: F401

    def open(self) -> None:
        from pypot.feetech import FeetechSTS3215IO  # 只在 Pi 上有

        self.io = FeetechSTS3215IO(self.port, baudrate=1000000, timeout=0.02, use_sync_read=True)

    def close(self) -> None:
        if self.io is not None:
            try:
                self.io.close()
            finally:
                self.io = None

    def _call(self, fn, *args):
        """呼叫 pypot；任何例外都轉成 BusError，並清掉序列埠緩衝區（避免下一次讀到殘留的封包）。"""
        if self.io is None:
            raise BusError("匯流排沒有開")
        with self._lock:
            try:
                return fn(*args)
            except Exception as exc:  # noqa: BLE001 pypot 的通訊錯誤種類很多
                try:
                    self.io.flush()
                except Exception:  # noqa: BLE001
                    pass
                raise BusError(f"{type(exc).__name__}: {str(exc)[:120]}") from exc

    def _get(self, fn, ids: list[int], what: str) -> list:
        values = list(self._call(fn, ids))
        if len(values) != len(ids):
            raise BusError(f"讀{what}失敗（回應 {len(values)}／{len(ids)}）")
        return values

    def ping(self, ids: list[int]) -> list[int]:
        return [i for i in ids if self._call(self.io.ping, i)]

    def read_positions(self, ids: list[int]) -> list[float]:
        return [float(v) for v in self._get(self.io.get_present_position, ids, "位置")]

    def read_status(self, ids: list[int]) -> dict[str, list]:
        return {
            "temperature": [int(v) for v in self._get(self.io.get_present_temperature, ids, "溫度")],
            "voltage": [v / 10.0 for v in self._get(self.io.get_present_voltage, ids, "電壓")],
            "load": [decode_load(int(v)) for v in self._get(self.io.get_present_load, ids, "負載")],
            "torque": [bool(v) for v in self._get(self.io.is_torque_enabled, ids, "扭力狀態")],
            "current_ma": [decode_current_ma(int(v)) for v in self._get(self.io.get_present_current, ids, "電流")],
            "status": [decode_status(int(v)) for v in self._get(self.io.get_status, ids, "狀態")],
        }

    def read_voltage(self, ids: list[int]) -> list[float]:
        return [v / 10.0 for v in self._get(self.io.get_present_voltage, ids, "電壓")]

    def read_kp(self, ids: list[int]) -> list[int]:
        return [int(v) for v in self._get(self.io.get_P_coefficient, ids, "kp")]

    def write_goals(self, goals: dict[int, float]) -> None:
        if goals:
            self._call(self.io.set_goal_position, goals)

    def set_torque(self, ids: list[int], on: bool) -> None:
        self._call(self.io.enable_torque if on else self.io.disable_torque, ids)

    def set_kp(self, values: dict[int, int]) -> None:
        self._call(self.io.set_P_coefficient, values)

    # ---- 輪模式（拆腿版的履帶驅動 ID 40、41；duckd/tracks.py 用）----------------------------
    # pypot（f6d305e）sts3215_io 的控制表有 "mode"（33）、"goal speed"（46，原始值）、"present position raw"（56）、
    # "present speed"（58，pypot 換成 °/s：bit 15 當方向、×360/4095）。**這幾個方法沒有在實機上跑過。**
    def read_mode(self, ids: list[int]) -> list[int]:
        return [int(v) for v in self._get(self.io.get_mode, ids, "模式")]

    def read_drive_fast(self, ids: list[int]) -> dict[str, list]:
        """每個控制週期讀的：原始位置（0–4095，輪模式下繞回）、目前速度（steps/s，帶正負號）、電流（mA，只取大小）。"""
        return {
            "position_raw": [int(v) for v in self._get(self.io.get_present_position_raw, ids, "原始位置")],
            "speed_steps": [float(v) * 4095.0 / 360.0 for v in self._get(self.io.get_present_speed, ids, "速度")],
            "current_ma": [decode_current_ma(int(v)) for v in self._get(self.io.get_present_current, ids, "電流")],
        }

    def write_speeds(self, regs: dict[int, int]) -> None:
        """寫目標速度暫存器（位址 46）的原始值（sign-magnitude，bit 15 是方向；編碼見 duck_tracks.wheel.steps_to_reg）。"""
        if regs:
            self._call(self.io.set_goal_speed, {int(k): int(v) for k, v in regs.items()})


class MockBus:
    """模擬匯流排（mock）：沒有硬體時測試介面與安全規則用。**不代表真實舵機的行為。**"""

    mock = True

    def __init__(self, ids: list[int], start_deg: dict[int, float] | None = None, seed: int = 1):
        self.ids = list(ids)
        self.pos = {i: (start_deg or {}).get(i, 0.0) for i in ids}
        self.goal = dict(self.pos)
        self.torque = {i: False for i in ids}
        self.kp = {i: 32 for i in ids}
        self.temp = {i: 30.0 for i in ids}
        self.voltage = 8.1
        self.fail_reads = 0  # 測試用：接下來幾次讀取失敗
        self.missing: set[int] = set()  # 測試用：不回應的 ID
        self.is_open = False
        self.writes: list[dict[int, float]] = []
        self._rng = random.Random(seed)

    def preload(self) -> None:
        pass

    def open(self) -> None:
        self.is_open = True

    def close(self) -> None:
        self.is_open = False

    def _check(self, ids: list[int]) -> None:
        if not self.is_open:
            raise BusError("匯流排沒有開")
        if self.fail_reads > 0:
            self.fail_reads -= 1
            raise BusError("模擬讀取失敗")
        if any(i in self.missing for i in ids):
            raise BusError("模擬舵機沒回應")

    def _settle(self) -> None:
        for i in self.ids:
            if self.torque[i]:
                # 每次讀取往目標走 40%（大約模擬舵機追目標）
                self.pos[i] += (self.goal[i] - self.pos[i]) * 0.4

    def ping(self, ids: list[int]) -> list[int]:
        # 只有匯流排上有的 ID 會回應（拆腿版要靠這個分辨腿部 ID 在不在）
        return [i for i in ids if i in self.pos and i not in self.missing]

    def read_positions(self, ids: list[int]) -> list[float]:
        self._check(ids)
        self._settle()
        return [self.pos[i] + self._rng.uniform(-0.05, 0.05) for i in ids]

    def read_status(self, ids: list[int]) -> dict[str, list]:
        self._check(ids)
        return {
            "temperature": [int(round(self.temp[i])) for i in ids],
            "voltage": [self.voltage for _ in ids],
            "load": [(self.goal[i] - self.pos[i]) * 2.0 if self.torque[i] else 0.0 for i in ids],
            "torque": [self.torque[i] for i in ids],
            "current_ma": [round(abs(self.goal[i] - self.pos[i]) * 40 + (13.0 if self.torque[i] else 0.0), 1) for i in ids],
            "status": [[] for _ in ids],
        }

    def read_voltage(self, ids: list[int]) -> list[float]:
        self._check(ids)
        return [self.voltage for _ in ids]

    def read_kp(self, ids: list[int]) -> list[int]:
        self._check(ids)
        return [self.kp[i] for i in ids]

    def write_goals(self, goals: dict[int, float]) -> None:
        if not self.is_open:
            raise BusError("匯流排沒有開")
        self.writes.append(dict(goals))
        self.goal.update(goals)

    def set_torque(self, ids: list[int], on: bool) -> None:
        if not self.is_open:
            raise BusError("匯流排沒有開")
        for i in ids:
            self.torque[i] = on

    def set_kp(self, values: dict[int, int]) -> None:
        self.kp.update(values)

    # ---- 輪模式（mock）：每次 read_drive_fast 往前積分 drive_dt 秒。**不代表真實舵機。** ----
    drive_dt = 0.05

    def _wheel_init(self) -> None:
        if not hasattr(self, "mode"):
            self.mode = {i: 0 for i in self.ids}
            self.speed_reg = {i: 0 for i in self.ids}
            self.wheel_pos = {i: 0.0 for i in self.ids}
            self.stalled: set[int] = set()  # 測試用：堵轉（不動、電流 2 A）
            self.speed_writes: list[dict[int, int]] = []

    def read_mode(self, ids: list[int]) -> list[int]:
        self._check(ids)
        self._wheel_init()
        return [self.mode[i] for i in ids]

    def read_drive_fast(self, ids: list[int]) -> dict[str, list]:
        self._check(ids)
        self._wheel_init()
        out = {"position_raw": [], "speed_steps": [], "current_ma": []}
        for i in ids:
            raw = self.speed_reg[i]
            steps = -(raw & 0x7FFF) if raw & 0x8000 else raw
            moving = self.torque[i] and self.mode[i] == 1 and i not in self.stalled
            v = float(steps) if moving else 0.0
            self.wheel_pos[i] += v * self.drive_dt
            out["position_raw"].append(int(round(self.wheel_pos[i])) % 4096)
            out["speed_steps"].append(v)
            out["current_ma"].append(2000.0 if i in self.stalled and steps else 50.0 + abs(v) * 0.1)
        return out

    def write_speeds(self, regs: dict[int, int]) -> None:
        if not self.is_open:
            raise BusError("匯流排沒有開")
        self._wheel_init()
        self.speed_writes.append(dict(regs))
        self.speed_reg.update({int(k): int(v) for k, v in regs.items()})
