"""頭上的鏡頭看不看得到牆上的標籤：純幾何（針孔投影），全部是**名目值，沒有實機量過**。

兩個姿勢（ADR-0029 §2.1、ADR-0031；`head_pitch` 往上為正）：

- 看路（移動時）：脖子 0°、頭 −38°，鏡頭名目往下 35°。所以頭 0° 時鏡頭名目是往上 3°（`CAM_OFFSET_DEG`）。
- 對話姿勢（停下、放開看路之後）：脖子 5°、頭設定 20° 但被範圍夾在 17.2°，鏡頭約往上 25°。**不是平視。**

鏡頭：每眼 640×360、水平視角 65°（名目）、離地 0.36 m、機身原點前方 0.11 m（和 perception 的 `synthetic_floor` 同一組名目值）。
沒算的：鏡頭畸變、頭抬起時鏡頭位置的移動（幾公分）、重力下垂、光線與動態模糊。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .geometry import Pose2D, segment_hits_rect, to_body, wrap
from .mapfile import DuckMap, Tag

DEG = math.pi / 180.0
CAM_OFFSET_DEG = 3.0
LOOK_DOWN_DEG = -38.0 + CAM_OFFSET_DEG  # −35
HEAD_UP_DEG = 5.0 + 17.2 + CAM_OFFSET_DEG  # 約 +25
DOCK_LOOK_DEG = 0.0 - 10.0 + CAM_OFFSET_DEG  # −7；座前看椅背高度的標籤（名目角度，沒有實機量測；實際角度只在 duckd 定）


@dataclass(frozen=True)
class HeadCam:
    width_px: int = 640
    height_px: int = 360
    hfov_deg: float = 65.0
    z_m: float = 0.36
    x_m: float = 0.11
    #: 標籤的水平邊長小於這個像素數就當成認不出來（假設值，沒有拿真的偵測器量過）
    min_tag_px: float = 30.0
    #: 標籤法線和視線的夾角上限（假設值）
    max_view_deg: float = 60.0

    @property
    def focal_px(self) -> float:
        return (self.width_px / 2) / math.tan(self.hfov_deg * DEG / 2)

    def project(self, fwd: float, left: float, up: float, pitch: float) -> tuple[float, float] | None:
        """點（鏡頭位置為原點、水平座標）→ 像素（右、下，畫面中心為原點）；在鏡頭後面回 None。`pitch` 往上為正（rad）。"""
        c, s = math.cos(pitch), math.sin(pitch)
        depth = c * fwd + s * up
        if depth <= 0.02:
            return None
        return (-left * self.focal_px / depth, -(-s * fwd + c * up) * self.focal_px / depth)


@dataclass(frozen=True)
class TagSight:
    ok: bool
    why: str  # ok | behind | oblique | frame | small | occluded
    range_m: float = 0.0
    view_deg: float = 0.0
    px: float = 0.0


def tag_sight(tag: Tag, pose: Pose2D, pitch_deg: float, cam: HeadCam = HeadCam(), boxes=(), margin_px: float = 0.0) -> TagSight:
    """車在 `pose`（頭朝正前）、鏡頭俯仰 `pitch_deg` 時看不看得到整張標籤。`boxes`：[(rect, 高度)] 遮擋物。
    `margin_px`：四個角離畫面邊緣至少這麼遠（規劃用，留位置與角度誤差的餘裕）。"""
    c, s = math.cos(pose.yaw), math.sin(pose.yaw)
    cx, cy = pose.x + cam.x_m * c, pose.y + cam.x_m * s
    dx, dy = tag.x - cx, tag.y - cy
    rng = math.hypot(dx, dy)
    view = abs(wrap(math.atan2(-dy, -dx) - tag.yaw)) / DEG
    if view > cam.max_view_deg:
        return TagSight(False, "oblique", rng, view)
    h = tag.size_m / 2
    ex, ey = -math.sin(tag.yaw), math.cos(tag.yaw)  # 標籤面的水平方向
    at = Pose2D(cx, cy, pose.yaw)
    uv = []
    for a in (-h, h):
        for b in (-h, h):
            f, le = to_body(at, tag.x + a * ex, tag.y + a * ey)
            p = cam.project(f, le, tag.z + b - cam.z_m, pitch_deg * DEG)
            if p is None:
                return TagSight(False, "behind", rng, view)
            uv.append(p)
    px = min(math.dist(uv[0], uv[2]), math.dist(uv[1], uv[3]))
    if any(abs(u) > cam.width_px / 2 - margin_px or abs(v) > cam.height_px / 2 - margin_px for u, v in uv):
        return TagSight(False, "frame", rng, view, px)
    if px < cam.min_tag_px:
        return TagSight(False, "small", rng, view, px)
    for rect, height in boxes:
        t = segment_hits_rect((cx, cy), (tag.x, tag.y), rect)
        if t is not None and t <= 0.995 and cam.z_m + (tag.z - cam.z_m) * t <= height:
            return TagSight(False, "occluded", rng, view, px)
    return TagSight(True, "ok", rng, view, px)


def map_boxes(duck_map: DuckMap) -> list:
    return [(s.rect, s.height_m) for s in duck_map.structures]


def facing(pose: Pose2D, tag: Tag) -> float:
    """在原地轉到正對標籤中心的航向。"""
    return math.atan2(tag.y - pose.y, tag.x - pose.x)


def visible_range(size_m: float, z_m: float, pitch_deg: float, view_deg: float = 0.0, cam: HeadCam = HeadCam(),
                  step: float = 0.02, max_m: float = 6.0) -> tuple[float, float] | None:
    """正對著標籤（標籤面斜 `view_deg`）時，看得到的距離範圍（鏡頭到牆，m）；看不到是 None。"""
    ok = []
    for i in range(1, int(max_m / step) + 1):
        d = i * step
        t = Tag(0, size_m, cam.x_m + d, 0.0, z_m, math.pi - view_deg * DEG)
        if tag_sight(t, Pose2D(0.0, 0.0, 0.0), pitch_deg, cam).ok:
            ok.append(d)
    return (round(ok[0], 2), round(ok[-1], 2)) if ok else None
