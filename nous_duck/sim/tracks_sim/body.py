"""差速履帶的平面運動模型（`ClosedLoop` 要的身體介面），以及給導航用的「履帶反應表」。

一個控制週期（20 ms）：

1. 轉速內迴路（`rate_loop=True`，預設；ADR-0027 §2.4，和 `track_core` 同一套 `duck_tracks.heading`）：
   導航的 yaw_rate 是**車身真的轉速**，先夾到做得到的上限（`achievable_yaw_rate`，有效比例用實測 0.61、
   速度上限 0.1195 m/s 時約 0.62 rad/s），再用這台模擬車自己的陀螺儀做 PI，算出給運動學的轉速；
   vx 照「轉速優先、vx 讓路」縮到 |vx| + |運動學轉速| × B/2 ≤ 上限（`yaw_priority_vx`）。
   `rate_loop=False` 是 2026-12-19 以前的模型（導航的 yaw_rate 直接當運動學轉速），重現舊結果用。
2. 運動學指令交給 `duck_tracks.drive.DifferentialDrive`（台架程式本身）：
   左右履帶速度、速度上限（任一邊超過就兩邊等比例縮小）、加速度 0.5／減速度 1.0 m/s²。**沒有 vy**：導航給的 vy 直接丟掉。
3. 舵機跟上指令的一階延遲（`servo_tau_s`，假設）。左右舵機實際速度有固定的比例差（`lr_mismatch`，假設）。
4. 滑移轉向（**假設**；實機 2026-12-19 木地板原地轉量到有效比例約 0.61，見 docs/validation）：
   - 車身前進速度 = (1 − 縱向打滑) × 左右平均；
   - 車身轉速 = `yaw_eff` × (右 − 左) ÷ B。`yaw_eff` < 1 表示履帶側向刮地，實際轉得比運動學少
     （等效輪距 = B ÷ yaw_eff）。每趟另外抽一次 ±`yaw_eff_sigma` 的變化，每步再加一點抖動。
   - 旋轉中心在整車質心的 x（parts.json 的估計），不在機身原點：原地轉時機身原點會畫小圓。
5. 外形是長方形（parts.json 的車尾、車長、車寬）；和地圖上的牆、家具、充電座扶手重疊就不動（記一次碰撞）。
6. 陀螺儀 = 真實轉速＋偏差＋雜訊；「有在動」用左右履帶速度判斷（編碼器）。內迴路用上一步的陀螺儀讀值。

回報給導航的 `cmd`（`SensorFrame.applied_cmd`）照 ADR-0027 §2.4 D：vx＝斜坡（與讓路）後兩邊履帶速度的平均；
yaw_rate＝斜坡後的運動學轉速 ×（夾限後的車身指令 ÷ 內迴路給運動學的轉速），也就是「車身真的轉速」的意思，
斜坡走完時等於夾限後的車身指令。`rate_loop=False` 時是斜坡後的運動學轉速（打滑與 yaw_eff 的誤差不在裡面）。

沒有模擬：翻倒（履帶車靜態穩定；parts.json 估往前翻要 5.4 m/s²，斜坡上限 1.0）、地毯與門檻、履帶跳齒、
舵機電壓下垂。全部是模擬，不是實機。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from duck_nav.gait import CONTROL_DT, GaitModel
from duck_nav.geometry import Pose2D, to_body, wrap
from duck_nav.mapfile import DuckMap
from duck_nav.mock_sensors import MockDockContact
from duck_nav.navigator import BASE_TO_CONTACT_M
from duck_nav.types import HeadTarget, NavOutput
from duck_tracks.drive import DifferentialDrive, DriveConfig, body_speeds, limit_pair, track_speeds
from duck_tracks.heading import MEASURED_YAW_EFF, YawRateTracker, achievable_yaw_rate, yaw_priority_vx

from .params import TrackParams, load_params


@dataclass
class SlipConfig:
    """滑移與誤差的假設值。全部沒有量過；`yaw_eff` 是這份模擬要掃的主要未知數。"""

    yaw_eff: float = 1.0
    yaw_eff_sigma: float = 0.05  # 每趟（每個種子）抽一次的相對變化
    yaw_jitter: float = 0.05  # 每步的相對抖動
    long_slip: float = 0.02  # 縱向打滑（前進、後退都一樣）
    long_slip_sigma: float = 0.01
    lr_mismatch_sigma: float = 0.01  # 左右舵機速度比例差（每趟抽一次）
    servo_tau_s: float = 0.05
    gyro_sigma: float = 0.01
    gyro_bias: float = 0.002
    #: 鴨子本機的轉速內迴路＋轉速優先、vx 讓路（ADR-0027 §2.4）。False＝2026-12-19 以前的模型。
    rate_loop: bool = True


def _corners(pose: Pose2D, p: TrackParams) -> np.ndarray:
    c, s = math.cos(pose.yaw), math.sin(pose.yaw)
    pts = []
    for bx, by in ((p.rear_x, -p.half_width), (p.front_x, -p.half_width), (p.front_x, p.half_width), (p.rear_x, p.half_width)):
        pts.append((pose.x + c * bx - s * by, pose.y + s * bx + c * by))
    return np.array(pts)


def _overlap(poly: np.ndarray, rect) -> bool:
    """凸四邊形和軸對齊長方形有沒有重疊（分離軸）。"""
    x0, y0, x1, y1 = rect
    if poly[:, 0].max() <= x0 or poly[:, 0].min() >= x1 or poly[:, 1].max() <= y0 or poly[:, 1].min() >= y1:
        return False
    rc = np.array([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
    for i in range(4):
        e = poly[(i + 1) % 4] - poly[i]
        n = np.array([-e[1], e[0]])
        a, b = poly @ n, rc @ n
        if a.max() <= b.min() or b.max() <= a.min():
            return False
    return True


def _seg_point_dist(p, a, b) -> float:
    ab = b - a
    t = float(np.clip(np.dot(p - a, ab) / max(np.dot(ab, ab), 1e-12), 0.0, 1.0))
    return float(np.linalg.norm(p - (a + t * ab)))


def poly_rect_distance(poly: np.ndarray, rect) -> float:
    """凸四邊形到長方形的最短距離（重疊時回傳 0）。"""
    if _overlap(poly, rect):
        return 0.0
    x0, y0, x1, y1 = rect
    rc = np.array([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
    d = math.inf
    for P, Q in ((poly, rc), (rc, poly)):
        for v in P:
            for i in range(4):
                d = min(d, _seg_point_dist(v, Q[i], Q[(i + 1) % 4]))
    return d


class TrackedBody:
    """拆腿版履帶車（模擬）。介面同 `duck_nav.testing.KinematicDuck`。"""

    mock = True

    def __init__(self, duck_map: DuckMap, pose: Pose2D | None = None, seed: int = 0, slip: SlipConfig | None = None, params: TrackParams | None = None):
        self.map = duck_map
        self.p = params or load_params()
        self.slip = slip or SlipConfig()
        self.rng = np.random.default_rng(seed + 991)
        self.pose = pose if pose is not None else duck_map.dock_base_pose(BASE_TO_CONTACT_M)
        self.drive = DifferentialDrive(DriveConfig())
        self.drive.update(0.0)
        self._new_rate_loop()
        s = self.slip
        self.yaw_eff = s.yaw_eff * (1.0 + self.rng.normal(0, s.yaw_eff_sigma))
        self.long_slip = max(0.0, s.long_slip + self.rng.normal(0, s.long_slip_sigma))
        self.lr = self.rng.normal(0, s.lr_mismatch_sigma)
        self.vl = self.vr = 0.0
        self.cmd = (0.0, 0.0, 0.0)
        self.head = HeadTarget()
        self.head_yaw = 0.0
        self.t = 0.0
        self.fallen = False
        self.lifted = False
        self.gyro_z = 0.0
        self.extra_boxes: list[tuple[float, float, float, float]] = []
        self.collisions = 0
        self.dock_hits = 0
        self.max_body_decel = 0.0
        self._v_prev = 0.0
        self.distance_m = 0.0
        self.pivot_s = 0.0
        self.move_s = 0.0
        self._dock = MockDockContact(duck_map, BASE_TO_CONTACT_M) if duck_map.dock else None
        self.arm_rects = [s_.rect for s_ in duck_map.structures if s_.kind == "dock"]
        self.arm_entries: list[dict] = []
        self._arm_inside = False
        self._arm_inside = self._rear_in_arms()  # 從充電座上出發時本來就在扶手之間，不算一次進入

    def _new_rate_loop(self) -> None:
        cfg = self.drive.cfg
        self.max_kin_yaw = 2.0 * cfg.max_track_speed / cfg.track_width_m
        self.yaw_max_body = min(achievable_yaw_rate(cfg.max_track_speed, cfg.track_width_m), self.max_kin_yaw)
        self.rate = YawRateTracker(self.yaw_max_body, self.max_kin_yaw)
        self.rate_out = None
        self._limited = False
        self.vx_yielded_s = 0.0

    # ---- ClosedLoop 介面 ----
    @property
    def true_pose(self) -> Pose2D:
        return self.pose

    @property
    def stepping(self) -> bool:
        return abs(self.vl) + abs(self.vr) > 0.002

    def _blocked(self, pose: Pose2D) -> tuple[bool, bool]:
        """(撞到東西, 撞到的是充電座)。"""
        poly = _corners(pose, self.p)
        for s_ in self.map.structures:
            if _overlap(poly, s_.rect):
                return True, s_.kind == "dock"
        return any(_overlap(poly, b) for b in self.extra_boxes), False

    def apply(self, out: NavOutput) -> None:
        dt, p, s = CONTROL_DT, self.p, self.slip
        t1 = self.t + dt
        cfg = self.drive.cfg
        if s.rate_loop:
            self.rate_out = self.rate.update(out.yaw_rate, self.gyro_z, t1, limited=self._limited)
            kin = self.rate_out.kin_rate
            vx = yaw_priority_vx(out.vx, kin, cfg.max_track_speed, cfg.track_width_m)
            if abs(vx - out.vx) > 1e-9:
                self.vx_yielded_s += dt
        else:
            kin, vx = out.yaw_rate, out.vx
        self.drive.command(vx, kin, t1)  # vy 丟掉：履帶沒有側移
        o = self.drive.update(t1)
        self._limited = o.clamped or abs(o.left_mps - o.target_left) > 1e-9 or abs(o.right_mps - o.target_right) > 1e-9
        a = min(1.0, dt / s.servo_tau_s)
        self.vl += (o.left_mps * (1.0 + self.lr / 2) - self.vl) * a
        self.vr += (o.right_mps * (1.0 - self.lr / 2) - self.vr) * a
        v = (1.0 - self.long_slip) * (self.vl + self.vr) / 2
        w_kin = (self.vr - self.vl) / p.track_width_m
        w = self.yaw_eff * w_kin * (1.0 + (self.rng.normal(0, s.yaw_jitter) if abs(w_kin) > 1e-4 else 0.0))
        # 旋轉中心在 (icr_x, 0)：機身原點的側向速度 = −w × icr_x。
        vx_o, vy_o = v, -w * p.icr_x
        ym = self.pose.yaw + w * dt / 2
        c, sn = math.cos(ym), math.sin(ym)
        nx = self.pose.x + (c * vx_o - sn * vy_o) * dt
        ny = self.pose.y + (sn * vx_o + c * vy_o) * dt
        new = Pose2D(nx, ny, wrap(self.pose.yaw + w * dt))
        if self._dock is not None:
            gap, lat, e = self._dock.gap_and_offsets(new)
            if abs(lat) < 0.10 and abs(e) < 1.0 and gap < -0.001:
                new = Pose2D(self.pose.x, self.pose.y, self.pose.yaw)  # 停止面
        hit, dock_hit = self._blocked(new)
        if hit:
            self.collisions += 1
            self.dock_hits += int(dock_hit)
            if dock_hit and self._arm_inside and self.arm_entries:
                self.arm_entries[-1]["hits"] += 1  # 卡在扶手上（這一步沒動）
            new = Pose2D(self.pose.x, self.pose.y, self.pose.yaw)
        moved = math.hypot(new.x - self.pose.x, new.y - self.pose.y)
        self.distance_m += moved
        if self.stepping:
            self.move_s += dt
            if abs(self.vl + self.vr) < 0.3 * (abs(self.vl) + abs(self.vr)):
                self.pivot_s += dt
        self.max_body_decel = max(self.max_body_decel, (abs(self._v_prev) - abs(v)) / dt)
        self._v_prev = v
        self.pose = new
        self._watch_arms()
        enc_vx, enc_w = body_speeds(o.left_mps, o.right_mps, p.track_width_m)
        ro = self.rate_out
        if s.rate_loop:
            enc_w = enc_w * ro.applied / ro.kin_rate if ro.kin_rate else 0.0
        self.cmd = (enc_vx, 0.0, enc_w)
        self.gyro_z = w + s.gyro_bias + self.rng.normal(0, s.gyro_sigma)
        self.head = out.head
        self.head_yaw += max(-0.06, min(0.06, out.head.head_yaw - self.head_yaw))
        self.t = t1

    def _arms(self) -> list:
        """充電座的兩支扶手（地圖上 kind = dock、寬度小於 5 cm 的長方形；合成地圖的充電座朝 +x）。"""
        return [r for r in self.arm_rects if r[3] - r[1] < 0.05]

    def _rear_in_arms(self) -> bool:
        if self._dock is None or not self._arms():
            return False
        gap, lat, e = self._dock.gap_and_offsets(self.pose)
        d = self.map.dock.pose
        arm_front = max(to_body(d, r[2], (r[1] + r[3]) / 2)[0] for r in self._arms())
        rear_gap = gap - (self.p.contact_face_x - self.p.rear_x)  # 車尾離觸點平面（車尾比觸點面多突出 2.2 mm）
        return abs(lat) < 0.15 and abs(e) < math.pi / 2 and rear_gap <= arm_front

    def _watch_arms(self) -> None:
        """車尾進到扶手之間的那一刻，記下橫向、偏航偏差與離扶手最近的距離。"""
        if self._dock is None or not self._arms():
            return
        gap, lat, e = self._dock.gap_and_offsets(self.pose)
        d = self.map.dock.pose
        arm_front = max(to_body(d, r[2], (r[1] + r[3]) / 2)[0] for r in self._arms())
        rear_gap = gap - (self.p.contact_face_x - self.p.rear_x)
        near_axis = abs(lat) < 0.15 and abs(e) < math.pi / 2
        if near_axis and rear_gap <= arm_front and not self._arm_inside:
            self._arm_inside = True
            poly = _corners(self.pose, self.p)
            clear = min(poly_rect_distance(poly, r) for r in self._arms())
            self.arm_entries.append({"lateral_m": lat, "yaw_rad": e, "min_clear_m": clear, "hits": 0})
        elif self._arm_inside and (rear_gap > arm_front + 0.02 or not near_axis):
            self._arm_inside = False
        if self._arm_inside and self.arm_entries:
            poly = _corners(self.pose, self.p)
            clear = min(poly_rect_distance(poly, r) for r in self._arms())
            self.arm_entries[-1]["min_clear_m"] = min(self.arm_entries[-1]["min_clear_m"], clear)

    def teleport(self, pose: Pose2D) -> None:
        self.pose = pose
        self.lifted = True
        self.drive = DifferentialDrive(DriveConfig())
        self.drive.update(self.t)
        self._new_rate_loop()
        self.vl = self.vr = 0.0
        self.cmd = (0.0, 0.0, 0.0)


# ---------------------------------------------------------------- 給導航的反應表

def track_gait_model(p: TrackParams | None = None, yaw_eff: float = 1.0, long_slip: float = 0.0, fwd: float | None = None, back: float = -0.06, turn: float | None = None, turn_fine: float | None = None, rate_loop: bool = True, loop_eff: float = MEASURED_YAW_EFF) -> GaitModel:
    """把履帶的「指令 → 實際機身速度」做成 `GaitModel`（導航的反應表），格式和雙足的步態反應表一樣。

    `rate_loop=True`（預設，ADR-0027 §2.4）：鴨子本機有轉速內迴路，打滑在本機補掉，所以
    實際轉速＝指令夾到做得到的上限（`achievable_yaw_rate`，速度上限 `p.v_max`、有效比例 `loop_eff`）；
    vx 照「轉速優先、vx 讓路」：運動學轉速＝實際轉速 ÷ `loop_eff`，|vx| ≤ v_max − |運動學轉速| × B/2。
    `rate_loop=False`：2026-12-19 以前的模型（指令直接當運動學轉速，兩邊超速時等比例縮）。

    `yaw_eff`、`long_slip` 是**導航以為的**誤差（實際轉速 ＝ yaw_eff × 上面的值）；內迴路下應該是 1.0
    （打滑只補一次），和 `SlipConfig` 的真值可以不同，用來看估錯的影響。
    指令預設：前進 = 速度上限、後退 −0.06、原地轉 = 運動學上限的 0.9 倍與一半（設定檔另外指定，見 profile.py）。
    """
    p = p or load_params()
    B, vmax = p.track_width_m, p.v_max
    cap = min(achievable_yaw_rate(vmax, B, loop_eff), p.max_pivot_yaw_cmd)
    # 格點包含速度上限、轉速上限本身與讓路的折點：夾限與讓路是折線，雙線性內插要有折點才不會把上限附近算錯。
    vx_pts = [-0.15, 0.15, -0.11, 0.11, -0.10, 0.10, -0.06, 0.06]
    cmd_vx = np.unique(np.round(np.concatenate([np.linspace(-vmax, vmax, 9), vx_pts]), 6))
    w_pts = [-1.0, 1.0, -cap, cap]
    if rate_loop:
        for v in cmd_vx:
            k = (vmax - abs(v)) * 2.0 / B * loop_eff  # 這個 vx 開始讓路的實際轉速
            if 0 < k < cap:
                w_pts += [-k, k]
    cmd_w = np.unique(np.round(np.concatenate([np.linspace(-p.max_pivot_yaw_cmd, p.max_pivot_yaw_cmd, 9), w_pts]), 6))
    shape = (len(cmd_vx), len(cmd_w))
    vx, vy, w, started = (np.zeros(shape) for _ in range(4))
    for i, cv in enumerate(cmd_vx):
        for j, cw in enumerate(cmd_w):
            if rate_loop:
                body = max(-cap, min(cap, float(cw)))
                kin = body / loop_eff
                v = (1.0 - long_slip) * yaw_priority_vx(max(-vmax, min(vmax, float(cv))), kin, vmax, B)
                ww = yaw_eff * body
            else:
                vl, vr = track_speeds(float(cv), float(cw), B)
                vl, vr, _ = limit_pair(vl, vr, vmax)
                v = (1.0 - long_slip) * (vl + vr) / 2
                ww = yaw_eff * (vr - vl) / B
            vx[i, j], vy[i, j], w[i, j] = v, -ww * p.icr_x, ww
            started[i, j] = 1.0
    g = GaitModel(cmd_vx, cmd_w, vx, vy, w, started, simulated=True, tau_s=max(0.05, vmax / p.accel / 2))
    g.FWD_CMD = fwd if fwd is not None else vmax
    g.BACK_CMD = back
    g.TURN_CMD = turn if turn is not None else round(0.9 * p.max_pivot_yaw_cmd, 3)
    g.TURN_CMD_FINE = turn_fine if turn_fine is not None else round(0.45 * p.max_pivot_yaw_cmd, 3)
    return g
