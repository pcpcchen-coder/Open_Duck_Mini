#!/usr/bin/env python3
"""履帶底盤可行性評估的名目推算（只用標準函式庫）。

給 `nous_duck/hardware/tracks/README.md` 用的數字來源。**全部是推算，不是量測**：
沒有做過履帶、沒有上實機、沒有模擬。輸入分三類，每個常數旁邊都標了：

- repo：從本 repo 讀到的（上游 `robot.xml`、驗證紀錄、battery_budget）
- web：上網查到的規格（附網址與查詢日期）
- 估計：作者自己假設的設計值或係數

用法：

    python3 -I nous_duck/tools/tracks_feasibility.py          # 輸出 Markdown 表格
    python3 -I nous_duck/tools/tracks_feasibility.py --check  # 只跑內建檢查

站姿高度與質心是用 mujoco 4.0.1 對上游 `robot.xml` 在 `home` 姿勢做正向運動學
算出來的（見驗證紀錄 tracks-feasibility-2026-12-07.md §1），這裡寫成常數；
`--check` 會重新從 `robot.xml` 讀各 body 的質量，確認腿與上半身的拆分沒變。
"""

from __future__ import annotations

import argparse
import math
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

G = 9.81
REPO = Path(__file__).resolve().parents[2]
ROBOT_XML = REPO / "mini_bdx/robots/open_duck_mini_v2/robot.xml"

# ---------------------------------------------------------------- repo：質量
#: 上游 robot.xml 各 body 質量（kg），--check 會重新讀檔核對。
MODEL_TOTAL_KG = 2.0615
#: 一條腿＝hip_roll_assembly 以下（髖 roll 舵機座、髖 pitch、膝、踝、腳），兩條合計。
#: 髖 yaw 舵機裝在軀幹裡（trunk_assembly），不算在腿裡。
MODEL_LEGS_KG = 0.8271
#: 軀幹（trunk_assembly，含 3 顆舵機：2 顆髖 yaw、1 顆 neck_pitch）＋頭頸（neck_pitch_assembly 以下）。
MODEL_UPPER_KG = 1.2345
#: 實秤整隻（含兩顆 21700），walk-weekend-sim-2026-12-04.md §11.6。
MEASURED_TOTAL_KG = 2.560
#: 新頭殼設計 v0 的頭組估計 660 g，比上游頭組 353 g 重 307 g（hardware/head_shell §、neck_ribs）。
NEW_HEAD_EXTRA_KG = 0.307

# ------------------------------------------------- repo：站姿幾何（mujoco FK）
#: 以下都是「離地高度（m）」：上游 home 姿勢，地面＝腳底最低點。
STAND_TRUNK_BOTTOM_M = 0.1317   # 軀幹最低點（body_middle_bottom、body_front 下緣）
STAND_UPPER_COM_M = 0.2717      # 上半身（軀幹＋頭頸，上游質量）質心高度
STAND_TRUNK_COM_M = 0.2053      # 軀幹（不含頭頸）質心高度
STAND_HEAD_COM_M = 0.3582       # 頭頸（neck_pitch_assembly 以下）質心高度
STAND_WHOLE_COM_M = 0.2072      # 整隻（上游質量）質心高度
STAND_EYE_M = 0.360             # 頭前緣最前點的高度（約眼睛、鏡頭的位置）
STAND_HIP_YAW_M = 0.2127        # 髖 yaw 軸與腿的接合面高度
#: 雙腳支撐：腳底板 101.9 × 40.7 mm（print/foot_bottom_tpu.stl 外框），
#: 兩腳中心距約 163 mm（walk-weekend-sim §11.6）。
FOOT_LEN_M = 0.1019
FOOT_WID_M = 0.0407
FOOT_GAUGE_M = 0.163

# ---------------------------------------------------- 估計：履帶底盤設計值
@dataclass(frozen=True)
class Chassis:
    key: str
    label: str
    trunk_bottom_m: float   # 軀幹最低點離地
    chassis_com_m: float    # 底盤自身質心離地
    chassis_kg: float       # 底盤質量（骨盆座＋兩組履帶模組＋馬達＋驅動）


#: 底盤質量拆法（估計）：骨盆座 0.12 kg；每組模組 0.22 kg（框 0.09、三個輪 0.04、
#: 履帶 0.06、軸承軸螺絲 0.03）× 2；馬達 STS3215 0.055 kg × 2（S）或
#: 37 mm 直流減速馬達含編碼器約 0.17 kg × 2＋驅動板 0.01（D）。
CHASSIS_S_KG = 0.12 + 0.22 * 2 + 0.055 * 2
CHASSIS_D_KG = 0.12 + 0.22 * 2 + 0.17 * 2 + 0.01

CHASSIS = (
    Chassis("keep", "保持現在高度（三角形履帶，驅動輪在上）", STAND_TRUNK_BOTTOM_M, 0.07, CHASSIS_S_KG),
    Chassis("dock15", "降 15 mm（充電座 V 形座可調範圍內）", STAND_TRUNK_BOTTOM_M - 0.015, 0.065, CHASSIS_S_KG),
    Chassis("low", "降低到軀幹底離地 70 mm（平履帶）", 0.070, 0.04, CHASSIS_S_KG),
)


@dataclass(frozen=True)
class Upper:
    key: str
    label: str
    kg: float
    com_above_trunk_bottom_m: float


def upper_scenarios() -> tuple[Upper, ...]:
    """上半身（拿掉腿）的質量與質心，三種情境。

    實秤 2560 g 比上游模型多 0.4985 kg，但沒有分部位秤，不知道多出來的在哪：
    A＝全部在軀幹質心高度（21700、Pi 4、觸點板等）；
    B＝全部在頭頸質心高度（最壞，頭很重）；
    C＝B 再換成新頭殼（頭再 +307 g，質心取頭頸質心高度 +30 mm，估計）。
    假設實際的腿和模型一樣重（腿沒秤過，這是最大的不確定之一）。
    """
    extra = MEASURED_TOTAL_KG - MODEL_TOTAL_KG
    base_kg = MODEL_UPPER_KG
    base_rel = STAND_UPPER_COM_M - STAND_TRUNK_BOTTOM_M
    trunk_rel = STAND_TRUNK_COM_M - STAND_TRUNK_BOTTOM_M
    head_rel = STAND_HEAD_COM_M - STAND_TRUNK_BOTTOM_M

    def mix(*parts: tuple[float, float]) -> tuple[float, float]:
        m = sum(p[0] for p in parts)
        return m, sum(p[0] * p[1] for p in parts) / m

    a = mix((base_kg, base_rel), (extra, trunk_rel))
    b = mix((base_kg, base_rel), (extra, head_rel))
    c = mix((base_kg, base_rel), (extra, head_rel), (NEW_HEAD_EXTRA_KG, head_rel + 0.03))
    return (
        Upper("A", "多出的重量在軀幹", *a),
        Upper("B", "多出的重量在頭（最壞）", *b),
        Upper("C", "B＋新頭殼 660 g", *c),
    )


def com_height(ch: Chassis, up: Upper) -> tuple[float, float]:
    m = up.kg + ch.chassis_kg
    h = (up.kg * (ch.trunk_bottom_m + up.com_above_trunk_bottom_m) + ch.chassis_kg * ch.chassis_com_m) / m
    return m, h


def tip_deg(half_base_m: float, h_m: float) -> float:
    return math.degrees(math.atan2(half_base_m, h_m))


def base_for_tip(angle_deg: float, h_m: float) -> float:
    """要達到某個靜態翻倒角，支撐長度（全長）至少多少。"""
    return 2 * h_m * math.tan(math.radians(angle_deg))


# ------------------------------------------------------- 估計：設計參數
#: 履帶接地長度 L、兩條履帶中心距 B（示意設計）。軀幹寬 110 mm（上游 STL），
#: 履帶寬 30 mm、離軀幹 5 mm → B ≈ 2 × (55 + 5 + 15) = 150 mm；取 160 mm。
#: 現在兩腳外緣總寬約 250 mm（robot.xml 站姿），B 最多可以放到約 220 mm。
DESIGN_L_M = 0.16
DESIGN_B_M = 0.16
TRACK_W_M = 0.030
#: CoM 前後位置的不確定（頭點頭、多出的重量位置不明），估計 ±20 mm。
COM_X_UNCERT_M = 0.020

#: 驅動計算
DESIGN_MASS_KG = 2.7           # 取整往上，涵蓋情境 A、B；C 另外列
SPROCKET_R_M = 0.025           # 驅動輪節圓半徑（Ø50），估計
C_RR = 0.10                    # 小型塑膠／TPU 履帶在硬地板的滾動阻力係數，估計（偏保守）
MU_LAT = 0.7                   # 原地轉時履帶側向摩擦係數（TPU 對木地板／磁磚），估計，未量
MU_TRACTION = 0.7              # 縱向抓地，估計
ETA_TRACK = 0.7                # 履帶＋鏈輪效率，估計
SLOPE_DEG = 10.0               # 要爬的坡（門檻斜板），估計；家裡實際要問使用者
ACCEL = 0.5                    # m/s²，起步加速度
V_NOM = 0.30                   # m/s，名目速度
V_MAX = 0.50                   # m/s，上限
DECEL_LIMIT = 1.0              # m/s²，韌體限制的減速度（建議值）

# ------------------------------------------- web：STS3215-C001（7.4 V、1:345）
#: 19.5 kg·cm 失速扭力、空載 0.192 s/60°（約 52 rpm）、失速電流 2.5 A、
#: 額定負載 5 kg·cm、額定電流 0.65 A。來源（2026-12-07 查）：
#: https://docs.waveshare.com/ST3215_Servo 、https://www.dfrobot.com/product-2961.html
STS_STALL_NM = 19.5 * G / 100
STS_NOLOAD_RPM = 52.0
STS_STALL_A = 2.5
STS_RATED_NM = 5.0 * G / 100
STS_IDLE_A = 0.18              # 空載電流，估計（規格表未查到）

# ---------------------------------------------- repo＋估計：電力
#: 2S Molicel INR21700-P50B：每顆 5000 mAh、標稱 3.6 V（ADR-0012 §、使用者確認型號；
#: 規格以原廠 datasheet 為準，沒有量）。可用比例沿用 battery_budget.py 的 85%（假設）。
BATTERY_WH = 2 * 3.6 * 5.0
USABLE = 0.85
#: 雙足的功率沿用 battery_budget.py 的假設值（都沒量過）：走路 18 W、站立 10 W；
#: 其中 Pi 4 開鏡頭與導航約 5 W（同一份假設）。
BIPED_WALK_W = 18.0
BIPED_STAND_W = 10.0
BIPED_SPEED = 0.10             # battery_budget 的有效速度假設
PI_AND_SENSORS_W = 5.0
HEAD_SERVOS_W = 1.0            # 頭頸 4 顆舵機保持＋小動作，估計
MOTOR_EFF = 0.5                # 小馬達（含減速）效率，估計
DRIVE_IDLE_W = 1.0             # 兩顆驅動馬達／舵機在行進中的空轉損耗，估計

#: 兩組尺寸：示意 v0（擠在軀幹兩側、和現在的腳差不多大）與建議尺寸（§2.1 情境 B 約 25°）。
DESIGNS = (
    ("v0", "示意 v0", DESIGN_L_M, DESIGN_B_M),
    ("rec", "建議尺寸", 0.24, 0.21),
)


def drive_forces(mass_kg: float, L: float, B: float) -> dict[str, float]:
    """每一側履帶需要的牽引力（N）。"""
    W = mass_kg * G
    roll = C_RR * W / 2
    # 原地轉（滑移轉向）：Wong《Theory of Ground Vehicles》均勻接地壓力的阻力矩 μWL/4，
    # 由兩側履帶力差產生 → 每側 μWL/(4B)，再加滾動阻力。
    turn = MU_LAT * W * L / (4 * B) + roll
    slope = (W * (math.sin(math.radians(SLOPE_DEG)) + C_RR * math.cos(math.radians(SLOPE_DEG))) + mass_kg * ACCEL) / 2
    traction = MU_TRACTION * W / 2  # 過門檻最壞：用到滑動為止
    return {"cruise": roll, "turn": turn, "slope": slope, "traction": traction}


def sprocket_torque(force_n: float, r: float = SPROCKET_R_M) -> float:
    return force_n * r / ETA_TRACK


def sts_operating(t_sprocket: float, step_up: float) -> tuple[float, float, float]:
    """STS3215 經增速比 step_up（驅動輪轉速＝舵機 × step_up）帶動驅動輪。

    直線轉速—扭力：n = n0 × (1 − T/Ts)。回傳（舵機扭力 N·m、驅動輪 rpm、電流 A）。
    """
    t_servo = t_sprocket * step_up
    frac = t_servo / STS_STALL_NM
    rpm = max(0.0, STS_NOLOAD_RPM * (1 - frac)) * step_up
    amps = STS_IDLE_A + (STS_STALL_A - STS_IDLE_A) * min(frac, 1.0)
    return t_servo, rpm, amps


def rpm_to_speed(rpm: float, r: float = SPROCKET_R_M) -> float:
    return rpm * 2 * math.pi / 60 * r


def tracked_power(mass_kg: float, v: float, turn_share: float, L: float = DESIGN_L_M, B: float = DESIGN_B_M) -> float:
    """行進時的總電功率（W）：Pi＋頭＋兩側驅動。turn_share＝時間裡原地轉的比例。"""
    f = drive_forces(mass_kg, L, B)
    straight_mech = 2 * f["cruise"] * v / ETA_TRACK
    turn_mech = 2 * f["turn"] * 0.15 / ETA_TRACK  # 原地轉時履帶線速度約 0.15 m/s（估計）
    mech = (1 - turn_share) * straight_mech + turn_share * turn_mech
    return PI_AND_SENSORS_W + HEAD_SERVOS_W + mech / MOTOR_EFF + DRIVE_IDLE_W


# ------------------------------------------------------------------ 報表
def md_table(header: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(out)


def report() -> str:
    ups = upper_scenarios()
    s: list[str] = []

    s.append("## 1. 質量與質心高度\n")
    legs_ratio = MODEL_LEGS_KG / MODEL_TOTAL_KG
    s.append(f"- 上游模型：整隻 {MODEL_TOTAL_KG:.3f} kg，兩條腿 {MODEL_LEGS_KG:.3f} kg（{legs_ratio:.0%}），上半身 {MODEL_UPPER_KG:.3f} kg。")
    s.append(f"- 實秤 {MEASURED_TOTAL_KG:.3f} kg − 腿 {MODEL_LEGS_KG:.3f} kg（假設實際的腿和模型一樣重）＝上半身約 {MEASURED_TOTAL_KG - MODEL_LEGS_KG:.3f} kg。")
    s.append(f"- 底盤估計：用 STS3215 當驅動 {CHASSIS_S_KG:.2f} kg；用 37 mm 直流減速馬達 {CHASSIS_D_KG:.2f} kg。")
    s.append(f"- 雙足站姿整隻質心離地 {STAND_WHOLE_COM_M * 1000:.0f} mm（上游質量）。\n")
    rows = []
    for ch in CHASSIS:
        for up in ups:
            m, h = com_height(ch, up)
            rows.append([ch.label, f"{up.key}：{up.label}", f"{m:.2f}", f"{h * 1000:.0f}"])
    s.append(md_table(["底盤高度", "上半身情境", "整機 kg（STS3215 底盤）", "質心離地 mm"], rows))

    s.append("\n## 2. 靜態翻倒角\n")
    s.append("翻倒邊取履帶中線（偏保守；硬地板上實際翻倒邊在履帶外緣，再多半個履帶寬 15 mm）。")
    s.append(f"前後的「最差」再扣掉質心前後位置不確定 ±{COM_X_UNCERT_M * 1000:.0f} mm（頭點頭、多出的重量位置不明）。\n")
    for _, dlabel, L, B in DESIGNS:
        s.append(f"**{dlabel}**：履帶接地長 L = {L * 1000:.0f} mm、兩條履帶中心距 B = {B * 1000:.0f} mm。\n")
        rows = []
        for ch in CHASSIS:
            for up in ups:
                _, h = com_height(ch, up)
                fa = tip_deg(L / 2, h)
                fa_w = tip_deg(L / 2 - COM_X_UNCERT_M, h)
                lat = tip_deg(B / 2, h)
                a_tip = G * (L / 2 - COM_X_UNCERT_M) / h
                rows.append([ch.key, up.key, f"{h * 1000:.0f}", f"{fa:.1f}°", f"{fa_w:.1f}°", f"{lat:.1f}°", f"{a_tip:.1f}"])
        s.append(md_table(["底盤", "情境", "質心 mm", "前後", "前後（最差）", "左右", "急停會翻的減速度 m/s²（最差）"], rows))
        s.append("")
    # 雙足對照
    h_b = STAND_WHOLE_COM_M
    s.append("")
    s.append(f"雙足對照（站著不動、質心在腳正上方的理想情況）：前後 {tip_deg(FOOT_LEN_M / 2, h_b):.1f}°、"
             f"左右 {tip_deg((FOOT_GAUGE_M + FOOT_WID_M) / 2, h_b):.1f}°（腳長 {FOOT_LEN_M * 1000:.0f} mm、兩腳外緣 {(FOOT_GAUGE_M + FOOT_WID_M) * 1000:.0f} mm、質心 {h_b * 1000:.0f} mm）。")
    s.append(f"摩擦能提供的最大減速度約 μg = {MU_TRACTION * G:.1f} m/s²，比上表「急停會翻的減速度」大，所以急停**不限減速度就可能往前翻**；韌體要限制減速度（建議 {DECEL_LIMIT} m/s²，上表的數字就是這時的安全係數）。\n")

    s.append("### 2.1 要達到某個翻倒角，L 與 B 至少多少（mm）\n")
    rows = []
    for ch in CHASSIS:
        for up in ups:
            _, h = com_height(ch, up)
            r = [ch.key, up.key]
            for ang in (20, 25, 30):
                r.append(f"{base_for_tip(ang, h) * 1000 + 2 * COM_X_UNCERT_M * 1000:.0f} / {base_for_tip(ang, h) * 1000:.0f}")
            rows.append(r)
    s.append(md_table(["底盤", "情境", "20°：L / B", "25°：L / B", "30°：L / B"], rows))
    s.append("\nL 欄已加上前後質心不確定 2 × 20 mm；B 欄是履帶中心距。")

    s.append("\n### 2.2 過門檻時機身前後傾多少（情境 B）\n")
    rows = []
    for step_mm in (10, 15, 20, 30):
        cells = [f"{step_mm}"]
        for _, _, L, _ in DESIGNS:
            pitch = math.degrees(math.asin(step_mm / 1000 / L))
            cells.append(f"{pitch:.1f}°")
            for ch in (CHASSIS[0], CHASSIS[2]):
                _, h = com_height(ch, ups[1])
                cells.append(f"{tip_deg(L / 2 - COM_X_UNCERT_M, h) - pitch:.1f}°")
        rows.append(cells)
    hdr = ["門檻 mm"]
    for _, dlabel, L, _ in DESIGNS:
        hdr += [f"{dlabel} 傾角（L={L * 1000:.0f}）", f"{dlabel} 剩下餘裕 keep", f"{dlabel} 剩下餘裕 low"]
    s.append(md_table(hdr, rows))
    s.append("\n傾角＝asin(門檻高 ÷ 接地長)，履帶一端在門檻上、一端在地上的最大傾角；沒算爬上去那一瞬間的加速度。")

    s.append("\n## 3. 驅動需要的扭力與速度（每一側）\n")
    s.append(f"設計質量 {DESIGN_MASS_KG} kg、驅動輪節圓半徑 {SPROCKET_R_M * 1000:.0f} mm、滾動阻力係數 {C_RR}、原地轉側向摩擦 {MU_LAT}、"
             f"履帶效率 {ETA_TRACK}、坡 {SLOPE_DEG:.0f}°、加速度 {ACCEL} m/s²（全部是估計）。\n")
    rows = []
    for _, dlabel, L, B in DESIGNS:
        for mass in (DESIGN_MASS_KG, 3.0):
            f = drive_forces(mass, L, B)
            for k, lab in (("cruise", "平地等速"), ("turn", "原地轉"), ("slope", f"爬 {SLOPE_DEG:.0f}° 坡＋加速"), ("traction", "抓地極限（過門檻最壞）")):
                rows.append([dlabel, f"{mass}", lab, f"{f[k]:.2f}", f"{sprocket_torque(f[k]):.3f}"])
    s.append(md_table(["尺寸", "質量 kg", "情況", "每側牽引力 N", "驅動輪扭力 N·m"], rows))
    s.append("")
    s.append("算式：滾動 = c·W/2；原地轉 = μ·W·L/(4B) + c·W/2（Wong 的均勻接地壓力模型）；"
             "爬坡 = [W(sinθ + c·cosθ) + m·a]/2；抓地極限 = μ·W/2；扭力 = 力 × r ÷ η。")
    for v in (V_NOM, V_MAX):
        rpm = v / SPROCKET_R_M * 60 / (2 * math.pi)
        s.append(f"- {v} m/s → 驅動輪 {rpm:.0f} rpm。")
    s.append("- 原地轉的牽引力比平地大 4～5 倍，是驅動的設計點；L/B 越大越難轉（L/B 從 1.0 到 1.4，原地轉的力多 40%）。")

    s.append("\n### 3.1 STS3215 改輪模式（不加齒輪或加增速齒輪）\n")
    s.append(f"規格（web）：失速 {STS_STALL_NM:.2f} N·m、空載 {STS_NOLOAD_RPM:.0f} rpm、失速電流 {STS_STALL_A} A、額定 {STS_RATED_NM:.2f} N·m（7.4 V）。"
             "用直線轉速—扭力近似。\n")
    rec = DESIGNS[1]
    s.append(f"用{rec[1]}（L {rec[2] * 1000:.0f}、B {rec[3] * 1000:.0f} mm）、{DESIGN_MASS_KG} kg。\n")
    rows = []
    f = drive_forces(DESIGN_MASS_KG, rec[2], rec[3])
    for k in (1.0, 2.0, 3.0, 4.0):
        for case in ("cruise", "turn"):
            ts, rpm, amps = sts_operating(sprocket_torque(f[case]), k)
            rows.append([f"×{k:g}", "平地等速" if case == "cruise" else "原地轉", f"{ts:.2f}", f"{ts / STS_STALL_NM:.0%}",
                         "超過" if ts > STS_RATED_NM else "內", f"{rpm:.0f}", f"{rpm_to_speed(rpm):.2f}", f"{amps:.2f}"])
    s.append(md_table(["增速（驅動輪轉速 ÷ 舵機）", "情況", "舵機扭力 N·m", "占失速", "額定 0.49 N·m", "驅動輪 rpm", "速度 m/s", "每顆電流 A（估）"], rows))
    s.append("\n不加齒輪就能推得動（原地轉只用到失速的一成多），但速度和現在的步態差不多（約 0.13 m/s）；要 0.3 m/s 得加 1:3～1:4 增速齒輪，原地轉時會超過額定扭力。")

    s.append("\n### 3.2 直流減速馬達的需求規格\n")
    t_peak = sprocket_torque(f["traction"])
    t_turn = sprocket_torque(f["turn"])
    rpm_nom = V_NOM / SPROCKET_R_M * 60 / (2 * math.pi)
    s.append(f"- 在 7.4 V（2S）下：轉 {t_turn:.2f} N·m 時還有 ≥ {rpm_nom:.0f} rpm；失速 ≥ {2 * t_peak:.2f} N·m（抓地極限 × 2 倍餘裕）。")
    s.append("- 12 V 標稱的馬達接 2S 時，轉速大約只剩 7.4/12 ≈ 62%，扭力也會下降；要照賣家的規格表換算，不能直接用 12 V 的數字。")

    s.append("\n## 4. 電力與續航\n")
    usable = BATTERY_WH * USABLE
    s.append(f"電池 2S 21700 P50B：{BATTERY_WH:.0f} Wh 標稱，可用 {USABLE:.0%} → {usable:.1f} Wh。雙足功率沿用 battery_budget 的假設（沒量過）。\n")
    rows = []
    rows.append(["雙足走路", f"{BIPED_WALK_W:.1f}", f"{usable / BIPED_WALK_W:.1f}", f"{BIPED_SPEED}", f"{BIPED_WALK_W / BIPED_SPEED:.0f}"])
    rows.append(["雙足站著", f"{BIPED_STAND_W:.1f}", f"{usable / BIPED_STAND_W:.1f}", "—", "—"])
    for share in (0.0, 0.3):
        p = tracked_power(DESIGN_MASS_KG, V_NOM, share, DESIGNS[1][2], DESIGNS[1][3])
        rows.append([f"履帶行進（{V_NOM} m/s，原地轉占 {share:.0%}）", f"{p:.1f}", f"{usable / p:.1f}", f"{V_NOM}", f"{p / V_NOM:.0f}"])
    idle = PI_AND_SENSORS_W + HEAD_SERVOS_W
    rows.append(["履帶停著（底盤不出力）", f"{idle:.1f}", f"{usable / idle:.1f}", "—", "—"])
    s.append(md_table(["狀態", "功率 W", "續航 h", "速度 m/s", "每公尺耗能 J"], rows))
    p_t = tracked_power(DESIGN_MASS_KG, V_NOM, 0.3, DESIGNS[1][2], DESIGNS[1][3])
    s.append(f"\n行進續航比：{(usable / p_t) / (usable / BIPED_WALK_W):.1f} 倍；待機續航比：{(usable / idle) / (usable / BIPED_STAND_W):.1f} 倍；"
             f"每公尺耗能約雙足的 {(p_t / V_NOM) / (BIPED_WALK_W / BIPED_SPEED):.0%}。")
    return "\n".join(s)


# ------------------------------------------------------------------ 檢查
def read_xml_masses() -> dict[str, float]:
    root = ET.parse(ROBOT_XML).getroot()
    out: dict[str, float] = {}

    def subtree_mass(b: ET.Element) -> float:
        own = b.find("inertial")
        m = float(own.get("mass")) if own is not None else 0.0
        return m + sum(subtree_mass(c) for c in b.findall("body"))

    for b in root.iter("body"):
        out[b.get("name")] = subtree_mass(b)
    return out


def run_checks() -> list[str]:
    errs: list[str] = []
    m = read_xml_masses()
    total = m["base"]
    legs = m["hip_roll_assembly"] + m["hip_roll_assembly_2"]
    head = m["neck_pitch_assembly"]
    if abs(total - MODEL_TOTAL_KG) > 5e-4:
        errs.append(f"robot.xml 總質量 {total:.4f} ≠ {MODEL_TOTAL_KG}")
    if abs(legs - MODEL_LEGS_KG) > 5e-4:
        errs.append(f"robot.xml 兩腿 {legs:.4f} ≠ {MODEL_LEGS_KG}")
    if abs((total - legs) - MODEL_UPPER_KG) > 5e-4:
        errs.append(f"robot.xml 上半身 {total - legs:.4f} ≠ {MODEL_UPPER_KG}")
    if not 0.53 < head < 0.54:
        errs.append(f"robot.xml 頭頸 {head:.4f} 不在 0.53～0.54")
    # 上半身質心＝軀幹與頭頸的加權（FK 常數彼此一致）
    trunk_kg = MODEL_UPPER_KG - head
    mix = (trunk_kg * STAND_TRUNK_COM_M + head * STAND_HEAD_COM_M) / MODEL_UPPER_KG
    if abs(mix - STAND_UPPER_COM_M) > 0.002:
        errs.append(f"上半身質心 {mix:.4f} 和常數 {STAND_UPPER_COM_M} 不一致")
    # 情境排序：B 比 A 高、C 比 B 高
    ups = upper_scenarios()
    if not ups[0].com_above_trunk_bottom_m < ups[1].com_above_trunk_bottom_m < ups[2].com_above_trunk_bottom_m:
        errs.append("情境質心高度排序不對")
    if abs(ups[0].kg - (MEASURED_TOTAL_KG - MODEL_LEGS_KG)) > 1e-3:
        errs.append("情境 A 的上半身質量不是實秤減腿")
    # 翻倒角：基底越寬越穩、質心越高越不穩
    if not tip_deg(0.1, 0.2) > tip_deg(0.08, 0.2) > tip_deg(0.08, 0.25):
        errs.append("翻倒角單調性錯誤")
    if abs(base_for_tip(math.degrees(math.atan2(0.08, 0.2)), 0.2) - 0.16) > 1e-9:
        errs.append("base_for_tip 和 tip_deg 不互逆")
    # 原地轉公式：L/B 加倍，轉向項加倍
    f1 = drive_forces(2.7, 0.16, 0.16)
    f2 = drive_forces(2.7, 0.32, 0.16)
    if abs((f2["turn"] - f2["cruise"]) - 2 * (f1["turn"] - f1["cruise"])) > 1e-9:
        errs.append("原地轉力和 L 不成正比")
    # STS3215：空載 52 rpm、Ø50 → 約 0.136 m/s
    if abs(rpm_to_speed(52) - 0.1361) > 5e-4:
        errs.append("rpm_to_speed 錯")
    _, rpm0, _ = sts_operating(0.0, 1.0)
    if rpm0 != STS_NOLOAD_RPM:
        errs.append("sts_operating 空載轉速錯")
    _, rpm_s, amps_s = sts_operating(STS_STALL_NM, 1.0)
    if rpm_s != 0.0 or abs(amps_s - STS_STALL_A) > 1e-9:
        errs.append("sts_operating 失速點錯")
    # 電池：2 × 3.6 × 5 = 36 Wh
    if abs(BATTERY_WH - 36.0) > 1e-9:
        errs.append("電池 Wh 錯")
    # 底盤和腿差不多重（評估裡的論點）
    if not 0.6 < CHASSIS_S_KG / MODEL_LEGS_KG < 1.2:
        errs.append("STS3215 底盤質量和腿的比例超出 0.6～1.2，要回頭改文件")
    return errs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="只跑內建檢查")
    a = ap.parse_args(argv)
    errs = run_checks()
    if errs:
        for e in errs:
            print("FAIL:", e, file=sys.stderr)
        return 1
    if a.check:
        print("tracks_feasibility: checks passed")
        return 0
    print(report())
    return 0


if __name__ == "__main__":
    sys.exit(main())
