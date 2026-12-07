"""台架的停車條件。觸發時由 `rig.py` 呼叫 `DifferentialDrive.estop()`：照減速斜坡停到 0，
命令結束時關扭力。觸發後一直鎖住，直到這次指令結束（下次執行是新的監看器）。

所有門檻都是**初始值，待台架修訂**：
- 溫度：≥ 60 °C 警告、≥ 65 °C 停。評估的通過條件是「溫度 < 60 °C」（hardware/tracks/README.md），
  65 °C 和 servo_console 的自動緊急停止門檻相同。
- 電壓：< 6.6 V 停（2S 每顆 3.3 V，同 servo_console 的警告門檻）。目前一讀到就停，沒有濾掉
  起步時的瞬間壓降；台架若常誤觸發再加持續時間。
- 狀態位元：過熱、過載、電流任一位元 → 停；電壓、角度感測器、角度位元只警告
  （位元意義取自 servo_console/bus.py，STS3215 官方表沒找到，未驗證）。
- 電流：絕對值超過 1.5 A 持續 1 s → 視為堵轉，停。STS3215 失速電流約 2.5 A（Waveshare 規格頁）；
  評估推算原地轉約 0.47 A。電流單位 6.5 mA 沒有用電表校正。
- 匯流排：連續 3 個週期讀取失敗 → 停（每次讀取本身已經重試 2 次）。

驗證層級：單元測試。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .wheel import STATUS_CURRENT, STATUS_OVERHEAT, STATUS_OVERLOAD, Telemetry, decode_status

TEMP_WARN_C = 60
TEMP_STOP_C = 65
VOLT_STOP_V = 6.6
STALL_CURRENT_A = 1.5
STALL_HOLD_S = 1.0
BUS_FAIL_LIMIT = 3
STATUS_STOP_MASK = STATUS_OVERHEAT | STATUS_OVERLOAD | STATUS_CURRENT


@dataclass
class Limits:
    temp_warn_c: float = TEMP_WARN_C
    temp_stop_c: float = TEMP_STOP_C
    volt_stop_v: float = VOLT_STOP_V
    stall_current_a: float = STALL_CURRENT_A
    stall_hold_s: float = STALL_HOLD_S
    bus_fail_limit: int = BUS_FAIL_LIMIT
    status_stop_mask: int = STATUS_STOP_MASK


@dataclass
class Verdict:
    stop: bool
    reasons: list[str] = field(default_factory=list)  # 停車原因（鎖住，會一直帶著）
    warnings: list[str] = field(default_factory=list)  # 這個週期的警告


class SafetyMonitor:
    def __init__(self, limits: Limits | None = None):
        self.limits = limits or Limits()
        self._reasons: dict[str, str] = {}  # 種類 → 第一次觸發時的說明（鎖住，不再覆寫）
        self.fail_streak = 0
        self._over_current_since: dict[int, float] = {}

    @property
    def reasons(self) -> list[str]:
        return list(self._reasons.values())

    @property
    def tripped(self) -> bool:
        return bool(self._reasons)

    def trip(self, key: str, reason: str) -> None:
        """外部（例如 rig 的寫入失敗）也可以觸發停車。同一種類只記第一次。"""
        self._reasons.setdefault(key, reason)

    def check(self, samples: dict[int, Telemetry | None], now: float) -> Verdict:
        """samples：每顆舵機這個週期的回讀；None 表示讀取失敗。"""
        lim = self.limits
        warnings: list[str] = []

        if any(t is None for t in samples.values()) or not samples:
            self.fail_streak += 1
            failed = [sid for sid, t in samples.items() if t is None]
            warnings.append(f"讀取失敗：ID {failed}（連續 {self.fail_streak} 次）")
            if self.fail_streak >= lim.bus_fail_limit:
                self.trip("bus", f"匯流排連續 {self.fail_streak} 次讀取失敗（ID {failed}）")
        else:
            self.fail_streak = 0

        for sid, t in samples.items():
            if t is None:
                self._over_current_since.pop(sid, None)
                continue
            if t.temp_c >= lim.temp_stop_c:
                self.trip(f"temp:{sid}", f"ID {sid} 溫度 {t.temp_c} °C ≥ {lim.temp_stop_c} °C")
            elif t.temp_c >= lim.temp_warn_c:
                warnings.append(f"ID {sid} 溫度 {t.temp_c} °C ≥ {lim.temp_warn_c} °C")
            if t.voltage_v < lim.volt_stop_v:
                self.trip(f"volt:{sid}", f"ID {sid} 電壓 {t.voltage_v:.1f} V < {lim.volt_stop_v} V")
            if t.status & lim.status_stop_mask:
                bits = decode_status(t.status & lim.status_stop_mask)
                self.trip(f"status:{sid}", f"ID {sid} 舵機回報異常：{'、'.join(bits)}（0x{t.status:02x}）")
            elif t.status:
                warnings.append(f"ID {sid} 狀態位元：{'、'.join(decode_status(t.status))}（0x{t.status:02x}）")
            amps = abs(t.current_ma) / 1000.0
            if amps > lim.stall_current_a:
                since = self._over_current_since.setdefault(sid, now)
                held = now - since
                if held >= lim.stall_hold_s:
                    self.trip(f"stall:{sid}", f"ID {sid} 電流 {amps:.2f} A > {lim.stall_current_a} A 持續 {held:.1f} s（視為堵轉）")
                else:
                    warnings.append(f"ID {sid} 電流 {amps:.2f} A > {lim.stall_current_a} A（{held:.1f} s）")
            else:
                self._over_current_since.pop(sid, None)

        return Verdict(stop=self.tripped, reasons=self.reasons, warnings=warnings)
