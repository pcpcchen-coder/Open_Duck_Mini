"""拆腿版（機體設定 legless）的履帶驅動舵機（輪模式，預設 ID 40 左、41 右）：控制台借到匯流排時的速度控制，安全規則都在伺服器。

匯流排讀寫、出力／關扭力、安全判斷、斜坡、寫速度都在共用核心 `track_core.TrackCore`，duckd 的
`duckd/tracks.py` 也用同一份；這裡只放控制台自己的部分：借還匯流排（attach／detach）、按住才走、速度檔位、狀態欄位。
拿控制台的鎖（`Controller.lock`），和頭頸的讀寫不會交錯。

規則（和 duckd 相同的地方照 A 線的約定）：
- 進入調校模式時 duckd 已經把履帶停下、寫速度 0、關扭力，才放開匯流排。控制台連線後只讀（ping、模式、扭力），
  **不改模式、不寫 EEPROM**；不是輪模式就不准出力（用 `python -m duck_tracks setup`）。
- 出力：先寫速度 0 再開扭力，讀回確認。
- 速度上限讓使用者在 `SPEED_CHOICES_MPS` 裡選（伺服器夾住），最高 0.11 m/s，低於 duck_tracks 的 3400 steps/s（約 0.1195 m/s）。
- 加速度、減速度、指令期限、安全門檻都用 duck_tracks 的預設值（`DriveConfig()`、`safety.Limits()`），
  和 duckd 同一份，不在這裡另寫數字；台架修訂 duck_tracks 後兩邊一起變。不能從頁面改。
- 頁面要一直送 `drive`（按住按鈕時每 0.15 s 一次），超過 `DEADMAN_S` 沒收到就照減速斜坡停下（斷線、關分頁都一樣）。
- 任何停止都照減速斜坡；緊急停止停下後關扭力並鎖住，要按「解除緊急停止」。
- 結束調校（還給 duckd）前：照斜坡停下、寫速度 0、關扭力、讀回。duckd 收回後不會自動開動。
- 左右 ID 與安裝正負號讀這台車的校正檔（`~/duck/tracks_calibration.json`，`duck_tracks.calibration`），
  和台架 CLI、duckd 同一份。沒有校正檔或讀不懂：履帶「不能用」，原因寫「方向未校正」，不出力也不開車。

實機現況：車已經印好裝上（使用者 2026-12-19 自述）；驅動舵機 2026-12-19 由 A 線改成 40（左）、41（右）、輪模式，
架空 T3 用**台架 CLI** 量過速度單位（比值 1.00–1.01）與方向（這台車左 −1、右 +1）。
2026-12-19 傍晚這個分頁在實機上**架空**試開過（A 線回報、整合線轉述）：0.03 m/s 起，前進、後退、左轉、右轉使用者目視全對，
電流 ≤ 85 mA，deadman 有觸發並正常停車，沒有警告、沒有急停。**沒有落地**（T7 沒做），里程是架空時的輪速積分。
拔 USB（匯流排斷掉）的處理只有單元測試。驗證層級：單元測試（模擬匯流排）＋實機架空。
"""
from __future__ import annotations

import time
from typing import Callable

from .track_core import DriveConfig, TrackCore, TrackCoreError
from .track_core import W  # noqa: F401  （測試與舊程式用 tracks.W）
from .track_core import CalibrationStatus

SPEED_CHOICES_MPS = (0.03, 0.06, 0.09, 0.11)  # 最高檔要低於 duck_tracks 的 3400 steps/s（約 0.1195 m/s）
DEFAULT_SPEED_MPS = 0.06
RELEASE_STOP_TIMEOUT_S = 1.5
SIDES = {"left": "左履帶", "right": "右履帶"}

# 和 duckd 一樣用 duck_tracks 的預設值（不覆寫）；這裡只是取出來給狀態與測試用
_DEFAULTS = DriveConfig()
ACCEL_MPS2 = _DEFAULTS.accel
DECEL_MPS2 = _DEFAULTS.decel
DEADMAN_S = _DEFAULTS.deadman_s


class TrackError(Exception):
    """履帶指令不能執行。訊息直接給使用者看（server 轉成 CommandError）。"""


class TrackDrive:
    def __init__(self, controller, calibration: CalibrationStatus,
                 clock: Callable[[], float] | None = None, sleep: Callable[[float], None] = time.sleep):
        self.controller = controller
        self.calibration = calibration
        self.core = TrackCore(calibration, max_mps=DEFAULT_SPEED_MPS)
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
        """前進後退（m/s，往前為正）＋原地轉（rad/s，逆時針／左轉為正）。要一直送，否則 DEADMAN_S 後停下。"""
        with self.lock:
            self._require_ready()
            if self.drive.estop_reason:
                raise TrackError(f"履帶緊急停止中（{self.drive.estop_reason}），先按「解除緊急停止」")
            if not all(self.torque.get(i) for i in self.ids) or self.pending_torque_off:
                raise TrackError("履帶還沒出力：先按「履帶出力」")
            notes = []
            v = max(-self.speed_mps, min(self.speed_mps, vx))
            w = max(-self.yaw_max(), min(self.yaw_max(), yaw))
            if abs(v - vx) > 1e-3 or abs(w - yaw) > 1e-2:  # 狀態裡的上限有四捨五入，差一點點不算
                notes.append(f"超過速度上限，夾到 {v:.3f} m/s、{w:.2f} rad/s")
            self.drive.command(v, w, self.clock())
            return {"notes": notes}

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
                self._require_ready()
                if self.drive.estop_reason:
                    raise TrackError(f"履帶緊急停止中（{self.drive.estop_reason}），先按「解除緊急停止」")
                try:
                    self.core.torque_on(self.bus)
                except TrackCoreError as exc:
                    raise TrackError(f"履帶{exc}") from exc
                self.pending_torque_off = False
                self.log("info", "履帶出力（目標速度 0）")
                return "履帶出力"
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
            spm = cfg.steps_per_meter
            wheels = []
            for side, sid, sign in (("left", self.left_id, cfg.left_sign), ("right", self.right_id, cfg.right_sign)):
                t = self.telemetry.get(sid)
                wheels.append({
                    "id": sid,
                    "side": side,
                    "zh": SIDES[side],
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
                "unverified": "速度單位與方向：2026-12-19 架空 T3 用台架 CLI 量過；這個分頁的開車流程（四個方向、deadman）12-19 在實機架空跑過，還沒有落地，里程是架空時的輪速積分",
            }
