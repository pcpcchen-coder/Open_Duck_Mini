"""README 用的圖（沿用箱型外殼的正投影繪圖）。開發工具：CI 不跑。

    python -m dome_shell_cad.render     # 輸出到 ../images/，字型用系統的中文字型

圖裡的元件（麥克風、鏡頭、眼睛、喇叭）是**示意**外形；線材、電池盒、天線沒有畫。
"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from . import check as C  # 先載入，路徑才會包含箱型外殼
from . import params as P
from . import shape as S
from .deps import BC

import matplotlib.pyplot as plt  # noqa: E402,I001
from box_shell_cad import render as BR  # noqa: E402

IMG = Path(__file__).resolve().parents[2] / "images"
tris, show, dim, iso = BR.tris, BR.show, BR.dim, BR.iso
#: 顏色只是建議：暖灰、磚橘、深灰
SHELL, ACCENT, DARK, HILITE = "#dcd8cf", "#c4663a", "#4a4d50", "#d9a21b"
STAMP = "設計 v0，未列印、未實機"


def scene(cover=True, crown=True, full=False, pose=None, yaw=0.0):
    out = BR.scene(cover=False, visor=False, pose=pose, yaw=yaw)
    h = BC.head_pose()
    if crown or full:
        t = tris(S.full_dome() if full else S.crown())
        out.append((h.to_cart(t.reshape(-1, 3)).reshape(-1, 3, 3), SHELL if full else ACCENT))
    if cover:
        for k, m in S.body_parts().items():
            out.append((tris(m), ACCENT if k == "belly" else DARK if k.startswith("rail") else SHELL))
    return out


def save(fig, path, title, rect=(0, 0, 1, 0.95)):
    fig.suptitle(f"{title}　{STAMP}", fontsize=15)
    fig.tight_layout(rect=rect)
    fig.savefig(path, dpi=95)
    plt.close(fig)


def three_views(path: Path) -> None:
    it = scene()
    fig, axs = plt.subplots(2, 2, figsize=(14, 14.2))
    ax = axs[0, 0]
    show(ax, it, BR.FRONT, (-190, 190, -60, 470))
    ax.set_title("前視", fontsize=13)
    sz = C.sizes()
    b, w = sz["body_cover_bounds_mm"], sz["whole_before_bounds_mm"]
    n = [f"{v:.0f}" for v in sz["whole_after_lwh_mm"]]
    dim(ax, (-P.RADIUS, 0), (P.RADIUS, 0), f"罩子寬 {2 * P.RADIUS:.0f}", (0, -22))
    dim(ax, (w[0][1], 0), (w[1][1], 0), f"履帶外寬 {n[1]}", (0, -46))
    dim(ax, (165, 0), (165, w[1][2]), f"全高 {n[2]}（中立姿勢）")
    dim(ax, (-150, b[0][2]), (-150, b[1][2]), f"罩子高 {b[1][2] - b[0][2]:.0f}", (-14, 0))
    ax = axs[0, 1]
    show(ax, it, BR.LEFT, (-190, 230, -60, 470))
    ax.set_title("左側視（左邊是前方）", fontsize=13)
    dim(ax, (-b[1][0], 0), (-b[0][0], 0), f"罩子長 {b[1][0] - b[0][0]:.0f}", (0, -22))
    dim(ax, (-w[1][0], 0), (-w[0][0], 0), f"全長 {n[0]}", (0, -46))
    ax.annotate("斜肩：讓頭低頭又側傾\n時碰不到", xy=(-15, 252), xytext=(-182, 262), fontsize=10, arrowprops=dict(arrowstyle="->"))
    ax.annotate("後面不蓋：電池、充電孔、\n觸點、舵機開關照舊", xy=(150, 215), xytext=(108, 318), fontsize=10, arrowprops=dict(arrowstyle="->"))
    ax = axs[1, 0]
    show(ax, it, BR.TOP, (-190, 190, -190, 160))
    ax.set_title("俯視（上面是前方）", fontsize=13)
    ax = axs[1, 1]
    show(ax, it, iso(38, 20), (-235, 235, -110, 480), 2.6)
    ax.set_title("立體圖", fontsize=13)
    fig.text(0.5, 0.012, "暖灰＝左右側殼、磚橘＝圓肚與頭頂圓頂圈、深灰＝和箱型外殼共用的鎖架（顏色只是建議）。元件外形是示意，線材、電池盒沒有畫。", ha="center", fontsize=10.5)
    save(fig, path, "圓頂外殼 三視圖（mm）", (0, 0.025, 1, 0.975))


def options(path: Path) -> None:
    fig, axs = plt.subplots(2, 4, figsize=(18, 12.6))
    n, m = C.neck_moment(), C.masses()
    for col, (kw, t) in enumerate((
        (dict(cover=False, crown=False), "現在\n"),
        (dict(crown=False), f"A：圓筒身體＋圓肩\n身體 +{m['body_total_g']:.0f} g，頭不動"),
        (dict(), f"B：A ＋ 頭頂圓頂圈（使用者選的）\n頭 +{m['head_crown_g']:.0f} g，脖子力矩 +{n['crown_increase_pct']}%"),
        (dict(crown=False, full=True), f"C：A ＋ 整顆圓頂（不建議）\n頭 +{m['head_full_dome_g']:.0f} g，力矩 +{n['full_dome_increase_pct']}%，蓋住麥克風"),
    )):
        it = scene(**kw)
        show(axs[0, col], it, iso(38, 20), (-215, 215, -110, 510), 2.4)
        axs[0, col].set_title(t, fontsize=14)
        show(axs[1, col], it, BR.FRONT, (-190, 190, -10, 510), 2.4)
    save(fig, path, "三個外形方案比較")


def poses(path: Path) -> None:
    fig, axs = plt.subplots(1, 4, figsize=(18, 6.4))
    r = C.head_clearance()
    for ax, (k, t) in zip(axs, (("look_up", "抬頭看"), ("dock_look", "座前看標籤"), ("nav_look", "移動時低頭看路"), ("rest", "休息（頭放下來）"))):
        show(ax, scene(pose=C.POSES[k]), BR.LEFT, (-200, 180, -10, 480), 2.4)
        g = r[k]["min_mm"]
        ax.set_title(f"{t}\n頭離罩子最近 {'40 以上' if g >= 40 else g} mm", fontsize=13)
    save(fig, path, "各姿勢的淨空（左右轉 ±45° 都算進去；左邊是前方）")


def rear(path: Path) -> None:
    fig, axs = plt.subplots(1, 2, figsize=(12, 7))
    it = scene()
    show(axs[0], it, BR.REAR, (-180, 180, -20, 470), 2.6)
    axs[0].set_title("後視", fontsize=13)
    show(axs[1], it, iso(215, 22), (-235, 235, -110, 480), 2.4)
    axs[1].set_title("後方立體圖（電池盒沒有畫，畫的是上游背殼）", fontsize=13)
    save(fig, path, "圓頂外殼 後方")


def exploded(path: Path) -> None:
    base = BR.scene(cover=False, visor=False)
    off = {"side_shell_left": (0, 130, 0), "side_shell_right": (0, -130, 0), "rail_left": (0, 45, 0), "rail_right": (0, -45, 0), "belly": (110, 0, 0)}
    ps = S.body_parts()
    for k, m in ps.items():
        base.append((tris(m.translate(list(off[k]))), ACCENT if k == "belly" else HILITE if k.startswith("rail") else SHELL))
    h = BC.head_pose()
    h.set({})
    t = tris(S.crown())
    base.append((h.to_cart(t.reshape(-1, 3)).reshape(-1, 3, 3) + [0, 0, 70], ACCENT))
    fig, axs = plt.subplots(1, 3, figsize=(20, 8.2), width_ratios=(1.4, 1, 1))
    show(axs[0], base, iso(32, 24), (-300, 300, -150, 560), 2.0)
    axs[0].set_title("①黃色鎖架（箱型外殼那一對）\n②暖灰側殼　③磚橘圓肚、圓頂圈", fontsize=13)
    show(axs[1], [(tris(ps["side_shell_left"]), SHELL), (tris(ps["rail_left"].translate([0, -55, 0])), HILITE)], iso(-60, 18), (-130, 130, 20, 330), 3.0)
    axs[1].set_title("左側殼內側與鎖架", fontsize=13)
    show(axs[2], [(tris(ps["belly"]), ACCENT)], iso(205, -25), (-120, 120, 10, 170), 3.0)
    axs[2].set_title("圓肚背面（從下往上看）", fontsize=13)
    save(fig, path, "圓頂外殼 組裝")


def main() -> None:
    IMG.mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(5) as ex:
        jobs = [ex.submit(f, IMG / f"{f.__name__}.png") for f in (three_views, options, poses, rear, exploded)]
        for j in jobs:
            j.result()


if __name__ == "__main__":
    main()
