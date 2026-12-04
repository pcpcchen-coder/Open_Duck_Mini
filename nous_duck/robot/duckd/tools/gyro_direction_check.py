"""走路前提第 1 項：陀螺儀的方向（軸向、正負號、單位）。使用者拿著鴨子照提示轉，約 1 分鐘。

    cd ~/duck/Open_Duck_Mini_Runtime/scripts && ~/duck/runtime-venv/bin/python ~/duck/duckd/tools/gyro_direction_check.py

- **只讀 IMU（I2C），不碰舵機**。duckd 不讀 IMU；但步態 host 在跑時不要用（它也在讀 I2C）。
- 讀法和步態 host 一樣：上游 `raw_imu.Imu`，用 `duckd/imu_mount.py` 修正這隻鴨子的軸向；在 `scripts/` 底下跑才讀得到校正檔。
- 機身座標（上游模型與步態策略用的）：x 往前、y 往左、z 往上，右手座標。所以：
  - 往前低頭（鼻子往下）＝繞 +y 轉 → 積分的 gy 為**正**；
  - 往左倒（左邊往下）＝繞 x 負方向轉 → 積分的 gx 為**負**；
  - 原地往左轉（從上面看逆時針）＝繞 +z 轉 → 積分的 gz 為**正**。
- 同時用加速度計（11-28 傾斜測試已確認方向）交叉檢查：往前低頭時 ax 變負、往左倒時 ay 變負。

判斷邏輯（`analyze`）用合成資料做單元測試（`tests/test_walk_tools.py`）；**實機要等週末使用者在場**。
"""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

STEPS = (
    ("still", "放在桌上不要動", None),
    ("pitch_forward", "雙手拿著鴨子，往前低頭約 30°（鼻子朝下），停一下，再回到水平", ("y", +1, "x", -1)),
    ("roll_left", "往鴨子自己的左邊倒約 30°（左邊往下），停一下，再回到水平", ("x", -1, "y", -1)),
    ("yaw_left", "放平，原地往鴨子自己的左邊轉約 90°（從上面看逆時針）", ("z", +1, None, None)),
)
AXES = "xyz"
STILL_BIAS_MAX = 0.05  # rad/s：靜止時的陀螺儀讀值上限
PEAK_RAD_RANGE = (0.25, 3.5)  # 轉 30°～90° 的積分角度（rad）；讀值是 °/s 時會大 57 倍


def _integrate(samples, i: int) -> list[float]:
    out, acc = [], 0.0
    for k in range(1, len(samples)):
        dt = samples[k][0] - samples[k - 1][0]
        acc += samples[k][2][i] * dt
        out.append(acc)
    return out


def analyze(step: str, samples: list[tuple[float, tuple, tuple]]) -> dict:
    """一個動作的取樣：[(t, accel_xyz, gyro_xyz), ...]。回傳判斷結果（ok、理由、量到的數字）。"""
    spec = dict((s[0], s[2]) for s in STEPS)[step]
    if len(samples) < 10:
        return {"step": step, "ok": False, "why": f"取樣太少（{len(samples)}）"}
    if spec is None:
        bias = [sum(s[2][i] for s in samples) / len(samples) for i in range(3)]
        mag = math.sqrt(sum(b * b for b in bias))
        return {"step": step, "ok": mag < STILL_BIAS_MAX, "bias_rad_s": [round(b, 4) for b in bias],
                "why": "" if mag < STILL_BIAS_MAX else f"靜止時陀螺儀讀值 {mag:.3f} 太大（單位不是 rad/s？或沒校正）"}
    axis, sign, acc_axis, acc_sign = spec
    peaks = []
    for i in range(3):
        curve = _integrate(samples, i)
        peaks.append(max(curve, key=abs) if curve else 0.0)
    dom = max(range(3), key=lambda i: abs(peaks[i]))
    got_axis, got_peak = AXES[dom], peaks[dom]
    res = {"step": step, "peaks_rad": [round(p, 3) for p in peaks], "axis": got_axis,
           "sign": 1 if got_peak > 0 else -1, "expected": {"axis": axis, "sign": sign}}
    why = []
    if got_axis != axis:
        why.append(f"主要在 {got_axis} 軸轉，預期 {axis} 軸（軸向對應錯了）")
    elif (got_peak > 0) != (sign > 0):
        why.append(f"{axis} 軸方向相反（積分 {got_peak:+.2f} rad，預期{'正' if sign > 0 else '負'}）")
    lo, hi = PEAK_RAD_RANGE
    if not lo <= abs(got_peak) <= hi:
        why.append(f"轉的角度 {abs(got_peak):.2f} rad 不像 30°～90°（單位不對？或動作太小）")
    if acc_axis is not None:
        a = "xyz".index(acc_axis)
        values = [s[1][a] for s in samples]
        extreme = min(values) if acc_sign < 0 else max(values)
        res["accel_extreme"] = round(extreme, 2)
        if extreme * acc_sign < 2.0:  # 30° 時約 ±4.9 m/s²
            why.append(f"加速度計 {acc_axis} 沒有往預期的方向變（極值 {extreme:+.1f}）：動作沒做到，或加速度計軸向也錯了")
    res["ok"], res["why"] = not why, "；".join(why)
    return res


def record(imu, seconds: float, hz: float = 50.0) -> list:  # pragma: no cover - 實機
    out, t0 = [], time.monotonic()
    while time.monotonic() - t0 < seconds:
        d = imu.get_data()
        out.append((time.monotonic() - t0, tuple(float(v) for v in d["accelero"]), tuple(float(v) for v in d["gyro"])))
        time.sleep(1.0 / hz)
    return out


def main() -> int:  # pragma: no cover - 只在鴨子上跑
    here = Path(__file__).resolve()
    sys.path.insert(0, str(here.parents[1]))
    from duckd.imu_mount import mounted_imu_class
    from mini_bdx_runtime.raw_imu import Imu

    imu = mounted_imu_class(Imu)(50, upside_down=False)
    time.sleep(1.0)
    results = []
    for step, prompt, _ in STEPS:
        input(f"\n【{step}】{prompt}\n準備好按 Enter，動作做 4 秒內完成…")
        results.append(analyze(step, record(imu, 4.0)))
        r = results[-1]
        print(("✓ " if r["ok"] else "✗ ") + step + ("" if r["ok"] else "：" + r["why"]))
    out = Path.home() / "duck" / f"gyro_direction_check-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1))
    print(f"\n結果寫在 {out}")
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
