"""**mock 感測器**：由真實位姿用幾何算出來的標籤觀測與障礙點。只給模擬與測試用，不是真的偵測器。

實機上這兩樣資料會來自 perception（AprilTag 偵測、雙目深度）。這裡的模型：

- 標籤：在鏡頭視野內（AR0144 名目值：水平 65°、垂直 39.4°、1280×720，`docs/stereo_vision_plan.md`）、
  在最遠距離內、標籤沒有太斜、沒被地圖上的牆或額外的障礙擋住，才算看得到。
  雜訊：方位約 1 像素；距離誤差隨距離平方成長（由標籤邊長的像素誤差推得）；標籤朝向的誤差隨距離成長。
  有固定的漏偵測機率。
- 障礙：在水平視野內對牆與障礙物做 2D 光線投射，回傳近距離的命中點（機身座標）。
- 前方鏡頭（`MockFrontCamera`）：照箱子的位置算出 `front_obstacles` 封包，測試與模擬共用。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass

import numpy as np

from . import front as F
from .geometry import Pose2D, segment_hits_rect, to_body, to_map, wrap
from .mapfile import DuckMap
from .tagview import DEG, HeadCam, map_boxes, tag_sight
from .types import TagObservation

# AR0144 名目值（docs/stereo_vision_plan.md、tools/stereo_geometry.py）。
WIDTH_PX = 1280
HFOV = math.radians(65.0)
VFOV = math.radians(39.4)
FOCAL_PX = (WIDTH_PX / 2) / math.tan(HFOV / 2)  # ≈ 1005
CAM_HEIGHT_M = 0.37
#: 鏡頭在機身座標的前後位置（頭殼正面，假設值；頭殼還沒重新設計）。
CAM_FORWARD_M = 0.10


@dataclass
class MockCameraConfig:
    max_range_m: float = 3.5
    min_range_m: float = 0.15
    max_view_angle: float = math.radians(65)  # 標籤法線與視線的夾角上限
    min_tag_px: float = 30.0  # 標籤邊長小於這個像素數就當成偵測不到（假設值）
    px_sigma: float = 1.0  # 角點的像素雜訊
    yaw_sigma_base: float = math.radians(1.5)
    dropout: float = 0.1
    obstacle_range_m: float = 1.2
    obstacle_rays: int = 21
    obstacle_sigma_m: float = 0.01


class MockTagCamera:
    """幾何合成的 AprilTag 觀測（`TagObservation.mock = True`）。"""

    def __init__(self, duck_map: DuckMap, config: MockCameraConfig | None = None, seed: int = 0):
        self.map = duck_map
        self.cfg = config or MockCameraConfig()
        self.rng = np.random.default_rng(seed)
        #: 額外的遮擋物（例如關著的門、臨時放的箱子），軸對齊長方形與高度。
        self.extra_boxes: list[tuple[tuple[float, float, float, float], float]] = []

    def _occluded(self, cam, tag_xy, tag_z: float) -> bool:
        boxes = [(s.rect, s.height_m) for s in self.map.structures] + self.extra_boxes
        for rect, height in boxes:
            t = segment_hits_rect(cam, tag_xy, rect)
            if t is None or t > 0.995:
                continue
            # 視線在這個位置的高度；比障礙物高就看得過去。
            z = CAM_HEIGHT_M + (tag_z - CAM_HEIGHT_M) * t
            if z <= height:
                return True
        return False

    def observe(self, true_pose: Pose2D, head_yaw: float = 0.0, head_pitch: float = 0.0) -> list[TagObservation]:
        c = self.cfg
        cam_dir = wrap(true_pose.yaw + head_yaw)
        cam = (true_pose.x + CAM_FORWARD_M * math.cos(true_pose.yaw), true_pose.y + CAM_FORWARD_M * math.sin(true_pose.yaw))
        out = []
        for tag in self.map.tags.values():
            dx, dy = tag.x - cam[0], tag.y - cam[1]
            rng_m = math.hypot(dx, dy)
            if not c.min_range_m <= rng_m <= c.max_range_m:
                continue
            bearing = wrap(math.atan2(dy, dx) - cam_dir)
            # 標籤整個要在畫面內：留半個標籤的角度。
            half = math.atan2(tag.size_m / 2, rng_m)
            if abs(bearing) + half > HFOV / 2:
                continue
            elev = math.atan2(tag.z - CAM_HEIGHT_M, rng_m) - head_pitch
            if abs(elev) + half > VFOV / 2:
                continue
            view = abs(wrap(math.atan2(-dy, -dx) - tag.yaw))  # 標籤法線與「標籤→鏡頭」的夾角
            if view > c.max_view_angle:
                continue
            px = FOCAL_PX * tag.size_m / rng_m * math.cos(view)
            if px < c.min_tag_px:
                continue
            if self._occluded(cam, (tag.x, tag.y), tag.z):
                continue
            if self.rng.random() < c.dropout:
                continue
            # 雜訊模型。
            s_bearing = c.px_sigma / FOCAL_PX
            s_range = rng_m**2 * c.px_sigma / (FOCAL_PX * tag.size_m)
            s_yaw = c.yaw_sigma_base * (1.0 + (rng_m / 1.0) ** 2) / max(math.cos(view), 0.4)
            r_n = rng_m + self.rng.normal(0, s_range)
            b_n = bearing + self.rng.normal(0, s_bearing)
            # 換到機身座標（鏡頭在機身前方 CAM_FORWARD_M，朝向 head_yaw）。
            bx = CAM_FORWARD_M + r_n * math.cos(head_yaw + b_n)
            by = r_n * math.sin(head_yaw + b_n)
            byaw = wrap(tag.yaw - true_pose.yaw + self.rng.normal(0, s_yaw))
            out.append(TagObservation(tag.id, bx, by, byaw, sigma_xy=math.hypot(s_range, rng_m * s_bearing) + 0.005, sigma_yaw=s_yaw, mock=True))
        return out

    def obstacles(self, true_pose: Pose2D, head_yaw: float = 0.0) -> list[tuple[float, float]]:
        """水平視野內的近距離障礙點（機身座標）。牆與地圖上的家具也會回傳，由導航自己對照地圖。"""
        c = self.cfg
        cam = (true_pose.x + CAM_FORWARD_M * math.cos(true_pose.yaw), true_pose.y + CAM_FORWARD_M * math.sin(true_pose.yaw))
        rects = [s.rect for s in self.map.structures if s.height_m > 0.05] + [r for r, h in self.extra_boxes if h > 0.05]
        pts = []
        for i in range(c.obstacle_rays):
            a = wrap(true_pose.yaw + head_yaw - HFOV / 2 + HFOV * i / (c.obstacle_rays - 1))
            end = (cam[0] + c.obstacle_range_m * math.cos(a), cam[1] + c.obstacle_range_m * math.sin(a))
            best = None
            for rect in rects:
                t = segment_hits_rect(cam, end, rect)
                if t is not None and (best is None or t < best):
                    best = t
            if best is not None:
                d = best * c.obstacle_range_m + self.rng.normal(0, c.obstacle_sigma_m)
                hx, hy = cam[0] + d * math.cos(a), cam[1] + d * math.sin(a)
                pts.append(to_body(true_pose, hx, hy))
        return pts


@dataclass
class HeadTagCameraConfig:
    """履帶第一階段的合成標籤鏡頭（`tagview.HeadCam` 的名目幾何，每眼 640×360）。誤差都是**假設值**。"""

    px_sigma: float = 0.7
    yaw_sigma_base: float = math.radians(2.0)
    dropout: float = 0.2
    #: 每趟固定不變的系統誤差（標準差）：焦距比例、鏡頭左右歪、上下角度
    focal_sigma: float = 0.02
    cam_yaw_sigma: float = math.radians(1.0)
    pitch_sigma_deg: float = 3.0
    #: 每次停車、每張標籤各抽一次的距離誤差（標準差，m）：同一次停車的影像錯得一樣，取中位數消不掉。0＝不加
    range_bias_sigma: float = 0.0
    #: 每次停車抬頭的角度誤差（標準差）：左右歪（rad），以及俯仰造成的距離誤差（m，同一次停車每張標籤一樣）。0＝不加
    stop_yaw_sigma: float = 0.0
    stop_range_sigma: float = 0.0


class HeadTagCamera:
    """**mock**：低頭、抬頭兩種姿勢都算得出來的標籤鏡頭。`duck_map` 是**真實**的標籤位置（可以和導航的地圖不同，模擬量錯）。"""

    def __init__(self, duck_map: DuckMap, seed: int = 0, config: HeadTagCameraConfig | None = None, cam: HeadCam = HeadCam()):
        self.map, self.cfg, self.cam = duck_map, config or HeadTagCameraConfig(), cam
        self.rng = np.random.default_rng(seed)
        self.focal = 1.0 + self.rng.normal(0, self.cfg.focal_sigma)
        self.cam_yaw = self.rng.normal(0, self.cfg.cam_yaw_sigma)
        self.pitch_err = self.rng.normal(0, self.cfg.pitch_sigma_deg)
        self.extra_boxes: list[tuple[tuple[float, float, float, float], float]] = []
        #: 認錯編號：{真的 id: 回報的 id}
        self.misread: dict[int, int] = {}
        self._bias_rng = np.random.default_rng(seed + 77)
        self._bias: dict[int, float] = {}
        self._bias_at: tuple[float, float] | None = None

    def observe(self, pose: Pose2D, pitch_deg: float) -> list[TagObservation]:
        c, cam = self.cfg, self.cam
        if self._bias_at is None or math.hypot(pose.x - self._bias_at[0], pose.y - self._bias_at[1]) > 0.05:
            self._bias, self._bias_at = {}, (pose.x, pose.y)
            self._stop_yaw, self._stop_range = (float(s * self._bias_rng.normal()) if s > 0 else 0.0 for s in (c.stop_yaw_sigma, c.stop_range_sigma))
        boxes = map_boxes(self.map) + self.extra_boxes
        cam_yaw = self.cam_yaw + self._stop_yaw
        look = Pose2D(pose.x, pose.y, pose.yaw + cam_yaw)
        out = []
        for tag in self.map.tags.values():
            s = tag_sight(tag, look, pitch_deg + self.pitch_err, cam, boxes)
            if not s.ok or self.rng.random() < c.dropout:
                continue
            bx, by = to_body(pose, tag.x, tag.y)
            r = s.range_m
            s_r = r**2 * c.px_sigma / (cam.focal_px * tag.size_m)
            s_b = c.px_sigma / cam.focal_px
            s_y = c.yaw_sigma_base * (1.0 + r**2) / max(math.cos(s.view_deg * DEG), 0.4)
            b = math.atan2(by, bx - cam.x_m) - cam_yaw + self.rng.normal(0, s_b)
            rn = r * self.focal + self.rng.normal(0, s_r) + self._stop_range
            if c.range_bias_sigma > 0:
                rn += self._bias.setdefault(tag.id, float(self._bias_rng.normal(0, c.range_bias_sigma)))
            out.append(TagObservation(self.misread.get(tag.id, tag.id), cam.x_m + rn * math.cos(b), rn * math.sin(b),
                                      wrap(tag.yaw - pose.yaw + self.rng.normal(0, s_y)),
                                      sigma_xy=math.hypot(s_r, r * s_b) + 0.005, sigma_yaw=s_y, mock=True))
        return out


class MockDockContact:
    """**mock 的充電訊號**：用真實位姿與充電座 CAD 的幾何容許量判斷「有沒有接上」。

    實機上「開始充電」只能來自電氣訊號（充電板或電流感測，ADR-0004 §3）。這裡沒有電，只能用幾何代替：

    1. 背後觸點面進到 V 形導引座開口（離停止面 `mouth_m`）的那一刻，記下左右偏差與偏航偏差。
       偏差在 CAD 算出的捕捉範圍內（±34 mm、±5°，`docs/validation/dock-cad-2026-11-13.md`）才算「被導引座接住」。
    2. 被接住之後，觸點面離停止面小於 `contact_m`（頂針開始接觸的 2.5 mm）就回報充電。

    **沒有模擬**：V 形座把鴨子推回中間的過程、頂針彈力、摩擦、鴨子被側推時的平衡。
    """

    def __init__(self, duck_map: DuckMap, base_to_contact_m: float, capture_lateral_m: float = 0.034, capture_yaw_rad: float = math.radians(5.0), mouth_m: float = 0.030, contact_m: float = 0.0025):
        self.dock = duck_map.dock
        self.k = base_to_contact_m
        self.capture_lateral_m = capture_lateral_m
        self.capture_yaw_rad = capture_yaw_rad
        self.mouth_m = mouth_m
        self.contact_m = contact_m
        self.reset()

    def reset(self) -> None:
        self.inside = False
        self.captured = False
        self.entries: list[dict] = []  # 每次進入開口時的偏差

    def gap_and_offsets(self, true_pose: Pose2D) -> tuple[float, float, float]:
        """（觸點面離停止面的距離, 左右偏差, 偏航偏差）。"""
        xd, yd = to_body(self.dock.pose, true_pose.x, true_pose.y)
        e = wrap(true_pose.yaw - self.dock.pose.yaw)
        # 觸點面中心在機身後方 k：考慮偏航後它在充電座座標的位置。
        cx = xd - self.k * math.cos(e)
        cy = yd - self.k * math.sin(e)
        return cx, cy, e

    def update(self, true_pose: Pose2D) -> bool:
        gap, lat, e = self.gap_and_offsets(true_pose)
        near_axis = abs(lat) < 0.15 and abs(e) < math.pi / 2
        if near_axis and gap <= self.mouth_m:
            if not self.inside:
                self.inside = True
                self.captured = abs(lat) <= self.capture_lateral_m and abs(e) <= self.capture_yaw_rad
                self.entries.append({"lateral_m": lat, "yaw_rad": e, "captured": self.captured})
        elif gap > self.mouth_m + 0.02:
            self.inside = False
            self.captured = False
        return bool(self.inside and self.captured and gap <= self.contact_m)


class MockFrontCamera:
    """照 `pose_of()` 給的真實位置與地圖座標的箱子算 `front_obstacles`（mock，不是雙目偵測）。

    看得到：機身 x 0.37～1.43（低頭 35°：車頭前 0.26～1.32 m），半寬從 0.24 m（近）線性到 0.40 m；
    截斷照 §8.1：走廊點優先、照 x 排、64 點；coverage 截在最近的走廊點。"""

    def __init__(self, pose_of, boxes=(), period=0.1, latency=0.06, with_seen=True, hole_boxes=()):
        self.pose_of, self.boxes, self.period, self.latency = pose_of, list(boxes), period, latency
        #: 平的、沒視差的區域（素色地墊、陰影；mock）：邊上給 hole 點，不擋視線、不算看過的地面
        self.hole_boxes = list(hole_boxes)
        self.with_seen = with_seen  # False：舊版感知，不給 seen
        self.latest = F.FrontLatest()
        self.last_cap = -1e9
        self.seq = 0
        self.mode = "ok"  # ok｜off（不送）｜或任一 reason（valid false）
        self.head = {"pitch_deg": -35.0, "yaw_deg": 0.0, "at_pose": True, "owner": "nav_look", "blocked": None}

    def pose(self):
        return self.pose_of()

    def message(self, t_cap):
        self.seq += 1
        base = {"v": 1, "type": "front_obstacles", "seq": self.seq, "t_capture": t_cap, "frame": "base", "head": self.head, "mock": True}
        if self.mode != "ok":
            return {**base, "valid": False, "reason": self.mode, "points": [], "point_src": [], "coverage": None, "seen": None}
        pose = self.pose()
        pts = []
        src = {}
        for x0, y0, x1, y1 in self.boxes + self.hole_boxes:
            kind = "hole" if (x0, y0, x1, y1) in self.hole_boxes and (x0, y0, x1, y1) not in self.boxes else "bump"
            nx, ny = max(2, math.ceil((x1 - x0) / 0.03)), max(2, math.ceil((y1 - y0) / 0.03))  # 每 3 cm 一點
            for px, py in ([(x0 + (x1 - x0) * i / nx, y) for i in range(nx + 1) for y in (y0, y1)]
                           + [(x, y0 + (y1 - y0) * i / ny) for i in range(ny + 1) for x in (x0, x1)]):
                bx, by = to_body(pose, px, py)
                hw = min(0.40, 0.24 + (bx - 0.37) * 0.16 / 0.4)
                if 0.37 <= bx <= 1.43 and abs(by) <= hw and not self._occluded(pose, bx, by):
                    q = (round(bx, 3), round(by, 3))
                    pts.append(q)
                    if src.get(q) != "bump":
                        src[q] = kind
        corr = sorted(p for p in pts if abs(p[1]) <= 0.16)
        rest = sorted(p for p in pts if abs(p[1]) > 0.16)
        keep = sorted((corr + rest)[:64])
        x_max = corr[0][0] if corr else 1.43
        dropped = sorted(set(pts) - set(keep))
        seen = self._seen(pose, dropped[0][0] if dropped else None) if self.with_seen else None
        return {**base, "valid": True, "reason": "ok", "points": [list(p) for p in keep], "point_src": [src[p] for p in keep],
                "coverage": {"x_min": 0.37, "x_max": max(0.37, x_max), "half_w": 0.16}, "seen": seen}

    def _occluded(self, pose, bx, by):
        """箱子邊上這一點被箱子自己（或別的箱子）擋住：從鏡頭看過去，到它之前就先穿過箱子（只看得到朝向鏡頭的那一面）。"""
        d = math.hypot(bx, by)
        k = max(0.0, (d - 0.02) / d)  # 往鏡頭拉 2 cm，避開點本身所在的邊
        return self._blocked(pose, bx * k, by * k)

    def _blocked(self, pose, bx, by):
        """地面這一點看不到：在箱子裡，或從鏡頭（機身原點）看過去被箱子擋住。"""
        n = max(1, int(math.hypot(bx, by) / 0.02))
        ex, ey = to_map(pose, bx, by)
        ax, ay = pose.x, pose.y
        lx, hx, ly, hy = min(ax, ex), max(ax, ex), min(ay, ey), max(ay, ey)
        near = [b for b in self.boxes if b[0] <= hx and b[2] >= lx and b[1] <= hy and b[3] >= ly]  # 其他的不可能擋到
        if not near:
            return False
        dx, dy = (ex - ax) / n, (ey - ay) / n
        for i in range(1, n + 1):
            mx, my = ax + dx * i, ay + dy * i
            for x0, y0, x1, y1 in near:
                if x0 <= mx <= x1 and y0 <= my <= y1:
                    return True
        return False

    def _in_hole(self, pose, bx, by):
        mx, my = to_map(pose, bx, by)
        return any(x0 <= mx <= x1 and y0 <= my <= y1 for x0, y0, x1, y1 in self.hole_boxes)

    def _seen(self, pose, cut_x):
        """§8.2 的 seen：每 5 cm 一列，從中線往兩側連續看到地面的範圍；中線看不到就不給那一列；截斷時只留到第一個被丟掉的點之前。"""
        out = []
        x = 0.35
        while x < 1.40 - 1e-9:
            xc = x + 0.025
            hw = min(0.40, 0.24 + (xc - 0.37) * 0.16 / 0.4)
            if xc >= 0.37 and (cut_x is None or x + 0.05 <= cut_x) and not self._blocked(pose, xc, 0.0) and not self._in_hole(pose, xc, 0.0):
                side = []
                for sgn in (-1, 1):
                    y = 0.0
                    while (abs(y) + 0.02 <= hw + 1e-9 and not self._blocked(pose, xc, y + sgn * 0.02)
                           and not self._in_hole(pose, xc, y + sgn * 0.02)):
                        y += sgn * 0.02
                    side.append(round(y, 3))
                out.append([round(x, 3), side[0], side[1]])
            x += 0.05
        return out

    def poll(self, now):
        if self.mode != "off" and now - self.last_cap >= self.period:
            self.last_cap = now
            self.latest.offer(F.parse_message(json.loads(json.dumps(self.message(now - self.latency)))), now)
        return self.latest.current(now)
