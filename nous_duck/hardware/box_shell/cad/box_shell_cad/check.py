"""包絡檢查與代價估計。

    cd nous_duck/hardware/box_shell/cad
    python -m box_shell_cad.check      # 印出摘要，寫到 ../envelope.json 與 ../stl/

全部是**幾何與估重**，沒有列印、沒有實機。重量用「外殼 1.2 mm＋15 % 填充」估，1.6 mm 壁等於實心。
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
from .deps import Manifold, box, from_trimesh, hp, to_trimesh

OUT = Path(__file__).resolve().parents[2] / "envelope.json"
STL = OUT.parent / "stl"
G = 9.81

#: 會用到的姿勢（度；正＝抬頭）。來源：duckd `core.py`、`limits.py`（2026-12-26 讀的值）
POSES = {
    "neutral": {},
    "talk": {"neck_pitch": -16},
    "look_up": {"neck_pitch": 5, "head_pitch": 17},
    "dock_look": {"head_pitch": -10},
    "nav_look": {"head_pitch": -38},
    "rest": {"neck_pitch": -66.2, "head_pitch": -33},
    "rest_limit": {"neck_pitch": -68, "head_pitch": -36},
}
YAWS = (-45, -22, 0, 22, 45)


# ------------------------------------------------------------------ 載入
@lru_cache(maxsize=1)
def track_duck():
    from tracks_cad.duck import load_duck

    return load_duck(legless=True)


@lru_cache(maxsize=1)
def cart_solids():
    from tracks_cad.parts import assembly_solids

    return assembly_solids(kit="legless")


@lru_cache(maxsize=1)
def head_solids() -> dict[str, Manifold]:
    """現在裝著的新頭殼＋元件示意（頭殼列印座標）。"""
    from head_cad import mocks
    from head_cad.parts import build_all, build_eye_clamp, build_mic_pad, eye_centers, mic_pad_xy
    from head_cad.upstream import load

    out = {p.key: p.solid for p in build_all()}
    out["eye_clamp_2"] = build_eye_clamp(*eye_centers()[1])
    for i, (x, y) in enumerate(mic_pad_xy()[1:], start=2):
        out[f"mic_pad_{i}"] = build_mic_pad(x, y)
    out["sheet"] = load("head_bot_sheet")
    out.update(mocks.all_mocks())
    return out


class HeadPose:
    """頭殼列印座標 ↔ 車座標。"""

    def __init__(self):
        from head_cad.kinematics import duck
        from tracks_cad.duck import _floor_mm

        self.k = duck()
        self.k.set_pose()
        t = self.k.m.body("trunk_assembly").id
        self.org = np.array([self.k.d.xpos[t][0] * 1e3, self.k.d.xpos[t][1] * 1e3, _floor_mm(self.k.m)])

    def set(self, pose: dict, yaw: float = 0.0, roll: float = 0.0) -> None:
        self.k.set_pose({**pose, "head_yaw": yaw, "head_roll": roll})

    def to_cart(self, pts) -> np.ndarray:
        return self.k.head_to_world(np.atleast_2d(pts)) - self.org

    def to_head(self, pts) -> np.ndarray:
        return self.k.world_to_head(np.atleast_2d(pts) + self.org)

    def joint(self, name: str) -> np.ndarray:
        return self.k.d.xanchor[self.k.m.joint(name).id] * 1e3 - self.org


@lru_cache(maxsize=1)
def head_pose() -> HeadPose:
    return HeadPose()


def sample(m: Manifold, spacing: float = 7.0, seed: int = 0) -> np.ndarray:
    tm = to_trimesh(m)
    pts, _ = trimesh.sample.sample_surface(tm, int(max(200, tm.area / spacing**2)), seed=seed)
    return np.vstack([tm.vertices, pts])


@lru_cache(maxsize=2)
def head_points(with_visor: bool = True) -> np.ndarray:
    ms = list(head_solids().values()) + ([S.visor()] if with_visor else [])
    return np.vstack([sample(m) for m in ms])


# ------------------------------------------------------------------ 1. 尺寸
def _bbox(meshes) -> np.ndarray:
    return np.array([np.min([m.min(0) for m in meshes], 0), np.max([m.max(0) for m in meshes], 0)])


def sizes() -> dict:
    hpz = head_pose()
    hpz.set({})
    cart = [np.asarray(m.to_mesh().vert_properties)[:, :3] for ms in cart_solids().values() for m in ms]
    skip = ("head_assembly", "left_antenna_holder", "right_antenna_holder")
    body = [p.vertices for p in track_duck().parts if p.body not in skip]
    before = _bbox(cart + body + [hpz.to_cart(head_points(False))])
    shell = [np.asarray(m.to_mesh().vert_properties)[:, :3] for m in S.body_parts().values()]
    after = _bbox([before, *shell, hpz.to_cart(np.asarray(S.visor().to_mesh().vert_properties)[:, :3])])
    trunk = _bbox([p.vertices for p in track_duck().parts if p.name.startswith("body_middle") or p.name == "body_front"])
    lwh = lambda b: [round(float(v), 1) for v in (b[1] - b[0])]  # noqa: E731
    sb = _bbox(shell)
    return {
        "whole_before_lwh_mm": lwh(before),
        "whole_after_lwh_mm": lwh(after),
        "body_cover_lwh_mm": lwh(sb),
        "body_cover_bounds_mm": sb.round(1).tolist(),
        "trunk_before_lwh_mm": lwh(trunk),
        "note": "整車＝履帶車＋拆腿鴨子＋新頭殼，頭在中立姿勢；不含線材、電池盒突出與天線",
    }


# ------------------------------------------------------------------ 2. 重量
def grams(m: Manifold) -> float:
    from head_cad.mass import est_grams

    return est_grams(m, hp().PLA_DENSITY)[1]


def centroid(m: Manifold) -> np.ndarray:
    return np.asarray(to_trimesh(m).center_mass)


def masses() -> dict:
    parts = {k: round(grams(m), 1) for k, m in {**S.body_parts(), **S.optional_parts(), "visor_h1": S.visor(), "head_box_h2": S.head_box_h2()}.items()}
    screws = 16.0  # [估] M3 螺絲與熱熔螺母
    body = sum(parts[k] for k in S.body_parts()) + screws
    return {
        "parts_g": parts,
        "body_hardware_g": screws,
        "body_total_g": round(body, 0),
        "optional_trim_g": round(sum(parts[k] for k in S.optional_parts()), 0),
        "head_h1_g": round(parts["visor_h1"] + 2.0, 0),
        "head_h2_g": round(parts["head_box_h2"] + 6.0, 0),
    }


# ------------------------------------------------------------------ 3. 質心與翻倒角
def _added_body() -> tuple[float, np.ndarray]:
    m = masses()
    ms = list(S.body_parts().values())
    w = np.array([grams(x) for x in ms])
    c = (np.array([centroid(x) for x in ms]) * w[:, None]).sum(0) / w.sum()
    return m["body_total_g"], c


def stability() -> dict:
    from tracks_cad import params as TP
    from tracks_cad.build import DUCK_REAL_KG, DUCK_REAL_KG_PREV, cart_mass_and_com
    from tracks_cad.build import stability as st
    from tracks_cad.parts import build_all

    d = track_duck()
    cart_g, cart_com = cart_mass_and_com(build_all(), "legless")
    up = np.array([0, 0, TP.LEGLESS_LIFT])
    kg = DUCK_REAL_KG - d.removed_kg
    extra = DUCK_REAL_KG - DUCK_REAL_KG_PREV
    base = DUCK_REAL_KG_PREV - d.removed_kg
    com0, head0 = d.com + up, d.head_com + up
    starts = {"main": com0, "worst_extra_in_head": (base * com0 + extra * head0) / (base + extra)}
    hpz = head_pose()
    hpz.set({})
    bg, bc = _added_body()
    m = masses()
    vis = hpz.to_cart(centroid(S.visor()))[0]
    h2 = hpz.to_cart(centroid(S.head_box_h2()))[0]
    adds = {
        "now": [],
        "body": [(bg, bc)],
        "body_h1": [(bg, bc), (m["head_h1_g"], vis)],
        "body_h2": [(bg, bc), (m["head_h2_g"], h2)],
    }
    out = {}
    for sname, com in starts.items():
        out[sname] = {}
        for aname, add in adds.items():
            tot = kg + sum(g for g, _ in add) / 1000
            c = (kg * com + sum((g / 1000 * np.asarray(p) for g, p in add), np.zeros(3))) / tot
            out[sname][aname] = st(tot, c, cart_g, cart_com)
    out["body_cover_com_mm"] = [round(float(v), 1) for v in bc]
    return out


# ------------------------------------------------------------------ 4. 脖子的力矩
def neck_moment() -> dict:
    """頭的重力對兩個俯仰軸的力矩（N·m，取絕對值）。只算頭殼與頭上元件，頸部零件與舵機自重不算。"""
    from head_cad.mass import head_mass
    from head_cad.parts import build_all

    hm = head_mass(build_all())
    kg = hm["new_parts_g"]["nominal"] / 1000
    com = np.array(hm["com_head_frame_mm_excl_hardware"])
    m = masses()
    hpz = head_pose()
    adds = {"h1": (m["head_h1_g"] / 1000, centroid(S.visor())), "h2": (m["head_h2_g"] / 1000, centroid(S.head_box_h2()))}
    rows = {}
    for name, pose in POSES.items():
        if name == "rest_limit":
            continue
        hpz.set(pose)
        row = {}
        for j in ("neck_pitch", "head_pitch"):
            ax = hpz.joint(j)
            mom = lambda k, c: k * G * (hpz.to_cart(c)[0][0] - ax[0]) / 1000  # noqa: E731,B023
            now = mom(kg, com)
            row[j] = {"now_nm": round(abs(now), 3), **{a: round(abs(now + mom(*v)), 3) for a, v in adds.items()}}
        rows[name] = row
    # 最吃力的是「要出力撐住」的姿勢；休息姿勢是靠著、關扭力，不列入預算
    held = [n for n in rows if n != "rest"]
    worst = max(held, key=lambda n: rows[n]["neck_pitch"]["now_nm"])
    w = rows[worst]["neck_pitch"]
    hpz.set(POSES[worst])
    arm = (hpz.to_cart(centroid(S.visor()))[0][0] - hpz.joint("neck_pitch")[0]) / 1000
    return {
        "head_now_g": round(kg * 1000, 0),
        "poses": rows,
        "worst_held_pose": worst,
        "h1_increase_pct": round(100 * (w["h1"] / w["now_nm"] - 1), 1),
        "h2_increase_pct": round(100 * (w["h2"] / w["now_nm"] - 1), 1),
        "budget_pct": P.HEAD_MOMENT_BUDGET * 100,
        "budget_g_at_front_panel": round(P.HEAD_MOMENT_BUDGET * w["now_nm"] / (G * arm) * 1000, 0),
    }


# ------------------------------------------------------------------ 5. 頭會不會碰到罩子
@lru_cache(maxsize=1)
def _env_mesh() -> trimesh.Trimesh:
    return to_trimesh(S.envelope())


def gap_to_cover(pts: np.ndarray, reach: float = 40.0) -> float:
    """點群到罩子（實心外形）的最近距離；在裡面回傳負值。reach 以外回傳 reach。"""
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
    hpz = head_pose()
    pts = head_points()
    out = {}
    for name, pose in POSES.items():
        gaps = {}
        for yaw in YAWS:
            hpz.set(pose, yaw)
            gaps[yaw] = gap_to_cover(hpz.to_cart(pts))
        out[name] = {"min_mm": round(min(gaps.values()), 1), "at_yaw": min(gaps, key=gaps.get)}
    # 放下去與抬起來：各軸同步
    worst = 1e9
    for end in ("talk", "neutral", "look_up"):
        for t in np.linspace(0, 1, 13):
            pose = {j: (1 - t) * POSES["rest"].get(j, 0) + t * POSES[end].get(j, 0) for j in ("neck_pitch", "head_pitch")}
            hpz.set(pose)
            worst = min(worst, gap_to_cover(hpz.to_cart(pts)))
    out["rest_to_awake_path"] = {"min_mm": round(worst, 1)}
    return out


def _scan_neck(neck: float) -> dict:
    hpz = head_pose()
    pts = head_points()
    out = {"poses": 0, "min_mm": 15.0, "hits_cover": 0}
    for pitch in (-43, -37, -30, -20, -10, 0, 17):
        for yaw in (-45, -22, 0, 22, 45):
            for roll in (-28, -14, 0, 14, 28):
                out["poses"] += 1
                hpz.set({"neck_pitch": neck, "head_pitch": pitch}, yaw, roll)
                g = gap_to_cover(hpz.to_cart(pts), 15.0)
                out["min_mm"] = min(out["min_mm"], g)
                out["hits_cover"] += g < 0
    return out


def head_range_scan() -> dict:
    """duckd 頭部軟上下限（脖子 −18～+5）取 875 個姿勢，頭會不會碰到罩子。每個脖子角度一個行程。"""
    from concurrent.futures import ProcessPoolExecutor

    with ProcessPoolExecutor(5) as ex:
        rs = list(ex.map(_scan_neck, (-18, -12, -6, 0, 5)))
    return {"poses": sum(r["poses"] for r in rs), "min_mm": round(min(r["min_mm"] for r in rs), 1), "hits_cover": sum(r["hits_cover"] for r in rs)}


def chest_screw_room() -> dict:
    """頭放下來時，胸板 M3 螺絲頭前面還剩多少（為什麼不從胸板鎖）。"""
    hpz = head_pose()
    pts = head_points()
    out = {}
    for pose in ("rest", "rest_limit"):
        for z in sorted({c[2] for c in P.CHEST_SCREWS}):
            best = 1e9
            for yaw in YAWS:
                hpz.set(POSES[pose], yaw)
                w = hpz.to_cart(pts)
                near = w[(np.abs(np.abs(w[:, 1]) - 45) < 9) & (np.abs(w[:, 2] - z) < 9)]
                if len(near):
                    best = min(best, float(near[:, 0].min()))
            out[f"{pose}_z{z:.0f}"] = None if best > 1e8 else round(best - P.CHEST_SCREWS[0][0], 1)
    return out


# ------------------------------------------------------------------ 6. 鏡頭視野
def camera_view() -> dict:
    """罩子與面罩框有沒有進到鏡頭視角（水平 65°、垂直 39.4°，每邊再加 5°）。"""
    H = hp()
    from head_cad.parts import lens_centers

    hpz = head_pose()
    cover = sample(S.envelope(), 4.0)
    vis = sample(S.visor(), 2.0)
    x_lens = H.FRONT_X + H.PANEL_T + H.CAM_LENS_PROTRUDE
    out = {}

    def inside(p, y, z, margin):
        v = p - np.array([x_lens, y, z])
        f = v[:, 0] > 0.5
        a = math.tan(math.radians(H.CAM_HFOV / 2 + margin))
        b = math.tan(math.radians(H.CAM_VFOV / 2 + margin))
        return int((f & (np.abs(v[:, 1]) < a * v[:, 0]) & (np.abs(v[:, 2]) < b * v[:, 0])).sum())

    for name, pose in POSES.items():
        if name.startswith("rest"):
            continue
        n = 0
        for yaw in YAWS:
            hpz.set(pose, yaw)
            hc = hpz.to_head(cover)
            n += sum(inside(hc, y, z, H.FOV_MARGIN) for y, z in lens_centers())
        out[name] = n
    out["visor"] = sum(inside(vis, y, z, H.FOV_MARGIN) for y, z in lens_centers())
    return out


def eye_view() -> dict:
    """從斜 30° 看，狀態環（含鏡頭開啟的青色外圈）會不會被面罩框擋到：框內緣離眼睛的餘裕（mm）。"""
    H = hp()
    from head_cad.parts import front_half_width

    x_face = H.FRONT_X + H.PANEL_T
    r = H.EYE_HOLE_D / 2 + (P.VISOR_DEPTH + H.PANEL_T) * math.tan(math.radians(H.EYE_VIEW_DEG))
    side = front_half_width() - P.VISOR_BAND - (H.EYE_Y + r)
    down = (H.EYE_Z - r) - (H.SHEET_Z0 + P.VISOR_BAND * 0.6)
    return {"face_x": round(x_face, 1), "side_margin_mm": round(side, 1), "bottom_margin_mm": round(down, 1)}


# ------------------------------------------------------------------ 7. 充電座
def dock_check() -> dict:
    from dock_cad import params as DP
    from dock_cad.dock_parts import build_all
    from tracks_cad import params as TP

    d = track_duck()
    face = d.dock_face_x  # 觸點面在車座標的 x
    from dock_cad.duck import load_duck as dock_duck

    dz = float(dock_duck().print_to_dock(np.array([[0.0, 0.0, 0.0]]))[0][2])
    parts = {p.key: p.solid for p in build_all(dz)}
    env = S.envelope().translate([-face, 0, 0])
    gaps = {k: round(float(env.min_gap(m, 80.0)), 1) for k, m in parts.items()}
    # 倒退進座的路上（往前 0～240 mm）偏左右 34 mm、V 形座上下 ±15
    hit = []
    lifts = {k: (-DP.CRADLE_ADJUST, 0, DP.CRADLE_ADJUST) if k == "dock_cradle" else (0,) for k in parts}
    for fwd in range(0, 241, 20):
        for dy in (-P.DOCK_LATERAL, 0.0, P.DOCK_LATERAL):
            e = env.translate([fwd, dy, 0])
            for k, m in parts.items():
                for up in lifts[k]:
                    if (e ^ m.translate([0, 0, up])).volume() > 1.0:
                        hit.append([fwd, dy, k, up])
    # 電池盒 −y 側的 USB-C 孔中心：背殼列印座標 x -106（battery_box/cad 的 USBC_X），換到車座標減 19
    usb_x = -106.0 - 19.0
    track_half = max(m.bounding_box()[4] for m in cart_solids()["drive_sprocket"])
    return {
        "gap_docked_mm": gaps,
        "hits_on_the_way_in": hit,
        "cradle_heights_scanned_mm": list(lifts["dock_cradle"]),
        "arm_inner_y_mm": DP.ARM_INNER_Y,
        "side_gap_cover_mm": round(DP.ARM_INNER_Y - P.BOX_HALF_W, 1),
        "side_gap_tracks_mm": round(DP.ARM_INNER_Y - track_half, 1),
        "side_gap_trim_mm": round(DP.ARM_INNER_Y - P.BOX_HALF_W - P.ARM_T, 1),
        "usb_hole_center_behind_cover_mm": round(P.BOX_X0 - usb_x, 1),
        "tracks_half_width_mm": round(track_half, 1),
        "tag_center_z_mm": DP.TAG_CENTER_Z,
        "dock_side_clear_rule_mm": getattr(TP, "DOCK_SIDE_CLEAR", None),
    }


# ------------------------------------------------------------------ 8. 罩子和車、機身
def own_clearance() -> dict:
    """罩子（實際薄殼）和車、機身重疊的體積（應該是 0），以及最近距離。"""
    shell = Manifold()
    for k, m in S.body_parts().items():
        if not k.startswith("rail"):  # 鎖架本來就貼著，另外在 assembly 檢查
            shell += m
    out = {}
    for k, ms in cart_solids().items():
        g = min(float(shell.min_gap(m, 60.0)) for m in ms)
        v = sum(float((shell ^ m).volume()) for m in ms)
        out[k] = {"gap_mm": round(g, 1), "overlap_mm3": round(v, 1)}
    for p in track_duck().parts:
        if p.name.startswith("body_"):
            m = from_trimesh(trimesh.Trimesh(p.vertices, p.faces))
            out[p.name] = {"gap_mm": round(float(shell.min_gap(m, 60.0)), 1), "overlap_mm3": round(float((shell ^ m).volume()), 1)}
    # 現在裝的補強版肚子底殼把胸板往前移 10 mm，用外框代表
    strong = box(46, 56, -55, 55, 131.7, 274.7) + box(-114, 56, -55, 55, 131.7, 217.9)
    out["strong_belly_and_chest_box"] = {"gap_mm": round(float(shell.min_gap(strong, 60.0)), 1), "overlap_mm3": round(float((shell ^ strong).volume()), 1)}
    # 電池盒（下窄上寬，半寬 59.5，從 x -114 往後）
    bat = box(-172, -114, -59.5, 59.5, 149.7, 274.7)
    out["battery_box_outline"] = {"gap_mm": round(float(shell.min_gap(bat, 60.0)), 1), "overlap_mm3": round(float((shell ^ bat).volume()), 1)}
    return out


def assembly() -> dict:
    """裝得上去嗎：側箱從側面往內推 60 mm 的路上不碰車、機身與鎖架。"""
    from .parts import rail_left, side_pod_left

    # 只有左邊；左右對稱
    fixed = {k: [m for m in ms if m.bounding_box()[4] > 0] for k, ms in cart_solids().items()}
    fixed["rail"] = [rail_left()]
    fixed["body"] = [box(-172, 56, -55, 55, 131.7, 274.7)]
    hits = []
    for dy in (0, 2, 5, 10, 15, 20, 25, 30, 40, 50, 60):
        pod = side_pod_left().translate([0, dy, 0])
        hits += [[dy, k] for k, ms in fixed.items() if sum(float((pod ^ m).volume()) for m in ms) > 0.5]
    rail = {k: round(sum(float((rail_left() ^ m).volume()) for m in ms), 2) for k, ms in cart_solids().items()}
    return {
        "pod_slide_in_hits": hits,
        "rail_overlap_mm3": {k: v for k, v in rail.items() if v > 0},
    }


def printing() -> dict:
    from .parts import print_parts, unsupported_mm2

    out = {}
    for p in print_parts():
        m = p.printable()
        b = m.bounding_box()
        out[p.key] = {
            "size_mm": [round(b[3] - b[0], 1), round(b[4] - b[1], 1), round(b[5], 1)],
            "est_g": round(grams(p.solid), 1),
            "bridged_mm2": round(unsupported_mm2(m)[0], 0),
            "bridged_worst_layer_mm2": round(unsupported_mm2(m)[1], 0),
            "orientation": p.note,
        }
    return out


def run() -> dict:
    return {
        "generated_by": "nous_duck/hardware/box_shell/cad (python -m box_shell_cad.check)",
        "status": "設計 v0：未列印、未實機；重量與質心都是估計",
        "sizes": sizes(),
        "mass": masses(),
        "stability": stability(),
        "neck": neck_moment(),
        "head_clearance": head_clearance(),
        "head_range_scan": head_range_scan(),
        "chest_screw_room_mm": chest_screw_room(),
        "camera_view_points_blocked": camera_view(),
        "eye_view": eye_view(),
        "dock": dock_check(),
        "own_clearance": own_clearance(),
        "assembly": assembly(),
        "printing": printing(),
    }


def main() -> None:
    r = run()
    from .parts import print_parts

    STL.mkdir(exist_ok=True)
    for p in print_parts():
        to_trimesh(p.printable()).export(STL / f"{p.key}.stl")
    OUT.write_text(json.dumps(r, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(r, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
