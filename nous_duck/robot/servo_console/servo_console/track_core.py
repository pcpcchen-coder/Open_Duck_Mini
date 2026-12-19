"""拆腿版履帶驅動（預設 ID 40 左、41 右，輪模式）的**共用核心**：duckd（`duckd/tracks.py`）和控制台（`tracks.py`）都用這一份。

兩邊只差在「誰持有匯流排、怎麼下指令」：
- duckd 平常持有匯流排，本機 `duckd-ctl drive-*` 下一筆最多 3 s 的速度；
- 控制台只在借到匯流排期間（調校模式）開車，頁面按住才走。
同一時間只有一個地方能讓車動（ADR-0026 §2.6，2026-12-11 使用者決定）。

匯流排讀寫、開關扭力、安全判斷、斜坡、寫速度都在這裡，兩邊不各寫一份：
- 匯流排：servo_console 的 `FeetechBus`（pypot）的 `ping`、`read_mode`、`read_drive_fast`、`write_speeds`、`read_status`、
  `set_torque`，模擬時是 `MockBus` 的假輪模式。呼叫端負責拿鎖。
- `duck_tracks.drive.DifferentialDrive`：差速、速度上限、加速 0.5／減速 1.0 m/s² 斜坡、緊急停止也走斜坡、指令期限。
- `duck_tracks.safety.SafetyMonitor`：溫度、電壓、狀態位元、堵轉電流、連續讀取失敗就停車並鎖住。
  溫度、電壓要每顆最近 3 筆**新**讀值裡有 2 筆過門檻才停（每 `SLOW_EVERY_S` 0.25 s 讀一次，所以最久 0.5 s；
  中間沿用的舊值不重複計數，見 `check(..., fresh=...)`）。狀態位元、讀取失敗、堵轉照舊。
  離群事件（哪顆、值、前後值、同一拍另一顆的讀值）補上下一筆之後放進 `CycleResult.outlier_events`，
  呼叫端寫進 log。
- 門檻一律用 duck_tracks 的預設值（`DriveConfig()`、`safety.Limits()`）；台架修訂 duck_tracks 後兩邊一起變。
  唯一允許的覆寫是把速度上限**往下**夾（控制台讓使用者選檔位）。
- 左右 ID 與安裝正負號來自這台車的校正檔（`duck_tracks.calibration`，`~/duck/tracks_calibration.json`），
  台架 CLI 讀同一份。**沒有校正檔或讀不懂：方向未校正，不出力**（`probe` 回報原因、`torque_on` 拒絕）。

規則：
- 不改模式、不寫 EEPROM：不是輪模式就不出力（用 `python -m duck_tracks setup`）。
- 出力前查電壓、溫度；先寫速度 0 再開扭力，讀回確認。
- 關扭力：寫速度 0 → 關扭力 → 讀回；讀不到或還開著就照實回報（請直接切舵機電源），不假裝成功。
- 拆腿版：匯流排上還找得到腿部 ID（12～14、22～24）就拒絕出力：設定是 legless 但腿裝回去了（ADR-0026 §2.5）。

速度單位（steps/s，比值 1.00–1.01）與這台車的左右正負號是 2026-12-19 實機 T3 用**台架 CLI** 量的；
這個核心（pypot 的輪模式方法）2026-12-19 經控制台「履帶」分頁在實機架空跑過（duckd 這邊還沒）；沒有落地。
驗證層級：單元測試＋模擬匯流排＋實機架空（控制台）。
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

from .body_profile import LEGLESS_REMOVED_IDS, legs_present, legs_present_message  # noqa: F401


def ensure_duck_tracks() -> None:
    """把 duck_tracks 加進 sys.path：repo 是 robot/tracks/；Pi 部署時和 servo_console 並排（~/duck/console、~/duck/duckd）。"""
    here = Path(__file__).resolve().parent
    for cand in (here.parent, here.parents[1] / "tracks"):
        if (cand / "duck_tracks").is_dir():
            if str(cand) not in sys.path:
                sys.path.append(str(cand))
            return


ensure_duck_tracks()
from duck_tracks import wheel as W  # noqa: E402
from duck_tracks.calibration import CalibrationStatus  # noqa: E402
from duck_tracks.calibration import load_calibration as load_tracks_calibration  # noqa: E402,F401
from duck_tracks.drive import DifferentialDrive, DriveConfig  # noqa: E402
from duck_tracks.safety import Limits, SafetyMonitor  # noqa: E402

FAST_EVERY_S = 0.05  # 20 Hz：位置、速度、電流
# 溫度、電壓、狀態位元、扭力、負載（頭部也在用同一條匯流排）。2026-12-19 從 0.5 s 改成 0.25 s：
# 溫度、電壓改成 3 筆有 2 筆才停之後，最壞延遲 = 2 × 這個週期，要 ≤ 0.5 s。
# 代價：慢速讀從每秒 2 次變 4 次（每次 6 個暫存器 × 2 顆）；快速讀每秒 20 次 × 3 個暫存器不變。
# 匯流排多出來的時間沒有在實機量過。
SLOW_EVERY_S = 0.25
#: bus.decode_status 的文字 → SafetyMonitor 要的原始位元
STATUS_BIT_OF = {"電壓": 1, "角度感測器": 2, "溫度": 4, "電流": 8, "過載": 32}


class TrackCoreError(Exception):
    """不能出力或匯流排操作失敗。訊息直接給人看。"""


#: 寫速度、關扭力都失敗時給人看的話。最常見的原因是 USB 被拔掉或轉接板斷電（2026-12-19 實機 T4b：
#: 拔 USB 後輪子照最後的速度繼續轉，切舵機電源才停）。
BUS_LOST_ADVICE = ("匯流排可能已斷（USB 拔掉或轉接板斷電），程式無法讓舵機停下："
                   "舵機會照最後收到的速度繼續轉，請立刻切斷舵機電源")


@dataclass
class CycleResult:
    out: object  # duck_tracks.drive.DriveOutput
    read_ok: bool
    tripped: list[str]  # 這一圈新觸發的安全停車原因（空的＝沒有）
    write_error: str = ""
    torque_off_error: str = ""  # 寫速度失敗後關扭力也沒確認（空的＝關扭力讀回確認了，或沒寫失敗）
    outlier_events: list = field(default_factory=list)  # 這一圈補齊下一筆的離群事件（safety.OutlierEvent）


WHEEL_SIDES_ZH = {"left": "左履帶", "right": "右履帶"}


class TrackCore:
    """一組履帶的狀態：斜坡、安全監看、最新讀值。不拿鎖、不持有匯流排：每個方法都由呼叫端傳入 `bus`。"""

    def __init__(self, calibration: CalibrationStatus, *, max_mps: float | None = None,
                 limits: Limits | None = None, removed_ids=LEGLESS_REMOVED_IDS):
        self.calibration = calibration
        self.left_id, self.right_id = calibration.left_id, calibration.right_id
        self.ids = [self.left_id, self.right_id]
        self.limits = limits or Limits()
        self.removed_ids = frozenset(removed_ids)
        self.max_mps = max_mps
        self.modes: dict[int, int | None] = {i: None for i in self.ids}
        self.torque: dict[int, bool | None] = {i: None for i in self.ids}
        self.telemetry: dict[int, W.Telemetry | None] = {i: None for i in self.ids}
        self.warnings: list[str] = []
        self.last_out = None
        self.reset()

    # ------------------------------------------------------------ 設定
    def config(self) -> DriveConfig:
        ls, rs = self.calibration.signs  # 未校正時是預設值，但未校正不會出力
        cfg = DriveConfig(left_sign=ls, right_sign=rs)
        if self.max_mps is not None:  # 只會往下夾，不會放寬 duck_tracks 的上限
            cfg.max_steps = min(cfg.max_steps, self.max_mps * cfg.steps_per_meter)
        return cfg

    def set_max_mps(self, mps: float | None) -> None:
        self.max_mps = mps
        self.drive.cfg.max_steps = self.config().max_steps

    def reset(self) -> None:
        """新的一段：斜坡從 0 開始、安全監看清空（鎖住的原因也清掉）。"""
        self.drive = DifferentialDrive(self.config())
        self.monitor = SafetyMonitor(self.limits)
        self._slow: dict[int, dict] = {}
        self._next_fast = 0.0
        self._next_slow = 0.0

    def wheel_rows(self) -> list[dict]:
        """兩顆驅動舵機最新讀值（給狀態畫面）：控制台與 duckd 的 drive-status 用同一份欄位。"""
        cfg = self.drive.cfg
        spm = cfg.steps_per_meter
        rows = []
        for side, sid, sign in (("left", self.left_id, cfg.left_sign), ("right", self.right_id, cfg.right_sign)):
            t = self.telemetry.get(sid)
            rows.append({
                "id": sid,
                "side": side,
                "zh": WHEEL_SIDES_ZH[side],
                "mode": self.modes.get(sid),
                "torque": self.torque.get(sid),
                "ok": t is not None,
                "speed_steps": None if t is None else round(t.speed_steps, 1),
                # 往前為正（套用校正檔的安裝正負號；未校正時是預設值，見 calibration）
                "speed_mps": None if t is None else round(sign * t.speed_steps / spm, 4),
                "rpm": None if t is None else round(W.steps_to_rpm(t.speed_steps), 1),
                "load_pct": None if t is None else round(t.load_pct, 1),
                "current_ma": None if t is None else round(t.current_ma, 1),
                "temperature": None if t is None else t.temp_c,
                "voltage": None if t is None else t.voltage_v,
                "status": [] if t is None else t.status_text,
            })
        return rows

    def reset_monitor(self) -> None:
        """解除緊急停止時：清掉安全監看鎖住的原因（斜坡維持現狀）。"""
        self.monitor = SafetyMonitor(self.limits)

    # ------------------------------------------------------------ 匯流排
    def probe(self, bus) -> str | None:
        """只讀：腿部 ID、兩顆有沒有回應、模式、扭力。回傳不能用的原因，可以用就回 None。"""
        legs = legs_present(bus, self.removed_ids) if self.removed_ids else []
        if legs:
            return legs_present_message(legs)
        found = bus.ping(self.ids)
        missing = [i for i in self.ids if i not in found]
        if missing:
            return f"驅動舵機 ID {missing} 沒有回應（改好 ID 了嗎？舵機電源有開嗎？）"
        self.modes.update(zip(self.ids, bus.read_mode(self.ids)))
        self.torque.update(zip(self.ids, bus.read_status(self.ids)["torque"]))
        bad = [f"ID {i}（模式 {self.modes[i]}）" for i in self.ids if self.modes[i] != W.MODE_WHEEL]
        if bad:
            return f"{'、'.join(bad)} 不是輪模式：不自己改模式，請用 python -m duck_tracks setup 設定"
        return self.calibration.reason  # 方向未校正：讀得到但不出力

    def torque_on(self, bus) -> None:
        """出力：查電壓溫度 → 寫速度 0 → 開扭力 → 讀回。失敗就關扭力並丟 TrackCoreError。"""
        if self.calibration.reason:
            raise TrackCoreError(self.calibration.reason)
        try:
            st = bus.read_status(self.ids)
            low = [f"ID {i} 這一次讀到 {v:.1f} V" for i, v in zip(self.ids, st["voltage"]) if v < self.limits.volt_stop_v]
            hot = [f"ID {i} {t} °C" for i, t in zip(self.ids, st["temperature"]) if t >= self.limits.temp_stop_c]
            # 出力前只讀一次、一筆低就拒絕（往安全方向，不濾波）。舵機偶爾會單筆讀低（2026-12-19 實機），
            # 訊息要讓人知道再按一次通常就好，不要誤以為電池沒電。
            msgs = []
            if low:
                msgs.append(f"{'、'.join(low)}（< {self.limits.volt_stop_v} V），不出力。舵機偶爾會單筆讀低，"
                            "再按一次通常就好；連續幾次都低，才是真的電壓不夠，請量電池")
            if hot:
                msgs.append(f"溫度超出門檻（≥ {self.limits.temp_stop_c} °C），不出力：{'、'.join(hot)}")
            if msgs:
                raise TrackCoreError("；".join(msgs))
            bus.write_speeds({i: 0 for i in self.ids})
            bus.set_torque(self.ids, True)
            back = bus.read_status(self.ids)["torque"]
        except TrackCoreError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.torque_off(bus)
            raise TrackCoreError(f"出力失敗：{exc}") from exc
        self.torque.update(zip(self.ids, back))
        if not all(back):
            self.torque_off(bus)
            raise TrackCoreError(f"開扭力後讀回 {dict(zip(self.ids, back))}，沒有全部打開")
        self.reset()

    def torque_off(self, bus) -> tuple[bool, str]:
        """寫速度 0 → 關扭力 → 讀回。回傳（讀回確認關了, 錯誤訊息）。"""
        if bus is None:
            return False, "匯流排不在手上"
        try:
            bus.write_speeds({i: 0 for i in self.ids})
            bus.set_torque(self.ids, False)
            back = bus.read_status(self.ids)["torque"]
        except Exception as exc:  # noqa: BLE001
            self.torque = {i: None for i in self.ids}
            return False, f"關扭力失敗（{exc}）：{BUS_LOST_ADVICE}"
        self.torque.update(zip(self.ids, back))
        if any(back):
            return False, f"讀回還有扭力：{dict(zip(self.ids, back))}，請直接關舵機電源"
        return True, ""

    # ------------------------------------------------------------ 每圈
    def due(self, now: float) -> bool:
        return now >= self._next_fast

    def cycle(self, bus, now: float, *, write: bool = True) -> CycleResult:
        """讀值 → 安全判斷（觸發就照斜坡停並鎖住）→ 斜坡 → 寫速度。呼叫端拿著鎖。

        `write=False`：只讀、只更新斜坡，不寫速度（扭力關著時）。寫速度失敗：關扭力（滑行），回報 write_error。"""
        self._next_fast = now + FAST_EVERY_S
        fast = None
        slow_fresh: set[int] = set()  # 這一拍新讀到溫度、電壓的 ID（安全監看的「連續幾筆」只算新讀值）
        try:
            fast = bus.read_drive_fast(self.ids)
            if now >= self._next_slow:
                self._next_slow = now + SLOW_EVERY_S
                st = bus.read_status(self.ids)
                for k, sid in enumerate(self.ids):
                    self._slow[sid] = {key: st[key][k] for key in ("temperature", "voltage", "status", "torque", "load")}
                    self.torque[sid] = bool(st["torque"][k])
                slow_fresh = set(self.ids)
        except Exception as exc:  # noqa: BLE001
            fast = None
            self.warnings = [f"讀取失敗：{exc}"]
        samples: dict[int, W.Telemetry | None] = {}
        for k, sid in enumerate(self.ids):
            slow = self._slow.get(sid)
            if fast is None or slow is None:
                samples[sid] = None
                continue
            bits = sum(STATUS_BIT_OF.get(t, 0) for t in (slow["status"] or []))
            samples[sid] = W.Telemetry(sid=sid, position_raw=W.decode_position(int(fast["position_raw"][k])),
                                       speed_steps=float(fast["speed_steps"][k]), load_pct=float(slow["load"] or 0.0),
                                       voltage_v=float(slow["voltage"]), temp_c=int(slow["temperature"]), status=bits,
                                       moving=0, current_ma=float(fast["current_ma"][k]))
        self.telemetry = samples
        verdict = self.monitor.check(samples, now, fresh=slow_fresh)
        if fast is not None:
            self.warnings = verdict.warnings
        tripped: list[str] = []
        if verdict.stop and self.drive.estop_reason is None:
            tripped = list(verdict.reasons)
            self.drive.estop("；".join(tripped))
        out = self.drive.update(now)
        self.last_out = out
        res = CycleResult(out=out, read_ok=fast is not None, tripped=tripped,
                          outlier_events=self.monitor.pop_finished_events())
        if write:
            cap = self.drive.cfg.max_steps
            regs = {self.left_id: W.steps_to_reg(W.clamp_steps(out.left_steps, cap)),
                    self.right_id: W.steps_to_reg(W.clamp_steps(out.right_steps, cap))}
            try:
                bus.write_speeds(regs)
            except Exception as exc:  # noqa: BLE001 - 寫不進去：直接關扭力（滑行）
                res.write_error = f"寫速度失敗：{exc}"
                if self.drive.estop_reason is None:
                    self.drive.estop(res.write_error)
                ok, err = self.torque_off(bus)
                if not ok:
                    res.torque_off_error = err
        return res

    def fast_positions(self) -> dict[int, int] | None:
        """最新一圈的位置（給里程用）；讀不到回 None。"""
        if any(self.telemetry.get(i) is None for i in self.ids):
            return None
        return {i: self.telemetry[i].position_raw for i in self.ids}
