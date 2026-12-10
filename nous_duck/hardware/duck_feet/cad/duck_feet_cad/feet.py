"""鴨掌：套在上游腳掌前端的蹼，蹼比鞋底高 6 mm（只做外觀，平常不碰地）。

座標：上游 MJCF 裡腳的 body 座標（`foot_assembly`；左右腳的 body 座標相同），單位 mm。
- x：前後，腳尖在 +x。
- y：上下，鞋底最低點在 y = −38.8（站著時就是地板）。
- z：左右。`foot_side`（有兩個橫向螺絲孔那片）在 z 30～42；`foot_top` 的外側板在 z −5～0。
  左腳往外是 −z（`foot_side` 在內側），右腳往外是 +z（`foot_side` 在外側）。

零件三段，一體列印：
1. 側板：貼在 `foot_side` 外面（從 z 42.3 起，PETG 版厚 2.4、TPU 版厚 3.6），兩個凸台塞進上游的
   Ø6.5 沉頭孔，用加長的原規格螺絲穿過側板、`foot_side`，鎖回 `foot_top` 的導孔（上游原本那兩顆的位置）。
2. 腳尖罩：包住腳尖的上面和前面（不包底下、不包外側），擋住蹼被頂起來時的轉動。
3. 蹼：腳尖往前約 38 mm、往外約 14 mm，底面比鞋底高 6 mm；上面三條「腳趾」肋。

兩種版本（`Variant`）：PETG（硬）與 TPU（軟）。TPU 版側板加厚、螺絲頭下墊墊圈，腳尖罩內頂改成
50° 的斜屋頂，列印不用支撐（TPU 的支撐很難拆）。

鞋底（TPU）和足底開關完全不碰。上游檔案唯讀：從 `mini_bdx/robots/open_duck_mini_v2/robot.xml`
與同目錄的 STL 取幾何，不修改。
"""

from __future__ import annotations

import functools
from dataclasses import dataclass
from pathlib import Path

import mujoco
import numpy as np
import trimesh
from manifold3d import CrossSection, JoinType, Manifold, Mesh
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

REPO_ROOT = Path(__file__).resolve().parents[5]
ROBOT_XML = REPO_ROOT / "mini_bdx/robots/open_duck_mini_v2/robot.xml"
FOOT_MESHES = ("foot_top", "foot_side", "foot_bottom_pla", "foot_bottom_tpu")
SEG = 48

# --------------------------------------------------------------------------- 參數（mm）
CLEAR = 0.4  # 和上游腳掌之間的間隙
WALL = 2.4  # 罩子與側板厚度
WEB_LIFT = 6.0  # 蹼底面比鞋底高多少（模擬：6 mm 時走路碰地 < 4%）
WEB_T = 4.0  # 蹼厚
HOOD_X0 = 50.0  # 腳尖罩從 x 50 開始往前包
STRAP_X0 = -34.0  # 側板後端
STRAP_TOP_Y = -12.5  # 側板上緣
TOE_RIB_W = 3.0
TOE_RIB_H = 3.0
#: 上游 foot_side 的兩個橫向螺絲孔（x, y）：Ø3.5 穿孔＋Ø6.5 沉頭（z 35.5～41.9），
#: 鎖進 foot_top 的 Ø2 導孔（z 8.5～24.5）。數值由測試從上游網格核對。
SCREW_XY = ((45.8, -19.33), (-27.18, -19.33))
SCREW_HOLE_D = 3.5
CBORE_D = 6.5
CBORE_Z0 = 35.9  # 沉頭孔底（切片在 35 是 Ø3.5、36 是 Ø6.5；最近點量到孔底約 35.9）
PILOT_Z = (8.5, 24.5)  # foot_top 導孔範圍
BOSS_D = 5.9
BOSS_Z0 = 36.3
FOOT_SIDE_Z1 = 41.9
FOOT_TOP_Z0 = -5.0
SIDE_Z0 = FOOT_SIDE_Z1 + CLEAR  # 側板內面（貼 foot_side 那面）
BOTTOM_EPS = 0.02
SIDE_Z1 = SIDE_Z0 + WALL  # 側板外面（螺絲頭貼這面）

#: 蹼的輪廓（x, v），v 是往外為正、以鞋底左右中心為 0；和 sim/walk_sim/foot_compare.py 的「web」同尺寸，
#: 前緣做成三個腳趾、中間內凹。
TOE_TIPS = ((98.0, -20.5), (103.0, 8.0), (95.5, 32.5))
WEB_BACK_X = 60.0


@dataclass(frozen=True)
class Variant:
    name: str
    material: str
    strap_wall: float  # 側板厚
    #: 腳尖罩內頂的最小斜度（tan，離水平面）；None＝照腳尖頂面的形狀（約 33°，要支撐）。
    roof_slope: float | None
    washer_t: float  # 螺絲頭下的墊圈厚（算螺絲長度用）
    recommended_screw_mm: int
    density_g_cm3: float


PETG = Variant("petg", "PETG（PLA 也可以，但蹼比較容易斷）", WALL, None, 0.0, 30, 1.27)
#: TPU：側板加厚 1.2 mm（螺絲夾得住、比較不會被壓扁鬆掉），內頂 50°（tan 50° ≈ 1.19）。
TPU = Variant("tpu", "TPU（95A 左右；和原本鞋底同一種就可以）", 3.6, 1.19, 0.5, 35, 1.21)
VARIANTS = {v.name: v for v in (PETG, TPU)}


@dataclass(frozen=True)
class FootGeom:
    meshes: dict  # name -> trimesh（腳 body 座標，mm）
    sole_bottom_y: float
    z_center: float  # 鞋底左右中心（body z）
    half_width: float  # 鞋底外形半寬
    toe_x: float  # 鞋底最前端


@functools.lru_cache(maxsize=1)
def foot_geom() -> FootGeom:
    m = mujoco.MjModel.from_xml_path(str(ROBOT_XML))
    body = m.body("foot_assembly").id
    out = {}
    for g in range(m.ngeom):
        if m.geom_bodyid[g] != body or m.geom_type[g] != mujoco.mjtGeom.mjGEOM_MESH:
            continue
        mid = m.geom_dataid[g]
        name = m.mesh(mid).name
        v = m.mesh_vert[m.mesh_vertadr[mid] : m.mesh_vertadr[mid] + m.mesh_vertnum[mid]].astype(float)
        f = m.mesh_face[m.mesh_faceadr[mid] : m.mesh_faceadr[mid] + m.mesh_facenum[mid]]
        R = np.zeros(9)
        mujoco.mju_quat2Mat(R, m.geom_quat[g])
        out[name] = trimesh.Trimesh((v @ R.reshape(3, 3).T + m.geom_pos[g]) * 1000.0, f, process=True)
    tpu = out["foot_bottom_tpu"]
    lo, hi = tpu.bounds
    return FootGeom(out, float(lo[1]), float((lo[2] + hi[2]) / 2), float((hi[2] - lo[2]) / 2), float(hi[0]))


def side_profile() -> Polygon:
    """整隻腳掌往 z 方向投影的外形（x, y），孔洞填滿。"""
    g = foot_geom()
    polys = []
    for name, t in g.meshes.items():
        lo, hi = t.bounds
        for z in np.linspace(lo[2] + 0.2, hi[2] - 0.2, 12):
            s = t.section(plane_origin=[0, 0, z], plane_normal=[0, 0, 1])
            if s is None:
                continue
            for e in s.discrete:
                if len(e) >= 4:
                    p = Polygon(e[:, :2])
                    if p.is_valid and p.area > 1:
                        polys.append(Polygon(p.exterior))
    u = unary_union(polys)
    if u.geom_type != "Polygon":
        u = max(u.geoms, key=lambda p: p.area)
    return Polygon(u.exterior).simplify(0.05)


# --------------------------------------------------------------------------- manifold 小工具
def _cs(poly: Polygon) -> CrossSection:
    pts = np.asarray(poly.exterior.coords)[:-1]
    if Polygon(pts).exterior.is_ccw is False:
        pts = pts[::-1]
    return CrossSection([pts.tolist()])


def extrude_xy_z(poly: Polygon, z0: float, z1: float) -> Manifold:
    """(x, y) 多邊形沿 z 擠出。"""
    return _cs(poly).extrude(z1 - z0).translate([0, 0, z0])


def extrude_xz_y(poly_xz: Polygon, y0: float, y1: float) -> Manifold:
    """(x, z) 多邊形沿 y 擠出：截面用 (x, −z) 擠出後繞 x 轉 −90°，(X, Y, Z) → (X, Z, −Y)。"""
    flipped = Polygon([(x, -z) for x, z in np.asarray(poly_xz.exterior.coords)[:-1]])
    return _cs(flipped).extrude(y1 - y0).rotate([-90, 0, 0]).translate([0, y0, 0])


def box(x0, x1, y0, y1, z0, z1) -> Manifold:
    return Manifold.cube([x1 - x0, y1 - y0, z1 - z0]).translate([x0, y0, z0])


def cyl_z(x: float, y: float, r: float, z0: float, z1: float) -> Manifold:
    return Manifold.cylinder(z1 - z0, r, r, SEG).translate([x, y, z0])


def to_trimesh(m: Manifold) -> trimesh.Trimesh:
    mesh = m.to_mesh()
    return trimesh.Trimesh(np.asarray(mesh.vert_properties)[:, :3].astype(np.float64), np.asarray(mesh.tri_verts), process=False)


def from_trimesh(t: trimesh.Trimesh) -> Manifold:
    return Manifold(Mesh(vert_properties=np.asarray(t.vertices, dtype=np.float32), tri_verts=np.asarray(t.faces, dtype=np.uint32)))


# --------------------------------------------------------------------------- 零件
def web_outline_v() -> Polygon:
    """蹼的輪廓（x, v）。三個腳趾尖，腳趾之間的前緣往後凹。"""
    g = foot_geom()
    hw = g.half_width
    (x1, v1), (x2, v2), (x3, v3) = TOE_TIPS
    pts = [
        (WEB_BACK_X, -hw - 2.0),
        (x1 - 10, -hw - 2.0),
        (x1, v1),
        (x1 - 6, (v1 + v2) / 2),  # 腳趾之間往後凹
        (x2, v2),
        (x3 - 4, (v2 + v3) / 2 - 1),
        (x3, v3),
        (g.toe_x + 4, hw + 14.0),
        (WEB_BACK_X, hw + 8.0),
    ]
    p = Polygon(pts)
    return p.buffer(-2.5, join_style="mitre").buffer(2.5, quad_segs=8)


def toe_ribs_v() -> list[LineString]:
    """三條腳趾肋的中心線（x, v）：從腳尖罩前面往三個腳趾尖。"""
    g = foot_geom()
    base_x = g.toe_x + 1.0
    lines = []
    for (tx, tv), bv in zip(TOE_TIPS, (-12.0, 0.0, 12.0)):
        d = np.array([tx - base_x, tv - bv])
        end = np.array([tx, tv]) - d / np.linalg.norm(d) * 7.0
        lines.append(LineString([(base_x, bv), tuple(end)]))
    return lines


def _v_to_z(poly_v: Polygon, side: str) -> Polygon:
    g = foot_geom()
    sign = -1.0 if side == "left" else 1.0
    return Polygon([(x, g.z_center + sign * v) for x, v in np.asarray(poly_v.exterior.coords)[:-1]])


def side_z1(v: Variant = PETG) -> float:
    """側板外面（螺絲頭／墊圈貼這面）的 z。"""
    return SIDE_Z0 + v.strap_wall


def hood_cavity_xy(v: Variant = PETG) -> Polygon:
    """腳尖罩裡面要挖空的範圍（x, y）：腳掌側面輪廓＋間隙；TPU 版在 x ≥ 50 把內頂墊高成斜屋頂。

    屋頂高度 r(x) = min(L(x), R(x))，L(x) = max_{50≤x'≤x} c(x') + s·(x − x')，
    R(x) = max_{x'≥x} c(x') + s·(x' − x)；c 是腳尖頂面（含間隙）。r ≥ c，而且兩邊斜度都至少 s。
    """
    base = side_profile().buffer(CLEAR, quad_segs=8)
    if v.roof_slope is None:
        return base
    s = v.roof_slope
    x1 = base.bounds[2]
    xs = np.arange(HOOD_X0 - 0.5, x1 + 1e-9, 0.25)
    c = []
    for x in xs:
        cut = base.intersection(LineString([(x, -200), (x, 200)]))
        c.append(cut.bounds[3] if not cut.is_empty else -200.0)
    c = np.array(c)
    left = np.maximum.accumulate(c - s * xs) + s * xs
    right = (np.maximum.accumulate((c + s * xs)[::-1]))[::-1] - s * xs
    r = np.minimum(left, right)
    pts = list(zip(xs, r))
    # 屋脊：L 與 R 交叉的那一格補上精確的交點，免得取樣在屋脊留下一小段平頂（平頂朝下就是懸空）。
    d = left - right
    k = int(np.argmax(d >= 0))
    if 0 < k and d[k - 1] < 0:
        xa = xs[k - 1] + (right[k - 1] - left[k - 1]) / (2 * s)
        pts = pts[:k] + [(xa, left[k - 1] + s * (xa - xs[k - 1]))] + pts[k:]
    y_low = foot_geom().sole_bottom_y - 5.0
    roof = Polygon([(xs[0], y_low), *pts, (xs[-1], y_low)])
    return unary_union([base, roof.buffer(0)])


def build_web(side: str, v: Variant = PETG) -> Manifold:
    """左右的差別只有蹼往哪邊張：左腳往 −z、右腳往 +z。側板都在 foot_side 那側（+z）。

    裝法：零件從 +z 那側（foot_side 那面）沿著螺絲方向橫著推上去。腳尖罩只有上面和前面、
    −z 那側是開的（封起來就套不進去：腳會被夾在罩壁和側板中間），所以罩子是腳掌側面輪廓
    沿 z 擠出的殼，橫推時一路都不碰腳；最後兩個凸台滑進沉頭孔。
    """
    if side not in ("left", "right"):
        raise ValueError(side)
    g = foot_geom()
    prof = side_profile()
    za, zb = FOOT_TOP_Z0 - CLEAR, FOOT_SIDE_Z1 + CLEAR  # 腳掌左右兩面（含間隙）
    # 罩子與側板的下緣比蹼的底面高 BOTTOM_EPS（0.02 mm，切片時仍在第一層、一起貼床），
    # 免得幾個零件的底面完全共面（見下面的說明）。
    y_bottom = g.sole_bottom_y + WEB_LIFT + BOTTOM_EPS
    # 組合順序刻意安排成「沒有兩個零件的面完全重合」：重合的面做布林運算會留下重疊的邊，
    # 存成 STL 讀回來就不封閉。
    #   1. 罩子（實心外形，x ≥ 50）＋蹼＋肋，一起挖掉腳掌輪廓（−z 那端挖到底：蹼在腳旁邊的部分
    #      也要挖掉，不然橫推時會卡；+z 那端比罩子多 0.7 mm）。
    #   2. 再加側板（從 zb 到 SIDE_Z1；在 x ≥ 49.7 的外形比罩子大 0.3 mm）。
    #   3. 凸台、螺絲孔。
    cav_xy = hood_cavity_xy(v)
    cavity = extrude_xy_z(cav_xy, -100.0, zb + 1.0)
    outer_xy = cav_xy.buffer(WALL, quad_segs=8)
    hood_poly = outer_xy.intersection(Polygon([(HOOD_X0, y_bottom), (200, y_bottom), (200, 100), (HOOD_X0, 100)]))
    hood = extrude_xy_z(hood_poly, za, zb + 0.3)

    y0 = g.sole_bottom_y + WEB_LIFT
    web = extrude_xz_y(_v_to_z(web_outline_v(), side), y0, y0 + WEB_T)
    ribs = Manifold()
    for ln in toe_ribs_v():
        rib = _v_to_z(Polygon(ln.buffer(TOE_RIB_W / 2, quad_segs=8).exterior), side)
        ribs = ribs + extrude_xz_y(rib, y0 + WEB_T - 0.5, y0 + WEB_T + TOE_RIB_H)
    part = (hood + web + ribs) - cavity

    hood_side = cav_xy.buffer(WALL + 0.3, quad_segs=8).intersection(Polygon([(HOOD_X0 - 0.3, y_bottom), (200, y_bottom), (200, 100), (HOOD_X0 - 0.3, 100)]))
    strap_back = Polygon([(STRAP_X0, y_bottom), (HOOD_X0 + 5, y_bottom), (HOOD_X0 + 5, STRAP_TOP_Y), (STRAP_X0, STRAP_TOP_Y)]).buffer(-3, join_style="mitre").buffer(3, quad_segs=8)
    side_poly = unary_union([strap_back.intersection(Polygon([(-200, y_bottom), (HOOD_X0 + 1, y_bottom), (HOOD_X0 + 1, 100), (-200, 100)])), hood_side])
    part = part + extrude_xy_z(side_poly, zb, side_z1(v))

    part = part + cyl_z(*SCREW_XY[0], BOSS_D / 2, BOSS_Z0, zb + 0.5) + cyl_z(*SCREW_XY[1], BOSS_D / 2, BOSS_Z0, zb + 0.5)
    for x, y in SCREW_XY:
        part = part - cyl_z(x, y, SCREW_HOLE_D / 2 + 0.05, BOSS_Z0 - 1, side_z1(v) + 1)
    return part


def screw_length_range(v: Variant = PETG) -> tuple[float, float]:
    """換用的螺絲長度（螺絲頭下到螺尖）：至少咬進導孔 8 mm，不超過導孔底（含墊圈厚）。"""
    head_seat = side_z1(v) + v.washer_t
    return head_seat - (PILOT_Z[1] - 8.0), head_seat - PILOT_Z[0]


def print_orientation(m: Manifold) -> Manifold:
    """列印方向：蹼的底面（−y）貼床，蹼、側板下緣、腳尖罩下緣都在床上。

    繞 x 轉 +90°：(X, Y, Z) → (X, −Z, Y)，新的 z 就是原本的 y。
    """
    out = m.rotate([90, 0, 0])
    lo = np.asarray(out.bounding_box()[:3])
    return out.translate((-lo).tolist())


def collision_hulls(side: str, v: Variant = PETG) -> list[np.ndarray]:
    """給模擬用的凸包（腳 body 座標，m）：蹼＋肋、腳尖罩、側板各一塊。

    凸包會比實際零件胖（例如腳尖罩的凸包把腳尖也包進去），只拿來算和地板、小腿的碰撞；
    最低點和實際零件一樣。
    """
    part = build_web(side, v)
    g = foot_geom()
    pieces = [
        part ^ box(g.toe_x - 2, 300, -100, 100, -200, 200),  # 蹼（含罩子前面）
        part ^ box(HOOD_X0 - 1, g.toe_x - 2, -100, 100, -200, 200),  # 腳尖罩
        part ^ box(-200, HOOD_X0 - 1, -100, 100, SIDE_Z0 - 0.01, 200),  # 側板（不含塞在沉頭孔裡的凸台，凸台碰不到別的東西）
    ]
    out = []
    for p in pieces:
        t = to_trimesh(p)
        out.append(np.asarray(t.convex_hull.vertices) / 1000.0)
    return out
