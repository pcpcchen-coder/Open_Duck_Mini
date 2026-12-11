"""拆腿版履帶車的參數：從 CAD 輸出（parts.json）與台架程式（duck_tracks.drive）讀，不手抄。

座標：機身座標 x 前、y 左，原點＝鴨子軀幹位置（和雙足的機身原點、導航的位姿是同一點）。
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

from duck_tracks.drive import DEFAULT_ACCEL, DEFAULT_DEADMAN_S, DEFAULT_DECEL, DriveConfig

NOUS = Path(__file__).resolve().parents[2]
PARTS_JSON = NOUS / "hardware/tracks/stl/parts.json"


@dataclass(frozen=True)
class TrackParams:
    #: 兩條履帶中心距 B（m）與鏈輪節線半徑（m）：duck_tracks.drive.DriveConfig 的預設值。
    track_width_m: float
    sprocket_radius_m: float
    #: 履帶線速度上限（m/s）：DriveConfig.max_track_speed（3400 steps/s）。
    v_max: float
    accel: float
    decel: float
    deadman_s: float
    #: 外形（機身座標，m）：車尾 x、車頭 x、半寬。
    rear_x: float
    front_x: float
    half_width: float
    #: 履帶接地段中點（驅動輪與導輪中點）的 x。
    track_mid_x: float
    #: 整車質心 x（拆腿版估計）。原地轉的旋轉中心假設在這裡（均勻接地壓力時壓力中心≈質心）。
    com_x: float
    com_z: float
    total_kg: float
    #: 背後觸點面 x、到充電座扶手每邊的間隙（m）。
    contact_face_x: float
    arm_side_gap_m: float
    #: parts.json 估的「往前翻需要的減速度」（m/s²）。
    decel_to_tip_forward: float
    mass_note: str

    @property
    def icr_x(self) -> float:
        return self.com_x

    @property
    def max_pivot_yaw_cmd(self) -> float:
        """原地轉時（左右等速反向）運動學上的最大轉速指令（rad/s）＝ v_max ÷ (B/2)。"""
        return self.v_max / (self.track_width_m / 2)

    @property
    def corner_radius_from_origin(self) -> float:
        """機身原點到外形最遠角的距離（m）。"""
        xs = (self.rear_x, self.front_x)
        return max(math.hypot(x, self.half_width) for x in xs)

    @property
    def swept_radius_pivot(self) -> float:
        """原地轉時外形掃過的半徑（m，以旋轉中心量）。"""
        return max(math.hypot(x - self.icr_x, self.half_width) for x in (self.rear_x, self.front_x))

    def to_dict(self) -> dict:
        d = asdict(self)
        d.update(icr_x=self.icr_x, max_pivot_yaw_cmd=self.max_pivot_yaw_cmd, corner_radius_from_origin=self.corner_radius_from_origin, swept_radius_pivot=self.swept_radius_pivot)
        return {k: (round(v, 5) if isinstance(v, float) else v) for k, v in d.items()}


def load_params(path: Path = PARTS_JSON) -> TrackParams:
    """讀 parts.json 的拆腿版數字，並和 duck_tracks 的常數互相核對（不一致就丟錯，不默默挑一個）。"""
    pj = json.loads(Path(path).read_text(encoding="utf-8"))
    lay, dock, leg = pj["layout"], pj["dock"], pj["legless"]
    cfg = DriveConfig()
    b_json = lay["track_gauge_B_mm"] / 1000
    r_json = lay["pitch_radius_mm"] / 1000
    if abs(b_json - cfg.track_width_m) > 1e-4:
        raise ValueError(f"履帶中心距不一致：parts.json {b_json} m、duck_tracks {cfg.track_width_m} m")
    if abs(r_json - cfg.sprocket_radius_m) > 1e-4:
        raise ValueError(f"鏈輪半徑不一致：parts.json {r_json} m、duck_tracks {cfg.sprocket_radius_m} m")
    rear = lay["rear_x_mm"] / 1000
    x_idler = sum(lay["x_idler_mm"]) / len(lay["x_idler_mm"]) / 1000
    stab = leg["stability_estimate"]
    return TrackParams(
        track_width_m=cfg.track_width_m,
        sprocket_radius_m=cfg.sprocket_radius_m,
        v_max=cfg.max_track_speed,
        accel=DEFAULT_ACCEL,
        decel=DEFAULT_DECEL,
        deadman_s=DEFAULT_DEADMAN_S,
        rear_x=rear,
        front_x=rear + lay["overall_length_mm"] / 1000,
        half_width=lay["overall_width_mm"] / 2000,
        track_mid_x=(lay["x_drive_mm"] / 1000 + x_idler) / 2,
        com_x=stab["com_mm"][0] / 1000,
        com_z=stab["com_mm"][2] / 1000,
        total_kg=stab["total_kg"],
        contact_face_x=dock["contact_face_x_mm"] / 1000,
        arm_side_gap_m=dock["side_gap_to_arms_mm"] / 1000,
        decel_to_tip_forward=stab["decel_to_tip_forward_m_s2"],
        mass_note="拆腿版估計（parts.json legless.stability_estimate；其他重量情況見 legless.mass_scenarios）。拆腿後還沒秤",
    )
