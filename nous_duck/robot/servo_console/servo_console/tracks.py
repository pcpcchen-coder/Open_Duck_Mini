"""拆腿版（機體設定 legless）的履帶驅動舵機（輪模式，預設 ID 40 左、41 右）在**調校（維修）模式**裡的狀態：**只讀，不開車**。

2026-12-19 使用者決定（整合線轉述，原話）：「我要鴨子移動都要參考055(IMU) ，包含控制台．…不要再切開！」
「我要鴨子整體可以一起控制…通通一起控制！」所以開車只有一條路徑：**經 duckd**（`tracks_duckd.py`，duckd 持有
匯流排與 BNO055，航向回饋在 `track_core`）。控制台借匯流排開車的程式拿掉了（ADR-0027 §2.5）：
- 調校模式（向 duckd 借匯流排）只做維修：偏移、舵機設定、掃描、單顆測試。履帶在這裡只讀（ID、模式、扭力、
  電壓、溫度、電流），`command` 與 `set_torque(True)` 一律拒絕，原因寫「先結束調校才能開車」。
- 進來時扭力開著（duckd 放開前應該已經關了）：照規則關掉（照斜坡到 0 → 寫速度 0 → 關扭力 → 讀回）。
- 「履帶放鬆」、緊急停止仍然可以用（往安全方向）。
- 架空、維修用的開迴路只留台架 CLI（`python -m duck_tracks run／sweep／calibrate`，跑的時候 duckd 停掉）。

匯流排讀寫、關扭力、安全判斷、斜坡都在共用核心 `track_core.TrackCore`；拿控制台的鎖（`Controller.lock`），和頭頸的
讀寫不會交錯。左右 ID 與安裝正負號讀這台車的校正檔（`~/duck/tracks_calibration.json`）；沒有校正檔或讀不懂就寫「方向未校正」。

驗證層級：單元測試（模擬匯流排）。之前的借匯流排開車 12-19 在實機架空、落地跑過；改成只讀之後沒有上過實機。
"""
from __future__ import annotations

import time
from typing import Callable

from .body_profile import LEGLESS_REMOVED_IDS
from .track_core import DriveConfig, TrackCore
from .track_core import W  # noqa: F401  （測試與舊程式用 tracks.W）
from .track_core import CalibrationStatus, WHEEL_SIDES_ZH

# 搖桿的速度上限：每 1 公分／秒一格。範圍寫死在這裡，設定檔裡的值超出也會被夾回來。
# 最高檔要低於 duck_tracks 的 3400 steps/s（約 0.1195 m/s）
SPEED_MIN_CM_S, SPEED_MAX_CM_S = 3, 11
SPEED_CHOICES_MPS = tuple(n / 100 for n in range(SPEED_MIN_CM_S, SPEED_MAX_CM_S + 1))
DEFAULT_SPEED_MPS = 0.06
RELEASE_STOP_TIMEOUT_S = 1.5
SIDES = WHEEL_SIDES_ZH

# 和 duckd 一樣用 duck_tracks 的預設值（不覆寫）；這裡只是取出來給狀態與測試用
_DEFAULTS = DriveConfig()
ACCEL_MPS2 = _DEFAULTS.accel
DECEL_MPS2 = _DEFAULTS.decel
DEADMAN_S = _DEFAULTS.deadman_s


class TrackError(Exception):
    """履帶指令不能執行。訊息直接給使用者看（server 轉成 CommandError）。"""


#: 調校（維修）模式裡要開車時的回覆
NO_DRIVE_IN_SERVICE = ("調校（維修）模式不能開車：開車一律經 duckd、要有 IMU 航向回饋（ADR-0027 §2.5）。"
                       "先結束調校，再到「操控」頁開")


class TrackDrive:
    def __init__(self, controller, calibration: CalibrationStatus,
                 clock: Callable[[], float] | None = None, sleep: Callable[[float], None] = time.sleep,
                 removed_ids=LEGLESS_REMOVED_IDS):
        self.controller = controller
        self.calibration = calibration
        self.core = TrackCore(calibration, max_mps=DEFAULT_SPEED_MPS, removed_ids=removed_ids)
        self.left_id, self.right_id = self.core.left_id, self.core.right_id
        self.ids = self.core.ids
        self.log = controller.log
        self.clock = clock or controller.clock
        self.sleep = sleep
        self.lock = controller.lock  # 同一把鎖：和頭頸的讀寫、連線、釋放互斥
        self.speed_mps = DEFAULT_SPEED_MPS
        self.attached = False
        self.reason: str | None = "還沒進入調校模式"
        self.pending_torque_off = False

    # ------------------------------------------------------------------ 共用
    @property
    def bus(self):
        return self.controller.bus

    @property
    def drive(self):
        return self.core.drive

    @property
    def monitor(self):
        return self.core.monitor

    @property
    def torque(self):
        return self.core.torque

    @property
    def modes(self):
        return self.core.modes

    @property
    def telemetry(self):
        return self.core.telemetry

    @property
    def warnings(self):
        return self.core.warnings

    def yaw_max(self) -> float:
        return self.speed_mps / (self.drive.cfg.track_width_m / 2)

    # ------------------------------------------------------------------ 連線
    def attach(self) -> None:
        """控制台連線之後：只讀（腿部 ID、ping、模式、扭力）。讀不到驅動舵機不影響頭頸，只是履帶不能用。"""
        with self.lock:
            self.attached = self.bus is not None
            self.core.reset()
            self.pending_torque_off = False
            self.core.telemetry = {i: None for i in self.ids}
            if not self.attached:
                self.reason = "還沒進入調校模式"
                return
            try:
                self.reason = self.core.probe(self.bus)
            except Exception as exc:  # noqa: BLE001
                self.reason = f"讀驅動舵機失敗：{exc}"
            if self.reason:
                self.log("warn", f"履帶：{self.reason}")
                return
            on = sum(1 for i in self.ids if self.torque[i])
            self.log("info", f"履帶：ID {self.left_id}（左）、{self.right_id}（右）都回應，輪模式，{on} 顆扭力開")
            if on:  # duckd 放開前應該已經關了；萬一開著，先照規則關掉（速度 0 → 關扭力）
                self.pending_torque_off = True
                self.drive.stop()

    def detach(self) -> None:
        """結束調校前：照減速斜坡停下、寫速度 0、關扭力、讀回，再讓控制台放開匯流排。"""
        with self.lock:
            if not self.attached:
                return
            if self.reason is None:
                self.drive.stop()
                t0 = self.clock()
                while not self.drive.stopped and self.clock() - t0 < RELEASE_STOP_TIMEOUT_S:
                    self.tick(force=True)
                    self.sleep(0.02)
                ok = self._torque_off()
                self.log("info" if ok else "error", "履帶：已停下並關扭力" if ok else "履帶：關扭力沒有讀回確認，請直接切斷舵機電源")
            self.attached = False
            self.reason = "還沒進入調校模式"

    # ------------------------------------------------------------------ 指令
    def _require_ready(self) -> None:
        if not self.attached:
            raise TrackError("還沒進入調校模式")
        if self.reason:
            raise TrackError(f"履帶不能用：{self.reason}")

    def command(self, vx: float, yaw: float) -> dict:
        """不開車（只讀）：一律拒絕。"""
        raise TrackError(NO_DRIVE_IN_SERVICE)

    def stop(self) -> None:
        with self.lock:
            self.drive.stop()

    def set_speed(self, mps: float) -> None:
        with self.lock:
            if mps not in SPEED_CHOICES_MPS:
                raise TrackError(f"履帶速度上限只能是 {SPEED_CHOICES_MPS} m/s")
            self.speed_mps = mps
            self.core.set_max_mps(mps)
            self.log("info", f"履帶速度上限 {mps:.2f} m/s")

    def set_torque(self, on: bool) -> str:
        with self.lock:
            if not self.attached:
                raise TrackError("還沒進入調校模式")
            if on:
                raise TrackError(NO_DRIVE_IN_SERVICE)
            self.drive.stop()
            if self.drive.stopped:
                ok = self._torque_off()
                self.log("info" if ok else "error", "履帶放鬆（滑行）" if ok else "履帶放鬆沒有讀回確認")
                return "履帶放鬆"
            self.pending_torque_off = True
            self.log("info", "履帶照減速斜坡停下後放鬆")
            return "先照減速斜坡停下，停了再放鬆"

    def _torque_off(self) -> bool:
        """寫速度 0、關扭力並讀回。失敗就回 False（不假裝成功）。"""
        self.pending_torque_off = False
        ok, err = self.core.torque_off(self.bus)
        if err:
            self.log("error", f"履帶{err}")
        return ok

    def estop(self, reason: str) -> None:
        """照減速斜坡停下並鎖住；停下後在 tick 裡關扭力。"""
        with self.lock:
            if not self.attached:
                return
            first = self.drive.estop_reason is None
            self.drive.estop(reason)
            self.pending_torque_off = True
            if first:
                self.log("error", f"履帶緊急停止：{reason}（照減速斜坡 {DECEL_MPS2} m/s² 停下後關扭力）")

    def reset_estop(self) -> None:
        with self.lock:
            if self.drive.estop_reason:
                self.log("info", f"履帶解除緊急停止（原因：{self.drive.estop_reason}）。扭力維持關閉")
            self.drive.reset_estop()
            self.core.reset_monitor()

    # ------------------------------------------------------------------ 每個週期
    def tick(self, force: bool = False) -> None:
        with self.lock:
            if not self.attached or self.reason or self.bus is None:
                return
            now = self.clock()
            if not force and not self.core.due(now):
                return
            res = self.core.cycle(self.bus, now, write=any(self.torque.get(i) for i in self.ids))
            for ev in res.outlier_events:  # 單筆離群（不停車）：記下來，之後判斷是不是某顆的硬體問題
                self.log("warn", f"履帶離群讀值：{ev.describe()}")
            if res.tripped:
                self.pending_torque_off = True
                self.log("error", f"履帶緊急停止：自動：{'；'.join(res.tripped)}（照減速斜坡 {DECEL_MPS2} m/s² 停下後關扭力）")
            if res.write_error:
                if res.torque_off_error:  # 例如 USB 被拔掉：寫不進去、也關不掉，只能切電
                    self.log("error", f"履帶{res.write_error}；{res.torque_off_error}")
                else:
                    self.log("error", f"履帶{res.write_error}，已關扭力（讀回確認）")
                self.pending_torque_off = False
                return
            if self.pending_torque_off and res.out.stopped:
                ok = self._torque_off()
                self.log("info" if ok else "error", "履帶已停下並關扭力" if ok else "履帶停下了，但關扭力沒有讀回確認：請直接切斷舵機電源")

    @property
    def last_out(self):
        return self.core.last_out

    # ------------------------------------------------------------------ 狀態
    def snapshot(self) -> dict:
        with self.lock:
            cfg = self.drive.cfg
            wheels = self.core.wheel_rows()
            out = self.last_out
            return {
                "available": self.attached and self.reason is None,
                "reason": self.reason,
                "wheels": wheels,
                "drive": {
                    "cmd_vx": round(self.drive.cmd_vx, 4),
                    "cmd_yaw": round(self.drive.cmd_yaw, 4),
                    "left_mps": round(self.drive.left, 4),
                    "right_mps": round(self.drive.right, 4),
                    "stopped": self.drive.stopped,
                    "deadman": bool(out and out.deadman),
                    "clamped": bool(out and out.clamped),
                    "estop": self.drive.estop_reason,
                    "pending_torque_off": self.pending_torque_off,
                },
                "limits": {
                    "speed_mps": self.speed_mps,
                    "speed_choices_mps": list(SPEED_CHOICES_MPS),
                    "yaw_max_rad_s": round(self.yaw_max(), 3),
                    "accel_mps2": ACCEL_MPS2,
                    "decel_mps2": DECEL_MPS2,
                    "deadman_s": DEADMAN_S,
                    "track_width_m": cfg.track_width_m,
                    "temp_warn_c": self.monitor.limits.temp_warn_c,
                    "temp_stop_c": self.monitor.limits.temp_stop_c,
                    "volt_stop_v": self.monitor.limits.volt_stop_v,
                    "stall_current_a": self.monitor.limits.stall_current_a,
                },
                "warnings": list(self.warnings),
                "calibration": self.calibration.snapshot(),
                "via": "service",
                "read_only": True,
                "unverified": "調校（維修）模式只讀履帶狀態，不開車；改成只讀之後沒有上過實機",
            }
