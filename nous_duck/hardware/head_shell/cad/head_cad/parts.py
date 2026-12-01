"""新頭殼的零件（上游頭殼列印座標，mm）。

列印件：
- `head_body`        外殼本體（側牆＋頭頂＋底部 8 個螺柱＋吊住側擺舵機座的方柱）。PLA。
- `head_front_panel` 前面板：兩個眼孔、兩個鏡孔、指示燈孔；內側有眼睛定位環、夾環螺柱、鏡頭壓條螺柱、線束綁點。PLA。
- `head_rear_hatch`  後艙蓋：喇叭出音孔、實體隱私開關孔、喇叭托螺柱。PLA。
- `eye_clamp`        眼睛夾環（印 2 個）。TPU。
- `cam_clamp`        鏡頭壓條。TPU。
- `mic_pad`          麥克風陣列隔振墊（印 4 個）。TPU。
- `spk_cradle`       喇叭托。TPU。

插件（TPU 那幾件）的尺寸跟元件直接有關，元件還沒量（README §5），量完改 `params.py` 重印插件即可。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from manifold3d import CrossSection, JoinType, Manifold

from . import params as P
from .geom import box, cyl, slot, union_all, subtract_all
from .upstream import load, sheet_outline

BIG = 400.0


@dataclass
class Part:
    key: str
    solid: Manifold  # 頭殼座標
    material: str  # "PLA" / "TPU"
    qty: int = 1
    #: 頭殼座標 → 列印方向的旋轉（度，manifold rotate 的 [x, y, z]）
    print_rot: tuple[float, float, float] = (0.0, 0.0, 0.0)
    note: str = ""
    tags: list[str] = field(default_factory=list)

    def printable(self) -> Manifold:
        m = self.solid.rotate(list(self.print_rot))
        x0, y0, z0, x1, y1, z1 = m.bounding_box()
        return m.translate([-(x0 + x1) / 2, -(y0 + y1) / 2, -z0])


# ------------------------------------------------------------------ 輪廓
def outer_cs() -> CrossSection:
    return sheet_outline().offset(P.SHELL_OFFSET, JoinType.Round, circular_segments=48)


def inner_cs() -> CrossSection:
    """外殼內輪廓：兩側牆厚 WALL；前後兩端（反正會切掉換成面板）只留 END_WALL，切完不會在面板後面留一層薄牆。"""
    sides = outer_cs().offset(-P.WALL, JoinType.Round, circular_segments=48)
    ends = outer_cs().offset(-P.END_WALL, JoinType.Round, circular_segments=48)
    band = CrossSection.square([BIG, 2 * BIG]).translate([P.FRONT_X - P.FLANGE_D - 4.0, -BIG]) + CrossSection.square([BIG, 2 * BIG]).translate([P.REAR_X + P.FLANGE_D + 4.0 - BIG, -BIG])
    return (sides + (ends ^ band)).simplify(0.02)


def _prism(cs: CrossSection, z0: float, z1: float) -> Manifold:
    return cs.extrude(z1 - z0).translate([0, 0, z0])


def y_half_width(cs: CrossSection, x: float) -> float:
    """輪廓在 x 這條線上的 y 半寬（取兩側較窄的那邊）。"""
    ys = []
    for poly in cs.to_polygons():
        p = np.asarray(poly)
        q = np.roll(p, -1, axis=0)
        for a, b in zip(p, q):
            if (a[0] - x) * (b[0] - x) <= 0 and a[0] != b[0]:
                t = (x - a[0]) / (b[0] - a[0])
                ys.append(a[1] + t * (b[1] - a[1]))
    return float(min(max(ys), -min(ys)))


def _nearest_on_boundary(cs: CrossSection, pt: tuple[float, float]) -> np.ndarray:
    """輪廓上離 pt 最近的點；只找側牆（前後兩面是可拆的面板，不能把肋接過去）。"""
    best, bd = None, 1e9
    for poly in cs.to_polygons():
        p = np.asarray(poly)
        q = np.roll(p, -1, axis=0)
        for a, b in zip(p, q):
            ab = b - a
            t = np.clip(np.dot(np.asarray(pt) - a, ab) / max(np.dot(ab, ab), 1e-12), 0, 1)
            c = a + t * ab
            if not (P.REAR_X + 6.0 < c[0] < P.FRONT_X - 12.0):
                continue
            d = np.linalg.norm(c - pt)
            if d < bd:
                best, bd = c, d
    return best


# ------------------------------------------------------------------ 共用位置
def front_screw_y() -> float:
    return y_half_width(inner_cs(), P.FRONT_X - P.FLANGE_D / 2) - P.FLANGE_W / 2


def rear_screw_y() -> float:
    return y_half_width(inner_cs(), P.REAR_X + P.FLANGE_D / 2) - P.FLANGE_W / 2


def front_half_width() -> float:
    return y_half_width(outer_cs(), P.FRONT_X)


def rear_half_width() -> float:
    return y_half_width(outer_cs(), P.REAR_X)


def eye_centers() -> list[tuple[float, float]]:
    return [(P.EYE_Y, P.EYE_Z), (-P.EYE_Y, P.EYE_Z)]


def lens_centers() -> list[tuple[float, float]]:
    return [(P.CAM_BASELINE / 2, P.CAM_Z), (-P.CAM_BASELINE / 2, P.CAM_Z)]


def mic_pad_xy() -> list[tuple[float, float]]:
    return [
        (P.MIC_X + P.MIC_PAD_R * math.cos(math.radians(a)), P.MIC_Y + P.MIC_PAD_R * math.sin(math.radians(a)))
        for a in (45, 135, 225, 315)
    ]


def spk_boss_yz() -> list[tuple[float, float]]:
    r = P.SPK_D / 2 + P.SPK_CRADLE_SLOP / 2 + P.SPK_CRADLE_WALL + 4.0
    return [(P.SPK_Y + r, P.SPK_Z), (P.SPK_Y - r, P.SPK_Z)]


# ------------------------------------------------------------------ 外殼本體
def _frame(x0: float, x1: float, screw_zs: tuple[float, ...]) -> Manifold:
    """前／後開口內側的螺絲條：兩顆螺絲之間連成一整條、貼著兩側牆（不做整圈框，省重量）。

    外殼頭頂朝下印，螺絲塊上方（頭殼座標）做成 45° 斜面，不用開支撐。
    """
    inner = _prism(inner_cs(), P.SHEET_Z1, P.ROOF_IN + 0.01)
    hw = y_half_width(inner_cs(), (x0 + x1) / 2)
    blocks = []
    # 同一側的螺絲塊連成一整條（2026-11-30 使用者：連起來讓面板邊緣更強）
    for za, zb in [(min(screw_zs) - P.SCREW_BLOCK_H / 2, max(screw_zs) + P.SCREW_BLOCK_H / 2)]:
        for s in (1, -1):
            ya, yb = sorted((s * (hw - P.FLANGE_W), s * (hw + 5.0)))
            yc, yd = sorted((s * (hw - 0.5), s * (hw + 5.0)))
            blk = box(x0, x1, ya, yb, za, zb)
            taper = Manifold.batch_hull([box(x0, x1, ya, yb, zb - 0.01, zb), box(x0, x1, yc, yd, zb, zb + P.FLANGE_W)])
            blocks.append(blk + taper)
    return union_all(blocks) ^ inner


def _bottom_boss(bx: float, by: float) -> Manifold:
    """底部螺柱＋連到牆的肋。外殼頭頂朝下印，所以螺柱上方（頭殼座標）加 45° 斜撐，不用開支撐。"""
    wall_pt = _nearest_on_boundary(inner_cs(), (bx, by))
    d = wall_pt - np.array([bx, by])
    dist = float(np.linalg.norm(d))
    wall_pt = wall_pt + d / max(dist, 1e-9) * 1.0  # 伸進牆 1 mm
    z0, z1 = P.SHEET_Z1 + 0.05, P.BOSS_TOP
    r = P.BOSS_OD / 2
    post = cyl("z", (bx, by, 0), r, z0, z1)
    rib = Manifold.batch_hull([cyl("z", (bx, by, 0), 1.2, z0, z1), cyl("z", (wall_pt[0], wall_pt[1], 0), 1.2, z0, z1)])
    # 肋從螺柱外緣一路往上接到頭頂（2026-11-30 使用者：沿著螺絲孔往上延伸當補強，不另外加肋片）
    start = np.array([bx, by]) + d / max(dist, 1e-9) * (r - 1.0)
    rib += Manifold.batch_hull(
        [cyl("z", (start[0], start[1], 0), P.RIB_T / 2, z0, P.ROOF_IN + 0.01), cyl("z", (wall_pt[0], wall_pt[1], 0), P.RIB_T / 2, z0, P.ROOF_IN + 0.01)]
    )
    gusset = Manifold.batch_hull(
        [
            cyl("z", (bx, by, 0), r, z1 - 0.01, z1),
            cyl("z", (wall_pt[0], wall_pt[1], 0), 1.2, z1, z1 + dist + r + 1.0),
        ]
    )
    return post + rib + gusset


def _bottom_boss_holes(bx: float, by: float) -> list[Manifold]:
    return [
        cyl("z", (bx, by, 0), P.BOSS_HOLE_BIG_D / 2, P.SHEET_Z1 - 0.1, P.BOSS_HOLE_BIG_TOP),
        cyl("z", (bx, by, 0), P.BOSS_HOLE_D / 2, P.SHEET_Z1 - 0.1, P.BOSS_TOP - 1.0),
    ]


def _side_wall_at(x: float, side: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """內輪廓在 x 這條線、某一側（+1 左、−1 右）的牆點、沿牆方向（單位向量）、往內的法向。"""
    best = None
    for poly in inner_cs().to_polygons():
        p = np.asarray(poly)
        q = np.roll(p, -1, axis=0)
        for a, b in zip(p, q):
            if (a[0] - x) * (b[0] - x) <= 0 and a[0] != b[0]:
                t = (x - a[0]) / (b[0] - a[0])
                pt = a + t * (b - a)
                if pt[1] * side > 0 and (best is None or abs(pt[1]) > abs(best[0][1])):
                    best = (pt, (b - a) / np.linalg.norm(b - a))
    pt, tan = best
    n = np.array([-tan[1], tan[0]])
    if np.dot(n, -pt) < 0:  # 指向頭殼中心
        n = -n
    return pt, tan, n


def _hanger() -> Manifold:
    x0, x1, y0, y1, z0, z1 = P.HANGER_COPY
    copy = load("head") ^ box(x0, x1, y0, y1, z0, z1)
    cx0, cx1, cy0, cy1 = P.HANGER_COL
    t = P.HANGER_COL_T
    za, zb = P.HANGER_PLATE_TOP - 0.5, P.ROOF_IN + 0.5
    col = box(cx0, cx1, cy0, cy1, za, zb) - box(cx0 + t, cx1 - t, cy0 + t, cy1 - t, za - 1, zb + 1)
    wz0, wz1 = P.HANGER_PLATE_TOP + 4, P.ROOF_IN - 4
    windows = [
        box(cx0 + 8, cx1 - 8, cy0 - 1, cy1 + 1, wz0, wz1),
        box(cx0 - 1, cx1 + 1, cy0 + 8, cy1 - 8, wz0, wz1),
    ]
    return copy + subtract_all(col, windows)


def _roll_bearing_seat() -> Manifold:
    """側擺轉軸後端的軸承座：上游那一塊原樣複製（孔徑、位置不變），上面接一片開窗的板到新頭頂。"""
    x0, x1, y0, y1, z0, z1 = P.ROLL_SEAT_COPY
    copy = load("head") ^ box(x0, x1, y0, y1, z0, z1)
    cx0, cx1, cy0, cy1 = P.ROLL_SEAT_COL
    plate = box(cx0, cx1, cy0, cy1, z1 - 2.0, P.ROOF_IN + 0.5)
    hw, wz0, top_gap = P.ROLL_SEAT_WINDOW
    plate -= box(cx0 - 1, cx1 + 1, -hw, hw, wz0, P.ROOF_IN - top_gap)
    # 板不能蓋到軸承孔上（孔頂 z ≈ 145）
    ay, az = P.ROLL_AXIS_YZ
    plate -= cyl("x", (0, ay, az), 16.5, cx0 - 1, cx1 + 1)
    return copy + plate


def build_body() -> Manifold:
    body = _prism(outer_cs(), P.SHEET_Z0, P.Z_TOP)
    body -= _prism(sheet_outline().offset(P.SHEET_CLEAR, JoinType.Round, circular_segments=48), P.SHEET_Z0 - 1, P.SHEET_Z1 + 0.05)
    body -= _prism(inner_cs(), P.SHEET_Z1 - 0.01, P.ROOF_IN)
    body += _frame(P.FRONT_X - P.FLANGE_D, P.FRONT_X, P.PANEL_SCREW_Z)
    body += _frame(P.REAR_X, P.REAR_X + P.FLANGE_D, P.HATCH_SCREW_Z)
    body += union_all([_bottom_boss(x, y) for x, y in P.BOTTOM_BOSSES])
    body += _hanger()
    body += _roll_bearing_seat()
    # 前後切平（前面板、後艙蓋另外印）
    body -= box(P.FRONT_X, BIG, -BIG, BIG, -BIG, BIG)
    body -= box(-BIG, P.REAR_X, -BIG, BIG, -BIG, BIG)

    cut: list[Manifold] = []
    for x, y in P.BOTTOM_BOSSES:
        cut += _bottom_boss_holes(x, y)
    fy, ry = front_screw_y(), rear_screw_y()
    for s in (1, -1):
        for z in P.PANEL_SCREW_Z:
            cut.append(cyl("x", (0, s * fy, z), P.INSERT_HOLE_D / 2, P.FRONT_X - P.INSERT_HOLE_DEPTH, P.FRONT_X + 1))
        for z in P.HATCH_SCREW_Z:
            cut.append(cyl("x", (0, s * ry, z), P.INSERT_HOLE_D / 2, P.REAR_X - 1, P.REAR_X + P.INSERT_HOLE_DEPTH))
    # 頭頂：麥克風墊的定位凹槽、出線孔
    for x, y in mic_pad_xy():
        cut.append(cyl("z", (x, y, 0), P.MIC_PAD_D / 2 + 0.2, P.Z_TOP - P.MIC_PAD_RECESS, P.Z_TOP + 1))
    sx0, sx1, sy0, sy1 = P.MIC_CABLE_SLOT
    cut.append(box(sx0, sx1, sy0, sy1, P.ROOF_IN - 1, P.Z_TOP + 1))
    body = subtract_all(body, cut)
    # 布林運算偶爾留下體積為 0 的碎片（螺絲塊斜面和螺柱斜撐相切處），丟掉
    return Manifold.compose([m for m in body.decompose() if m.volume() > 1.0])


# ------------------------------------------------------------------ 前面板
def _rounded_yz_plate(x0: float, x1: float, hw: float, z0: float, z1: float, r: float = 3.0) -> Manifold:
    cs = CrossSection.square([2 * hw, z1 - z0]).translate([-hw, z0])
    cs = cs.offset(-r, JoinType.Miter).offset(r, JoinType.Round, circular_segments=32)
    m = cs.extrude(x1 - x0)  # 平面座標 (y, z)、沿 Z' 擠出 x
    t = np.array([[0, 0, 1, 0], [1, 0, 0, 0], [0, 1, 0, 0]], dtype=float)
    return m.transform(t).translate([x0, 0, 0])


def _ring_x(y: float, z: float, r_in: float, r_out: float, x0: float, x1: float, gap_deg: float = 0.0) -> Manifold:
    ring = cyl("x", (0, y, z), r_out, x0, x1) - cyl("x", (0, y, z), r_in, x0 - 1, x1 + 1)
    if gap_deg > 0:
        # 下方（−z）開一個扇形缺口
        h = r_out + 2
        half = math.radians(gap_deg / 2)
        pts = [(y, z), (y + h * math.tan(half) * 2, z - h * 2), (y - h * math.tan(half) * 2, z - h * 2)]
        from .geom import extrude_yz

        ring -= extrude_yz(pts, x0 - 1, x1 + 1)
    return ring


def build_front_panel() -> Manifold:
    x0, x1 = P.FRONT_X, P.FRONT_X + P.PANEL_T
    hw = front_half_width()
    panel = _rounded_yz_plate(x0, x1, hw, P.SHEET_Z0, P.Z_TOP)

    adds: list[Manifold] = []
    cuts: list[Manifold] = []
    for (y, z) in eye_centers():
        r_in = P.EYE_MOD_D / 2 + 0.3
        adds.append(_ring_x(y, z, r_in, r_in + P.EYE_RING_WALL, x0 - P.EYE_RING_H, x0 + 0.01, P.EYE_TAB_GAP_DEG))
        for dy in (P.EYE_CLAMP_R, -P.EYE_CLAMP_R):
            adds.append(cyl("x", (0, y + dy, z), 3.5, x0 - P.EYE_MOD_T, x0 + 0.01))
            cuts.append(cyl("x", (0, y + dy, z), P.EYE_CLAMP_SCREW_D / 2, x0 - P.EYE_MOD_T - 1, x0 + 1.5))
        # 眼孔：往外擴的錐孔，斜看到 EYE_VIEW_DEG 狀態環也不被孔壁擋
        cuts.append(cyl("x", (0, y, z), P.EYE_HOLE_D / 2, x0 - 1, x0 + 0.01))
        r1 = P.EYE_HOLE_D / 2 + P.PANEL_T * math.tan(math.radians(P.EYE_VIEW_DEG))
        cuts.append(Manifold.cylinder(P.PANEL_T + 0.02, P.EYE_HOLE_D / 2, r1, 128).rotate([0, 90, 0]).translate([x0 - 0.01, y, z]))
        # 線束綁點：排針座往兩眼中間 1.5 cm
        ty = y - math.copysign(P.TIE_ANCHOR_DY, y)
        tz = z - P.EYE_MOD_D / 2 - 1.0
        adds.append(box(x0 - 5.0, x0 + 0.01, ty - 2.0, ty + 2.0, tz - 4.5, tz + 4.5))
        cuts.append(box(x0 - 4.0, x0 - 1.6, ty - 3.0, ty + 3.0, tz - 2.0, tz + 2.0))
    # 鏡孔（左右長槽，容許基線誤差）、指示燈孔
    r = (P.CAM_LENS_D + P.CAM_HOLE_PAD) / 2
    for (y, z) in lens_centers():
        cuts.append(slot("x", (0, y - P.CAM_LENS_SLOP / 2, z), (0, y + P.CAM_LENS_SLOP / 2, z), r, x0 - 1, x1 + 1))
    cuts.append(cyl("x", (0, P.LED_Y, P.LED_Z), P.LED_HOLE_D / 2, x0 - 1, x1 + 1))
    # 鏡頭壓條螺柱
    cam_h = P.CAM_BOARD_T + P.CAM_BACK_H
    for s in (1, -1):
        adds.append(cyl("x", (0, s * P.CAM_CLAMP_Y, P.CAM_Z), 3.5, x0 - cam_h, x0 + 0.01))
        cuts.append(cyl("x", (0, s * P.CAM_CLAMP_Y, P.CAM_Z), P.EYE_CLAMP_SCREW_D / 2, x0 - cam_h - 1, x0 + 1.5))
    # 鎖到外殼的 4 顆 M3 沉頭
    fy = front_screw_y()
    for s in (1, -1):
        for z in P.PANEL_SCREW_Z:
            cuts.append(cyl("x", (0, s * fy, z), P.SCREW_CLEAR_D / 2, x0 - 1, x1 + 1))
            cuts.append(Manifold.cylinder(1.51, P.SCREW_CLEAR_D / 2, P.CSK_D / 2, 48).rotate([0, 90, 0]).translate([x1 - 1.5, s * fy, z]))
    return subtract_all(panel + union_all(adds), cuts)


# ------------------------------------------------------------------ 後艙蓋
def grille_points() -> list[tuple[float, float]]:
    pts = []
    pitch = P.SPK_GRILLE_PITCH
    rows = int(P.SPK_GRILLE_R / (pitch * 0.866)) + 1
    for i in range(-rows, rows + 1):
        zz = i * pitch * 0.866
        off = (pitch / 2) if i % 2 else 0.0
        for j in range(-rows - 1, rows + 2):
            yy = j * pitch + off
            if math.hypot(yy, zz) <= P.SPK_GRILLE_R - P.SPK_GRILLE_HOLE_D / 2:
                pts.append((P.SPK_Y + yy, P.SPK_Z + zz))
    return pts


def build_rear_hatch() -> Manifold:
    x1, x0 = P.REAR_X, P.REAR_X - P.HATCH_T
    hw = rear_half_width()
    hatch = _rounded_yz_plate(x0, x1, hw, P.SHEET_Z0, P.Z_TOP)
    adds, cuts = [], []
    for y, z in grille_points():
        cuts.append(cyl("x", (0, y, z), P.SPK_GRILLE_HOLE_D / 2, x0 - 1, x1 + 1, seg=16))
    cuts.append(cyl("x", (0, P.SWITCH_Y, P.SWITCH_Z), P.SWITCH_HOLE_D / 2, x0 - 1, x1 + 1))
    cuts.append(cyl("x", (0, P.SWITCH_Y, P.SWITCH_Z), P.SWITCH_RECESS_D / 2, x0 - 1, x0 + P.SWITCH_RECESS_DEPTH))
    for y, z in spk_boss_yz():
        adds.append(cyl("x", (0, y, z), 3.5, x1 - 0.01, x1 + 8.0))
        cuts.append(cyl("x", (0, y, z), P.EYE_CLAMP_SCREW_D / 2, x1 - 1.5, x1 + 9.0))
    ry = rear_screw_y()
    for s in (1, -1):
        for z in P.HATCH_SCREW_Z:
            cuts.append(cyl("x", (0, s * ry, z), P.SCREW_CLEAR_D / 2, x0 - 1, x1 + 1))
            cuts.append(Manifold.cylinder(1.51, P.CSK_D / 2, P.SCREW_CLEAR_D / 2, 48).rotate([0, 90, 0]).translate([x0 - 0.01, s * ry, z]))
    return subtract_all(hatch + union_all(adds), cuts)


# ------------------------------------------------------------------ TPU 插件
def build_eye_clamp(y: float, z: float) -> Manifold:
    x1 = P.FRONT_X - P.EYE_MOD_T
    x0 = x1 - P.EYE_CLAMP_T
    ring = _ring_x(y, z, P.EYE_CLAMP_ID / 2, P.EYE_CLAMP_OD / 2, x0, x1, P.EYE_TAB_GAP_DEG)
    ears = Manifold.batch_hull([cyl("x", (0, y + P.EYE_CLAMP_R, z), 3.5, x0, x1), cyl("x", (0, y - P.EYE_CLAMP_R, z), 3.5, x0, x1)])
    ears -= cyl("x", (0, y, z), P.EYE_CLAMP_ID / 2, x0 - 1, x1 + 1)
    holes = [cyl("x", (0, y + s * P.EYE_CLAMP_R, z), 1.45, x0 - 1, x1 + 1) for s in (1, -1)]
    return subtract_all(ring + ears, holes)


def build_cam_clamp() -> Manifold:
    """TPU 壓條：直接壓在鏡頭板背面最高的零件上（高度 CAM_BACK_H，待量）。"""
    x1 = P.FRONT_X - P.CAM_BOARD_T - P.CAM_BACK_H
    x0 = x1 - 3.0
    hy = P.CAM_CLAMP_Y + 4.5
    bar = box(x0, x1, -hy, hy, P.CAM_Z - P.CAM_CLAMP_H / 2, P.CAM_Z + P.CAM_CLAMP_H / 2)
    holes = [cyl("x", (0, s * P.CAM_CLAMP_Y, P.CAM_Z), 1.45, x0 - 1, x1 + 1) for s in (1, -1)]
    return subtract_all(bar, holes)


def build_mic_pad(x: float, y: float) -> Manifold:
    z0 = P.Z_TOP - P.MIC_PAD_RECESS
    return cyl("z", (x, y, 0), P.MIC_PAD_D / 2, z0, z0 + P.MIC_PAD_H)


def build_spk_cradle() -> Manifold:
    """TPU 喇叭托：喇叭前緣直接頂著後艙蓋，托住喇叭身體前段；耳朵鎖在後艙蓋的兩個螺柱頂上。"""
    x0 = P.REAR_X + 8.0
    x1 = x0 + P.SPK_CRADLE_DEPTH
    r_in = P.SPK_D / 2 + P.SPK_CRADLE_SLOP / 2
    cup = cyl("x", (0, P.SPK_Y, P.SPK_Z), r_in + P.SPK_CRADLE_WALL, x0, x1) - cyl("x", (0, P.SPK_Y, P.SPK_Z), r_in, x0 - 1, x1 + 1)
    ex0, ex1 = x0, x0 + 3.0
    (ya, za), (yb, zb) = spk_boss_yz()
    ears = Manifold.batch_hull([cyl("x", (0, ya, za), 3.5, ex0, ex1), cyl("x", (0, yb, zb), 3.5, ex0, ex1)])
    ears -= cyl("x", (0, P.SPK_Y, P.SPK_Z), r_in, ex0 - 1, ex1 + 1)
    holes = [cyl("x", (0, y, z), 1.45, ex0 - 1, ex1 + 1) for y, z in spk_boss_yz()]
    return subtract_all(cup + ears, holes)


# ------------------------------------------------------------------ 全部
#: 前面板、後艙蓋、TPU 插件在頭殼座標是「立著」的，印的時候外面朝下平放
FACE_DOWN_FRONT = (0.0, 90.0, 0.0)  # +x（外面）→ −z
FACE_DOWN_REAR = (0.0, -90.0, 0.0)  # −x（外面）→ −z
ROOF_DOWN = (180.0, 0.0, 0.0)  # 外殼本體頭頂朝下


def build_all() -> list[Part]:
    (ly, lz), (ry_, rz) = eye_centers()
    px, py = mic_pad_xy()[0]
    return [
        Part("head_body", build_body(), "PLA", 1, ROOF_DOWN, "頭頂朝下印；吊座內的平板要開支撐或靠橋接"),
        Part("head_front_panel", build_front_panel(), "PLA", 1, FACE_DOWN_FRONT, "外面朝下印"),
        Part("head_rear_hatch", build_rear_hatch(), "PLA", 1, FACE_DOWN_REAR, "外面朝下印"),
        Part("eye_clamp", build_eye_clamp(ly, lz), "TPU", 2, FACE_DOWN_REAR, "印 2 個；左右通用"),
        Part("cam_clamp", build_cam_clamp(), "TPU", 1, FACE_DOWN_REAR),
        Part("mic_pad", build_mic_pad(px, py), "TPU", 4, (0.0, 0.0, 0.0), "印 4 個"),
        Part("spk_cradle", build_spk_cradle(), "TPU", 1, FACE_DOWN_REAR, "耳朵那面朝下"),
    ]
