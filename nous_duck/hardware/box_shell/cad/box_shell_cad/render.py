"""README 用的圖（自己做深度緩衝的正投影，matplotlib 標尺寸）。開發工具：CI 不跑。

    python -m box_shell_cad.render     # 輸出到 ../images/，字型用系統的中文字型

圖裡的元件（麥克風、鏡頭、眼睛、喇叭）是**示意**外形；線材、電池盒、天線沒有畫。
"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

from . import check as C  # noqa: E402
from . import params as P  # noqa: E402
from . import shape as S  # noqa: E402
from .deps import hp  # noqa: E402

IMG = Path(__file__).resolve().parents[2] / "images"
plt.rcParams["font.sans-serif"] = ["PingFang TC", "Heiti TC", "Hiragino Sans", "Arial Unicode MS", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

CREAM, TEAL, DARK, TRACK, GREY = "#efe6d2", "#2f8f8b", "#4a4d50", "#2b2b2b", "#9a9da0"
DUCK = "#c9ccd0"
ORANGE = "#d08a2a"
STAMP = "設計 v0，未列印、未實機"


def tris(m) -> np.ndarray:
    mesh = m.to_mesh()
    return np.asarray(mesh.vert_properties)[:, :3][np.asarray(mesh.tri_verts)]


def scene(cover=True, visor=True, trim=False, h2=False, pose=None, yaw=0.0):
    """[(三角形（車座標）, 顏色)]"""
    out = []
    for k, ms in C.cart_solids().items():
        for m in ms:
            out.append((tris(m), TRACK if k == "track_belt" else GREY))
    skip = ("head_assembly", "left_antenna_holder", "right_antenna_holder")
    h = C.head_pose()
    h.set(pose or {}, yaw)
    neck = ("neck_pitch_assembly", "head_pitch_to_yaw", "neck_yaw_assembly")
    for gi in h.k.mesh_geoms(neck):  # 頸部跟著姿勢動
        v, f = h.k.geom_world(gi)
        out.append(((v - h.org)[f], DUCK))
    for p in C.track_duck().parts:
        if p.body not in skip + neck:
            out.append((p.vertices[p.faces], DUCK if p.name.startswith("body_") else GREY))

    def put(m, color):
        t = tris(m)
        out.append((h.to_cart(t.reshape(-1, 3)).reshape(-1, 3, 3), color))

    H = hp()
    for k, m in C.head_solids().items():
        if k == "led" or (h2 and k.startswith("head_")):
            continue
        put(m, "#1b1d20" if k.startswith(("camera", "eye_module", "mic")) and k != "mic_pad" else DARK)
    # 眼睛螢幕與青色外圈（示意）
    from head_cad.parts import eye_centers

    from .deps import cyl

    for y, z in eye_centers():
        x = H.FRONT_X + 0.4
        put(cyl("x", (0, y, z), H.EYE_ACTIVE_D / 2, x, x + 0.3), "#35d0d6")
        put(cyl("x", (0, y, z), H.EYE_ACTIVE_D / 2 - 2.6, x + 0.3, x + 0.6), "#f4f7f8")
        put(cyl("x", (0, y, z), 6.0, x + 0.6, x + 0.9), "#1b1d20")
    if h2:
        put(S.head_box_h2(), CREAM)
    if visor:
        put(S.visor(), TEAL)
    if cover:
        for k, m in S.body_parts().items():
            out.append((tris(m), TEAL if k == "front_skirt" else DARK if k.startswith("rail") else CREAM))
    if trim:
        out += [(tris(m), TEAL) for m in S.optional_parts().values()]
    return out


def raster(items, right, up, bounds, px=3.0):
    """正投影到 (right, up) 平面，朝 right × up 的方向看回來。回傳 RGBA。"""
    right, up = np.asarray(right, float), np.asarray(up, float)
    toward = np.cross(right, up)
    u0, u1, v0, v1 = bounds
    w, h = int((u1 - u0) * px), int((v1 - v0) * px)
    zb = np.full((h, w), -1e9)
    img = np.ones((h, w, 4))
    light = toward * 0.75 + up * 0.55 - right * 0.35
    light /= np.linalg.norm(light)
    for T, color in items:
        base = np.array(matplotlib.colors.to_rgb(color))
        n = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
        ln = np.linalg.norm(n, axis=1)
        keep = (ln > 1e-9) & (n @ toward > 0)
        T, n = T[keep], n[keep] / ln[keep][:, None]
        shade = 0.42 + 0.58 * np.clip(n @ light, 0, 1)
        U, V, D = (T @ right - u0) * px, (T @ up - v0) * px, T @ toward
        for i in range(len(T)):
            u, v, d = U[i], V[i], D[i]
            a, b = max(int(u.min()), 0), min(int(np.ceil(u.max())) + 1, w)
            c, e = max(int(v.min()), 0), min(int(np.ceil(v.max())) + 1, h)
            if a >= b or c >= e:
                continue
            gx, gy = np.meshgrid(np.arange(a, b) + 0.5, np.arange(c, e) + 0.5)
            den = (v[1] - v[2]) * (u[0] - u[2]) + (u[2] - u[1]) * (v[0] - v[2])
            if abs(den) < 1e-9:
                continue
            l0 = ((v[1] - v[2]) * (gx - u[2]) + (u[2] - u[1]) * (gy - v[2])) / den
            l1 = ((v[2] - v[0]) * (gx - u[2]) + (u[0] - u[2]) * (gy - v[2])) / den
            l2 = 1 - l0 - l1
            z = l0 * d[0] + l1 * d[1] + l2 * d[2]
            ok = (l0 >= -1e-6) & (l1 >= -1e-6) & (l2 >= -1e-6) & (z > zb[c:e, a:b])
            zb[c:e, a:b][ok] = z[ok]
            img[c:e, a:b][ok] = [*(base * shade[i]), 1]
    # 輪廓線：深度跳動大的地方描邊
    dz = np.maximum(np.abs(np.diff(zb, axis=0, prepend=zb[:1])), np.abs(np.diff(zb, axis=1, prepend=zb[:, :1])))
    img[(dz > 4) & (zb > -1e8)] *= [0.45, 0.45, 0.45, 1]
    return img


FRONT = ((0, 1, 0), (0, 0, 1))
LEFT = ((-1, 0, 0), (0, 0, 1))
TOP = ((0, -1, 0), (1, 0, 0))
REAR = ((0, -1, 0), (0, 0, 1))


def iso(az: float, el: float):
    a, e = np.radians(az), np.radians(el)
    t = np.array([np.cos(e) * np.cos(a), np.cos(e) * np.sin(a), np.sin(e)])
    r = np.cross([0, 0, 1], t)
    r /= np.linalg.norm(r)
    return r, np.cross(t, r)


def show(ax, items, view, bounds, px=3.0):
    ax.imshow(raster(items, *view, bounds, px), origin="lower", extent=bounds, interpolation="antialiased")
    ax.set_aspect("equal")
    ax.set_xlim(bounds[:2])
    ax.set_ylim(bounds[2:])
    ax.axis("off")


def dim(ax, a, b, text, off=(0, 0), color="#b3261e"):
    a, b = np.add(a, off), np.add(b, off)
    ax.annotate("", xy=a, xytext=b, arrowprops=dict(arrowstyle="<->", color=color, lw=1.2, shrinkA=0, shrinkB=0))
    vert = abs(a[0] - b[0]) < 1e-6
    ax.text(*((a + b) / 2), text, color=color, fontsize=9.5, ha="center", va="center", rotation=90 if vert else 0, bbox=dict(fc="white", ec="none", pad=1.0, alpha=0.9))


def three_views(path: Path) -> None:
    it = scene()
    fig, axs = plt.subplots(2, 2, figsize=(14, 14.2))
    ax = axs[0, 0]
    show(ax, it, FRONT, (-190, 190, -60, 470))
    ax.set_title("前視", fontsize=13)
    dim(ax, (-104, 0), (104, 0), "罩子寬 208", (0, -22))
    dim(ax, (-134.7, 0), (134.7, 0), "履帶外寬 269", (0, -46))
    dim(ax, (165, 0), (165, 443.8), "全高 444（中立姿勢）")
    dim(ax, (-150, 64), (-150, 284), "罩子高 220（離地 64～284）", (-14, 0))
    ax = axs[0, 1]
    show(ax, it, LEFT, (-190, 230, -60, 470))
    ax.set_title("左側視（左邊是前方）", fontsize=13)
    dim(ax, (-42, 0), (108, 0), "側箱長 150", (0, -22))
    dim(ax, (-107.2, 0), (164.2, 0), "全長 271", (0, -46))
    ax.annotate("斜肩：讓頭低頭又側傾\n到底也碰不到", xy=(-24, 230), xytext=(-182, 262), fontsize=10, arrowprops=dict(arrowstyle="->"))
    ax.annotate("後面不蓋：電池、充電孔、\n觸點、舵機開關照舊", xy=(150, 215), xytext=(108, 318), fontsize=10, arrowprops=dict(arrowstyle="->"))
    ax = axs[1, 0]
    show(ax, it, TOP, (-190, 190, -190, 160))
    ax.set_title("俯視（上面是前方）", fontsize=13)
    dim(ax, (-104, -108), (104, -108), "罩子寬 208", (0, -66))
    dim(ax, (165, -108), (165, 42), "側箱長 150", (0, 0))
    ax = axs[1, 1]
    show(ax, it, iso(38, 20), (-235, 235, -110, 480), 2.6)
    ax.set_title("立體圖", fontsize=13)
    fig.suptitle(f"箱型外殼 外形方案（mm）　{STAMP}", fontsize=16, y=0.985)
    fig.text(0.5, 0.012, "米白＝左右側箱、綠＝前裙板與面罩框、格柵後面的深灰＝鎖架（顏色只是建議）。頭、麥克風、鏡頭、眼睛是現有零件；元件外形是示意。線材、電池盒沒有畫。", ha="center", fontsize=10.5)
    fig.tight_layout(rect=(0, 0.025, 1, 0.975))
    fig.savefig(path, dpi=100)
    plt.close(fig)


def options(path: Path) -> None:
    v = iso(38, 20)
    b = (-215, 215, -110, 480)
    fig, axs = plt.subplots(1, 4, figsize=(18, 6.6))
    for ax, it, t in (
        (axs[0], scene(cover=False, visor=False), "現在"),
        (axs[1], scene(visor=False), "A：只加身體罩子"),
        (axs[2], scene(), "B：再加面罩框（使用者選的）"),
        (axs[3], scene(trim=True), "C：再加固定側飾（可不裝）"),
    ):
        show(ax, it, v, b, 2.4)
        ax.set_title(t, fontsize=14)
    fig.suptitle(f"三種做法比較　{STAMP}", fontsize=15)
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    fig.savefig(path, dpi=95)
    plt.close(fig)


def poses(path: Path) -> None:
    fig, axs = plt.subplots(1, 4, figsize=(18, 6.4))
    r = C.head_clearance()
    for ax, (k, t) in zip(axs, (("look_up", "抬頭看"), ("dock_look", "座前看標籤"), ("nav_look", "移動時低頭看路"), ("rest", "休息（頭放下來）"))):
        show(ax, scene(pose=C.POSES[k]), LEFT, (-200, 180, -10, 480), 2.4)
        g = r[k]["min_mm"]
        ax.set_title(f"{t}\n頭離罩子最近 {'40 以上' if g >= 40 else g} mm", fontsize=13)
    fig.suptitle(f"各姿勢的淨空（左右轉 ±45° 都算進去；左邊是前方）　{STAMP}", fontsize=15)
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    fig.savefig(path, dpi=95)
    plt.close(fig)


def rear(path: Path) -> None:
    fig, axs = plt.subplots(1, 2, figsize=(12, 7))
    show(axs[0], scene(), REAR, (-180, 180, -20, 470), 2.6)
    axs[0].set_title("後視", fontsize=13)
    show(axs[1], scene(), iso(215, 22), (-235, 235, -110, 480), 2.4)
    axs[1].set_title("後方立體圖（背後整片敞開；電池盒沒有畫，畫的是上游背殼）", fontsize=13)
    fig.suptitle(f"箱型外殼 後方　{STAMP}", fontsize=15)
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    fig.savefig(path, dpi=95)
    plt.close(fig)


def exploded(path: Path) -> None:
    """拆開來看怎麼裝：鎖架先上，側箱從側面推進去，最後鎖前裙板與面罩框。"""
    base = scene(cover=False, visor=False)
    off = {"side_pod_left": (0, 130, 0), "side_pod_right": (0, -130, 0), "rail_left": (0, 45, 0), "rail_right": (0, -45, 0), "front_skirt": (110, 0, 0)}
    for k, m in S.body_parts().items():
        base.append((tris(m.translate(list(off[k]))), TEAL if k == "front_skirt" else ORANGE if k.startswith("rail") else CREAM))
    for s, m in zip((1, -1), S.optional_parts().values()):
        base.append((tris(m.translate([0, 185 * s, 0])), TEAL))
    h = C.head_pose()
    h.set({})
    t = tris(S.visor())
    base.append((h.to_cart(t.reshape(-1, 3)).reshape(-1, 3, 3) + [90, 0, 0], TEAL))
    fig, axs = plt.subplots(1, 2, figsize=(15, 8.2))
    show(axs[0], base, iso(32, 24), (-300, 300, -150, 480), 2.0)
    axs[0].set_title("裝的順序：①橘色鎖架　②米白側箱　③綠色前裙板、面罩框（最外側兩片側飾是選配）", fontsize=13)
    from .parts import rail_left, side_pod_left

    inner = [(tris(side_pod_left()), CREAM), (tris(rail_left().translate([0, -55, 0])), ORANGE)]
    show(axs[1], inner, iso(-52, 22), (-150, 130, 20, 330), 3.0)
    axs[1].set_title("左側箱內側：開口邊緣加厚、三條直肋、四顆側面螺絲、兩個前螺母座、兩個側飾孔", fontsize=13)
    fig.suptitle(f"箱型外殼 組裝　{STAMP}", fontsize=15)
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    fig.savefig(path, dpi=95)
    plt.close(fig)


def main() -> None:
    IMG.mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(5) as ex:  # 每張圖一個行程，約 1 分鐘
        jobs = [ex.submit(f, IMG / f"{f.__name__}.png") for f in (three_views, options, poses, rear, exploded)]
        for j in jobs:
            j.result()


if __name__ == "__main__":
    main()
