"""燈座、燈、走線和車子、兩種外殼、頭、鏡頭、充電座的檢查。

    python -m light_mount_cad.check     # 寫 ../envelope.json 與 ../stl/

全部是幾何計算與估重；未列印、未實機。
"""

from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path

import numpy as np
import trimesh

from . import params as P
from . import parts as L
from .deps import BC, BS, DX, EST, Manifold, box, hp, to_trimesh

ROOT = Path(__file__).resolve().parents[2]
OUT, STL = ROOT / "envelope.json", ROOT / "stl"
LIGHT_SAMPLES = 4000


def _volume(a: Manifold, ms) -> float:
    return sum(float((a ^ m).volume()) for m in ms)


@lru_cache(maxsize=1)
def assembly() -> Manifold:
    """燈座＋膠帶＋燈的全部外形（不含線）。"""
    out = L.mount() + L.tape()
    for m in L.lamp().values():
        out += m
    return out


@lru_cache(maxsize=1)
def surroundings() -> dict[str, list[Manifold]]:
    """車子與兩種外殼的實際薄殼。機身用外框方塊。"""
    out = {f"車_{k}": list(v) for k, v in BC.cart_solids().items()}
    out["機身"] = [box(-172, 56, -55, 55, 131.7, 274.7)]
    out |= {f"箱型_{k}": [m] for k, m in BS.body_parts().items()}
    out |= {f"圓頂_{k}": [m] for k, m in DX.placed().items()}
    return out


# ------------------------------------------------------------------ 間隙
def clearance() -> dict:
    a, w = assembly(), L.wire()
    lamp = {k: v for k, v in L.lamp().items()}
    out = {"overlap_mm3": {}, "assembly_gap_mm": {}, "wire_gap_mm": {}}
    for k, ms in surroundings().items():
        v, vw = _volume(a, ms), _volume(w, ms)
        if v + vw > 0.01:
            out["overlap_mm3"][k] = [round(v, 2), round(vw, 2)]
        g, gw = (round(min(float(x.min_gap(m, 60.0)) for m in ms), 1) for x in (a, w))
        if g < 40:
            out["assembly_gap_mm"][k] = g
        if gw < 25:
            out["wire_gap_mm"][k] = gw
    belly = DX.placed()["belly"]
    out["belly_gap_by_part_mm"] = {k: round(float(m.min_gap(belly, 60.0)), 1) for k, m in {**lamp, "燈座": L.mount()}.items()}
    chassis = BC.cart_solids()["chassis"][0]
    hot = Manifold.compose([lamp[k] for k in ("sink", "led")]) + lamp["board"]
    out["hot_to_mount_mm"] = round(float(hot.min_gap(L.mount(), 60.0)), 1)
    out["hot_to_deck_mm"] = round(float(hot.min_gap(chassis, 60.0)), 1)
    # 設計目標是發熱的零件離列印件 10 mm（P.KEEP）。掃過燈座、車子、兩種外殼，列出沒達到的；README §6 說明原因
    out["below_keep_mm"] = {}
    for name, ms in {"燈座": [L.mount()], **surroundings()}.items():
        for k in ("board", "sink", "led", "plug"):
            g = round(min(float(lamp[k].min_gap(m, 60.0)) for m in ms), 1)
            if g < P.KEEP:
                out["below_keep_mm"].setdefault(name, {})[k] = g
    out["dome_over_lamp_mm"] = round(P.LAMP_Z0 + P.BOARD_W - belly.bounding_box()[2], 1)
    return out


def shell_install() -> dict:
    """燈已經裝好時，兩種外殼的前面那片從正前方推進去會不會撞到燈。"""
    a, out = assembly(), {}
    for name, m in (("箱型_front_skirt", BS.body_parts()["front_skirt"]), ("圓頂_belly", DX.placed()["belly"])):
        out[name] = [d for d in range(0, 101, 2) if float((a ^ m.translate([d, 0, 0])).volume()) > 0.5]
    return out


def bolt_access() -> dict:
    """平台底下（導輪螺栓與扳手的空間）有沒有被佔用；整組最低點。"""
    from tracks_cad import params as TP

    space = box(64, 86, -89, 89, 0, TP.FRONT_DECK_Z0)
    w = float(L.wire().bounding_box()[2])
    return {
        "in_bolt_space_mm3": round(float(((assembly() + L.wire()) ^ space).volume()), 2),
        "lowest_z": round(min(float(assembly().bounding_box()[2]), w), 1),
        "chassis_bottom_z": round(float(BC.cart_solids()["chassis"][0].bounding_box()[2]), 1),
    }


def bumping() -> dict:
    """被撞時誰先碰到：各零件最前面的 x。"""
    belt = max(float(m.bounding_box()[3]) for m in BC.cart_solids()["track_belt"])
    led = float(L.led_point()[0])
    return {
        "track_front_x": round(belt, 1),
        "deck_front_x": P.DECK_X[1],
        "cheek_front_x": P.WING_X1,
        "led_front_x": round(led, 1),
        "led_behind_track_mm": round(belt - led, 1),
        "led_behind_deck_mm": round(P.DECK_X[1] - led, 1),
        "led_behind_cheek_mm": round(P.WING_X1 - led, 1),
        "track_top_z": round(max(float(m.bounding_box()[5]) for m in BC.cart_solids()["track_belt"]), 1),
        "lamp_z": [P.LAMP_Z0, P.LAMP_Z0 + P.BOARD_W],
        "led_z": round(float(L.led_point()[2]), 1),
    }


# ------------------------------------------------------------------ 頭與鏡頭
def _points() -> np.ndarray:
    return np.vstack([BC.sample(assembly(), 2.5), BC.sample(L.wire(), 4.0)])


def head_gap() -> dict[str, float]:
    hp_ = BC.head_pose()
    tm = to_trimesh(assembly())
    lo, hi = tm.bounds
    out = {}
    for name, pose in BC.POSES.items():
        best = 99.0
        for yaw in BC.YAWS:
            hp_.set(pose, yaw)
            w = hp_.to_cart(BC.head_points())
            near = w[np.all((w > lo - 70) & (w < hi + 70), axis=1)]
            if len(near):
                best = min(best, float(trimesh.proximity.closest_point(tm, near)[1].min()))
        out[name] = round(best, 1)
    return out


def camera() -> dict:
    """燈、燈座、線有沒有進鏡頭視角；燈的光直接打到鏡頭的角度。沒有算機身與外殼的遮擋。"""
    from head_cad.parts import lens_centers

    H = hp()
    xl = H.FRONT_X + H.PANEL_T + H.CAM_LENS_PROTRUDE
    a = math.tan(math.radians(H.CAM_HFOV / 2 + H.FOV_MARGIN))
    b = math.tan(math.radians(H.CAM_VFOV / 2 + H.FOV_MARGIN))
    hp_, pts, led = BC.head_pose(), _points(), L.led_point()[None]
    out = {}
    for name, pose in BC.POSES.items():
        seen, best = 0, (180.0, 180.0, 0)
        for yaw in BC.YAWS:
            hp_.set(pose, yaw)
            q, o = hp_.to_head(pts), hp_.to_head(led)[0]
            axis = hp_.to_head(led + np.array([[1.0, 0, 0]]))[0] - o
            for y, z in lens_centers():
                lens = np.array([xl, y, z])
                v = q - lens
                seen += int(((v[:, 0] > 0.5) & (np.abs(v[:, 1]) < a * v[:, 0]) & (np.abs(v[:, 2]) < b * v[:, 0])).sum())
                u = (lens - o) / np.linalg.norm(lens - o)
                off = math.degrees(math.acos(float(np.clip(u @ axis, -1, 1))))
                inc = math.degrees(math.acos(float(np.clip(-u[0], -1, 1))))
                best = min(best, (inc, off, yaw))
        out[name] = {"points_in_view": seen, "off_lens_axis_deg": round(best[0]), "off_lamp_axis_deg": round(best[1]), "at_yaw": best[2]}
    return out


def led_in_view(cover: Manifold | None = None) -> dict[str, float]:
    """各姿勢下，畫面裡看得到幾成燈珠（%）。只算外殼的遮擋，沒有算機身。取左右轉與兩顆鏡頭中最多的。"""
    from head_cad.parts import lens_centers

    H = hp()
    xl = H.FRONT_X + H.PANEL_T + H.CAM_LENS_PROTRUDE
    a = math.tan(math.radians(H.CAM_HFOV / 2 + H.FOV_MARGIN))
    b = math.tan(math.radians(H.CAM_VFOV / 2 + H.FOV_MARGIN))
    pts = bulb_points()
    tm, head, out = to_trimesh(cover) if cover is not None else None, BC.head_pose(), {}
    for name, pose in BC.POSES.items():
        best = 0.0
        for yaw in BC.YAWS:
            head.set(pose, yaw)
            q = head.to_head(pts)
            for y, z in lens_centers():
                lens = np.array([xl, y, z])
                v = q - lens
                ok = (v[:, 0] > 0.5) & (np.abs(v[:, 1]) < a * v[:, 0]) & (np.abs(v[:, 2]) < b * v[:, 0])
                if ok.any() and tm is not None:
                    c = head.to_cart(lens[None])[0]
                    i = np.flatnonzero(ok)
                    ray = pts[i] - c  # 從鏡頭往燈珠看，中間有沒有外殼
                    far = np.linalg.norm(ray, axis=1)
                    loc, idx, _ = tm.ray.intersects_location(np.repeat(c[None], len(i), 0), ray / far[:, None])
                    if len(loc):
                        ok[i[np.unique(idx[np.linalg.norm(loc - c, axis=1) < far[idx] - 0.2])]] = False
                best = max(best, 100 * float(ok.mean()))
        out[name] = round(best)
    return out


def bulb_points() -> np.ndarray:
    """會發光的燈珠表面，不含鋁底座。"""
    pts = BC.sample(L.lamp()["led"], 1.0)
    return pts[pts[:, 0] > L.led_point()[0] - (P.LED_H - P.LED_BASE_H) - 0.5]


def bulb_in_view() -> dict[str, dict[str, float]]:
    return {"不裝外殼": led_in_view(), "箱型外殼": led_in_view(BS.body_parts()["front_skirt"]), "圓頂外殼": led_in_view(DX.placed()["belly"])}


def beam() -> dict:
    """朝正前方的理想散射光：被外殼、燈座、頭擋掉多少，落在車前 1.5 m 內地面多少（%）。"""
    n, rng = LIGHT_SAMPLES, np.random.default_rng(0)
    u, phi = rng.random(n), 2 * math.pi * rng.random(n)
    s = np.sqrt(u)
    d = np.column_stack([np.sqrt(1 - u), s * np.cos(phi), s * np.sin(phi)])
    o = L.led_point() + np.array([0.05, 0, 0])
    hp_ = BC.head_pose()
    hull = trimesh.convex.convex_hull(np.vstack([to_trimesh(BC.head_solids()[k]).vertices for k in ("head_body", "head_front_panel")]))

    def hits(tm) -> np.ndarray:
        return tm.ray.intersects_any(np.repeat(o[None], n, 0), d)

    own = hits(to_trimesh(L.mount())) | hits(to_trimesh(BC.cart_solids()["chassis"][0]))
    for m in BC.cart_solids()["track_belt"]:
        own |= hits(to_trimesh(m))
    covers = {
        "不裝外殼": np.zeros(n, bool),
        "箱型外殼": hits(to_trimesh(BS.body_parts()["front_skirt"])),
        "圓頂外殼": hits(to_trimesh(DX.placed()["belly"])),
    }
    with np.errstate(divide="ignore", invalid="ignore"):
        t = np.where(d[:, 2] < 0, -o[2] / d[:, 2], np.inf)
        fx, fy = o[0] + t * d[:, 0], o[1] + t * d[:, 1]
    floor = (fx > 100) & (fx < 1600) & (np.abs(fy) < 750)
    out = {}
    for name, c in covers.items():
        ok = ~(own | c)
        out[name] = {"blocked_by_cover_pct": round(100 * float(c.mean())), "blocked_total_pct": round(100 * float((~ok).mean())), "floor_pct": round(100 * float((ok & floor).mean()))}
    heads = {}
    for name, pose in BC.POSES.items():
        hp_.set(pose)
        heads[name] = round(100 * float(hits(trimesh.Trimesh(hp_.to_cart(hull.vertices), hull.faces, process=False)).mean()))
    return {"covers": out, "blocked_by_head_pct": heads}


def further_back() -> dict:
    """燈再往後退幾 mm：離圓肚多遠、光被圓肚擋掉多少（%）。用來說明為什麼停在現在的位置。"""
    n, rng = LIGHT_SAMPLES, np.random.default_rng(0)
    u, phi = rng.random(n), 2 * math.pi * rng.random(n)
    s = np.sqrt(u)
    d = np.column_stack([np.sqrt(1 - u), s * np.cos(phi), s * np.sin(phi)])
    belly = DX.placed()["belly"]
    tm, led = to_trimesh(belly), L.lamp()["led"]
    out = {}
    for back in (0, 2, 4):
        o = L.led_point() + np.array([0.05 - back, 0, 0])
        hit = tm.ray.intersects_any(np.repeat(o[None], n, 0), d)
        out[str(back)] = {"led_gap_mm": round(float(led.translate([-back, 0, 0]).min_gap(belly, 60.0)), 1), "blocked_by_belly_pct": round(100 * float(hit.mean()))}
    return out


# ------------------------------------------------------------------ 充電座
def dock() -> dict:
    from dock_cad import params as DP
    from dock_cad.dock_parts import build_all
    from dock_cad.duck import load_duck as dock_duck

    dz = float(dock_duck().print_to_dock(np.array([[0.0, 0.0, 0.0]]))[0][2])
    ms = [p.solid for p in build_all(dz)]
    face = BC.track_duck().dock_face_x
    out = {}
    for name, m in (("lamp", assembly()), ("wire", L.wire())):
        m = m.translate([-face, 0, 0])
        hit = [[f, dy] for f in range(0, 241, 20) for dy in (-34.0, 0.0, 34.0) if _volume(m.translate([f, dy, 0]), ms) > 0.5]
        out[name] = {"hits_on_the_way_in": hit, "gap_docked_mm": round(min(float(m.min_gap(x, 400.0)) for x in ms), 1)}
    out["arm_inner_y"] = DP.ARM_INNER_Y
    return out


# ------------------------------------------------------------------ 重量、質心、線
def mass() -> dict:
    g = {p.key: round(BC.grams(p.solid), 1) for p in L.print_parts()}
    on_deck = g["light_mount"] + sum(P.G_LAMP.values())
    return {"printed_g": g, "lamp_parts_g": P.G_LAMP, "on_deck_g": round(on_deck, 1)}


def on_deck_centroid() -> np.ndarray:
    """平台上多出來的東西（燈座、燈、散熱片、墊柱、膠帶）合起來的重心，車座標。"""
    lamp = L.lamp()
    solids = {"模組": lamp["board"] + lamp["led"], "散熱片": lamp["sink"], "尼龍柱與螺絲": lamp["standoffs"] + lamp["screws"], "膠帶": L.tape()}
    items = [(BC.grams(L.mount()), L.mount())] + [(P.G_LAMP[k], m) for k, m in solids.items()]
    return sum(g * BC.centroid(m) for g, m in items) / sum(g for g, _ in items)


def stability() -> dict:
    """車頭多了燈之後的翻倒角（不裝外殼）。算法和箱型外殼相同。"""
    from tracks_cad import params as TP
    from tracks_cad.build import DUCK_REAL_KG, DUCK_REAL_KG_PREV, cart_mass_and_com
    from tracks_cad.build import stability as st
    from tracks_cad.parts import build_all

    d = BC.track_duck()
    cart_g, cart_com = cart_mass_and_com(build_all(), "legless")
    up = np.array([0, 0, TP.LEGLESS_LIFT])
    base, extra = DUCK_REAL_KG_PREV - d.removed_kg, DUCK_REAL_KG - DUCK_REAL_KG_PREV
    com = (base * (d.com + up) + extra * (d.head_com + up)) / (base + extra)  # 最壞：多秤到的都在頭上
    kg, add = DUCK_REAL_KG - d.removed_kg, mass()["on_deck_g"] / 1000
    at = on_deck_centroid()
    keys = ("total_kg", "tip_front_deg", "tip_rear_deg", "tip_side_deg_track_center")
    now, after = st(kg, com, cart_g, cart_com), st(kg + add, (kg * com + add * at) / (kg + add), cart_g, cart_com)
    return {"now": {k: now[k] for k in keys}, "with_lamp": {k: after[k] for k in keys}, "lamp_centroid": [round(float(x), 1) for x in at]}


def wiring() -> dict:
    outside = L.wire_length()
    total = outside + P.WIRE_INSIDE_MM + P.WIRE_SLACK_MM
    belt = min(float(L.wire().min_gap(m, 100.0)) for m in BC.cart_solids()["track_belt"])
    ohm = 0.0842 * 2 * total / 1000  # 24 AWG 約 84.2 mΩ/m
    return {"outside_mm": round(outside), "inside_assumed_mm": P.WIRE_INSIDE_MM, "total_mm": round(total), "gap_to_track_mm": round(belt, 1), "drop_v_at_0.32A": round(0.32 * ohm, 3)}


# ------------------------------------------------------------------ 電阻座
def resistor_seat() -> dict:
    seat, r = L.resistor_seat(), L.resistors()
    b = seat.bounding_box()
    return {
        "size_mm": [round(b[3] - b[0], 1), round(b[4] - b[1], 1), round(b[5], 1)],
        "resistor_to_print_mm": round(float(r["resistors"].min_gap(seat, 60.0)), 1),
        "solder_to_print_mm": round(float(r["solder"].min_gap(seat, 60.0)), 1),
        "wall_above_resistor_mm": round(float(b[5] - r["resistors"].bounding_box()[5]), 1),
        "keep_free_above_mm": 20.0,
        "overlap_mm3": round(sum(float((seat ^ m).volume()) for m in r.values()), 2),
    }


# ------------------------------------------------------------------ 熱（裝圓頂外殼時的上限）
def trapped_heat() -> dict:
    """圓肚罩在燈上面，假設熱氣完全悶在圓肚裡、只能穿過殼散出去：空氣最多多熱幾度。"""
    o = EST.with_resistor(EST.R_SERIES)  # 和 README §1 同一組算式，不另外寫一份
    heat = o["heat_w"]
    belly = to_trimesh(DX.placed()["belly"])
    area = float(belly.area) / 2 / 1e6
    rise = heat / (5.0 * area)
    w = EST.with_resistor(EST.R_SERIES, **EST.BAD)  # 不利條件再加上完全悶住：兩個最壞疊在一起的上限
    rise_w = w["heat_w"] / (5.0 * area)
    return {"heat_w": round(heat, 2), "belly_area_m2": round(area, 4), "rise_c_if_no_vent": round(rise, 1), "u_assumed_w_m2k": 5.0, "board_c": round(o["sink_board_c"] + rise, 1), "led_c": round(o["sink_led_c"] + rise, 1), "worst_board_c": round(w["sink_board_c"] + rise_w, 1), "worst_led_c": round(w["sink_led_c"] + rise_w, 1)}


def standoff_heat() -> dict:
    """墊柱把板子的熱傳到燈座：PLA 接觸點比周圍空氣熱幾度（板子比空氣熱 10 °C 時）。"""
    area = (math.sqrt(3) / 2 * P.STANDOFF_D**2 - math.pi / 4 * 2.5**2) / 1e6  # 六角柱扣掉 M3 牙孔
    spread = 1 / (4 * 0.15 * P.STANDOFF_D / 2 / 1000)  # 熱在 PLA 裡散開，圓形接觸面
    out = {}
    for name, k in (("尼龍", 0.25), ("黃銅", 110.0)):
        rod = P.STANDOFF / 1000 / (k * area)
        out[name] = {"rod_c_per_w": round(rod, 1), "contact_rise_c": round(10.0 * spread / (spread + rod), 1)}
    return out


def printing() -> dict:
    out = {}
    for p in L.print_parts():
        m = p.printable()
        b, (tot, worst) = m.bounding_box(), L.unsupported_mm2(m)
        out[p.key] = {"size_mm": [round(b[3] - b[0], 1), round(b[4] - b[1], 1), round(b[5], 1)], "est_g": round(BC.grams(p.solid), 1), "bridged_mm2": round(tot), "bridged_worst_layer_mm2": round(worst), "pieces": len(m.decompose()), "orientation": p.note}
    return out


def run() -> dict:
    return {
        "generated_by": "nous_duck/hardware/duck_light/cad (python -m light_mount_cad.check)",
        "status": "設計 v0：燈還沒買，模組尺寸是假設；未列印、未實機；重量與溫度都是計算值",
        "clearance": clearance(),
        "shell_install_hits": shell_install(),
        "bolt_access": bolt_access(),
        "bumping": bumping(),
        "head_gap_mm": head_gap(),
        "camera": camera(),
        "bulb_in_view_pct": bulb_in_view(),
        "beam": beam(),
        "further_back_mm": further_back(),
        "dock": dock(),
        "mass": mass(),
        "stability_worst": stability(),
        "wiring": wiring(),
        "resistor_seat": resistor_seat(),
        "trapped_heat_dome": trapped_heat(),
        "standoff_heat_board_10c_over_air": standoff_heat(),
        "printing": printing(),
    }


def main() -> None:
    r = run()
    STL.mkdir(exist_ok=True)
    for p in L.print_parts():
        to_trimesh(p.printable()).export(STL / f"{p.key}.stl")
    OUT.write_text(json.dumps(r, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(r, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
