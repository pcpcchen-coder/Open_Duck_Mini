"""產生履帶測試車的 STL 與摘要（parts.json）。

    cd nous_duck/hardware/tracks/cad
    python -m tracks_cad            # 輸出到 ../stl/

摘要裡的重量、質心與翻倒角都是**估計**：零件重量用「外殼 1.2 mm＋15 % 填充」估，
鴨子用上游模型的質心，再把整隻的重量換成實秤的 2.715 kg（2026-12-11 兩台秤；假設質心位置不變）。
拆腿版的鴨子＝實秤減掉上游模型裡拆掉那段的重量（假設腿的實際重量和模型一樣）；
`legless.mass_scenarios` 另外列出「腿也比模型重」「多出來的重量在頭上」兩種情況。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import params as P
from .belly import saddle_top
from .duck import load_duck
from .geom import to_trimesh
from .parts import (
    KITS,
    Part,
    build_all,
    hip_axis_z,
    hip_foot_holes,
    idler_bearings_z,
    idler_bolt_protrusion,
    mid_spacer_length,
    saddle_top_z,
    spacer_length,
)

OUT_DIR = Path(__file__).resolve().parents[2] / "stl"
SHELL_T = 1.2
INFILL = 0.15
#: 實秤的整隻鴨子（含電池）。2026-12-11 A 線用兩台秤各秤一隻腳：右 1370 g＋左 1345 g＝2715 g。
#: 之前（2026-11）一台秤的 2.56 kg 少 155 g，還沒釐清是秤不同還是新頭殼較重。上游模型是 2.06 kg。
DUCK_REAL_KG = 2.715
DUCK_REAL_KG_PREV = 2.56
G = 9.81


def est_grams(m, density: float) -> float:
    vol = m.volume()
    shell = min(vol, m.surface_area() * SHELL_T)
    return (shell + max(0.0, vol - shell) * INFILL) / 1000 * density


def _density(material: str) -> float:
    return P.TPU_DENSITY if material.startswith("TPU") else P.PLA_DENSITY


@dataclass
class BuildResult:
    parts: list[Part]
    summary: dict


def cart_mass_and_com(parts: list[Part], kit: str = "sit") -> tuple[float, np.ndarray]:
    """車（不含鴨子）的估計重量（g）與質心（mm）。kit：坐車版 "sit" 或拆腿版 "legless"。"""
    total, moment = 0.0, np.zeros(3)
    for p in parts:
        if p.kit not in KITS[kit]:
            continue
        g_each = est_grams(p.solid, _density(p.material))
        for m in p.placed():
            x0, y0, z0, x1, y1, z1 = m.bounding_box()
            c = np.array([(x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2])
            total += g_each
            moment += g_each * c
    # 兩顆舵機（在輸出軸附近）、五金（大約平均分布在車架中心）
    for s in (1, -1):
        sc = np.array([P.X_DRIVE + (P.SERVO_SHAFT_TO_FRONT - P.SERVO_SHAFT_TO_REAR) / 2, s * (P.SERVO_TOP_Y - P.SERVO_T / 2), P.WHEEL_Z])
        total += P.SERVO_G
        moment += P.SERVO_G * sc
    hw_c = np.array([(P.X_DRIVE + P.X_IDLER) / 2, 0.0, P.CHASSIS_Z0])
    total += P.HARDWARE_G
    moment += P.HARDWARE_G * hw_c
    return total, moment / total


def stability(duck_kg: float, duck_com: np.ndarray, cart_g: float, cart_com: np.ndarray) -> dict:
    m_d, m_c = duck_kg, cart_g / 1000
    com = (m_d * duck_com + m_c * cart_com) / (m_d + m_c)
    h = com[2]
    front = P.X_IDLER - com[0]
    rear = com[0] - P.X_DRIVE
    side = P.BELT_Y1 - abs(com[1])
    side_c = P.TRACK_YC - abs(com[1])
    deg = lambda d: round(math.degrees(math.atan2(d, h)), 1)  # noqa: E731
    return {
        "total_kg": round(m_d + m_c, 2),
        "com_mm": [round(v, 1) for v in com],
        "tip_front_deg": deg(front),
        "tip_rear_deg": deg(rear),
        "tip_side_deg_outer_edge": deg(side),
        "tip_side_deg_track_center": deg(side_c),
        "decel_to_tip_forward_m_s2": round(G * front / h, 1),
        "accel_to_tip_backward_m_s2": round(G * rear / h, 1),
    }


#: 鴨子質心前後位置的不確定度（實秤比模型多約 0.65 kg，不知道在哪；電池在後面）。
SEAT_COM_DX = 20.0


def seat_stability(duck_com: np.ndarray) -> dict:
    """鴨子在支撐座上會不會自己翻下來（不是整車翻倒），**不算魔鬼氈的拉力**。

    支點是支撐座頂面的邊（加上魔鬼氈厚度，就是肚子碰到的地方）。角度＝質心到支點的水平距離／垂直距離；
    加速度＝g × 水平／垂直（車往前加速時鴨子往後倒，往前急停時往前倒）。
    """
    xn, yn, T = saddle_top()
    zc = lambda i, j: float(T[i, j]) + P.VELCRO_T  # noqa: E731
    jc = int(np.argmin(np.abs(yn - duck_com[1])))
    ic = int(np.argmin(np.abs(xn - duck_com[0])))
    out = {}
    for name, dx, dz in (
        ("rear", duck_com[0] - xn[0], duck_com[2] - zc(0, jc)),
        ("front", xn[-1] - duck_com[0], duck_com[2] - zc(-1, jc)),
        ("side", yn[-1] - abs(duck_com[1]), duck_com[2] - max(zc(ic, 0), zc(ic, -1))),
    ):
        out[f"{name}_margin_mm"] = round(dx, 1)
        out[f"{name}_height_above_pivot_mm"] = round(dz, 1)
        out[f"{name}_tip_deg"] = round(math.degrees(math.atan2(dx, dz)), 1)
        out[f"{name}_tip_accel_m_s2"] = round(G * dx / dz, 1)
    # 質心前後偏 SEAT_COM_DX 的最壞情況
    for name, dx, dz in (
        ("rear", duck_com[0] - SEAT_COM_DX - xn[0], duck_com[2] - zc(0, jc)),
        ("front", xn[-1] - duck_com[0] - SEAT_COM_DX, duck_com[2] - zc(-1, jc)),
    ):
        out[f"{name}_tip_deg_com_shift_{SEAT_COM_DX:.0f}mm"] = round(math.degrees(math.atan2(dx, dz)), 1)
    out["note"] = "不算魔鬼氈的拉力；質心用上游模型（實秤比模型多的約 0.65 kg 位置不明）。支撐面 x {:.0f}～{:.0f}、|y| ≤ {:.0f}".format(
        xn[0], xn[-1], yn[-1]
    )
    return out


def legless_mass_scenarios(duck, cart_g: float, cart_com: np.ndarray) -> dict:
    """拆腿版鴨子重量與質心不確定時，整車翻倒角的範圍（都是估計）。

    - legs_as_model：腿的實際重量和模型一樣（主估計）。
    - legs_scaled：整隻（含腿）都比模型重同一個比例，拆掉的腿也跟著重。
    - prev_scale：用舊的一台秤 2.56 kg。
    - extra_in_head：兩次秤重差的 155 g 全部在頭上（例如新頭殼），質心最高的情況。
    """
    full_model_kg = duck.mass_kg + duck.removed_kg
    com0 = duck.com + np.array([0, 0, P.LEGLESS_LIFT])
    head = duck.head_com + np.array([0, 0, P.LEGLESS_LIFT])
    extra = DUCK_REAL_KG - DUCK_REAL_KG_PREV
    base = DUCK_REAL_KG_PREV - duck.removed_kg
    cases = {
        "legs_as_model": (DUCK_REAL_KG - duck.removed_kg, com0),
        "legs_scaled": (DUCK_REAL_KG * duck.mass_kg / full_model_kg, com0),
        "prev_scale": (DUCK_REAL_KG_PREV - duck.removed_kg, com0),
        "extra_in_head": (DUCK_REAL_KG - duck.removed_kg, (base * com0 + extra * head) / (base + extra)),
    }
    out = {}
    for name, (kg, com) in cases.items():
        st = stability(kg, com, cart_g, cart_com)
        out[name] = {"duck_kg": round(kg, 3), "duck_com_mm": [round(v, 1) for v in com], **st}
    out["head_com_mm_on_cart"] = [round(v, 1) for v in head]
    out["note"] = "都是估計：腿的實際重量、多出來的重量在哪裡都沒量。拆腿時秤拆下來的腿與拆腿後的鴨子就能收斂"
    return out


def legless_summary(parts: list[Part]) -> dict:
    """拆腿版（同一台車，換 saddle_legless＋兩個 hip_bracket）的估計。"""
    duck = load_duck(legless=True)
    duck_kg = DUCK_REAL_KG - duck.removed_kg
    duck_com = duck.com + np.array([0, 0, P.LEGLESS_LIFT])
    cart_g, cart_com = cart_mass_and_com(parts, "legless")
    left_axis = duck.hip_roll_axes[0][0]
    return {
        "status": "設計 v0：拆掉髖 pitch 以下，骨盆架鎖在髖 roll 舵盤上；已印好裝上（使用者 2026-12-19 自述）；導輪、長槽填塊、舵機座與蓋子是現行版（使用者 2026-12-27 自述），其他件沒有逐件問；都沒有照片核對、沒有重新量測。2026-12-19 起在木地板短距離跑過（docs/adr/ADR-0027 §1、docs/validation/nav-firstrun-line-2026-12-20.md）；強度、溫升、磨損、實際重量沒有測",
        "lift_mm": P.LEGLESS_LIFT,
        "camera_raise_mm": P.LEGLESS_LIFT,
        "saddle_top_z_mm": round(saddle_top_z(legless=True), 1),
        "saddle_top_z_rear_mm": round(float(saddle_top(legless=True)[2].max()), 1),
        "hip_roll_axis_left_mm": [round(float(v), 2) for v in left_axis],
        "hip_bracket_axis_z_mm": round(hip_axis_z(), 2),
        "hip_foot_screws_left_mm": [[round(x, 2), round(y, 2)] for x, y in hip_foot_holes()],
        "removed": "上游 left/right_roll_to_pitch 以下：髖 pitch、膝、踝三顆舵機與腳（每邊）",
        "freed_servos": "6 顆（ID 12、13、14、22、23、24），其中 2 顆可以改成履帶驅動（ID 40、41）",
        "kept_servos": "髖 yaw、髖 roll（ID 10、11、20、21）留在鴨子上，拆腿版要關扭力",
        "mass_estimate": {
            "removed_model_kg": round(duck.removed_kg, 3),
            "duck_model_kg": round(duck.mass_kg, 3),
            "duck_real_kg": round(duck_kg, 2),
            "duck_com_mm_on_cart": [round(v, 1) for v in duck_com],
            "cart_g": round(cart_g, 0),
            "cart_com_mm": [round(v, 1) for v in cart_com],
            "assumptions": f"鴨子＝實秤 {DUCK_REAL_KG} kg 減掉模型裡拆掉的重量（假設腿的實際重量和模型一樣）；"
            f"質心用模型（實秤比模型多的 {DUCK_REAL_KG - duck.mass_kg - duck.removed_kg:.2f} kg 位置不明）",
        },
        "stability_estimate": stability(duck_kg, duck_com, cart_g, cart_com),
        "mass_scenarios": legless_mass_scenarios(duck, cart_g, cart_com),
        "hardware_extra": [
            "骨盆架鎖舵盤：沿用原本鎖 left/right_roll_to_pitch 的螺絲（每邊 8 顆，主動、被動舵盤各 4 顆）",
            f"M3 熱熔螺母 × 4、M3 × {P.HIP_FOOT_SCREW_L:g} 螺絲 × 4（骨盆架的腳鎖支撐座頂面，由上往下，每邊 2 顆）",
        ],
    }


def build() -> BuildResult:
    parts = build_all()
    duck = load_duck()
    entries = []
    for p in parts:
        pm = p.printable()
        bb = pm.bounding_box()
        entries.append(
            {
                "file": f"{p.key}.stl",
                "material": p.material,
                "qty": p.qty,
                "print_size_mm": [round(bb[3] - bb[0], 1), round(bb[4] - bb[1], 1), round(bb[5] - bb[2], 1)],
                "solid_volume_cm3": round(pm.volume() / 1000, 1),
                "estimated_g_each": round(est_grams(pm, _density(p.material)), 0),
                "orientation": p.note,
                "kit": {"common": "共用", "sit": "坐車版", "legless": "拆腿版"}[p.kit],
            }
        )
    cart_g, cart_com = cart_mass_and_com(parts)
    duck_com_lifted = duck.com + np.array([0, 0, P.LIFT])
    width = 2 * P.WHEEL_Y1
    rear = P.X_DRIVE - (P.R_P + P.BELT_T / 2)
    front = P.X_IDLER + P.IDLER_ADJUST + (P.R_P + P.BELT_T / 2)
    summary = {
        "generated_by": "nous_duck/hardware/tracks/cad (python -m tracks_cad)",
        "frame": "車座標：x 前、y 左、z 上，mm；z = 0 地板，x = y = 0 鴨子軀幹位置。STL 是列印方向（置中、底面 z = 0）",
        "status": "設計 v0：鴨子坐在車上（不拆腳）的履帶測試車；坐車版 2026-12-12 已放棄，沒有組起來、沒有實機。和拆腿版共用的零件現況見 legless.status。舵機與舵盤尺寸只用上游模型核對過，沒有量實物",
        "parts": entries,
        "layout": {
            "lift_mm": P.LIFT,
            "saddle_top_z_mm": round(saddle_top_z(), 1),
            "saddle_top_z_rear_mm": round(float(saddle_top()[2].max()), 1),
            "saddle_xy_mm": [P.SADDLE_X0, P.SADDLE_X1, P.SADDLE_HALF_W],
            "velcro_t_mm_assumed": P.VELCRO_T,
            "wheel_center_z_mm": round(P.WHEEL_Z, 2),
            "pitch_radius_mm": round(P.R_P, 3),
            "x_drive_mm": P.X_DRIVE,
            "x_idler_mm": [P.X_IDLER - P.IDLER_ADJUST, P.X_IDLER, P.X_IDLER + P.IDLER_ADJUST],
            "center_distance_mm": P.CENTER_DIST,
            "belt_teeth": round(P.belt_teeth(), 3),
            "belt_width_mm": P.BELT_W,
            "track_center_y_mm": round(P.TRACK_YC, 2),
            "track_gauge_B_mm": round(2 * P.TRACK_YC, 1),
            "overall_width_mm": round(width, 1),
            "overall_length_mm": round(front - rear, 1),
            "rear_x_mm": round(rear, 1),
            "idler_spacer_mm": round(spacer_length(), 1),
            "idler_mid_spacer_mm": round(mid_spacer_length(), 1),
            "idler_bearings_z_local_mm": [[round(v, 1) for v in b] for b in idler_bearings_z()],
            "idler_bolt_protrusion_mm": round(idler_bolt_protrusion(), 2),
        },
        "dock": {
            "contact_face_x_mm": round(duck.dock_face_x, 1),
            "plinth_front_x_mm": round(duck.dock_face_x - P.DOCK_PLINTH_BEHIND, 1),
            "rear_gap_to_plinth_at_hard_stop_mm": round(rear - (duck.dock_face_x - P.DOCK_PLINTH_BEHIND + P.DOCK_HARD_STOP), 1),
            "side_gap_to_arms_mm": round(P.DOCK_ARM_INNER_Y - width / 2, 1),
            "camera_raise_mm": P.LIFT,
        },
        "mass_estimate": {
            "duck_model_kg": round(duck.mass_kg, 3),
            "duck_real_kg": DUCK_REAL_KG,
            "duck_com_mm_on_cart": [round(v, 1) for v in duck_com_lifted],
            "cart_g": round(cart_g, 0),
            "cart_com_mm": [round(v, 1) for v in cart_com],
            "assumptions": f"舵機 {P.SERVO_G:.0f} g × 2（規格）、五金 {P.HARDWARE_G:.0f} g；列印件用外殼 1.2 mm＋15 % 填充估",
        },
        "stability_estimate": stability(DUCK_REAL_KG, duck_com_lifted, cart_g, cart_com),
        "seat_stability_estimate": seat_stability(duck_com_lifted),
        "hardware": [
            "STS3215 × 2（ID 40 左、41 右，輪模式）",
            "舵盤螺絲 × 8（鏈輪鎖舵盤）：孔照上游夾板 Ø3.2＋Ø6.5 沉頭；拆腿版沿用膝、踝夾板拆下來的那些，坐車版用舵機附的",
            "624ZZ 軸承 × 4（每個導輪 2 顆：內側那顆從靠車身那面、外側那顆從外側面壓到中間的肩）、M4 × 45 螺栓 × 2、M4 防鬆螺帽 × 2",
            "M3 熱熔螺母 × 10（擱板 4、支撐座底 6；2026-12-16 斜插版起舵機座頂不用熱熔螺母，#227 要 8 個）",
            f"M3 × {P.CLAMP_SCREW_L:g} × 4（後梁夾緊，每邊 2 顆；也是舵機蓋唯一的螺絲）、M3 × {P.SADDLE_SCREW_L:g} × 6（支撐座）；"
            "舵機蓋外緣的舌片斜插進舵機座出軸那面擋板的溝，不用 M3 × 8（2026-12-16 採用斜插版；#227 要 8 顆）",
            "背膠魔鬼氈約 145 × 72 mm（貼滿支撐座頂面）一組",
        ],
        "estimate_note": "重量、質心、翻倒角都是估計；列印重量以切片軟體為準，整車重心要實秤",
        "legless": legless_summary(parts),
    }
    return BuildResult(parts, summary)


def write_outputs(result: BuildResult, out_dir: Path = OUT_DIR) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for p in result.parts:
        path = out_dir / f"{p.key}.stl"
        to_trimesh(p.printable()).export(path)
        written.append(path)
    # 長槽填塊（2026-12-18 採用）其他張緊位置的一整組：x 73～79 各一對，不是組裝零件，另外輸出
    from .parts import build_slot_filler_set  # noqa: PLC0415

    path = out_dir / "idler_slot_fillers_set.stl"
    to_trimesh(build_slot_filler_set()).export(path)
    written.append(path)
    js = out_dir / "parts.json"
    js.write_text(json.dumps(result.summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    written.append(js)
    from .viewer_export import export, write  # noqa: PLC0415  舵機控制台拆腿履帶版的 3D 擺放資料

    written.append(write(out_dir, export(result.parts)))
    return written


def main() -> None:
    for p in write_outputs(build()):
        print(p)


if __name__ == "__main__":
    main()
