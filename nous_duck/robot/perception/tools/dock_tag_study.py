"""充電座上椅背的兩張 75 mm 標籤：失焦、晃動時認不認得到（**mock 合成畫面，不是實機數字**）。

    .venv/bin/python tools/dock_tag_study.py        # 印 Markdown 表格，Mac 約 2 分鐘

標籤中心離地 0.34 m、左右 ±50 mm；頭脖子 0°、俯仰 −10°；車左右 ±5 cm、斜 ±8° 隨機。每格 20 次，兩張都認到才算。
"""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path
from statistics import mean, median, stdev

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from duck_perception.synthetic_floor import nominal_mock_calib  # noqa: E402
from duck_perception.synthetic_tag import TagScene, WallTag, render  # noqa: E402
from duck_perception.tag_detect import HeadAngles, TagDetector  # noqa: E402

SIZE_M, HALF_GAP_M, HEIGHT_M = 0.075, 0.05, 0.34
#: 車中心到標籤（停在離觸點 1.25 m 與 0.72 m，標籤面在觸點後 12 mm）
STATIONS = {"遠": 1.262, "近": 0.732}
HEAD = HeadAngles(0.0, -10.0, 0.0)
CALIB = nominal_mock_calib()
DET = TagDetector(CALIB)


def tags_at(station: str, rng) -> list[WallTag]:
    a, c = math.radians(rng.uniform(-8, 8)), rng.uniform(-0.05, 0.05)
    return [WallTag(i, STATIONS[station] - math.sin(a) * s, c + math.cos(a) * s, z=HEIGHT_M, yaw=math.pi + a, size_m=SIZE_M)
            for i, s in ((100, -HALF_GAP_M), (101, HALF_GAP_M))]


def picture(tags, rng, head: HeadAngles = HEAD, **kw) -> np.ndarray:
    return render(CALIB, head, TagScene(tags, seed=int(rng.integers(1 << 31)), **{"noise_sigma": 3.0, **kw}))


def row(station: str, sharpen: bool, stops: int = 20, **kw) -> tuple[int, list[float], list[float], list[float]]:
    rng, seen, dx, dyaw, ms = np.random.default_rng(11), 0, [], [], []
    for _ in range(stops):
        tags = tags_at(station, rng)
        img = picture(tags, rng, **kw)
        t0 = time.perf_counter()
        got = {t.id: t for t in DET.detect(DET.prepare(img), HEAD, {t.id: SIZE_M for t in tags}, sharpen=sharpen)}
        ms.append((time.perf_counter() - t0) * 1e3)
        seen += len(got) == 2
        for t in tags:
            if t.id in got:
                dx.append((got[t.id].x - t.x) * 1e3)
                dyaw.append(math.degrees((got[t.id].yaw - t.yaw + math.pi) % (2 * math.pi) - math.pi))
    return seen, dx, dyaw, ms


def main() -> int:
    cv2.setNumThreads(1)
    print("| 停車點 | 畫面 | 原本 | 加銳化 | 加銳化：單張前後誤差 | 加銳化：單張朝向誤差 | 每張時間（原本／加銳化） |\n|---|---|---:|---:|---|---|---|")
    looks = [(f"模糊 {b} 像素", {"blur_px": b}) for b in (0.6, 1.2, 1.5, 1.8, 2.1, 2.4)] + [(f"左右晃 {m} 像素", {"motion_px": m}) for m in (5, 7, 9)]
    for st in STATIONS:
        for name, kw in looks:
            old, _, _, t0 = row(st, False, **kw)
            new, dx, dyaw, t1 = row(st, True, **kw)
            err = lambda v, u: f"{mean(v):+.0f}±{stdev(v):.0f} {u}" if len(v) > 1 else "—"  # noqa: E731
            print(f"| {st} | {name} | {old}/20 | {new}/20 | {err(dx, 'mm')} | {err(dyaw, '°')} | {median(t0):.0f}／{median(t1):.0f} ms |", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
