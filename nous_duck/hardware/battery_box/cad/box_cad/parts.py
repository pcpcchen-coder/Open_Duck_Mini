"""新電池盒的零件（上游 body_back 列印座標，mm）。

- `battery_box`：電池盒本體。前面鎖機身（6 顆，沿用上游孔位）；前段讓開 Pi 4；後段是電池匣的導槽；
  最後面是充電座的觸點面（和已印好的充電座對位）；Pi 下方的「屁股」放保護板、充電板、開關。PLA。
- `battery_sled`：抽屜式電池匣（兩個 21700 電池座並排貼在上面），從頂蓋口直直插下去、往上抽出。PLA。
- `battery_lid`：頂蓋，2 顆 M3 沉頭鎖在盒頂，底下的凸塊壓住電池匣。PLA。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from manifold3d import CrossSection, JoinType, Manifold

from . import params as P
from .geom import box, cyl, union_all, subtract_all

BIG = 400.0


@dataclass
class Part:
    key: str
    solid: Manifold
    material: str = "PLA"
    qty: int = 1
    print_rot: tuple[float, float, float] = (0.0, 0.0, 0.0)
    note: str = ""

    def printable(self) -> Manifold:
        m = self.solid.rotate(list(self.print_rot))
        x0, y0, z0, x1, y1, z1 = m.bounding_box()
        return m.translate([-(x0 + x1) / 2, -(y0 + y1) / 2, -z0])


# ------------------------------------------------------------------ 外形
def half_width(z: float) -> float:
    """下窄上寬：鎖合面半寬隨高度變。"""
    if z >= P.FLARE_Z_TOP:
        return P.HALF_W_TOP
    t = (z - P.Z_BOTTOM) / (P.FLARE_Z_TOP - P.Z_BOTTOM)
    return P.HALF_W_BOTTOM + t * (P.HALF_W_TOP - P.HALF_W_BOTTOM)


def profile(w: float) -> CrossSection:
    """俯視輪廓：前面寬 w，往後以 45° 收到觸點面（和充電座 V 形導引座平行，留 DOCK_MARGIN）。"""
    xs = w - (P.DOCK_V_C - P.DOCK_MARGIN)  # 45° 斜角起點
    pts = [(P.FRONT_X, w), (xs, w), (P.BOSS_FACE_X, P.BOSS_FACE_HALF_W), (P.BOSS_FACE_X, -P.BOSS_FACE_HALF_W), (xs, -w), (P.FRONT_X, -w)]
    return CrossSection([pts[::-1]]) if _area(pts) < 0 else CrossSection([pts])


def _area(pts) -> float:
    p = np.asarray(pts)
    return 0.5 * float(np.sum(p[:, 0] * np.roll(p[:, 1], -1) - np.roll(p[:, 0], -1) * p[:, 1]))


def _slab(cs: CrossSection, z0: float, z1: float) -> Manifold:
    return cs.extrude(z1 - z0).translate([0, 0, z0])


def _flared(make_cs, z0: float, z1: float) -> Manifold:
    """z0～FLARE_Z_TOP 之間由窄變寬（取兩端輪廓的凸包），再往上維持最寬。"""
    zf = P.FLARE_Z_TOP
    low = Manifold.batch_hull([_slab(make_cs(half_width(z0)), z0, z0 + 0.01), _slab(make_cs(half_width(zf)), zf - 0.01, zf)])
    return low + _slab(make_cs(half_width(zf)), zf - 0.01, z1)


def outer_solid() -> Manifold:
    return _flared(profile, P.Z_BOTTOM, P.Z_TOP)


def _inner_cs(w: float) -> CrossSection:
    cs = profile(w).offset(-P.WALL, JoinType.Miter)
    # 前面開口：內輪廓一路通到鎖合面
    front = CrossSection.square([P.WALL + 2.0, 2 * (w - P.WALL)]).translate([P.FRONT_X - P.WALL - 0.01, -(w - P.WALL)])
    return cs + front


def inner_solid() -> Manifold:
    return _flared(_inner_cs, P.Z_BOTTOM + P.WALL, P.Z_TOP - P.WALL)


# ------------------------------------------------------------------ 讓開的空間
def pi_keepout() -> Manifold:
    c = P.PI_CLEAR
    return box(P.PI_X_BACK - c, P.FRONT_X + 1, -P.PI_HALF_W - c, P.PI_HALF_W + c, P.PI_Z0 - c, P.PI_Z1 + c)


def screw_axis(y: float, z: float, x0: float, x1: float, r: float) -> Manifold:
    return cyl("x", (0, y, z), r, x0, x1)


def tool_channels() -> list[Manifold]:
    """每顆鎖機身的螺絲，從殼外沿螺絲軸伸進去的起子通道。"""
    return [screw_axis(y, z, -BIG, P.FRONT_X - P.BOSS_LEN - 0.01, P.TOOL_D / 2) for y, z in P.SCREWS]


# ------------------------------------------------------------------ 電池匣導槽
def sled_plate_x() -> tuple[float, float]:
    return P.SLED_FRONT_X - P.SLED_T, P.SLED_FRONT_X


def _partitions() -> Manifold:
    gx0, gx1 = sled_plate_x()
    inner_face = P.POCKET_HALF_W + 1.4  # 隔板內面（電池座外緣 +1.4）
    groove = P.SLED_HALF_W + P.SLOT_CLEAR
    outer_face = groove + P.PARTITION_T - P.GROOVE_DEPTH
    walls = []
    for s in (1, -1):
        ya, yb = sorted((s * inner_face, s * outer_face))
        wall = box(-BIG, P.PARTITION_FRONT_X, ya, yb, P.FLOOR_Z, P.Z_TOP - P.WALL + 0.01)
        ga, gb = sorted((s * (inner_face - 0.1), s * groove))
        wall -= box(gx0 - P.SLOT_CLEAR, gx1 + P.SLOT_CLEAR, ga, gb, P.FLOOR_Z - 1, P.Z_TOP + 1)
        walls.append(wall)
    floor = box(-BIG, P.PARTITION_FRONT_X, -outer_face, outer_face, P.FLOOR_Z, P.FLOOR_Z + P.FLOOR_T)
    floor -= cyl("z", (_slot_mid_x(), 0, 0), P.FLOOR_WIRE_D / 2, P.FLOOR_Z - 1, P.FLOOR_Z + P.FLOOR_T + 1)
    return union_all(walls) + floor


def _slot_mid_x() -> float:
    return (sled_plate_x()[0] + P.BOSS_FACE_X + P.WALL) / 2


def slot_opening() -> Manifold:
    """頭頂開口（電池匣從這裡插拔）。"""
    gx0, gx1 = sled_plate_x()
    hw = P.SLED_HALF_W + P.SLOT_CLEAR
    return box(-BIG, gx1 + P.SLOT_CLEAR, -hw, hw, P.Z_TOP - P.WALL - 1, P.Z_TOP + 1)


# ------------------------------------------------------------------ 螺柱
def _buttress(side: int) -> Manifold:
    """同一側的兩顆螺柱連成一整塊補強：往下接底、往外接側牆（比照頭殼「螺柱的肋一路接到頂」的做法）。"""
    x0, x1 = P.FRONT_X - P.BOSS_LEN, P.FRONT_X
    screws = [(y, z) for y, z in P.SCREWS if np.sign(y) == side]
    pieces = [cyl("x", (0, y, z), P.BOSS_D / 2, x0, x1) for y, z in screws]
    ys = [y for y, _ in screws]
    y_in = min(abs(y) for y in ys) - P.BOSS_D / 2
    for z in (P.Z_BOTTOM, P.BUTTRESS_TOP_Z):
        w = half_width(z) + 1.0  # 伸進側牆
        ya, yb = sorted((side * y_in, side * w))
        pieces.append(box(x0, x1, ya, yb, z, z + 0.01))
    return Manifold.batch_hull(pieces)


def _boss_holes(y: float, z: float) -> list[Manifold]:
    head_x = P.FRONT_X - (P.BOSS_LEN - P.SCREW_HEAD_DEPTH)
    return [
        screw_axis(y, z, P.FRONT_X - P.BOSS_LEN - 1, P.FRONT_X + 1, P.SCREW_HOLE_D / 2),
        screw_axis(y, z, -BIG, head_x, P.SCREW_HEAD_D / 2),
    ]


def lid_screw_xy() -> list[tuple[float, float]]:
    return [(P.LID_SCREW_X, P.LID_SCREW_Y), (P.LID_SCREW_X, -P.LID_SCREW_Y)]


# ------------------------------------------------------------------ 觸點
def strip_pockets() -> list[Manifold]:
    """兩條黃銅觸片的淺槽（和充電座設計一樣：+y 正極、−y 負極），下端有缺口往下到穿線孔。"""
    out = []
    x0 = P.BOSS_FACE_X - 1
    x1 = P.BOSS_FACE_X + P.STRIP_POCKET_DEPTH
    for s in (1, -1):
        y = s * P.STRIP_Y
        hw = P.STRIP_W / 2 + P.STRIP_POCKET_CLEAR
        out.append(box(x0, x1, y - hw, y + hw, P.STRIP_Z0 - P.STRIP_POCKET_CLEAR, P.STRIP_Z1 + P.STRIP_POCKET_CLEAR))
        out.append(box(x0, x1, y - 2.0, y + 2.0, P.STRIP_WIRE_Z - 1.5, P.STRIP_Z0))
        out.append(cyl("x", (0, y, P.STRIP_WIRE_Z), P.STRIP_WIRE_HOLE_D / 2, x0, P.BOSS_FACE_X + P.WALL + 1))
    return out


# ------------------------------------------------------------------ 本體
def build_box() -> Manifold:
    body = outer_solid() - inner_solid()
    adds = [_partitions()]
    adds += [_buttress(1), _buttress(-1)]
    for x, y in lid_screw_xy():
        adds.append(cyl("z", (x, y, 0), P.LID_BOSS_D / 2, P.Z_TOP - P.WALL - 8.0, P.Z_TOP - 0.01))
    body += union_all(adds) ^ outer_solid()
    cuts: list[Manifold] = [pi_keepout(), slot_opening()]
    cuts += tool_channels()
    for y, z in P.SCREWS:
        cuts += _boss_holes(y, z)
    for x, y in lid_screw_xy():
        cuts.append(cyl("z", (x, y, 0), P.INSERT_D / 2, P.Z_TOP - 6.0, P.Z_TOP + 1))
    cuts += strip_pockets()
    if P.GAP_OPEN_MM > 0:
        # 第三版：Pi 後面那段（多出來的 10 mm）從補強塊以上整段挖空，兩側、頂都打通
        gx = P.PI_X_BACK - P.PI_CLEAR
        cuts.append(box(gx - P.GAP_OPEN_MM, gx, -BIG, BIG, P.BUTTRESS_TOP_Z, BIG))
    # 屁股：USB-C 充電孔（−y 側牆）、電源開關（+y 側牆）
    ux, uz = P.USBC_SLOT
    cuts.append(box(P.USBC_X - ux / 2, P.USBC_X + ux / 2, -BIG, -half_width(P.USBC_Z) + P.WALL + 0.5, P.USBC_Z - uz / 2, P.USBC_Z + uz / 2))
    sx, sz = P.SWITCH_CUT
    cuts.append(box(P.SWITCH_X - sx / 2, P.SWITCH_X + sx / 2, half_width(P.SWITCH_Z) - P.WALL - 0.5, BIG, P.SWITCH_Z - sz / 2, P.SWITCH_Z + sz / 2))
    body = subtract_all(body, cuts)
    return Manifold.compose([m for m in body.decompose() if m.volume() > 1.0])


def build_sled() -> Manifold:
    gx0, gx1 = sled_plate_x()
    plate = box(gx0, gx1, -P.SLED_HALF_W, P.SLED_HALF_W, P.SLED_Z0, P.SLED_Z1)
    # 電池座定位框（後面那側），兩個並排
    hz0, hz1 = P.HOLDER_Z0 - 0.5, P.HOLDER_Z0 + P.HOLDER_L + 0.5
    rim_o = box(gx0 - P.POCKET_RIM, gx0 + 0.01, -P.POCKET_HALF_W - 1.2, P.POCKET_HALF_W + 1.2, hz0 - 1.2, hz1 + 1.2)
    rim_i = box(gx0 - P.POCKET_RIM - 1, gx0 + 1, -P.POCKET_HALF_W, P.POCKET_HALF_W, hz0, hz1)
    rim = rim_o - rim_i
    # 焊片與線要過：定位框上下各留缺口
    for z in (hz0 - 1.2, hz1):
        rim -= box(gx0 - P.POCKET_RIM - 1, gx0 + 1, -P.POCKET_HALF_W + 6, P.POCKET_HALF_W - 6, z - 0.1, z + 1.3)
    cuts = [cyl("x", (0, y, P.PULL_HOLE_Z), P.PULL_HOLE_D / 2, gx0 - 5, gx1 + 1) for y in P.PULL_HOLES_Y]
    # 束線帶孔：每個電池座上下各一對，可以把電池座綁在托板上（也可以只用雙面膠）
    for s in (1, -1):
        for z in (P.HOLDER_Z0 + 15, P.HOLDER_Z0 + P.HOLDER_L - 15):
            for dy in (-P.HOLDER_W / 2 - 0.3, P.HOLDER_W / 2 + 0.3):
                y = s * P.HOLDER_W / 2 + dy
                if abs(y) < P.SLED_HALF_W - 1.0:
                    cuts.append(box(gx0 - 1, gx1 + 1, y - 1.0, y + 1.0, z - 2.0, z + 2.0))
    return subtract_all(plate + rim, cuts)


def build_lid() -> Manifold:
    gx0, gx1 = sled_plate_x()
    z0, z1 = P.Z_TOP, P.Z_TOP + P.LID_T
    plate = box(P.BOSS_FACE_X - 5, gx1 + 4.0, -(P.LID_SCREW_Y + 5), P.LID_SCREW_Y + 5, z0, z1) ^ _slab(profile(P.HALF_W_TOP), z0 - 1, z1 + 1)
    hw = P.SLED_HALF_W - 1.0
    pad = box(gx0 + 0.2, gx1 - 0.2, -hw, hw, P.SLED_Z1 + 0.05, z0 + 0.01)
    cuts = []
    for x, y in lid_screw_xy():
        cuts.append(cyl("z", (x, y, 0), 1.7, z0 - 1, z1 + 1))
        cuts.append(Manifold.cylinder(1.51, 1.7, 3.2, 48).translate([x, y, z1 - 1.5]))
    # 指甲槽：方便掀起
    cuts.append(box(P.BOSS_FACE_X - 6, P.BOSS_FACE_X + 4, -8, 8, z1 - 1.0, z1 + 1))
    return subtract_all(plate + pad, cuts)


FRONT_DOWN = (0.0, 90.0, 0.0)  # +x（鎖合面）朝下


def build_all() -> list[Part]:
    return [
        Part("battery_box", build_box(), "PLA", 1, FRONT_DOWN, "鎖合面朝下印；最上面（觸點面）是約 56 mm 的橋接，有隔板撐著"),
        Part("battery_sled", build_sled(), "PLA", 1, FRONT_DOWN, "托板前面（朝 Pi 那面）朝下平放"),
        Part("battery_lid", build_lid(), "PLA", 1, (180.0, 0.0, 0.0), "外面朝下平放"),
    ]
