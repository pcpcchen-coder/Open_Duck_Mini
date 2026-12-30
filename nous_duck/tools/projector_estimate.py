#!/usr/bin/env python3
"""投影機的耗電與地面畫面推算（ADR-0040）。只用標準函式庫，沒有任何量測。

    python3 -I nous_duck/tools/projector_estimate.py
    python3 -I nous_duck/tools/projector_estimate.py --watt 12 --hold 60 --check

投影機吃多少電**不知道**（賣場沒寫電壓與電流），所以用一排假設的瓦數掃過去；量到之後用 `--watt` 算一次。
電池與 Pi 的數字取自 hardware/wiring/README.md §5、ADR-0012 §3.3；幾何取自 dome_shell/projector（估計值）。
"""
from __future__ import annotations

import argparse
import math

PACK_WH = 2 * 3.6 * 5.0  # 2S P50B 標稱（36 Wh）
USABLE = 0.85  # [假設] 可用比例，同 battery-budget-2026-11-26
IDLE_W = 10.0  # [假設] 站著的整機耗電，ADR-0012 §3.3，沒量過
EFF = 0.85  # [假設] 降壓或升壓的效率，同 wiring §5.2
PI_W = 5.0 * 0.6  # Pi 4 官方典型值，不含周邊
SPIN_A = 0.48  # 原地轉每側電流的推算值（tracks-options-2026-12-11），沒量過
SERVO_V = 7.4
SWEEP_W = (5.0, 10.0, 15.0, 20.0)
LOW_V = 6.6  # duckd 拒絕新動作的電壓
RES = (0.05, 0.10, 0.20)  # [假設] 電池＋保護板＋線的總電阻，沒量過

LENS_H, TILT_DEG, THROW, SHORT = 0.1913, 35.0, 1.4, 0.75  # 鏡頭離地、俯角、投射比（長邊）、短邊÷長邊，都是估計


def battery_w(load_w: float) -> float:
    return load_w / EFF


def amps(load_w: float, volt: float) -> float:
    return battery_w(load_w) / volt


def show_wh(watt: float, warmup_s: float, hold_s: float) -> float:
    return battery_w(watt) * (warmup_s + hold_s) / 3600


def runtime_h(extra_w: float = 0.0) -> float:
    return PACK_WH * USABLE / (IDLE_W + (battery_w(extra_w) if extra_w else 0.0))


def ground() -> dict[str, float]:
    """光錐打到地面的梯形：近端、遠端離鏡頭的水平距離與寬度（公尺）。"""
    half = math.atan(0.5 / THROW)
    out = {"axis": LENS_H / math.sin(math.radians(TILT_DEG))}
    for name, a in (("near", math.radians(TILT_DEG) + half), ("far", math.radians(TILT_DEG) - half)):
        slant = LENS_H / math.sin(a)
        out[name] = LENS_H / math.tan(a)
        out[f"{name}_slant"] = slant
        out[f"{name}_width"] = slant * math.cos(half) * SHORT / THROW
    out["length"] = out["far"] - out["near"]
    out["ratio"] = out["near_width"] / out["far_width"]
    return out


def check() -> None:
    g = ground()
    # 對 dome_shell/projector/README.md §1 的既有數字
    assert abs(g["axis"] - 0.333) < 0.001 and abs(g["near_width"] - 0.118) < 0.001 and abs(g["far_width"] - 0.365) < 0.002
    assert abs(g["length"] - 0.561) < 0.003 and abs(g["near_slant"] - 0.234) < 0.001 and abs(g["far_slant"] - 0.723) < 0.003
    assert abs(battery_w(PI_W) - 3.53) < 0.01  # wiring §5.2 第 3 項
    assert abs(show_wh(10, 0, 3600) - 10 / EFF) < 1e-9
    assert runtime_h(10) < runtime_h()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--watt", type=float, action="append", help="投影機的瓦數（量到之後填；可以給好幾個）")
    p.add_argument("--warmup", type=float, default=10.0, help="暖機秒數（假設 10）")
    p.add_argument("--hold", type=float, default=60.0, help="停留秒數（預設 60）")
    p.add_argument("--check", action="store_true")
    a = p.parse_args()
    check()
    if a.check:
        print("projector_estimate: checks passed")
        return
    watts = a.watt or SWEEP_W
    print(f"電池 {PACK_WH:.0f} Wh（可用 {PACK_WH * USABLE:.1f}）；不投影時約 {runtime_h():.1f} 小時（整機 {IDLE_W:.0f} W，假設）")
    print(f"投一次＝暖機 {a.warmup:.0f} s ＋停留 {a.hold:.0f} s\n")
    print("投影機  電池端   7.4V電流  6.6V電流  投一次     占可用   一直投可撐")
    for w in watts:
        e = show_wh(w, a.warmup, a.hold)
        print(f"{w:4.0f} W  {battery_w(w):5.1f} W  {amps(w, 7.4):5.2f} A   {amps(w, LOW_V):5.2f} A   {e:5.2f} Wh  {e / (PACK_WH * USABLE) * 100:5.1f}%   {runtime_h(w):4.1f} 小時")
    print("\n電壓多掉多少（電池 6.6 V 時；電阻是假設）")
    print("投影機  " + "  ".join(f"{r * 1000:3.0f} mΩ" for r in RES))
    for w in watts:
        print(f"{w:4.0f} W  " + "  ".join(f"{amps(w, LOW_V) * r:5.2f} V" for r in RES))
    pi, spin = amps(PI_W, SERVO_V), 2 * SPIN_A
    print(f"\n7.4 V 時的電流：Pi 約 {pi:.2f} A、原地轉兩側約 {spin:.2f} A（都是推算），加投影機：")
    for w in watts:
        print(f"{w:4.0f} W  合計約 {pi + spin + amps(w, SERVO_V):.2f} A（投影機占 {amps(w, SERVO_V) / (pi + spin + amps(w, SERVO_V)) * 100:.0f}%）")
    g = ground()
    print(f"\n地面畫面：近端寬 {g['near_width'] * 1000:.0f} mm、遠端寬 {g['far_width'] * 1000:.0f} mm、長 {g['length'] * 1000:.0f} mm；近遠寬度比 {g['ratio']:.2f}")
    print(f"修成長方形後約 {g['near_width'] * 1000:.0f} × {g['length'] * 1000:.0f} mm（長寬比 {g['length'] / g['near_width']:.1f}）")
    for n in (6, 8, 10):
        print(f"  橫著一行 {n} 個中文字：每字約 {g['near_width'] * 1000 / n:.0f} mm")


if __name__ == "__main__":
    main()
