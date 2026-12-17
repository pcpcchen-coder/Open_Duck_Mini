"""履帶測試車的零件。

兩種用法共用同一台車（履帶、鏈輪、舵機座、底盤）：
- 坐車版（kit = "sit"）：鴨子不拆腳，坐在 `saddle` 上；
- 拆腿版（kit = "legless"）：拆掉髖 pitch 以下，換成 `saddle_legless`，兩個 `hip_bracket` 鎖在髖 roll 舵盤上。

每個零件有兩種擺法：
- `solid`：列印方向（放在列印床上，z = 0 是床面）；
- `placed()`：裝在車上的位置（車座標，見 params.py），左右各一個的零件回傳兩個。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable

from manifold3d import CrossSection, Manifold

from . import params as P
from .geom import box, cyl, extrude_xz, extrude_yz, rotate_about, subtract_all, union_all

SEG = 96


@dataclass
class Part:
    key: str
    solid: Manifold  # 列印方向
    material: str
    qty: int
    note: str
    #: 把列印方向的實體擺到車上（每個回傳值一個位置）。
    place: Callable[[Manifold], list[Manifold]] = field(repr=False, default=lambda m: [m])
    #: "common"（兩種都用）、"sit"（坐車版）、"legless"（拆腿版）。
    kit: str = "common"

    #: 列印時上下翻過來（繞 x 轉 180°）。`solid` 仍是設計用的方向（`place` 用它）。
    print_flip: bool = False
    #: 列印時繞 x 轉的角度（度；print_flip 等於 180）。2026-12-16 斜插蓋子用 90：蓋子立起來、夾塊那端貼床。
    print_rot_x: float = 0.0

    def print_angle_x(self) -> float:
        return 180.0 if self.print_flip else self.print_rot_x

    def printable(self) -> Manifold:
        a = self.print_angle_x()
        m = self.solid.rotate([a, 0, 0]) if a else self.solid
        x0, y0, z0, x1, y1, z1 = m.bounding_box()
        return m.translate([-(x0 + x1) / 2, -(y0 + y1) / 2, -z0])

    def placed(self) -> list[Manifold]:
        return self.place(self.solid)


def mirror_y(m: Manifold) -> Manifold:
    return m.mirror([0, 1, 0])


# ---------------------------------------------------------------------------
# 齒形
# ---------------------------------------------------------------------------
def _trapezoid(w_out: float, r_out: float, w_in: float, r_in: float) -> list[tuple[float, float]]:
    """朝 +Y 的梯形（x 為切線方向、y 為半徑方向）。"""
    return [(-w_in / 2, r_in), (w_in / 2, r_in), (w_out / 2, r_out), (-w_out / 2, r_out)]


def sprocket_profile() -> CrossSection:
    """鏈輪齒形：外圓＝履帶內表面，挖出 18 個比履帶齒大一圈的齒槽。"""
    r_tip = P.R_P - P.BELT_T / 2
    r_bot = r_tip - P.TOOTH_H - P.GROOVE_CLEAR
    w_top = P.TOOTH_W_ROOT + 2 * P.GROOVE_CLEAR
    w_bot = P.TOOTH_W_TIP + 2 * P.GROOVE_CLEAR
    # 往外延伸 1 mm 讓切口乾淨（沿同一斜率）
    slope = (w_top - w_bot) / 2 / (r_tip - r_bot)
    groove = CrossSection([_trapezoid(w_top + 2 * slope, r_tip + 1.0, w_bot, r_bot)])
    cs = CrossSection.circle(r_tip, SEG)
    for i in range(P.SPROCKET_TEETH):
        cs = cs - groove.rotate(360.0 * i / P.SPROCKET_TEETH)
    return cs


def belt_ring_profile() -> CrossSection:
    """履帶印成圓環：中性面半徑 = 周長／2π；齒在內側。"""
    n = round(P.belt_teeth())
    rb = n * P.PITCH / (2 * math.pi)
    r_in, r_out = rb - P.BELT_T / 2, rb + P.BELT_T / 2
    ring = CrossSection.circle(r_out, 4 * SEG) - CrossSection.circle(r_in, 4 * SEG)
    tooth = CrossSection([_trapezoid(P.TOOTH_W_ROOT, r_in + 0.5, P.TOOTH_W_TIP, r_in - P.TOOTH_H)])
    teeth = [tooth.rotate(360.0 * i / n) for i in range(n)]
    return CrossSection.batch_boolean([ring, *teeth], _op("Add"))


def _op(name: str):
    from manifold3d import OpType

    return getattr(OpType, name)


# ---------------------------------------------------------------------------
# 鏈輪（區域座標：軸 = +z）
# ---------------------------------------------------------------------------
def _wheel_body(z0: float) -> Manifold:
    """擋邊＋齒＋擋邊，從 z0 開始。"""
    teeth = sprocket_profile().extrude(P.SPROCKET_TOOTH_W).translate([0, 0, z0 + P.FLANGE_T])
    fl = Manifold.cylinder(P.FLANGE_T, P.FLANGE_R, P.FLANGE_R, SEG)
    return union_all([fl.translate([0, 0, z0]), teeth, fl.translate([0, 0, z0 + P.FLANGE_T + P.SPROCKET_TOOTH_W])])


def wheel_width() -> float:
    return 2 * P.FLANGE_T + P.SPROCKET_TOOTH_W


def build_drive_sprocket() -> Manifold:
    """驅動鏈輪：z = 0 是貼舵盤的面；凸台 → 腹板 → 中空的齒圈。螺絲從外側伸進中空處鎖進舵盤。"""
    zb = P.DRIVE_BOSS_T
    w = wheel_width()
    boss = cyl("z", (0, 0, 0), P.DRIVE_BOSS_D / 2, 0, zb, SEG)
    web = cyl("z", (0, 0, 0), P.R_P - P.BELT_T / 2 - P.TOOTH_H - 0.5, zb, zb + P.DRIVE_WEB_T, SEG)
    body = _wheel_body(zb) - cyl("z", (0, 0, 0), P.RIM_IN_R, zb + P.DRIVE_WEB_T, zb + w + 1, SEG)
    m = union_all([boss, web, body])
    cuts = [cyl("z", (0, 0, 0), P.HORN_SCREW_POCKET_D / 2, -1, P.HORN_SCREW_POCKET_DEPTH, SEG)]
    for x, y in sprocket_screw_xy():
        cuts.append(cyl("z", (x, y, 0), P.SPROCKET_SCREW_D / 2, -1, zb + P.DRIVE_WEB_T + 1, 32))
        cuts.append(cyl("z", (x, y, 0), P.SPROCKET_CBORE_D / 2, P.SPROCKET_CLAMP_T, zb + P.DRIVE_WEB_T + 1, 48))
    return subtract_all(m, cuts)


def sprocket_screw_xy() -> list[tuple[float, float]]:
    """驅動鏈輪鎖舵盤的 4 個孔（區域座標；鏈輪是圓的，裝的時候轉到對準舵盤孔就好）。"""
    r = P.HORN_HOLE_PCD / 2
    return [(r * math.cos(math.radians(45 + 90 * k)), r * math.sin(math.radians(45 + 90 * k))) for k in range(4)]


def idler_bearings_z() -> tuple[tuple[float, float], tuple[float, float]]:
    """導輪裡兩顆軸承的 z 範圍（區域座標，z = 0 是靠車身那面）：(內側那顆, 外側那顆)，中間隔著一長段 Ø10.5 的肩。
    （外圈碰到肩的位置；夾緊時外側那顆被中間管頂住，比這裡再往外 IDLER_MID_PLAY，見 idler_nut_z。）"""
    i0, o0 = P.IDLER_INNER_BEARING_Z0, P.IDLER_OUTER_BEARING_Z0
    return (i0, i0 + P.BEARING_W), (o0, o0 + P.BEARING_W)


def idler_bearing_z() -> tuple[float, float]:
    """兩顆軸承合起來的 z 範圍（內側那顆的內面到外側那顆的外面）。"""
    (i0, _), (_, o1) = idler_bearings_z()
    return i0, o1


def idler_nut_z() -> tuple[float, float]:
    """螺帽在導輪裡的 z 範圍：坐在外側軸承內圈上。"""
    # 夾緊時外側軸承的內圈被中間管頂住，比它的外圈碰到肩的位置再往外 IDLER_MID_PLAY
    o1 = idler_bearings_z()[0][1] + mid_spacer_length() + P.BEARING_W
    return o1, o1 + P.NUT_H


def idler_bolt_protrusion() -> float:
    """M4 螺栓尾端露出螺帽多少（頭在導輪板內側面）。"""
    tail = P.IDLER_PLATE_Y0 + P.IDLER_BOLT_L
    return tail - (P.WHEEL_Y0 + idler_nut_z()[1])


def build_idler() -> Manifold:
    """導輪：和驅動鏈輪同齒形；z = 0 是靠車身那面。2026-12-17 修正：兩顆 624ZZ 分開，
    內側那顆從靠車身那面壓進 Ø13.1 的孔（z 2～7）、外側那顆從外側面壓進 Ø13.1 的孔（z 22～27），
    中間一長段 Ø10.5 的肩兩端各擋一顆的外圈。螺帽在外側那段 Ø13.1 孔裡（坐在外側軸承內圈上）。"""
    w = wheel_width()
    (i0, i1), (o0, o1) = idler_bearings_z()
    m = _wheel_body(0.0)
    bore = (P.BEARING_D + P.BEARING_FIT) / 2
    cuts = [
        cyl("z", (0, 0, 0), bore, -1, i1, SEG),  # 內側：從靠車身那面一路 Ø13.1 到肩
        cyl("z", (0, 0, 0), P.IDLER_SHOULDER_D / 2, i1 - 0.01, o0 + 0.01, SEG),  # 肩（讓中間管過）
        cyl("z", (0, 0, 0), bore, o0, w + 1, SEG),  # 外側：從肩一路 Ø13.1 到外側面（軸承、螺帽、套筒）
        # 兩面孔口各倒 0.5 mm 的 45° 角：壓軸承時好對準；靠車身那面貼床，也抵掉第一層往外擠（象腳）把孔口縮小
        Manifold.cylinder(P.IDLER_BORE_CHAMFER + 0.01, bore + P.IDLER_BORE_CHAMFER, bore - 0.01, SEG).translate([0, 0, -0.01]),
        Manifold.cylinder(P.IDLER_BORE_CHAMFER + 0.01, bore - 0.01, bore + P.IDLER_BORE_CHAMFER, SEG).translate([0, 0, w - P.IDLER_BORE_CHAMFER]),
    ]
    # 減重：齒圈和軸承座之間挖 6 個孔
    for k in range(6):
        a = math.radians(60 * k)
        cuts.append(cyl("z", (13.0 * math.cos(a), 13.0 * math.sin(a), 0), 3.0, -1, w + 1, 48))
    return subtract_all(m, cuts)


def spacer_length() -> float:
    """間隔管：導輪板外側面到內側軸承內圈的距離。"""
    return P.WHEEL_Y0 + idler_bearings_z()[0][0] - P.IDLER_PLATE_Y1


def mid_spacer_length() -> float:
    """兩顆軸承內圈之間的中間管：比肩長 IDLER_MID_PLAY。"""
    (_, i1), (o0, _) = idler_bearings_z()
    return o0 - i1 + P.IDLER_MID_PLAY


def _ring_boss(z0: float, z1: float) -> Manifold:
    return cyl("z", (0, 0, 0), P.RING_BOSS_D / 2, z0, z1, 48)


def build_spacer() -> Manifold:
    """間隔管（帽形）：z = 0 貼導輪板、Ø11.5 的粗段，頂內側軸承那端縮成 Ø5.8 的凸台（只碰內圈）。粗段朝下印。"""
    L, b = spacer_length(), P.RING_BOSS_L
    m = cyl("z", (0, 0, 0), P.SPACER_BODY_D / 2, 0, L - b, 96) + _ring_boss(L - b - 0.01, L)
    return m - cyl("z", (0, 0, 0), P.SPACER_ID / 2, -1, L + 1, 32)


def mid_spacer_cone() -> float:
    """中間管兩端 45° 斜面的軸向長度（從凸台外徑到中段外徑）。"""
    return (P.MID_BODY_D - P.RING_BOSS_D) / 2


def build_mid_spacer() -> Manifold:
    """中間管：兩端 Ø5.8 的凸台只碰內圈，45° 斜面接到 Ø9.5 的中段（站著印、不用支撐）。"""
    L, b, c = mid_spacer_length(), P.RING_BOSS_L, mid_spacer_cone()
    rb, rm = P.RING_BOSS_D / 2, P.MID_BODY_D / 2
    cone_lo = Manifold.cylinder(c, rb, rm, 96).translate([0, 0, b])
    mid = cyl("z", (0, 0, 0), rm, b + c - 0.01, L - b - c + 0.01, 96)
    cone_hi = Manifold.cylinder(c, rm, rb, 96).translate([0, 0, L - b - c])
    m = union_all([_ring_boss(0, b + 0.01), cone_lo, mid, cone_hi, _ring_boss(L - b - 0.01, L)])
    return m - cyl("z", (0, 0, 0), P.SPACER_ID / 2, -1, L + 1, 32)


def tensioner_channel_floor_y() -> float:
    """左邊導輪板內側淺槽的槽底（車 y）。滑塊區域座標的 Z = 0 在這裡往內 0.1（底板和槽底留 0.1）。"""
    return P.IDLER_PLATE_Y0 + P.TENS_CHANNEL_DEPTH


def tensioner_local(v: tuple[float, float, float], x_bolt: float = P.X_IDLER) -> tuple[float, float, float]:
    """車座標（左邊）→ 滑塊區域座標 (X, Y, Z)。"""
    x, y, z = v
    return x - x_bolt, z - P.WHEEL_Z, tensioner_channel_floor_y() - 0.1 - y


def tensioner_screw_y() -> float:
    """M3 張緊螺絲的中心（車 y，左邊）：凸台的中間。"""
    return P.IDLER_PLATE_Y0 - P.TENS_SEAT_H - P.TENS_BOSS_IN / 2


def build_tensioner() -> Manifold:
    """導輪張緊滑塊（左邊；2026-12-17 第二輪試做）。區域座標見 params.TENS_*，底板朝下印。
    - 底板（Z 0～2.5）坐在導輪板內側的淺槽裡，M4 穿過 Ø4.4 孔；上面有放 M4 平墊圈的 Ø9.4 × 0.8 凹槽（墊圈可不加）。
    - 頭那一層（Z 2.5～6.5）：M4 頭的 Ø7.6 凹槽；履帶往後拉時，凹槽後壁和底板的孔頂住螺栓。
    - 凸台（Z 6.5～14.5、Y ≥ 2）：後端有 M3 螺帽槽，M3 張緊螺絲從前牆穿過來鎖進螺帽，把滑塊往前拉。
      凸台下面讓開 Ø7.6 的路：裝螺栓時頭從內側經這裡進凹槽，3 mm 六角扳手也從這裡插進頭。"""
    T, H, B = P.TENS_BASE_T, P.TENS_SEAT_H, P.TENS_BOSS_IN
    x0, x1 = -P.TENS_BACK, P.TENS_FRONT
    y0, y1 = P.TENS_Z0 - P.WHEEL_Z, P.TENS_Z1 - P.WHEEL_Z
    yb = P.TENS_BOSS_Z0 - P.WHEEL_Z
    ys, zs = P.TENS_SCREW_Z - P.WHEEL_Z, T + H + B / 2
    af, depth = P.TENS_NUT_POCKET
    m = union_all([box(x0, x1, y0, y1, 0, T + H), box(x0, x1, yb, y1, T + H - 0.01, T + H + B)])
    cuts = [
        cyl("z", (0, 0, 0), P.M4_CLEAR / 2, -1, T + 0.01, 32),
        cyl("z", (0, 0, 0), P.TENS_WASHER_D / 2, T - P.TENS_WASHER_T, T + 0.01, 64),
        cyl("z", (0, 0, 0), P.TENS_POCKET_D / 2, T, T + H + B + 1, 64),
        cyl("x", (0, ys, zs), P.M3_CLEAR / 2, x0 - 1, x1 + 1, 24),
        cyl("x", (0, ys, zs), af / math.sqrt(3), x0 - 1, x0 + depth, 6),
    ]
    return subtract_all(m, cuts)


def tensioner_place(m: Manifold, x_bolt: float = P.X_IDLER) -> Manifold:
    """滑塊區域座標 → 車座標（左邊）：X → x、Y → z、Z → −y。"""
    return m.rotate([90, 0, 0]).translate([x_bolt, tensioner_channel_floor_y() - 0.1, P.WHEEL_Z])


def tensioner_place_right(m: Manifold, x_bolt: float = P.X_IDLER) -> Manifold:
    """右邊的滑塊是左邊的鏡像；列印用的實體是左邊沿區域 X 鏡像（底板一樣朝下）。"""
    return mirror_y(tensioner_place(m.mirror([1, 0, 0]), x_bolt))


def _axis_to_y(m: Manifold, x: float, y0: float, z: float) -> Manifold:
    """區域 +z 軸 → 車座標 +y，區域原點 → (x, y0, z)。"""
    return m.rotate([-90, 0, 0]).translate([x, y0, z])


# ---------------------------------------------------------------------------
# 舵機座（左邊；右邊鏡像）
# ---------------------------------------------------------------------------
def servo_box() -> tuple[float, float, float, float, float, float]:
    """舵機外殼在車上的範圍（左邊）。"""
    return (
        P.X_DRIVE - P.SERVO_SHAFT_TO_REAR,
        P.X_DRIVE + P.SERVO_SHAFT_TO_FRONT,
        P.SERVO_TOP_Y - P.SERVO_T,
        P.SERVO_TOP_Y,
        P.WHEEL_Z - P.SERVO_H / 2,
        P.WHEEL_Z + P.SERVO_H / 2,
    )


def pod_box() -> tuple[float, float, float, float, float, float]:
    x0, x1, y0, y1, z0, z1 = servo_box()
    c, w = P.SERVO_CLEAR, P.POD_WALL
    return (x0 - c - w, x1 + c + w, y0 - c - w, y1 + c + P.POD_FACE_T, z0 - c - w, z1 + c)


def face_y() -> tuple[float, float]:
    """出軸那面擋板（左邊）的內面、外面 y：內面是舵機槽外緣，外面是舵機座外框。"""
    return servo_box()[3] + P.SERVO_CLEAR, pod_box()[3]


def face_roof_z() -> float:
    """溝頂（平的那段）的高度。"""
    return P.FACE_GROOVE_Z0 + P.FACE_GROOVE_H


def face_top_z() -> float:
    """加高後擋板的頂。"""
    return face_roof_z() + P.FACE_LIP_T


def face_flare_z0() -> float:
    """45° 斜面從加厚的擋板外面（FACE_THICK_Y）開始的高度（49.65）。"""
    return P.FACE_FLARE_Z + (P.FACE_THICK_Y - face_y()[1])


def face_raise() -> list[Manifold]:
    """出軸那面擋板加高、加厚的部分（左邊、車座標，沿 x 整段）：
    - 舵機頂以上照原厚度往上（y 95.05～96.55）；
    - 整面（舵機座底到頂）往外加厚到 FACE_THICK_Y（2026-12-16 使用者：「把那面牆加厚啊！！」）；
    - 從 face_flare_z0() 起 45° 往外加厚到 FACE_BACK_Y（列印時是 45° 斜面，不用支撐）。
    凸台周圍的讓位在 face_boss_relief()，build_pod_left 挖掉。"""
    x0, x1, *_ = pod_box()
    yi, yo = face_y()
    z0, z1 = pod_box()[4], pod_box()[5]
    zt = face_top_z()
    fz = face_flare_z0()
    return [
        box(x0, x1, yi, yo, z1 - 0.01, zt),
        box(x0, x1, yo - 0.01, P.FACE_THICK_Y, z0, zt),
        # 起點往下 0.05，斜面比 45° 陡一點點（列印檢查用嚴格的 45°）
        _prism_yz(x0, x1, [(P.FACE_THICK_Y - 0.01, fz - 0.05), (P.FACE_BACK_Y, fz + (P.FACE_BACK_Y - P.FACE_THICK_Y)), (P.FACE_BACK_Y, zt), (P.FACE_THICK_Y - 0.01, zt)]),
    ]


def face_boss_relief() -> Manifold:
    """加厚的擋板在驅動鏈輪凸台周圍挖的讓位：原本擋板外面（y 96.55）以外、半徑 FACE_BOSS_RELIEF_R。
    列印時讓位頂是從原本擋板懸出 1.65 mm 的圓弧（短懸空）。"""
    yo = face_y()[1]
    return cyl("y", (P.X_DRIVE, 0, P.WHEEL_Z), P.FACE_BOSS_RELIEF_R, yo, P.FACE_THICK_Y + 1, SEG)


def face_groove_x() -> tuple[float, float]:
    """溝的 x 範圍：兩端各留 FACE_GROOVE_END 的牆（溝不通到前後端）。"""
    x0, x1, *_ = pod_box()
    return x0 + P.FACE_GROOVE_END, x1 - P.FACE_GROOVE_END


def face_groove_profiles() -> list[list[tuple[float, float]]]:
    """溝的剖面（y、z），兩塊凸多邊形：從擋板內面往外挖 FACE_GROOVE_D 的長方形，加上溝口的 45° 導角三角形
    （溝頂靠溝底那 FACE_ROOF_FLAT 是平的）。列印時平頂懸空 FACE_ROOF_FLAT，導角是 45° 斜面。"""
    yi = face_y()[0]
    yb = yi + P.FACE_GROOVE_D
    zr = face_roof_z()
    ch = P.FACE_GROOVE_D - P.FACE_ROOF_FLAT
    rect = [(yi - 0.01, P.FACE_GROOVE_Z0), (yb, P.FACE_GROOVE_Z0), (yb, zr), (yi - 0.01, zr)]
    # 導角頂點往上 0.05：斜面比 45° 陡一點點
    tri = [(yi - 0.01, zr - 0.01), (yb - P.FACE_ROOF_FLAT, zr - 0.01), (yb - P.FACE_ROOF_FLAT, zr), (yi - 0.01, zr + ch + 0.06)]
    return [rect, tri]


def face_groove() -> Manifold:
    xa, xb = face_groove_x()
    return union_all([_prism_yz(xa, xb, pr) for pr in face_groove_profiles()])


def cap_tongue_box() -> tuple[float, float, float, float, float, float]:
    """蓋子舌片（推到位、放平時）：從蓋子外緣伸進溝，尖端離溝底 CAP_TONGUE_TIP_CLEAR，
    頂離溝頂 CAP_TONGUE_TOP_CLEAR；兩端各離溝端 0.3。"""
    xa, xb = face_groove_x()
    yi = face_y()[0]
    zt = face_roof_z() - P.CAP_TONGUE_TOP_CLEAR
    return (xa + 0.3, xb - 0.3, yi - P.CAP_FLANGE_CLEAR, yi + P.FACE_GROOVE_D - P.CAP_TONGUE_TIP_CLEAR, zt - P.CAP_TONGUE_T, zt)


def cap_tilt_pivot() -> tuple[float, float]:
    """斜插時的支點（y、z）：舌片頂面、溝頂平的那段往內的邊（y 96.05）正下方。蓋子以這條沿 x 的線為軸，
    內側抬高 CAP_TILT_DEG 插進去、再放平：舌片在支點外面那段往下轉（底下留 0.5），往內那段往上轉但在 45° 導角下面。"""
    t = cap_tongue_box()
    return face_y()[0] + P.FACE_GROOVE_D - P.FACE_ROOF_FLAT, t[5]


def cap_tilted(cap: Manifold, deg: float, dy: float = 0.0) -> Manifold:
    """把放平的蓋子（車座標、左邊）以 cap_tilt_pivot() 為軸、內側抬高 deg 度，再沿 y 平移 dy（負的＝往內）。"""
    py, pz = cap_tilt_pivot()
    return rotate_about(cap, "x", -deg, (0.0, py, pz)).translate([0, dy, 0])


def roof_contact_y() -> float:
    """舌片頂到溝頂的接觸帶中點（溝頂平的那段和舌片重疊的地方）。"""
    yi = face_y()[0]
    yb = yi + P.FACE_GROOVE_D
    return (yb - P.FACE_ROOF_FLAT + cap_tongue_box()[3]) / 2


def cap_rib_depth() -> float:
    """壓條名目上壓進舵機頂面的深度。"""
    return P.CAP_RIB_PRELOAD


def cap_ribs() -> list[tuple[float, float, float, float, float, float]]:
    """蓋子底面的壓條（左邊、車座標）：一條沿 x，底面比舵機頂面低 cap_rib_depth()。"""
    sz1 = servo_box()[5]
    z1 = pod_box()[5]
    xc = pod_xc()
    y0, y1 = P.CAP_RIB_Y
    return [(xc - P.CAP_RIB_HALF_L, xc + P.CAP_RIB_HALF_L, y0, y1, sz1 - cap_rib_depth(), z1)]


def cap_rib_press(side: int) -> Manifold:
    """壓條伸進舵機外殼的部分（side 0 左、1 右）：故意多壓 cap_rib_depth()，裝配檢查要把它算成預期的重疊。"""
    ribs = union_all([box(*r) for r in cap_ribs()])
    ribs = ribs if side == 0 else mirror_y(ribs)
    return ribs ^ servo_boxes()[side]


def cap_rib_press_volume() -> float:
    """壓條壓進舵機的名目體積（mm³）。"""
    return sum((r[1] - r[0]) * (r[3] - r[2]) for r in cap_ribs()) * cap_rib_depth()


def pod_xc() -> float:
    x0, x1, *_ = pod_box()
    return (x0 + x1) / 2


def ledge_inserts() -> list[tuple[float, float]]:
    """後梁兩端的夾緊螺絲（左邊）：從蓋子的夾塊往下穿過後梁，鎖進擱板的熱熔螺母。對舵機座 x 中心對稱。"""
    y = (P.LEDGE_Y0 + pod_box()[2]) / 2
    return [(pod_xc() - P.CLAMP_SCREW_DX, y), (pod_xc() + P.CLAMP_SCREW_DX, y)]


def beam_end_y() -> float:
    """後梁兩端的 |y|（架在擱板上，和舵機座內側牆留 SERVO_CLEAR）。"""
    return pod_box()[2] - P.SERVO_CLEAR


def clamp_x() -> tuple[float, float]:
    """蓋子夾塊的 x 範圍：在後梁寬度內、對舵機座 x 中心對稱。"""
    half = min(pod_xc() - P.REAR_BEAM_X0, P.REAR_BEAM_X1 - pod_xc())
    return pod_xc() - half, pod_xc() + half


def servo_bottom_y() -> float:
    """舵機底面平面（接頭插座所在）的 y（左邊）。"""
    return P.SERVO_TOP_Y - P.SERVO_BOTTOM_FLAT


def plug_keepout() -> tuple[float, float, float, float, float, float]:
    """插頭與線需要的空間（左邊）：從舵機底面往內 SERVO_PLUG_DEPTH。"""
    yb = servo_bottom_y()
    return (
        P.X_DRIVE + P.SERVO_PLUG_X[0],
        P.X_DRIVE + P.SERVO_PLUG_X[1],
        yb - P.SERVO_PLUG_DEPTH,
        yb,
        P.WHEEL_Z - P.SERVO_PLUG_HALF_H,
        P.WHEEL_Z + P.SERVO_PLUG_HALF_H,
    )


def plug_slot(y_lo: float, y_hi: float) -> Manifold:
    """接頭槽（左邊）：插頭的範圍再寬 0.5 mm，從插頭下緣一路開到頂（插好線的舵機從上面放進去）。"""
    x0, x1, _, _, z0, _ = plug_keepout()
    return box(x0 - 0.5, x1 + 0.5, y_lo, y_hi, z0 - 0.5, 200.0)


def build_pod_left() -> Manifold:
    """舵機座（左邊、車座標）。2026-12-16 採用：出軸那面擋板往上加高、往外加厚，內面開一條沿 x 的溝，
    蓋子外緣的舌片斜插進來。前後端牆是平的（沒有 #227 的外側柱子，也沒有擋唇兩版試做的端牆擋唇；都是沿革）。"""
    x0, x1, y0, y1, z0, z1 = pod_box()
    sx0, sx1, sy0, sy1, sz0, sz1 = servo_box()
    c, w = P.SERVO_CLEAR, P.POD_WALL
    shell = box(x0, x1, y0, y1, z0, z1)
    ledge = box(P.REAR_BEAM_X0, P.REAR_BEAM_X1, P.LEDGE_Y0, y0 + 0.5, z0, P.LEDGE_TOP_Z)
    m = union_all([shell, ledge, *face_raise()])
    cuts = [
        # 舵機槽（上方開口，舵機從上面放進去；加高的擋板在槽外，不擋路）
        box(sx0 - c, sx1 + c, sy0 - c, sy1 + c, sz0 - c, face_top_z() + 1),
        # 出軸那面的圓孔（舵盤在裡面轉）
        cyl("y", (P.X_DRIVE, 0, P.WHEEL_Z), P.POD_FACE_HOLE_D / 2, sy1, y1 + 1, SEG),
        # 前端牆開口（舊的出線口；線現在從內側的接頭槽、蓋子夾塊的缺口出來）
        box(x1 - w - 1, x1 + 1, sy0 + 5, sy1 - 5, sz0 + 2, z1 + 1),
        # 接頭槽：內牆與擱板（插座在舵機底面，插頭往內伸）
        plug_slot(P.LEDGE_Y0 - 1, sy0),
        # 擋板內面的溝、加厚的擋板在凸台周圍的讓位
        face_groove(),
        face_boss_relief(),
    ]
    for ix, iy in ledge_inserts():
        cuts.append(cyl("z", (ix, iy, 0), P.INSERT_D / 2, P.LEDGE_TOP_Z - P.INSERT_DEPTH, P.LEDGE_TOP_Z + 1, 32))
    return subtract_all(m, cuts)


def build_cap_left() -> Manifold:
    """舵機蓋（車座標、左邊、放平鎖好的位置）。2026-12-16 採用：

    - 蓋板蓋住舵機座頂，外緣往上長一塊（內面 45° 斜），頂上伸出舌片插進擋板的溝；
    - 往內伸出夾塊壓在後梁頂面（和擱板一上一下夾住後梁），兩顆夾緊螺絲從上面穿過夾塊、後梁鎖進擱板；
    - 底面一條壓條把舵機往下壓住。
    裝法：內側抬高 CAP_TILT_DEG 把舌片插進溝，再以舌片為支點放平，鎖 2 顆 M3 × 20。
    列印時立起來（夾塊那端貼床、舌片朝上），蓋板內側兩角切 45°，整件不用支撐。
    對舵機座 x 中心對稱，左右共用（右邊轉 180°）。
    """
    x0, x1, y0, y1, z1 = *pod_box()[:4], pod_box()[5]
    zt = z1 + P.CAP_T
    yo = face_y()[0] - P.CAP_FLANGE_CLEAR  # 蓋子外緣
    cx0, cx1 = clamp_x()
    yk = y0 - 1.0
    # 蓋板（俯視）：夾塊那麼寬開始，兩角 45° 加寬到舵機座全寬（列印時這兩個斜邊是 45°）
    dw = max(cx0 - x0, x1 - cx1)
    dy = dw + 0.1  # 比 45° 陡一點點（列印時這兩個斜邊朝下）
    pts = [(cx0, yk), (cx1, yk), (x1, yk + dy), (x1, yo), (x0, yo), (x0, yk + dy)]
    plate = Manifold.hull_points([(x, y, z) for x, y in pts for z in (z1, zt)])
    t = cap_tongue_box()
    h = t[5] - zt  # 外緣那塊在蓋板頂以上的高度
    fy = yo - P.CAP_FLANGE_T
    # 內面斜面起點再往內 0.1：列印時（立起來，y 朝上）這面朝下，比 45° 陡一點點
    flange = _prism_yz(x0, x1, [(fy - h - 0.1, zt - 0.01), (yo, zt - 0.01), (yo, t[5]), (fy, t[5])])
    tongue = box(t[0], t[1], t[2] - 0.01, t[3], t[4], t[5])
    ribs = [box(*r) for r in cap_ribs()]
    clamp = box(cx0, cx1, P.LEDGE_Y0, beam_end_y(), P.CHASSIS_Z1, zt)
    m = union_all([plate, flange, tongue, *ribs, clamp])
    xc = pod_xc()
    # 出線缺口：夾塊和它上面的蓋板，從擱板內緣到舵機座內側牆（和 #227 一樣）
    cuts = [box(xc - P.CLAMP_NOTCH_HALF, xc + P.CLAMP_NOTCH_HALF, P.LEDGE_Y0 - 1, y0, P.CHASSIS_Z1 - 1, zt + 1)]
    for sx, sy in ledge_inserts():
        cuts.append(cyl("z", (sx, sy, 0), P.M3_CLEAR / 2, P.CHASSIS_Z1 - 1, zt + 1, 32))
        cuts.append(cyl("z", (sx, sy, 0), P.M3_HEAD_D / 2, P.CHASSIS_Z1 + P.CLAMP_UNDER_HEAD, zt + 1, 32))
    return subtract_all(m, cuts)


# ---------------------------------------------------------------------------
# 底盤與支撐座
# ---------------------------------------------------------------------------
def saddle_top_z(legless: bool = False) -> float:
    """支撐座頂面最低處（前段平面）的高度。"""
    return P.BELLY_FLAT_Z + (P.LEGLESS_LIFT if legless else P.LIFT) - P.VELCRO_T


def saddle_screws() -> list[tuple[float, float]]:
    """支撐座的 6 顆螺絲：後梁、中脊、前梁各 2 顆（2026-12-12 前是中脊上 4 顆）。"""
    return [(x, y) for x in P.SADDLE_SCREW_X for y in (-P.SADDLE_SCREW_Y, P.SADDLE_SCREW_Y)]


def _prism_yz(x0: float, x1: float, yz: list[tuple[float, float]]) -> Manifold:
    """在 y–z 平面的多邊形（凸），沿 x 從 x0 擠到 x1。"""
    return Manifold.hull_points([(x, y, z) for x in (x0, x1) for y, z in yz])


def front_deck() -> list[Manifold]:
    """車頭平台（2026-12-13 使用者要求，原話見 params.FRONT_DECK_T）：兩片導輪板之間、長槽上方的水平板，
    加上撐住它的前牆（取代原本兩塊前端三角撐）和前梁頂面的填實。左右都吃進導輪板 0.5 mm，接成一體。"""
    yi = P.IDLER_PLATE_Y0 + 0.5
    fx0, fx1 = P.IDLER_FRONT_GUSSET_X
    return [
        box(P.FRONT_DECK_X0, P.IDLER_PLATE_X1, -yi, yi, P.FRONT_DECK_Z0, P.FRONT_DECK_Z1),  # 平台
        box(P.FRONT_DECK_X0, P.FRONT_BEAM_X1, -yi, yi, P.CHASSIS_Z1 - 0.01, P.FRONT_DECK_Z1),  # 前梁頂面填實
        box(fx0, fx1, -yi, yi, P.IDLER_PLATE_Z0, P.FRONT_DECK_Z1),  # 前牆
    ]


def front_deck_bridge() -> tuple[float, float]:
    """平台底下懸空那段的前後範圍（列印時的橋）：前梁後端面到前牆。"""
    return P.FRONT_BEAM_X1, P.IDLER_FRONT_GUSSET_X[0]


def build_chassis() -> Manifold:
    z0, z1 = P.CHASSIS_Z0, P.CHASSIS_Z1
    yb = pod_box()[2] - P.SERVO_CLEAR  # 後梁兩端架在擱板上，和舵機座內側牆留間隙
    rear = box(P.REAR_BEAM_X0, P.REAR_BEAM_X1, -yb, yb, z0, z1)
    spine = box(P.REAR_BEAM_X0, P.FRONT_BEAM_X1, -P.SPINE_HALF_W, P.SPINE_HALF_W, z0, z1)
    front = box(P.FRONT_BEAM_X0, P.FRONT_BEAM_X1, -P.IDLER_PLATE_Y1, P.IDLER_PLATE_Y1, z0, z1)
    rear_pad = box(P.REAR_BEAM_X1 - 1, P.REAR_PAD_X1, -P.REAR_PAD_HALF_W, P.REAR_PAD_HALF_W, z0, z1)
    plates = [
        box(P.IDLER_PLATE_X0, P.IDLER_PLATE_X1, s * P.IDLER_PLATE_Y0, s * P.IDLER_PLATE_Y1, P.IDLER_PLATE_Z0, P.IDLER_PLATE_Z1)
        for s in (1, -1)
    ]
    ribs = [
        # 後梁、前梁頂面中間的肋（梁變成 T 形斷面，補上下彎曲）
        box(P.REAR_RIB_X - P.RIB_T / 2, P.REAR_RIB_X + P.RIB_T / 2, -P.REAR_RIB_HALF_LEN, P.REAR_RIB_HALF_LEN, z1 - 0.01, z1 + P.RIB_H),
        box(P.FRONT_RIB_X - P.RIB_T / 2, P.FRONT_RIB_X + P.RIB_T / 2, -P.IDLER_PLATE_Y0 - 0.5, P.IDLER_PLATE_Y0 + 0.5, z1 - 0.01, z1 + P.RIB_H),
    ]
    for s in (1, -1):
        yi, yo = s * (P.IDLER_PLATE_Y0 - P.IDLER_GUSSET_DEPTH), s * (P.IDLER_PLATE_Y0 + 0.5)
        # 導輪板根部：前梁頂面上的斜坡（補導輪板往內外彎）
        ribs.append(_prism_yz(P.IDLER_PLATE_X0, P.FRONT_BEAM_X1, [(yo, z1 - 0.01), (yi, z1 - 0.01), (yo, P.IDLER_PLATE_Z1)]))
    m = union_all([rear, rear_pad, spine, front, *plates, *ribs, *front_deck()])
    cuts = []
    for s in (1, -1):
        cuts.append(
            Manifold.batch_hull(
                [
                    cyl("y", (P.X_IDLER - P.IDLER_ADJUST, 0, P.WHEEL_Z), P.M4_CLEAR / 2, -P.IDLER_PLATE_Y1 - 1, P.IDLER_PLATE_Y1 + 1, 32),
                    cyl("y", (P.X_IDLER + P.IDLER_ADJUST, 0, P.WHEEL_Z), P.M4_CLEAR / 2, -P.IDLER_PLATE_Y1 - 1, P.IDLER_PLATE_Y1 + 1, 32),
                ]
            )
        )
        # 導輪張緊（2026-12-17 第二輪試做）：導輪板內側面的淺槽（底部開口）和前牆上的 M3 穿孔
        xa = P.X_IDLER - P.IDLER_ADJUST - P.TENS_BACK - P.TENS_CLEAR
        xb = P.X_IDLER + P.IDLER_ADJUST + P.TENS_FRONT + P.TENS_CLEAR
        ya, yb2 = sorted((s * (P.IDLER_PLATE_Y0 - 1), s * tensioner_channel_floor_y()))
        cuts.append(box(xa, xb, ya, yb2, P.CHASSIS_Z0 - 1, P.TENS_Z1 + P.TENS_CLEAR))
        fx0, fx1 = P.IDLER_FRONT_GUSSET_X
        cuts.append(cyl("x", (0, s * tensioner_screw_y(), P.TENS_SCREW_Z), P.M3_CLEAR / 2, fx0 - 1, fx1 + 1, 24))
        for ix, iy in ledge_inserts():
            cuts.append(cyl("z", (ix, s * iy, 0), P.M3_CLEAR / 2, z0 - 1, z1 + 1, 32))
        # 後梁兩端讓出接頭槽
        y_lo = plug_keepout()[2] - 0.5
        cuts.append(plug_slot(y_lo, yb + 1) if s > 0 else plug_slot(y_lo, yb + 1).mirror([0, 1, 0]))
    for sx, sy in saddle_screws():
        cuts.append(cyl("z", (sx, sy, 0), P.M3_CLEAR / 2, z0 - 1, z1 + 1, 32))
        cuts.append(cyl("z", (sx, sy, 0), P.M3_HEAD_D / 2, z0 - 1, z0 + 3, 32))
    # 中脊減重：前後梁之間、螺絲之間各開一個窗，四周留 8 mm 給支撐座底面壓著
    sx = P.SADDLE_SCREW_X
    for xa, xb in ((P.REAR_PAD_X1 + 8, sx[1] - 8), (sx[1] + 8, P.FRONT_BEAM_X0 - 8)):
        if xb - xa >= 10:
            cuts.append(box(xa, xb, -P.SPINE_HALF_W + 8, P.SPINE_HALF_W - 8, z0 - 1, z1 + 1))
    return subtract_all(m, cuts)


def build_saddle(legless: bool = False) -> Manifold:
    """支撐座：頂面貼合肚子（前段平、後段跟著肚子往上翹），整個頂面貼魔鬼氈。外形實心、中間挖空減重。

    legless=True：拆腿版。鴨子不抬高，所以頂面低 LIFT；骨盆架那一段整塊從底部加寬到 |y| 76、裡面空心，
    骨盆架的腳鎖在加寬的頂面上（2026-12-12 起；以前是兩側的翼板）。
    """
    from .belly import heightfield_solid, saddle_top

    xn, yn, T = saddle_top(legless)
    z0 = P.CHASSIS_Z1
    m = heightfield_solid(xn, yn, T, z0)
    if legless:
        m = saddle_legless_outer(m)
        m = subtract_all(m, saddle_cells())
        m = union_all([m, *(cyl("z", (sx, sy, 0), P.SADDLE_BOSS_R, z0, z0 + P.SADDLE_INSERT_HOLE_DEPTH + 3.0, 32) for sx, sy in saddle_screws())])
    cuts = [cyl("z", (sx, sy, 0), P.INSERT_D / 2, z0 - 1, z0 + P.SADDLE_INSERT_HOLE_DEPTH, 32) for sx, sy in saddle_screws()]
    if legless:
        for fx, fy in hip_foot_holes():
            for s in (1, -1):
                cuts.append(cyl("z", (fx, s * fy, 0), P.INSERT_D / 2, P.HIP_MOUNT_Z1 - P.INSERT_DEPTH, P.HIP_MOUNT_Z1 + 1, 32))
    # 拆腿版底面只有上面那 6 個鎖底盤的熱熔螺母孔（2026-12-13 使用者：「底面的螺絲孔可以全部移除了！保留跟Ｈ支架的就好．」）。
    #   以前的第三顆螺絲管子、頂板穿孔、每個空腔的 Ø4 透氣孔都拿掉；空腔變成封閉的，FDM 印得出來（理由見 cad/README.md）。
    # 坐車版：外形實心，減重交給切片軟體的填充（重量估計本來就是「外殼＋15 % 填充」）。
    #   v0 在中間挖空、側面開窗，但挖空的頂是 56 mm 寬的封閉平面、側窗頂是 105 mm 的橋，印不出來，2026-12-11 拿掉。
    # 拆腿版：2026-12-12 起加寬段裡面挖成 saddle_cells() 的 10 個封閉空腔，頂是 50° 斜屋頂，不用支撐（上面）。
    return subtract_all(m, cuts)


def saddle_legless_outer(m: Manifold) -> Manifold:
    """拆腿版支撐座的外形（還沒挖空）：骨盆架那一段整塊從底部到頂面往兩側加寬到 |y| PLATFORM_Y1。"""
    x0, x1 = wing_x()
    return union_all([m, *(box(x0, x1, s * (P.SADDLE_HALF_W - 1), s * P.PLATFORM_Y1, P.CHASSIS_Z1, P.HIP_MOUNT_Z1) for s in (1, -1))])


def _split_x(a: float, b: float) -> list[tuple[float, float]]:
    """把 [a, b] 用橫肋切成幾段。"""
    cuts = [x for x in P.CELL_RIB_X if a < x < b]
    edges = [a, *[e for x in cuts for e in (x - P.CELL_RIB_T / 2, x + P.CELL_RIB_T / 2)], b]
    return [(edges[i], edges[i + 1]) for i in range(0, len(edges), 2)]


def _gable(ya: float, yb: float, z_floor: float, z_ridge: float, xa: float, xb: float) -> Manifold:
    """空腔：底是平的，頂是兩面 CELL_ROOF_DEG 的斜屋頂，屋脊沿 x 在 y 中間。"""
    ym = (ya + yb) / 2
    ze = z_ridge - (yb - ya) / 2 * math.tan(math.radians(P.CELL_ROOF_DEG))
    assert ze > z_floor + 5.0, (ya, yb, ze)
    return extrude_yz([(ya, z_floor), (yb, z_floor), (yb, ze), (ym, z_ridge), (ya, ze)], xa, xb)


def saddle_cells() -> list[Manifold]:
    """拆腿版支撐座裡的空腔（2026-12-12）：中間一排（|y| ≤ 33）、兩側各一排（y 39～73），用橫肋分段。"""
    zf = P.CHASSIS_Z1 + P.SADDLE_FLOOR_T
    w = P.SHELL_WALL
    cells = []
    x0, x1 = wing_x()
    for a, b in _split_x(x0 + w, x1 - w):
        for s in (1, -1):
            ya, yb = sorted((s * (P.SADDLE_HALF_W + w), s * (P.PLATFORM_Y1 - w)))
            cells.append(_gable(ya, yb, zf, P.HIP_MOUNT_Z0, a, b))
    hw = P.SADDLE_HALF_W - w
    for a, b in _split_x(P.SADDLE_X0 + w, P.SADDLE_X1 - w):
        cells.append(_gable(-hw, hw, zf, P.HIP_MOUNT_Z1 - P.CENTER_TOP_T, a, b))
    return cells


# ---------------------------------------------------------------------------
# 拆腿版：骨盆架（鎖在髖 roll 舵機的兩個舵盤上，取代上游 left/right_roll_to_pitch）
# ---------------------------------------------------------------------------
def hip_xc() -> float:
    """骨盆架前後對稱的中心 x（兩片夾板中間）。"""
    return (P.HIP_PLATE_REAR_X[0] + P.HIP_PLATE_FRONT_X[1]) / 2


def hip_axis_z() -> float:
    return P.HIP_ROLL_Z + P.LEGLESS_LIFT


def hip_foot_holes() -> list[tuple[float, float]]:
    """骨盆架腳上的 M3 孔（左邊；右邊 y 取負）。"""
    half = (P.HIP_PLATE_FRONT_X[1] - P.HIP_PLATE_REAR_X[0]) / 2 + P.HIP_FOOT_LEN / 2
    return [(hip_xc() - half, P.HIP_SCREW_Y), (hip_xc() + half, P.HIP_SCREW_Y)]


def hip_horn_holes() -> list[tuple[float, float]]:
    """舵盤孔在 (y, z) 的位置（左邊）：上下左右各一個。"""
    r, y, z = P.HIP_HOLE_PCD / 2, P.HIP_ROLL_Y, hip_axis_z()
    return [(y + r, z), (y - r, z), (y, z + r), (y, z - r)]


def wing_x() -> tuple[float, float]:
    """支撐座加寬段的 x 範圍（名字沿用以前的翼板）。"""
    half = (P.HIP_PLATE_FRONT_X[1] - P.HIP_PLATE_REAR_X[0]) / 2 + P.HIP_FOOT_LEN + 6.0
    return hip_xc() - half, hip_xc() + half


def build_hip_bracket_left() -> Manifold:
    """左邊的骨盆架（車座標）。前後對稱，右邊用同一件轉 180°。"""
    fx0, fx1 = P.HIP_PLATE_FRONT_X
    rx0, rx1 = P.HIP_PLATE_REAR_X
    zc, h = hip_axis_z(), P.HIP_PLATE_HALF_H
    y0, y1 = P.HIP_POST_Y0, P.HIP_POST_Y1
    # 夾板外形照上游：軸心那端是圓頭（半徑 = 軸心到 HIP_PLATE_Y0），往外漸寬到 ±h
    r_end = P.HIP_ROLL_Y - P.HIP_PLATE_Y0
    plates = [
        Manifold.batch_hull([cyl("x", (0, P.HIP_ROLL_Y, zc), r_end, a, b, SEG), box(a, b, P.HIP_PLATE_FULL_Y, y0 + 1, zc - h, zc + h)])
        for a, b in ((fx0, fx1), (rx0, rx1))
    ]
    post = box(rx0, fx1, y0, y1, P.HIP_MOUNT_Z1, zc + h)
    yb = P.HIP_BASE_Y0  # 底座往內加寬到這裡（立柱底部＋前後兩隻腳＋斜撐，整條連續）
    feet = [
        box(rx0 - P.HIP_FOOT_LEN, rx0 + 0.5, yb, y1, P.HIP_MOUNT_Z1, P.HIP_MOUNT_Z1 + P.HIP_FOOT_T),  # 伸進立柱 0.5，避免面貼面
        box(fx1 - 0.5, fx1 + P.HIP_FOOT_LEN, yb, y1, P.HIP_MOUNT_Z1, P.HIP_MOUNT_Z1 + P.HIP_FOOT_T),
        # 立柱根部加厚（y 54～60，z 128.7～136.7＝支撐座頂面到腳頂），上面 45° 斜面接回立柱內側面
        box(rx0, fx1, yb, y0 + 0.5, P.HIP_MOUNT_Z1, P.HIP_ROOT_Z1),
        extrude_yz([(yb, P.HIP_ROOT_Z1 - 0.5), (y0 + 0.5, P.HIP_ROOT_Z1 - 0.5), (y0 + 0.5, P.HIP_ROOT_Z1 + P.HIP_ROOT_CHAMFER + 0.5)], rx0, fx1),
    ]
    # 腳和立柱之間的斜撐（三角形，沿 y 擠出；稍微伸進腳和立柱裡，聯集才乾淨）
    zf, zg = P.HIP_MOUNT_Z1 + P.HIP_FOOT_T, P.HIP_MOUNT_Z1 + 30.0
    gussets = [
        # 斜撐不往內加寬（鴨子的肚殼在 z 140～170 到 y 55），只在立柱 y 60～72
        extrude_xz([(rx0 - P.HIP_FOOT_LEN + 3, zf - 0.5), (rx0 + 0.5, zf - 0.5), (rx0 + 0.5, zg)], y0, y1),
        extrude_xz([(fx1 + P.HIP_FOOT_LEN - 3, zf - 0.5), (fx1 - 0.5, zf - 0.5), (fx1 - 0.5, zg)], y0, y1),
    ]
    m = union_all([*plates, post, *feet, *gussets])
    cuts = []
    for y, z in hip_horn_holes():
        cuts.append(cyl("x", (0, y, z), P.HIP_HOLE_D / 2, rx0 - 1, fx1 + 1, 32))
        cuts.append(cyl("x", (0, y, z), P.HIP_CBORE_D / 2, fx1 - P.HIP_CBORE_DEPTH, fx1 + 1, 32))
        cuts.append(cyl("x", (0, y, z), P.HIP_CBORE_D / 2, rx0 - 1, rx0 + P.HIP_CBORE_DEPTH, 32))
    cuts.append(cyl("x", (0, P.HIP_ROLL_Y, zc), P.HIP_CENTER_HOLE_D / 2, rx0 - 1, fx1 + 1, 48))
    # 凹槽和圓頭幾乎同半徑，在圓頭那端會穿出去（上游也是），所以往 −y 拉長，不留紙一樣薄的邊
    for a0, a1 in ((fx0 - 1, fx0 + P.HIP_POCKET_DEPTH), (rx1 - P.HIP_POCKET_DEPTH, rx1 + 1)):
        cuts.append(
            Manifold.batch_hull(
                [cyl("x", (0, P.HIP_ROLL_Y - dy, zc), P.HIP_POCKET_D / 2, a0, a1, SEG) for dy in (0.0, 6.0)]
            )
        )
    for hx, hy in hip_foot_holes():
        cuts.append(cyl("z", (hx, hy, 0), P.M3_CLEAR / 2, P.HIP_MOUNT_Z1 - 1, P.HIP_MOUNT_Z1 + 40, 32))
        # 螺絲頭沉頭槽：從腳頂面往上穿過斜撐，螺絲頭才坐得到腳頂面、起子從正上方伸得進來
        cuts.append(cyl("z", (hx, hy, 0), P.HIP_FOOT_CBORE_D / 2, P.HIP_MOUNT_Z1 + P.HIP_FOOT_T, zg + 1, 32))
    return subtract_all(m, cuts)


def hip_bracket_right(left: Manifold) -> Manifold:
    """左邊那件繞 (x = hip_xc, y = 0) 的垂直軸轉 180°。"""
    return rotate_about(left, "z", 180.0, (hip_xc(), 0.0, 0.0))


# ---------------------------------------------------------------------------
# 履帶裝在車上的樣子（示意：只有本體，沒有齒）
# ---------------------------------------------------------------------------
def belt_assembled_left() -> Manifold:
    def stadium(r: float) -> Manifold:
        return Manifold.batch_hull(
            [
                cyl("y", (P.X_DRIVE, 0, P.WHEEL_Z), r, P.BELT_Y0, P.BELT_Y1, SEG),
                cyl("y", (P.X_IDLER, 0, P.WHEEL_Z), r, P.BELT_Y0, P.BELT_Y1, SEG),
            ]
        )

    outer = stadium(P.R_P + P.BELT_T / 2)
    inner = Manifold.batch_hull(
        [
            cyl("y", (P.X_DRIVE, 0, P.WHEEL_Z), P.R_P - P.BELT_T / 2, P.BELT_Y0 - 1, P.BELT_Y1 + 1, SEG),
            cyl("y", (P.X_IDLER, 0, P.WHEEL_Z), P.R_P - P.BELT_T / 2, P.BELT_Y0 - 1, P.BELT_Y1 + 1, SEG),
        ]
    )
    return outer - inner


# ---------------------------------------------------------------------------
def _both(f: Callable[[Manifold], Manifold]) -> Callable[[Manifold], list[Manifold]]:
    return lambda m: [f(m), mirror_y(f(m))]


def build_all() -> list[Part]:
    belt = belt_ring_profile().extrude(P.BELT_W)
    pod = build_pod_left()
    cap = build_cap_left()
    hip = build_hip_bracket_left()
    return [
        Part(
            "track_belt",
            belt,
            "TPU 95A",
            2,
            "平放（圓環軸朝上）；印成圓環，裝上後被撐成跑道形。外表面平的，齒在內側",
            place=lambda m: [belt_assembled_left(), mirror_y(belt_assembled_left())],
        ),
        Part(
            "drive_sprocket",
            build_drive_sprocket(),
            "PETG 或 PLA",
            2,
            "外側（中空那面）朝下、凸台朝上；腹板是 Ø30 的橋接，不用支撐（凸台朝下的話外圈整圈懸空，要支撐）",
            place=_both(lambda m: _axis_to_y(m, P.X_DRIVE, P.HORN_FACE_Y, P.WHEEL_Z)),
            print_flip=True,
        ),
        Part(
            "idler_sprocket",
            build_idler(),
            "PETG 或 PLA",
            2,
            "靠車身那面朝下，不用支撐（肩的底面是 1.8 mm 寬的一圈短懸空）。2026-12-17 修正：內側軸承從靠車身那面壓進去、"
            "外側軸承從外側面壓進去，各壓到碰到中間的肩為止",
            place=_both(lambda m: _axis_to_y(m, P.X_IDLER, P.WHEEL_Y0, P.WHEEL_Z)),
        ),
        Part(
            "idler_spacer",
            build_spacer(),
            "PETG 或 PLA",
            2,
            "粗段朝下（Ø11.5 貼床）；套在 M4 螺栓上，粗段貼導輪板，Ø5.8 凸台頂內側軸承的內圈。2026-12-17 改成短而粗的帽形",
            place=_both(lambda m: _axis_to_y(m, P.X_IDLER, P.IDLER_PLATE_Y1, P.WHEEL_Z)),
        ),
        Part(
            "idler_mid_spacer",
            build_mid_spacer(),
            "PETG 或 PLA",
            2,
            "站著印（兩端一樣），加 brim；套在 M4 螺栓上，夾在兩顆軸承的內圈之間（穿過導輪中間 Ø10.5 的肩），兩端 Ø5.8 凸台只碰內圈。2026-12-17 新增",
            place=_both(lambda m: _axis_to_y(m, P.X_IDLER, P.WHEEL_Y0 + idler_bearings_z()[0][1], P.WHEEL_Z)),
        ),
        Part(
            "idler_tensioner_left",
            build_tensioner(),
            "PETG 或 PLA",
            1,
            "底板朝下，不用支撐（螺帽槽、M3 孔是橫的小孔）；左邊導輪。2026-12-17 第二輪試做：底板坐在導輪板內側的淺槽裡，"
            "M4 頭壓在上面（不壓長槽），M3 × 25 從前牆穿過來鎖進後端的 M3 螺帽，履帶拉力壓在螺絲上",
            place=lambda m: [tensioner_place(m)],
        ),
        Part(
            "idler_tensioner_right",
            build_tensioner().mirror([1, 0, 0]),
            "PETG 或 PLA",
            1,
            "底板朝下，不用支撐；右邊導輪（左邊的鏡像）。2026-12-17 第二輪試做",
            place=lambda m: [tensioner_place_right(m)],
        ),
        Part("servo_pod_left", pod, "PETG 或 PLA", 1, "底面朝下（和裝在車上同方向）", place=lambda m: [m]),
        Part("servo_pod_right", mirror_y(pod), "PETG 或 PLA", 1, "底面朝下（和裝在車上同方向）", place=lambda m: [m]),
        Part(
            "servo_cap",
            cap,
            "PETG 或 PLA",
            2,
            "立起來印：夾塊那端（往內那端）貼床、舌片朝上，不用支撐；左右共用（右邊轉 180° 使用）。"
            "裝的時候內側抬高約 8° 把外緣的舌片插進擋板的溝，再放平鎖 2 顆 M3 × 20（2026-12-16 採用）",
            place=lambda m: [m, mirror_y(m)],
            print_rot_x=90.0,
        ),
        Part("chassis", build_chassis(), "PETG 或 PLA", 1, "底面朝下（主體和導輪板一起平貼列印板）；不用支撐（車頭平台在長槽上方那段是兩端架住的 22 mm 短橋）", place=lambda m: [m]),
        Part("saddle", build_saddle(), "PLA", 1, "底面朝下；整個頂面貼魔鬼氈；外形實心，靠填充減重", place=lambda m: [m], kit="sit"),
        Part(
            "saddle_legless",
            build_saddle(legless=True),
            "PETG 或 PLA",
            1,
            "底面朝下；骨盆架那一段整塊加寬、裡面 10 個封閉空腔（頂 50°，不用支撐；切片時不要拆分零件）；頂面貼魔鬼氈或泡棉膠帶",
            place=lambda m: [m],
            kit="legless",
        ),
        Part(
            "hip_bracket",
            hip.rotate([-90, 0, 0]),
            "PETG",
            2,
            "立柱外側面（離鴨子遠的那面）朝下，夾板朝上；不用支撐。左右共用（右邊轉 180°）",
            place=lambda m: [m.rotate([90, 0, 0]), hip_bracket_right(m.rotate([90, 0, 0]))],
            kit="legless",
        ),
    ]


KITS = {"sit": ("common", "sit"), "legless": ("common", "legless")}


def assembly_solids(parts: list[Part] | None = None, kit: str = "sit") -> dict[str, list[Manifold]]:
    parts = parts or build_all()
    return {p.key: p.placed() for p in parts if p.kit in KITS[kit]}


def servo_boxes() -> list[Manifold]:
    """舵機外殼（示意，用來檢查干涉）。"""
    s = box(*servo_box())
    return [s, mirror_y(s)]
