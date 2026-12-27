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
LED_VF_FULL, LED_VF_HALF = 3.4, 3.2  # [估] 白光 LED 在約 0.7 A、0.35 A 的順向電壓
SWITCH_V = 0.2  # [估] 板上電晶體導通時的壓降
BOARD_MM = (40.0, 28.0)  # 整合線給的尺寸；官方頁沒寫，只有照片比例相符
BOARD_G = 3.8  # [網] open-electronics 的同款 3 W 模組

# ---------------------------------------------------------------- 散熱
AMBIENT = 30.0  # [估] 夏天室內
H_LO, H_HI = 10.0, 15.0  # [估] W/m²K，自然對流加輻射
CP = 1.0  # [估] J/gK，FR4 與鋁大約 0.9～1.1
R_THROUGH_PCB = 1.6e-3 / (0.3 * math.pi * 0.010**2)  # [估] FR4 厚 1.6、0.3 W/mK、燈座 Ø20，沒有導熱孔
R_SINK = 20.0  # [估] 25 × 25 × 10 mm 鋁散熱片，自然對流
PLA_SOFT = 55.0
R_SERIES = 4.7  # [設計] 降電流用的串聯電阻（歐姆）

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
    half_heat = heat(LED_A_MAX / 2, V5, LED_LM / 2)
    n["half_lo_c"] = AMBIENT + half_heat * r_bare(H_HI)
    n["half_hi_c"] = AMBIENT + half_heat * r_bare(H_LO)
    n["sec_to_50"] = seconds_to(50 - AMBIENT, n["full_heat_w"], (H_LO + H_HI) / 2)
    n["q1_w_if_full"] = (V5 - LED_VF_FULL) * LED_A_MAX
    # 加散熱片（貼在板子背面，熱要先穿過 FR4）
    r_board = parallel(r_bare((H_LO + H_HI) / 2), R_SINK)
    n["r_through"] = R_THROUGH_PCB
    n["sink_board_c"] = AMBIENT + n["full_heat_w"] * r_board
    n["sink_led_c"] = n["sink_board_c"] + n["full_heat_w"] * R_THROUGH_PCB
    # 串電阻降電流，再加散熱片
    i = (V5 - LED_VF_HALF - SWITCH_V) / R_SERIES
    lm = LED_LM * i / LED_A_MAX
    q = heat(i, LED_VF_HALF + SWITCH_V, lm)
    n["res_a"], n["res_lm"], n["res_heat_w"] = i, lm, q
    n["res_resistor_w"] = i * i * R_SERIES
    n["res_bare_c"] = AMBIENT + q * r_bare((H_LO + H_HI) / 2)
    n["res_sink_board_c"] = AMBIENT + q * r_board
    n["res_sink_led_c"] = n["res_sink_board_c"] + q * R_THROUGH_PCB
    # 亮度：把 LED 當成朗伯光源
    n["lux_1m"], n["lux_2m"] = LED_LM / math.pi, LED_LM / math.pi / 4
    # S 腳：如果 Q1 是雙極電晶體，S 的電流由 R1 決定
    for r in (100, 330, 1000):
        n[f"s_ma_r{r}"] = (VOH - VBE) / r * 1000
    n["s_series_clamp_ma"] = (V5 - VOH - 0.6) / 1000 * 1000  # S 誤碰 5 V、串 1 kΩ 時進 GPIO 的電流
    # 線
    n["drop_1m_v"] = 2 * 1.0 * AWG24_OHM_PER_M * LED_A_MAX
    return n


#: README 引用的數字（四捨五入後要一致）
QUOTED = {
    "typ_a": 1.35, "usb_full_a": 2.55, "max_a": 3.75, "margin_a": 1.25, "pi_only_h": 10.2, "light_on_h": 4.5,
    "full_lo_c": 122, "full_hi_c": 168, "half_lo_c": 76, "half_hi_c": 99,
    "sec_to_50": 27, "sink_board_c": 70, "sink_led_c": 122,
    "res_a": 0.34, "res_lm": 91, "res_resistor_w": 0.54, "res_bare_c": 61,
    "res_sink_board_c": 41, "res_sink_led_c": 55, "lux_1m": 64, "lux_2m": 16,
    "s_ma_r100": 26, "s_ma_r330": 7.9, "s_ma_r1000": 2.6, "drop_1m_v": 0.13,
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
