"""拆腿版（機體設定 legless）的驅動舵機 ID 40 左、41 右（輪模式）：控制台借到匯流排時的速度控制，安全規則都在伺服器。

和 duckd 的履帶驅動（`duckd/tracks.py`，A 線）用**同一套零件**，不另寫：
- 匯流排：控制台自己的 `bus.FeetechBus`（pypot），用 A 線加的 `read_mode`、`read_drive_fast`、`write_speeds`，
  拿控制台的鎖（`Controller.lock`），和頭頸的讀寫不會交錯。**不另外送 sts 封包。** 模擬匯流排用 `MockBus` 的假輪模式。
- `duck_tracks.drive.DifferentialDrive`：差速、速度上限、加減速斜坡、緊急停止也走減速斜坡、指令期限（deadman）。
- `duck_tracks.safety.SafetyMonitor`：溫度、電壓、狀態位元、堵轉電流、連續讀取失敗就停車並鎖住。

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

**沒有實機**：舵機還沒改成 40／41、車沒印；速度單位、方向位元、左右安裝正負號都是 duck_tracks 的假設，
pypot 的輪模式方法也沒有在實機上跑過。驗證層級：單元測試（模擬匯流排）。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Callable

from .bus import BusError as ConsoleBusError
from .tracks_ids import LEFT_ID, RIGHT_ID

SPEED_CHOICES_MPS = (0.03, 0.06, 0.09, 0.11)  # 最高檔要低於 duck_tracks 的 3400 steps/s（約 0.1195 m/s）
DEFAULT_SPEED_MPS = 0.06
RELEASE_STOP_TIMEOUT_S = 1.5
FAST_EVERY_S = 0.05  # 20 Hz，和 duckd 相同
SLOW_EVERY_S = 0.5  # 溫度、電壓、狀態、扭力、負載
SIDES = {"left": "左履帶", "right": "右履帶"}
#: bus.decode_status 的文字 → SafetyMonitor 要的原始位元（和 duckd/tracks.py 的 STATUS_BIT_OF 相同）
STATUS_BIT_OF = {"電壓": 1, "角度感測器": 2, "溫度": 4, "電流": 8, "過載": 32}


def ensure_duck_tracks() -> None:
    """把 duck_tracks 加進 sys.path：repo 是 robot/tracks/，Pi 部署是 ~/duck/console/ 底下（和 servo_console 並排）。"""
    here = Path(__file__).resolve().parent
    for cand in (here.parent, here.parents[1] / "tracks"):
        if (cand / "duck_tracks").is_dir():
            if str(cand) not in sys.path:
                sys.path.append(str(cand))
            return


ensure_duck_tracks()
from duck_tracks import wheel as W  # noqa: E402
from duck_tracks.drive import DifferentialDrive, DriveConfig  # noqa: E402
from duck_tracks.safety import SafetyMonitor  # noqa: E402

# 和 duckd 一樣用 duck_tracks 的預設值（不覆寫）；這裡只是取出來給狀態與測試用
_DEFAULTS = DriveConfig()
ACCEL_MPS2 = _DEFAULTS.accel
DECEL_MPS2 = _DEFAULTS.decel
DEADMAN_S = _DEFAULTS.deadman_s

BusErrors = (ConsoleBusError, OSError)


class TrackError(Exception):
    """履帶指令不能執行。訊息直接給使用者看（server 轉成 CommandError）。"""


class TrackDrive:
    def __init__(self, controller, left_id: int = LEFT_ID, right_id: int = RIGHT_ID,
                 clock: Callable[[], float] | None = None, sleep: Callable[[float], None] = time.sleep):
        self.controller = controller
        self.left_id, self.right_id = left_id, right_id
        self.ids = [left_id, right_id]
        self.log = controller.log
        self.clock = clock or controller.clock
        self.sleep = sleep
        self.lock = controller.lock  # 同一把鎖：和頭頸的讀寫、連線、釋放互斥
        self.speed_mps = DEFAULT_SPEED_MPS
        self.attached = False
        self.reason: str | None = "還沒進入調校模式"
        self.modes: dict[int, int | None] = {i: None for i in self.ids}
        self.torque: dict[int, bool | None] = {i: None for i in self.ids}
        self.telemetry: dict[int, W.Telemetry | None] = {i: None for i in self.ids}
        self._slow: dict[int, dict] = {}
        self._next_fast = 0.0
        self._next_slow = 0.0
        self.warnings: list[str] = []
        self.pending_torque_off = False
        self.last_out = None
        self._new_drive()
        self.monitor = SafetyMonitor()

    # ------------------------------------------------------------------ 共用
    @property
    def bus(self):
        return self.controller.bus

    def _cfg(self) -> DriveConfig:
        base = DriveConfig()
        # 唯一的差別：使用者選的速度上限（只會比 duck_tracks 的上限低，不會放寬）
        base.max_steps = min(base.max_steps, self.speed_mps * base.steps_per_meter)
        return base

    def _new_drive(self) -> None:
        self.drive = DifferentialDrive(self._cfg())

    def yaw_max(self) -> float:
        return self.speed_mps / (self.drive.cfg.track_width_m / 2)

    # ------------------------------------------------------------------ 連線
    def attach(self) -> None:
        """控制台連線之後：只讀（ping、模式、扭力）。讀不到驅動舵機不影響頭頸，只是履帶不能用。"""
        with self.lock:
            self.attached = self.bus is not None
            self.monitor = SafetyMonitor()
            self._new_drive()
            self.pending_torque_off = False
            self.telemetry = {i: None for i in self.ids}
            self._slow = {}
            if not self.attached:
                self.reason = "還沒進入調校模式"
                return
            try:
                found = self.bus.ping(self.ids)
                missing = [i for i in self.ids if i not in found]
                if missing:
                    self.reason = f"驅動舵機 ID {missing} 沒有回應（改好 ID 了嗎？舵機電源有開嗎？）"
                    self.log("warn", f"履帶：{self.reason}")
                    return
                self.modes.update(zip(self.ids, self.bus.read_mode(self.ids)))
                self.torque.update(zip(self.ids, self.bus.read_status(self.ids)["torque"]))
            except BusErrors as exc:
                self.reason = f"讀驅動舵機失敗：{exc}"
                self.log("warn", f"履帶：{self.reason}")
                return
            bad = [f"ID {i}（模式 {self.modes[i]}）" for i in self.ids if self.modes[i] != W.MODE_WHEEL]
            if bad:
                self.reason = f"{'、'.join(bad)} 不是輪模式：控制台不改模式，請用 python -m duck_tracks setup 設定"
                self.log("warn", f"履帶：{self.reason}")
                return
            self.reason = None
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
            self.drive.cfg.max_steps = self._cfg().max_steps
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
                    st = self.bus.read_status(self.ids)
                    low = [f"ID {i} {v:.1f} V" for i, v in zip(self.ids, st["voltage"]) if v < self.monitor.limits.volt_stop_v]
                    hot = [f"ID {i} {t} °C" for i, t in zip(self.ids, st["temperature"]) if t >= self.monitor.limits.temp_stop_c]
                    if low or hot:
                        raise TrackError("電壓或溫度超出門檻，不出力：" + "、".join(low + hot))
                    # 先把目標速度寫 0，開扭力的瞬間才不會轉
                    self.bus.write_speeds({i: 0 for i in self.ids})
                    self.bus.set_torque(self.ids, True)
                    back = self.bus.read_status(self.ids)["torque"]
                except BusErrors as exc:
                    self._torque_off()
                    raise TrackError(f"履帶出力失敗：{exc}") from exc
                self.torque.update(zip(self.ids, back))
                self._new_drive()  # 斜坡從 0 開始
                if not all(back):
                    self._torque_off()
                    raise TrackError(f"履帶出力沒有讀回確認：{dict(zip(self.ids, back))}")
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
        if self.bus is None:
            return False
        try:
            self.bus.write_speeds({i: 0 for i in self.ids})
            self.bus.set_torque(self.ids, False)
            back = self.bus.read_status(self.ids)["torque"]
        except BusErrors as exc:
            self.torque = {i: None for i in self.ids}
            self.log("error", f"履帶關扭力失敗：{exc}")
            return False
        self.torque.update(zip(self.ids, back))
        return not any(back)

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
            self.monitor = SafetyMonitor()

    # ------------------------------------------------------------------ 每個週期
    def tick(self, force: bool = False) -> None:
        with self.lock:
            if not self.attached or self.reason or self.bus is None:
                return
            now = self.clock()
            if not force and now < self._next_fast:
                return
            self._next_fast = now + FAST_EVERY_S
            fast = None
            try:
                fast = self.bus.read_drive_fast(self.ids)
                if now >= self._next_slow:
                    self._next_slow = now + SLOW_EVERY_S
                    st = self.bus.read_status(self.ids)
                    for k, sid in enumerate(self.ids):
                        self._slow[sid] = {key: st[key][k] for key in ("temperature", "voltage", "status", "torque", "load")}
                        self.torque[sid] = bool(st["torque"][k])
            except BusErrors:
                fast = None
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
            verdict = self.monitor.check(samples, now)
            self.warnings = verdict.warnings
            if verdict.stop and not self.drive.estop_reason:
                self.estop("自動：" + "；".join(verdict.reasons))
            out = self.drive.update(now)
            self.last_out = out
            if any(self.torque.get(i) for i in self.ids):
                regs = {self.left_id: W.steps_to_reg(W.clamp_steps(out.left_steps, self.drive.cfg.max_steps)),
                        self.right_id: W.steps_to_reg(W.clamp_steps(out.right_steps, self.drive.cfg.max_steps))}
                try:
                    self.bus.write_speeds(regs)
                except BusErrors as exc:
                    # 寫不進去：直接關扭力（滑行），寫明原因（和 duckd 相同）
                    self.log("error", f"履帶寫速度失敗：{exc}，關扭力")
                    self.drive.estop(f"寫速度失敗：{exc}")
                    self._torque_off()
                    return
            if self.pending_torque_off and out.stopped:
                ok = self._torque_off()
                self.log("info" if ok else "error", "履帶已停下並關扭力" if ok else "履帶停下了，但關扭力沒有讀回確認：請直接切斷舵機電源")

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
                    # 往前為正（套用安裝正負號；正負號是猜的，見 duck_tracks/drive.py）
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
                "unverified": "沒有實機：速度單位、方向位元、左右安裝正負號都是 duck_tracks 的假設，要用 calibrate 核對",
            }
