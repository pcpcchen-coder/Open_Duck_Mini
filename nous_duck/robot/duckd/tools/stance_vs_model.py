"""走路前提第 2 項：站姿時的實際角度和上游模型（`HWI.init_pos`）一致嗎？左右對稱嗎？

    ~/duck/runtime-venv/bin/python ~/duck/duckd/tools/stance_vs_model.py

- **唯讀**：只讀 14 顆舵機的位置（不開扭力、不寫目標、不改 kp）。匯流排要空著：duckd 先 `duckd-ctl rest`
  或停止；舵機控制台要「釋放硬體」。有人占著就不讀。
- 讀之前請用舵機控制台把鴨子擺到「站姿」（或上游走路程式啟動後的預備姿勢），人扶著，再放鬆讓這個工具讀；
  或在控制台出力站著的時候，先在控制台按「釋放硬體」（扭力保持）再跑。
- 角度＝讀到的原始角度 − `~/duck_config.json` 的零點偏移（和上游 HWI、舵機控制台同一個算法）。
- 判斷邏輯（`compare`）用假資料做單元測試（`tests/test_walk_tools.py`）；**實機要等週末使用者在場**。

這個工具量不到「腳掌是不是平貼地面」：那要拍照或量腳掌傾角（走路前提清單第 4 項），流程文件裡有寫。
"""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

#: 左右對稱時，右腿的值＝左腿 × 這個倍數（上游 init_pos 也是這樣：hip 三軸鏡像、膝與踝同號）
MIRROR = {"hip_yaw": -1, "hip_roll": -1, "hip_pitch": -1, "knee": 1, "ankle": 1}
DELTA_WARN_DEG = 2.0
ASYM_WARN_DEG = 3.0


def compare(actual_rad: dict[str, float], model_rad: dict[str, float]) -> dict:
    """回傳每一軸的差（度）、左右對稱的差（度）與警告。只比兩邊都有的關節。"""
    rows, warn = [], []
    for name in model_rad:
        if name not in actual_rad:
            continue
        d = math.degrees(actual_rad[name] - model_rad[name])
        rows.append({"joint": name, "model_deg": round(math.degrees(model_rad[name]), 1),
                     "actual_deg": round(math.degrees(actual_rad[name]), 1), "delta_deg": round(d, 1)})
        if abs(d) > DELTA_WARN_DEG:
            warn.append(f"{name} 和模型差 {d:+.1f}°")
    sym = []
    for part, m in MIRROR.items():
        l, r = f"left_{part}", f"right_{part}"
        if l in actual_rad and r in actual_rad and l in model_rad and r in model_rad:
            asym_actual = math.degrees(actual_rad[l] - m * actual_rad[r])
            asym_model = math.degrees(model_rad[l] - m * model_rad[r])
            extra = asym_actual - asym_model
            sym.append({"part": part, "asym_deg": round(extra, 1)})
            if abs(extra) > ASYM_WARN_DEG:
                warn.append(f"{part} 左右不對稱 {extra:+.1f}°（扣掉模型本身的差）")
    return {"rows": rows, "symmetry": sym, "warnings": warn, "ok": not warn}


def main() -> int:  # pragma: no cover - 只在鴨子上跑
    here = Path(__file__).resolve()
    sys.path.insert(0, str(here.parents[1]))
    from duckd._paths import ensure_sibling_packages

    ensure_sibling_packages()
    from servo_console.bus import FeetechBus
    from servo_console.controller import scan_port_users
    from servo_console.joints import JOINT_TABLE, STANCE

    users = scan_port_users(["/dev/ttyACM0"])
    if users:
        print("匯流排有人占著，不讀：", users)
        return 2
    offsets = json.loads((Path.home() / "duck_config.json").read_text())["joints_offsets"]
    bus = FeetechBus("/dev/ttyACM0")
    bus.open()
    try:
        ids = [sid for _, sid, _, _ in JOINT_TABLE]
        raw = bus.read_positions(ids)
    finally:
        bus.close()
    actual = {name: math.radians(deg) - float(offsets.get(name, 0.0)) for (name, _, _, _), deg in zip(JOINT_TABLE, raw)}
    res = compare(actual, dict(STANCE))
    for r in res["rows"]:
        print(f"{r['joint']:16s} 模型 {r['model_deg']:7.1f}°  實際 {r['actual_deg']:7.1f}°  差 {r['delta_deg']:+5.1f}°")
    for s in res["symmetry"]:
        print(f"左右 {s['part']:10s} 不對稱 {s['asym_deg']:+5.1f}°")
    print("\n" + ("✓ 和模型一致" if res["ok"] else "注意：" + "；".join(res["warnings"])))
    out = Path.home() / "duck" / f"stance_vs_model-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print(f"結果寫在 {out}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
