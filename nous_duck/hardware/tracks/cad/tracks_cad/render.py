"""README 用的預覽圖（matplotlib）。開發工具：CI 不跑。

    python -m tracks_cad.render     # 輸出到 ../images/

灰色＝鴨子（上游模型、站姿；坐車版抬高 LIFT，拆腿版拿掉腿、不抬高）；其他顏色＝車的零件；舵機外殼是示意方塊。
`legless_frame.png` 是正投影的俯視＋側視，只畫底盤、拆腿版支撐座、舵機座，看支撐座怎麼接在 H 形底板上。
`legless_frame_before.png` 是 2026-12-12 加寬 H 梁之前用同一個函式畫的，留著對照，這個程式不會重畫它。
注意：全部重畫約 4 分鐘、尖峰記憶體約 5.4～5.6 GB（2026-12-12、12-13 在 Mac 上量的），只要某一張可以單獨呼叫它的函式
（例如 `draw_frame`、`draw_saddle_bottom`、`draw_front_deck`、`draw_servo_cap`，幾秒）。
"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from mpl_toolkits.mplot3d.art3d import Poly3DCollection  # noqa: E402

from . import params as P  # noqa: E402
from .duck import load_duck  # noqa: E402
from .parts import assembly_solids, servo_boxes  # noqa: E402

IMG_DIR = Path(__file__).resolve().parents[2] / "images"
COLORS = {
    "track_belt": "#3b3b3b",
    "drive_sprocket": "#e07b28",
    "idler_sprocket": "#e0a628",
    "idler_spacer": "#e0a628",
    "servo_pod_left": "#2f7fc1",
    "servo_pod_right": "#2f7fc1",
    "servo_cap": "#5fa3dc",
    "chassis": "#3d9a5b",
    "saddle": "#9b59b6",
    "saddle_legless": "#9b59b6",
    "hip_bracket": "#c0392b",
}


def _tris(m):
    mesh = m.to_mesh()
    return np.asarray(mesh.vert_properties)[:, :3][np.asarray(mesh.tri_verts)]


def _shade(t, base):
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-12
    light = np.array([0.5, 0.4, 0.75])
    k = 0.35 + 0.65 * np.abs(n @ (light / np.linalg.norm(light)))
    return np.clip(np.array(matplotlib.colors.to_rgb(base))[None, :] * k[:, None], 0, 1)


def _scene(with_duck: bool, kit: str = "sit", only: tuple[str, ...] | None = None):
    items = []
    for key, solids in assembly_solids(kit=kit).items():
        if only is not None and key not in only:
            continue
        for s in solids:
            items.append((_tris(s), COLORS[key], 1.0))
    for s in servo_boxes() if only is None else []:
        items.append((_tris(s), "#20262e", 1.0))
    if with_duck:
        legless = kit == "legless"
        duck = load_duck(legless=legless)
        for _, _, tm in duck.meshes(P.LEGLESS_LIFT if legless else P.LIFT):
            t = np.asarray(tm.vertices)[np.asarray(tm.faces)]
            items.append((t, "#b9b9b9", 0.35))
    return items


def draw(path: Path, with_duck: bool, views, lims, kit: str = "sit", only: tuple[str, ...] | None = None) -> None:
    items = _scene(with_duck, kit, only)
    fig = plt.figure(figsize=(7 * len(views), 7))
    for i, (el, az) in enumerate(views):
        ax = fig.add_subplot(1, len(views), i + 1, projection="3d")
        for t, c, a in items:
            ax.add_collection3d(Poly3DCollection(t, facecolors=_shade(t, c), edgecolors="none", alpha=a))
        lo, hi = np.array(lims[0]), np.array(lims[1])
        c, r = (lo + hi) / 2, (hi - lo).max() / 2
        ax.set_xlim(c[0] - r, c[0] + r)
        ax.set_ylim(c[1] - r, c[1] + r)
        ax.set_zlim(c[2] - r, c[2] + r)
        ax.set_box_aspect((1, 1, 1))
        ax.view_init(elev=el, azim=az)
        ax.set_axis_off()
    fig.tight_layout()
    fig.savefig(path, dpi=80)
    plt.close(fig)


#: 只畫底盤＋拆腿版支撐座＋舵機座（看 H 形底板和支撐座怎麼接）。正投影（俯視、側視），視角固定，改設計前後的圖可以直接比。
FRAME_PARTS = ("chassis", "saddle_legless", "servo_pod_left", "servo_pod_right")


def _fill(ax, cs, color, alpha, edge=None, ls="-"):
    from matplotlib.patches import PathPatch
    from matplotlib.path import Path as MPath

    verts, codes = [], []
    for poly in cs.to_polygons():
        poly = np.asarray(poly)
        verts += [*poly, poly[0]]
        codes += [MPath.MOVETO] + [MPath.LINETO] * (len(poly) - 1) + [MPath.CLOSEPOLY]
    if verts:
        ax.add_patch(PathPatch(MPath(verts, codes), facecolor=color, alpha=alpha, edgecolor=edge or color, lw=1.2, ls=ls))


def draw_frame(path: Path) -> None:
    plt.rcParams["font.family"] = ["Heiti TC", "Noto Sans CJK TC", "sans-serif"]
    solids = assembly_solids(kit="legless")
    fig, axes = plt.subplots(1, 2, figsize=(14, 6.5), gridspec_kw={"width_ratios": [1.15, 1]})
    # 俯視：底盤（綠）在下、支撐座（紫，半透明＋虛線外框）疊在上面
    ax = axes[0]
    for key in ("servo_pod_left", "servo_pod_right", "chassis"):
        for m in solids[key]:
            _fill(ax, m.project(), COLORS[key], 0.9)
    for m in solids["saddle_legless"]:
        _fill(ax, m.project(), COLORS["saddle_legless"], 0.35, edge="#5b2c6f", ls="--")
    ax.set_title("俯視（綠＝底盤、紫＝支撐座、藍＝舵機座）")
    ax.set_xlim(-175, 105)
    ax.set_ylim(-130, 130)
    # 側視（從左邊看，x 朝右、z 朝上）
    ax = axes[1]
    for key in ("servo_pod_left", "chassis", "saddle_legless"):
        for m in solids[key][:1]:
            _fill(ax, m.rotate([-90, 0, 0]).project(), COLORS[key], 0.9 if key != "saddle_legless" else 0.6)
    ax.set_title("側視（從左邊看）")
    ax.set_xlim(-175, 105)
    ax.set_ylim(-5, 160)
    for a in axes:
        a.set_aspect("equal")
        a.grid(True, lw=0.3)
        a.set_xlabel("x (mm，朝前)")
    axes[0].set_ylabel("y (mm)")
    axes[1].set_ylabel("z (mm，離地)")
    fig.tight_layout()
    fig.savefig(path, dpi=80)
    plt.close(fig)


#: 切面圖：在固定的 x 切開，看舵機座、後梁、蓋子怎麼疊（y–z 平面，從後面往前看）。
DETAIL_CUTS = (
    ("後梁夾口（x −137.5，螺絲所在）", -137.5, (-130, 130), (0, 50)),
    ("後梁中間（x −127，肋和出線缺口）", -127.0, (-130, 130), (0, 50)),
    ("前梁與導輪板根部（x 45）", 45.0, (-130, 130), (10, 50)),
    ("導輪板前端（x 88）", 88.0, (-130, 130), (10, 50)),
)
DETAIL_PARTS = ("chassis", "servo_pod_left", "servo_pod_right", "servo_cap", "saddle_legless")


def draw_frame_detail(path: Path) -> None:
    plt.rcParams["font.family"] = ["Heiti TC", "Noto Sans CJK TC", "sans-serif"]
    solids = assembly_solids(kit="legless")
    fig, axes = plt.subplots(len(DETAIL_CUTS), 1, figsize=(12, 4.2 * len(DETAIL_CUTS)))
    for ax, (title, x, ylim, zlim) in zip(axes, DETAIL_CUTS):
        for key in DETAIL_PARTS:
            for m in solids.get(key, []):
                # 繞 y 轉 90°：車的 x 變成 −z，在 z = −x 的平面切；切出來的 (u, v) = (z, y)
                from manifold3d import CrossSection

                cs = m.rotate([0, 90, 0]).slice(-x)
                # (z, y) 換成 (y, z)；換軸會讓環的方向顛倒，所以點的順序也倒過來
                polys = [np.asarray(p)[::-1, ::-1] for p in cs.to_polygons()]
                if polys:
                    _fill(ax, CrossSection(polys), COLORS[key], 0.85)
        ax.set_title(f"切面：{title}（從後面往前看，左邊是車的 +y）")
        ax.set_xlim(ylim[1], ylim[0])
        ax.set_ylim(*zlim)
        ax.set_aspect("equal")
        ax.grid(True, lw=0.3)
        ax.set_xlabel("y (mm)")
        ax.set_ylabel("z (mm，離地)")
    fig.tight_layout()
    fig.savefig(path, dpi=80)
    plt.close(fig)


def _slice_x(m, x):
    """在 x 切，回傳 (y, z) 平面的 CrossSection（見 draw_frame_detail 的換軸說明）。"""
    from manifold3d import CrossSection

    polys = [np.asarray(p)[::-1, ::-1] for p in m.rotate([0, 90, 0]).slice(-x).to_polygons()]
    return CrossSection(polys) if polys else None


def draw_hip_mount(path: Path) -> None:
    """骨盆架的腳怎麼鎖在支撐座上（左邊）：俯視（只畫腳以下）＋在骨盆架 x 中心的切面。

    螺絲位置用黑圈標出。#214～#217 的程式有從底下往上鎖的第三顆（`hip_under_screw`），有的話用藍圈和由下往上的箭頭畫出來；
    2026-12-13 起拿掉了，沒有就跳過，所以新舊程式都能畫。
    """
    from manifold3d import Manifold

    from . import parts as PT

    plt.rcParams["font.family"] = ["Heiti TC", "Noto Sans CJK TC", "sans-serif"]
    solids = assembly_solids(kit="legless")
    keys = ("saddle_legless", "hip_bracket")
    xc = PT.hip_xc()
    under = getattr(PT, "hip_under_screw", None)
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(14, 6.5), gridspec_kw={"width_ratios": [1.4, 1]})
    mz0 = getattr(P, "HIP_MOUNT_Z1", getattr(P, "WING_Z1", 42.0))
    clip = Manifold.cube([600, 600, mz0 + 22.0 - 1]).translate([-300, -300, 1])  # 只看支撐座頂面（以前是翼板）與腳
    for key in keys:
        for m in solids.get(key, []):
            _fill(a1, (m ^ clip).project(), COLORS[key], 0.75 if key == "hip_bracket" else 0.45)
            cs = _slice_x(m, xc)
            if cs is not None:
                _fill(a2, cs, COLORS[key], 0.85)
    # 骨盆架鎖的面以上的支撐座用深色加框疊上去，才看得出來
    mz = getattr(P, "HIP_MOUNT_Z1", getattr(P, "WING_Z1", 42.0))
    above = Manifold.cube([600, 600, 22.0]).translate([-300, -300, mz + 0.5])
    for m in solids.get("saddle_legless", []):
        _fill(a1, (m ^ above).project(), COLORS["saddle_legless"], 0.9, edge="#4a235a")
    for hx, hy in PT.hip_foot_holes():
        a1.add_patch(plt.Circle((hx, hy), 3.0, fill=False, ec="#111111", lw=2.5))
    n = len(PT.hip_foot_holes())
    if under is not None:
        ux, uy = under()
        a1.add_patch(plt.Circle((ux, uy), 3.0, fill=False, ec="#1f4e9c", lw=2.5))
        a2.annotate("", xy=(uy, mz + 4), xytext=(uy, mz - 40), arrowprops=dict(arrowstyle="-|>", color="#1f4e9c", lw=2.5))
        n += 1
    wx0, wx1 = PT.wing_x()
    a1.set_xlim(wx0 - 8, wx1 + 8)
    a1.set_ylim(30, 100)
    legend = "黑圈＝由上往下、藍圈／藍箭頭＝從底下往上" if under is not None else "黑圈＝由上往下"
    a1.set_title(f"俯視（左邊，z {mz0 + 22:.0f} 以下）：每邊 {n} 顆螺絲（{legend}）")
    a1.set_xlabel("x (mm，往前)")
    a1.set_ylabel("y (mm，往外)")
    a2.set_xlim(30, 100)
    a2.set_ylim(mz0 - 50, mz0 + 40)
    a2.set_title(f"切面：x = {xc:.1f}（骨盆架中心，從後面往前看）")
    a2.set_xlabel("y (mm，往外)")
    a2.set_ylabel("z (mm，離地)")
    for ax in (a1, a2):
        ax.set_aspect("equal")
        ax.grid(True, lw=0.3)
    fig.suptitle("紅＝骨盆架、紫＝拆腿版支撐座")
    fig.tight_layout()
    fig.savefig(path, dpi=80)
    plt.close(fig)


TALL_SADDLE_TITLE = "支撐座整塊從底部加寬到 |y| 76、裡面空心（50° 斜屋頂空腔＋肋），骨盆架縮短鎖在頂面"


def draw_hip_compare(path: Path, title: str) -> None:
    """骨盆架和支撐座的對照圖（左邊）：左＝在骨盆架 x 中心切開、從後面往前看（含鴨子的切線），右＝俯視。

    只用各版本都有的函式，舊程式也能畫（拿來畫「改之前」）。
    """
    import trimesh

    from . import parts as PT

    plt.rcParams["font.family"] = ["Heiti TC", "Noto Sans CJK TC", "sans-serif"]
    solids = assembly_solids(kit="legless")
    xc = PT.hip_xc()
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(14, 7.5), gridspec_kw={"width_ratios": [1, 1.25]})
    for key in ("chassis", "servo_pod_left", "servo_cap", "track_belt", "drive_sprocket", "idler_sprocket", "saddle_legless", "hip_bracket"):
        for m in solids.get(key, []):
            cs = _slice_x(m, xc)
            if cs is not None:
                _fill(a1, cs, COLORS[key], 0.85)
    duck = load_duck(legless=True)
    for _, _, tm in duck.meshes(P.LEGLESS_LIFT):
        sec = trimesh.intersections.mesh_plane(tm, [1, 0, 0], [xc, 0, 0])
        for seg in sec:
            a1.plot(seg[:, 1], seg[:, 2], color="#7f7f7f", lw=0.6)
    for key in ("saddle_legless", "hip_bracket"):
        for m in solids.get(key, []):
            _fill(a2, m.project(), COLORS[key], 0.75 if key == "hip_bracket" else 0.45, edge="#333333")
    for hx, hy in PT.hip_foot_holes():
        for s in (1, -1):
            a2.add_patch(plt.Circle((hx, s * hy), 3.0, fill=False, ec="#111111", lw=2.0))
    under = getattr(PT, "hip_under_screw", None)
    if under is not None:
        ux, uy = under()
        for s in (1, -1):
            a2.add_patch(plt.Circle((ux, s * uy), 3.0, fill=False, ec="#1f4e9c", lw=2.0))
    a1.set_xlim(-5, 165)
    a1.set_ylim(0, 215)
    a1.set_title(f"切面 x = {xc:.1f}（骨盆架中心，從後面往前看；灰線＝鴨子）")
    a1.set_xlabel("y (mm，往外)")
    a1.set_ylabel("z (mm，離地)")
    a2.set_xlim(-120, 45)
    a2.set_ylim(-100, 100)
    a2.set_title("俯視（紫＝支撐座、紅＝骨盆架；黑圈＝由上往下" + ("、藍圈＝從底下往上）" if under is not None else "）"))
    a2.set_xlabel("x (mm，往前)")
    a2.set_ylabel("y (mm)")
    for ax in (a1, a2):
        ax.set_aspect("equal")
        ax.grid(True, lw=0.3)
    fig.suptitle(title)
    fig.tight_layout()
    fig.savefig(path, dpi=80)
    plt.close(fig)


def draw_top_outline(path: Path, title: str = "") -> None:
    """拆腿版整車俯視（同一個視角，給縮窄前後對照）：履帶、鏈輪、舵機座、底盤、支撐座、骨盆架，
    加上充電座扶手內側（虛線）和外寬、履帶中心距的標註。只用 assembly_solids 和 params，舊程式也能畫。"""
    plt.rcParams["font.family"] = ["Heiti TC", "Noto Sans CJK TC", "sans-serif"]
    solids = assembly_solids(kit="legless")
    order = ("chassis", "saddle_legless", "hip_bracket", "servo_pod_left", "servo_pod_right", "servo_cap",
             "track_belt", "drive_sprocket", "idler_sprocket")
    fig, ax = plt.subplots(figsize=(8.5, 8.5))
    for key in order:
        for m in solids.get(key, []):
            _fill(ax, m.project(), COLORS[key], 0.55 if key in ("saddle_legless", "chassis") else 0.85)
    w, yc = P.WHEEL_Y1, P.TRACK_YC
    for s in (1, -1):
        ax.axhline(s * P.DOCK_ARM_INNER_Y, color="#555555", ls="--", lw=1.2)
    ax.text(-195, P.DOCK_ARM_INNER_Y + 4, f"充電座扶手內側 ±{P.DOCK_ARM_INNER_Y:g}", fontsize=9, color="#555555")
    ax.annotate("", xy=(105, w), xytext=(105, -w), arrowprops=dict(arrowstyle="<->", color="#111111", lw=1.5))
    ax.text(109, 0, f"外寬 {2 * w:.1f}", rotation=90, va="center", fontsize=11)
    ax.annotate("", xy=(-170, yc), xytext=(-170, -yc), arrowprops=dict(arrowstyle="<->", color="#1f4e9c", lw=1.2))
    ax.text(-186, 0, f"履帶中心距 {2 * yc:.1f}", rotation=90, va="center", fontsize=10, color="#1f4e9c")
    ax.text(-195, -P.DOCK_ARM_INNER_Y - 12, f"每邊離扶手 {P.DOCK_ARM_INNER_Y - w:.1f} mm", fontsize=9, color="#555555")
    ax.set_xlim(-200, 125)
    ax.set_ylim(-185, 185)
    ax.set_aspect("equal")
    ax.grid(alpha=0.3)
    ax.set_xlabel("x (mm，朝前)")
    ax.set_ylabel("y (mm)")
    ax.set_title(title or "拆腿版俯視（黑＝履帶、橘＝鏈輪、藍＝舵機座、綠＝底盤、紫＝支撐座、紅＝骨盆架）", fontsize=10)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def draw_saddle_bottom(path: Path) -> None:
    """拆腿版支撐座的底面（2026-12-13 起只剩鎖 H 底板的 6 個熱熔螺母孔）。

    左：在底面上方 1 mm 切開（底板那一層），看得到底面所有的開孔；右：z 60 切開，看裡面的空腔和肋。
    兩張都是從上往下看（y 朝上）；從底下看時左右相反。黑圈是 H 底板的 6 個鎖點（`saddle_screws`）。
    只用 assembly 以外的零件函式，輕，可以單獨呼叫。
    """
    from . import parts as PT

    plt.rcParams["font.family"] = ["Heiti TC", "Noto Sans CJK TC", "sans-serif"]
    sd = PT.build_saddle(legless=True)
    z0 = P.CHASSIS_Z1
    fig, axes = plt.subplots(1, 2, figsize=(14, 6.2))
    for ax, z, label in ((axes[0], z0 + 1.0, f"底板那一層（z {z0 + 1:.0f}）：底面的開孔"), (axes[1], 60.0, "z 60：裡面的空腔與肋（封閉）")):
        cs = sd.slice(z)
        _fill(ax, cs, COLORS["saddle_legless"], 0.8, edge="#4a235a")
        holes = sum(1 for poly in cs.to_polygons() if _signed_area(poly) < 0)
        for sx, sy in PT.saddle_screws():
            ax.add_patch(plt.Circle((sx, sy), P.INSERT_D / 2 + 2.0, fill=False, ec="#111111", lw=1.8))
        ax.set_title(f"{label}（開孔／空腔 {holes} 個）", fontsize=11)
        ax.set_xlim(P.SADDLE_X0 - 10, P.SADDLE_X1 + 10)
        ax.set_ylim(-P.PLATFORM_Y1 - 10, P.PLATFORM_Y1 + 10)
        ax.set_aspect("equal")
        ax.grid(True, lw=0.3)
        ax.set_xlabel("x (mm，往前)")
        ax.set_ylabel("y (mm)")
    fig.suptitle("拆腿版支撐座：底面只剩鎖 H 底板的 6 個熱熔螺母孔（黑圈），沒有其他開孔")
    fig.tight_layout()
    fig.savefig(path, dpi=90)
    plt.close(fig)


def _slice_y(m, y):
    """在 y 切，回傳 (x, z) 平面的 CrossSection（繞 x 轉 −90°：z 變成 y'、y 變成 −z'）。"""
    from manifold3d import CrossSection

    polys = [np.asarray(p) for p in m.rotate([-90, 0, 0]).slice(-y).to_polygons()]
    return CrossSection(polys) if polys else None


def draw_front_deck(path: Path) -> None:
    """車頭平台（2026-12-13 使用者要求）：只畫車頭那一段（x 10 以前），不載入鴨子，輕，可以單獨呼叫（約幾秒）。

    左、中：立體圖，從前上方、前下方看（底盤綠、導輪與間隔管橘黃；履帶沒畫；M4 螺栓是示意，淺灰）。
    右：在 y 87（導輪板內側、螺栓頭那一層）切開的側面，標出平台、前牆、前梁、螺栓頭跟著長槽移動的範圍和扳手怎麼伸進去。
    """
    from . import parts as PT
    from .geom import box, cyl

    plt.rcParams["font.family"] = ["Heiti TC", "Noto Sans CJK TC", "sans-serif"]
    crop = box(16, 110, -150, 150, -1, 70)
    chassis = PT.build_chassis() ^ crop
    idler = PT._axis_to_y(PT.build_idler(), P.X_IDLER, P.WHEEL_Y0, P.WHEEL_Z)
    spacer = PT._axis_to_y(PT.build_spacer(), P.X_IDLER, P.IDLER_PLATE_Y1, P.WHEEL_Z)
    head_y0 = P.IDLER_PLATE_Y0 - 4.0  # M4 內六角頭高 4、頭徑 7（示意）
    bolt = cyl("y", (P.X_IDLER, 0, P.WHEEL_Z), 3.5, head_y0, P.IDLER_PLATE_Y0, 24) + cyl(
        "y", (P.X_IDLER, 0, P.WHEEL_Z), 2.0, P.IDLER_PLATE_Y0, P.IDLER_PLATE_Y0 + 45.0, 16
    )
    items = [(_tris(chassis), COLORS["chassis"], 1.0)]
    for m, c in ((idler, COLORS["idler_sprocket"]), (spacer, COLORS["idler_spacer"]), (bolt, "#d0d0d0")):
        for mm in (m, PT.mirror_y(m)):
            items.append((_tris(mm), c, 1.0))

    fig = plt.figure(figsize=(19, 6.6))
    views = ((35, 50, "從前上方看：平台橫跨左右兩片導輪板（履帶沒畫）"), (-35, 50, "從前下方看：平台底下是空的、底部開口，螺栓頭（淺灰，示意）在這裡"))
    for i, (el, az, title) in enumerate(views):
        ax = fig.add_subplot(1, 3, i + 1, projection="3d")
        for t, c, a in items:
            ax.add_collection3d(Poly3DCollection(t, facecolors=_shade(t, c), edgecolors="none", alpha=a))
        ax.set_xlim(15, 110)
        ax.set_ylim(-140, 140)
        ax.set_zlim(5, 55)
        ax.set_box_aspect((95, 280, 50), zoom=1.05)
        ax.view_init(elev=el, azim=az)
        ax.set_axis_off()
        ax.set_title(title, fontsize=11)

    ax = fig.add_subplot(1, 3, 3)
    yc = P.IDLER_PLATE_Y0 - 2.0
    cs = _slice_y(PT.build_chassis(), yc)
    _fill(ax, cs, COLORS["chassis"], 0.85, edge="#1e5631")
    r = 3.5
    xa, xb = P.X_IDLER - P.IDLER_ADJUST - r, P.X_IDLER + P.IDLER_ADJUST + r
    ax.add_patch(plt.Rectangle((xa, P.WHEEL_Z - r), xb - xa, 2 * r, fill=False, ec="#555555", ls="--", lw=1.2))
    ax.add_patch(plt.Circle((P.X_IDLER, P.WHEEL_Z), r, fc="#d0d0d0", ec="#333333"))
    ax.plot([P.X_IDLER, P.X_IDLER], [P.WHEEL_Z, -8], color="#7f8c8d", lw=3, ls=":")
    ax.axhline(0, color="#8b6f47", lw=2)
    bx0, bx1 = PT.front_deck_bridge()
    z0, z1 = P.FRONT_DECK_Z0, P.FRONT_DECK_Z1
    ax.annotate(f"平台頂 z {z1:g}（和導輪板頂齊）", (62, z1), (50, 52), arrowprops=dict(arrowstyle="->"), fontsize=9)
    ax.annotate("", (bx0, z0 - 1.5), (bx1, z0 - 1.5), arrowprops=dict(arrowstyle="<->", color="#1e5631"))
    ax.text((bx0 + bx1) / 2, z0 - 3.2, f"平台底 z {z0:g}，橋 {bx1 - bx0:g} mm", ha="center", va="top", fontsize=8, color="#1e5631")
    ax.annotate(f"前牆 x {P.IDLER_FRONT_GUSSET_X[0]:g}～{P.IDLER_FRONT_GUSSET_X[1]:g}", (88, 26), (92, 46), arrowprops=dict(arrowstyle="->"), fontsize=9)
    ax.annotate("前梁（x 49～64 填實到平台頂）", (30, 30), (12, 44), arrowprops=dict(arrowstyle="->"), fontsize=9)
    ax.text(P.X_IDLER, 14.5, f"虛線框：螺栓頭跟著長槽\n移動的範圍（x {xa:g}～{xb:g}）", ha="center", va="top", fontsize=8, color="#444444")
    ax.text(P.X_IDLER + 1.5, -6, "六角扳手長邊從底部開口伸出（示意）", fontsize=8, color="#555555")
    ax.text(14, 1.5, "地面", fontsize=8, color="#8b6f47")
    ax.set_xlim(10, 110)
    ax.set_ylim(-12, 60)
    ax.set_aspect("equal")
    ax.grid(True, lw=0.3)
    ax.set_xlabel("x (mm，朝前)")
    ax.set_ylabel("z (mm，離地)")
    ax.set_title(f"在 y {yc:g} 切開（導輪板內側、螺栓頭那一層），從左邊看", fontsize=11)
    fig.suptitle("車頭平台：在導輪長槽上方用一片水平板把左右兩片導輪板接起來（底盤綠；只畫車頭那一段）", fontsize=12)
    fig.tight_layout()
    fig.savefig(path, dpi=85)
    plt.close(fig)


def _slice_x(m, x):
    """在 x 切，回傳 (y, z) 平面的 CrossSection。"""
    from manifold3d import CrossSection

    polys = []
    for p in m.rotate([0, -90, 0]).slice(x).to_polygons():
        p = np.asarray(p)
        polys.append(np.c_[p[:, 1], -p[:, 0]])  # 轉回 (y, z)
    return CrossSection(polys) if polys else None


def draw_servo_cap(path: Path) -> None:
    """舵機蓋外側加螺絲、蓋板壓條（2026-12-15 試做，12-16 採用）：只畫左邊舵機座一帶，不載入鴨子，輕，可以單獨呼叫（約幾秒）。

    左：立體圖，從外側上方看（舵機座深藍、蓋子淺藍半透明、舵機外殼黑色示意、驅動鏈輪橘色；螺絲是示意，紅＝外側新加、灰＝原本）。
    中：俯視，蓋子外形、6 顆螺絲的位置、壓條、履帶中心（地面反力的作用線）。
    右：在出軸那個 x 切開，從後面看：壓條壓在舵機頂面、外側柱子、鏈輪。
    """
    from . import parts as PT
    from .geom import box, cyl

    plt.rcParams["font.family"] = ["Heiti TC", "Noto Sans CJK TC", "sans-serif"]
    pod = PT.build_pod_left()
    cap = PT.build_cap_left()
    sprocket = PT._axis_to_y(PT.build_drive_sprocket(), P.X_DRIVE, P.HORN_FACE_Y, P.WHEEL_Z)
    servo = servo_boxes()[0]
    x0, x1, y0, y1, z0, z1 = PT.pod_box()
    zt = z1 + P.CAP_T
    inner = PT.cap_inner_bosses()
    outer = PT.cap_outer_bosses()
    clamp = PT.ledge_inserts()

    def screw(x, y, z_head):
        return cyl("z", (x, y, 0), P.M3_HEAD_D / 2, z_head, z_head + 3.0, 24)

    screws_old = [screw(x, y, zt) for x, y in inner] + [screw(x, y, P.CHASSIS_Z1 + P.CLAMP_UNDER_HEAD) for x, y in clamp]
    screws_new = [screw(x, y, zt) for x, y in outer]

    fig = plt.figure(figsize=(20, 6.8))
    ax = fig.add_subplot(1, 3, 1, projection="3d")
    items = [(pod, COLORS["servo_pod_left"], 1.0), (servo, "#20262e", 1.0), (cap, COLORS["servo_cap"], 0.55), (sprocket, COLORS["drive_sprocket"], 0.9)]
    items += [(m, "#9a9a9a", 1.0) for m in screws_old] + [(m, "#d62728", 1.0) for m in screws_new]
    for m, c, a in items:
        t = _tris(m)
        ax.add_collection3d(Poly3DCollection(t, facecolors=_shade(t, c), edgecolors="none", alpha=a))
    ax.set_xlim(-170, -85)
    ax.set_ylim(35, 140)
    ax.set_zlim(0, 55)
    ax.set_box_aspect((85, 105, 55), zoom=1.1)
    ax.view_init(elev=62, azim=35)
    ax.set_axis_off()
    ax.set_title("從外側上方看（左邊）：紅＝外側新加的 2 顆，灰＝原本的 4 顆（示意）", fontsize=11)

    ax = fig.add_subplot(1, 3, 2)
    _fill(ax, cap.slice(zt - 0.5), COLORS["servo_cap"], 0.55, edge="#1f4e79")
    sx0, sx1, sy0, sy1, sz0, sz1 = PT.servo_box()
    ax.add_patch(plt.Rectangle((sx0, sy0), sx1 - sx0, sy1 - sy0, fill=False, ec="#20262e", lw=1.2, ls="--"))
    for r in PT.cap_ribs():
        ax.add_patch(plt.Rectangle((r[0], r[2]), r[1] - r[0], r[3] - r[2], fc="#1f4e79", alpha=0.6, ec="none"))
    _fill(ax, _slice_y_band(sprocket), COLORS["drive_sprocket"], 0.35)
    for x, y in inner + clamp:
        ax.add_patch(plt.Circle((x, y), P.M3_HEAD_D / 2, fc="#9a9a9a", ec="#333333"))
    for x, y in outer:
        ax.add_patch(plt.Circle((x, y), P.M3_HEAD_D / 2, fc="#d62728", ec="#333333"))
    ax.axhline(P.TRACK_YC, color="#e07b28", ls=":", lw=1.5)
    ax.text(-168, P.TRACK_YC + 1.5, f"履帶中心 y {P.TRACK_YC:.1f}：地面反力從這裡把舵機往上推", fontsize=8, color="#a0521b")
    ax.annotate(f"外側新加 M3 × {P.CAP_SCREW_L:g}（y {P.CAP_OUTER_BOSS_Y:g}）", outer[1], (-112, 108), arrowprops=dict(arrowstyle="->"), fontsize=9, color="#d62728")
    ax.annotate(f"原本：蓋子 2 顆（y {inner[0][1]:.2f}）", inner[1], (-112, 30), arrowprops=dict(arrowstyle="->"), fontsize=9)
    ax.annotate(f"原本：後梁夾緊 2 顆 M3 × {P.CLAMP_SCREW_L:g}", clamp[0], (-168, 30), arrowprops=dict(arrowstyle="->"), fontsize=9)
    ax.text(PT.pod_xc(), (P.CAP_RIB_Y[0] + P.CAP_RIB_Y[1]) / 2, "壓條", ha="center", fontsize=9, color="#1f4e79")
    ax.text(PT.pod_xc(), sy0 + 1.5, "舵機（虛線）", ha="center", fontsize=8, color="#20262e")
    ax.set_xlim(-172, -82)
    ax.set_ylim(25, 125)
    ax.set_aspect("equal")
    ax.grid(True, lw=0.3)
    ax.set_xlabel("x (mm，朝前)")
    ax.set_ylabel("y (mm，往外)")
    ax.set_title("俯視（左邊的蓋子）：6 顆螺絲和壓條的位置", fontsize=11)

    ax = fig.add_subplot(1, 3, 3)
    xr = PT.cap_ribs()[0]
    xs = (xr[0] + xr[1]) / 2
    for m, c, a, e in ((pod, COLORS["servo_pod_left"], 0.85, "#1f4e79"), (cap, COLORS["servo_cap"], 0.85, "#1f4e79"), (servo, "#20262e", 0.35, "#20262e"), (sprocket, COLORS["drive_sprocket"], 0.6, "#a0521b")):
        cs = _slice_x(m, xs)
        if cs is not None:
            _fill(ax, cs, c, a, edge=e)
    # 外側柱子不在這個切面上：用虛線標出它的 y 範圍
    yb = P.CAP_OUTER_BOSS_Y
    ax.add_patch(plt.Rectangle((yb - P.CAP_BOSS_R, z0), 2 * P.CAP_BOSS_R, z1 - z0, fill=False, ec="#d62728", ls="--", lw=1.2))
    ax.annotate(f"外側柱子（在端牆外，x {outer[0][0]:.1f}／{outer[1][0]:.1f}；虛線）\n外緣離鏈輪凸台 {P.HORN_FACE_Y - yb - P.CAP_BOSS_R:.1f} mm",
                (yb, z0 + 4), (60, 2), arrowprops=dict(arrowstyle="->", color="#d62728"), fontsize=8, color="#d62728")
    ax.annotate(f"壓條：比舵機頂面多壓 {P.CAP_RIB_PRELOAD:g} mm（高 {P.SERVO_CLEAR + P.CAP_RIB_PRELOAD:g} mm）", (78, sz1), (48, 50), arrowprops=dict(arrowstyle="->"), fontsize=8)
    ax.annotate("", (P.TRACK_YC, P.WHEEL_Z - 14), (P.TRACK_YC, P.WHEEL_Z - 26), arrowprops=dict(arrowstyle="->", color="#a0521b", lw=2))
    ax.text(P.TRACK_YC + 2, P.WHEEL_Z - 24, "地面反力", fontsize=8, color="#a0521b")
    ax.set_xlim(40, 140)
    ax.set_ylim(-2, 56)
    ax.set_aspect("equal")
    ax.grid(True, lw=0.3)
    ax.set_xlabel("y (mm，往外)")
    ax.set_ylabel("z (mm，離地)")
    ax.set_title(f"在 x {xs:.1f}（出軸上方那條壓條）切開，從後面看", fontsize=11)
    fig.suptitle("舵機蓋外側加 2 顆螺絲＋蓋板壓條（使用者 2026-12-16 採用）：受力那一側也被螺絲拉住，舵機上下被壓住", fontsize=12)
    fig.tight_layout()
    fig.savefig(path, dpi=85)
    plt.close(fig)


def _slice_y_band(m):
    """m 投影到 x-y 平面的大概輪廓（在輪心高度切）。"""
    return m.slice(P.WHEEL_Z)


def _signed_area(poly) -> float:
    p = np.asarray(poly)
    x, y = p[:, 0], p[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def main() -> None:
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    draw(IMG_DIR / "cart_with_duck.png", True, ((15, -60), (5, -90)), ((-170, -160, 0), (110, 160, 420)))
    draw(IMG_DIR / "cart_only.png", False, ((35, -55), (60, 130)), ((-170, -160, 0), (110, 160, 140)))
    draw(IMG_DIR / "legless_with_duck.png", True, ((15, -60), (5, -90)), ((-170, -160, 0), (110, 160, 420)), kit="legless")
    draw(IMG_DIR / "legless_cart.png", False, ((30, -50), (10, -90)), ((-170, -160, 0), (110, 160, 200)), kit="legless")
    draw_frame(IMG_DIR / "legless_frame.png")
    draw_frame_detail(IMG_DIR / "legless_detail.png")
    draw_hip_mount(IMG_DIR / "legless_hip_mount.png")
    draw_hip_compare(IMG_DIR / "legless_tall_saddle.png", TALL_SADDLE_TITLE)
    draw_top_outline(IMG_DIR / "legless_top.png")
    draw_saddle_bottom(IMG_DIR / "legless_saddle_bottom.png")
    draw_front_deck(IMG_DIR / "legless_front_deck.png")
    draw_servo_cap(IMG_DIR / "legless_servo_cap.png")
    print("\n".join(str(p) for p in sorted(IMG_DIR.glob("*.png"))))


if __name__ == "__main__":
    main()
