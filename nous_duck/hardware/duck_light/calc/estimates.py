"""鴨子燈的估算：5 V 電流、發熱、S 腳、亮度。只用標準函式庫。

    python estimates.py            # 印出 README 引用的數字
    python estimates.py --check    # 核對 README 引用的數字沒有變

全部是**估算**：模組還沒買、沒有量過。來源標記：
[官] 官方網頁　[網] 其他賣家網頁　[repo] repo 文件　[估] 自己的假設　[設計] 自己決定
"""

from __future__ import annotations

import math
import sys

# ---------------------------------------------------------------- 模組
V5 = 5.0
LED_A_MAX = 0.75  # [官] 700～750 mA 的上限
LED_LM = 200.0  # [官] 180～210 lm
LED_LM_PER_W_LIGHT = 300.0  # [估] 白光每瓦光的流明，用來扣掉變成光離開的那部分
LED_VF = 3.2  # [估] 白光 LED 在約 0.3 A 的順向電壓
SWITCH_V = 0.2  # [估] 板上電晶體導通時的壓降
BOARD_MM = (40.0, 28.0)  # 整合線給的尺寸；官方頁沒寫，只有照片比例相符
BOARD_G = 3.8  # [網] open-electronics 的同款 3 W 模組

# ---------------------------------------------------------------- 散熱
AMBIENT = 30.0  # [估] 夏天室內
H_LO, H_HI = 10.0, 15.0  # [估] W/m²K，自然對流加輻射
CP = 1.0  # [估] J/gK，FR4 與鋁大約 0.9～1.1
R_THROUGH_PCB = 1.6e-3 / (0.3 * math.pi * 0.010**2)  # [估] FR4 厚 1.6、0.3 W/mK、燈座 Ø20，沒有導熱孔
R_SINK, R_SINK_BAD = 20.0, 23.0  # [網] 25 × 25 × 10 mm 鋁散熱片公開規格 17.75～23.1 °C/W，取中間與最差
PLA_SOFT = 55.0
R_SERIES = 5.0  # [設計] 降電流：兩顆 10 Ω 並聯（歐姆）
R_SERIES_ALT = 10.0  # [設計] 量完太燙就拆掉一顆
RES_N = 2  # 幾顆並聯
RES_MM = (22.0, 8.0, 9.0)  # [網] iCShop 3 W 水泥電阻的外形
BODY_AMBIENT = 40.0  # [估] 機身裡面比室溫熱，沒量過
TARGET = 45.0  # [設計] 碰到 PLA 的地方的目標溫度

# ---------------------------------------------------------------- 5 V 預算
P05C_A = 5.0  # [repo] 商品規格，沒有規格書
PI_BOARD_A, PI_USB_MAX_A, PI_PSU_A = 0.6, 1.2, 3.0  # [官] Raspberry Pi 4 Model B
P05C_EFF = 0.85  # [repo] 假設
PI_PACK_WH = 36.0  # [repo] 兩顆 P50B

# ---------------------------------------------------------------- S 腳與線
VOH, VBE = 3.3, 0.7
AWG24_OHM_PER_M = 0.084  # 常用值


def heat(amps: float, volts_on_board: float, lm: float) -> float:
    """留在板子上的熱（W）＝電功率減掉變成光的部分。"""
    return amps * volts_on_board - lm / LED_LM_PER_W_LIGHT


def r_bare(h: float) -> float:
    return 1.0 / (h * 2 * BOARD_MM[0] * BOARD_MM[1] * 1e-6)


def parallel(*r: float) -> float:
    return 1.0 / sum(1.0 / x for x in r)


def seconds_to(rise: float, watts: float, h: float, grams: float = BOARD_G) -> float:
    """整片板子平均升溫 rise 度要幾秒；到不了就回傳無限大。燈座會比平均更快。"""
    r = r_bare(h)
    if watts * r <= rise:
        return math.inf
    return -r * grams * CP * math.log(1 - rise / (watts * r))


def with_resistor(r, vs=V5, vf=LED_VF, sw=SWITCH_V, h=(H_LO + H_HI) / 2, amb=AMBIENT, sink=R_SINK, lm_full=LED_LM) -> dict[str, float]:
    """V 線串 r 歐姆之後的電流、亮度、電阻發熱，以及裸板／加散熱片的溫度。"""
    i = (vs - vf - sw) / r
    lm = lm_full * i / LED_A_MAX
    q = heat(i, vf + sw, lm)
    board = amb + q * parallel(r_bare(h), sink)
    return {"a": i, "lm": lm, "heat_w": q, "resistor_w": i * i * r, "bare_c": amb + q * r_bare(h), "sink_board_c": board, "sink_led_c": board + q * R_THROUGH_PCB}


#: 不利條件：室溫 35 °C、散熱差、LED 電壓低、供電 5.1 V、亮度取下限
BAD = {"vs": 5.1, "vf": 2.9, "sw": 0.05, "h": H_LO, "amb": 35.0, "sink": R_SINK_BAD, "lm_full": 180.0}


def cycle_peak(on: float, off: float, watts: float) -> float:
    """亮 on 秒、休 off 秒一直重複，裸板平均溫度的最高點。燈座會更高。"""
    r = r_bare((H_LO + H_HI) / 2)
    tau = r * BOARD_G * CP
    return AMBIENT + watts * r * (1 - math.exp(-on / tau)) / (1 - math.exp(-(on + off) / tau))


def numbers() -> dict[str, float]:
    n: dict[str, float] = {}
    # 5 V
    n["typ_a"] = PI_BOARD_A + LED_A_MAX
    n["usb_full_a"] = PI_BOARD_A + PI_USB_MAX_A + LED_A_MAX
    n["max_a"] = PI_PSU_A + LED_A_MAX
    n["margin_a"] = P05C_A - n["max_a"]
    batt = V5 * LED_A_MAX / P05C_EFF
    pi = V5 * PI_BOARD_A / P05C_EFF
    n["pi_only_h"] = PI_PACK_WH / pi
    n["light_on_h"] = PI_PACK_WH / (pi + batt)
    # 發熱：直接接 5 V
    n["full_w"] = V5 * LED_A_MAX
    n["full_heat_w"] = heat(LED_A_MAX, V5, LED_LM)
    n["full_lo_c"] = AMBIENT + n["full_heat_w"] * r_bare(H_HI)
    n["full_hi_c"] = AMBIENT + n["full_heat_w"] * r_bare(H_LO)
    n["sec_to_50"] = seconds_to(50 - AMBIENT, n["full_heat_w"], (H_LO + H_HI) / 2)
    # 加散熱片（貼在板子背面，熱要先穿過 FR4）
    r_board = parallel(r_bare((H_LO + H_HI) / 2), R_SINK)
    n["r_through"] = R_THROUGH_PCB
    n["sink_board_c"] = AMBIENT + n["full_heat_w"] * r_board
    n["sink_led_c"] = n["sink_board_c"] + n["full_heat_w"] * R_THROUGH_PCB
    # 串電阻降電流，加或不加散熱片；_bad 是不利條件（BAD）
    for tag, r in (("r5", R_SERIES), ("r10", R_SERIES_ALT)):
        o = with_resistor(r)
        n |= {f"{tag}_{k}": v for k, v in o.items()}
        w = with_resistor(r, **BAD)
        n |= {f"{tag}_bad_{k}": w[k] for k in ("a", "sink_board_c", "sink_led_c")}
    n["short_a"] = V5 / R_SERIES  # 電阻後面的線短路時的電流
    n["short_w"] = V5 * V5 / R_SERIES
    n["max_with_short_a"] = PI_PSU_A + n["short_a"]
    # 電阻自己的表面溫度：外形六面散熱，忽略接腳導走的熱（偏保守）
    a, b, c = RES_MM
    area = 2 * (a * b + a * c + b * c) * 1e-6
    n["res_area_cm2"] = area * 1e4
    n["res_each_w"] = n["r5_resistor_w"] / RES_N
    n["res_short_each_w"] = n["short_w"] / RES_N
    for tag, w in (("res", n["res_each_w"]), ("res_short", n["res_short_each_w"])):
        n[f"{tag}_lo_c"], n[f"{tag}_hi_c"] = AMBIENT + w / (H_HI * area), AMBIENT + w / (H_LO * area)
    n["res_body_hi_c"] = BODY_AMBIENT + n["res_each_w"] / (H_LO * area)
    # 只靠散熱片、不降電流：要多大
    room = (TARGET - AMBIENT) / n["full_heat_w"]
    n["sink_needed_kw"] = 1 / (1 / room - 1 / r_bare((H_LO + H_HI) / 2))
    n["sink_needed_led_c"] = TARGET + n["full_heat_w"] * R_THROUGH_PCB
    # 換燈：1 W 模組放在同樣大小的板子上；10 cm 的 5 V COB 燈條（8 W/m，8 mm 寬），裸條與貼 100 × 25 mm 鋁片
    n["one_w_c"] = AMBIENT + 1.0 * 0.75 * r_bare((H_LO + H_HI) / 2)
    n["cob_bare_c"] = AMBIENT + 0.8 * 0.7 / ((H_LO + H_HI) / 2 * 2 * 0.100 * 0.008)
    n["cob_plate_c"] = AMBIENT + 0.8 * 0.7 / ((H_LO + H_HI) / 2 * 2 * 0.100 * 0.025)
    # 直接接 5 V 時，每次亮 20 秒、中間休息 off 秒，反覆很多次之後的最高板溫
    n["tau_s"] = r_bare((H_LO + H_HI) / 2) * BOARD_G * CP
    for off in (20, 60, 180):
        n[f"cycle20_{off}_c"] = cycle_peak(20, off, n["full_heat_w"])
    n["once20_c"] = cycle_peak(20, math.inf, n["full_heat_w"])
    # 亮度：把 LED 當成朗伯光源
    n["lux_1m"], n["lux_2m"] = LED_LM / math.pi, LED_LM / math.pi / 4
    # S 腳：如果 Q1 是雙極電晶體，S 的電流由 R1 決定
    for r in (100, 330, 1000):
        n[f"s_ma_r{r}"] = (VOH - VBE) / r * 1000
    # 線
    n["drop_1m_v"] = 2 * 1.0 * AWG24_OHM_PER_M * LED_A_MAX
    return n


#: README 引用的數字（四捨五入後要一致）
QUOTED = {
    "typ_a": 1.35, "usb_full_a": 2.55, "max_a": 3.75, "margin_a": 1.25, "pi_only_h": 10.2, "light_on_h": 4.5,
    "full_w": 3.75, "full_heat_w": 3.08, "full_lo_c": 122, "full_hi_c": 168, "sink_board_c": 70, "sink_led_c": 122,
    "r5_a": 0.32, "r5_lm": 85, "r5_sink_board_c": 40, "r5_sink_led_c": 54,
    "r5_bad_sink_board_c": 49, "r5_bad_sink_led_c": 65, "r10_a": 0.16, "r10_lm": 43, "r10_bare_c": 44,
    "r10_sink_board_c": 35, "r10_sink_led_c": 42, "short_a": 1.0, "short_w": 5, "max_with_short_a": 4.0,
    "sink_needed_kw": 5.6, "sink_needed_led_c": 97, "one_w_c": 57, "cob_bare_c": 58, "cob_plate_c": 39,
    "once20_c": 45, "cycle20_20_c": 89, "cycle20_60_c": 64, "cycle20_180_c": 50, "r_through": 17,
    "res_area_cm2": 8.9, "res_each_w": 0.26, "res_lo_c": 49, "res_hi_c": 59, "res_body_hi_c": 69,
    "res_short_each_w": 2.5, "res_short_lo_c": 217, "res_short_hi_c": 310,
    "lux_1m": 64, "lux_2m": 16, "s_ma_r100": 26, "s_ma_r330": 7.9, "s_ma_r1000": 2.6, "drop_1m_v": 0.13,
}


def main() -> int:
    n = numbers()
    if "--check" not in sys.argv:
        for k, v in n.items():
            print(f"{k:20s} {v:8.2f}")
        return 0
    bad = 0
    for k, q in QUOTED.items():
        digits = len(str(q).split(".")[1]) if "." in str(q) else 0
        if round(n[k], digits) != q:
            bad += 1
            print(f"不一致 {k}: README {q}，現在 {n[k]:.3f}")
    print("一致" if not bad else f"{bad} 個不一致")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
