"""里程：左右舵機位置增量 → 履帶距離 → 平面位姿積分。

- 距離：位置增量（已展開，steps）× 安裝正負號 × `POS_DIR_PER_SPEED_SIGN` × 每步的履帶長度。
  履帶在鏈輪上打滑或跳齒時，這裡量到的是「鏈輪轉了多少」，不是車身真的走多少。
- 轉角：有陀螺儀 yaw rate 時用陀螺儀積分（滑移轉向本來就會打滑，左右差算出來的轉角會偏大）；
  沒有陀螺儀就用左右差，`yaw_source` 標成 "tracks"、`yaw_reliable` 是 False。
  台架第一階段在筆電上跑，沒有 IMU，所以 CLI 的轉角都是「不準」的那一種。

驗證層級：單元測試（理想數字）。沒有和實際走的距離比對過。
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .drive import DriveConfig
from .wheel import POS_DIR_PER_SPEED_SIGN, STEPS_PER_REV


@dataclass
class Pose:
    x: float = 0.0
    y: float = 0.0
    theta: float = 0.0  # 包在 −π～π
    turned: float = 0.0  # 累積轉角，不包（rad）
    distance: float = 0.0  # 車身中心累積路徑長（m）
    yaw_source: str = "none"  # "gyro"、"tracks" 或 "none"（還沒有資料）

    @property
    def yaw_reliable(self) -> bool:
        return self.yaw_source == "gyro"


class Odometry:
    def __init__(self, cfg: DriveConfig | None = None):
        self.cfg = cfg or DriveConfig()
        self.pose = Pose()
        self.left_m = 0.0
        self.right_m = 0.0

    def steps_to_track_m(self, d_steps: float, side_sign: int) -> float:
        return d_steps * side_sign * POS_DIR_PER_SPEED_SIGN * 2 * math.pi * self.cfg.sprocket_radius_m / STEPS_PER_REV

    def update(self, d_left_steps: float, d_right_steps: float,
               gyro_yaw_rate: float | None = None, dt: float | None = None) -> Pose:
        """一步積分。陀螺儀 yaw rate（rad/s，逆時針為正）要搭配 dt（s）一起給。"""
        dl = self.steps_to_track_m(d_left_steps, self.cfg.left_sign)
        dr = self.steps_to_track_m(d_right_steps, self.cfg.right_sign)
        self.left_m += dl
        self.right_m += dr
        ds = (dl + dr) / 2.0
        if gyro_yaw_rate is not None:
            if dt is None:
                raise ValueError("有陀螺儀 yaw rate 時要給 dt")
            dtheta = gyro_yaw_rate * dt
            source = "gyro"
        else:
            dtheta = (dr - dl) / self.cfg.track_width_m
            source = "tracks"
        p = self.pose
        mid = p.theta + dtheta / 2.0
        p.x += ds * math.cos(mid)
        p.y += ds * math.sin(mid)
        p.theta = math.atan2(math.sin(p.theta + dtheta), math.cos(p.theta + dtheta))
        p.turned += dtheta
        p.distance += abs(ds)
        p.yaw_source = source
        return p
