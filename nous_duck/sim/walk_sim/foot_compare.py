"""腳掌加大（鴨掌）對上游步態策略的影響。全部是**模擬值**。

    cd nous_duck/sim
    python -m walk_sim.foot_compare --out ../docs/validation/data/foot-web-sim-2026-12-10.json   # 12 核約 4 分鐘
    python -m walk_sim.foot_compare --quick      # 縮小樣本，給測試用
    python -m walk_sim.foot_compare --png out/   # 每種腳掌站穩後的截圖

做法：不改上游模型，在 `ModelOptions.extend` 掛勾裡替兩隻腳各加一片「擴充板」碰撞形狀，
步態策略（`BEST_WALK_ONNX_2.onnx`）**不重新訓練**，看它還走不走得好。

- 擴充板是凸多邊形往上擠出 4 mm，底面和原本的 TPU 鞋底同一平面（`lift_mm` = 0），
  或往上抬高幾毫米（只做外觀，平常不碰地）。原本的鞋底照舊在，形狀不變。
- 策略觀測裡的「腳有沒有著地」仍然只看原本的鞋底（實機的足底開關也只在原本的鞋底下）。
- 上游鞋底四周是斜邊：外形 102 × 41 mm，真正平的底面只有約 89 × 21 mm。
- 擴充板的質量是估計：超出平底面的面積 × 4 mm × TPU 1.21 g/cm³ × 0.6（填充），沒有秤過。
- 腳的座標：上游 `foot_bottom_tpu` 網格在腳的 body 座標裡，鞋底在 y = −38.8 mm，
  前後是 body x（腳尖在 +x），左右是 body z（左腳往外是 −z、右腳往外是 +z）。
  這些由程式從上游模型算出來，不是手抄。
"""

from __future__ import annotations

import argparse
import functools
import json
import math
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import mujoco
import numpy as np

from .mass import Inertial, _box_inertia
from .mass_compare import THRESHOLD_CASES, WALK_CASES, stand
from .measure import HZ, Track, fall_rate, run_segment
from .model import CONTROL_DT, ROBOT_XML, ModelOptions, build_model
from .sim import PHASE_PERIOD_STEPS, SimOptions, WalkSim

FOOT_BODIES = {"left": "foot_assembly", "right": "foot_assembly_2"}
PLATE_T_MM = 4.0
TPU_DENSITY_G_CM3 = 1.21
FILL = 0.6
ANKLES = ("left_ankle", "right_ankle")

#: 推的方向（機身座標，水平）。
PUSH_DIRS = {"front": (1.0, 0.0), "back": (-1.0, 0.0), "left": (0.0, 1.0), "right": (0.0, -1.0)}
PUSH_SECONDS = 0.1


# --------------------------------------------------------------------------- 幾何
def _hull(pts: np.ndarray) -> np.ndarray:
    """2D 凸包（逆時針，Andrew monotone chain）。"""
    p = sorted(map(tuple, np.round(pts, 6)))
    if len(p) < 3:
        return np.array(p)

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower, upper = [], []
    for q in p:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], q) <= 0:
            lower.pop()
        lower.append(q)
    for q in reversed(p):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], q) <= 0:
            upper.pop()
        upper.append(q)
    return np.array(lower[:-1] + upper[:-1])


def _inside(poly: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """點在凸多邊形（逆時針）裡。"""
    ok = np.ones(len(pts), dtype=bool)
    for i in range(len(poly)):
        a, b = poly[i], poly[(i + 1) % len(poly)]
        ok &= (b[0] - a[0]) * (pts[:, 1] - a[1]) - (b[1] - a[1]) * (pts[:, 0] - a[0]) >= -1e-9
    return ok


def _area(poly: np.ndarray) -> float:
    x, y = poly[:, 0], poly[:, 1]
    return 0.5 * abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


@dataclass(frozen=True)
class Sole:
    """上游鞋底（`foot_bottom_tpu`）在腳 body 座標的位置，單位 mm。"""

    bottom_y: float
    #: 整片鞋底的外形（往下投影），（x, v），v = 往外為正、以鞋底左右中心為 0。
    footprint_xv: np.ndarray
    #: 真正平的底面（離最低點 0.5 mm 內）。鞋底四周是斜邊，平面比外形小很多。
    contact_xv: np.ndarray
    z_center: float

    @property
    def x_range(self) -> tuple[float, float]:
        return float(self.footprint_xv[:, 0].min()), float(self.footprint_xv[:, 0].max())

    @property
    def half_width(self) -> float:
        return float(np.abs(self.footprint_xv[:, 1]).max())


@functools.lru_cache(maxsize=1)
def sole() -> Sole:
    m = mujoco.MjModel.from_xml_path(str(ROBOT_XML))
    body = m.body(FOOT_BODIES["left"]).id
    gid = next(i for i in range(m.ngeom) if m.geom_bodyid[i] == body and m.geom_type[i] == mujoco.mjtGeom.mjGEOM_MESH and m.mesh(m.geom_dataid[i]).name == "foot_bottom_tpu")
    mid = m.geom_dataid[gid]
    v = m.mesh_vert[m.mesh_vertadr[mid] : m.mesh_vertadr[mid] + m.mesh_vertnum[mid]].astype(float)
    R = np.zeros(9)
    mujoco.mju_quat2Mat(R, m.geom_quat[gid])
    vb = (v @ R.reshape(3, 3).T + m.geom_pos[gid]) * 1000.0
    y0 = float(vb[:, 1].min())
    bot = vb[vb[:, 1] < y0 + 0.5]
    zc = 0.5 * float(vb[:, 2].min() + vb[:, 2].max())
    # 左腳往外是 −z。
    return Sole(
        bottom_y=y0,
        footprint_xv=_hull(np.c_[vb[:, 0], zc - vb[:, 2]]),
        contact_xv=_hull(np.c_[bot[:, 0], zc - bot[:, 2]]),
        z_center=zc,
    )


@dataclass(frozen=True)
class Foot:
    name: str
    label: str
    #: 擴充板輪廓（x, v）mm；None = 原本的腳。
    shape: str | None = None
    lift_mm: float = 0.0


FEET = (
    Foot("orig", "原本的腳掌"),
    Foot("web", "鴨掌：腳尖往前 38 mm、往外 14 mm 的蹼，貼地", "web", 0.0),
    Foot("flat", "外形不變，鞋底改成整片平的（去掉四周斜邊）", "flat", 0.0),
    Foot("big", "整個腳掌放大 1.3 倍（前後各長 15 mm、左右各寬 6 mm），整片平的", "big", 0.0),
    Foot("web_up3", "鴨掌，蹼比鞋底高 3 mm（只做外觀）", "web", 3.0),
    Foot("web_up6", "鴨掌，蹼比鞋底高 6 mm（只做外觀）", "web", 6.0),
    Foot("part", "實際的鴨掌零件（hardware/duck_feet：蹼高 6 mm＋腳尖罩＋側板），PETG 版", "part", 0.0),
    Foot("part_tpu", "實際的鴨掌零件，TPU 版（側板加厚、斜屋頂；模擬裡當剛體）", "part_tpu", 0.0),
)

#: 實際零件的 shape 名稱 → `sim_meshes.json` 裡的版本。
PART_SHAPES = {"part": "petg", "part_tpu": "tpu"}

#: `hardware/duck_feet` CAD 輸出的碰撞凸包、顯示網格與質量性質（腳 body 座標，m）。
PART_JSON = Path(__file__).resolve().parents[3] / "nous_duck/hardware/duck_feet/stl/sim_meshes.json"


@functools.lru_cache(maxsize=1)
def _part_json() -> dict:
    return json.loads(PART_JSON.read_text(encoding="utf-8"))


def part_data(variant: str = "petg") -> dict:
    return _part_json()["variants"][variant]["sides"]


def extra_mass_g(foot: Foot) -> float:
    if foot.shape is None:
        return 0.0
    if foot.shape in PART_SHAPES:
        return part_data(PART_SHAPES[foot.shape])["left"]["mass_kg"] * 1000.0
    return plate_mass_g(foot.shape)

FEETS = {f.name: f for f in FEET}


def plate_outline(shape: str) -> np.ndarray:
    """擴充板的輪廓（x, v），mm，逆時針凸多邊形。"""
    s = sole()
    x0, x1 = s.x_range
    hw = s.half_width
    if shape == "web":
        # 鴨掌的蹼：從腳掌中段往前張開。後半段疊在原本鞋底底下，前面伸出腳尖 38 mm，
        # 往外張 14 mm；往內只多 2 mm（兩腳內側站著時只隔約 10 cm）。
        pts = [(x1 - 34, -hw), (x1 - 34, hw), (x1, hw + 4), (x1 + 31, hw + 14), (x1 + 38, 10), (x1 + 34, -hw - 2), (x1, -hw - 2)]
        return _hull(np.array(pts, dtype=float))
    if shape == "flat":
        return s.footprint_xv.copy()
    if shape == "big":
        c = np.array([(x0 + x1) / 2, 0.0])
        return _hull((s.footprint_xv - c) * 1.3 + c)
    raise ValueError(shape)


def plate_extra_area_mm2(shape: str) -> float:
    """擴充板超出原本平底面的面積（mm²），用格點估。斜邊底下也算，所以質量偏高估。"""
    poly = plate_outline(shape)
    lo, hi = poly.min(0), poly.max(0)
    xs, vs = np.meshgrid(np.arange(lo[0], hi[0], 0.5), np.arange(lo[1], hi[1], 0.5))
    pts = np.c_[xs.ravel(), vs.ravel()]
    inp = _inside(poly, pts) & ~_inside(sole().contact_xv, pts)
    return float(inp.sum()) * 0.25


def plate_mass_g(shape: str) -> float:
    return plate_extra_area_mm2(shape) * PLATE_T_MM / 1000.0 * TPU_DENSITY_G_CM3 * FILL


def add_feet(spec: mujoco.MjSpec, foot: Foot) -> None:
    """`ModelOptions.extend` 掛勾：兩隻腳各加一片擴充板（碰撞＋估計質量）。"""
    if foot.shape is None:
        return
    if foot.shape in PART_SHAPES:
        _add_part(spec, PART_SHAPES[foot.shape])
        return
    s = sole()
    poly = plate_outline(foot.shape)
    mass_kg = plate_mass_g(foot.shape) / 1000.0
    y0 = s.bottom_y + foot.lift_mm
    for side, body_name in FOOT_BODIES.items():
        sign = -1.0 if side == "left" else 1.0  # v（往外）→ body z
        verts = []
        for y in (y0, y0 + PLATE_T_MM):
            for x, v in poly:
                verts += [x / 1000.0, y / 1000.0, (s.z_center + sign * v) / 1000.0]
        mesh = spec.add_mesh(name=f"{side}_foot_plate_mesh")
        mesh.uservert = verts
        body = spec.body(body_name)
        body.add_geom(
            name=f"{side}_foot_plate",
            type=mujoco.mjtGeom.mjGEOM_MESH,
            meshname=mesh.name,
            contype=1,
            conaffinity=1 | 2,
            mass=0.0,
            rgba=[0.95, 0.55, 0.1, 1.0],
        )
        # 腳的 body 有明寫慣量（geom 的質量不算），所以把擴充板當一塊薄板合進去。
        cx, cv = poly.mean(0)
        size = np.array([np.ptp(poly[:, 0]), PLATE_T_MM, np.ptp(poly[:, 1])]) / 1000.0
        p_local = np.array([cx, y0 + PLATE_T_MM / 2, s.z_center + sign * cv]) / 1000.0
        Inertial.from_body(body).combine(mass_kg, p_local, _box_inertia(mass_kg, size), 1.0).write_to(body, body_name)


def _add_part(spec: mujoco.MjSpec, variant: str = "petg") -> None:
    """實際的鴨掌零件：三塊凸包參與碰撞（第一塊叫 `<side>_foot_plate`），另加顯示用網格；質量合進腳的慣量。"""
    for side, body_name in FOOT_BODIES.items():
        d = part_data(variant)[side]
        body = spec.body(body_name)
        for i, hull in enumerate(d["hulls"]):
            mesh = spec.add_mesh(name=f"{side}_foot_part_hull{i}")
            mesh.uservert = np.asarray(hull, dtype=float).ravel().tolist()
            body.add_geom(
                name=f"{side}_foot_plate" if i == 0 else f"{side}_foot_plate{i}",
                type=mujoco.mjtGeom.mjGEOM_MESH,
                meshname=mesh.name,
                contype=1,
                conaffinity=1 | 2,
                mass=0.0,
                rgba=[0.95, 0.55, 0.1, 0.0],
                group=3,
            )
        vis = spec.add_mesh(name=f"{side}_foot_part_visual")
        vis.uservert = np.asarray(d["visual"]["vertices"], dtype=float).ravel().tolist()
        vis.userface = np.asarray(d["visual"]["faces"], dtype=int).ravel().tolist()
        body.add_geom(name=f"{side}_foot_part_visual", type=mujoco.mjtGeom.mjGEOM_MESH, meshname=vis.name, contype=0, conaffinity=0, mass=0.0, rgba=[0.85, 0.3, 0.05, 1.0])
        Inertial.from_body(body).combine(d["mass_kg"], np.asarray(d["com_m"]), np.asarray(d["inertia_com_kgm2"]), 1.0).write_to(body, body_name)


def foot_options(foot: Foot, **kw) -> ModelOptions:
    return ModelOptions(extend=functools.partial(add_feet, foot=foot), **kw)


# --------------------------------------------------------------------------- 量測
class ContactScan:
    """每個控制週期掃一次接觸：擴充板碰地、擴充板碰地但同一腳的原鞋底沒碰（踢到地）、兩腳互碰。"""

    def __init__(self, m: mujoco.MjModel):
        g = lambda n: m.geom(n).id if n in [m.geom(i).name for i in range(m.ngeom)] else -1  # noqa: E731
        self.floor = m.geom("floor").id
        self.sole = {s: m.geom(f"{s}_foot_bottom_tpu").id for s in FOOT_BODIES}
        # 擴充板＝腳上除了原鞋底以外、會碰撞的 geom。
        self.plate = {
            s: {i for i in range(m.ngeom) if m.geom_bodyid[i] == m.body(b).id and m.geom_contype[i] and i != self.sole[s]} for s, b in FOOT_BODIES.items()
        }
        self.foot_geoms = {s: {i for i in range(m.ngeom) if m.geom_bodyid[i] == m.body(b).id} for s, b in FOOT_BODIES.items()}
        self.n = self.plate_touch = self.stub = self.clash = 0

    def update(self, d: mujoco.MjData) -> bool:
        """記一筆；回傳這一刻是否有一隻腳整隻離地（在踏步）。"""
        on = set()
        clash = False
        for i in range(d.ncon):
            a, b = int(d.contact[i].geom1), int(d.contact[i].geom2)
            if self.floor in (a, b):
                on.add(b if a == self.floor else a)
            elif (a in self.foot_geoms["left"] and b in self.foot_geoms["right"]) or (b in self.foot_geoms["left"] and a in self.foot_geoms["right"]):
                clash = True
        self.n += 1
        for s in FOOT_BODIES:
            if self.plate[s] & on:
                self.plate_touch += 1
                if self.sole[s] not in on:
                    self.stub += 1
        self.clash += int(clash)
        return not all(on & self.foot_geoms[s] for s in FOOT_BODIES)

    def summary(self) -> dict:
        n = max(1, self.n) * 2  # 兩隻腳
        return {
            "plate_touch_frac": round(self.plate_touch / n, 3),
            "stub_frac": round(self.stub / n, 4),
            "feet_clash_steps": self.clash,
        }


class AnyContactSim(WalkSim):
    """對照組：策略觀測的「腳著地」改成整隻腳（原鞋底＋擴充板）任一處碰地。

    等於假設足底開關做在新腳掌的整個底面。預設（`WalkSim`）只看原本的鞋底。
    """

    def feet_contacts(self) -> tuple[bool, bool]:
        m, d = self.m, self.d
        if not hasattr(self, "_feet_sets"):
            self._feet_sets = [{i for i in range(m.ngeom) if m.geom_bodyid[i] == m.body(b).id} for b in FOOT_BODIES.values()]
        on = [False, False]
        for i in range(d.ncon):
            a, b = int(d.contact[i].geom1), int(d.contact[i].geom2)
            if self._floor in (a, b):
                g = b if a == self._floor else a
                for k in (0, 1):
                    on[k] |= g in self._feet_sets[k]
        return on[0], on[1]


def walk_detail(opts: ModelOptions, phases: list[int], seconds: float = 8.0, sim_cls: type[WalkSim] = WalkSim) -> list[dict]:
    """同 `mass_compare.walk`，另外記踝關節力矩、擴充板碰地與兩腳互碰。

    「有沒有在踏步」改用整隻腳（含擴充板）判斷，免得擴充板撐地時誤判成抬腳。
    """
    m = build_model(opts)
    lim = float(m.actuator_forcerange[m.actuator("left_ankle").id][1])
    ank = [m.actuator(n).id for n in ANKLES]
    rows = []
    for axis, value, cmd in WALK_CASES:
        got, started, fallen, tilt, tq, sat = [], 0, 0, [], [], []
        scan = ContactScan(m)
        for k in phases:
            sim = sim_cls(SimOptions(model=opts), model=m)
            run_segment(sim, [0, 0, 0], (50 + k) / HZ)
            infos = []
            lifted = []
            tr = None
            n_on = int(round(seconds * HZ))
            for j in range(n_on):
                if j == int(3.0 * HZ):
                    tr = Track(sim)  # 前 3 秒當起步
                infos.append(sim.step(cmd + [0] * 4))
                if tr is not None:
                    tr.update()
                f = np.abs(sim.d.actuator_force[ank])
                tq.append(float(f.max()))
                sat.append(float((f >= 0.95 * lim).mean()))
                lifted.append(scan.update(sim.d))
                if infos[-1].fallen:
                    break
            tilt.append(max(i.tilt_deg for i in infos))
            if infos[-1].fallen:
                fallen += 1
                continue
            tail = infos[int(3.0 * HZ) :]
            if float(np.mean(lifted[int(3.0 * HZ) :])) > 0.2:
                started += 1
                T = len(tail) * CONTROL_DT
                got.append({"vx": tr.fwd / T, "vy": tr.left / T, "yaw_rate": tr.yaw / T}[axis])
        rows.append(
            {
                "axis": axis,
                "cmd": value,
                "n": len(phases),
                "started": started,
                "fallen": fallen,
                "ratio": round(float(np.mean(got)) / value, 3) if got else None,
                "tilt_max_deg": round(float(np.max(tilt)), 1),
                "ankle_torque_max_Nm": round(float(np.max(tq)), 2),
                "ankle_torque_p95_Nm": round(float(np.percentile(tq, 95)), 2),
                "ankle_saturated_frac": round(float(np.mean(sat)), 4),
                **scan.summary(),
            }
        )
    return rows


def start_threshold(opts: ModelOptions, phases: list[int], sim_cls: type[WalkSim] = WalkSim) -> list[dict]:
    """同 `mass_compare.start_threshold`，但「有沒有起步」用整隻腳（含擴充板）判斷。"""
    m = build_model(opts)
    rows = []
    for v in THRESHOLD_CASES:
        started = fallen = 0
        for k in phases:
            sim = sim_cls(SimOptions(model=opts), model=m)
            run_segment(sim, [0, 0, 0], (50 + k) / HZ)
            scan = ContactScan(m)
            lifted, info = [], None
            for _ in range(int(6.0 * HZ)):
                info = sim.step([v, 0, 0])
                lifted.append(scan.update(sim.d))
                if info.fallen:
                    break
            if info.fallen:
                fallen += 1
            elif float(np.mean(lifted[-100:])) > 0.2:
                started += 1
        rows.append({"vx": v, "n": len(phases), "started": started, "fallen": fallen})
    return rows


def _push_falls(m: mujoco.MjModel, opts: ModelOptions, force_n: float, direction: str, cmd: list[float], pre: int, after_s: float = 3.0) -> bool:
    sim = WalkSim(SimOptions(model=opts), model=m)
    run_segment(sim, [0, 0, 0], 1.0)
    full = list(cmd) + [0] * (7 - len(cmd))
    for _ in range(pre):
        if sim.step(full).fallen:
            return True
    trunk = m.body("trunk_assembly").id
    ux, uy = PUSH_DIRS[direction]
    _, _, yaw = sim.base_pose()
    c, s = math.cos(yaw), math.sin(yaw)
    fw = np.array([c * ux - s * uy, s * ux + c * uy, 0.0]) * force_n
    for _ in range(int(round(PUSH_SECONDS * HZ))):
        sim.d.xfrc_applied[trunk, :3] = fw
        if sim.step(full).fallen:
            return True
    sim.d.xfrc_applied[trunk, :3] = 0
    _, infos, _ = run_segment(sim, full, after_s)
    return bool(infos[-1].fallen)


def push_threshold(opts: ModelOptions, direction: str, cmd: list[float], pres: list[int], hi: float = 60.0, iters: int = 7) -> dict:
    """推 0.1 s，二分法找會跌倒的最小推力（N）；`pres` 是推之前先走幾個控制週期（對應不同步態相位）。"""
    m = build_model(opts)
    out = []
    for pre in pres:
        if not _push_falls(m, opts, hi, direction, cmd, pre):
            out.append(hi)
            continue
        lo, h = 0.0, hi
        for _ in range(iters):
            mid = 0.5 * (lo + h)
            if _push_falls(m, opts, mid, direction, cmd, pre):
                h = mid
            else:
                lo = mid
        out.append(0.5 * (lo + h))
    return {
        "direction": direction,
        "cmd": cmd,
        "force_min_N": round(float(np.min(out)), 1),
        "force_mean_N": round(float(np.mean(out)), 1),
        "impulse_min_Ns": round(float(np.min(out)) * PUSH_SECONDS, 2),
        "capped_at_N": hi,
    }


def static_margin(opts: ModelOptions) -> dict:
    """站穩 3 秒後，質心投影到兩腳支撐面（所有碰地點的凸包）邊緣的最短距離（mm）。"""
    m = build_model(opts)
    sim = WalkSim(SimOptions(model=opts), model=m)
    run_segment(sim, [0, 0, 0], 3.0)
    d = sim.d
    com = d.subtree_com[m.body("base").id][:2]
    feet = {i for b in FOOT_BODIES.values() for i in range(m.ngeom) if m.geom_bodyid[i] == m.body(b).id and m.geom_contype[i]}
    pts = []
    for gi in feet:
        if m.geom_type[gi] != mujoco.mjtGeom.mjGEOM_MESH:
            continue
        mid = m.geom_dataid[gi]
        v = m.mesh_vert[m.mesh_vertadr[mid] : m.mesh_vertadr[mid] + m.mesh_vertnum[mid]]
        w = v @ d.geom_xmat[gi].reshape(3, 3).T + d.geom_xpos[gi]
        pts.append(w[w[:, 2] < 0.0015, :2])  # 離地 1.5 mm 內算支撐（含穿透）
    pts = np.vstack([p for p in pts if len(p)])
    hull = _hull(pts)
    dist = []
    for i in range(len(hull)):
        a, b = hull[i], hull[(i + 1) % len(hull)]
        e = b - a
        dist.append(((e[0] * (com[1] - a[1]) - e[1] * (com[0] - a[0])) / np.linalg.norm(e)))
    return {
        "com_xy_mm": [round(float(c) * 1000, 1) for c in com],
        "support_min_margin_mm": round(float(min(dist)) * 1000, 1),
        "support_x_mm": [round(float(hull[:, 0].min()) * 1000, 1), round(float(hull[:, 0].max()) * 1000, 1)],
        "support_y_mm": [round(float(hull[:, 1].min()) * 1000, 1), round(float(hull[:, 1].max()) * 1000, 1)],
    }


# --------------------------------------------------------------------------- 情境
def mass_profiles() -> list[dict]:
    from .weekend import KP_NOMINAL, profiles

    by = {p["name"]: p for p in profiles()}
    return [
        {"name": "upstream", "label": "上游模型", "items": [], "model": {}},
        {"name": "new_nominal", "label": "新頭殼（估計值，現在的鴨子）", "items": by["new_nominal"]["items"], "model": {}},
        {"name": "new_nominal_kp80", "label": "新頭殼，舵機 kp −20%", "items": by["new_nominal"]["items"], "model": {"kp": KP_NOMINAL * 0.8}},
    ]


def measure(args) -> dict:
    foot, prof, quick = args
    opts = foot_options(foot, mass_items=tuple(prof["items"]), **prof["model"])
    phases = [0, 9, 18] if quick else list(range(0, PHASE_PERIOD_STEPS, 3))
    seeds, secs = (3, 10.0) if quick else (40, 60.0)
    pres = [0] if quick else [0]
    walk_pres = [50 + k for k in phases]
    m = build_model(opts)
    return {
        "foot": foot.name,
        "profile": prof["name"],
        "foot_mass_g": round(float(m.body_subtreemass[m.body("foot_assembly").id]) * 1000, 1),
        "plate_extra_g_each": round(extra_mass_g(foot), 1),
        "static": static_margin(opts),
        "stand": stand(opts, 5.0 if quick else 20.0),
        "walk": walk_detail(opts, phases, seconds=8.0),
        "start_threshold": start_threshold(opts, phases),
        "push_standing": [push_threshold(opts, d, [0, 0, 0], pres, iters=4 if quick else 7) for d in PUSH_DIRS],
        "push_walking": [push_threshold(opts, d, [0.15, 0, 0], walk_pres[:2] if quick else walk_pres, iters=4 if quick else 7) for d in PUSH_DIRS],
        **(
            {
                "any_contact_obs": {
                    "walk": walk_detail(opts, phases, seconds=8.0, sim_cls=AnyContactSim),
                    "start_threshold": start_threshold(opts, phases, sim_cls=AnyContactSim),
                }
            }
            if foot.shape not in (None, *PART_SHAPES) and foot.lift_mm == 0
            else {}
        ),
        "fall_rate": fall_rate(seeds, secs, label=f"{foot.name}/{prof['name']}", model_kw={"mass_items": tuple(prof["items"]), "extend": functools.partial(add_feet, foot=foot), **prof["model"]}),
    }


def run_all(quick: bool = False, workers: int | None = None) -> dict:
    profs = mass_profiles()
    feet = FEET
    if quick:
        profs = [p for p in profs if p["name"] == "new_nominal"]
        feet = [f for f in FEET if f.name in ("orig", "web")]
    jobs = [(f, p, quick) for p in profs for f in feet]
    with ProcessPoolExecutor(max_workers=workers or min(len(jobs), os.cpu_count() or 1)) as ex:
        results = list(ex.map(measure, jobs))
    s = sole()
    return {
        "simulated": True,
        "note": "MuJoCo 模擬值（上游策略 BEST_WALK_ONNX_2.onnx 不重新訓練、walk_sim 模型）；擴充板質量是估計；不是實機量測",
        "sole_mm": {
            "bottom_y": round(s.bottom_y, 2),
            "footprint_x": [round(v, 1) for v in s.x_range],
            "footprint_half_width": round(s.half_width, 1),
            "contact_x": [round(float(s.contact_xv[:, 0].min()), 1), round(float(s.contact_xv[:, 0].max()), 1)],
            "contact_half_width": round(float(np.abs(s.contact_xv[:, 1]).max()), 1),
        },
        "plate_thickness_mm": PLATE_T_MM,
        "feet": [
            {
                "name": f.name,
                "label": f.label,
                "lift_mm": f.lift_mm,
                "outline_xv_mm": plate_outline(f.shape).round(1).tolist() if f.shape not in (None, *PART_SHAPES) else None,
                "extra_area_mm2_each": round(plate_extra_area_mm2(f.shape)) if f.shape not in (None, *PART_SHAPES) else None,
                "extra_mass_g_each": round(extra_mass_g(f), 1),
            }
            for f in feet
        ],
        "profiles": [{"name": p["name"], "label": p["label"]} for p in profs],
        "results": results,
    }


def snapshots(out: Path) -> list[Path]:
    """每種腳掌站穩 2 秒後的截圖（從右前上方看；橘色是擴充板）。"""
    from PIL import Image

    from .render import Snapshotter

    out.mkdir(parents=True, exist_ok=True)
    imgs = []
    for foot in FEET[:4]:
        opts = foot_options(foot)
        sim = WalkSim(SimOptions(model=opts))
        run_segment(sim, [0, 0, 0], 2.0)
        snap = Snapshotter(sim.m, width=480, height=360)
        snap.cam.distance = 0.6
        snap.cam.elevation = -30
        snap.cam.azimuth = 235
        img = snap.grab(sim.d, lookat=[0.0, 0.0, 0.05], keep=False)
        snap.close()
        imgs.append(img)
    strip = np.concatenate(imgs, axis=1)
    p = out / "foot_variants.png"
    Image.fromarray(strip).save(p, optimize=True)

    # 實際的鴨掌零件：兩個角度的近照。
    sim = WalkSim(SimOptions(model=foot_options(FEETS["part"])))
    run_segment(sim, [0, 0, 0], 2.0)
    snap = Snapshotter(sim.m, width=640, height=420)
    shots = []
    for az, el in ((215, -25), (130, -20)):
        snap.cam.distance = 0.42
        snap.cam.elevation = el
        snap.cam.azimuth = az
        shots.append(snap.grab(sim.d, lookat=[0.02, 0.0, 0.03], keep=False))
    snap.close()
    p2 = out / "duck_web_part.png"
    Image.fromarray(np.concatenate(shots, axis=1)).save(p2, optimize=True)
    return [p, p2]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--workers", type=int, default=None)
    ap.add_argument("--png", type=Path, default=None, help="只輸出截圖到這個資料夾")
    a = ap.parse_args(argv)
    if a.png:
        for p in snapshots(a.png):
            print(f"寫入 {p}")
        return 0
    out = run_all(quick=a.quick, workers=a.workers)
    text = json.dumps(out, ensure_ascii=False, indent=1)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(text + "\n", encoding="utf-8")
        print(f"寫入 {a.out}")
    else:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
