"""標籤偵測在合成畫面上的辨識率與誤差（**mock，不是實機數字**；ADR-0037）。

    .venv/bin/python tools/tag_synthetic_study.py        # 印 Markdown 表格，約 1～2 分鐘

每格 20 張（雜訊種子不同）。頭在對話姿勢（名目往上約 25°），標籤中心離地 0.90 m；距離是鏡頭到牆的水平距離，標籤正好在正前方。
「誤差」是平面位置誤差的最大值，「方向」是方向誤差的最大值；「放大」是把 `sigma_yaw` 放大（兩個解分不出來）的比例。
"""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from duck_perception.synthetic_floor import nominal_mock_calib  # noqa: E402
from duck_perception.synthetic_tag import TagScene, WallTag, render  # noqa: E402
from duck_perception.tag_detect import HeadAngles, TagDetector, camera_at_head  # noqa: E402

N = 20
HEAD = HeadAngles(5.0, 17.2, 0.0)
LOOKS = (("清楚", {}), ("失焦", {"blur_px": 1.2}), ("晃動 5 px", {"motion_px": 5}))


def main() -> None:
    calib = nominal_mock_calib()
    det = TagDetector(calib)
    cam = camera_at_head(calib, HEAD)[1]
    times = []
    for size in (0.15, 0.10):
        print(f"\n黑框 {size * 100:.0f} cm\n\n| 距離 | 斜角 | " + " | ".join(n for n, _ in LOOKS) + " |\n|---:|---:|" + "---|" * len(LOOKS))
        for d in (1.0, 1.5, 2.0, 2.5, 3.0):
            for view in (0, 30, 45, 60):
                cells = []
                for _, kw in LOOKS:
                    e, a, amb = [], [], 0
                    for seed in range(N):
                        tag = WallTag(3, cam[0] + d, cam[1], z=0.90, yaw=math.pi - math.radians(view), size_m=size)
                        img = render(calib, HEAD, TagScene([tag], seed=seed, **kw))
                        t0 = time.perf_counter()
                        got = det.detect(det.prepare(img), HEAD, {3: size})
                        times.append(time.perf_counter() - t0)
                        for t in got:
                            e.append(math.hypot(t.x - tag.x, t.y - tag.y))
                            a.append(abs((t.yaw - tag.yaw + math.pi) % (2 * math.pi) - math.pi))
                            amb += t.ambiguous
                    cells.append("0/20" if not e else f"{len(e)}/{N}，誤差 {max(e) * 100:.1f} cm，方向 {math.degrees(max(a)):.0f}°"
                                 + (f"，放大 {amb}/{len(e)}" if amb else ""))
                print(f"| {d} m | {view}° | " + " | ".join(cells) + " |")
    times.sort()
    print(f"\n每張 {times[len(times) // 2] * 1e3:.1f} ms（中位數，跑這支程式的電腦）")


if __name__ == "__main__":
    main()
