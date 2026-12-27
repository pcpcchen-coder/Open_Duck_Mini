"""選配：左側投影機艙（圓頂外殼的左側改裝版）。設計 v0、未列印、未實機。

    python -m dome_shell_cad.projector            # 檢查，寫到 ../projector/envelope.json 與 stl/
    python -m dome_shell_cad.projector --images   # 重畫 ../projector/images/

投影機直立、鏡頭在上面、整台往前俯 `TILT`。艙從外面鎖在加強過的左鎖架上，重量不靠側殼的薄殼撐。
投影機尺寸與重量是**賣場標示**，鏡頭位置與投射比是**估計**，到手後都要量。
"""

from __future__ import annotations

import json
import math
import sys
from functools import lru_cache

import numpy as np

from . import check as C
from . import params as P
from . import parts as PT
from . import shape as S
from .deps import BC, BP, BX, Manifold, box, cyl, to_trimesh

OUT = C.OUT.parent / "projector"

# ---------------------------------------------------------------- 投影機
PJ_L, PJ_D, PJ_T = 126.4, 65.6, 47.7  # [賣場] 直立時的高、前後、左右
PJ_G = 290.0  # [賣場]
LENS_UP = 41.0  # [估] 鏡頭中心離機身中心多高；由商品照片看，靠近一端
THROW = 1.4  # [估] 投射比（距離／畫面長邊）；一個賣場的標示
MIN_FOCUS = 800.0  # [估] 最短對焦；查到的標示是 0.8～1.2 m

# ---------------------------------------------------------------- 位置（車座標）
TILT = 35.0  # [設計] 往前俯。再大，艙的前後就超出側殼
CX, CZ = -28.0, 176.5  # [設計] 機身中心；上緣貼著斜肩
GAP, WALL = 1.0, 1.6  # 泡棉間隙、艙壁
Y_IN = BP.RAIL_Y[1] + GAP  # 80.4：投影機內側面，隔著泡棉靠在鎖架上
Y_OUT = Y_IN + PJ_T + GAP + WALL  # 艙的外面
HL, HD = PJ_L / 2 + GAP + WALL, PJ_D / 2 + GAP + WALL  # 艙的半長、半寬
CORNER, EDGE = 5.0, 1.6  # 投影機的角是方的，艙的收邊不能大
#: 艙的三個螺絲管 (沿長邊, 沿前後)；前面上半是光的出口，所以只有下面一支
TUBE_R, TUBE_ACCESS_R, TUBE_SEAT_T = 4.6, 3.6, 3.4
TUBES = [(45.0, -HD - 2.6), (-45.0, -HD - 2.6), (-45.0, HD + 2.6)]
BOSS_Y = 84.0  # 鎖架上螺母柱的頂面＝艙的螺絲管底面
#: 側殼鎖到鎖架的四顆 (x, z)：原本上面兩顆的位置被艙占掉，重新安排
SHELL_SCREW = [(-84.0, 187.0), (34.0, 150.0), (-60.0, 97.0), (11.5, 104.0)]
WINDOW = (8.0, HL)  # 前壁在這段（沿長邊）打開讓光出去
OPEN_GAP = 0.8  # 側殼開口比艙大多少


def _ax() -> tuple[np.ndarray, np.ndarray]:
    """長邊方向（往上）與前後方向（往前）在 (x, z) 的單位向量。"""
    t = math.radians(TILT)
    return np.array([math.sin(t), math.cos(t)]), np.array([math.cos(t), -math.sin(t)])


def at(u: float, v: float) -> tuple[float, float]:
    a, b = _ax()
    p = np.array([CX, CZ]) + u * a + v * b
    return float(p[0]), float(p[1])


def slab(u0, u1, v0, v1, y0, y1, r=0.0) -> Manifold:
    """跟著投影機傾斜的方塊，r 是四角圓角。"""
    e = max(r, 0.01)
    return Manifold.batch_hull([cyl("y", (*(q := at(u, v))[:1], 0, q[1]), e, y0, y1, 32) for u in (u0 + e, u1 - e) for v in (v0 + e, v1 - e)])


def projector() -> Manifold:
    return slab(-PJ_L / 2, PJ_L / 2, -PJ_D / 2, PJ_D / 2, Y_IN, Y_IN + PJ_T, 3.0)


def lens() -> np.ndarray:
    x, z = at(LENS_UP, PJ_D / 2)
    return np.array([x, Y_IN + PJ_T / 2, z])


def half_angles() -> tuple[float, float]:
    """直立時：上下（長邊）、左右（短邊）的半視角，度。"""
    return math.degrees(math.atan(0.5 / THROW)), math.degrees(math.atan(0.375 / THROW))


@lru_cache(maxsize=None)
def light(margin: float = 0.0, reach: float | None = None) -> Manifold:
    """光錐。reach 沒給就照到地面。margin 是每邊多加的角度。"""
    a, b = (math.radians(h + margin) for h in half_angles())
    up, fwd = _ax()
    o, pts = lens(), []
    for su in (1, -1):
        for sy in (1, -1):
            d = np.array([fwd[0] + su * math.tan(a) * up[0], sy * math.tan(b), fwd[1] + su * math.tan(a) * up[1]])
            k = reach if reach else o[2] / -d[2]
            pts += [o + sy * np.array([0, 6.0, 0]) + su * 6.0 * np.array([up[0], 0, up[1]]), o + d * k]
    return Manifold.hull_points(np.array(pts))


def ground() -> dict:
    """畫面落在地面的位置（往前的距離從履帶前緣算起）。"""
    a, b = half_angles()
    o = lens()
    belt = max(m.bounding_box()[3] for m in BC.cart_solids()["idler_sprocket"] + BC.cart_solids()["track_belt"])
    n, f = math.radians(TILT + a), math.radians(TILT - a)
    k = 2 * math.tan(math.radians(b)) * math.cos(math.radians(a))
    axis = o[2] / math.sin(math.radians(TILT))
    return {
        "lens_xyz_mm": [round(float(v), 1) for v in o],
        "axis_to_floor_mm": round(float(axis), 0),
        "near_edge_ahead_of_tracks_mm": round(o[0] + o[2] / math.tan(n) - belt, 0),
        "far_edge_ahead_of_tracks_mm": round(o[0] + o[2] / math.tan(f) - belt, 0),
        "near_width_mm": round(o[2] / math.sin(n) * k, 0),
        "far_width_mm": round(o[2] / math.sin(f) * k, 0),
        "center_left_of_duck_mm": round(float(o[1]), 0),
        "nearest_and_farthest_ray_mm": [round(o[2] / math.sin(n), 0), round(o[2] / math.sin(f), 0)],
        "close_up_lens_diopter": round(1000 / axis - 1000 / MIN_FOCUS, 1),
    }


# ------------------------------------------------------------------ 零件
def _surface_y(x: float, z: float, r: float = 5.5) -> float:
    """圓頂側殼外面在 (x, z) 附近最靠內的 y。"""
    ys = []
    for i in range(16):
        t = 2 * math.pi * i / 16
        px, pz = x + r * math.cos(t) - P.AXIS_X, z + r * math.sin(t)
        h = max(0.0, pz - P.DOME_Z0) / (P.DOME_Z1 - P.DOME_Z0)
        ys.append(math.sqrt(max(0.0, P.RADIUS**2 * (1 - h * h) - px * px)))
    return min(ys)


def seats() -> list[tuple[float, float, float, float]]:
    """(x, z, 側殼沉座 y, 鎖架臂端 y)；兩者差 3.4 mm，螺絲和其他地方一樣長。"""
    return [(x, z, y, y - 3.4) for x, z in SHELL_SCREW for y in [math.floor(_surface_y(x, z) * 2) / 2 - 0.5]]


@lru_cache(maxsize=None)
def pod() -> Manifold:
    """投影機艙：外面朝下印的盒子，從外面套上投影機，用 3 顆螺絲鎖到鎖架。"""
    body = Manifold.batch_hull([slab(-HL, HL, -HD, HD, Y_IN, Y_OUT - EDGE, CORNER), slab(-HL + EDGE, HL - EDGE, -HD + EDGE, HD - EDGE, Y_OUT - 1, Y_OUT, CORNER - EDGE)])
    inner = slab(-HL + WALL, HL - WALL, -HD + WALL, HD - WALL, Y_IN - 1, Y_OUT - WALL, 2.0)
    for u, v in TUBES:
        x, z = at(u, v)
        s = 1 if v > 0 else -1
        # 管子和艙壁融成一體，外端收斜
        body += Manifold.batch_hull([cyl("y", (x, 0, z), TUBE_R, BOSS_Y, Y_OUT - 9, 40), cyl("y", (x, 0, z), 2.0, BOSS_Y, Y_OUT - 6, 40), slab(u - 9, u + 9, *sorted((s * (HD - WALL), s * HD)), BOSS_Y, Y_OUT - 6)])
    m = body - inner
    for u, v in TUBES:
        x, z = at(u, v)
        m -= cyl("y", (x, 0, z), 5.1, 60, BOSS_Y + 0.02, 40)  # 讓開鎖架的螺母柱
        m -= cyl("y", (x, 0, z), BP.M3_CLEAR / 2, 60, 200, 32) + cyl("y", (x, 0, z), TUBE_ACCESS_R, BOSS_Y + TUBE_SEAT_T, 200, 40)
    # 光的出口：前壁上半整段打開
    m -= slab(WINDOW[0], WINDOW[1] - WALL - 2, HD - WALL - 1, HD + 20, Y_IN - 1, Y_OUT - 4)
    # 線與接頭：後壁中段與底邊各開一個大口（接頭位置未知）
    m -= slab(-28, 28, -HD - 20, -HD + WALL + 1, Y_IN - 1, Y_IN + 34)
    m -= slab(-HL - 5, -HL + WALL + 1, -20, 20, Y_IN - 1, Y_IN + 34)
    # 外面的散熱斜孔，和側殼同一個 45° 方向
    for i in range(5):
        u = -34 + i * 11.5
        m -= Manifold.batch_hull([cyl("y", (*(q := at(u + d, d * 0.8 - 2))[:1], 0, q[1]), P.SLOT_W / 2, Y_OUT - 4, Y_OUT + 1, 24) for d in (-11, 11)])
    return m


def _pad(x: float, z: float, ys: float, ye: float) -> tuple[Manifold, Manifold]:
    """側殼的螺絲座：(要加的, 要減的)。"""
    add = Manifold.batch_hull([cyl("y", (x, 0, z), 6.0, ye, ye + 1, 40), cyl("y", (x + 5, 0, z), 11.0, ye + 6, ye + 7, 40)])
    cut = cyl("y", (x, 0, z), P.SEAT_D / 2, ys, 150, 40) + cyl("y", (x, 0, z), BP.M3_CLEAR / 2, 60, 150, 32) + BX._csk_y(x, z, ys)
    return add, cut


@lru_cache(maxsize=None)
def side_shell() -> Manifold:
    """左側殼改裝版：開一個口讓艙穿過去，螺絲座照新的鎖架。"""
    m = PT.side_shell_left(plain=True)
    solid = S.cut_planes(S.outer(P.WALL - 0.1), P.WALL - 0.1)
    for x, z, ys, ye in seats():
        a, c = _pad(x, z, ys, ye)
        m = m + (a ^ solid) - c
    g = OPEN_GAP
    m -= slab(-HL - g, HL + g, -HD - g, HD + g, Y_IN - 2, 200, CORNER + g)
    for u, v in TUBES:
        x, z = at(u, v)
        s = 1 if v > 0 else -1
        m -= Manifold.batch_hull([cyl("y", (x, 0, z), TUBE_R + g, Y_IN - 2, 200, 40), slab(u - 9 - g, u + 9 + g, *sorted((s * (HD - WALL), s * HD)), Y_IN - 2, 200)])
    x, z = at(*TUBES[1])  # 後下那顆螺母柱的斜撐很靠近側殼後緣，多讓一點
    m -= Manifold.batch_hull([cyl("y", (x, 0, z + d), 5.6, Y_IN - 2, BOSS_Y + 0.5, 40) for d in (0, 7)])
    m -= light(4.0, 200.0) ^ box(-400, 400, Y_IN - 2, 400, 0, 400)
    return max(m.decompose(), key=lambda q: q.volume())


@lru_cache(maxsize=None)
def rail() -> Manifold:
    """左鎖架改裝版：同一對舌片、同樣兩顆骨盆架腳螺絲，板子加大，多 3 個艙的螺母柱。倒過來印。"""
    y0, y1 = BP.RAIL_Y
    prism = lambda pts, ya, yb: Manifold.batch_hull([cyl("y", (x, 0, z), 0.01, ya, yb, 8) for x, z in pts])  # noqa: E731
    top = at(*TUBES[0])
    zt = top[1] + 5.5
    out = [(top[0] - 6, zt), (top[0] + 6, zt), (24, zt - (24 - top[0] - 6)), (40, 161), (40, 143), (24, 126), (24, 90), (-67, 90), (-67, 112), (-89, 150), (-89, zt - (top[0] - 6 + 89))]
    # 外框是兩塊凸多邊形（上半往下 45° 展開、下半收回）
    m = prism([out[i] for i in (0, 1, 2, 9, 10)] + [(24, 126), (-67, 112)], y0, y1) + prism([out[i] for i in (5, 6, 7, 8)], y0, y1) + prism([(20, 181), (40, 161), (40, 143), (20, 123)], y0, y1)
    m -= prism([(-50, 205), (13, 190), (13, 166), (-18.5, 134.5), (-50, 166)], y0 - 1, y1 + 1)
    # 舌片、斜撐座：直接取箱型外殼那一片的下半部（y 在板子以內的部分）
    m += BX.rail_left() ^ box(-70, 30, 0, y1 - 0.05, 130, 162)
    boss_y, extra = [], Manifold()
    for x, z, _, ye in seats():
        boss_y.append((x, z, ye))
    for u, v in TUBES:
        boss_y.append((*at(u, v), BOSS_Y))
    holes = Manifold()
    for x, z, ye in boss_y:
        yb = ye - BP.INSERT_DEPTH - 1.0  # 螺母孔底要有料；不夠深就往內長
        a, b = min(yb, y0), ye
        h = b - y1
        extra += cyl("y", (x, 0, z), 4.8, a, b, 40)
        if h > 0.3:  # 往外的柱子：上方（印的時候在下面）45° 斜撐
            m += Manifold.batch_hull([cyl("y", (x, 0, z), 4.8, y1 - 0.5, b, 40), box(x - 4.8, x + 4.8, y1 - 0.5, y1, z, z + 4.8 + h)]) ^ box(-400, 400, 0, 400, 0, zt)
        if a < y0:
            m += Manifold.batch_hull([cyl("y", (x, 0, z), 4.8, a, y0 + 0.5, 40), box(x - 4.8, x + 4.8, y0, y0 + 0.5, z, z + 4.8 + y0 - a)]) ^ box(-400, 400, 0, 400, 0, zt)
        holes += cyl("y", (x, 0, z), BP.INSERT_D / 2, ye - BP.INSERT_DEPTH, ye + 1, 32)
    # 斜撐不能伸進艙的範圍；螺母柱本身保留
    m -= slab(-HL - 0.4, HL + 0.4, -HD - 0.4, HD + 0.4, y1 + 0.02, 200, CORNER)
    return m + extra - holes


def print_parts() -> list:
    return [
        PT.Part("side_shell_left_projector", side_shell(), (0, 90, 0), "前緣平面朝下"),
        PT.Part("projector_pod", pod(), (-90, 0, 0), "外面朝下"),
        PT.Part("rail_left_projector", rail(), (180, 0, 0), "上緣朝下；舌片尖端要支撐"),
    ]


def body_parts() -> dict[str, Manifold]:
    """整套身體零件：左邊三件換掉，其他沿用。"""
    p = dict(S.body_parts())
    p["side_shell_left"], p["rail_left"] = side_shell(), rail()
    p["projector_pod"] = pod()
    return p


# ------------------------------------------------------------------ 檢查
def _obstacles() -> dict[str, list[Manifold]]:
    out = {k: list(v) for k, v in BC.cart_solids().items()}
    out["body_box"] = [box(*P.BODY_BOX)]
    out["battery_box"] = [box(*P.BATTERY_BOX)]
    return out


def fit() -> dict:
    """艙、改裝側殼、鎖架、投影機彼此與車身的重疊（應該是 0）。"""
    ps = {**body_parts(), "projector": projector()}
    new = ("side_shell_left", "rail_left", "projector_pod", "projector")
    bad = {}
    for i, a in enumerate(new):
        for k, m in ps.items():
            if k != a and not (k in new[:i]):
                v = float((ps[a] ^ m).volume())
                if v > 0.5:
                    bad[f"{a} × {k}"] = round(v, 1)
        for k, ms in _obstacles().items():
            v = sum(float((ps[a] ^ m).volume()) for m in ms)
            if v > 0.5:
                bad[f"{a} × {k}"] = round(v, 1)
    return bad


def light_blocked() -> dict:
    """光從鏡頭到地面會不會打到自己。"""
    lt = light() ^ box(-400, 4000, -400, 400, 1.0, 400)
    ob = {**{k: [m] for k, m in body_parts().items()}, **_obstacles()}
    return {k: round(v, 1) for k, ms in ob.items() if (v := sum(float((lt ^ m).volume()) for m in ms)) > 0.5}


def envelope() -> Manifold:
    return (S.envelope() + pod() + slab(-HL, HL, -HD, HD, Y_IN, Y_OUT - EDGE, CORNER)).simplify(0.2)


def _scan(args) -> tuple[float, int]:
    import trimesh

    tm = to_trimesh(envelope())
    h, pts, lo, n = BC.head_pose(), C.head_points(), 15.0, 0
    q = trimesh.proximity.ProximityQuery(tm)
    b0, b1 = tm.bounds
    for pose, yaw, roll in args:
        h.set(pose, yaw, roll)
        w = h.to_cart(pts)
        w = w[np.all((w > b0 - 15) & (w < b1 + 15), axis=1)]
        n += 1
        if len(w):
            d = q.signed_distance(w)  # 裡面是正
            lo = min(lo, float(-d.max()))
    return lo, n


def head_clearance() -> dict:
    """和本體同樣的 875 個姿勢，加上休息姿勢左右轉。"""
    from concurrent.futures import ProcessPoolExecutor

    rng = [({"neck_pitch": n, "head_pitch": p}, y, r) for n in (-18, -12, -6, 0, 5) for p in (-43, -37, -30, -20, -10, 0, 17) for y in BC.YAWS for r in (-28, -14, 0, 14, 28)]
    rest = [(BC.POSES[k], y, 0) for k in ("rest", "rest_limit") for y in BC.YAWS]
    with ProcessPoolExecutor(6) as ex:
        rs = list(ex.map(_scan, [rng[i::5] for i in range(5)] + [rest]))
    return {"poses": sum(n for _, n in rs[:5]), "range_min_mm": round(min(d for d, _ in rs[:5]), 1), "rest_min_mm": round(rs[5][0], 1), "capped_at_mm": 15.0}


def dock() -> dict:
    from dock_cad import params as DP
    from dock_cad.dock_parts import build_all
    from dock_cad.duck import load_duck

    dz = float(load_duck().print_to_dock(np.array([[0.0, 0.0, 0.0]]))[0][2])
    parts = {p.key: p.solid for p in build_all(dz)}
    env = envelope().translate([-BC.track_duck().dock_face_x, 0, 0])
    track = max(m.bounding_box()[4] for ms in BC.cart_solids().values() for m in ms)
    # 履帶自己每邊只有約 30 mm；左右偏差取同一個值，看艙會不會比履帶先碰到
    lat = math.floor(DP.ARM_INNER_Y - track)
    hits = []
    for fwd in range(0, 241, 20):
        for dy in (-lat, 0, lat):
            for k, m in parts.items():
                for up in (-DP.CRADLE_ADJUST, 0, DP.CRADLE_ADJUST) if k == "dock_cradle" else (0,):
                    if (env.translate([fwd, dy, 0]) ^ m.translate([0, 0, up])).volume() > 1:
                        hits.append([fwd, dy, k])
    return {"pod_outer_y_mm": round(Y_OUT, 1), "tracks_half_width_mm": round(track, 1), "arm_gap_pod_mm": round(DP.ARM_INNER_Y - Y_OUT, 1), "lateral_checked_mm": lat, "hits_on_the_way_in": hits}


def weights_and_tipping() -> dict:
    from tracks_cad import params as TP
    from tracks_cad.build import DUCK_REAL_KG, DUCK_REAL_KG_PREV, cart_mass_and_com
    from tracks_cad.build import stability as st
    from tracks_cad.parts import build_all

    d = BC.track_duck()
    cg, cc = cart_mass_and_com(build_all(), "legless")
    up = np.array([0, 0, TP.LEGLESS_LIFT])
    kg = DUCK_REAL_KG - d.removed_kg
    ex, base = DUCK_REAL_KG - DUCK_REAL_KG_PREV, DUCK_REAL_KG_PREV - d.removed_kg
    com = {"main": d.com + up, "worst_extra_in_head": (base * (d.com + up) + ex * (d.head_com + up)) / (base + ex)}
    h = BC.head_pose()
    h.set({})
    items = [(BC.grams(m), BC.centroid(m)) for m in body_parts().values()] + [(22.0, np.array([-20.0, 30.0, 150.0]))]  # [估] 螺絲與螺母
    items += [(BC.grams(S.crown()) + 1, h.to_cart(BC.centroid(S.crown()))[0]), (PJ_G, BC.centroid(projector()))]
    add = sum(g for g, _ in items) / 1000
    out: dict = {"parts_g": {k: round(BC.grams(m), 1) for k, m in (("side_shell_left_projector", side_shell()), ("projector_pod", pod()), ("rail_left_projector", rail()))}, "projector_g": PJ_G, "added_total_g": round(add * 1000, 0)}
    for k, c0 in com.items():
        c = (kg * c0 + sum((g / 1000 * np.asarray(p) for g, p in items), np.zeros(3))) / (kg + add)
        r = st(kg + add, c, cg, cc)
        # 左右不對稱：往左（投影機那側）與往右分開算，支點用履帶中心線，和本體同一個定義
        belt = BC.cart_solids()["track_belt"]
        half = sum(m.bounding_box()[4] + m.bounding_box()[1] for m in belt if m.bounding_box()[4] > 0) / 2
        x, y, z = r["com_mm"]
        r["tip_left_deg"] = round(math.degrees(math.atan((half - y) / z)), 1)
        r["tip_right_deg"] = round(math.degrees(math.atan((half + y) / z)), 1)
        out[k] = r
    return out


def run() -> dict:
    pr = {}
    for p in print_parts():
        m = p.printable()
        b, (tot, worst) = m.bounding_box(), PT.unsupported_mm2(m)
        pr[p.key] = {"size_mm": [round(b[3] - b[0], 1), round(b[4] - b[1], 1), round(b[5], 1)], "bridged_mm2": round(tot, 0), "bridged_worst_layer_mm2": round(worst, 0), "orientation": p.note}
    return {
        "generated_by": "nous_duck/hardware/dome_shell/cad (python -m dome_shell_cad.projector)",
        "status": "設計 v0：未列印、未實機；投影機尺寸是賣場標示，鏡頭位置與投射比是估計",
        "image_on_floor": ground(),
        "overlaps_mm3": fit(),
        "light_blocked_mm3": light_blocked(),
        "head_clearance": head_clearance(),
        "dock": dock(),
        "weight": weights_and_tipping(),
        "printing": pr,
    }


def images() -> None:
    from . import render as R
    from .render import BR, plt

    def scene(beam=False, explode=0.0):
        out = R.scene(cover=False)
        off = {"side_shell_left": 95, "projector_pod": 260, "rail_left": 25}
        col = {"belly": R.ACCENT, "projector_pod": R.ACCENT}
        for k, m in body_parts().items():
            c = R.HILITE if explode and k.startswith("rail") else R.DARK if k.startswith("rail") else col.get(k, R.SHELL)
            out.append((BR.tris(m.translate([0, off.get(k, 0) * explode, 0])), c))
        out.append((BR.tris(projector().translate([0, 170 * explode, 0])), "#f2f2f2"))
        o, up = lens(), _ax()
        ring = cyl("x", (0, 0, 0), 9, 0, 3).rotate([0, TILT, 0]).translate([float(o[0]), float(o[1]) + 170 * explode, float(o[2])])
        out.append((BR.tris(ring), "#25508a"))
        if beam:
            flat = light() ^ box(-400, 4000, -400, 400, 0.2, 1.2)
            out.append((BR.tris(flat), "#8fc7ff"))
        return out

    d = OUT / "images"
    d.mkdir(parents=True, exist_ok=True)
    g = ground()
    fig, axs = plt.subplots(2, 2, figsize=(16, 13))
    it = scene(beam=True)
    R.show(axs[0, 0], it, BR.FRONT, (-190, 190, -10, 470), 2.4)
    axs[0, 0].set_title("前視（投影機艙在鴨子的左邊）", fontsize=13)
    R.show(axs[0, 1], it, BR.iso(48, 24), (-560, 240, -420, 480), 1.7)
    axs[0, 1].set_title("立體圖（淺藍＝地面上的畫面範圍，估計）", fontsize=13)
    ax = axs[1, 0]
    R.show(ax, it, BR.LEFT, (-740, 190, -60, 470), 1.8)  # 從左側看，前方在左
    a, _ = half_angles()
    o = lens()
    xs = [-(o[0] + o[2] / math.tan(math.radians(q))) for q in (TILT + a, TILT, TILT - a)]
    for x, ls in zip(xs, ("-", "--", "-")):
        ax.plot([-o[0], x], [o[2], 0], color="#2f7fd0", lw=1.3, ls=ls)
    R.dim(ax, (xs[2], -30), (xs[0], -30), f"畫面：履帶前方 {g['near_edge_ahead_of_tracks_mm']:.0f}～{g['far_edge_ahead_of_tracks_mm']:.0f} mm")
    ax.set_title(f"光路（左邊是前方；鏡頭離地 {o[2]:.0f} mm，沿軸到地面 {g['axis_to_floor_mm']:.0f} mm）", fontsize=13)
    R.show(axs[1, 1], scene(explode=1.0), BR.iso(62, 22), (-200, 420, -190, 480), 1.9)
    axs[1, 1].set_title("組裝：黃色鎖架 → 側殼 → 投影機 → 磚橘投影機艙", fontsize=13)
    R.save(fig, d / "overview.png", "左側投影機艙（選配）", (0, 0, 1, 0.96))


def main() -> None:
    if "--images" in sys.argv:
        images()
        return
    r = run()
    (OUT / "stl").mkdir(parents=True, exist_ok=True)
    for p in print_parts():
        to_trimesh(p.printable()).export(OUT / "stl" / f"{p.key}.stl")
    (OUT / "envelope.json").write_text(json.dumps(r, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(r, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
