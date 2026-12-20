"""合成雙目 fixture（**mock**）的前方障礙偵測數字表：箱子距離誤差、淨空地板誤報、低頭角度誤差的影響、處理時間。

    .venv/bin/python tools/front_obstacle_table.py

數字只代表合成畫面（校正完美、花紋清楚、光照均勻），**不是真的鏡頭的誤差**；處理時間是這台電腦的，
不是 Pi 4 的（Pi 4 的量測要使用者經 A 線同意，ADR-0029 §6.2）。
"""

from __future__ import annotations

import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from duck_perception.front_calib import pose_at_head  # noqa: E402
from duck_perception.front_obstacles import FrontObstacleDetector, HeadReading  # noqa: E402
from duck_perception.synthetic_floor import FloorScene, SceneBox, nominal_mock_calib, render_pair  # noqa: E402


def main() -> None:
    calib = nominal_mock_calib()
    ref = calib.camera_pose.head_pitch_ref_deg
    det = FrontObstacleDetector(calib)
    head = HeadReading(ref, at_pose=True)
    seeds = range(5)

    print("## 箱子（寬 0.3 m、高 0.2 m）最近點的 x 誤差（m，正＝報得比較遠）")
    print("| 箱子前緣 x | 平均 | 最大絕對值 | 點數 |")
    print("|---|---|---|---|")
    for x0 in (0.42, 0.5, 0.6, 0.8, 1.0, 1.2, 1.35):
        errs, npts = [], []
        for s in seeds:
            L, R = render_pair(calib, FloorScene(boxes=[SceneBox(x0, x0 + 0.3, -0.15, 0.15, 0, 0.2)], seed=s))
            r = det.detect(L, R, head)
            errs.append(r.points[0][0] - x0 if r.points else float("nan"))
            npts.append(len(r.points))
        print(f"| {x0:.2f} | {statistics.mean(errs):+.4f} | {max(abs(e) for e in errs):.4f} | {min(npts)}～{max(npts)} |")

    print("\n## 素色箱子（平均亮度和地板一樣、高 0.1／0.3 m）：寬度取走廊的比例")
    print("| 寬 | 高 | 前緣 x | 點數 | 最近點 x | coverage x_max |")
    print("|---|---|---|---|---|---|")
    for frac in (0.25, 0.5, 0.75):
        for hgt in (0.10, 0.30):
            for x0 in (0.45, 0.7, 1.0):
                hw = 0.16 * frac
                L, R = render_pair(calib, FloorScene(boxes=[SceneBox(x0, x0 + 0.3, -hw, hw, 0, hgt, textured=False, albedo=128)]))
                r = det.detect(L, R, head)
                near = f"{r.points[0][0]:.3f}" if r.points else "—"
                print(f"| {frac:.2f} | {hgt:.1f} | {x0:.2f} | {len(r.points)} | {near} | {r.coverage['x_max'] if r.coverage else '—'} |")

    print("\n## 素色細柱（高 0.3 m）：5 個種子裡報出幾次")
    print("| 寬 | x 0.5 | x 0.8 | x 1.1 |")
    print("|---|---|---|---|")
    for w in (0.01, 0.02, 0.03, 0.04, 0.05):
        cells = []
        for x0 in (0.5, 0.8, 1.1):
            n = 0
            for s in seeds:
                L, R = render_pair(calib, FloorScene(boxes=[SceneBox(x0, x0 + w, -w / 2, w / 2, 0, 0.3, textured=False, albedo=128)], seed=s))
                n += any(abs(px - x0) < 0.05 and abs(py) < 0.05 for px, py in det.detect(L, R, head).points)
            cells.append(f"{n}/5")
        print(f"| {w * 100:.0f} cm | " + " | ".join(cells) + " |")

    print("\n## seen：淨空地板各距離看過的半寬（右／左，m；偵測範圍上限 0.40）")
    print("| 機身 x | 低頭 35° | 低頭 40° |")
    print("|---|---|---|")
    by_pitch = {}
    for pitch in (35.0, 40.0):
        cc = nominal_mock_calib(pitch_down_deg=pitch)
        dd = FrontObstacleDetector(cc)
        hh = HeadReading(cc.camera_pose.head_pitch_ref_deg, at_pose=True)
        L, R = render_pair(cc, FloorScene())
        by_pitch[pitch] = {row[0]: row for row in dd.detect(L, R, hh).seen}
    for x0 in (0.3, 0.35, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.2, 1.35):
        cells = []
        for pitch in (35.0, 40.0):
            row = by_pitch[pitch].get(round(x0, 3))
            cells.append(f"{row[1]:+.2f}／{row[2]:+.2f}" if row else "—")
        print(f"| {x0:.2f}～{x0 + 0.05:.2f} | " + " | ".join(cells) + " |")

    print("\n## 淨空地板：有點就是誤報")
    false_frames = 0
    for s in range(20):
        L, R = render_pair(calib, FloorScene(seed=100 + s))
        false_frames += bool(det.detect(L, R, head).points)
    print(f"20 幀裡有點的幀數：{false_frames}")

    print("\n## 頭實際比校正多低 Δ°：照讀回修正 vs. 不修正（淨空地板，報出的點數）")
    print("| Δ | 照讀回修正 | 不修正 |")
    print("|---|---|---|")
    for dp in (-4, -2, -1, 1, 2, 4):
        real = pose_at_head(calib, ref - dp)
        L, R = render_pair(calib, FloorScene(seed=3), pose=real)
        a = det.detect(L, R, HeadReading(ref - dp, at_pose=True))
        b = det.detect(L, R, HeadReading(ref, at_pose=True))
        print(f"| {dp:+d}° | {len(a.points)} | {len(b.points)} |")

    print("\n## 處理時間（這台電腦，640×360，OpenCV 預設執行緒數）")
    L, R = render_pair(calib, FloorScene(boxes=[SceneBox(0.6, 0.9, -0.15, 0.15, 0, 0.2)]))
    det.detect(L, R, head)
    ts = []
    for _ in range(30):
        t = time.perf_counter()
        det.detect(L, R, head)
        ts.append((time.perf_counter() - t) * 1000)
    print(f"中位數 {statistics.median(ts):.1f} ms、最大 {max(ts):.1f} ms（不是 Pi 4）")


if __name__ == "__main__":
    main()
