"""台架的停車條件。觸發時由 `rig.py` 呼叫 `DifferentialDrive.estop()`：照減速斜坡停到 0，
命令結束時關扭力。觸發後一直鎖住，直到這次指令結束（下次執行是新的監看器）。

所有門檻都是**初始值，待台架修訂**：
- 溫度：≥ 60 °C 警告、≥ 65 °C 停。評估的通過條件是「溫度 < 60 °C」（hardware/tracks/README.md），
  65 °C 和 servo_console 的自動緊急停止門檻相同。
- 電壓：< 6.6 V 停（2S 每顆 3.3 V，同 servo_console 的警告門檻）。
- **溫度、電壓的停車要「每顆最近 3 筆新讀值裡有 2 筆」過門檻**（等於最近 3 筆的中位數過門檻；
  `Limits.confirm_window`／`confirm_needed`）。2026-12-19 實機 T3（架空、7.7 V）看到單筆跳動：
  電壓單筆 6.9、7.3、7.5 V，溫度單筆 +2～+9 °C，下一筆就回原值。單筆不停車，但會警告。
  代價：要多等 1 筆新讀值才停。最壞延遲見 `worst_delay_s()`：台架 CLI 20 Hz 時從狀況出現到判定停車
  ≤ 2 個週期（100 ms），控制台／duckd（每 0.25 s 讀一次，2026-12-19 從 0.5 s 改快）≤ 0.5 s；以前是 ≤ 1 個週期／≤ 0.5 s。
  門檻值本身沒變。
  「新讀值」：CLI 每個週期都讀；控制台／duckd 只有讀到慢速資料的那一拍才算（`check(..., fresh=...)`），
  中間沿用的舊值不重複計數。
- 離群標記（只標記、不影響停車）：新讀值和最近 3 筆中位數差 ≥ 0.3 V 或 ≥ 3 °C 記一筆，
  `outlier_counts` 累計，紀錄檔另外有一欄。原始讀值照舊寫進紀錄，不會被濾過的值蓋掉。
  每次離群另外記一筆事件（`outlier_events`，`OutlierEvent`）：哪顆、哪一項、值、前一筆、下一筆（下一筆新讀值
  進來時補上）、中位數，以及**同一拍其他舵機的同一項讀值**（旁證：兩顆接同一條電源，真的掉壓通常兩邊都看得到）。
  旁證只拿來標註「只有單顆」或「別顆也偏」，**不參與停車判斷**：只靠「別顆正常」就不停，會漏掉一顆接頭真的
  接觸不良的情況，而那正好是要停的。
- 以下維持**一讀到就停**，沒有濾波：
- 狀態位元：過熱、過載、電流任一位元 → 停；電壓、角度感測器、角度位元只警告
  （位元意義取自 servo_console/bus.py，STS3215 官方表沒找到，未驗證）。
- 電流：絕對值超過 1.5 A 持續 1 s → 視為堵轉，停。STS3215 失速電流約 2.5 A（Waveshare 規格頁）；
  評估推算原地轉約 0.47 A。電流單位 6.5 mA 沒有用電表校正。
- 匯流排：連續 3 個週期讀取失敗 → 停（每次讀取本身已經重試 2 次）。

驗證層級：單元測試。
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from .wheel import STATUS_CURRENT, STATUS_OVERHEAT, STATUS_OVERLOAD, Telemetry, decode_status

TEMP_WARN_C = 60
TEMP_STOP_C = 65
VOLT_STOP_V = 6.6
STALL_CURRENT_A = 1.5
STALL_HOLD_S = 1.0
BUS_FAIL_LIMIT = 3
STATUS_STOP_MASK = STATUS_OVERHEAT | STATUS_OVERLOAD | STATUS_CURRENT
CONFIRM_WINDOW = 3  # 看每顆最近幾筆新讀值
CONFIRM_NEEDED = 2  # 其中幾筆過門檻才停（2／3＝中位數；改成 3／3 就是「連續 3 筆」）
OUTLIER_VOLT_V = 0.3
OUTLIER_TEMP_C = 3


@dataclass
class OutlierEvent:
    """一次離群讀值。`next` 等這顆的下一筆新讀值進來才補上（還沒有就是 None）。"""

    t: float
    sid: int
    kind: str  # "電壓" 或 "溫度"
    value: float
    prev: float | None
    median: float
    others: dict[int, float]  # 同一拍其他舵機的同一項讀值（沒有新讀值的不列）
    others_off: list[int]  # 其中同一拍也偏離自己中位數的 ID（空的＝只有這顆）
    next: float | None = None

    def describe(self) -> str:
        unit = " V" if self.kind == "電壓" else " °C"
        f = (lambda x: f"{x:.1f}") if self.kind == "電壓" else (lambda x: f"{x:g}")
        side = "、".join(f"ID {i} {f(v)}{unit}" for i, v in sorted(self.others.items())) or "沒有"
        who = f"別顆也偏（ID {self.others_off}）" if self.others_off else "只有這顆"
        return (f"t={self.t:.2f} s ID {self.sid} {self.kind} {f(self.value)}{unit}（前一筆 "
                f"{'—' if self.prev is None else f(self.prev)}、下一筆 {'—' if self.next is None else f(self.next)}、"
                f"中位數 {f(self.median)}）；同一拍：{side}；{who}")

    def to_json(self) -> dict:
        return {"t": round(self.t, 4), "id": self.sid, "kind": self.kind, "value": self.value, "prev": self.prev,
                "next": self.next, "median": self.median, "others": {str(k): v for k, v in self.others.items()},
                "others_off": self.others_off}


MAX_EVENTS = 500


@dataclass
class Limits:
    temp_warn_c: float = TEMP_WARN_C
    temp_stop_c: float = TEMP_STOP_C
    volt_stop_v: float = VOLT_STOP_V
    stall_current_a: float = STALL_CURRENT_A
    stall_hold_s: float = STALL_HOLD_S
    bus_fail_limit: int = BUS_FAIL_LIMIT
    status_stop_mask: int = STATUS_STOP_MASK
    confirm_window: int = CONFIRM_WINDOW
    confirm_needed: int = CONFIRM_NEEDED
    outlier_volt_v: float = OUTLIER_VOLT_V
    outlier_temp_c: float = OUTLIER_TEMP_C

    def __post_init__(self):
        if not 1 <= self.confirm_needed <= self.confirm_window:
            raise ValueError("confirm_needed 要在 1 到 confirm_window 之間")

    def worst_delay_s(self, read_period_s: float) -> float:
        """溫度、電壓：從狀況出現到判定停車最久要多久（不含之後的減速斜坡）。

        狀況剛好在一次讀取之後出現：下一次讀取最多等 1 個讀取週期，之後還要再 confirm_needed − 1 筆。
        """
        return self.confirm_needed * read_period_s


@dataclass
class Verdict:
    stop: bool
    reasons: list[str] = field(default_factory=list)  # 停車原因（鎖住，會一直帶著）
    warnings: list[str] = field(default_factory=list)  # 這個週期的警告
    outliers: dict[int, list[str]] = field(default_factory=dict)  # 這個週期被標成離群的讀值（ID → ["電壓", ...]）


class SafetyMonitor:
    def __init__(self, limits: Limits | None = None):
        self.limits = limits or Limits()
        self._reasons: dict[str, str] = {}  # 種類 → 第一次觸發時的說明（鎖住，不再覆寫）
        self.fail_streak = 0
        self._over_current_since: dict[int, float] = {}
        w = self.limits.confirm_window
        self._volt_hist: dict[int, deque] = {}
        self._temp_hist: dict[int, deque] = {}
        self._mk = lambda: deque(maxlen=w)
        #: 每顆被標成離群的筆數：{ID: {"電壓": n, "溫度": n}}
        self.outlier_counts: dict[int, dict[str, int]] = {}
        #: 每顆最近 confirm_window 筆的中位數（給紀錄檔；還沒有讀值就沒有）
        self.filtered: dict[int, dict[str, float]] = {}
        #: 每次離群的事件（最多 MAX_EVENTS 筆，超過丟最舊的）
        self.outlier_events: deque[OutlierEvent] = deque(maxlen=MAX_EVENTS)
        self._waiting_next: dict[tuple[int, str], OutlierEvent] = {}
        self._finished: list[OutlierEvent] = []

    def pop_finished_events(self) -> list[OutlierEvent]:
        """補上下一筆讀值的事件（給控制台、duckd 記 log 用；每筆只回傳一次）。"""
        out, self._finished = self._finished, []
        return out

    @property
    def reasons(self) -> list[str]:
        return list(self._reasons.values())

    @property
    def tripped(self) -> bool:
        return bool(self._reasons)

    def trip(self, key: str, reason: str) -> None:
        """外部（例如 rig 的寫入失敗）也可以觸發停車。同一種類只記第一次。"""
        self._reasons.setdefault(key, reason)

    def _push(self, sid: int, volt: float, temp: float) -> list[str]:
        """記一筆新讀值，回傳這筆被標成離群的項目。"""
        lim = self.limits
        vh = self._volt_hist.setdefault(sid, self._mk())
        th = self._temp_hist.setdefault(sid, self._mk())
        for kind, x in (("電壓", volt), ("溫度", temp)):
            ev = self._waiting_next.pop((sid, kind), None)
            if ev is not None:
                ev.next = x
                self._finished.append(ev)
        vh.append(volt)
        th.append(temp)
        vm, tm = _median(vh), _median(th)
        self.filtered[sid] = {"voltage_v": vm, "temp_c": tm}
        flagged = []
        if len(vh) >= 3 and abs(volt - vm) >= lim.outlier_volt_v:
            flagged.append("電壓")
        if len(th) >= 3 and abs(temp - tm) >= lim.outlier_temp_c:
            flagged.append("溫度")
        counts = self.outlier_counts.setdefault(sid, {"電壓": 0, "溫度": 0})
        for k in flagged:
            counts[k] += 1
        return flagged

    def _record(self, sid: int, kind: str, now: float, samples, fresh) -> None:
        lim = self.limits
        hist = (self._volt_hist if kind == "電壓" else self._temp_hist)[sid]
        key, tol = (("voltage_v", lim.outlier_volt_v) if kind == "電壓" else ("temp_c", lim.outlier_temp_c))
        others, off = {}, []
        for oid, ot in samples.items():
            if oid == sid or ot is None or (fresh is not None and oid not in fresh):
                continue
            v = getattr(ot, key)
            others[oid] = v
            med = self.filtered.get(oid, {}).get(key)
            ohist = (self._volt_hist if kind == "電壓" else self._temp_hist).get(oid)
            # 別顆這一拍還沒推進歷史（迴圈順序在後）時，拿它到上一拍為止的中位數比
            if ohist and (med is None or len(ohist) < 3):
                med = None
            if med is not None and abs(v - med) >= tol:
                off.append(oid)
        ev = OutlierEvent(now, sid, kind, hist[-1], hist[-2] if len(hist) >= 2 else None,
                          self.filtered[sid][key], others, sorted(off))
        self.outlier_events.append(ev)
        self._waiting_next[(sid, kind)] = ev

    def _confirmed(self, hist: deque, beyond) -> int:
        return sum(1 for x in hist if beyond(x))

    def check(self, samples: dict[int, Telemetry | None], now: float, fresh=None) -> Verdict:
        """samples：每顆舵機這個週期的回讀；None 表示讀取失敗。

        fresh：這一拍溫度、電壓是新讀到的 ID（None＝samples 裡全部都是新的，台架 CLI 每個週期都讀）。
        沒有新讀值的 ID 照舊看狀態位元、電流、讀取失敗，但溫度、電壓不重複計數。
        """
        lim = self.limits
        warnings: list[str] = []
        outliers: dict[int, list[str]] = {}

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
            if fresh is None or sid in fresh:
                flagged = self._push(sid, t.voltage_v, t.temp_c)
                if flagged:
                    outliers[sid] = flagged
                n, need = lim.confirm_window, lim.confirm_needed
                th, vh = self._temp_hist[sid], self._volt_hist[sid]
                for kind in flagged:
                    self._record(sid, kind, now, samples, fresh)
                hot = self._confirmed(th, lambda x: x >= lim.temp_stop_c)
                low = self._confirmed(vh, lambda x: x < lim.volt_stop_v)
                if hot >= need:
                    self.trip(f"temp:{sid}", f"ID {sid} 溫度最近 {len(th)} 筆有 {hot} 筆 ≥ {lim.temp_stop_c} °C"
                                             f"（{'、'.join(str(int(x)) for x in th)} °C）")
                elif t.temp_c >= lim.temp_stop_c:
                    warnings.append(f"ID {sid} 單筆溫度 {t.temp_c} °C ≥ {lim.temp_stop_c} °C"
                                    f"（最近 {n} 筆要有 {need} 筆才停車，先不停）")
                elif self.filtered[sid]["temp_c"] >= lim.temp_warn_c:
                    warnings.append(f"ID {sid} 溫度 {t.temp_c} °C（最近 {len(th)} 筆中位數 "
                                    f"{self.filtered[sid]['temp_c']:g} °C ≥ {lim.temp_warn_c} °C）")
                if low >= need:
                    self.trip(f"volt:{sid}", f"ID {sid} 電壓最近 {len(vh)} 筆有 {low} 筆 < {lim.volt_stop_v} V"
                                             f"（{'、'.join(f'{x:.1f}' for x in vh)} V）")
                elif t.voltage_v < lim.volt_stop_v:
                    warnings.append(f"ID {sid} 單筆電壓 {t.voltage_v:.1f} V < {lim.volt_stop_v} V"
                                    f"（最近 {n} 筆要有 {need} 筆才停車，先不停）")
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

        return Verdict(stop=self.tripped, reasons=self.reasons, warnings=warnings, outliers=outliers)


def _median(xs) -> float:
    v = sorted(xs)
    n = len(v)
    return float(v[n // 2]) if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2.0
