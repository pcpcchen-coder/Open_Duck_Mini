"""兩個估算：①沒有保險絲時燈線短路會多熱、多快；②燈裝在圓頂外殼的圓肚裡會多熱。

    python short_and_belly.py           # 印出數字，只用標準函式庫
    python short_and_belly.py --check   # 核對 README §3 與 belly_option.md 引用的數字

全部是**估算**，沒有量過。沿用 `estimates.py` 的假設。來源標記：
[網] 商品頁　[I 線] 圓頂外殼的 CAD（`belly_position.py --check` 會核對這裡抄的尺寸）　[估] 自己的假設
"""

from __future__ import annotations

import math
import random
import sys

import estimates as E

BODY = E.BODY_AMBIENT  # 40 °C，電阻放在機身裡 [估]
CEMENT_G_CM3, CEMENT_CP = 2.3, 0.9  # [估] 水泥電阻的密度與比熱（J/gK）
SIGMA = 5.67e-8
BODY_WALL_M2, U_BODY = 0.117, 5.0  # 機身外形約 170 × 110 × 143 mm（量上游 STL 的外框）；穿過 PLA 殼的係數 [估]

#: 水泥電阻外形（長、寬、高 mm）[網] iCShop
SIZES = {"3 W": (22.0, 8.0, 9.0), "10 W": (48.0, 10.0, 10.0), "20 W": (60.0, 14.5, 13.5)}


def area_m2(size) -> float:
    a, b, c = size
    return 2 * (a * b + a * c + b * c) * 1e-6


def grams(size) -> float:
    return size[0] * size[1] * size[2] / 1000 * CEMENT_G_CM3


def short(size, count: int, total_ohm: float, amb: float = BODY) -> dict[str, float]:
    """燈線短路後，每顆電阻的穩定溫度（低、高）與升溫時間。"""
    w = E.V5**2 / total_ohm / count
    a = area_m2(size)
    out = {"each_w": w, "area_cm2": a * 1e4, "each_g": grams(size)}
    for tag, h in (("lo", E.H_HI), ("hi", E.H_LO)):
        r, tau = 1 / (h * a), grams(size) * CEMENT_CP / (h * a)
        out[f"{tag}_c"] = amb + w * r
        for t in (100, 200):
            x = (t - amb) / (w * r)
            out[f"{tag}_min_to_{t}"] = -tau * math.log(1 - x) / 60 if x < 1 else math.inf
    return out


def body_air_rise(watts: float) -> float:
    """機身完全不透氣時，裡面的空氣最多再熱幾度。"""
    return watts / (U_BODY * BODY_WALL_M2)


def view(size, d_mm: float = 10.0) -> float:
    """正對電阻長側面、相距 d 的一點，看到電阻的比例。"""
    x, y = size[0] / 2 / d_mm, size[2] / 2 / d_mm
    p, q = math.hypot(1, x), math.hypot(1, y)
    return 2 / math.pi * (x / p * math.atan(y / p) + y / q * math.atan(x / q))


def nearby_pla(res_c: float, size, d_mm: float = 10.0, amb: float = BODY) -> float:
    """離電阻 d mm 的 PLA，只算輻射加熱、兩面散熱時的溫度。沒有算熱氣流，正上方會更熱。"""
    q = 0.9 * SIGMA * ((res_c + 273) ** 4 - (amb + 273) ** 4) * view(size, d_mm)
    return amb + q / (2 * E.H_LO)


# ---------------------------------------------------------------- PTC
PTC_HOLD_23, PTC_TRIP_23, PTC_HOLD_40 = 0.50, 1.00, 0.41  # [網] MF-R050，搜尋結果摘要
PTC_OHM = (0.41, 1.17)  # [網] 同上


def ptc() -> dict[str, float]:
    bad = E.with_resistor(E.R_SERIES, **E.BAD)
    return {
        "normal_a": E.with_resistor(E.R_SERIES)["a"],
        "normal_worst_a": bad["a"],
        "hold_40c_a": PTC_HOLD_40,
        "short_lo_a": E.V5 / (E.R_SERIES + PTC_OHM[1]),
        "short_hi_a": E.V5 / (E.R_SERIES + PTC_OHM[0]),
        "trip_23c_a": PTC_TRIP_23,
    }


# ---------------------------------------------------------------- 圓肚
WIDTH, DEPTH, HEIGHT = 0.124, 0.055, 0.061  # [I 線] 兩側螺絲隔板之間、前壁到支撐座、z 64～125
WINDOW, CORNER = (0.032, 0.022), 0.006  # [I 線] 開窗寬、高，四角各切 6 mm，中心 z 96
WINDOW_M2 = WINDOW[0] * WINDOW[1] - 2 * CORNER**2
SLOT_M2, SLOTS_LEFT = (0.005 * 0.0311 + math.pi / 4 * 0.005**2), 4  # 斜孔 5 mm 寬、兩端中心差 22 × 22；開窗後剩 4 條
WINDOW_GAP = 0.012  # [I 線] 燈面到窗
SEAT_COVER = 0.12  # [I 線] 從後面看，燈座（列印件）擋住散熱片背面的比例
PLUG_GAP_MM, SEAT_GAP_MM, BOARD_GAP_MM, BASE_GAP_MM = 6.2, 10.7, 20.0, 18.4  # [I 線] 焊接處到圓肚、散熱片到燈座、燈板與燈珠鋁底座到前壁
PLUG_MM = (12.0, 5.0, 8.0)  # [估] 排針與焊接處：長、厚、高
H_FACE = 10.0  # [估] 殼的每一面
U_WALL = 5.0  # [估] 穿過 1.6 mm PLA 殼到外面，兩面各約 10 W/m²K 串聯
CD, RHO_CP = 0.6, 1150.0  # [估] 孔口流量係數；空氣約 35 °C
RISE_H = 0.033  # 底部開口 z 64 到上面開口中心約 z 97


def light_out(n: int = 40000) -> float:
    """理想散射光從窗出去的比例；其餘留在圓肚裡變成熱。

    前壁當成沒有厚度的平面。用實際零件算的是 belly_position.py 的 belly_out_pct，比這裡少約 3 個百分點。"""
    rng, ok = random.Random(0), 0
    for _ in range(n):
        u, p = rng.random(), 2 * math.pi * rng.random()
        s, c = math.sqrt(u), math.sqrt(1 - u)
        y, z = abs(s * math.cos(p) / c) * WINDOW_GAP, abs(s * math.sin(p) / c) * WINDOW_GAP
        ok += y < WINDOW[0] / 2 and z < WINDOW[1] / 2 and WINDOW[0] / 2 - y + WINDOW[1] / 2 - z > CORNER
    return ok / n


def air_rise(watts: float, vent_m2: float, amb: float) -> float:
    """圓肚裡的空氣平均比房間熱幾度：殼散熱＋上下開口的自然通風。"""
    wall = U_WALL * (WIDTH * HEIGHT + WIDTH * DEPTH + 2 * DEPTH * HEIGHT)  # 前壁、頂、兩側隔板
    k = RHO_CP * CD * vent_m2 * math.sqrt(2 * 9.81 * RISE_H / (amb + 273))
    lo, hi = 0.0, watts / wall
    for _ in range(60):
        m = (lo + hi) / 2
        lo, hi = (m, hi) if wall * m + k * m**1.5 < watts else (lo, m)
    return (lo + hi) / 2


def glow(hot_c: float, wall_c: float, size, d_mm: float) -> float:
    """熱的東西隔著 d mm 照到塑膠上的熱輻射（W/m²）。"""
    return 0.9 * SIGMA * ((hot_c + 273) ** 4 - (wall_c + 273) ** 4) * view(size, d_mm)


def window_edge_light(lm: float) -> float:
    """窗的上下緣內側照到的光（W/m²），假設全部被塑膠吸收。燈珠當成一點的理想散射光。"""
    d, z = WINDOW_GAP, WINDOW[1] / 2
    return lm / E.LED_LM_PER_W_LIGHT * d * d / (math.pi * (d * d + z * z) ** 2)


def belly(ohm: float, vents: float, bad: bool = False, cover: float = 0.0, out: float | None = None) -> dict[str, float]:
    """cover：散熱片有幾成完全不散熱（悲觀地看燈座的遮擋）。out：從窗出去的光，不給就用 light_out()。"""
    kw = dict(E.BAD) if bad else {"amb": E.AMBIENT, "sink": E.R_SINK}
    kw["sink"] /= 1 - cover
    o, amb = E.with_resistor(ohm, **kw), kw["amb"]
    q = o["heat_w"] + o["lm"] / E.LED_LM_PER_W_LIGHT * (1 - (light_out() if out is None else out))
    d = air_rise(q, vents, amb)
    sink_over_air = o["sink_board_c"] - amb
    top_air = d + sink_over_air  # 上升熱氣最熱也不會超過散熱片表面
    air, board, led = amb + d, o["sink_board_c"] + d, o["sink_led_c"] + d
    wall = amb + d / 2  # 前壁：裡面是圓肚的空氣，外面是室溫
    seat_ir = glow(board, air, (28.0, 0.0, 28.0), SEAT_GAP_MM)
    plug_ir = glow(board, wall, PLUG_MM, PLUG_GAP_MM) + glow(board, wall, (40.0, 0.0, 28.0), BOARD_GAP_MM)
    edge_ir = glow(board, wall, (40.0, 0.0, 28.0), BOARD_GAP_MM) + glow(led, wall, (17.7, 0.0, 17.7), BASE_GAP_MM)
    return {
        "seat_face_c": air + seat_ir / (2 * H_FACE),  # 燈座（列印件）對著散熱片的那一面
        "bar_likely_c": amb + (d + top_air) / 2,  # 橫樑與柱子整個泡在頂部的熱氣裡，沒有外面那一側可以散熱
        "plug_pla_c": wall + plug_ir / (2 * H_FACE),  # 焊接處前面的圓肚；上限是焊接處自己的溫度（取燈板）
        "edge_dark_c": wall + edge_ir / (2 * H_FACE),  # 窗的上下緣，不算光
        "edge_c": wall + (edge_ir + window_edge_light(o["lm"])) / (2 * H_FACE),  # 同上，光全部被吸收
        "a": o["a"], "lm": o["lm"], "heat_w": q, "air_c": amb + d,
        "board_c": o["sink_board_c"] + d, "led_c": o["sink_led_c"] + d,
        "top_pla_likely_c": amb + (d + top_air) / 2 / 2,  # 熱氣取空氣平均與散熱片的中間；殼內外兩面散熱相近，殼溫約在中間
        "top_pla_max_c": amb + top_air,  # 殼完全不散熱時的上限
        "standoff_pla_c": amb + d + 0.14 * sink_over_air,  # 尼龍柱：板子比空氣熱 10 °C 時接觸點約熱 1.4 °C
    }


def partial_short(ohm: float = E.R_SERIES) -> dict[str, float]:
    """沒有完全短路時，故障點自己最多發熱多少（故障點的電阻剛好等於降流電阻時最大）。取排針焊接處的大小。

    spot：熱全部只能從焊接處的表面散掉，沒有算銅線與燈板導走的熱，是上限。to_board：熱全部傳到燈板與散熱片。"""
    w = E.V5**2 / (4 * ohm)
    amb = E.AMBIENT + air_rise(w, WINDOW_M2 + SLOTS_LEFT * SLOT_M2, E.AMBIENT)
    a = area_m2(PLUG_MM)
    lo, hi = amb + w / (E.H_HI * a), amb + w / (E.H_LO * a)
    board = amb + w * E.parallel(E.r_bare((E.H_LO + E.H_HI) / 2), E.R_SINK)
    return {"w": w, "normal_w": E.V5 * E.with_resistor(ohm)["a"] - E.with_resistor(ohm)["resistor_w"], "spot_lo_c": lo, "spot_hi_c": hi, "to_board_c": board,
            "pla_lo_c": nearby_pla(lo, PLUG_MM, PLUG_GAP_MM, amb), "pla_hi_c": nearby_pla(hi, PLUG_MM, PLUG_GAP_MM, amb)}


OPTIONS = {  # 名稱：(外形, 顆數, 總電阻 Ω)
    "now": ("3 W", 2, 5.0),  # 10 Ω 3 W × 2 並聯
    "big2": ("20 W", 2, 5.0),  # 10 Ω 20 W × 2 並聯
    "big4": ("20 W", 4, 5.0),  # 5 Ω 20 W × 4，兩串兩並
}


def numbers() -> dict[str, float]:
    n: dict[str, float] = {"body_air_rise_c": body_air_rise(E.V5**2 / E.R_SERIES)}
    for k, (size, count, ohm) in OPTIONS.items():
        o, s = short(SIZES[size], count, ohm), SIZES[size]
        n[f"{k}_each_w"] = o["each_w"]
        n[f"{k}_total_g"] = o["each_g"] * count
        for tag in ("lo", "hi"):
            n[f"{k}_{tag}_c"] = o[f"{tag}_c"]
            n[f"{k}_pla10_{tag}_c"] = nearby_pla(o[f"{tag}_c"], s)
            n[f"{k}_pla20_{tag}_c"] = nearby_pla(o[f"{tag}_c"], s, 20.0)
            for t in (100, 200):
                n[f"{k}_{tag}_min_to_{t}"] = o[f"{tag}_min_to_{t}"]
        hot = BODY + n["body_air_rise_c"]  # 機身完全悶住
        n[f"{k}_stuffy_c"] = short(s, count, ohm, hot)["hi_c"]
        n[f"{k}_stuffy_pla20_c"] = nearby_pla(n[f"{k}_stuffy_c"], s, 20.0, hot)
        n[f"{k}_normal_hi_c"] = BODY + E.with_resistor(ohm)["a"] ** 2 * ohm / count / (E.H_LO * area_m2(s))
    n |= {f"ptc_{k}": v for k, v in ptc().items()}
    n |= {f"fault_{k}": v for k, v in partial_short().items()}
    window, slots = WINDOW_M2, SLOTS_LEFT * SLOT_M2
    n |= {"light_out_pct": light_out() * 100, "window_cm2": window * 1e4, "slots_cm2": slots * 1e4}
    vents = {"open": window + slots, "film": slots, "sealed": 0.0, "top6": window + slots + 6e-4}
    for ohm in (5.0, 10.0):
        for tag, v in vents.items():
            for bad in (False, True):
                for k, x in belly(ohm, v, bad).items():
                    n[f"belly_r{ohm:.0f}_{tag}{'_bad' if bad else ''}_{k}"] = x
    for bad in (False, True):  # 悲觀：散熱片被燈座擋住的那一塊完全不散熱
        n |= {f"belly_cover{'_bad' if bad else ''}_{k}": x for k, x in belly(5.0, window + slots, bad, SEAT_COVER).items()}
    return n


#: README §3 與 belly_option.md 引用的數字（四捨五入後要一樣）
QUOTED = {
    "now_each_w": 2.5, "now_lo_c": 227, "now_hi_c": 320,
    "now_lo_min_to_100": 1.6, "now_hi_min_to_100": 1.5, "now_lo_min_to_200": 8, "now_hi_min_to_200": 5,
    "now_pla10_lo_c": 86, "now_pla10_hi_c": 140, "now_pla20_lo_c": 57, "now_pla20_hi_c": 77,
    "big2_lo_c": 84, "big2_hi_c": 107, "big2_pla20_lo_c": 45, "big2_pla20_hi_c": 48, "big2_total_g": 54, "big2_stuffy_pla20_c": 58,
    "big4_lo_c": 62, "big4_hi_c": 73, "big4_pla20_lo_c": 42, "big4_pla20_hi_c": 44, "big4_total_g": 108, "big4_stuffy_pla20_c": 52,
    "body_air_rise_c": 9, "ptc_short_lo_a": 0.81, "ptc_short_hi_a": 0.92, "ptc_normal_worst_a": 0.43,
    "belly_r5_open_a": 0.32, "belly_r5_open_air_c": 35, "belly_r5_open_board_c": 45, "belly_r5_open_led_c": 58.6,
    "belly_r5_open_seat_face_c": 37, "belly_r5_open_standoff_pla_c": 36, "belly_r5_open_bar_likely_c": 40, "belly_r5_open_top_pla_likely_c": 35, "belly_r5_open_top_pla_max_c": 45,
    "belly_r5_open_plug_pla_c": 36, "belly_r5_open_edge_dark_c": 36, "belly_r5_open_edge_c": 45.4,
    "belly_r5_open_bad_a": 0.43, "belly_r5_open_bad_air_c": 40, "belly_r5_open_bad_board_c": 54, "belly_r5_open_bad_led_c": 70,
    "belly_r5_open_bad_seat_face_c": 43, "belly_r5_open_bad_standoff_pla_c": 42, "belly_r5_open_bad_bar_likely_c": 47, "belly_r5_open_bad_top_pla_likely_c": 41, "belly_r5_open_bad_top_pla_max_c": 54,
    "belly_r5_open_bad_plug_pla_c": 43, "belly_r5_open_bad_edge_dark_c": 43, "belly_r5_open_bad_edge_c": 54,
    "belly_cover_board_c": 45.8, "belly_cover_led_c": 59.5, "belly_cover_bad_board_c": 55.5, "belly_cover_bad_led_c": 71.2,
    "belly_r5_film_led_c": 59.8, "belly_r5_film_edge_c": 46.1, "belly_r5_sealed_board_c": 49, "belly_r5_sealed_led_c": 63, "belly_r5_sealed_bad_board_c": 59, "belly_r5_sealed_bad_led_c": 75, "belly_r5_top6_led_c": 58.0,
    "belly_r10_open_led_c": 45, "belly_r10_open_board_c": 38, "belly_r10_open_edge_c": 38, "belly_r10_open_lm": 43, "belly_r10_open_bad_led_c": 53, "belly_r10_open_bad_board_c": 45, "belly_r10_open_bad_edge_c": 45,
    "light_out_pct": 57, "window_cm2": 6.3, "slots_cm2": 7.0,
    "fault_w": 1.25, "fault_normal_w": 1.09, "fault_to_board_c": 52, "fault_spot_lo_c": 249, "fault_spot_hi_c": 355, "fault_pla_lo_c": 107, "fault_pla_hi_c": 196,
}


def main() -> int:
    n = numbers()
    if "--check" in sys.argv:
        bad = 0
        for k, q in QUOTED.items():
            digits = len(str(q).split(".")[1]) if isinstance(q, float) else 0
            if round(n[k], digits) != q:
                bad += 1
                print(f"不一致：{k} 計算 {n[k]:.3f}，文件寫 {q}")
        print("一致" if not bad else f"{bad} 個不一致")
        return bool(bad)
    for k, v in n.items():
        print(f"{k:42s} {v:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
