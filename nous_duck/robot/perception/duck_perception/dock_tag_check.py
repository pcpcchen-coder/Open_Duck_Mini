"""充電座標籤貼好之後的**靜態確認**：車不動，看兩張認不認得到、距離與角度讀值、畫面多糊。

**會開鏡頭**：使用者在場、當場同意才跑。步驟與判定標準在 `docs/validation/dock-tag-static-check.md`。

    python -m duck_perception.dock_tag_check --calib ~/duck/d-line/front_stereo_calib.json --tag 100:0.075 --tag 101:0.075

- **還沒雙目校正**：把 `--calib …` 換成 `--no-calib`，只回認到幾張、多糊、標籤在畫面裡多大、耗時；**不回距離與角度**。
- **不動車、不動頭**：只讀 duckd 的頭角度。頭要先由別的工具擺到座前對位的姿勢。
- 鏡頭照舊經過 `UvcStereoSource`：眼睛沒在顯示、青色環沒確認就不看；隱私設定不准就不開；向 `camera_service` 借，看完就還。
- 影像只在記憶體裡，不寫檔、不外傳、不顯示。只印一行 JSON：編號、角度、距離、模糊程度、耗時。
- `range_m` 是**左眼鏡頭到標籤中心**的直線距離，可以直接用捲尺比。

模糊程度（`blur_px`）：照認到的四個角畫出這張標籤該有的樣子，試不同的高斯模糊，取最像的那個。單位是每眼 640×360 畫面的像素，
和合成畫面研究的 `blur_px` 同一個定義；晃動也會算進去。

驗證層級：`--no-calib` 2026-12-25 在鴨子上跑過；`--calib` 只有單元測試（合成畫面 mock），還沒有真的校正檔。
"""

from __future__ import annotations

import argparse
import json
import math
import signal
import sys
import time
from pathlib import Path
from statistics import median
from typing import Callable

import cv2
import numpy as np

from .tag_detect import HeadAngles, TagDetector
from .tag_look import HeadWatch, TagLookConfig

FRAMES = 30
MAX_S = 20.0
_SS = 4
_BLURS = np.arange(0.3, 4.01, 0.1)


def blur_px(gray: np.ndarray, quad: np.ndarray, tag_id: int) -> float | None:
    """`quad`：左上、右上、右下、左下的角點（像素）。太靠近畫面邊緣或對比太低時回 None。"""
    side = float(np.mean(np.linalg.norm(quad - np.roll(quad, 1, axis=0), axis=1)))
    lo = np.floor(quad.min(0) - side / 8).astype(int)
    hi = np.ceil(quad.max(0) + side / 8).astype(int) + 1
    if (lo < 0).any() or hi[0] > gray.shape[1] or hi[1] > gray.shape[0]:
        return None
    seen = gray[lo[1]:hi[1], lo[0]:hi[0]].astype(np.float32)
    dic = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11)
    n, m = 160, 80  # 黑框 8 格 × 20，外面白邊多留幾格，讓模糊有東西可以混
    pat = cv2.copyMakeBorder(cv2.aruco.generateImageMarker(dic, tag_id, n), m, m, m, m, cv2.BORDER_CONSTANT, value=255).astype(np.float32)
    src = np.array([[m, m], [m + n, m], [m + n, m + n], [m, m + n]], np.float32) - 0.5
    pad = 12  # 模糊會用到框外的像素
    dst = ((quad - lo + pad + 0.5) * _SS - 0.5).astype(np.float32)
    h, w = seen.shape
    ideal = cv2.warpPerspective(pat, cv2.getPerspectiveTransform(src, dst), ((w + 2 * pad) * _SS, (h + 2 * pad) * _SS), flags=cv2.INTER_LINEAR, borderValue=255)
    ideal = cv2.resize(ideal, (w + 2 * pad, h + 2 * pad), interpolation=cv2.INTER_AREA)
    if float(seen.std()) < 5.0:
        return None

    def cost(s: float) -> float:
        a = cv2.GaussianBlur(ideal, (0, 0), float(s))[pad:-pad, pad:-pad].ravel()
        return -float(np.corrcoef(a, seen.ravel())[0, 1])

    return round(float(min(_BLURS, key=cost)), 1)


def _head(heads: list[HeadAngles]) -> dict | None:
    if not heads:
        return None
    pitch = [h.pitch for h in heads]
    # spread＝每張畫面當時的讀回值，最大減最小：頭中途離開時中位數看不出來
    return {"pitch_deg": round(median(pitch), 1), "yaw_deg": round(median(h.head_yaw for h in heads), 1),
            "pitch_spread_deg": round(max(pitch) - min(pitch), 1)}


def measure_uncalibrated(frames, sizes: dict[int, float]) -> dict:
    """還沒校正時能先知道的：認到幾張、多糊、在畫面裡多大。沒有距離與角度（算了也不能信，所以不印）。"""
    det = TagDetector(None)
    seen = {i: [] for i in sizes}
    blur = {i: [] for i in sizes}
    sharp_only = {i: 0 for i in sizes}
    ms: list[float] = []
    for left, _head_angles in frames:
        gray = det.prepare(left)
        t0 = time.perf_counter()
        quads = det.corners(gray, sizes)
        ms.append((time.perf_counter() - t0) * 1e3)
        plain = det.corners(gray, sizes, sharpen=False)
        for i, quad in quads.items():
            seen[i].append(float(np.mean(np.linalg.norm(quad - np.roll(quad, 1, axis=0), axis=1))))
            sharp_only[i] += i not in plain
            b = blur_px(gray, quad, i)
            if b is not None:
                blur[i].append(b)
    tags = {i: {"seen": len(v), "seen_only_sharpened": sharp_only[i], "side_px": round(median(v), 1) if v else None,
                "blur_px": round(median(blur[i]), 1) if blur[i] else None} for i, v in seen.items()}
    return {"frames": len(ms), "calibrated": False, "tags": tags, "detect_ms": round(median(ms), 1) if ms else None,
            "head": _head([h for _, h in frames])}


def measure(frames, det: TagDetector, sizes: dict[int, float]) -> dict:
    """`frames`：（左眼影像, 頭角度）的列表。只回數字。"""
    got = {i: [] for i in sizes}
    blur = {i: [] for i in sizes}
    sharp_only = {i: 0 for i in sizes}
    ms: list[float] = []
    for left, head in frames:
        t0 = time.perf_counter()
        gray = det.prepare(left)
        tags = det.detect(gray, head, sizes, sharpen=True)
        ms.append((time.perf_counter() - t0) * 1e3)
        plain = {t.id for t in det.detect(gray, head, sizes)}
        for t in tags:
            got[t.id].append(t)
            sharp_only[t.id] += t.id not in plain
        for tid, quad in det.corners(gray, sizes).items():
            b = blur_px(gray, quad, tid)
            if b is not None:
                blur[tid].append(b)
    mid = lambda v, d=3: round(float(median(v)), d) if v else None  # noqa: E731
    out = {}
    for i, v in got.items():
        out[i] = {"seen": len(v), "seen_only_sharpened": sharp_only[i], "range_m": mid([t.range_m for t in v]),
                  "range_spread_m": round(max(t.range_m for t in v) - min(t.range_m for t in v), 3) if v else None,
                  "height_m": mid([t.z for t in v]), "x_m": mid([t.x for t in v]), "y_m": mid([t.y for t in v]),
                  "facing_deg": mid([math.degrees(t.yaw % (2 * math.pi)) - 180.0 for t in v], 1), "blur_px": mid(blur[i], 1)}
    res = {"frames": len(ms), "calibrated": True, "tags": out, "detect_ms": mid(ms, 1)}
    res["head"] = _head([h for _, h in frames])
    both = [i for i in out if out[i]["seen"]]
    if len(both) == 2:
        a, b = (out[i] for i in both)
        res["spacing_m"] = round(math.dist((a["x_m"], a["y_m"], a["height_m"]), (b["x_m"], b["y_m"], b["height_m"])), 4)
    return res


def collect(source, status_fn: Callable[[], dict | None], n: int = FRAMES, max_s: float = MAX_S, clock: Callable[[], float] = time.monotonic, *, keep=lambda f: f.left):
    """環確認、頭停穩之後收 n 張。頭在什麼角度都收（角度會印出來）；回（畫面與頭角度的列表, 沒收滿的原因）。`keep`：每張留下什麼。"""
    head, out, why, t0 = HeadWatch(TagLookConfig()), [], "no_frame", clock()
    while len(out) < n and clock() - t0 < max_s:
        head.update(status_fn())
        source.grab()
        frame = source.read()
        if frame is None:
            continue
        if not source.ring_confirmed:
            why = "ring_not_shown"
            continue
        why = head.problem(frame.t_capture, None)
        if why is None:
            out.append((keep(frame), head.angles))
    return out, None if len(out) == n else why


def _tag(text: str) -> tuple[int, float]:
    i, size = text.split(":")
    return int(i), float(size)


def _stop_on_signals() -> None:
    """收到 INT、TERM、HUP 就走正常收尾（關鏡頭）。一定要自己接：從 shell 背景啟動時 INT 預設被忽略，TERM 則不收尾就結束。"""
    sigs = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

    def stop(signum, _frame):
        for s in sigs:
            signal.signal(s, signal.SIG_IGN)  # 收尾途中不再被打斷
        raise SystemExit(128 + signum)

    for s in sigs:
        signal.signal(s, stop)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - 要真的鏡頭與 duckd
    from .camera_service import read_privacy
    from .eyes_gate import request_duckd
    from .front_calib import load_calib
    from .uvc import CameraError, UvcStereoSource

    p = argparse.ArgumentParser(description="充電座標籤的靜態確認：會開鏡頭，使用者在場同意才跑；只印數字")
    how = p.add_mutually_exclusive_group(required=True)
    how.add_argument("--calib", type=Path, help="雙目校正檔")
    how.add_argument("--no-calib", action="store_true", help="還沒校正：只看認不認得到、多糊，不回距離與角度")
    p.add_argument("--tag", type=_tag, action="append", required=True, metavar="編號:邊長公尺")
    args = p.parse_args(argv)
    calib, err = (None, None) if args.no_calib else load_calib(args.calib)
    if calib is None and not args.no_calib:
        print(f"沒有可用的雙目校正檔：{err}", file=sys.stderr)
        return 1
    privacy = read_privacy()
    if not privacy.camera or privacy.mode not in ("normal", "guest", "night"):
        print("隱私設定不准開鏡頭", file=sys.stderr)
        return 1
    _stop_on_signals()
    try:
        source = UvcStereoSource()
        try:
            frames, why = collect(source, lambda: request_duckd({"cmd": "status"}))
        finally:
            source.close()
    except CameraError as exc:
        print(f"鏡頭開不起來或中途斷了：{exc}", file=sys.stderr)
        return 1
    sizes = dict(args.tag)
    if not frames:
        res = {"frames": 0}
    else:
        res = measure_uncalibrated(frames, sizes) if calib is None else measure(frames, TagDetector(calib), sizes)
    res["incomplete"] = why
    res["mock"] = calib is not None and calib.mock
    print(json.dumps(res, ensure_ascii=False))
    return 0 if why is None else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
