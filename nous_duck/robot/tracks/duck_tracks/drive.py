"""差速運動學、速度上限、加減速斜坡、指令期限（deadman）。

座標：vx 往前為正（m/s）；yaw_rate 逆時針（左轉）為正（rad/s）。
左右履帶線速度：v_left = vx − yaw_rate·B/2，v_right = vx + yaw_rate·B/2。

斜坡是對**每一條履帶的線速度**做的：速度大小變大時受加速度限制，變小（含停止、緊急停止、
deadman）時受減速度限制。兩條履帶各自不超過 1 m/s²，車身前後減速度也就不超過 1 m/s²。
評估（nous_duck/hardware/tracks/README.md §4）推算急停減速度超過約 4 m/s² 有往前翻的風險，
所以**任何停止都走減速斜坡**，不直接寫 0。

這裡只算數字，不碰匯流排；`rig.py` 每個週期呼叫 `update()`，把結果寫給舵機。
驗證層級：單元測試。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .wheel import DEFAULT_MAX_STEPS, STEPS_PER_REV

# 機構參數（使用者的 CAD，2026-12-07）：驅動鏈輪 18 齒、節距 8 mm。
# 轉一圈履帶前進 18 × 8 = 144 mm，等效半徑 144 / 2π = 22.92 mm。
SPROCKET_TEETH = 18
TRACK_PITCH_M = 0.008
SPROCKET_RADIUS_M = SPROCKET_TEETH * TRACK_PITCH_M / (2 * math.pi)  # 0.02292 m
TRACK_WIDTH_M = 0.2344  # 兩條履帶中心距 B（hardware/tracks/cad 的 track_gauge_B_mm；2026-12-12 縮窄前 0.2744）

# 斜坡與期限（初始值，待台架修訂）
DEFAULT_ACCEL = 0.5  # m/s²
DEFAULT_DECEL = 1.0  # m/s²；評估建議值，約是推算翻倒門檻的 1/4
DEFAULT_DEADMAN_S = 0.5
MAX_DT_S = 0.1  # 迴圈卡住時，一步最多只算 0.1 s 的變化（寧可慢，不要跳）


@dataclass
class DriveConfig:
    sprocket_radius_m: float = SPROCKET_RADIUS_M
    track_width_m: float = TRACK_WIDTH_M
    # 安裝方向：+1 表示「履帶往前」＝正速度暫存器值。預設是鏡像安裝的猜測（右邊反向）；
    # 這台車 2026-12-19 實機 T3 兩邊都相反（左 −1、右 +1）。實際值寫在校正檔（calibration.py），
    # 不改這裡的預設：控制台、duckd 沒有校正檔就不開車，台架 CLI 會警告。
    left_sign: int = +1
    right_sign: int = -1
    max_steps: float = DEFAULT_MAX_STEPS
    accel: float = DEFAULT_ACCEL
    decel: float = DEFAULT_DECEL
    deadman_s: float = DEFAULT_DEADMAN_S

    def __post_init__(self):
        if self.left_sign not in (1, -1) or self.right_sign not in (1, -1):
            raise ValueError("left_sign／right_sign 只能是 +1 或 -1")
        if self.accel <= 0 or self.decel <= 0:
            raise ValueError("加速度、減速度要大於 0")
        if self.sprocket_radius_m <= 0 or self.track_width_m <= 0:
            raise ValueError("鏈輪半徑、履帶中心距要大於 0")

    @property
    def steps_per_meter(self) -> float:
        return STEPS_PER_REV / (2 * math.pi * self.sprocket_radius_m)

    @property
    def max_track_speed(self) -> float:
        """速度上限換成履帶線速度（m/s）。3400 steps/s、r 22.92 mm → 約 0.120 m/s。"""
        return self.max_steps / self.steps_per_meter


def track_speeds(vx: float, yaw_rate: float, track_width_m: float) -> tuple[float, float]:
    half = track_width_m / 2.0
    return vx - yaw_rate * half, vx + yaw_rate * half


def body_speeds(v_left: float, v_right: float, track_width_m: float) -> tuple[float, float]:
    """track_speeds 的反函數：回傳 (vx, yaw_rate)。"""
    return (v_left + v_right) / 2.0, (v_right - v_left) / track_width_m


def limit_pair(v_left: float, v_right: float, v_max: float) -> tuple[float, float, bool]:
    """任一邊超過上限時兩邊等比例縮小（保持轉彎半徑）。回傳 (左, 右, 是否有夾限)。"""
    peak = max(abs(v_left), abs(v_right))
    if peak <= v_max or peak == 0:
        return v_left, v_right, False
    k = v_max / peak
    return v_left * k, v_right * k, True


def ramp_step(current: float, target: float, dt: float, accel: float, decel: float) -> float:
    """往 target 走一步。大小變小（含換方向時先降到 0）用 decel，大小變大用 accel。"""
    if current == target:
        return current
    if (current > 0 and target < current) or (current < 0 and target > current):
        # 速度大小在變小（可能要跨過 0）：這一步最多降到 0 或 target
        floor = max(target, 0.0) if current > 0 else min(target, 0.0)
        step = decel * dt
        if current > 0:
            return max(current - step, floor)
        return min(current + step, floor)
    step = accel * dt
    if target > current:
        return min(current + step, target)
    return max(current - step, target)


@dataclass
class DriveOutput:
    t: float
    cmd_vx: float
    cmd_yaw: float
    target_left: float  # 夾限後、斜坡前的目標（m/s）
    target_right: float
    left_mps: float  # 斜坡後，這一步要送的履帶線速度
    right_mps: float
    left_steps: float  # 含安裝正負號的速度指令（steps/s）
    right_steps: float
    clamped: bool
    deadman: bool
    estop_reason: str | None
    stopped: bool  # 兩邊斜坡後的速度都是 0


@dataclass
class DifferentialDrive:
    cfg: DriveConfig = field(default_factory=DriveConfig)

    def __post_init__(self):
        self.cmd_vx = 0.0
        self.cmd_yaw = 0.0
        self._direct: tuple[float, float] | None = None  # command_tracks 用
        self.last_cmd_t: float | None = None
        self.last_t: float | None = None
        self.left = 0.0
        self.right = 0.0
        self.estop_reason: str | None = None

    # 指令 ---------------------------------------------------------------

    def command(self, vx: float, yaw_rate: float, now: float) -> bool:
        """新的 (vx, yaw_rate)。緊急停止鎖住時拒絕（回傳 False）。"""
        if self.estop_reason is not None:
            return False
        self.cmd_vx, self.cmd_yaw = float(vx), float(yaw_rate)
        self._direct = None
        self.last_cmd_t = now
        return True

    def command_tracks(self, v_left: float, v_right: float, now: float) -> bool:
        """直接給左右履帶線速度（calibrate、sweep 用）。同樣受上限、斜坡、deadman 限制。"""
        if self.estop_reason is not None:
            return False
        self._direct = (float(v_left), float(v_right))
        self.cmd_vx, self.cmd_yaw = body_speeds(v_left, v_right, self.cfg.track_width_m)
        self.last_cmd_t = now
        return True

    def stop(self) -> None:
        """一般停止：目標設 0，照減速斜坡停下；之後還可以接受新指令。"""
        self.cmd_vx = self.cmd_yaw = 0.0
        self._direct = None

    def estop(self, reason: str) -> None:
        """緊急停止：同樣走減速斜坡到 0（不直接寫 0，避免往前翻），並鎖住不接受新指令。"""
        if self.estop_reason is None:
            self.estop_reason = reason
        self.stop()

    def reset_estop(self) -> None:
        self.estop_reason = None

    @property
    def stopped(self) -> bool:
        return self.left == 0.0 and self.right == 0.0

    # 每個週期 -----------------------------------------------------------

    def targets(self, now: float) -> tuple[float, float, bool, bool]:
        """回傳 (左目標, 右目標, 有夾限, deadman 生效)。"""
        deadman = self.last_cmd_t is None or (now - self.last_cmd_t) > self.cfg.deadman_s
        if self.estop_reason is not None or deadman:
            return 0.0, 0.0, False, deadman and self.estop_reason is None and self.last_cmd_t is not None
        if self._direct is not None:
            vl, vr = self._direct
        else:
            vl, vr = track_speeds(self.cmd_vx, self.cmd_yaw, self.cfg.track_width_m)
        vl, vr, clamped = limit_pair(vl, vr, self.cfg.max_track_speed)
        return vl, vr, clamped, False

    def update(self, now: float) -> DriveOutput:
        dt = 0.0 if self.last_t is None else max(0.0, min(now - self.last_t, MAX_DT_S))
        self.last_t = now
        tl, tr, clamped, deadman = self.targets(now)
        self.left = ramp_step(self.left, tl, dt, self.cfg.accel, self.cfg.decel)
        self.right = ramp_step(self.right, tr, dt, self.cfg.accel, self.cfg.decel)
        spm = self.cfg.steps_per_meter
        lim = self.cfg.max_steps
        ls = max(-lim, min(lim, self.cfg.left_sign * self.left * spm))
        rs = max(-lim, min(lim, self.cfg.right_sign * self.right * spm))
        return DriveOutput(
            t=now, cmd_vx=self.cmd_vx, cmd_yaw=self.cmd_yaw,
            target_left=tl, target_right=tr,
            left_mps=self.left, right_mps=self.right,
            left_steps=ls, right_steps=rs,
            clamped=clamped, deadman=deadman, estop_reason=self.estop_reason,
            stopped=self.stopped,
        )

    def time_to_stop(self) -> float:
        """照減速度停下需要的時間（s）。"""
        return max(abs(self.left), abs(self.right)) / self.cfg.decel
