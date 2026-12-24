"""倒退進充電座前看標籤：近距離的位置誤差（**mock 合成畫面，不是實機數字**；C 線 2026-12-24 提出）。

    .venv/bin/python tools/tag_near_study.py        # 印 Markdown 表格

一次停車＝同一個位置、`FRAMES` 張影像（只有雜訊不同），位置取中位數（和導航的 `tagscan.combine` 相同）。
每次停車的距離、左右、斜角都稍微不同。偏差＝各次停車誤差的平均；散布＝標準差。「前後」是機身 x，「左右」是機身 y。

第二張表：影像照真實情況畫，偵測程式拿到的頭角度、焦距或邊長卻差一點。這種誤差每張都一樣，**取中位數消不掉**。
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from statistics import mean, median, stdev

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from duck_perception.synthetic_floor import nominal_mock_calib  # noqa: E402
from duck_perception.synthetic_tag import TagScene, WallTag, render  # noqa: E402
from duck_perception.tag_detect import HeadAngles, TagDetector, camera_at_head  # noqa: E402

FRAMES = 5
HEAD = HeadAngles(5.0, 17.2, 0.0)
SIZE_M = 0.15
RAISED = (-8, -5, -3, 0, 3, 5, 8)
CALIB = nominal_mock_calib()
DET = TagDetector(CALIB)


@dataclass(frozen=True)
class Error:
    """各次停車的誤差（mm）。"""

    seen: int
    stops: int
    bias_x: float
    std_x: float
    bias_y: float
    std_y: float


def study(stops: int = 40, z: float = 0.90, dist: tuple[float, float] = (0.60, 0.70), size_seen: float = SIZE_M, focal: float = 1.0,
          told: tuple[float, float] = (0.0, 0.0), wobble: tuple[float, float] = (0.0, 0.0), raised: float = 0.0, seed: int = 0, **look) -> Error:
    """`told`：讀回的頭俯仰、左右比真的多幾度；`wobble`：每次停車隨機差幾度（標準差）；`focal`：程式用的焦距是真的幾倍；
    `raised`：頭真的比名目多抬幾度（讀回正確）。"""
    rng = np.random.default_rng(seed)
    true = replace(HEAD, head_pitch=HEAD.head_pitch + raised)
    cam = camera_at_head(CALIB, true)[1]
    det = DET
    if focal != 1.0:
        det = TagDetector(CALIB)
        det.K = det.K.copy()
        det.K[0, 0] *= focal
        det.K[1, 1] *= focal
    ex, ey = [], []
    for _ in range(stops):
        tag = WallTag(3, cam[0] + rng.uniform(*dist), cam[1] + rng.uniform(-0.05, 0.05), z=z, yaw=math.pi + math.radians(rng.uniform(-8, 8)), size_m=SIZE_M)
        head = HeadAngles(true.neck_pitch, true.head_pitch + told[0] + rng.normal(0, 1) * wobble[0], told[1] + rng.normal(0, 1) * wobble[1])
        got = []
        for _ in range(FRAMES):
            img = render(CALIB, true, TagScene([tag], seed=int(rng.integers(1 << 31)), **look))
            got += det.detect(det.prepare(img), head, {3: size_seen})
        if len(got) > FRAMES // 2:
            ex.append((median(g.x for g in got) - tag.x) * 1e3)
            ey.append((median(g.y for g in got) - tag.y) * 1e3)
    if len(ex) < 2:
        return Error(len(ex), stops, math.nan, math.nan, math.nan, math.nan)
    return Error(len(ex), stops, mean(ex), stdev(ex), mean(ey), stdev(ey))


def row(name: str, e: Error) -> str:
    return f"| {name} | {e.seen}/{e.stops} | {e.bias_x:+.1f} | {e.std_x:.1f} | {e.bias_y:+.1f} | {e.std_y:.1f} |"


HEADING = "| {} | 看到 | 前後偏差 | 前後散布 | 左右偏差 | 左右散布 |\n|---|---:|---:|---:|---:|---:|"


def main() -> None:
    print("單位 mm\n\n" + HEADING.format("只有影像雜訊"))
    for z in (0.75, 0.90):
        for name, kw in (("清楚", {}), ("失焦", {"blur_px": 1.2}), ("雜訊大", {"noise_sigma": 6.0}), ("晃動 5 px", {"motion_px": 5})):
            print(row(f"標籤中心離地 {z:.2f} m，{name}", study(z=z, **kw)))
    print("\n" + HEADING.format("其他東西差一點（標籤 0.90 m，影像清楚）"))
    for name, kw in (("頭俯仰讀回多 1°", {"told": (1.0, 0.0)}), ("頭俯仰讀回多 2°", {"told": (2.0, 0.0)}), ("頭左右讀回多 1°", {"told": (0.0, 1.0)}),
                     ("頭左右讀回多 2°", {"told": (0.0, 2.0)}), ("焦距多 1%", {"focal": 1.01}), ("邊長少算 1 mm", {"size_seen": SIZE_M - 0.001}),
                     ("每次停車俯仰、左右各隨機差 0.5°", {"wobble": (0.5, 0.5)}), ("每次停車俯仰、左右各隨機差 1°", {"wobble": (1.0, 1.0)})):
        print(row(name, study(**kw)))
    print("\n" + HEADING.format("同上，標籤 0.75 m"))
    for name, kw in (("頭俯仰讀回多 1°", {"told": (1.0, 0.0)}), ("每次停車俯仰、左右各隨機差 1°", {"wobble": (1.0, 1.0)})):
        print(row(name, study(z=0.75, **kw)))

    print("\n頭真的少抬或多抬幾度時，40 次停車看到幾次（讀回正確）\n\n| 標籤中心離地 | " + " | ".join(f"{a:+d}°" for a in RAISED) + " |\n|---|" + "---:|" * len(RAISED))
    for z in (0.75, 0.80, 0.90):
        print(f"| {z:.2f} m | " + " | ".join(f"{study(z=z, raised=a).seen}/40" for a in RAISED) + " |")


if __name__ == "__main__":
    main()
