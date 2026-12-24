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

航向回饋（ADR-0027，2026-12-19 J1）：`set_heading(source)` 接上 IMU 航向來源（`duck_tracks.heading.BackgroundGyro`
之類，來源自己在背景讀 I2C，這裡每圈只拿最新的積分值）之後：
- 每圈讀航向：超過 0.3 s 讀不到（看門狗）、或鏈輪說在轉而陀螺儀不動或反向 1 s（合理性檢查）→ 照斜坡停車並鎖住。
- `command_body(vx, yaw)`：yaw 是**車身真的轉速**，轉速內迴路（`YawRateTracker`）用每圈平均轉速追，轉速優先、vx 讓路。
- `turn_to(deg, turn_id)`：轉到角度（相對開始時的航向、左轉正、|deg| ≤ 720）＋心跳 0.5 s；結果 reached／cancelled／
  heartbeat_lost／imu_lost／safety／timeout。
- 靜止滿 1 s 順便估零點偏差（`BiasTracker`，寫回來源）；開機後沒估過才擋第一次出發。扭力關著時呼叫端要每圈 `idle(now)`。
- `required=True`（單一路徑，使用者「我要鴨子移動都要參考055」）：沒有來源、讀不到、零偏沒估過、IMU 校正檔壞了 →
  `torque_on` 丟 `TrackCoreError`（`code` 是 imu_unavailable／imu_bias_not_ready／imu_calibration_invalid）。
- `status_extras(now)`：drive-status 要加的 heading、applied、turn、yaw_max_body、rate_saturated、vx_yielded。
- 沒接來源而且 `required=False`：和以前一樣（呼叫端直接 `drive.command`），A 線接上 duckd 之前的路徑不變。
航向回饋的驗證層級：單元測試＋模擬匯流排＋假陀螺儀（mock）；duckd 還沒接上，沒上過實機。

速度單位（steps/s，比值 1.00–1.01）與這台車的左右正負號是 2026-12-19 實機 T3 用**台架 CLI** 量的；
這個核心（pypot 的輪模式方法）2026-12-19 經控制台「履帶」分頁在實機架空跑過（duckd 這邊還沒）；沒有落地。
驗證層級：單元測試＋模擬匯流排＋實機架空（控制台）。
"""
from __future__ import annotations

import math
import sys
import time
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
from duck_tracks.drive import DifferentialDrive, DriveConfig, body_speeds  # noqa: E402
from duck_tracks.heading import (  # noqa: E402
    DEG,
    IMU_TIMEOUT_S,
    TURN_HEARTBEAT_S,
    TURN_MAX_RATE,
    BiasTracker,
    HeadingReading,
    HeadingWatchdog,
    PlausibilityCheck,
    RateOutput,
    TurnSession,
    YawRateTracker,
    achievable_yaw_rate,
    yaw_priority_vx,
)
from duck_tracks.imu_calibration import ImuCalibrationStatus  # noqa: E402
from duck_tracks.safety import Limits, SafetyMonitor  # noqa: E402

FAST_EVERY_S = 0.05  # 20 Hz：位置、速度、電流
# 溫度、電壓、狀態位元、扭力、負載（頭部也在用同一條匯流排）。2026-12-19 從 0.5 s 改成 0.25 s：
# 溫度、電壓改成 3 筆有 2 筆才停之後，最壞延遲 = 2 × 這個週期，要 ≤ 0.5 s。
# 代價：慢速讀從每秒 2 次變 4 次（每次 6 個暫存器 × 2 顆）；快速讀每秒 20 次 × 3 個暫存器不變。
# 匯流排多出來的時間沒有在實機量過。
SLOW_EVERY_S = 0.25
#: bus.decode_status 的文字 → SafetyMonitor 要的原始位元
STATUS_BIT_OF = {"電壓": 1, "角度感測器": 2, "溫度": 4, "電流": 8, "過載": 32}


#: 兩顆回讀速度都小於這個（steps/s）才算「輪子停著」（零點偏差只在停著時更新）
STILL_STEPS = 2.0
#: measured（量到的有在動）的讀值超過這麼舊就給 null（控制迴圈 20 Hz；0.3 s＝導航的 deadman）
MEASURED_STALE_S = 0.3

#: 航向相關的錯誤碼（duckd-ctl 本機用；要進 duck-link 另改 schema 升版）
IMU_UNAVAILABLE = "imu_unavailable"
IMU_BIAS_NOT_READY = "imu_bias_not_ready"
IMU_CALIBRATION_INVALID = "imu_calibration_invalid"


class TrackCoreError(Exception):
    """不能出力或匯流排操作失敗。訊息直接給人看；`code` 是給程式判斷的錯誤碼（航向相關的，見上）。"""

    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.code = code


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
    slow_read: bool = False  # 這一圈有新讀到溫度、電壓（每 SLOW_EVERY_S 一次）；「連續幾筆」的判斷只算這種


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
        self.telemetry_t: float | None = None  # 最近一次讀到兩顆驅動舵機快速讀值的時間（measured 用）
        self.warnings: list[str] = []
        self.last_out = None
        # 航向回饋（ADR-0027）：`set_heading` 接上之後才有。跨段保留（零點偏差、最新讀值），`reset` 不清。
        self.heading = None
        self.heading_required = False
        self.imu_calibration: ImuCalibrationStatus | None = None
        self.scale_source = "none"
        self.bias = BiasTracker()
        self._h_last: HeadingReading | None = None  # 最近一次讀到的（讀不到不覆蓋）
        self._h_prev: HeadingReading | None = None
        self._h_polled_at: float | None = None
        self._h_ok_now = False  # 最近一次讀有沒有讀到
        self.rate_avg: float | None = None  # 最近一個週期的平均轉速 Δyaw ÷ Δt（rad/s）
        self._next_idle = 0.0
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
        self._new_rate_loop()

    def reset(self) -> None:
        """新的一段：斜坡從 0 開始、安全監看清空（鎖住的原因也清掉）。航向來源、零點偏差不清。"""
        self.drive = DifferentialDrive(self.config())
        self.monitor = SafetyMonitor(self.limits)
        self._slow: dict[int, dict] = {}
        self._next_fast = 0.0
        self._next_slow = 0.0
        self._reset_heading_session()

    # ------------------------------------------------------------ 航向回饋（ADR-0027）
    def set_heading(self, source, *, calibration: ImuCalibrationStatus | None = None, required: bool = True,
                    scale_source: str | None = None, bias_known: bool = False) -> None:
        """接上航向來源（`duck_tracks.heading` 的 `HeadingSource`，例如 `BackgroundGyro`）；None＝拿掉。

        - `required=True`（單一路徑：「我要鴨子移動都要參考055」）：沒有來源、讀不到、零點偏差還沒估過、
          IMU 校正檔壞了，就不出力（`torque_on` 丟 `TrackCoreError`，`code` 是 imu_*）。
        - `calibration`：`duck_tracks.imu_calibration.load_imu_calibration()` 的結果。來源自己已經乘過係數，
          這裡只拿來判斷「壞檔拒絕」和回報 scale／scale_source；**不再乘一次**。
        - `scale_source`：`"file"`／`"default"`（沒有校正檔，1.0）／`"cli"`（台架 `--gyro-scale`）。
          不給就從 `calibration` 推。
        - `bias_known=True`：零點偏差已經量過（台架開始前靜止 1 s），不用等 `BiasTracker`。
          來源沒有 `set_bias`／`raw_rate`（例如融合方位角）也算已知。
        """
        self.heading = source
        self.heading_required = bool(required)
        self.imu_calibration = calibration
        if scale_source is None:
            if calibration is None:
                scale_source = "none"
            elif calibration.error:
                scale_source = "invalid"
            else:
                scale_source = "file" if calibration.calibration else "default"
        self.scale_source = scale_source
        self.bias = BiasTracker()
        self._bias_adjustable = source is not None and hasattr(source, "set_bias") and hasattr(source, "raw_rate")
        if bias_known or not self._bias_adjustable:
            self.bias.bias = getattr(source, "bias", 0.0) if source is not None else None
        self._h_last = self._h_prev = None
        self._h_ok_now = False
        self._h_epoch = getattr(source, "epoch", 0)
        self.rate_avg = None
        self._reset_heading_session()

    def _new_rate_loop(self) -> None:
        cfg = self.drive.cfg
        self.max_kin_yaw = 2.0 * cfg.max_track_speed / cfg.track_width_m
        self.yaw_max_body = min(achievable_yaw_rate(cfg.max_track_speed, cfg.track_width_m), self.max_kin_yaw)
        self.rate_loop = YawRateTracker(self.yaw_max_body, self.max_kin_yaw)

    def _reset_heading_session(self) -> None:
        """每一段開車重來的部分：看門狗、合理性檢查、內迴路、車身指令、轉向。"""
        self.watchdog = HeadingWatchdog(IMU_TIMEOUT_S)
        self.plausible = PlausibilityCheck()
        self._new_rate_loop()
        self.rate_out: RateOutput | None = None
        self._body: tuple[float, float, float] | None = None  # (vx, 車身轉速, 指令時間)
        self.turn: TurnSession | None = None
        self.vx_yielded = False
        self.vx_requested: float | None = None
        # 最後一筆指令原本要的車身轉速（rad/s，讓路、內迴路之前；轉向進行中是轉向這一拍要的轉速）。
        # 和 vx_requested 同一個時機更新，還沒有指令過是 None（ADR-0028 §2.3：導航比對自己送的值用這兩個，不用 last.cmd）
        self.yaw_requested: float | None = None
        self._limited = False
        self.heading_fault: tuple[str, str] | None = None  # (imu_lost／safety, 原因)

    def heading_problem(self, now: float, *, fresh: bool = False) -> tuple[str, str] | None:
        """不能開車的航向原因（錯誤碼, 給人看的話）；可以就回 None。`fresh=True` 先讀一次來源（出力前用）。"""
        if self.heading is None:
            if self.heading_required:
                return IMU_UNAVAILABLE, "沒有 IMU 航向來源：移動一律要參考 BNO055，不能開車"
            return None
        cal = self.imu_calibration
        if cal is not None and cal.error:
            return IMU_CALIBRATION_INVALID, f"IMU 校正檔讀不懂，不開車（不退回 1.0）：{cal.error}"
        if fresh:
            self._poll_heading(now, still=False)
        last = self._h_last
        if not self._h_ok_now or last is None or now - last.t > IMU_TIMEOUT_S + 1e-9:
            if last is not None:
                age = f"{now - last.t:.2f} s 沒有新讀值"
            else:  # epoch > 0：不是從沒讀到，是重新初始化把舊航向作廢了
                age = "重新初始化後還沒有可用的讀值" if self._h_epoch else "從沒讀到"
            return IMU_UNAVAILABLE, f"IMU 讀不到航向（{age}），不能開車"
        if not self.bias.ready:
            return IMU_BIAS_NOT_READY, (f"陀螺儀零點偏差還沒估好：鴨子要靜止 {self.bias.window_s:g} s 才能估"
                                        "（開機後、IMU 重新初始化後都要等這個）")
        return None

    def _poll_heading(self, now: float, still: bool) -> HeadingReading | None:
        """讀一次航向、算這一段的平均轉速、靜止時順便更新零點偏差。不碰 I2C：來源自己在背景讀。"""
        src = self.heading
        if src is None:
            return None
        epoch = getattr(src, "epoch", 0)
        if epoch != self._h_epoch:
            # 晶片重新初始化過：舊的零點偏差、舊航向、拿舊航向當起點的轉向全部作廢，偏差要靜止重估才能再開
            self._h_epoch = epoch
            if self._bias_adjustable:
                self.bias = BiasTracker()
            self._h_last = self._h_prev = None
            if self.turn is not None and self.turn.active:
                self.turn.finish("imu_lost", now, "IMU 重新初始化，航向起點作廢")
        reading = src.read(now)
        self._h_polled_at = now
        self._h_ok_now = reading is not None
        prev = self._h_last
        self.rate_avg = None
        if reading is not None:
            if prev is not None and reading.t > prev.t:
                self.rate_avg = (reading.yaw - prev.yaw) / (reading.t - prev.t)
            self._h_prev, self._h_last = prev, reading
        if self._bias_adjustable:
            raw = src.raw_rate() if reading is not None else None
            new = self.bias.feed(raw, still, now)
            if new is not None:
                src.set_bias(new)
        return reading

    def idle(self, now: float) -> None:
        """沒在開車（扭力關、呼叫端沒在跑 `cycle`）時也要每圈呼叫：讀航向、靜止時更新零點偏差，
        `drive-start` 才知道 IMU 讀得到、偏差估過了沒有。輪子沒讀，靜止只看陀螺儀（範圍門檻）。"""
        if self.heading is None or now < self._next_idle:
            return
        self._next_idle = now + FAST_EVERY_S
        # 轉完的 self.turn 會留著結果，要看 active：只看 None 的話，IMU 重新初始化後偏差永遠估不了、也就不能再出力
        self._poll_heading(now, still=(self.turn is None or not self.turn.active) and self._body is None)

    def _wheels_still(self) -> bool:
        ts = [self.telemetry.get(i) for i in self.ids]
        return all(t is not None and abs(t.speed_steps) < STILL_STEPS for t in ts)

    def _expected_yaw_rate(self) -> float | None:
        """兩顆回讀速度算的轉速（rad/s，沒算打滑），合理性檢查用。"""
        tl, tr = self.telemetry.get(self.left_id), self.telemetry.get(self.right_id)
        if tl is None or tr is None:
            return None
        cfg = self.drive.cfg
        spm = cfg.steps_per_meter
        return (tr.speed_steps * cfg.right_sign / spm - tl.speed_steps * cfg.left_sign / spm) / cfg.track_width_m

    def command_body(self, vx: float, yaw_rate: float, now: float) -> dict:
        """車身指令：`vx`（m/s）、`yaw_rate`（rad/s，**車身真的轉速**，逆時針正）。取消進行中的轉向。

        有航向來源：下一圈 `cycle` 用內迴路把實際轉速追到 `yaw_rate`（夾到 `yaw_max_body`），轉速優先、
        vx 讓路。沒有來源（`required=False` 的舊路徑）：直接當運動學轉速。指令期限照 `DriveConfig.deadman_s`
        從這一筆算（呼叫端要持續送）。"""
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (vx, yaw_rate)):
            raise TrackCoreError("vx、yaw_rate 要是數字", "invalid")
        if self.heading is None and self.heading_required:
            raise TrackCoreError(*reversed(self.heading_problem(now)))
        if self.drive.estop_reason is not None:
            raise TrackCoreError(f"緊急停止鎖住：{self.drive.estop_reason}", "estop")
        self._cancel_turn(now)
        self._body = (float(vx), float(yaw_rate), now)
        cap = self.yaw_max_body if self.heading is not None else self.max_kin_yaw
        return {"yaw_clamped": abs(yaw_rate) > cap + 1e-9, "yaw_max_body": round(cap, 4)}

    def stop_command(self, now: float, result: str = "cancelled") -> None:
        """停止（照減速斜坡）：清掉車身指令與轉向（轉向結果記 `result`）。"""
        self._cancel_turn(now, result)
        self._body = None
        self.rate_loop.reset()
        self.drive.stop()

    def _cancel_turn(self, now: float, result: str = "cancelled") -> None:
        if self.turn is not None and self.turn.active:
            self.turn.finish(result, now)

    def turn_to(self, deg: float, turn_id: str, now: float, *, duration_s: float = TURN_HEARTBEAT_S,
                max_yaw: float | None = None) -> dict:
        """轉到角度（相對於開始時的航向，正值左轉）。新的 turn_id＝開始；同一個 turn_id＝心跳。

        要有航向來源（不管 `required`）。結束之後同一個 turn_id 再送只回結果、不重新開始。"""
        t = self.turn
        if t is not None and t.turn_id == turn_id:
            if t.active:
                try:
                    t.heartbeat(now, duration_s)
                except ValueError as exc:
                    raise TrackCoreError(str(exc), "invalid") from exc
            return t.snapshot()
        if self.heading is None:
            raise TrackCoreError("沒有 IMU 航向來源：轉到角度要用陀螺儀回饋", IMU_UNAVAILABLE)
        why = self.heading_problem(now)
        if why is not None:
            raise TrackCoreError(why[1], why[0])
        if self.drive.estop_reason is not None:
            raise TrackCoreError(f"緊急停止鎖住：{self.drive.estop_reason}", "estop")
        top = min(TURN_MAX_RATE, self.yaw_max_body)
        if max_yaw is not None:
            if not isinstance(max_yaw, (int, float)) or not math.isfinite(max_yaw) or max_yaw <= 0:
                raise TrackCoreError("max_yaw 要是大於 0 的數字", "invalid")
            top = min(top, float(max_yaw))
        try:
            new = TurnSession(turn_id, deg, now, duration_s=duration_s, max_rate=top)
        except ValueError as exc:
            raise TrackCoreError(str(exc), "invalid") from exc
        self._cancel_turn(now)
        self._body = None
        self.rate_loop.reset()
        self.turn = new
        return new.snapshot()

    def _feedback(self, now: float, write: bool) -> list[str]:
        """每圈的航向部分：讀航向、看門狗、合理性檢查。回傳這一圈新觸發的停車原因。"""
        if self.heading is None:
            if self.heading_required and write and self.drive.estop_reason is None:
                return [f"{IMU_UNAVAILABLE}：沒有 IMU 航向來源"]
            return []
        still = self._wheels_still() and self._body is None and (self.turn is None or not self.turn.active) \
            and self.drive.stopped
        reading = self._poll_heading(now, still)
        problem = self.watchdog.feed(reading, now)
        if problem is None:
            rate = self.rate_avg if self.rate_avg is not None else (reading.rate if reading else None)
            if rate is not None:
                problem = self.plausible.feed(self._expected_yaw_rate(), rate, now)
        if problem is not None and self.drive.estop_reason is None:
            self.heading_fault = ("imu_lost", problem)
            return [f"IMU：{problem}"]
        return []

    def _apply_command(self, now: float) -> None:
        """把車身指令（或轉向）經內迴路、轉速優先換成差速指令，交給斜坡。"""
        if self.drive.estop_reason is not None:
            if self.turn is not None and self.turn.active:
                kind, why = self.heading_fault or ("safety", self.drive.estop_reason)
                self.turn.finish(kind, now, why)
            self._body = None
            return
        turn = self.turn
        if turn is not None and turn.active:
            want = turn.update(self._h_last if self._h_ok_now else None, now)
            if not turn.active:  # 這一拍結束（到了、心跳斷、逾時）：照斜坡停
                self.rate_loop.reset()
                self.rate_out = None
                self.drive.stop()
                return
            vx, yaw, t_cmd = 0.0, want, now
        elif self._body is not None:
            vx, yaw, t_cmd = self._body
            if now - t_cmd > self.drive.cfg.deadman_s:  # 呼叫端沒再送：斜坡的期限會讓車停下，這裡清掉
                self._body = None
                self.rate_loop.reset()
                return
        else:
            return
        if self.heading is not None:
            self.rate_out = self.rate_loop.update(yaw, self.rate_avg, now, limited=self._limited)
            kin = self.rate_out.kin_rate
        else:
            self.rate_out = None
            kin = max(-self.max_kin_yaw, min(self.max_kin_yaw, yaw))
        cfg = self.drive.cfg
        vx_ok = yaw_priority_vx(vx, kin, cfg.max_track_speed, cfg.track_width_m)
        self.vx_requested = vx
        self.yaw_requested = yaw
        self.vx_yielded = abs(vx_ok - vx) > 1e-9
        self.drive.command(vx_ok, kin, t_cmd)  # 指令時間用原本那一筆：期限（deadman）照呼叫端送的算

    def applied(self) -> dict | None:
        """斜坡後實際送出的車身指令（ADR-0027 §2.4 D）：vx＝兩邊平均；yaw＝運動學轉速 ×（車身指令 ÷ 給運動學的轉速），
        換回「車身真的轉速」的意思。沒有內迴路時 yaw 就是運動學轉速（沒算打滑）。"""
        out = self.last_out
        if out is None:
            return None
        vx, kin_yaw = body_speeds(out.left_mps, out.right_mps, self.drive.cfg.track_width_m)
        ro = self.rate_out
        yaw = kin_yaw * ro.applied / ro.kin_rate if ro is not None and ro.kin_rate else (0.0 if ro is not None else kin_yaw)
        return {"vx": round(vx, 4), "yaw": round(yaw, 4)}

    def heading_snapshot(self, now: float) -> dict:
        """給 drive-status／畫面的航向欄位。不讀來源（用最近一次讀到的）。"""
        last = self._h_last
        why = self.heading_problem(now)
        cal = self.imu_calibration
        src = self.heading
        return {
            "ok": why is None and src is not None,
            "required": self.heading_required,
            "reason": None if why is None else why[0],
            "reason_text": None if why is None else why[1],
            "age_s": None if last is None else round(now - last.t, 3),
            # yaw_deg 對應的讀值時間（呼叫端的單調時鐘；duckd 是 time.monotonic()）。背景讀取的來源給實際取樣時間，
            # 其他來源給讀航向那一圈的時間（ADR-0028 §5 第 2 項）
            "t": None if last is None else round(last.sample_t if last.sample_t is not None else last.t, 4),
            "yaw_deg": None if last is None else round(last.yaw / DEG, 2),
            "rate_avg": None if self.rate_avg is None else round(self.rate_avg, 4),
            "bias_ready": self.bias.ready,
            "bias": None if self.bias.bias is None else round(self.bias.bias, 5),
            "bias_updates": self.bias.updates,
            "scale": None if src is None else getattr(src, "scale", None),
            "scale_source": self.scale_source,
            "calibration": None if cal is None else cal.describe(),
            "source": None if src is None else src.describe(),
            "errors": getattr(src, "errors", None),
            "epoch": getattr(src, "epoch", None),
        }

    def status_extras(self, now: float) -> dict:
        """drive-status 要加的欄位（A 線與 J 線 2026-12-19 對齊）。"""
        return {
            "heading": self.heading_snapshot(now),
            "measured": self.measured(now),
            "applied": self.applied(),
            "turn": None if self.turn is None else self.turn.snapshot(),
            "yaw_max_body": round(self.yaw_max_body, 4),
            "rate_saturated": bool(self.rate_out and self.rate_out.saturated),
            "vx_yielded": self.vx_yielded,
            "vx_requested": self.vx_requested,
            "yaw_requested": None if self.yaw_requested is None else round(self.yaw_requested, 4),
        }

    def measured(self, now: float) -> dict:
        """量到的「有在動」：兩顆驅動舵機的速度回讀（ADR-0028 §5 第 4 項），和指令端的 `drive.stopped` 分開。

        `moving`：任一顆 |速度| ≥ STILL_STEPS（和零點偏差的靜止判斷同一個門檻）就是 true；
        讀不到、或讀值比 MEASURED_STALE_S 舊（例如扭力關著時不讀輪子）是 null：不推定沒在動。"""
        t = self.telemetry_t
        age = None if t is None else now - t
        tl, tr = self.telemetry.get(self.left_id), self.telemetry.get(self.right_id)
        fresh = age is not None and age <= MEASURED_STALE_S and tl is not None and tr is not None
        cfg = self.drive.cfg
        spm = cfg.steps_per_meter
        return {
            "moving": (not self._wheels_still()) if fresh else None,
            "left_mps": round(cfg.left_sign * tl.speed_steps / spm, 4) if fresh else None,
            "right_mps": round(cfg.right_sign * tr.speed_steps / spm, 4) if fresh else None,
            "still_steps": STILL_STEPS,
            "t": None if t is None else round(t, 4),
            "age_s": None if age is None else round(age, 3),
        }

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

    def torque_on(self, bus, now: float | None = None) -> None:
        """出力：查航向（有接或必須接時）→ 查電壓溫度 → 寫速度 0 → 開扭力 → 讀回。失敗就關扭力並丟 TrackCoreError。

        `now` 要和 `cycle` 用同一個時鐘（不給就用 `time.monotonic()`）。"""
        if self.calibration.reason:
            raise TrackCoreError(self.calibration.reason)
        why = self.heading_problem(time.monotonic() if now is None else now, fresh=True)
        if why is not None:
            raise TrackCoreError(why[1], why[0])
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
        if fast is not None:
            self.telemetry_t = now
        verdict = self.monitor.check(samples, now, fresh=slow_fresh)
        if fast is not None:
            self.warnings = verdict.warnings
        tripped: list[str] = []
        if verdict.stop and self.drive.estop_reason is None:
            tripped = list(verdict.reasons)
            self.drive.estop("；".join(tripped))
        imu = self._feedback(now, write)
        if imu and self.drive.estop_reason is None:
            tripped += imu
            self.drive.estop("；".join(imu))
        self._apply_command(now)
        out = self.drive.update(now)
        self.last_out = out
        self._limited = out.clamped or abs(out.left_mps - out.target_left) > 1e-9 \
            or abs(out.right_mps - out.target_right) > 1e-9
        res = CycleResult(out=out, read_ok=fast is not None, tripped=tripped,
                          outlier_events=self.monitor.pop_finished_events(), slow_read=bool(slow_fresh) and fast is not None)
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
