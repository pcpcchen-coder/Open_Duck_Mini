"""燈裝在圓頂外殼圓肚裡的幾何檢查與三種位置的比較圖。開發工具，沒有接進 CI。

    pip install -r ../cad/requirements-dev.txt     # Python 3.12
    python belly_position.py            # 印出數字
    python belly_position.py --check    # 核對 ../belly_option.md 引用的數字
    python belly_position.py --draw     # 重畫 ../images/position_compare.png，要有中文字型

使用者 2026-12-28 選了「裝進圓肚」。圓肚（切角的窗、兩根柱子）與燈座用 I 線（外殼那條線）的實際零件，
唯讀借用 `dome_shell/cad` 的 `belly_window.py`；兩件都是設計 v0，未列印。燈還沒買，外形是假設。
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "cad"))

from light_mount_cad import check as K  # noqa: E402
from light_mount_cad import params as P  # noqa: E402
from light_mount_cad import parts as L  # noqa: E402
from light_mount_cad.deps import BC, BS, DX, Manifold, hp, to_trimesh  # noqa: E402

import short_and_belly as T  # noqa: E402
from dome_shell_cad import belly_window as W  # noqa: E402
from dome_shell_cad import shape as DS  # noqa: E402

LED_FACE_X, LAMP_MID_Z = W.LED_X, W.WINDOW_Z  # 燈面與中心
BELLY = DX.placed()["belly"]  # 原本沒開窗的圓肚
WINDOW, SEAT = W.belly(), W.seat()  # 裝燈的圓肚、可拆的燈座
WALL_X = 90.0  # 前壁內面
SKIRT = BS.body_parts()["front_skirt"]
CAR = [BC.cart_solids()["chassis"][0], *BC.cart_solids()["track_belt"]]


def move_into_belly() -> None:
    """把燈搬到圓肚裡。燈的外形不變，只換位置。"""
    P.LAMP_Z0 = LAMP_MID_Z - 14.0
    P.SINK_BACK_X = LED_FACE_X - P.SINK_T - P.BOARD_T - P.LED_H
    P.BOARD_X = P.SINK_BACK_X + P.SINK_T
    P.SCREW_Z = (P.LAMP_Z0, P.LAMP_Z0 + 14.0)
    P.PLATE_X1 = P.BOARD_X - 20.0
    P.PLATE_X0 = P.PLATE_X1 - 4.0
    for f in (L.lamp, L.mount, K.assembly):
        f.cache_clear()


def light(meshes) -> tuple[float, float]:
    """理想散射光：沒被擋住的比例、落在車前 1.5 m 地面的比例（%）。取樣和固定座的檢查相同。"""
    n, rng = K.LIGHT_SAMPLES, np.random.default_rng(0)
    u, phi = rng.random(n), 2 * math.pi * rng.random(n)
    s = np.sqrt(u)
    d = np.column_stack([np.sqrt(1 - u), s * np.cos(phi), s * np.sin(phi)])
    o = L.led_point() + np.array([0.05, 0, 0])
    hit = np.zeros(n, bool)
    for m in meshes:
        hit |= to_trimesh(m).ray.intersects_any(np.repeat(o[None], n, 0), d)
    with np.errstate(divide="ignore"):
        t = np.where(d[:, 2] < 0, -o[2] / d[:, 2], np.inf)
        fx, fy = o[0] + t * d[:, 0], o[1] + t * d[:, 1]
    floor = (fx > 100) & (fx < 1600) & (np.abs(fy) < 750)
    return 100 * float((~hit).mean()), 100 * float((~hit & floor).mean())


def sight_over_window(pts: np.ndarray, whole_frame: bool) -> float:
    """休息姿勢時，燈到鏡頭的視線在前壁內面（x 90）比窗頂高幾 mm，取最低的。

    whole_frame：只算落在畫面內的視線（左右、上下都要，每邊加 5°）；否則只看左右，上下不排除。"""
    from head_cad.parts import lens_centers

    H, head, low = hp(), BC.head_pose(), 999.0
    xl = H.FRONT_X + H.PANEL_T + H.CAM_LENS_PROTRUDE
    a = math.tan(math.radians(H.CAM_HFOV / 2 + H.FOV_MARGIN))
    b = math.tan(math.radians(H.CAM_VFOV / 2 + H.FOV_MARGIN))
    for name in ("rest", "rest_limit"):
        for yaw in BC.YAWS:
            head.set(BC.POSES[name], yaw)
            q = head.to_head(pts)
            for y, z in lens_centers():
                v = q - np.array([xl, y, z])
                ok = (v[:, 0] > 0.5) & (np.abs(v[:, 1]) < a * v[:, 0])
                if whole_frame:
                    ok &= np.abs(v[:, 2]) < b * v[:, 0]
                if ok.any():
                    c, p = head.to_cart(np.array([[xl, y, z]]))[0], pts[ok]
                    low = min(low, float((p[:, 2] + (c[2] - p[:, 2]) * (WALL_X - p[:, 0]) / (c[0] - p[:, 0])).min()))
    return low - (W.WINDOW_Z + W.WINDOW_H / 2)


def seat_cover_pct() -> float:
    """從正後方看，燈座擋住散熱片背面幾成（%）。"""
    sink = L.lamp()["sink"]
    b = sink.bounding_box()
    swept = Manifold.batch_hull([sink, sink.translate([-40, 0, 0])])
    return 100 * (swept ^ SEAT).volume() / W.SEAT_T / ((b[4] - b[1]) * (b[5] - b[2]))


def passage_cm2() -> float:
    """空氣往上走的通道最窄的地方有多大：圓肚裡扣掉燈與燈座，看到窗的上緣為止。"""
    free = DS.belly_solid() - WINDOW - Manifold.compose([SEAT, *W.lamp().values()])
    return min(free.slice(z).area() for z in range(70, int(W.WINDOW_Z + W.WINDOW_H / 2) + 1, 2)) / 100


def copied_sizes() -> dict[str, float]:
    """`short_and_belly.py` 只用標準函式庫，尺寸是抄的；這裡算出和零件差多少，全部要是 0。"""
    lm = L.lamp()
    pairs = {
        "window_w": (T.WINDOW[0] * 1000, W.WINDOW_W), "window_h": (T.WINDOW[1] * 1000, W.WINDOW_H), "corner": (T.CORNER * 1000, W.CORNER),
        "window_gap": (T.WINDOW_GAP * 1000, WALL_X - W.LED_X), "slots": (T.SLOTS_LEFT, 2 * len(W.SLOT_Y)), "seat_cover": (T.SEAT_COVER * 100, round(seat_cover_pct())),
        "plug_gap": (T.PLUG_GAP_MM, round(lm["plug"].min_gap(WINDOW, 60.0), 1)), "seat_gap": (T.SEAT_GAP_MM, round(lm["sink"].min_gap(SEAT, 60.0), 1)),
        "board_gap": (T.BOARD_GAP_MM, WALL_X - (W.LED_X - W.LED_H)), "base_gap": (T.BASE_GAP_MM, WALL_X - (W.LED_X - W.LED_H + P.LED_BASE_H)),
    }
    return {f"copied_{k}_diff": a - b for k, (a, b) in pairs.items()}


def numbers() -> dict[str, float]:
    n: dict[str, float] = {}

    def add(key: str, cover, extra=()) -> None:
        n[f"{key}_out_pct"], n[f"{key}_floor_pct"] = light([*CAR, *extra, *([cover] if cover is not None else [])])
        v = K.led_in_view(cover)
        n[f"{key}_view_moving_pct"] = max(x for k, x in v.items() if not k.startswith("rest"))
        n[f"{key}_view_rest_pct"], n[f"{key}_view_rest_limit_pct"] = v["rest"], v["rest_limit"]

    for key, cover in (("c_bare", None), ("c_box", SKIRT), ("c_dome", BELLY), ("c_window", WINDOW)):
        add(key, cover, [L.mount()])
    move_into_belly()
    add("belly", WINDOW, [SEAT])
    add("tall_bare", None)
    add("tall_box", SKIRT)
    lamp = {k: L.lamp()[k] for k in ("led", "board", "sink", "plug")}
    n["belly_overlap_mm3"] = sum((m ^ x).volume() for m in lamp.values() for x in (WINDOW, SEAT))
    n |= {f"{k}_to_{to}": m.min_gap(x, 60.0) for k, m in lamp.items() for to, x in (("belly", WINDOW), ("seat", SEAT))}
    n["belly_sight_center_mm"] = sight_over_window(L.led_point()[None], whole_frame=False)
    n["belly_sight_bulb_mm"] = sight_over_window(K.bulb_points(), whole_frame=True)
    n["belly_top_gap_mm"] = 125.0 - max(m.bounding_box()[5] for m in lamp.values())  # [I 線] 頂面內側 z 125
    n["seat_cover_pct"], n["passage_cm2"] = seat_cover_pct(), passage_cm2()
    # 燈如果留在車上，現在這件圓肚往前拉會不會碰到（混合做法，沒選用）
    n["pull_off_hits"] = sum(sum((m ^ WINDOW.translate([d, 0, 0])).volume() for m in lamp.values()) > 0.5 for d in range(0, 61, 2))
    n["tall_low_z"] = min(lamp[k].bounding_box()[2] for k in ("sink", "board", "led"))
    n["tall_high_z"] = max(lamp[k].bounding_box()[5] for k in ("sink", "board", "led"))
    # 溫度估算的出光比例改用實際零件的，每一項最多再熱幾度
    vents = T.WINDOW_M2 + T.SLOTS_LEFT * T.SLOT_M2
    a, b = (T.belly(5.0, vents, bad=True, out=x) for x in (None, n["belly_out_pct"] / 100))
    n["real_out_extra_c"] = max(b[k] - a[k] for k in a if k.endswith("_c"))
    n |= copied_sizes()
    return n


#: belly_option.md 引用的數字
QUOTED: dict[str, float] = {
    "c_bare_floor_pct": 38, "c_box_floor_pct": 38, "c_dome_floor_pct": 38, "belly_floor_pct": 23.5, "belly_out_pct": 54, "real_out_extra_c": 0.04, "tall_bare_floor_pct": 44, "tall_box_floor_pct": 44,
    "c_bare_view_moving_pct": 0, "c_box_view_moving_pct": 0, "c_dome_view_moving_pct": 0, "belly_view_moving_pct": 0, "tall_bare_view_moving_pct": 0, "tall_box_view_moving_pct": 0,
    "c_bare_view_rest_pct": 100, "c_bare_view_rest_limit_pct": 100, "c_box_view_rest_pct": 100, "c_box_view_rest_limit_pct": 100, "c_dome_view_rest_pct": 0, "c_dome_view_rest_limit_pct": 0,
    "c_window_view_rest_pct": 99, "c_window_view_rest_limit_pct": 62,
    "belly_view_rest_pct": 0, "belly_view_rest_limit_pct": 0, "tall_bare_view_rest_pct": 40, "tall_box_view_rest_pct": 40, "tall_bare_view_rest_limit_pct": 100, "tall_box_view_rest_limit_pct": 100,
    "belly_overlap_mm3": 0, "belly_top_gap_mm": 15, "belly_sight_center_mm": 7.6, "belly_sight_bulb_mm": 5.1,
    "seat_cover_pct": 12, "passage_cm2": 54, "pull_off_hits": 5, "tall_low_z": 82, "tall_high_z": 110,
}


def quoted() -> dict[str, float]:
    """文件引用的數字，加上 I 線 envelope.json 的距離，以及抄過來的尺寸（差要是 0）。"""
    gaps = json.loads((HERE.parents[1] / "dome_shell" / "belly_window" / "envelope.json").read_text(encoding="utf-8"))["hot_gap_mm"]
    return QUOTED | {k: float(v) for k, v in gaps.items()} | {k: 0.0 for k in copied_sizes()}


def draw(path: Path) -> None:
    from light_mount_cad import render as R

    fig, axs = R.plt.subplots(1, 3, figsize=(20, 8.4))

    def base(ax, shell, title):
        for k, ms in BC.cart_solids().items():
            for c in ms:
                if k in ("chassis", "saddle_legless"):
                    R.section(ax, c, 0.0, R.GREY)
                elif k == "track_belt" and c.bounding_box()[1] > 0:
                    for q in R.cut(c, 117.0):
                        ax.plot(q[:, 0], q[:, 1], color=R.TRACK, lw=1.2, ls="--")
        if shell is not None:
            R.section(ax, shell, 0.0, "#c4663a")
        for k in ("sink", "board", "led"):
            R.section(ax, L.lamp()[k], 0.0, R.LAMP[k], ec="#333", lw=0.6)
        ax.axhline(0, color="#777", lw=2)
        ax.set_xlim(20, 132)
        ax.set_ylim(-4, 138)
        ax.set_aspect("equal")
        ax.set_title(title, fontsize=15)
        o = L.led_point()
        R.dim(ax, (122, 0), (122, o[2]), f"燈高 {o[2]:.0f}")
        return o

    def rays(ax, o, angles, length):
        for deg in angles:
            r = math.radians(deg)
            ax.plot([o[0], o[0] + length * math.cos(r)], [o[2], o[2] + length * math.sin(r)], color="#e0b000", lw=1.2)

    for ax, shell, title in ((axs[0], None, "C 車頭平台，不裝外殼（沒選用）"), (axs[1], BELLY, "C 車頭平台，裝圓頂外殼（沒選用）")):
        o = base(ax, shell, title)
        R.section(ax, L.mount(), 0.0, R.MOUNT)
        R.section(ax, L.mount(), P.SCREW_Y, R.MOUNT, alpha=0.35)
        rays(ax, o, (-60, -30, 0, 30, 60), 30)
    axs[0].axhspan(48, 72, xmin=0.72, color="#c0392b", alpha=0.12)
    axs[0].text(101, 77, "48～72 mm 高的\n橫桿會頂到燈", fontsize=11, color="#c0392b", ha="left")
    R.note(axs[1], "燈珠離圓肚 5 mm", (82, 62), (104, 36), "#c4663a")
    move_into_belly()
    o = base(axs[2], WINDOW, "燈在圓肚裡（使用者選的）")
    R.section(axs[2], SEAT, 0.0, R.MOUNT)
    R.section(axs[2], SEAT, W.HOLE_Y - W.TOWER_W / 2 + 1, R.MOUNT, alpha=0.35)
    R.section(axs[2], W.posts(), W.POST_Y, "#c4663a", alpha=0.35)
    rays(axs[2], o, (-40, -20, 0, 20, 40), 42)
    R.note(axs[2], "窗 32 × 22，四角切 6", (90, 107), (103, 124), "#c4663a")
    R.note(axs[2], "柱子", (53, 115), (62, 131), "#c4663a")
    R.note(axs[2], "燈座", (46, 76), (30, 66), "#3b7a57")
    R.save(fig, path, "燈的位置比較：從左側切開，右邊是車頭（單位 mm）", "灰＝車，橘＝圓肚，綠＝燈座（列印件），灰銀＝散熱片，深藍＝燈板，黃＝燈珠與光的方向，虛線＝履帶。淺色＝不在正中間的部分。燈的外形是假設。")


def main() -> int:
    if "--draw" in sys.argv:
        draw(HERE.parent / "images" / "position_compare.png")
        return 0
    n = numbers()
    if "--check" in sys.argv:
        wrong = {k: (n[k], q) for k, q in quoted().items() if round(n[k], len(str(q).split(".")[1]) if isinstance(q, float) else 0) != q}
        for k, (got, q) in wrong.items():
            print(f"不一致：{k} 計算 {got:.2f}，文件寫 {q}")
        print("一致" if not wrong else f"{len(wrong)} 個不一致")
        return bool(wrong)
    for k, v in n.items():
        print(f"{k:28s} {v:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
