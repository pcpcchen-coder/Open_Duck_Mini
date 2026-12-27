"""拆掉髖舵機 10、11、20、21 的方案比較：重量、質心、傾倒角、螺絲受力的手算，以及示意圖。

**設計草案，未列印、未實機。** 只唯讀上游 `robot.xml` 與它的網格、`stl/parts.json`、`stl/legless_assembly.json`。
新零件（假舵機、假髖塊、髖柱、轉接板）沒有 CAD，重量是用方塊體積估的，圖上是示意外形。

    python nous_duck/hardware/tracks/calc/hip_servo_removal.py            # 印出數字
    python nous_duck/hardware/tracks/calc/hip_servo_removal.py --draw     # 另外重畫 ../images/hip_removal_*.png

依賴用 `nous_duck/sim/requirements-dev.txt`（numpy、mujoco；`--draw` 的 matplotlib 是那份釘的 3.11.2，進版控的圖就是用它畫的）。
車座標：X 前、Y 左、Z 上，地板 z = 0。
"""

from __future__ import annotations

import argparse
import json
import math
import struct
from pathlib import Path

import mujoco
import numpy as np

HERE = Path(__file__).resolve()
TRACKS, REPO = HERE.parents[1], HERE.parents[4]
ROBOT = REPO / "mini_bdx/robots/open_duck_mini_v2/robot.xml"
G = 9.81

# 和 cad/tracks_cad/{params,build,duck}.py 相同的數字
X_IDLER, X_DRIVE, WHEEL_Y1, TRACK_YC = 76.0, -140.0, 134.7, 117.2  # 134.7 是鏈輪外緣（履帶外緣 BELT_Y1 是 132.2）
SERVO_G = 55.0
SHELL_T, INFILL, PLA = 1.2, 0.15, 1.24
HOME = {
    "left_hip_yaw": 0.002, "left_hip_roll": 0.053, "left_hip_pitch": -0.63, "left_knee": 1.368, "left_ankle": -0.784,
    "right_hip_yaw": -0.003, "right_hip_roll": -0.065, "right_hip_pitch": 0.635, "right_knee": 1.379, "right_ankle": -0.796,
}
FOOT_Z, FOOT_Y, FOOT_ARM = 128.7, 63.0, 18.0  # 骨盆架腳：鎖面高、螺絲 y、2 顆共線的等效力臂（cad/README.md）
BELLY_Z, BELLY_HALF = 131.7, 36.0  # 肚子平面、支撐到的半寬
BELLY_SCREWS = [(-29.0, 10.0), (-29.0, -10.0), (-9.0, 10.0), (-9.0, -10.0)]  # 從上游 STL 剖面量
HIP_Z = 166.76  # 髖 roll 軸高
JOINT_Z, JOINT_SCREWS = 211.6, [(5.3, 7.0), (5.3, -7.0)]  # trunk_bottom 與 trunk_top 相接的面與 2 顆 M3
JOINT_X, JOINT_HALF_Y = (-38.0, 16.4), 12.5
HOOK_X = -30.0  # trunk_bottom 頂面的斜鉤榫頭（x −32.3～−16.4、|y| ≤ 10，後緣往後斜出約 4 mm，卡在 trunk_top 裡）


# ------------------------------------------------------------------ 上游模型
class Model:
    def __init__(self):
        self.m = mujoco.MjModel.from_xml_path(str(ROBOT))
        self.d = mujoco.MjData(self.m)
        self._pose(HOME)
        floor = min(v[:, 2].min() for _, _, v, _ in self._geoms())
        t = self.m.body("trunk_assembly").id
        self.o = np.array([*self.d.xpos[t][:2] * 1000, floor])
        self._pose({k: 0.0 for k in HOME})
        self.parts = [(n, b, (v - self.o)[f]) for n, b, v, f in self._geoms()]

    def _pose(self, q):
        for k, x in q.items():
            self.d.qpos[self.m.jnt_qposadr[self.m.joint(k).id]] = x
        mujoco.mj_kinematics(self.m, self.d)
        mujoco.mj_comPos(self.m, self.d)

    def _geoms(self):
        m, d = self.m, self.d
        for g in range(m.ngeom):
            if m.geom_type[g] != mujoco.mjtGeom.mjGEOM_MESH:
                continue
            i = m.geom_dataid[g]
            a, n, f, k = m.mesh_vertadr[i], m.mesh_vertnum[i], m.mesh_faceadr[i], m.mesh_facenum[i]
            v = (m.mesh_vert[a : a + n] @ d.geom_xmat[g].reshape(3, 3).T + d.geom_xpos[g]) * 1000
            yield m.mesh(i).name, m.body(m.geom_bodyid[g]).name, v, m.mesh_face[f : f + k].copy()

    def body(self, name):
        b = self.m.body(name).id
        return float(self.m.body_mass[b]), self.d.xipos[b] * 1000 - self.o

    def mesh(self, name, body=None):
        return [t for n, b, t in self.parts if n == name and (body is None or b == body)]


# ------------------------------------------------------------------ 重量與質心
def grams(boxes, overlap_area=0.0) -> float:
    """幾個方塊拼起來的列印重量（和 build.est_grams 同一條式子：外殼 1.2 mm + 15 % 填充）。"""
    vol = sum(a * b * c for a, b, c in boxes)
    area = sum(2 * (a * b + b * c + a * c) for a, b, c in boxes) - overlap_area
    shell = min(vol, area * SHELL_T)
    return (shell + (vol - shell) * INFILL) / 1000 * PLA


def stability(items):
    m = sum(w for w, _ in items)
    c = sum(w * np.asarray(p, float) for w, p in items) / m
    deg = lambda d: math.degrees(math.atan2(d, c[2]))  # noqa: E731
    return {
        "total_kg": round(m, 2), "com_mm": [round(float(v), 1) for v in c],
        "tip_front": round(deg(X_IDLER - c[0]), 1), "tip_rear": round(deg(c[0] - X_DRIVE), 1),
        "tip_side": round(deg(TRACK_YC - abs(c[1])), 1),
        "a_front": G * (X_IDLER - c[0]) / c[2], "a_rear": G * (c[0] - X_DRIVE) / c[2], "a_side": G * (WHEEL_Y1 - abs(c[1])) / c[2],
        # ↑ 側向以鏈輪外緣為支點，得到約 7.0 m/s²，和 cad/README.md 骨盆架腳螺絲那張表同一個值，才能和「現在 53 N」比。
        #   改用履帶外緣是 6.86（受力小約 1.9 %），用履帶中線約 6.1；都比較小，所以這裡偏保守。
    }


def tension(moment, arms, hook=None):
    """剛體繞支點翻：最遠那顆螺絲的拉力。arms＝每顆到支點的距離；hook＝榫頭到支點的距離（當成和螺絲一樣硬）。"""
    return moment * max(arms) / (sum(a * a for a in arms) + (hook or 0) ** 2)


def compute(md: Model) -> dict:
    est = json.loads((TRACKS / "stl/parts.json").read_text())["legless"]["mass_estimate"]
    duck = (est["duck_real_kg"], np.array(est["duck_com_mm_on_cart"]))
    cart = (est["cart_g"] / 1000, np.array(est["cart_com_mm"]))
    roll_kg, roll_c = md.body("hip_roll_assembly")
    side = lambda p: [np.array([p[0], s * p[1], p[2]]) for s in (1, -1)]  # noqa: E731
    yaw_c = np.array([-31.5, 35.0, 232.0])  # 髖 yaw 舵機外殼網格的外框中心（量到 z 232.6）
    bracket_c = np.array([-18.4, 63.0, 155.0])  # stl/hip_bracket.stl 擺到車上後的形心，量到 (−18.4, 62.3, 153.5)，取整數

    rm_servo_only = [(-SERVO_G / 1000, p) for c in (yaw_c, roll_c) for p in side(c)]
    rm_hips = [(-SERVO_G / 1000, p) for p in side(yaw_c)] + [(-roll_kg, p) for p in side(roll_c)]
    # 上、下兩件列印件（roll_motor_top、roll_motor_bottom）按體積分 roll_kg 扣掉舵機後的重量；B 留用下面那件
    vt, vb = (abs(np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])).sum()) for t in (md.mesh("roll_motor_top")[0], md.mesh("roll_motor_bottom")[0]))
    bottom_kg = (roll_kg - SERVO_G / 1000) * vb / (vt + vb)
    # 位置是 roll_motor_bottom 網格的形心，量到 (−19.3, 35, 159.4)、外框中心 x −20.5
    keep_bottom = [(bottom_kg, p) for p in side((-20.5, 35.0, 158.0))]
    rm_bracket = [(-0.026, p) for p in side(bracket_c)]  # stl/parts.json：hip_bracket 每件估 26 g

    dummy = grams([(45.2, 24.7, 35.0)])
    upper, column = (45.2, 24.8, 36.0), (36.8, 24.8, 58.0)
    block = grams([upper, column], 2 * 36.8 * 24.8)
    arm = [(5.0, 48.0, 30.7), (5.0, 48.0, 30.7), (46.9, 12.0, 53.0), (73.0, 18.0, 8.0)]
    pillar = grams([upper, column, *arm], 2 * (36.8 * 24.8 + 2 * 5 * 30.7 + 46.9 * 12))
    plate = grams([(85.0, 72.0, 3.0), (85.0, 36.0, 8.0), (85.0, 36.0, 8.0)], 4 * 85 * 3)
    add = lambda g, p: [(g / 1000, q) for q in side(np.array(p, float))]  # noqa: E731

    # 新零件的質心位置是照示意外形目測取的（沒有 CAD）；差 10 mm，整車質心只差約 0.2～0.4 mm
    options = {
        "現在": ([], []),
        "0 只拔線": ([], []),
        "A 四顆假舵機": (rm_servo_only, add(dummy, yaw_c) + add(dummy, roll_c)),
        "B 一體假髖塊": (rm_hips + keep_bottom, add(block, (-24, 35, 205))),
        "C 一體髖柱": (rm_hips + rm_bracket, add(pillar, (-22, 45, 185))),
        "D 肚子轉接板": (rm_hips + rm_bracket, [(plate / 1000, np.array([-18.4, 0, 131.0]))]),
        "E 新支撐座": (rm_hips + rm_bracket, []),
    }
    out = {"printed_g": {"假舵機（每顆）": dummy, "假髖塊（每邊）": block, "髖柱（每邊）": pillar, "轉接板": plate}, "options": {}}
    for k, (rm, new) in options.items():
        s = stability([duck, cart, *rm, *new])
        s["delta_g"] = round(sum(w for w, _ in rm + new) * 1000)
        dk = [duck, *[x for x in rm if not any(x is b for b in rm_bracket)], *([] if k[0] in "DE" else new)]
        m = sum(w for w, _ in dk)
        z = float(sum(w * p[2] for w, p in dk) / m)
        s["duck_kg"], s["duck_z"] = round(m, 2), round(z, 1)
        if k[0] in "DE":
            s["belly_screw_N"] = round(tension(m * s["a_side"] * (z - BELLY_Z), [BELLY_HALF - y for _, y in BELLY_SCREWS]))
            s["foot_screw_N"] = round(tension(m * s["a_side"] * (z - FOOT_Z), [72 - FOOT_Y] * 2 + [72 + FOOT_Y] * 2)) if k[0] == "D" else None
        else:
            s["foot_screw_N"] = round(m * s["a_side"] * (z - FOOT_Z) / 2 / FOOT_ARM)
            s["horn_screw_shear_N"] = round(m * s["a_side"] * (z - HIP_Z) / 2 / (8 * 7.0))  # 每邊 8 顆、節圓半徑 7
        out["options"][k] = s
    out["joint"] = joint(md, out["options"]["D 肚子轉接板"], est["duck_real_kg"] - est["duck_model_kg"])
    out["cables_mm"] = cables()
    return out


def joint(md: Model, s, extra_kg):
    """D、E：頭與頸經 trunk_top 傳到 trunk_bottom，只剩 2 顆 M3 與榫頭。算到車子快翻倒的加速度為止（上限）。

    每個方向給 [榫頭也出力, 榫頭完全鬆]，單位 N，是受力較大那顆 M3 的拉力；「榫頭」是榫頭也出力時它自己受的力。"""
    # 後面兩項：頸 pitch 舵機（30，外殼網格的外框中心）；上板本身加驅動板、IMU、螺絲，估 90 g
    # （trunk_top 用同一條列印重量式子約 73 g，其餘取整數；位置取上板形心與驅動板之間）
    names = ["neck_pitch_assembly", "head_pitch_to_yaw", "neck_yaw_assembly", "head_assembly", "left_antenna_holder", "right_antenna_holder"]
    items = [md.body(n) for n in names] + [(SERVO_G / 1000, np.array([1.0, 0, 244.0])), (0.09, np.array([-45.0, 0, 228.0]))]
    head_c = md.body("head_assembly")[1]
    res = {}
    for tag, extra in (("模型重量", []), ("多出來的重量全在頭上", [(extra_kg, head_c)])):
        its = items + extra
        m = sum(w for w, _ in its)
        c = sum(w * p for w, p in its) / m
        h = c[2] - JOINT_Z
        front = m * (s["a_front"] * h - G * (JOINT_X[1] - c[0]))
        rear = m * (s["a_rear"] * h - G * (c[0] - JOINT_X[0]))
        lat = m * (s["a_side"] * h - G * JOINT_HALF_Y)
        two = lambda mo, arms, hook: [round(max(0, tension(mo, arms, h))) for h in (hook, None)]  # noqa: E731
        arms_f, arms_r, arms_l = ([JOINT_X[1] - x for x, _ in JOINT_SCREWS], [x - JOINT_X[0] for x, _ in JOINT_SCREWS], [JOINT_HALF_Y - y for _, y in JOINT_SCREWS])
        tenon = lambda mo, arms, k: round(max(0, mo * k / (sum(a * a for a in arms) + k * k)))  # noqa: E731
        res[tag] = {
            "kg": round(m, 2), "com": [round(float(v), 1) for v in c],
            "煞車往前": two(front, arms_f, JOINT_X[1] - HOOK_X),
            "加速往後": two(rear, arms_r, HOOK_X - JOINT_X[0]),
            "側向": two(lat, arms_l, JOINT_HALF_Y),
            "榫頭": {"煞車往前": tenon(front, arms_f, JOINT_X[1] - HOOK_X), "加速往後": tenon(rear, arms_r, HOOK_X - JOINT_X[0]), "側向": tenon(lat, arms_l, JOINT_HALF_Y)},
        }
    return res


def cables():
    """兩端零件中心的直線距離；實際走線比較長。

    板＝`board` 網格形心；10、11、20、21、30＝舵機外殼網格的外框中心；40、41＝`cad/tracks_cad/parts.py` `servo_boxes()` 的方塊中心。"""
    p = {"板": (-84.5, 0, 226), "10": (-31.5, -35, 232), "11": (-19.5, -35, 179), "20": (-31.5, 35, 232), "21": (-19.5, 35, 179),
         "30": (1, 0, 244), "40": (-127.5, 77, 24), "41": (-127.5, -77, 24)}
    d = lambda a, b: round(math.dist(p[a], p[b]))  # noqa: E731
    return {f"{a}→{b}": d(a, b) for a, b in (("板", "10"), ("10", "11"), ("11", "30"), ("板", "30"), ("21", "40"), ("板", "40"), ("板", "41"), ("40", "41"))}


# ------------------------------------------------------------------ 圖
OLD, NEW, SERVO, SADDLE, BRACKET, SHELL, TRUNK = "#c9c9c9", "#e8590c", "#4c6ef5", "#b197d6", "#e08e86", "#9aa0a6", "#5b6770"
NOTE = "設計草案，未列印、未實機"


def stl(path):
    b = path.read_bytes()
    k = struct.unpack("<I", b[80:84])[0]
    return np.frombuffer(b[84:], dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]), count=k)["v"].astype(float)


def cart_meshes():
    j = json.loads((TRACKS / "stl/legless_assembly.json").read_text())
    out = {}
    for p in j["parts"]:
        t = stl(TRACKS / "stl" / p["stl"])
        out[p["key"]] = [t @ np.array(a).reshape(4, 4)[:3, :3].T + np.array(a).reshape(4, 4)[:3, 3] for a in p["matrices"]]
    return out


def cut(t, ax, c):
    o = [i for i in range(3) if i != ax]
    c, segs = c + 1.3e-4, []
    z = t[:, :, ax]
    for q in t[(z.min(1) < c) & (z.max(1) > c)]:
        p = []
        for a, b in ((0, 1), (1, 2), (2, 0)):
            if (q[a, ax] > c) != (q[b, ax] > c):
                f = (c - q[a, ax]) / (q[b, ax] - q[a, ax])
                p.append((q[a] + f * (q[b] - q[a]))[o])
        if len(p) == 2:
            segs.append(p)
    return segs


def draw(md: Model, res: dict):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection, PolyCollection
    from matplotlib.patches import FancyBboxPatch, Polygon, Rectangle

    plt.rcParams["font.sans-serif"] = ["PingFang TC", "Heiti TC", "PingFang HK", "Arial Unicode MS", "Noto Sans CJK TC"]
    plt.rcParams["axes.unicode_minus"] = False
    cart = cart_meshes()
    img = TRACKS / "images"
    trunk_parts = ("trunk_bottom", "trunk_top")
    shells = ("body_middle_bottom", "body_middle_top", "body_front", "body_back")

    def sil(ax, t, axis, color, z=1, alpha=1.0):
        o = [i for i in range(3) if i != axis]
        ax.add_collection(PolyCollection(t[:, :, o], facecolor=color, edgecolor=color, lw=0.3, zorder=z, alpha=alpha))

    def line(ax, t, axis, c, color, lw=1.4, z=5):
        s = cut(t, axis, c)
        if s:
            ax.add_collection(LineCollection(s, colors=color, lw=lw, zorder=z))

    def rect(ax, x0, x1, y0, y1, color, z=4, ec="#333", **kw):
        ax.add_patch(Rectangle((x0, y0), x1 - x0, y1 - y0, facecolor=color, edgecolor=ec, lw=1.0, zorder=z, **kw))

    def servo(ax, s, which, color=SERVO, label=True, ghost=False):
        y0, y1 = (22.6, 47.4) if s > 0 else (-47.4, -22.6)
        z0, z1 = (214.7, 250.4) if which == "yaw" else (156.6, 201.9)
        rect(ax, y0, y1, z0, z1, "none" if ghost else color, z=4, ec="#999" if ghost else "#222", ls="--" if ghost else "-")
        if label:
            n = {("yaw", 1): 20, ("roll", 1): 21, ("yaw", -1): 10, ("roll", -1): 11}[(which, s)]
            ax.text((y0 + y1) / 2 - s * 5, (z0 + z1) / 2, n, ha="center", va="center", fontsize=12, weight="bold", color="white", zorder=9)

    def base(ax, bracket=True, saddle=SADDLE, top=True, bottom=True):
        """正視（從車頭看，左右照圖：右邊是鴨子的左手邊）。"""
        for t in cart["saddle_legless"]:  # 後段往上斜的部分在後面，正視時不畫，免得看起來穿進肚子
            sil(ax, np.minimum(t, [1e9, 1e9, 128.7]), 0, saddle, 1)
        if bracket:
            for t in cart["hip_bracket"]:
                sil(ax, t, 0, BRACKET, 2)
        for n in trunk_parts:
            for t in md.mesh(n):
                line(ax, t, 0, -19, TRUNK, 1.6)
        for n in shells:
            for t in md.mesh(n):
                line(ax, t, 0, 25 if n == "body_middle_bottom" else -19, SHELL, 1.0, 3)
        t = md.mesh("body_middle_bottom")[0]
        line(ax, t, 0, -19, TRUNK, 1.6)
        for y in (35, -35):
            if top:
                rect(ax, y - 14.4, y + 14.4, 201.9, 212.8, "#d9b38c", 3)
            if bottom:
                rect(ax, y - 11, y + 11, 146.6, 156.6, "#d9b38c", 3)
        ax.set_xlim(-84, 84)
        ax.set_ylim(92, 282)
        ax.set_aspect("equal")
        ax.axis("off")

    def foot(fig, text=NOTE):
        fig.text(0.995, 0.006, text, ha="right", va="bottom", fontsize=11, color="#c0392b", weight="bold")

    def arrow(ax, a, b, color="#c0392b", lw=3):
        ax.annotate("", xy=b, xytext=a, arrowprops=dict(arrowstyle="-|>", color=color, lw=lw, shrinkA=0, shrinkB=0), zorder=12)

    # ---- 1. 現在
    fig, axs = plt.subplots(1, 2, figsize=(15, 8.6), gridspec_kw={"width_ratios": [1, 1.12]})
    ax = axs[0]
    base(ax)
    for s in (1, -1):
        servo(ax, s, "yaw")
        servo(ax, s, "roll")
        arrow(ax, (s * 41, 248), (s * 41, 214))
        arrow(ax, (s * 41, 205), (s * 41, 170))
        arrow(ax, (s * 41, 167), (s * 64, 167))
        arrow(ax, (s * 66, 165), (s * 66, 130))
    ax.text(0, 180, "軀幹\n下板", ha="center", va="center", fontsize=12, color=TRUNK, zorder=9)
    ax.text(0, 232, "軀幹上板\n（頭頸在上面）", ha="center", va="center", fontsize=12, color=TRUNK, zorder=9)
    ax.text(0, 112, "支撐座", ha="center", va="center", fontsize=13, zorder=9)
    ax.text(0, 136.5, "肚子底殼", ha="center", va="center", fontsize=10, color=TRUNK, zorder=9)
    ax.text(66, 186, "骨盆架", ha="center", fontsize=12, color="#a33", zorder=9)
    ax.set_title("從車頭看（剖面＋外形）：紅箭頭＝頭與軀幹的力怎麼傳到車上", fontsize=13)
    ax = axs[1]
    for n in trunk_parts + ("body_middle_bottom",):
        line(ax, md.mesh(n)[0], 1, 7, TRUNK, 1.8)
    for n in ("body_front", "body_back"):
        line(ax, md.mesh(n)[0], 1, 7, SHELL, 1.0)
    rect(ax, -54.1, -8.9, 214.7, 250.4, SERVO, 1, alpha=0.35)
    rect(ax, -37.6, -1.9, 156.6, 201.9, SERVO, 1, alpha=0.35)
    rect(ax, -38, 0, 201.9, 212.8, "#d9b38c", 1, alpha=0.5)
    ax.text(-31, 236, "20／10", color="#1c3faa", fontsize=13, ha="center", weight="bold", zorder=9)
    ax.text(-20, 178, "21／11", color="#1c3faa", fontsize=13, ha="center", weight="bold", zorder=9)
    rect(ax, 3.8, 6.8, 203.5, 222, "#c0392b", 8)
    ax.annotate("上板與下板之間：\n前緣 2 顆 M3＋後面的斜鉤榫頭", xy=(6.8, 212), xytext=(-50, 262), fontsize=13, color="#c0392b", weight="bold",
                arrowprops=dict(arrowstyle="->", color="#c0392b", lw=1.8), zorder=12)
    for x in (-29, -9):
        rect(ax, x - 1.6, x + 1.6, 139, 148.5, "#2b8a3e", 8)
        rect(ax, x - 3.2, x + 3.2, 131.7, 139, "white", 7, "#2b8a3e")
    ax.annotate("肚子底下 4 顆 M3\n（原本就有，從下面鎖）", xy=(-19, 133), xytext=(-100, 108), fontsize=13, color="#2b8a3e", weight="bold",
                arrowprops=dict(arrowstyle="->", color="#2b8a3e", lw=1.8), zorder=12)
    ax.set_xlim(-158, 60)
    ax.set_ylim(92, 282)
    ax.set_aspect("equal")
    ax.axis("off")
    ax.set_title("從側面看（車頭在右）：藍色是舵機的位置", fontsize=13)
    fig.suptitle("現在：四顆髖舵機不會動，但它們是「頭與軀幹 → 車」的骨架", fontsize=17, weight="bold")
    foot(fig, "依上游模型與本專案 CAD 畫；" + NOTE)
    fig.tight_layout(rect=(0, 0.02, 1, 0.98))
    fig.savefig(img / "hip_removal_now.png", dpi=95)
    plt.close(fig)

    # ---- 2. 六個方案
    o = res["options"]
    fig, axs = plt.subplots(2, 3, figsize=(17, 13.4))
    axs = axs.ravel()

    def block(ax, s, color=NEW):
        y = lambda a, b: (min(s * a, s * b), max(s * a, s * b))  # noqa: E731
        rect(ax, *y(22.6, 47.4), 201, 250.4, color, 4, color)
        rect(ax, *y(22.6, 47.4), 156.6, 203, color, 4, color)

    titles = [
        ("0　只拔線，舵機留著（先做）", "不列印", "0 只拔線"),
        ("A　四顆假舵機", "印 4 件，沿用骨盆架", "A 四顆假舵機"),
        ("B　一體假髖塊（要拆時建議）", "印 2 件，沿用骨盆架", "B 一體假髖塊"),
        ("C　一體髖柱（取代骨盆架）", "印 2 件", "C 一體髖柱"),
        ("D　肚子轉接板", "印 1 件，沿用支撐座", "D 肚子轉接板"),
        ("E　新支撐座直接鎖肚子", "重印支撐座（約 434 g）", "E 新支撐座"),
    ]
    for i, (ax, (tt, sub, key)) in enumerate(zip(axs, titles)):
        base(ax, bracket=i < 3, top=i < 2, bottom=i < 3, saddle=NEW if i == 5 else SADDLE)
        for s in (1, -1):
            if i == 0:
                servo(ax, s, "yaw", "#8d99ae")
                servo(ax, s, "roll", "#8d99ae")
                ax.text(s * 35, 260, "已拔線", ha="center", fontsize=11, color="#c0392b", weight="bold")
            elif i == 1:
                servo(ax, s, "yaw", NEW, False)
                servo(ax, s, "roll", NEW, False)
            elif i in (2, 3):
                block(ax, s)
            else:
                servo(ax, s, "yaw", label=False, ghost=True)
                servo(ax, s, "roll", label=False, ghost=True)
            if i == 3:
                ax.add_patch(Polygon([(s * a, b) for a, b in ((40, 151.4), (40, 182), (72, 182), (72, 128.7), (54, 128.7), (54, 136.7), (60, 143), (60, 151.4))],
                                     facecolor=NEW, edgecolor=NEW, zorder=4))
            if i in (4, 5):
                ax.text(s * 35, 196, "空的", ha="center", fontsize=11, color="#777")
        if i in (4, 5):
            for y in (-10, 10):
                rect(ax, y - 1.6, y + 1.6, 131 if i == 4 else 120, 148.5, "#2b8a3e", 9)
            ax.annotate("頭的力改由 2 顆 M3\n和一個榫頭傳下來", xy=(5, 211), xytext=(0, 262), ha="center", fontsize=11, color="#c0392b", weight="bold",
                        arrowprops=dict(arrowstyle="->", color="#c0392b", lw=1.6), zorder=12)
        if i == 4:
            rect(ax, -72, 72, 128.7, 131.7, NEW, 6, NEW)
            for s in (1, -1):
                a = sorted((s * 46, s * 72))
                rect(ax, *a, 128.7, 136.7, NEW, 6, NEW)
        q = o[key]
        load = f"腳螺絲最大約 {q['foot_screw_N']} N" if q.get("foot_screw_N") and i < 4 else f"肚子螺絲最大約 {q['belly_screw_N']} N"
        d = "不變" if not q["delta_g"] else f"{q['delta_g']:+d} g"
        ax.set_title(tt, fontsize=15, weight="bold", color=NEW if i == 2 else "#222")
        ax.text(0, 97, f"{sub}\n整車 {d}，質心高 {q['com_mm'][2]:.0f} mm，{load}", ha="center", va="top", fontsize=11.5, zorder=12)
        ax.set_ylim(78, 275)
    fig.suptitle("六個方案（從車頭看）　橘色＝新印的零件，藍灰＝舵機，紫＝支撐座，粉紅＝骨盆架，虛線＝拆掉後空出來", fontsize=15, weight="bold")
    foot(fig, "新零件是示意外形，重量與受力是估算；" + NOTE)
    fig.tight_layout(rect=(0, 0.02, 1, 0.98))
    fig.savefig(img / "hip_removal_options.png", dpi=85)
    plt.close(fig)

    # ---- 3. 建議方案的細節（側視）
    fig, axs = plt.subplots(1, 2, figsize=(15, 8.4))
    for k, ax in enumerate(axs):
        line(ax, md.mesh("trunk_top")[0], 1, 35, TRUNK, 1.8)
        line(ax, md.mesh("trunk_bottom")[0], 1, 35, TRUNK, 1.8)
        line(ax, md.mesh("body_middle_bottom")[0], 1, 35, SHELL, 1.2)
        sil(ax, cart["saddle_legless"][0], 1, SADDLE, 0)
        sil(ax, cart["hip_bracket"][0], 1, "#f0bcb6", 1)
        for x in (-33, -5):  # 軸承（剖面兩側）
            rect(ax, x - 2 if x < -20 else x - 2, x + 2, 146.4, 153.4, "#444", 6)
        if k == 0:
            rect(ax, -54.1, -8.9, 214.7, 250.4, SERVO, 3)
            rect(ax, -37.6, -1.9, 156.6, 201.9, SERVO, 3)
            rect(ax, -38, 0, 201.9, 212.8, "#d9b38c", 3)
            rect(ax, -31, -7, 146.6, 156.6, "#d9b38c", 3)
            for x0, x1 in ((-5, 0), (-36.8, -33.7)):
                rect(ax, x0, x1, 156.8, 176.7, "#dee2e6", 5)
            for (x, z, t) in ((-31.5, 232, "20／10\n髖 yaw 舵機"), (-20, 189, "21／11\n髖 roll 舵機")):
                ax.text(x, z, t, ha="center", va="center", color="white", fontsize=12, weight="bold", zorder=9)
            ax.text(-19, 207.3, "roll_motor_top", ha="center", va="center", fontsize=10, zorder=9)
            ax.text(-19, 151.5, "roll_motor_bottom", ha="center", va="center", fontsize=8.5, zorder=9)
            ax.set_title("現在：每邊 2 顆舵機＋2 件列印件", fontsize=15, weight="bold")
        else:
            ax.add_patch(Polygon([(-54.1, 214.7), (-54.1, 250.4), (-8.9, 250.4), (-8.9, 212.8), (0, 206), (0, 156.6), (-36.8, 156.6), (-36.8, 206), (-38, 212.8), (-38, 214.7)], facecolor=NEW, edgecolor="#8a3300", zorder=3))
            rect(ax, -31, -7, 146.6, 156.6, "#d9b38c", 3)
            ax.text(-19, 151.5, "roll_motor_bottom", ha="center", va="center", fontsize=8.5, zorder=9)
            ax.text(-22, 197, "一件式\n假髖塊", ha="center", va="center", color="white", fontsize=15, weight="bold", zorder=9)
            for x0 in (0, -36.8):
                for z in (173.8, 159.8):
                    rect(ax, x0 - 6 if x0 == 0 else x0, x0 if x0 == 0 else x0 + 6, z - 2, z + 2, "#f1c40f", 6)
            ax.annotate("前後兩面各 4 顆 M3 熱熔螺母，\n孔位和舵盤一樣（節圓 Ø14）\n→ 原來的骨盆架直接鎖上", xy=(0, 173.8), xytext=(22, 196), fontsize=12.5,
                        arrowprops=dict(arrowstyle="->", lw=1.6), zorder=12)
            ax.annotate("用髖 yaw 舵機原來的\n螺絲孔鎖在上板", xy=(-51.8, 251), xytext=(-122, 262), fontsize=12.5, arrowprops=dict(arrowstyle="->", lw=1.6), zorder=12)
            ax.annotate("下端插進原來的\nroll_motor_bottom，只定位", xy=(-34, 158), xytext=(-118, 176), fontsize=12.5, arrowprops=dict(arrowstyle="->", lw=1.6), zorder=12)
            ax.set_title("方案 B：換成一件列印件，骨盆架與支撐座沿用", fontsize=15, weight="bold", color=NEW)
        ax.text(-30, 110, "支撐座", ha="center", fontsize=13, zorder=9)
        ax.text(-19, 137, "骨盆架（腳）", ha="center", fontsize=11, color="#a33", zorder=9)
        ax.set_xlim(-125, 92)
        ax.set_ylim(98, 280)
        ax.set_aspect("equal")
        ax.axis("off")
    foot(fig, "從鴨子左側看、在 y = 35 切開，車頭在右；假髖塊是示意外形；" + NOTE)
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    fig.savefig(img / "hip_removal_block.png", dpi=95)
    plt.close(fig)

    # ---- 4. 接線
    fig, axs = plt.subplots(1, 2, figsize=(15, 6.6))
    head, chain = [30, 31, 32, 33], "#1971c2"
    for k, ax in enumerate(axs):
        def node(x, y, t, c=SERVO, w=1.0):
            ax.add_patch(FancyBboxPatch((x - w / 2, y - 0.3), w, 0.6, boxstyle="round,pad=0.04", fc=c, ec="#222", zorder=5))
            ax.text(x, y, t, ha="center", va="center", color="white", fontsize=13, weight="bold", zorder=6)

        def wire(pts, c=chain, ls="-"):
            ax.plot(*zip(*pts), color=c, lw=3, ls=ls, zorder=2)
        node(5, 3.2, "舵機驅動板", "#495057", 2.1)
        for i, h in enumerate(head):
            node(5 - 2.4 + 1.6 * i, 5.4, h, "#2f9e44")
        wire([(2.6, 5.4), (7.4, 5.4)])
        node(8.6, 0.6, "40 左履帶", "#e67700", 1.7)
        node(1.4, 0.6, "41 右履帶", "#e67700", 1.7)
        if k == 0:
            for x, y, t in ((2.9, 3.2, 10), (1.2, 3.2, 11), (7.1, 3.2, 20), (8.8, 3.2, 21)):
                node(x, y, t)
            wire([(5, 3.2), (1.2, 3.2), (1.2, 5.4), (2.6, 5.4)])
            wire([(5, 3.2), (8.8, 3.2), (8.8, 0.6)])
            wire([(5, 3.2), (5, 0.6), (1.4, 0.6)], ls="--")
            ax.set_title("現在（組裝文件的接法，實車怎麼接沒有回報過）：10 顆", fontsize=14, weight="bold")
            for x, y, t in ((3.72, 3.2, "1"), (1.2, 3.72, "2"), (6.28, 3.2, "3"), (8.8, 2.68, "4")):  # 編號照 hip-cable-unplug.md 第三步
                ax.add_patch(plt.Circle((x, y), 0.21, fc="#e03131", ec="white", lw=1.5, zorder=8))
                ax.text(x, y, t, ha="center", va="center", color="white", fontsize=13, weight="bold", zorder=9)
            ax.text(5, 4.25, "紅圈：從這一頭拔", fontsize=12, color="#e03131", ha="center", weight="bold", zorder=6)
            ax.text(5, 1.2, "41 接驅動板空埠，\n或串在 40 後面", fontsize=11, color="#555", ha="center", backgroundcolor="white", zorder=6)
        else:
            wire([(5, 3.2), (1.5, 3.2), (1.5, 5.4), (2.6, 5.4)])
            wire([(5, 3.2), (8.6, 3.2), (8.6, 0.6)])
            wire([(5, 3.2), (5, 0.6), (1.4, 0.6)], ls="--")
            c = res["cables_mm"]
            ax.text(1.65, 4.75, f"頭：直線約 {c['板→30']} mm", fontsize=12, backgroundcolor="white", zorder=6)
            ax.text(6.4, 2.2, f"左履帶：直線約 {c['板→40']} mm\n實際走線要更長，先量", fontsize=12, backgroundcolor="white", zorder=6)
            for x, t in ((3.72, "2"), (6.28, "4")):
                ax.add_patch(plt.Circle((x, 3.2), 0.21, fc="#2b8a3e", ec="white", lw=1.5, zorder=8))
                ax.text(x, 3.2, t, ha="center", va="center", color="white", fontsize=13, weight="bold", zorder=9)
            ax.text(5, 4.25, "綠圈：2、4 改插到 1、3 空出來的埠", fontsize=12, color="#2b8a3e", ha="center", weight="bold", zorder=6)
            ax.text(5, 1.2, "41 維持現在的接法", fontsize=11, color="#555", ha="center", backgroundcolor="white", zorder=6)
            ax.set_title("拔掉 10、11、20、21 之後：6 顆", fontsize=14, weight="bold", color=NEW)
        ax.set_xlim(0, 10)
        ax.set_ylim(0, 6)
        ax.axis("off")
    foot(fig, "接線示意，不是實際位置；" + NOTE)
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    fig.savefig(img / "hip_removal_wiring.png", dpi=90)
    plt.close(fig)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--draw", action="store_true")
    args = ap.parse_args()
    md = Model()
    res = compute(md)
    print(json.dumps(res, ensure_ascii=False, indent=1, default=lambda v: round(float(v), 2)))
    if args.draw:
        draw(md, res)


if __name__ == "__main__":
    main()
