"""鴨子燈三個候選位置的幾何檢查與比較圖。開發工具，沒有接進 CI。

    pip install -r ../../box_shell/cad/requirements-dev.txt     # Python 3.12
    python positions.py            # 印出數字（README §5 引用）
    python positions.py --draw     # 另外輸出 ../images/positions.png，要有中文字型

唯讀借用 `box_shell/cad`（它再借 tracks、head_shell、dock 的 CAD）。燈只用一個方塊代表，**不是固定座設計**。
座標：車座標 x 前、y 左、z 上，地板 z = 0；頭上的位置用頭殼列印座標。
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "box_shell" / "cad"))

from box_shell_cad import check as C  # noqa: E402
from box_shell_cad import shape as S  # noqa: E402
from box_shell_cad.deps import Manifold, box, cyl, hp, to_trimesh  # noqa: E402

H = hp()
BOARD = (40.0, 28.0)  # 整合線給的尺寸，官方頁沒寫
BOARD_T, LED_H, GAP = 1.6, 8.0, 10.0  # [估] 板厚、燈座加燈珠高；[設計] 板子後面留給散熱片與空氣
PANEL_X = H.FRONT_X + H.PANEL_T  # 頭前面板外面

#: 位置：(名稱, 在頭上嗎, 板子背面 x, 中心 y, 中心 z, 直放嗎)
PLACES = {
    "A": ("頭：兩眼中間", True, PANEL_X + 3.0, 0.0, 133.0, True),
    "B": ("身體前下方", False, 46.0, 0.0, 98.0, False),
    "C": ("車頭平台", False, 76.0, 0.0, 57.0, False),
}


def lamp(key: str) -> dict[str, Manifold]:
    """板子＋散熱空間＋燈珠的示意方塊（A 在頭殼座標，B、C 在車座標）。"""
    _, head, x, y, z, tall = PLACES[key]
    w, h = (BOARD[1], BOARD[0]) if tall else BOARD
    back = 3.0 if head else GAP
    led_z = z + 6.0 if tall else z
    led_y = y if tall else y + 6.0
    return {
        "back": box(x - back, x, y - w / 2 + 6, y + w / 2 - 6, z - h / 2 + 4, z + h / 2 - 4),
        "board": box(x, x + BOARD_T, y - w / 2, y + w / 2, z - h / 2, z + h / 2),
        "led": cyl("x", (0, led_y, led_z), 10.0, x + BOARD_T, x + BOARD_T + 1.6)
        + cyl("x", (0, led_y, led_z), 4.0, x + BOARD_T + 1.6, x + BOARD_T + LED_H),
    }


def led_point(key: str) -> np.ndarray:
    b = np.array(lamp(key)["led"].bounding_box())
    return np.array([b[3], (b[1] + b[4]) / 2, (b[2] + b[5]) / 2])


def points(m: Manifold) -> np.ndarray:
    return C.sample(m, 2.0)


def lamp_points(key: str) -> np.ndarray:
    return np.vstack([points(m) for m in lamp(key).values()])


# ------------------------------------------------------------------ 檢查
def in_camera(key: str) -> dict[str, int]:
    """燈有沒有進到鏡頭視角（名目視角每邊加 5°）。回傳進到視角的取樣點數。"""
    from head_cad.parts import lens_centers

    xl = PANEL_X + H.CAM_LENS_PROTRUDE
    a = math.tan(math.radians(H.CAM_HFOV / 2 + H.FOV_MARGIN))
    b = math.tan(math.radians(H.CAM_VFOV / 2 + H.FOV_MARGIN))
    hp_ = C.head_pose()
    out = {}
    pts = lamp_points(key)
    for name, pose in C.POSES.items():
        if name.startswith("rest"):
            continue
        n = 0
        for yaw in C.YAWS:
            hp_.set(pose, yaw)
            q = pts if PLACES[key][1] else hp_.to_head(pts)
            for y, z in lens_centers():
                v = q - np.array([xl, y, z])
                n += int(((v[:, 0] > 0.5) & (np.abs(v[:, 1]) < a * v[:, 0]) & (np.abs(v[:, 2]) < b * v[:, 0])).sum())
        out[name] = n
    return out


def head_gap(key: str) -> dict[str, float]:
    """B、C：頭在各姿勢（左右轉 ±45°）離燈最近幾 mm。"""
    import trimesh

    hp_ = C.head_pose()
    tm = trimesh.util.concatenate([to_trimesh(m) for m in lamp(key).values()])
    lo, hi = tm.bounds
    out = {}
    for name, pose in C.POSES.items():
        best = 99.0
        for yaw in C.YAWS:
            hp_.set(pose, yaw)
            w = hp_.to_cart(C.head_points())
            near = w[np.all((w > lo - 60) & (w < hi + 60), axis=1)]
            if len(near):
                best = min(best, float(trimesh.proximity.closest_point(tm, near)[1].min()))
        out[name] = round(best, 1)
    return out


def stray(key: str) -> dict[str, tuple[int, int]]:
    """燈珠的光直接打到鏡頭的角度：(離開燈軸幾度, 進鏡頭時離鏡頭軸幾度)，取兩顆鏡頭中較小的。

    離燈軸 90° 以上＝直射不到。進鏡頭角度大於視角一半就不會成像，但仍可能有眩光。"""
    from head_cad.parts import lens_centers

    hp_, xl, out = C.head_pose(), PANEL_X + H.CAM_LENS_PROTRUDE, {}
    for name, pose in C.POSES.items():
        if name.startswith("rest"):
            continue
        hp_.set(pose)
        led = led_point(key)[None]
        axis = led + np.array([[1.0, 0, 0]])
        if not PLACES[key][1]:
            led, axis = hp_.to_head(led), hp_.to_head(axis)
        best = (180, 180)
        for y, z in lens_centers():
            v = np.array([xl, y, z]) - led[0]
            v = v / np.linalg.norm(v)
            off = math.degrees(math.acos(float(np.clip(v @ (axis - led)[0], -1, 1))))
            inc = math.degrees(math.acos(float(np.clip(-v[0], -1, 1))))
            best = min(best, (round(off), round(inc)))
        out[name] = best
    return out


def beam(key: str, n: int = 4000) -> dict[str, dict[str, float]]:
    """燈朝正前方（朗伯分布）的光，被頭擋掉多少、落在車前 1.5 m 內地面多少（%）。頭用凸包，偏保守。"""
    import trimesh

    rng = np.random.default_rng(0)
    u, phi = rng.random(n), 2 * math.pi * rng.random(n)
    s = np.sqrt(u)
    d = np.column_stack([np.sqrt(1 - u), s * np.cos(phi), s * np.sin(phi)])
    hp_ = C.head_pose()
    hull = trimesh.convex.convex_hull(np.vstack([to_trimesh(C.head_solids()[k]).vertices for k in ("head_body", "head_front_panel")]))
    out = {}
    for name, pose in C.POSES.items():
        hp_.set(pose)
        if PLACES[key][1]:
            o = hp_.to_cart(led_point(key))[0]
            tip = hp_.to_cart(np.zeros((1, 3)))[0]
            dd = hp_.to_cart(d) - tip
            hit = np.zeros(n, bool)
        else:
            o, dd = led_point(key), d
            tm = trimesh.Trimesh(hp_.to_cart(hull.vertices), hull.faces, process=False)
            hit = tm.ray.intersects_any(np.repeat(o[None], n, 0), dd)
        with np.errstate(divide="ignore", invalid="ignore"):
            t = np.where(dd[:, 2] < 0, -o[2] / dd[:, 2], np.inf)
            fx, fy = o[0] + t * dd[:, 0], o[1] + t * dd[:, 1]
        floor = (~hit) & (fx > 100) & (fx < 1600) & (np.abs(fy) < 750)
        out[name] = {"blocked_pct": round(100 * hit.mean(), 0), "floor_pct": round(100 * floor.mean(), 0), "led_z": round(float(o[2]), 0)}
    return out


def eye_margin() -> float:
    """A：從斜 30° 看，燈擋不擋得到眼睛的狀態環。正值＝還差幾 mm 才擋到。"""
    from head_cad.parts import eye_centers

    pts = lamp_points("A")
    y0 = eye_centers()[0][0]
    screen_x = H.FRONT_X
    edge = abs(y0) - H.EYE_ACTIVE_D / 2  # 顯示區靠中間那一側
    near = pts[np.abs(pts[:, 2] - H.EYE_Z) < H.EYE_ACTIVE_D / 2]
    line = edge - (near[:, 0] - screen_x) * math.tan(math.radians(H.EYE_VIEW_DEG))
    return round(float((line - np.abs(near[:, 1])).min()), 1)


def neck_increase(grams: float) -> float:
    """A：頭多 grams 克，低頭看路時脖子力矩多幾 %。用 box_shell 的算法（只算頭殼與元件，偏保守）。"""
    nm = C.neck_moment()
    w = nm["poses"][nm["worst_held_pose"]]["neck_pitch"]
    hp_ = C.head_pose()
    hp_.set(C.POSES[nm["worst_held_pose"]])
    arm = (hp_.to_cart(led_point("A"))[0][0] - hp_.joint("neck_pitch")[0]) / 1000
    return round(100 * grams / 1000 * C.G * arm / w["now_nm"], 1)


def overlaps() -> dict[str, float]:
    """燈和現有零件、箱型外殼重疊的體積（mm³）。"""
    out = {}
    a = Manifold.batch_boolean(list(lamp("A").values()), _add())
    out["A_頭殼與元件"] = sum((a ^ m).volume() for k, m in C.head_solids().items())
    out["A_面罩框"] = (a ^ S.visor()).volume()
    for key in "BC":
        m = Manifold.batch_boolean(list(lamp(key).values()), _add())
        out[f"{key}_車"] = sum((m ^ x).volume() for ms in C.cart_solids().values() for x in ms)
        for k, x in S.body_parts().items():
            v = (m ^ x).volume()
            if v > 0:
                out[f"{key}_{k}"] = v
    return {k: round(v, 1) for k, v in out.items()}


def _add():
    from manifold3d import OpType

    return OpType.Add


def report() -> None:
    for k, v in PLACES.items():
        print(k, v[0], "燈珠前端", led_point(k).round(1))
        print("   進到鏡頭視角的點", in_camera(k))
        print("   直射鏡頭（離燈軸°, 離鏡頭軸°）", stray(k))
        if not v[1]:
            print("   頭離燈最近 mm", head_gap(k))
        for name, b in beam(k).items():
            print(f"   {name:11s} 燈高 {b['led_z']:4.0f}  被頭擋 {b['blocked_pct']:3.0f}%  照到前方地面 {b['floor_pct']:3.0f}%")
    print("A 斜 30° 看眼睛的餘裕 mm", eye_margin())
    print("A 頭多 6 g／20 g：脖子力矩多 %", neck_increase(6), neck_increase(20))
    print("重疊 mm³", overlaps())


# ------------------------------------------------------------------ 圖
def draw(path: Path) -> None:
    from box_shell_cad import render as R

    colors = {"A": "#8a4bd0", "B": "#d2691e", "C": "#1f8a4c"}

    def lamps(pose, only=None):
        hp_ = C.head_pose()
        hp_.set(pose)
        out = []
        for k in PLACES if only is None else only:
            for part, m in lamp(k).items():
                t = R.tris(m)
                if PLACES[k][1]:
                    t = hp_.to_cart(t.reshape(-1, 3)).reshape(-1, 3, 3)
                out.append((t, "#ffe36b" if part == "led" else colors[k]))
        return out

    plt = R.plt
    fig, axs = plt.subplots(1, 4, figsize=(20, 7.4), gridspec_kw={"width_ratios": [1.05, 1, 1, 1]})
    show = lambda ax, pose, view, b, px=2.6: R.show(ax, R.scene(cover=False, visor=False, pose=pose) + lamps(pose), view, b, px)  # noqa: E731
    show(axs[0], {}, R.FRONT, (-150, 150, -5, 465))
    axs[0].set_title("前視（頭在中立姿勢）", fontsize=14)
    pts = {"A": (0, 372), "B": (0, 98), "C": (0, 57)}
    for k, (tx, ty) in {"A": (-143, 300), "B": (72, 214), "C": (-143, 178)}.items():
        axs[0].annotate(f"{k} {PLACES[k][0]}", xy=pts[k], xytext=(tx, ty), fontsize=13, weight="bold", color=colors[k], bbox=dict(fc="white", ec=colors[k], pad=3), arrowprops=dict(arrowstyle="->", color=colors[k], lw=1.6))
    for ax, (pose, title) in zip(axs[1:], (("talk", "對話、待機（頭抬著）"), ("nav_look", "移動時低頭看路"), ("rest", "休息（頭放下來）"))):
        show(ax, C.POSES[pose], R.LEFT, (-215, 165, -5, 465), 2.2)
        ax.set_title(title, fontsize=14)
        hp_ = C.head_pose()
        hp_.set(C.POSES[pose])
        for k in PLACES:
            p = led_point(k)
            if PLACES[k][1]:
                q = hp_.to_cart(np.array([p, p + [70, 0, 0]]))
            else:
                q = np.array([p, p + [70, 0, 0]])
            a, b = (-q[0][0], q[0][2]), (-q[1][0], q[1][2])
            ax.annotate("", xy=b, xytext=a, arrowprops=dict(arrowstyle="-|>", color=colors[k], lw=2.4))
            down = q[1][2] - q[0][2] < -60  # 箭頭幾乎朝下時，字放旁邊
            ax.text(b[0] - (16 if down else 3), b[1] + (4 if down else 9), k, color=colors[k], fontsize=15, weight="bold", ha="center")
    fig.suptitle("鴨子燈的三個候選位置（方塊是示意，不是固定座設計；燈還沒買）", fontsize=17, y=0.985)
    fig.text(0.5, 0.02, "側視的左邊是前方，箭頭是燈照的方向。元件外形是示意；線材、電池盒沒有畫。圖上沒有加箱型外殼。", ha="center", fontsize=12)
    fig.tight_layout(rect=(0, 0.045, 1, 0.965))
    fig.savefig(path, dpi=90)
    plt.close(fig)


if __name__ == "__main__":
    report()
    if "--draw" in sys.argv:
        draw(HERE.parent / "images" / "positions.png")
