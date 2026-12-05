"""唯讀取樣（C 線 PR #165 §6.3 a）：鴨子用舵機控制台站著出力時，比較左右腿的負載、電流、溫度與「目標－實際」誤差。

為什麼：2026-12-05 晚直走 0.12 兩趟都在「右腳離地、左腳撐」時前傾最大、而且往右偏。C 線模擬：只有膝弱會這樣，
方向和右膝（ID 13）出力不夠一致。**這只是方向，沒有證明**；這個工具給實機數字。

- **只送 GET /api/state**：不送任何指令、不開關扭力、不動舵機。站姿由使用者在控制台按「站姿」擺好。
- 在 Pi 上跑（先 scp 到 `~/duck/tools/`）：
      python3 ~/duck/tools/stance_load_sample.py --seconds 20 --out ~/duck/stance-load-$(date +%H%M%S).json
  沒有第三方套件，Pi 內建的 python3 就能跑。
- 負載是 STS3215 的 present load（千分比換成 %，帶正負號，正負代表方向）；比較時用絕對值。
- 單元測試：`tests/test_stance_load_sample.py`（假資料）。
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.request

#: 左右成對比較（C 線要看膝與髖 pitch；其餘一併列出）
PAIRS = [("knee", "left_knee", "right_knee"), ("hip_pitch", "left_hip_pitch", "right_hip_pitch"),
         ("ankle", "left_ankle", "right_ankle"), ("hip_roll", "left_hip_roll", "right_hip_roll"),
         ("hip_yaw", "left_hip_yaw", "right_hip_yaw")]


def fetch(url: str, timeout: float = 2.0) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as r:  # noqa: S310 - 只連本機控制台
        return json.loads(r.read().decode())


def summarize(samples: list[dict]) -> dict:
    """samples：每筆是 /api/state 的 joints 清單。回傳每顆的統計，以及左右成對比較。"""
    per: dict[str, dict[str, list]] = {}
    flags: dict[str, set] = {}
    torque_off: set[str] = set()
    for joints in samples:
        for j in joints:
            d = per.setdefault(j["name"], {"load": [], "err": [], "temp": [], "ma": [], "id": j.get("id")})
            if j.get("load") is not None:
                d["load"].append(abs(float(j["load"])))
            if j.get("target_deg") is not None and j.get("actual_deg") is not None:
                d["err"].append(float(j["target_deg"]) - float(j["actual_deg"]))
            if j.get("temperature") is not None:
                d["temp"].append(float(j["temperature"]))
            if j.get("current_ma") is not None:
                d["ma"].append(float(j["current_ma"]))
            for s in j.get("status") or []:
                flags.setdefault(j["name"], set()).add(s)
            if not j.get("torque"):
                torque_off.add(j["name"])

    def stat(v):
        return None if not v else {"mean": round(statistics.fmean(v), 2), "max": round(max(v), 2), "n": len(v)}

    joints = {}
    for name, d in per.items():
        joints[name] = {"id": d["id"], "load_abs_pct": stat(d["load"]), "err_deg": stat(d["err"]),
                        "err_abs_deg": stat([abs(x) for x in d["err"]]), "temp_c": stat(d["temp"]),
                        "current_ma": stat(d["ma"]), "status": sorted(flags.get(name, ())),
                        "torque_off_seen": name in torque_off}
    pairs = []
    for key, left, right in PAIRS:
        lj, rj = joints.get(left), joints.get(right)
        if not lj or not rj:
            continue
        ll, rl = (lj["load_abs_pct"] or {}).get("mean"), (rj["load_abs_pct"] or {}).get("mean")
        le, re = (lj["err_abs_deg"] or {}).get("mean"), (rj["err_abs_deg"] or {}).get("mean")
        pairs.append({"joint": key, "left_load": ll, "right_load": rl,
                      "right_over_left_load": round(rl / ll, 2) if ll and rl is not None else None,
                      "left_err_abs_deg": le, "right_err_abs_deg": re})
    return {"samples": len(samples), "joints": joints, "pairs": pairs}


def main() -> int:
    p = argparse.ArgumentParser(description="站著出力時左右腿負載比較（唯讀，只讀控制台狀態）")
    p.add_argument("--url", default="http://127.0.0.1:8080/api/state")
    p.add_argument("--seconds", type=float, default=20.0)
    p.add_argument("--interval", type=float, default=0.5)
    p.add_argument("--out", default=None, help="原始取樣與統計寫成 JSON")
    a = p.parse_args()
    samples, raw, errors = [], [], 0
    end = time.time() + a.seconds
    while time.time() < end:
        try:
            st = fetch(a.url)
        except OSError as e:
            errors += 1
            print(f"讀不到控制台：{e}", file=sys.stderr)
            time.sleep(a.interval)
            continue
        if st.get("mock"):
            print("注意：控制台是模擬匯流排（mock），這份數字不是實機", file=sys.stderr)
        if not st.get("connected"):
            print("控制台沒有接手硬體：先在控制台按站姿", file=sys.stderr)
            return 2
        samples.append(st["joints"])
        raw.append({"t": round(time.time(), 2), "joints": st["joints"]})
        time.sleep(a.interval)
    out = summarize(samples)
    out["read_errors"] = errors
    for pr in out["pairs"]:
        print(f'{pr["joint"]:9s} 負載 左 {pr["left_load"]}% 右 {pr["right_load"]}%（右/左 {pr["right_over_left_load"]}）'
              f'  |目標−實際| 左 {pr["left_err_abs_deg"]}° 右 {pr["right_err_abs_deg"]}°')
    bad = {n: j["status"] for n, j in out["joints"].items() if j["status"]}
    if bad:
        print("異常旗標：", bad)
    off = [n for n, j in out["joints"].items() if j["torque_off_seen"] and n.startswith(("left_", "right_"))]
    if off:
        print("注意：這些腿部關節取樣時沒有出力：", off)
    if a.out:
        with open(a.out, "w") as f:
            json.dump({"summary": out, "raw": raw}, f, ensure_ascii=False)
        print("寫到", a.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
