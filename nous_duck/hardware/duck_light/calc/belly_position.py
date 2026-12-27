"""燈裝在圓頂外殼圓肚裡（圓肚開窗）的幾何檢查與比較圖。開發工具，沒有接進 CI。

    pip install -r ../cad/requirements-dev.txt     # Python 3.12
    python belly_position.py            # 印出數字
    python belly_position.py --check    # 核對 ../belly_option.md 引用的數字
    python belly_position.py --draw     # 重畫 ../images/position_compare.png，要有中文字型

唯讀借用 `dome_shell/cad`。窗的位置與燈的位置是 I 線（外殼那條線）給的；**圓肚開窗、燈座都還沒設計**。
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "cad"))

from light_mount_cad import check as K  # noqa: E402
from light_mount_cad import params as P  # noqa: E402
from light_mount_cad import parts as L  # noqa: E402
from light_mount_cad.deps import BC, BS, DX, box, hp, to_trimesh  # noqa: E402

LED_FACE_X, LAMP_MID_Z = 78.0, 96.0  # [I 線] 燈面與中心
BELLY = DX.placed()["belly"]
WINDOW = BELLY - box(80, 100, -16, 16, 85, 107)  # [I 線] 寬 32 × 高 22，中心 z 96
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


def led_in_view(cover=None) -> dict[str, float]:
    """各姿勢下，畫面裡看得到幾成燈珠（%）。只算外殼的遮擋，沒有算機身。取左右轉與兩顆鏡頭中最多的。"""
    from head_cad.parts import lens_centers

    H = hp()
    xl = H.FRONT_X + H.PANEL_T + H.CAM_LENS_PROTRUDE
    a = math.tan(math.radians(H.CAM_HFOV / 2 + H.FOV_MARGIN))
    b = math.tan(math.radians(H.CAM_VFOV / 2 + H.FOV_MARGIN))
    pts = BC.sample(L.lamp()["led"], 1.0)
    pts = pts[pts[:, 0] > L.led_point()[0] - 7.0]  # 只留會發光的燈珠，不含底座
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
                    # 從鏡頭往燈珠看，中間有沒有外殼
                    ray = pts[i] - c
                    far = np.linalg.norm(ray, axis=1)
                    loc, idx, _ = tm.ray.intersects_location(np.repeat(c[None], len(i), 0), ray / far[:, None])
                    blocked = np.unique(idx[np.linalg.norm(loc - c, axis=1) < far[idx] - 0.2]) if len(loc) else []
                    ok[i[blocked]] = False
                best = max(best, 100 * float(ok.mean()))
        out[name] = best
    return out


def sight_height(wall_x: float = 90.0) -> float:
    """休息姿勢時，燈珠到鏡頭的視線穿過前壁的最低高度。只算燈珠在畫面內的情況。"""
    from head_cad.parts import lens_centers

    H, head, o, low = hp(), BC.head_pose(), L.led_point(), 999.0
    xl = H.FRONT_X + H.PANEL_T + H.CAM_LENS_PROTRUDE
    half = math.radians(H.CAM_HFOV / 2 + H.FOV_MARGIN)
    for name in ("rest", "rest_limit"):
        for yaw in BC.YAWS:
            head.set(BC.POSES[name], yaw)
            q = head.to_head(o[None])[0]
            for y, z in lens_centers():
                if abs(math.atan2(q[1] - y, q[0] - xl)) < half:
                    c = head.to_cart(np.array([[xl, y, z]]))[0]
                    low = min(low, float(o[2] + (c[2] - o[2]) * (wall_x - o[0]) / (c[0] - o[0])))
    return low


def numbers() -> dict[str, float]:
    n: dict[str, float] = {}

    def add(key: str, cover, extra=()) -> None:
        n[f"{key}_out_pct"], n[f"{key}_floor_pct"] = light([*CAR, *extra, *([cover] if cover is not None else [])])
        v = led_in_view(cover)
        n[f"{key}_view_moving_pct"] = max(x for k, x in v.items() if not k.startswith("rest"))
        n[f"{key}_view_rest_pct"], n[f"{key}_view_rest_limit_pct"] = v["rest"], v["rest_limit"]

    for key, cover in (("c_bare", None), ("c_box", SKIRT), ("c_dome", BELLY)):
        add(key, cover, [L.mount()])
    move_into_belly()
    for key, cover in (("belly", WINDOW), ("tall_bare", None), ("tall_box", SKIRT)):
        add(key, cover)
    lamp = [L.lamp()[k] for k in ("sink", "board", "led")]
    n["belly_overlap_mm3"] = sum((m ^ WINDOW).volume() for m in lamp)
    n["belly_gap_mm"] = min(m.min_gap(WINDOW, 60.0) for m in lamp)
    n["belly_plug_gap_mm"] = L.lamp()["plug"].min_gap(WINDOW, 60.0)
    n["belly_sight_over_window_mm"] = sight_height() - 107.0  # 視線在前壁處比窗頂高多少
    n["belly_top_gap_mm"] = 125.0 - max(m.bounding_box()[5] for m in lamp)  # [I 線] 頂面內側 z 125
    n["pull_off_hits"] = sum((m ^ WINDOW.translate([d, 0, 0])).volume() > 0.5 for d in range(0, 101, 2) for m in lamp)
    n["box_gap_mm"] = min(m.min_gap(SKIRT, 60.0) for m in lamp)
    n["box_overlap_mm3"] = sum((m ^ x).volume() for m in lamp for x in BS.body_parts().values())
    n["tall_low_z"] = min(m.bounding_box()[2] for m in lamp)
    n["tall_high_z"] = max(m.bounding_box()[5] for m in lamp)
    return n


#: belly_option.md 引用的數字
QUOTED: dict[str, float] = {
    "c_bare_floor_pct": 38, "c_box_floor_pct": 38, "c_dome_floor_pct": 38, "belly_floor_pct": 26, "tall_bare_floor_pct": 44, "tall_box_floor_pct": 44,
    "c_bare_view_moving_pct": 0, "c_box_view_moving_pct": 0, "c_dome_view_moving_pct": 0, "belly_view_moving_pct": 0, "tall_bare_view_moving_pct": 0, "tall_box_view_moving_pct": 0,
    "c_bare_view_rest_pct": 100, "c_box_view_rest_pct": 100, "c_dome_view_rest_pct": 0, "c_dome_view_rest_limit_pct": 0,
    "belly_view_rest_pct": 0, "belly_view_rest_limit_pct": 0, "tall_bare_view_rest_limit_pct": 100, "tall_box_view_rest_limit_pct": 100,
    "belly_overlap_mm3": 0, "belly_gap_mm": 12.0, "belly_plug_gap_mm": 6.2, "belly_top_gap_mm": 15, "belly_sight_over_window_mm": 7.6,
    "pull_off_hits": 0, "box_gap_mm": 15.1, "box_overlap_mm3": 0, "tall_low_z": 82, "tall_high_z": 110,
}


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

    for ax, shell, title in ((axs[0], None, "C 車頭平台，不裝外殼"), (axs[1], BELLY, "C 車頭平台，裝圓頂外殼")):
        o = base(ax, shell, title)
        R.section(ax, L.mount(), 0.0, R.MOUNT)
        R.section(ax, L.mount(), P.SCREW_Y, R.MOUNT, alpha=0.35)
        rays(ax, o, (-60, -30, 0, 30, 60), 30)
    axs[0].axhspan(48, 72, xmin=0.72, color="#c0392b", alpha=0.12)
    axs[0].text(101, 77, "48～72 mm 高的\n橫桿會頂到燈", fontsize=11, color="#c0392b", ha="left")
    R.note(axs[1], "燈珠離圓肚 5 mm", (82, 62), (104, 36), "#c4663a")
    move_into_belly()
    rays(axs[2], base(axs[2], WINDOW, "燈在圓肚裡，圓肚開窗（提案）"), (-40, -20, 0, 20, 40), 42)
    R.note(axs[2], "窗 32 × 22", (90, 107), (108, 124), "#c4663a")
    R.note(axs[2], "燈座還沒設計", (62, 84), (52, 68), "#555")
    R.save(fig, path, "燈的位置比較：從左側切開，右邊是車頭（單位 mm）", "灰＝車，橘＝圓肚，綠＝C 的燈座，灰銀＝散熱片，深藍＝燈板，黃＝燈珠與光的方向，虛線＝履帶。燈的外形是假設；圓肚的窗是示意。")


def main() -> int:
    if "--draw" in sys.argv:
        draw(HERE.parent / "images" / "position_compare.png")
        return 0
    n = numbers()
    if "--check" in sys.argv:
        wrong = {k: (n[k], q) for k, q in QUOTED.items() if round(n[k], 1 if isinstance(q, float) else 0) != q}
        for k, (got, q) in wrong.items():
            print(f"不一致：{k} 計算 {got:.2f}，文件寫 {q}")
        print("一致" if not wrong else f"{len(wrong)} 個不一致")
        return bool(wrong)
    for k, v in n.items():
        print(f"{k:28s} {v:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
