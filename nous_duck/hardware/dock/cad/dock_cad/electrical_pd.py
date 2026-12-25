"""PD 15 V 版充電座電路的數字（ADR-0038，設計 v1，**還沒做出來、沒有量測**）。

和 5 V 版（`electrical.py`）分開放，5 V 版保留備查。接線見 `../../wiring/pd15-v1.md`，
測試 `tests/test_electrical_pd.py`。單位：伏特、歐姆、安培、法拉、秒。

偵測電路和 5 V 版不同：從 XIAO 的 3.3 V 經 R1、D4 送到頂針，ADC 量的是 **D4 前面**（SENSE）。
頂針升到 15 V 時 D4 截止，SENSE 停在 3.3 V，15 V 進不了 XIAO。
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import product

R_TOL = 0.01
TOL = (1 - R_TOL, 1 + R_TOL)
ADC_VREF = 3.3

# ---- 電源 ----
V_BUS_NOM = 15.0
I_BUS_MAX = 3.0  # 45 W 充電器的 15 V 檔
PD_FIXED = (5.0, 9.0, 12.0, 15.0, 20.0)
PD_TOL = 0.05  # 固定電壓 ±5%

# 送電前先量電源電壓：不是 15 V 就不送電
R_BUS_TOP = 150_000.0  # R8
R_BUS_BOT = 22_000.0  # R9
BUS_WINDOW = (13.5, 16.5)  # 韌體換算成電源電壓之後的允許範圍

# ---- 偵測鴨子 ----
V_3V3 = (3.20, 3.40)  # XIAO 3V3 腳（假設 ±3%）
R_DET = 1_500.0  # R1
R_ID_NEW = 1_500.0  # 鴨子側新識別電阻（15 V 版），要用 0.5 W
R_BLEED = 47_000.0  # R10：頂針＋ → GND，鴨子離開後把殘餘電壓放掉
R_ID_OLD = 10_000.0  # 5 V 版設計的識別電阻
VF_D4 = (0.15, 0.40)  # BAT54，約 0.1～2 mA
VF_ID = (0.50, 0.75)  # 1N4148，約 0.1～1 mA
VF_TVS_FWD = (0.60, 0.85)
I_LEAK = (0.0, 200e-6)  # 偵測時充電板可能吃掉的電流，假設值，要量
SENSE_WINDOW = (1.50, 2.40)  # 穩定 300 ms 才送電

# ---- 高側開關 Q1（P-MOSFET，AO4407A）----
R_G_TOP = 22_000.0  # R4：電源 → 控制點
R_G_BOT = 10_000.0  # R5：控制點 → Q2 集極
C_MILLER = 220e-9  # C4：閘極 → 汲極，讓輸出慢慢升
VF_D5 = 0.7
VCE_SAT = 0.2
VGS_PLATEAU = 3.0  # 估計，依規格書
VGS_ABS_MAX = 25.0
C_LOAD = 200e-6  # 鴨子側兩塊充電板的輸入電容，假設值

# ---- 負載與保護 ----
I_TRIP = 3.2
CHARGER_EFF = 0.90  # 假設值
CHARGE_A = 2.0
V_PACK_MAX = 8.4
CAP_AH = 5.0
PI_DRAW_A = 0.46  # hardware/wiring/README.md §5.2，推算值
TVS_STANDOFF, TVS_CLAMP = 16.0, 26.0  # SMBJ16A（單向）
CHARGER_VIN_MAX = 28.0  # 對充電板的要求
WALL_EFF = 0.87  # PD 充電器效率，假設值

DROP_BUDGET_OHM = {
    "PD 取電板＋接頭": 0.030,
    "PTC 自恢復保險絲": 0.050,
    "P-MOSFET AO4407A": 0.015,
    "INA219 分流電阻 0.01 Ω": 0.010,
    "20 AWG 線，來回約 0.5 m": 0.017,
    "彈簧頂針＋黃銅片（每極 2 支並聯，兩極）": 0.050,
}


def bus_divider(v: float, kt: float = 1.0, kb: float = 1.0) -> float:
    rt, rb = R_BUS_TOP * kt, R_BUS_BOT * kb
    return v * rb / (rt + rb)


def bus_reading(v_nom: float) -> tuple[float, float]:
    """電源在某個 PD 檔位時，韌體算出的電源電壓範圍（含 ±5% 電源、1% 電阻、2% ADC 參考）。"""
    r = [
        bus_divider(v_nom * (1 + s), kt, kb) * (1 + a) / bus_divider(1.0)
        for s, kt, kb, a in product((-PD_TOL, PD_TOL), TOL, TOL, (-0.02, 0.02))
    ]
    return min(r), max(r)


@dataclass
class SenseRange:
    case: str
    lo: float
    hi: float


def _sense(case: str, vs: float, kr: float, vd: float, vf: float, kid: float, il: float) -> float:
    r1 = R_DET * kr
    if case == "short":
        return vd
    if case == "reversed":  # 鴨子側單向 TVS 順向導通
        return vd + vf
    # 節點方程式：(vs - s)/r1 = (s - vd)/R_BLEED + (s - vd - vf)/rid + il
    g1, gb = 1 / r1, 1 / R_BLEED
    if case == "open":
        return (vs * g1 + vd * gb) / (g1 + gb)
    gid = 1 / ({"duck": R_ID_NEW, "old_duck": R_ID_OLD}[case] * kid)
    return (vs * g1 + vd * gb + (vd + vf) * gid - il) / (g1 + gb + gid)


def sense_range(case: str) -> SenseRange:
    vfs = VF_TVS_FWD if case == "reversed" else VF_ID
    v = [_sense(case, *c) for c in product(V_3V3, TOL, VF_D4, vfs, TOL, I_LEAK)]
    return SenseRange(case, min(v), max(v))


def i_short_when_off() -> float:
    """沒送電時把兩極短路的最大電流。"""
    return (V_3V3[1] - VF_D4[0]) / (R_DET * TOL[0])


def id_resistor_power(v: float = V_BUS_NOM * (1 + PD_TOL)) -> float:
    return (v - VF_ID[0]) ** 2 / (R_ID_NEW * TOL[0])


def gate_vgs_on(vbus: float) -> float:
    return -((vbus - VCE_SAT) * R_G_TOP / (R_G_TOP + R_G_BOT) - VF_D5)


def soft_start() -> tuple[float, float, float]:
    """（輸出上升 V/s、升到 15 V 要幾秒、對 C_LOAD 充電的電流）。"""
    i_g = (V_BUS_NOM - VGS_PLATEAU - VF_D5 - VCE_SAT) / R_G_BOT - (VGS_PLATEAU + VF_D5) / R_G_TOP
    slope = i_g / C_MILLER
    return slope, V_BUS_NOM / slope, slope * C_LOAD


def drop_at(i: float) -> float:
    return i * sum(DROP_BUDGET_OHM.values())


def bus_current(packs: int = 2, amps: float = CHARGE_A) -> float:
    """充電板輸入端的電流；電壓已扣掉充電座到觸片的壓降。"""
    p = packs * amps * V_PACK_MAX / CHARGER_EFF
    i = p / V_BUS_NOM
    for _ in range(20):
        i = p / (V_BUS_NOM - drop_at(i))
    return i


def wall_watts(packs: int = 2) -> float:
    return bus_current(packs) * V_BUS_NOM / WALL_EFF


def cc_hours(amps: float, draw: float = 0.0) -> float:
    return CAP_AH / (amps - draw)


def main() -> None:
    for c in ("open", "old_duck", "duck", "reversed", "short"):
        r = sense_range(c)
        print(f"{c:9s} SENSE {r.lo:.2f}～{r.hi:.2f} V")
    print("送電窗", SENSE_WINDOW)
    for v in PD_FIXED:
        lo, hi = bus_reading(v)
        print(f"PD {v:4.0f} V → 韌體算出 {lo:5.2f}～{hi:5.2f} V；A1 腳最高 {bus_divider(v * 1.05, 1 - R_TOL, 1 + R_TOL):.2f} V")
    print("短路電流 mA", round(i_short_when_off() * 1e3, 2), "識別電阻 W", round(id_resistor_power(), 3))
    print("Vgs 15.75 V / 21 V", round(gate_vgs_on(15.75), 1), round(gate_vgs_on(21), 1))
    s, t, i = soft_start()
    print(f"緩啟動 {s / 1000:.1f} V/ms、{t * 1e3:.1f} ms、湧浪 {i:.2f} A")
    for n in (1, 2):
        print(n, "組：電流", round(bus_current(n), 2), "A、壓降", round(drop_at(bus_current(n)), 2), "V、牆上", round(wall_watts(n), 1), "W")
    print("定電流段小時：舵機", round(cc_hours(CHARGE_A), 2), "Pi", round(cc_hours(CHARGE_A, PI_DRAW_A), 2))


if __name__ == "__main__":
    main()
