"""包絡檢查與代價估計（做法和箱型外殼相同，共用它的姿勢、估重與載入程式）。

    cd nous_duck/hardware/dome_shell/cad
    python -m dome_shell_cad.check      # 印出摘要，寫到 ../envelope.json 與 ../stl/

全部是**幾何與估重**，沒有列印、沒有實機。
"""

from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path

import numpy as np
import trimesh

from . import params as P
from . import shape as S
from .deps import BC, BX, Manifold, box, from_trimesh, hp, to_trimesh

OUT = Path(__file__).resolve().parents[2] / "envelope.json"
STL = OUT.parent / "stl"
POSES, YAWS, G = BC.POSES, BC.YAWS, BC.G


def _verts(m: Manifold) -> np.ndarray:
    return np.asarray(m.to_mesh().vert_properties)[:, :3]


@lru_cache(maxsize=1)
def head_points() -> np.ndarray:
    return np.vstack([BC.head_points(False), BC.sample(S.crown().simplify(0.2))])


# ------------------------------------------------------------------ 尺寸與重量
def sizes() -> dict:
    h = BC.head_pose()
    h.set({})
    skip = ("head_assembly", "left_antenna_holder", "right_antenna_holder")
    now = [_verts(m) for ms in BC.cart_solids().values() for m in ms]
    now += [p.vertices for p in BC.track_duck().parts if p.body not in skip]
    now += [h.to_cart(BC.head_points(False))]
    shell = [_verts(m) for m in S.body_parts().values()]
    lwh = lambda b: [round(float(v), 1) for v in b[1] - b[0]]  # noqa: E731
    # BC._bbox 是箱型外殼的私有函式，這裡唯讀借用
    before = BC._bbox(now)
    sb = BC._bbox(shell)
    return {
        "whole_before_lwh_mm": lwh(before),
        "whole_after_lwh_mm": lwh(BC._bbox([before, *shell, h.to_cart(_verts(S.crown()))])),
        "body_cover_lwh_mm": lwh(sb),
        "body_cover_bounds_mm": sb.round(1).tolist(),
        "whole_before_bounds_mm": before.round(1).tolist(),
    }


def front_reach() -> dict:
    """圓肚往前伸到哪裡，和箱型外殼的前裙板、履帶前緣比。"""
    x = lambda m: float(m.bounding_box()[3])  # noqa: E731
    belly, skirt = x(S.body_parts()["belly"]), x(BX.placed()["front_skirt"])
    belt = max(x(m) for m in BC.cart_solids()["track_belt"])
    return {
        "belly_front_x_mm": round(belly, 1),
        "box_shell_skirt_front_x_mm": round(skirt, 1),
        "further_forward_than_box_shell_mm": round(belly - skirt, 1),
        "behind_track_front_mm": round(belt - belly, 1),
    }


def masses() -> dict:
    parts = {k: round(BC.grams(m), 1) for k, m in {**S.body_parts(), "crown": S.crown(), "full_dome": S.full_dome()}.items()}
    screws = 16.0  # [估] 和箱型外殼一樣的螺絲與螺母
    return {
        "parts_g": parts,
        "body_hardware_g": screws,
        "body_total_g": round(sum(parts[k] for k in S.body_parts()) + screws, 0),
        "head_crown_g": round(parts["crown"] + 1.0, 0),  # 螺絲加長 2 mm
        "head_full_dome_g": round(parts["full_dome"] + 6.0, 0),
    }


def stability() -> dict:
    from tracks_cad import params as TP
    from tracks_cad.build import DUCK_REAL_KG, DUCK_REAL_KG_PREV, cart_mass_and_com
    from tracks_cad.build import stability as st
    from tracks_cad.parts import build_all

    d = BC.track_duck()
    cart_g, cart_com = cart_mass_and_com(build_all(), "legless")
    up = np.array([0, 0, TP.LEGLESS_LIFT])
    kg, extra, base = DUCK_REAL_KG - d.removed_kg, DUCK_REAL_KG - DUCK_REAL_KG_PREV, DUCK_REAL_KG_PREV - d.removed_kg
    com0, head0 = d.com + up, d.head_com + up
    starts = {"main": com0, "worst_extra_in_head": (base * com0 + extra * head0) / (base + extra)}
    h = BC.head_pose()
    h.set({})
    m = masses()
    ms = list(S.body_parts().values())
    w = np.array([BC.grams(x) for x in ms])
    bc = (np.array([BC.centroid(x) for x in ms]) * w[:, None]).sum(0) / w.sum()
    body = (m["body_total_g"], bc)
    adds = {
        "now": [],
        "body": [body],
        "body_crown": [body, (m["head_crown_g"], h.to_cart(BC.centroid(S.crown()))[0])],
        "body_full_dome": [body, (m["head_full_dome_g"], h.to_cart(BC.centroid(S.full_dome()))[0])],
    }
    out: dict = {}
    for sname, com in starts.items():
        out[sname] = {}
        for aname, add in adds.items():
            tot = kg + sum(g for g, _ in add) / 1000
            c = (kg * com + sum((g / 1000 * np.asarray(p) for g, p in add), np.zeros(3))) / tot
            out[sname][aname] = st(tot, c, cart_g, cart_com)
    out["body_cover_com_mm"] = [round(float(v), 1) for v in bc]
    return out


# ------------------------------------------------------------------ 脖子
def neck_moment() -> dict:
    """頭的重力對兩個俯仰軸的力矩（N·m）。和箱型外殼同一個算法，頸部零件與舵機自重不算。"""
    from head_cad.mass import head_mass
    from head_cad.parts import build_all

    hm = head_mass(build_all())
    kg, com = hm["new_parts_g"]["nominal"] / 1000, np.array(hm["com_head_frame_mm_excl_hardware"])
    m, h = masses(), BC.head_pose()
    adds = {"crown": (m["head_crown_g"] / 1000, BC.centroid(S.crown())), "full_dome": (m["head_full_dome_g"] / 1000, BC.centroid(S.full_dome()))}
    rows: dict = {}
    for name, pose in POSES.items():
        if name == "rest_limit":
            continue
        h.set(pose)
        rows[name] = {}
        for j in ("neck_pitch", "head_pitch"):
            ax = h.joint(j)[0]
            mom = lambda k, c: k * G * (h.to_cart(c)[0][0] - ax) / 1000  # noqa: E731,B023
            now = mom(kg, com)
            rows[name][j] = {"now_nm": round(abs(now), 3), **{a: round(abs(now + mom(*v)), 3) for a, v in adds.items()}}
    held = [n for n in rows if n != "rest"]
    worst = max(held, key=lambda n: rows[n]["neck_pitch"]["now_nm"])
    w = rows[worst]["neck_pitch"]
    h.set(POSES[worst])
    arm = (h.to_cart(BC.centroid(S.crown()))[0][0] - h.joint("neck_pitch")[0]) / 1000
    return {
        "head_now_g": round(kg * 1000, 0),
        "poses": rows,
        "worst_held_pose": worst,
        "crown_increase_pct": round(100 * (w["crown"] / w["now_nm"] - 1), 1),
        "full_dome_increase_pct": round(100 * (w["full_dome"] / w["now_nm"] - 1), 1),
        "budget_pct": P.HEAD_MOMENT_BUDGET * 100,
        "crown_com_head_frame_mm": BC.centroid(S.crown()).round(1).tolist(),
        "budget_g_at_crown_com": round(P.HEAD_MOMENT_BUDGET * w["now_nm"] / (G * arm) * 1000, 1),
    }


def body_fixed_dome() -> dict:
    """如果改成一顆固定在身體上、把整個頭罩在裡面的圓頂，要多大：頭在 duckd 允許範圍內掃到的最遠點。"""
    h, pts = BC.head_pose(), BC.head_points(False)
    c, r = np.array([P.AXIS_X, 0, P.DOME_Z1]), 0.0
    for neck in (-18, -6, 5):
        for pitch in (-43, -20, 0, 17):
            for yaw in (0, 45):
                for roll in (-28, 0, 28):
                    h.set({"neck_pitch": neck, "head_pitch": pitch}, yaw, roll)
                    r = max(r, float(np.linalg.norm(h.to_cart(pts) - c, axis=1).max()))
    from dock_cad import params as DP

    return {"radius_mm": round(r, 0), "width_mm": round(2 * r, 0), "dock_inner_width_mm": 2 * DP.ARM_INNER_Y}


# ------------------------------------------------------------------ 淨空
@lru_cache(maxsize=1)
def _env_mesh() -> trimesh.Trimesh:
    return to_trimesh(S.envelope())


def gap_to_cover(pts: np.ndarray, reach: float = 40.0) -> float:
    """點群到罩子（實心外形）的最近距離；在裡面回傳負值，reach 以外回傳 reach。"""
    tm = _env_mesh()
    lo, hi = tm.bounds
    near = pts[np.all((pts > lo - reach) & (pts < hi + reach), axis=1)]
    if not len(near):
        return reach
    _, dist, _ = trimesh.proximity.closest_point(tm, near)
    inb = np.all((near > lo) & (near < hi), axis=1)
    if inb.any():
        inside = tm.contains(near[inb])
        if inside.any():
            return -float(dist[inb][inside].max())
    return min(reach, float(dist.min()))


def head_clearance() -> dict:
    h, pts, out = BC.head_pose(), head_points(), {}
    for name, pose in POSES.items():
        gaps = {}
        for yaw in YAWS:
            h.set(pose, yaw)
            gaps[yaw] = gap_to_cover(h.to_cart(pts))
        out[name] = {"min_mm": round(min(gaps.values()), 1), "at_yaw": min(gaps, key=gaps.get)}
    worst = 1e9
    for end in ("talk", "neutral", "look_up"):
        for t in np.linspace(0, 1, 13):
            h.set({j: (1 - t) * POSES["rest"].get(j, 0) + t * POSES[end].get(j, 0) for j in ("neck_pitch", "head_pitch")})
            worst = min(worst, gap_to_cover(h.to_cart(pts)))
    out["rest_to_awake_path"] = {"min_mm": round(worst, 1)}
    return out


def _scan_neck(neck: float) -> dict:
    h, pts = BC.head_pose(), head_points()
    out = {"poses": 0, "min_mm": 15.0, "hits_cover": 0}
    for pitch in (-43, -37, -30, -20, -10, 0, 17):
        for yaw in (-45, -22, 0, 22, 45):
            for roll in (-28, -14, 0, 14, 28):
                out["poses"] += 1
                h.set({"neck_pitch": neck, "head_pitch": pitch}, yaw, roll)
                g = gap_to_cover(h.to_cart(pts), 15.0)
                out["min_mm"] = min(out["min_mm"], g)
                out["hits_cover"] += g < 0
    return out


def head_range_scan() -> dict:
    """和箱型外殼同樣的 875 個姿勢。"""
    from concurrent.futures import ProcessPoolExecutor

    with ProcessPoolExecutor(5) as ex:
        rs = list(ex.map(_scan_neck, (-18, -12, -6, 0, 5)))
    return {"poses": sum(r["poses"] for r in rs), "min_mm": round(min(r["min_mm"] for r in rs), 1), "hits_cover": sum(r["hits_cover"] for r in rs)}


# ------------------------------------------------------------------ 鏡頭、眼睛、麥克風
def camera_view() -> dict:
    """罩子與圓頂圈有沒有進到鏡頭視角（水平 65°、垂直 39.4°，每邊再加 5°）。"""
    H = hp()
    from head_cad.parts import lens_centers

    h = BC.head_pose()
    cover, ring = BC.sample(S.envelope(), 4.0), BC.sample(S.crown(), 2.0)
    x_lens = H.FRONT_X + H.PANEL_T + H.CAM_LENS_PROTRUDE
    ta, tb = (math.tan(math.radians(f / 2 + H.FOV_MARGIN)) for f in (H.CAM_HFOV, H.CAM_VFOV))

    def inside(p, y, z):
        v = p - np.array([x_lens, y, z])
        return int(((v[:, 0] > 0.5) & (np.abs(v[:, 1]) < ta * v[:, 0]) & (np.abs(v[:, 2]) < tb * v[:, 0])).sum())

    out = {}
    for name, pose in POSES.items():
        if name.startswith("rest"):
            continue
        out[name] = 0
        for yaw in YAWS:
            h.set(pose, yaw)
            hc = h.to_head(cover)
            out[name] += sum(inside(hc, y, z) for y, z in lens_centers())
    out["crown"] = sum(inside(ring, y, z) for y, z in lens_centers())
    return out


def mic_and_eyes() -> dict:
    """麥克風：圓頂圈最高點要低於陣列頂面、側面留縫；眼睛：圓頂圈在前面板上只有兩個鎖耳。"""
    H = hp()
    from head_cad.parts import front_screw_y

    top = H.Z_TOP + H.MIC_PAD_H - H.MIC_PAD_RECESS + H.MIC_H
    b = S.crown().bounding_box()
    eye_r = H.EYE_HOLE_D / 2 + (P.TAB_T + H.PANEL_T) * math.tan(math.radians(H.EYE_VIEW_DEG))
    mic = BC.head_solids()["mic"]
    return {
        "mic_top_z": round(top, 1),
        "crown_top_below_mic_top_mm": round(top - b[5], 1),
        "crown_to_mic_gap_mm": round(float(S.crown().min_gap(mic, 20.0)), 1),
        "eye_to_tab_mm": round(math.hypot(front_screw_y() - H.EYE_Y, H.PANEL_SCREW_Z[1] - H.EYE_Z) - eye_r - P.TAB_W / 2, 1),
        "crown_head_overlap_mm3": round(sum(float((S.crown() ^ m).volume()) for m in BC.head_solids().values()), 2),
    }


# ------------------------------------------------------------------ 充電座、車與機身
def dock_check() -> dict:
    from dock_cad import params as DP
    from dock_cad.dock_parts import build_all
    from dock_cad.duck import load_duck as dock_duck

    dz = float(dock_duck().print_to_dock(np.array([[0.0, 0.0, 0.0]]))[0][2])
    parts = {p.key: p.solid for p in build_all(dz)}
    env = S.envelope().translate([-BC.track_duck().dock_face_x, 0, 0])
    hit = []
    for fwd in range(0, 241, 20):
        for dy in (-P.DOCK_LATERAL, 0.0, P.DOCK_LATERAL):
            e = env.translate([fwd, dy, 0])
            for k, m in parts.items():
                for up in (-DP.CRADLE_ADJUST, 0, DP.CRADLE_ADJUST) if k == "dock_cradle" else (0,):
                    if (e ^ m.translate([0, 0, up])).volume() > 1.0:
                        hit.append([fwd, dy, k, up])
    return {
        "gap_docked_mm": {k: round(float(env.min_gap(m, 80.0)), 1) for k, m in parts.items()},
        "hits_on_the_way_in": hit,
        "side_gap_cover_mm": round(DP.ARM_INNER_Y - P.RADIUS, 1),
        "usb_hole_center_behind_cover_mm": round(P.SIDE_X0 - P.USB_HOLE_X, 1),
    }


def own_clearance() -> dict:
    """罩子（薄殼）和車、機身的重疊體積（應該是 0）與最近距離。鎖架由箱型外殼檢查。"""
    ms = S.body_parts()
    shell = ms["side_shell_left"] + ms["side_shell_right"] + ms["belly"]
    others = {k: v for k, v in BC.cart_solids().items()}
    for p in BC.track_duck().parts:
        if p.name.startswith("body_"):
            others[p.name] = [from_trimesh(trimesh.Trimesh(p.vertices, p.faces))]
    others["strong_belly_and_chest_box"] = [box(*P.CHEST_BOX) + box(*P.STRONG_BELLY_BOX)]
    others["battery_box_outline"] = [box(*P.BATTERY_BOX)]
    return {
        k: {"gap_mm": round(min(float(shell.min_gap(m, 60.0)) for m in v), 1), "overlap_mm3": round(sum(float((shell ^ m).volume()) for m in v), 1)}
        for k, v in others.items()
    }


def assembly() -> dict:
    """側殼從側面推進去、圓肚從前面推進去的路上會不會碰到東西。"""
    ms = S.body_parts()
    fixed = {k: list(v) for k, v in BC.cart_solids().items()}
    fixed["rail"] = [ms["rail_left"], ms["rail_right"]]
    fixed["body"] = [box(*P.BODY_BOX)]
    side, front = [], []
    for d in (0, 2, 5, 10, 15, 20, 25, 30, 40, 50, 60):
        a, b = ms["side_shell_left"].translate([0, d, 0]), ms["belly"].translate([d, 0, 0])
        for k, v in fixed.items():
            if sum(float((a ^ m).volume()) for m in v) > 0.5:
                side.append([d, k])
            if sum(float((b ^ m).volume()) for m in v) > 0.5:
                front.append([d, k])
    return {"side_slide_in_hits": side, "belly_slide_in_hits": front}


def printing() -> dict:
    from .parts import print_parts, unsupported_mm2

    out = {}
    for p in print_parts():
        m = p.printable()
        b, (tot, worst) = m.bounding_box(), unsupported_mm2(m)
        out[p.key] = {
            "size_mm": [round(b[3] - b[0], 1), round(b[4] - b[1], 1), round(b[5], 1)],
            "est_g": round(BC.grams(p.solid), 1),
            "bridged_mm2": round(tot, 0),
            "bridged_worst_layer_mm2": round(worst, 0),
            "orientation": p.note,
        }
    return out


def run() -> dict:
    return {
        "generated_by": "nous_duck/hardware/dome_shell/cad (python -m dome_shell_cad.check)",
        "status": "設計 v0：未列印、未實機；重量與質心都是估計",
        "sizes": sizes(),
        "front_reach": front_reach(),
        "mass": masses(),
        "stability": stability(),
        "neck": neck_moment(),
        "body_fixed_dome": body_fixed_dome(),
        "head_clearance": head_clearance(),
        "head_range_scan": head_range_scan(),
        "camera_view_points_blocked": camera_view(),
        "mic_and_eyes": mic_and_eyes(),
        "dock": dock_check(),
        "own_clearance": own_clearance(),
        "assembly": assembly(),
        "printing": printing(),
    }


def main() -> None:
    from .parts import print_parts

    r = run()
    STL.mkdir(exist_ok=True)
    for p in print_parts():
        to_trimesh(p.printable()).export(STL / f"{p.key}.stl")
    OUT.write_text(json.dumps(r, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(r, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
