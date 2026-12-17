"""README 用的預覽圖（matplotlib）。開發工具：CI 不跑。

    python -m tracks_cad.render     # 輸出到 ../images/

灰色＝鴨子（上游模型、站姿；坐車版抬高 LIFT，拆腿版拿掉腿、不抬高）；其他顏色＝車的零件；舵機外殼是示意方塊。
`legless_frame.png` 是正投影的俯視＋側視，只畫底盤、拆腿版支撐座、舵機座，看支撐座怎麼接在 H 形底板上。
`legless_frame_before.png` 是 2026-12-12 加寬 H 梁之前用同一個函式畫的，留著對照，這個程式不會重畫它。
注意：全部重畫約 4 分鐘、尖峰記憶體約 5.4～5.6 GB（2026-12-12、12-13 在 Mac 上量的），只要某一張可以單獨呼叫它的函式
（例如 `draw_frame`、`draw_saddle_bottom`、`draw_front_deck`、`draw_servo_face_groove`、`draw_idler_section`，幾秒到十幾秒）。
`legless_servo_cap_before.png` 是 #227（舵機蓋外側加螺絲）用當時的 `draw_servo_cap` 畫的；`legless_servo_lid_lips_before.png`、
`legless_servo_lip_section_before.png` 是 2026-12-16 中間試做的擋唇兩版（端牆擋唇，`c23a3a0`，沿革）用當時的 `draw_servo_lid`、
`draw_servo_lip_section` 畫的。2026-12-16 採用出軸那面開溝、蓋子斜插（`draw_servo_face_groove`），舊圖是沿革、留著對照，
這個程式不會重畫它們。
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
    "idler_mid_spacer": "#e0a628",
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


def _slice_y(m, y):
    """在 y 切，回傳 (x, z) 平面的 CrossSection。"""
    from manifold3d import CrossSection

    polys = []
    for p in m.rotate([90, 0, 0]).slice(y).to_polygons():
        p = np.asarray(p)
        polys.append(np.c_[p[:, 0], -p[:, 1]][::-1])  # 轉回 (x, z)；翻了一個軸，頂點順序要倒過來才不會變成洞
    return CrossSection(polys) if polys else None


def servo_lever_loads() -> dict[str, float]:
    """舵機當槓桿的靜態受力（手算估計，和 tests/test_servo_lid.py 同一套）：
    地面反力 f 在履帶中心往上推；蓋子在壓條外緣往下壓（R_cap）；舵機座底板在舵機內側下緣往上頂（R_floor）。"""
    import json

    from . import parts as PT
    from .build import OUT_DIR

    st = json.loads((OUT_DIR / "parts.json").read_text(encoding="utf-8"))["legless"]["stability_estimate"]
    f = st["total_kg"] * 9.81 * (P.X_IDLER - st["com_mm"][0]) / P.CENTER_DIST / 2
    sy0 = PT.servo_box()[2]
    y_top = P.CAP_RIB_Y[1]
    r_floor = f * (P.TRACK_YC - y_top) / (y_top - sy0)
    return {"f": f, "r_cap": f + r_floor, "r_floor": r_floor, "y_top": y_top, "y_floor": sy0}


def draw_servo_face_groove(path: Path) -> None:
    """出軸那面擋板加厚加高開溝、蓋子斜插（2026-12-16 採用，現行版）：只畫左邊舵機座一帶，不載入鴨子，可以單獨呼叫（十幾秒）。

    左：在驅動鏈輪中心的 x 切開、從後面看：擋板、45° 斜面、溝、蓋子的舌片；驅動鏈輪、履帶和它們外面 3 mm 的範圍（虛線）。
    右：在後梁夾緊螺絲那個 x 切開（舵機座中心是出線缺口，切不到夾塊），斜插三步：① 斜著放下 ② 斜著往外推、舌片插進溝 ③ 以舌片為支點放平、鎖螺絲。
    """
    from manifold3d import JoinType

    from . import parts as PT

    plt.rcParams["font.family"] = ["Heiti TC", "Noto Sans CJK TC", "sans-serif"]
    placed = assembly_solids(kit="legless")
    pod, cap = placed["servo_pod_left"][0], placed["servo_cap"][0]
    servo = servo_boxes()[0]
    yi, yo = PT.face_y()
    yb = yi + P.FACE_GROOVE_D
    zr, ztop = PT.face_roof_z(), PT.face_top_z()
    z1 = PT.pod_box()[5]
    t = PT.cap_tongue_box()
    k = (PT.roof_contact_y() - sum(P.CAP_RIB_Y) / 2) / (PT.roof_contact_y() - PT.ledge_inserts()[0][1])
    r_cap = servo_lever_loads()["r_cap"]
    red = dict(arrowstyle="-|>", color="#d62728", lw=2.0)
    note = dict(arrowstyle="->", lw=0.9)
    fig = plt.figure(figsize=(16, 10.5))
    gs = fig.add_gridspec(3, 2, width_ratios=[1, 1.55])

    # 左：x = X_DRIVE 剖面
    ax = fig.add_subplot(gs[:, 0])
    xs = P.X_DRIVE
    others = []
    for key, color in (("drive_sprocket", COLORS["drive_sprocket"]), ("track_belt", COLORS["track_belt"])):
        for m in placed[key]:
            cs = _slice_x(m, xs)
            if cs is not None and not cs.is_empty():
                _fill(ax, cs, color, 0.8, edge="#3b3b3b")
                others.append(cs)
    for cs in others:
        _fill(ax, cs.offset(3.0, JoinType.Round, circular_segments=48), "none", 1.0, edge="#d62728", ls=":")
    _fill(ax, others[0].offset(P.FACE_ROT_CLEAR, JoinType.Round, circular_segments=48), "none", 1.0, edge="#e67e22", ls="--")
    for m, c, a, e in ((pod, COLORS["servo_pod_left"], 0.85, "#1f4e79"), (cap, COLORS["servo_cap"], 0.85, "#1f4e79"), (servo, "#20262e", 0.25, "#20262e")):
        cs = _slice_x(m, xs)
        if cs is not None:
            _fill(ax, cs, c, a, edge=e)
    ax.add_patch(plt.Rectangle((P.SERVO_TOP_Y, P.WHEEL_Z - P.HORN_D / 2), P.HORN_PROUD, P.HORN_D, fill=False, ec="#20262e", ls="--", lw=1.0))
    ax.text(P.SERVO_TOP_Y - 0.3, P.WHEEL_Z - 1.0, "舵盤\n（示意）", fontsize=8, ha="right")
    belt_top = P.WHEEL_Z + P.R_P + P.BELT_T / 2
    ax.axhline(belt_top, color="#3b3b3b", ls=":", lw=1.0)
    ax.text(84.3, belt_top + 0.3, f"履帶頂 z {belt_top:.1f}", fontsize=8, color="#3b3b3b")
    ax.annotate(f"擋板原厚 {P.POD_FACE_T:g}（y {yi:g}～{yo:g}），\n整面往外加厚到 y {P.FACE_THICK_Y:g}（共 {P.FACE_THICK_Y - yi:.2f}）\n離輪體側面、凸台各 {P.FACE_ROT_CLEAR:g}\n（凸台周圍讓位 R {P.FACE_BOSS_RELIEF_R:g}）",
                (97.4, 42.0), (84.3, 38.5), arrowprops=note, fontsize=9)
    ax.annotate(f"z {PT.face_flare_z0():g} 起 45° 再往外\n加厚到 y {P.FACE_BACK_Y:g}（列印不用支撐）", (99.2, 50.8), (100.3, 55.5), arrowprops=note, fontsize=9)
    ax.annotate(f"溝：深 {P.FACE_GROOVE_D:g}、高 {P.FACE_GROOVE_H:g}（z {P.FACE_GROOVE_Z0:g}～{zr:g}）\n溝頂靠裡 {P.FACE_ROOF_FLAT:g} 平、溝口 45° 導角",
                (yi + 1.2, P.FACE_GROOVE_Z0 + 0.4), (84.3, 51.0), arrowprops=note, fontsize=9)
    ax.annotate(f"背牆 {P.FACE_BACK_Y - yb:g} mm（跨層受拉＋彎，\n這版最弱：靜態約 0.6 MPa）", (yb + 1.2, P.FACE_GROOVE_Z0 + 1.8), (100.3, 44.0), arrowprops=note, fontsize=9)
    ax.annotate(f"擋唇 {P.FACE_LIP_T:g}；擋板頂 z {ztop:g}", (yi + 1.0, ztop - 1.0), (84.3, 60.0), arrowprops=note, fontsize=9)
    ax.annotate("", (PT.roof_contact_y(), zr - P.CAP_TONGUE_TOP_CLEAR), (PT.roof_contact_y(), zr - 5.0), arrowprops=red)
    ax.text(84.3, 46.0, f"舌片往上頂溝頂 ≈ {(1 - k) * r_cap:.1f} N（靜態估計）", fontsize=9, color="#d62728")
    ax.text(84.3, 29.0, "紅虛線：鏈輪、履帶外 3 mm\n橘虛線：鏈輪外 1.5 mm\n量到：加厚那層離凸台、輪體 1.5、\n離履帶 4.0；斜面離輪體 3.17、\n離履帶 3.75", fontsize=8.5, color="#d62728")
    ax.set_xlim(84, 107)
    ax.set_ylim(20, 62)
    ax.set_aspect("equal")
    ax.grid(True, lw=0.3)
    ax.set_xlabel("y (mm，往外)")
    ax.set_ylabel("z (mm，離地)")
    ax.set_title(f"在驅動鏈輪中心 x {xs:g} 切開，從後面看（左邊）", fontsize=11)

    # 右：斜插三步，x = 後梁夾緊螺絲（往後那顆）
    xc = PT.ledge_inserts()[0][0]
    chassis = placed["chassis"][0]
    th0 = P.CAP_TILT_DEG
    steps = [
        (f"① 蓋子斜 {th0:g}°（內側抬高）、往內偏 3 mm，從上面放下", (th0, -3.0, 12.0), (th0, -3.0, 0.0)),
        ("② 斜著往外推 3 mm，舌片插進擋板的溝", (th0, -3.0, 0.0), (th0, 0.0, 0.0)),
        ("③ 以舌片為支點把內側放平，夾塊落到後梁上，鎖 2 顆 M3 × 20", (th0, 0.0, 0.0), (0.0, 0.0, 0.0)),
    ]
    for row, (title, ghost, pose) in enumerate(steps):
        ax = fig.add_subplot(gs[row, 1])
        for m, c, a, e in ((pod, COLORS["servo_pod_left"], 0.85, "#1f4e79"), (chassis, COLORS["chassis"], 0.6, "#1e6b3a"), (servo, "#20262e", 0.25, "#20262e")):
            cs = _slice_x(m, xc)
            if cs is not None:
                _fill(ax, cs, c, a, edge=e)
        g = _slice_x(PT.cap_tilted(cap, ghost[0], ghost[1]).translate([0, 0, ghost[2]]), xc)
        if g is not None:
            _fill(ax, g, "none", 1.0, edge="#5f6b7a", ls="--")
        c = _slice_x(PT.cap_tilted(cap, pose[0], pose[1]).translate([0, 0, pose[2]]), xc)
        if c is not None:
            _fill(ax, c, COLORS["servo_cap"], 0.85, edge="#1f4e79")
        if row == 0:
            ax.annotate("", (70, 45), (70, 56), arrowprops=dict(arrowstyle="-|>", color="#1f4e79", lw=2.0))
            ax.text(71, 52, "放下", fontsize=9, color="#1f4e79")
            ax.text(36, 58.5, "舌片尖端在擋板內面以內，一路放下不碰任何零件（測試從 40 mm 高查到底）", fontsize=9)
        elif row == 1:
            ax.annotate("", (88, 53.5), (78, 53.5), arrowprops=dict(arrowstyle="-|>", color="#1f4e79", lw=2.0))
            ax.text(78, 55.0, "往外推 3", fontsize=9, color="#1f4e79")
            ax.text(36, 58.5, "斜到 12° 推進去也不撞（量到 14° 也可以）", fontsize=9)
        else:
            py, pz = PT.cap_tilt_pivot()
            ax.plot([py], [pz], "o", color="#d62728", ms=6)
            ax.annotate("支點", (py, pz), (84.0, 34.0), arrowprops=dict(arrowstyle="->", color="#d62728"), fontsize=9, color="#d62728")
            ys = PT.ledge_inserts()[0][1]
            ax.plot([ys, ys], [P.CHASSIS_Z0 - 6, z1 + P.CAP_T + 1], color="#7f7f7f", lw=3, alpha=0.8)
            ax.text(ys + 1.0, P.CHASSIS_Z0 - 5.0, "M3 × 20（示意）", fontsize=8, color="#555555")
            ax.annotate("", (44, 33.0), (44, 40.0), arrowprops=dict(arrowstyle="-|>", color="#1f4e79", lw=2.0))
            ax.text(36, 57.0, f"壓條放到剩約 1.1° 才碰到舵機。\n鎖好後舵機往上頂約 {r_cap:.1f} N：溝頂擋 {(1 - k) * r_cap:.1f} N、螺絲合計 {k * r_cap:.1f} N（約 {k:.0%}）",
                    fontsize=9)
        ax.set_xlim(34, 103)
        ax.set_ylim(12, 61)
        ax.set_aspect("equal")
        ax.grid(True, lw=0.3)
        ax.set_ylabel("z (mm)")
        ax.set_title(title, fontsize=11, loc="left")
        if row == 2:
            ax.set_xlabel(f"y (mm，往外)；在後梁夾緊螺絲的 x {xc:.1f} 切開，從後面看。虛線＝上一步的位置；綠＝底盤後梁")
    fig.suptitle("出軸那面擋板加厚、加高開溝，蓋子斜插再鎖螺絲（2026-12-16 採用，現行版；沒有實物試配）：間隙是測試量的，受力數字是手算估計，不是應力分析", fontsize=12)
    fig.tight_layout()
    fig.savefig(path, dpi=80)
    plt.close(fig)


def _idler_variant(bore_cuts):
    from .geom import subtract_all

    from . import parts as PT

    return subtract_all(PT._wheel_body(0.0), bore_cuts)


def _old_idlers():
    """對照用的兩個舊版導輪（只為了畫圖）：
    v2 989b9d4 以前（設計錯誤）：Ø9.5（z 0～19）→ Ø13.1 軸承座（19～29）→ Ø10.5 螺帽沉孔（29～35）；
    d93547e（第一版修正）：Ø13.1（0～19.5）→ 肩 Ø9.5（19.5～22）→ Ø13.1（22～35）。"""
    from .geom import cyl

    v2 = _idler_variant([cyl("z", (0, 0, 0), 4.75, -1, 19.01, 96), cyl("z", (0, 0, 0), 6.55, 19, 29, 96), cyl("z", (0, 0, 0), 5.25, 28.99, 36, 96)])
    d1 = _idler_variant([cyl("z", (0, 0, 0), 6.55, -1, 19.5, 96), cyl("z", (0, 0, 0), 4.75, 19.49, 22.01, 96), cyl("z", (0, 0, 0), 6.55, 22, 36, 96)])
    return v2, d1


def draw_idler_section(path: Path) -> None:
    """導輪剖面（2026-12-17）：在導輪軸心 x 切開、從後面看左邊導輪（y 往外、z 往上）。三格：
    v2 989b9d4 以前（軸承放不進去）、d93547e（第一版修正）、現在（第二版：內側軸承移到靠車身那面、管子加粗）。
    現在那格標出每顆軸承從哪一面壓進去、兩顆各分多少力。只畫導輪一帶，不載入鴨子，幾秒。"""
    from matplotlib.patches import FancyArrowPatch, Rectangle

    from . import idler_loads as LD
    from . import parts as PT

    plt.rcParams["font.family"] = ["Heiti TC", "Noto Sans CJK TC", "sans-serif"]
    placed = assembly_solids(kit="legless")
    xs, zc, y0 = P.X_IDLER, P.WHEEL_Z, P.WHEEL_Y0
    (i0, i1), (o0, o1) = PT.idler_bearings_z()
    n0, n1 = PT.idler_nut_z()
    bolt_tail = P.IDLER_PLATE_Y0 + P.IDLER_BOLT_L
    belt_y = y0 + LD.BELT_CENTER_Z
    v2, d1 = _old_idlers()
    fig, axes = plt.subplots(1, 3, figsize=(21, 8.4))

    def rect(ax, ya, yb, r0, r1, color, alpha=1.0, edge="k"):
        for sgn in (1, -1):
            lo, hi = sorted((zc + sgn * r0, zc + sgn * r1))
            ax.add_patch(Rectangle((ya, lo), yb - ya, hi - lo, facecolor=color, alpha=alpha, edgecolor=edge, lw=0.8))

    def bearing(ax, ya, label):
        yb = ya + P.BEARING_W
        rect(ax, ya, yb, 5.7, P.BEARING_D / 2, "#9aa5b1")  # 外圈
        rect(ax, ya, yb, 2.0, 3.0, "#9aa5b1")  # 內圈
        rect(ax, ya + 0.3, yb - 0.3, 3.0, 5.7, "#d5dbe1", edge="#9aa5b1")  # 鋼珠、防塵蓋
        ax.text((ya + yb) / 2, zc + P.BEARING_D / 2 + 0.6, label, ha="center", va="bottom", fontsize=9)

    def nut(ax, ya):
        rect(ax, ya, ya + P.NUT_H, 2.0, 4.04, "#6d6d6d")

    def tube(ax, ya, yb, color="#e0a628"):
        rect(ax, ya, yb, 2.2, 3.0, color, edge="#7a5a10")

    def share(ax, c1, c2):
        f1, f2 = LD.bearing_shares(c1 - y0, c2 - y0)
        for c, f in ((c1, f1), (c2, f2)):
            ax.add_patch(FancyArrowPatch((c, zc - 14 + (4 if f < 0 else 0)), (c, zc - 14 + (0 if f < 0 else 4)), arrowstyle="-|>", color="#d62728", lw=1.8, mutation_scale=14))
            ax.text(c, zc - 15.2, f"{f:+.2f}F", ha="center", va="top", fontsize=9, color="#d62728")
        ax.axvline(belt_y, color="#d62728", lw=0.8, ls=":")
        ax.text(belt_y, zc - 24, "履帶中心", ha="center", fontsize=8, color="#d62728")

    def frame(ax, idler, title):
        for key, color in (("chassis", COLORS["chassis"]), ("track_belt", COLORS["track_belt"])):
            for m in placed[key]:
                cs = _slice_x(m, xs)
                if cs is not None:
                    _fill(ax, cs, color, 0.35 if key == "chassis" else 0.6)
        _fill(ax, _slice_x(idler, xs), COLORS["idler_sprocket"], 0.85, edge="#7a5a10")
        rect(ax, P.IDLER_PLATE_Y0 - P.IDLER_BOLT_HEAD_H, P.IDLER_PLATE_Y0, 0, 3.5, "#555555")
        rect(ax, P.IDLER_PLATE_Y0, bolt_tail, 0, 2.0, "#888888", alpha=0.9)
        ax.set_xlim(P.IDLER_PLATE_Y0 - 6, y0 + PT.wheel_width() + 8)
        ax.set_ylim(zc - 26, zc + 25)
        ax.set_aspect("equal")
        ax.grid(alpha=0.3)
        ax.set_xlabel("y（mm，往外）")
        ax.set_ylabel("z（mm，離地）")
        ax.text(P.IDLER_PLATE_Y0 + 1, zc - 25.5, "導輪板", fontsize=9, color="#2b6e40")
        ax.set_title(title, fontsize=10.5)

    # 左：989b9d4 以前的舊版
    ax = axes[0]
    frame(ax, PT._axis_to_y(v2, xs, y0, zc), "v2 989b9d4 以前（設計錯誤）：兩顆夾在 Ø9.5 和 Ø10.5 中間，放不進去")
    for k in range(2):
        bearing(ax, y0 + 19 + 5 * k, f"624ZZ #{k + 1}")
    tube(ax, P.IDLER_PLATE_Y1, y0 + 19)
    nut(ax, y0 + 29)
    for yy, txt in ((y0 + 9, "開口 Ø9.5"), (y0 + 32, "開口 Ø10.5")):
        ax.annotate(txt + " ＜ 13：放不進去", (yy, zc + 5.2), (yy - 8, zc + 16), fontsize=9.5, color="#d62728", arrowprops=dict(arrowstyle="->", color="#d62728"))
    share(ax, y0 + 21.5, y0 + 26.5)
    ax.text(P.IDLER_PLATE_Y0 - 5, zc + 22.5, "間隔管 Ø6 × 21.7；露出螺帽 0.3 mm；兩顆互相較勁", fontsize=9)

    # 中：d93547e
    ax = axes[1]
    frame(ax, PT._axis_to_y(d1, xs, y0, zc), "d93547e（第一版修正，沿革）：分開、肩 Ø9.5 厚 2.5")
    bearing(ax, y0 + 14.5, "內側")
    bearing(ax, y0 + 22.1, "外側")
    tube(ax, P.IDLER_PLATE_Y1, y0 + 14.5)
    tube(ax, y0 + 19.5, y0 + 22.1, "#f4c542")
    nut(ax, y0 + 27.1)
    share(ax, y0 + 17.0, y0 + 24.6)
    ax.text(P.IDLER_PLATE_Y0 - 5, zc + 22.5, "間隔管 Ø6 × 17.2（細長）＋中間管 Ø6 × 2.6；兩顆都偏外側", fontsize=9)

    # 右：現在
    ax = axes[2]
    frame(ax, placed["idler_sprocket"][0], "現行版（第二版，2026-12-17 採用）：內側軸承移到靠車身那面，管子短而粗")
    for key in ("idler_spacer", "idler_mid_spacer"):
        _fill(ax, _slice_x(placed[key][0], xs), "#f4c542" if key == "idler_mid_spacer" else "#e0a628", 1.0, edge="#7a5a10")
    bearing(ax, y0 + i0, "內側 624ZZ")
    ob = y0 + i1 + PT.mid_spacer_length()
    bearing(ax, ob, "外側 624ZZ")
    nut(ax, y0 + n0)
    share(ax, y0 + (i0 + i1) / 2, ob + P.BEARING_W / 2)
    arrow = dict(arrowstyle="-|>", color="#1f5fbf", lw=2.2, mutation_scale=18)
    ax.add_patch(FancyArrowPatch((P.IDLER_PLATE_Y0 - 5, zc + 9), (y0 + i0 + 2.5, zc + 9), **arrow))
    ax.text(P.IDLER_PLATE_Y0 - 5, zc + 10, "① 內側那顆：從靠車身那面\n壓進 Ø13.1、壓到肩", fontsize=9, color="#1f5fbf", va="bottom")
    ax.add_patch(FancyArrowPatch((y0 + PT.wheel_width() + 7, zc + 9), (ob + 2.5, zc + 9), **arrow))
    ax.text(y0 + PT.wheel_width() + 7, zc + 10, "③ 外側那顆：從外側面壓進去，\n壓到碰到中間管就停", fontsize=9, color="#1f5fbf", va="bottom", ha="right")
    ax.annotate("② 中間管從外側面放進去\n（Ø9.5，肩的孔 Ø10.5）", (y0 + 14.5, zc + 4.75), (y0 + 3, zc + 18), fontsize=9, arrowprops=dict(arrowstyle="->"))
    ax.annotate(f"間隔管：Ø{P.SPACER_BODY_D:g} 貼導輪板、\nØ{P.RING_BOSS_D:g} 凸台頂內圈，長 {PT.spacer_length():.1f}", (P.IDLER_PLATE_Y1 + 1.5, zc - 5.5), (P.IDLER_PLATE_Y0 - 5, zc - 10), fontsize=8.5, arrowprops=dict(arrowstyle="->"))
    ax.text(P.IDLER_PLATE_Y0 - 5, zc + 22.5, f"夾緊：導輪板 → 間隔管 → 內圈 → 中間管 {PT.mid_spacer_length():.1f} → 內圈 → 螺帽；露出螺帽 {PT.idler_bolt_protrusion():.1f} mm", fontsize=9)
    fig.suptitle("導輪的 624ZZ 怎麼放、兩顆各分多少力（在導輪軸心 x 切開、從後面看左邊；紅色是履帶拉力 F 分到兩顆軸承的比例，手算；軸承、螺栓、螺帽是示意，沒有實物試配）", fontsize=11.5)
    fig.tight_layout()
    fig.savefig(path, dpi=80)
    plt.close(fig)


def draw_slot_fillers(path: Path) -> None:
    """導輪長槽填塊（2026-12-17 第二輪試做，底盤不改）：只切導輪板那一小段，輕，可以單獨呼叫（約幾秒）。

    左：在 y 93（導輪板中間）切開，從左邊看：長槽、M4（x 76）、前後兩塊填塊、履帶拉力怎麼走。
    右：一組 x 73～79 的填塊，列印方向（從上面看）。
    """
    from . import parts as PT
    from .geom import box

    plt.rcParams["font.family"] = ["Heiti TC", "Noto Sans CJK TC", "sans-serif"]
    yc = (P.IDLER_PLATE_Y0 + P.IDLER_PLATE_Y1) / 2
    fig, (ax, ax2) = plt.subplots(1, 2, figsize=(15, 5.6), gridspec_kw={"width_ratios": [1.6, 1]})
    plate = PT.build_chassis() ^ box(55, 95, P.IDLER_PLATE_Y0 - 1, P.IDLER_PLATE_Y1 + 1, 10, 45)
    _fill(ax, _slice_y(plate, yc), COLORS["chassis"], 0.85, edge="#1e5631")
    rear, front = PT.slot_filler_pair(P.X_IDLER)
    for m in (rear, front):
        _fill(ax, _slice_y(m, yc), "#c0392b", 0.9, edge="#7b241c")
    ax.add_patch(plt.Circle((P.X_IDLER, P.WHEEL_Z), 1.975, fc="#d0d0d0", ec="#333333"))
    ax.add_patch(plt.Circle((P.X_IDLER, P.WHEEL_Z), 3.5, fill=False, ec="#555555", ls="--"))
    x0 = P.X_IDLER - P.IDLER_ADJUST - P.M4_CLEAR / 2
    ax.annotate("", (x0 + 0.3, P.WHEEL_Z), (P.X_IDLER - 0.2, P.WHEEL_Z), arrowprops=dict(arrowstyle="->", color="#1a5276", lw=2.2))
    ax.text(57, P.WHEEL_Z + 10, "履帶往後拉導輪的力：M4 → 後面那塊 → 長槽後端\n（純受壓，不靠夾緊的摩擦）", fontsize=9, color="#1a5276", ha="left")
    ax.annotate("後面那塊（中線厚 = x − 72）", (71.0, P.WHEEL_Z - 1.5), (57, 13), arrowprops=dict(arrowstyle="->"), fontsize=9)
    ax.annotate("前面那塊（中線厚 = 80 − x）", (80.5, P.WHEEL_Z - 1.5), (79, 13), arrowprops=dict(arrowstyle="->"), fontsize=9)
    ax.text(P.X_IDLER, P.WHEEL_Z + 4.4, "虛線：M4 頭 Ø7（在導輪板內側面，示意）", ha="center", fontsize=8, color="#444444")
    ax.set_xlim(55, 95)
    ax.set_ylim(10, 45)
    ax.set_aspect("equal")
    ax.grid(True, lw=0.3)
    ax.set_xlabel("x (mm，朝前)")
    ax.set_ylabel("z (mm，離地)")
    ax.set_title(f"在 y {yc:g}（導輪板中間）切開，從左邊看；M4 在 x {P.X_IDLER:g}", fontsize=11)

    sset = PT.build_slot_filler_set()
    _fill(ax2, sset.slice(P.IDLER_PLATE_T / 2), "#c0392b", 0.9, edge="#7b241c")
    for i, xb in enumerate(P.FILLER_POSITIONS):
        ax2.text(-1.5, i * P.FILLER_PITCH + P.FILLER_R, f"x {xb:g}", ha="right", va="center", fontsize=9)
    ax2.text(4, -2.0, "後面那塊", ha="center", fontsize=9)
    ax2.text(17, -2.0, "前面那塊", ha="center", fontsize=9)
    ax2.set_xlim(-12, 26)
    ax2.set_ylim(len(P.FILLER_POSITIONS) * P.FILLER_PITCH, -5)
    ax2.set_aspect("equal")
    ax2.grid(True, lw=0.3)
    ax2.set_title(f"一組（x {P.FILLER_POSITIONS[0]:g}～{P.FILLER_POSITIONS[-1]:g}），站著印、高 {P.IDLER_PLATE_T:g}，從上面看", fontsize=11)
    fig.suptitle("導輪長槽填塊（2026-12-17 第二輪試做，底盤不改）：把 M4 前後的長槽填滿", fontsize=12)
    fig.tight_layout()
    fig.savefig(path, dpi=85)
    plt.close(fig)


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
    draw_servo_face_groove(IMG_DIR / "legless_servo_face_groove.png")
    draw_idler_section(IMG_DIR / "legless_idler_section.png")
    draw_slot_fillers(IMG_DIR / "legless_idler_slot_fillers.png")
    print("\n".join(str(p) for p in sorted(IMG_DIR.glob("*.png"))))


if __name__ == "__main__":
    main()
