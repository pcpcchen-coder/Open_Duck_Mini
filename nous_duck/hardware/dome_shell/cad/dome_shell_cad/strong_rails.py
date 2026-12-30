"""加強版鎖架：掛在骨盆架頂上、踩在支撐座上、左右用前橫桿互鎖。設計 v0、未列印、未實機。

    python -m dome_shell_cad.strong_rails            # 檢查，寫到 ../strong_rails/envelope.json 與 stl/
    python -m dome_shell_cad.strong_rails --images   # 重畫 ../strong_rails/images/

原本的鎖架只靠兩個舌片（螺絲孔邊各剩 1.5 mm）受力。這裡在原本的鎖架上**加東西**，側殼、側箱、投影機艙的螺絲位置都不變。
"""

from __future__ import annotations

import json
import sys
from functools import lru_cache

import numpy as np

from . import check as C
from . import params as P
from . import parts as PT
from . import projector as J
from . import shape as S
from .deps import BC, BP, BX, Manifold, box, cyl, to_trimesh

OUT = C.OUT.parent / "strong_rails"
Y0, Y1 = BP.RAIL_Y  # 鎖架平板 76.4～79.4

# ---------------------------------------------------------------- 骨盆架與支撐座（[CAD] 履帶 CAD 量出來的）
BRACKET_TOP_Z = 182.11  # 骨盆架平頂：x −41.85～5.05、y 60～72
SADDLE_TOP_Z = 128.7
WING_X = (-60.85, 24.05)  # 支撐座左右翼的後面與前面
SADDLE_FRONT_X = 35.0  # 支撐座中段的前面（|y| < 36）

# ---------------------------------------------------------------- 鉤子：跨過骨盆架頂，內側往下扣
HOOK_X, HOOK_GAP = (-41.0, 4.2), 0.3
LIP_X, LIP_Y, LIP_Z0 = (-34.5, -1.5), (52.3, 59.7), 170.0  # 骨盆架內側的凹處 x −36～0
HOOK_TOP_Z = BP.RAIL_Z[1]  # 197；掛入時要抬高 LIFT，不能碰到機身側牆的下緣（z 217.9）
LIFT = 18.0
RIB_X, RIB_T = (-39.5, -26.0, -12.5, 1.0), 3.0  # 投影機版比較高，鉤子上面用 45° 斜肋接到平板
PROJECTOR_X1 = 38.9  # 投影機版前緣收 1.1 mm：側殼從側面推進來時，原本會擦到

# ---------------------------------------------------------------- 腳：直接踩在支撐座頂面
FOOT_X, FOOT_Y0, FOOT_GAP = ((-60.5, -55.3), (18.5, 23.7)), 60.0, 0.2

# ---------------------------------------------------------------- 前後耳：夾住支撐座的翼；前耳鎖橫桿
EAR_Z = (98.0, 113.0)
FRONT_EAR_X, REAR_EAR_X = (24.4, 31.4), (-66.4, -61.2)
EAR_Y0 = 58.0
BAR_SCREW_Y, BAR_SCREW_Z = (63.0, 73.0), 105.5
BAR_END_X = (31.5, 35.1)  # 橫桿兩端
BAR_MID_X = (35.4, 39.6)  # 中段繞過支撐座前面；圓肚從 x 42 開始
BAR_JOG_Y, BAR_HALF = (39.0, 48.0), 78.0


def _ear(x0: float, x1: float, edge: float) -> Manifold:
    """從平板往前（或往後）伸，再往內彎的耳。上方 45° 收，倒過來印不用支撐。"""
    z0, z1 = EAR_Z
    rise = Y1 - EAR_Y0
    m = Manifold.batch_hull([box(x0, x1, EAR_Y0, Y1, z0, z1), box(x0, x1, Y1 - 0.1, Y1, z0, z1 + rise)])
    far, reach = (x1, x1 - edge) if x1 > edge else (x0, edge - x0)
    a, b = sorted((far, far - 0.1 * np.sign(far - edge)))
    c, d = sorted((edge, edge - 3 * np.sign(far - edge)))
    return m + Manifold.batch_hull([box(a, b, Y0, Y1, z0, z1 + rise), box(c, d, Y0, Y1, z0, z1 + rise + reach)])


def reinforce(rail: Manifold) -> Manifold:
    """在左鎖架上加鉤子、腳、前後耳。"""
    under = BRACKET_TOP_Z + HOOK_GAP
    m = rail + box(*HOOK_X, LIP_Y[0], Y1, under, HOOK_TOP_Z)
    if rail.bounding_box()[5] > HOOK_TOP_Z + 1:
        reach = Y0 - LIP_Y[0]
        flat = rail.trim_by_plane([0, -1, 0], -Y1)
        outline = Manifold.batch_hull([flat.trim_by_plane([0, 0, 1], HOOK_TOP_Z - 20)])  # 平板上半部的外框
        ribs = box(*HOOK_X, Y0, Y1, HOOK_TOP_Z - 0.1, HOOK_TOP_Z + reach)
        for x in RIB_X:
            ribs += Manifold.batch_hull([box(x - RIB_T / 2, x + RIB_T / 2, LIP_Y[0], Y0 + 0.1, HOOK_TOP_Z - 0.1, HOOK_TOP_Z), box(x - RIB_T / 2, x + RIB_T / 2, Y0, Y0 + 0.1, HOOK_TOP_Z - 0.1, HOOK_TOP_Z + reach)])
        m += ribs ^ outline.scale([1, 40, 1]).translate([0, -39 * Y0, 0])
    m += box(*LIP_X, *LIP_Y, LIP_Z0, under + 0.1)
    for x0, x1 in FOOT_X:
        m += box(x0, x1, FOOT_Y0, Y0 + 0.1, SADDLE_TOP_Z + FOOT_GAP, BP.HIP_FOOT_TOP_Z + 1)
    m += _ear(*FRONT_EAR_X, BP.RAIL_X[1]) + _ear(*REAR_EAR_X, BP.RAIL_X[0])
    for y in BAR_SCREW_Y:
        m -= cyl("x", (0, y, BAR_SCREW_Z), BP.INSERT_D / 2, FRONT_EAR_X[1] - BP.INSERT_DEPTH, FRONT_EAR_X[1] + 1, 32)
    return m


@lru_cache(maxsize=1)
def rail_left() -> Manifold:
    return reinforce(BX.rail_left())


@lru_cache(maxsize=1)
def rail_left_projector() -> Manifold:
    return reinforce(J.rail().trim_by_plane([-1, 0, 0], -PROJECTOR_X1))


@lru_cache(maxsize=1)
def cross_bar() -> Manifold:
    """左右互鎖的前橫桿。平放印，受力順著線。"""
    z = EAR_Z
    m = box(*BAR_MID_X, -BAR_JOG_Y[1], BAR_JOG_Y[1], *z)
    for s in (1, -1):
        m += box(*BAR_END_X, *sorted((s * BAR_JOG_Y[0], s * BAR_HALF)), *z)
        m += box(BAR_END_X[0], BAR_MID_X[1], *sorted((s * BAR_JOG_Y[0], s * BAR_JOG_Y[1])), *z)
        for y in BAR_SCREW_Y:
            x = BAR_END_X[1]
            m -= cyl("x", (0, s * y, BAR_SCREW_Z), BP.M3_CLEAR / 2, BAR_END_X[0] - 1, x + 1, 32)
            m -= Manifold.batch_hull([cyl("x", (0, s * y, BAR_SCREW_Z), r, a, a + 0.01, 32) for r, a in ((BP.M3_CLEAR / 2, x - BP.M3_CSK_H), (BP.M3_CSK_D / 2, x))])
    return m


def print_parts() -> list[PT.Part]:
    return [
        PT.Part("rail_left_strong", rail_left(), (180, 0, 0), "上緣朝下"),
        PT.Part("rail_right_strong", BX._mirror(rail_left()), (180, 0, 0), "上緣朝下"),
        PT.Part("rail_left_projector_strong", rail_left_projector(), (180, 0, 0), "上緣朝下"),
        PT.Part("rail_cross_bar", cross_bar(), (0, 0, 0), "平放"),
    ]


# ------------------------------------------------------------------ 檢查
def sets() -> dict[str, dict[str, Manifold]]:
    """三種搭配：箱型外殼、圓頂外殼、圓頂外殼加左側投影機艙。"""
    left, right = rail_left(), BX._mirror(rail_left())
    out = {"box_shell": dict(BX.placed()), "dome_shell": dict(S.body_parts()), "dome_projector": {**J.body_parts(), "projector": J.projector()}}
    for k, v in out.items():
        v["rail_left"] = rail_left_projector() if k == "dome_projector" else left
        v["rail_right"], v["cross_bar"] = right, cross_bar()
    return out


def obstacles() -> dict[str, list[Manifold]]:
    """車、支撐座、骨盆架的真實形狀。機身的側面在骨盆那一段是開的，用各零件的外框會誤判，見 body_hits。"""
    return {k: list(v) for k, v in BC.cart_solids().items()}


@lru_cache(maxsize=1)
def body_points() -> np.ndarray:
    """機身零件（含髖舵機）與補強版底殼的表面取樣點，間隔約 1 mm。"""
    import trimesh

    ms = [trimesh.Trimesh(p.vertices, p.faces) for p in BC.track_duck().parts]
    ref = next(trimesh.Trimesh(p.vertices, p.faces) for p in BC.track_duck().parts if p.name == "body_middle_bottom")
    strong = trimesh.load(C.OUT.parents[1] / "belly_bottom" / "stl" / "body_middle_bottom_strong_hrib.stl")
    strong.apply_translation([ref.bounds[0][0] - strong.bounds[0][0], ref.bounds.mean(0)[1] - strong.bounds.mean(0)[1], ref.bounds[1][2] - strong.bounds[1][2]])
    pts = []
    for m in [*ms, strong]:
        if m.bounds[1][2] > 95 and m.bounds[0][2] < 235:
            pts.append(trimesh.sample.sample_surface(m, max(200, int(m.area)), seed=0)[0])
    return np.vstack(pts)


def body_hits(m: Manifold, shift=(0.0, 0.0, 0.0)) -> int:
    """機身的取樣點落在零件裡面幾個。"""
    b = np.array(m.bounding_box()).reshape(2, 3)
    p = body_points() - np.array(shift)
    p = p[np.all((p > b[0]) & (p < b[1]), axis=1)]
    return int(to_trimesh(m).contains(p).sum()) if len(p) else 0


def overlaps() -> dict[str, float]:
    out, ob = {}, obstacles()
    for name, ps in sets().items():
        for k in ("rail_left", "rail_right", "cross_bar"):
            for o, ms in {**ob, **{n: [m] for n, m in ps.items() if n != k}}.items():
                v = sum(float((ps[k] ^ m).volume()) for m in ms)
                if v > 0.1:
                    out[f"{name}: {k} × {o}"] = round(v, 1)
    return out


def drop_in() -> list:
    """鎖架先在外側抬高 LIFT、往內推，再往下掛。逐段檢查會不會碰到車或機身。"""
    path = [(0, y, LIFT) for y in (30, 24, 18, 12, 8, 4, 0)] + [(0, 0, z) for z in (15, 12, 9, 6, 4, 2, 1, 0)]
    hits, ob = [], obstacles()
    for n, m in (("rail_left", rail_left()), ("rail_left_projector", rail_left_projector())):
        for d in path:
            t = m.translate(list(d))
            for k, ms in ob.items():
                if sum(float((t ^ x).volume()) for x in ms) > 0.5:
                    hits.append([n, d, k])
            if body_hits(m, d):
                hits.append([n, d, "body"])
    return hits


def side_and_front_in() -> list:
    """側殼從側面推、圓肚（含燈座）從前面推，會不會碰到加強的部分。"""
    from . import belly_window as W

    hits = []
    for name, ps in sets().items():
        rails = {k: ps[k] for k in ("rail_left", "rail_right", "cross_bar")}
        moving = {k: (0, 1 if "left" in k else -1) for k in ps if k.startswith("side_")}
        moving |= {k: (1, 0) for k in ("belly", "front_skirt") if k in ps}
        items = {**{k: ps[k] for k in moving}}
        if "belly" in ps:
            items["belly_lamp"] = Manifold.batch_boolean([W.belly(), W.seat(), *W.lamp().values()], _add())
            moving["belly_lamp"] = (1, 0)
        for k, (dx, dy) in moving.items():
            for d in (0, 1, 2, 5, 10, 15, 20, 30, 40):
                for r, m in rails.items():
                    if float((items[k].translate([dx * d, dy * d, 0]) ^ m).volume()) > 0.5:
                        hits.append([name, k, d, r])
    return hits


def _add():
    from manifold3d import OpType

    return OpType.Add


def bearing_mm2() -> dict[str, float]:
    """往下壓 1 mm 時，鎖架壓在骨盆架與支撐座上的面積（mm²，一邊）。"""
    ob = obstacles()
    out = {}
    for n, m in (("old", BX.rail_left()), ("strong", rail_left())):
        down = m.translate([0, 0, -1.0])
        for k in ("hip_bracket", "saddle_legless"):
            hit = Manifold.compose([x ^ down for x in ob[k]])
            out[f"{n}_on_{k}"] = round(float(hit.project().area()), 0) if hit.volume() > 0.01 else 0.0
    return out


def strength() -> dict:
    """拉住側殼上排螺絲往外扯 50 N（約 5 公斤力）時的名目應力。手算梁公式，沒有算孔邊集中、層間弱化與衝擊。"""
    f, zp = 50.0, BP.ARM_SCREW_Z[1]
    pivot = BP.RAIL_Z[0]  # 鎖架下緣頂著支撐座側面，當支點
    tongue_z = BP.HIP_FOOT_TOP_Z + BP.TONGUE_T / 2
    pull = f * (zp - pivot) / (tongue_z - pivot)
    net = 2 * (2 * BP.TONGUE_R - BP.M3_CLEAR) * BP.TONGUE_T  # 兩個舌片，螺絲孔兩側
    lip_z = (LIP_Z0 + BRACKET_TOP_Z) / 2
    hook = f * (zp - pivot) / (lip_z - pivot)
    w, t = LIP_X[1] - LIP_X[0], LIP_Y[1] - LIP_Y[0]
    arm = BRACKET_TOP_Z + HOOK_GAP - lip_z
    return {
        "pull_n": f,
        "old_tongue_force_n": round(pull, 0),
        "old_tongue_net_area_mm2": round(net, 1),
        "old_tongue_stress_mpa": round(pull / net, 1),
        "hook_force_n": round(hook, 0),
        "hook_lip_section_mm": [w, round(t, 1)],
        "hook_lip_stress_mpa": round(6 * hook * arm / (w * t * t) + 0.0, 1),
        "hook_lip_shear_mpa": round(1.5 * hook / (w * t), 1),
    }


def run() -> dict:
    pr = {}
    for p in print_parts():
        m = p.printable()
        b = m.bounding_box()
        tot, worst = PT.unsupported_mm2(m)
        pr[p.key] = {"size_mm": [round(b[i + 3] - b[i], 1) for i in range(3)], "unsupported_mm2": [round(tot, 0), round(worst, 0)], "weight_g": round(BC.grams(p.solid), 1)}
    return {
        "old_weight_g": {"rail": round(BC.grams(BX.rail_left()), 1), "rail_left_projector": round(BC.grams(J.rail()), 1)},
        "print": pr,
        "overlaps_mm3": overlaps(),
        "drop_in_hits": drop_in(),
        "shell_slide_in_hits": side_and_front_in(),
        "body_points_inside": {k: body_hits(m) for k, m in (("rail_left", rail_left()), ("rail_left_projector", rail_left_projector()), ("cross_bar", cross_bar()))},
        "bearing_area_mm2": bearing_mm2(),
        "strength": strength(),
    }


def images() -> None:
    from . import render as R
    from .render import BR, plt

    left, right, bar = rail_left_projector(), BX._mirror(rail_left()), cross_bar()
    ob = obstacles()
    car = [(BR.tris(m), "#8d9196") for k in ("saddle_legless", "chassis") for m in ob[k]] + [(BR.tris(m), "#b5483c") for m in ob["hip_bracket"]]

    def section(ax, m, x, color, sign=1):
        for poly in m.rotate([0, -90, 0]).slice(x).to_polygons():
            q = np.asarray(poly)
            ax.fill(q[:, 1], -q[:, 0], color=color, ec="#333", lw=0.8)

    d = OUT / "images"
    d.mkdir(parents=True, exist_ok=True)
    fig, axs = plt.subplots(2, 3, figsize=(21, 14))
    R.show(axs[0, 0], [(BR.tris(BX.rail_left()), "#a9afb5")], BR.iso(205, 18), (-140, 0, 40, 200), 3.0)
    axs[0, 0].set_title("原本：只靠兩個小舌片", fontsize=14)
    R.show(axs[0, 1], [(BR.tris(rail_left()), R.HILITE)], BR.iso(205, 18), (-140, 0, 40, 200), 3.0)
    axs[0, 1].set_title("加強：上面鉤子、下面兩隻腳、前後耳", fontsize=14)
    ax = axs[0, 2]
    for k, c in (("saddle_legless", "#b9bcc0"), ("hip_bracket", "#b5483c")):
        for m in ob[k]:
            section(ax, m, -20.0, c)
    section(ax, rail_left(), -20.0, R.HILITE)
    section(ax, S.body_parts()["side_shell_left"], -20.0, R.SHELL)
    ax.set_xlim(35, 118)
    ax.set_ylim(88, 212)
    ax.set_aspect("equal")
    ax.set_title("中間切開（右邊是鴨子的左外側）：鉤子跨在骨盆架頂上", fontsize=14)
    ax.annotate("鉤子壓在骨盆架頂", xy=(66, 183), xytext=(74, 206), fontsize=12, arrowprops=dict(arrowstyle="->"))
    ax.annotate("內側往下扣，\n往外拉不會掉", xy=(56, 173), xytext=(37, 202), fontsize=12, arrowprops=dict(arrowstyle="->"))
    lift = [(BR.tris(left.translate([0, 0, 70])), R.HILITE), (BR.tris(right.translate([0, 0, 70])), R.HILITE), (BR.tris(bar.translate([60, 0, 0])), R.ACCENT)]
    R.show(axs[1, 0], car + lift, BR.iso(38, 24), (-190, 190, -50, 330), 2.0)
    axs[1, 0].set_title("裝法：兩片由上往下掛，再從前面鎖橫桿", fontsize=14)
    R.show(axs[1, 1], car + [(BR.tris(left), R.HILITE), (BR.tris(right), R.HILITE), (BR.tris(bar), R.ACCENT)], BR.iso(38, 24), (-150, 150, -30, 270), 2.4)
    axs[1, 1].set_title("裝好：磚橘色橫桿把左右鎖在一起（左片是投影機版）", fontsize=14)
    R.show(axs[1, 2], [(BR.tris(rail_left_projector()), R.HILITE)], BR.iso(205, 18), (-155, 15, 40, 250), 2.6)
    axs[1, 2].set_title("投影機版左鎖架", fontsize=14)
    R.save(fig, d / "overview.png", "加強版鎖架", (0, 0, 1, 0.96))


def main() -> None:
    if "--images" in sys.argv:
        images()
        return
    (OUT / "stl").mkdir(parents=True, exist_ok=True)
    for p in print_parts():
        to_trimesh(p.printable()).export(OUT / "stl" / f"{p.key}.stl")
    text = json.dumps(run(), ensure_ascii=False, indent=1)
    (OUT / "envelope.json").write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
