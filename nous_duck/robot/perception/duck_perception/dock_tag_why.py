"""認不到充電座標籤時，**只用數字**分辨原因：太暗、鏡像、太糊、不在畫面裡、小畫面模式的問題。

**會開鏡頭兩次**（先平常的每眼 640×360，再原生的每眼 1280×720），每次最多 8 秒：使用者在場、當場同意才跑。

    python -m duck_perception.dock_tag_why

- 規矩和 `dock_tag_check` 一樣：不動車、不動頭；青色環沒確認就不看；隱私設定不准就不開；影像只在記憶體裡，不寫檔、不外傳、不顯示。
- 兩次都關掉鏡頭之後才開始算（Pi 上要多久沒量過）。只印一行 JSON，看法在 `docs/validation/dock-tag-static-check.md`。

`match`：把「兩張標籤排在一起」的圖樣縮放、模糊後在整張畫面裡找最像的地方。糊到認不出編號時仍然找得到，
可以分辨「在畫面裡但太糊」和「不在畫面裡」。`mirrored` 是同一張畫面左右翻過來再找一次，也當作對照。

驗證層級：**單元測試（合成畫面 mock）**。沒有上 Pi、沒有開過鏡頭。
"""

from __future__ import annotations

import json
import sys

import cv2
import numpy as np

from .dock_tag_check import _head, _stop_on_signals, collect
from .tag_detect import MAX_ID, TagDetector

MODES = ("1280x360:YUYV:20", "2560x720:MJPG:30")
FRAMES, MAX_S = 10, 8.0
IDS = (100, 101)  # 面對充電座，左到右
WIDTH = 640  # `match` 一律在這個寬度上算，兩種模式才能比
SIDES = tuple(float(round(16 * 1.08**k, 1)) for k in range(23))  # 黑框邊長 16～87 像素
BLURS = (0.8, 1.5, 2.2, 3.0, 4.0, 5.5, 7.0)


def strip(side: float, blur: float) -> np.ndarray:
    """兩張標籤加一格白邊（和列印檔一樣：中心相距 100 mm、黑框 75 mm），縮到黑框 `side` 像素再模糊。"""
    dic, c = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11), 12  # 每格 12 點
    big = np.full((10 * c, 10 * c + 128), 255, np.uint8)  # 100 mm ＝ 128 點
    for k, i in enumerate(IDS):
        big[c:9 * c, c + 128 * k:9 * c + 128 * k] = cv2.aruco.generateImageMarker(dic, i, 8 * c)
    s = side / (8 * c)
    small = cv2.resize(big, (round(big.shape[1] * s), round(big.shape[0] * s)), interpolation=cv2.INTER_AREA)
    return cv2.GaussianBlur(small, (0, 0), blur, borderType=cv2.BORDER_REPLICATE)


def match(gray: np.ndarray) -> dict:
    """最像的地方：分數（−1～1）、黑框邊長、模糊程度、紙條中心在畫面的位置（0～1，左上是 0,0）、
    那一塊的明暗差（標籤是黑白的，差很大；牆面很小）。"""
    g = gray if gray.shape[1] == WIDTH else cv2.resize(gray, (WIDTH, round(gray.shape[0] * WIDTH / gray.shape[1])), interpolation=cv2.INTER_AREA)

    g = g.astype(np.float32)

    def fine(x: np.ndarray, side: float) -> np.ndarray:
        """只留標籤格子大小的明暗變化。大片的漸層不去掉的話，平滑的牆面會和糊掉的標籤很像。"""
        return cv2.GaussianBlur(x, (0, 0), 1.0) - cv2.GaussianBlur(x, (0, 0), side / 6)

    def at(side: float, blur: float):
        t = fine(strip(side, blur).astype(np.float32), side)
        _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(fine(g, side), t, cv2.TM_CCOEFF_NORMED))
        return score, side, blur, (x + t.shape[1] / 2) / g.shape[1], (y + t.shape[0] / 2) / g.shape[0]

    side = max((at(s, b) for s in SIDES for b in (1.5, 3.0)), key=lambda r: r[0])[1]
    side = max((at(side * k, b) for k in np.arange(0.94, 1.061, 0.015) for b in (1.5, 3.0)), key=lambda r: r[0])[1]
    score, side, blur, u, v = max((at(side, b) for b in BLURS), key=lambda r: r[0])
    h, w = strip(side, blur).shape
    x, y = round(u * g.shape[1] - w / 2), round(v * g.shape[0] - h / 2)
    lo, hi = np.percentile(g[y:y + h, x:x + w], (5, 95))
    return {"score": round(score, 2), "side_px": round(float(side), 1), "blur_px": blur, "u": round(u, 2), "v": round(v, 2), "contrast": round(float(hi - lo))}


def light(gray: np.ndarray) -> dict:
    lo, hi = np.percentile(gray, (5, 95))
    lap = cv2.Laplacian(gray.astype(np.float32), cv2.CV_32F)[1:-1, 1:-1]
    return {"mean": round(float(gray.mean()), 1), "p5": round(float(lo)), "p95": round(float(hi)),
            "over_250": round(float((gray >= 250).mean()), 3), "sharpness": round(float(lap.var()), 1)}


def explain(eyes: list[np.ndarray]) -> dict:
    """同一眼的幾張灰階畫面 → 數字。`ids` 是**任何** tag36h11 編號各認到幾張（3 張裡）；`mean_ids` 是把全部畫面平均、壓低雜訊後認到的。"""
    det, everything = TagDetector(None), range(MAX_ID + 1)
    mean = np.mean(np.stack(eyes).astype(np.float32), axis=0).round().astype(np.uint8)
    out: dict = {"light": light(eyes[len(eyes) // 2])}
    for name, turn in (("as_is", lambda g: g), ("mirrored", lambda g: np.ascontiguousarray(g[:, ::-1]))):
        ids: dict[int, int] = {}
        for g in eyes[-3:]:
            for i in det.corners(turn(g), everything):
                ids[i] = ids.get(i, 0) + 1
        out[name] = {"ids": ids, "mean_ids": sorted(det.corners(turn(mean), everything)), "match": match(turn(mean))}
    return out


def main() -> int:  # pragma: no cover - 要真的鏡頭與 duckd
    from .camera_service import read_privacy
    from .eyes_gate import request_duckd
    from .live import parse_mode
    from .uvc import CameraError, UvcStereoSource

    privacy = read_privacy()
    if not privacy.camera or privacy.mode not in ("normal", "guest", "night"):
        print("隱私設定不准開鏡頭", file=sys.stderr)
        return 1
    _stop_on_signals()
    both = lambda f: tuple(cv2.cvtColor(e, cv2.COLOR_BGR2GRAY) for e in (f.left, f.right))  # noqa: E731
    got, res = {}, {}
    try:
        for mode in MODES:
            source = UvcStereoSource(mode=parse_mode(mode))
            try:
                got[mode] = collect(source, lambda: request_duckd({"cmd": "status"}), FRAMES, MAX_S, keep=both)
            finally:
                source.close()
    except CameraError as exc:  # 第二次開不起來時，第一次的數字照樣印
        print(f"鏡頭開不起來或中途斷了：{exc}", file=sys.stderr)
        res["camera_error"] = True
    print("鏡頭已關，計算中", file=sys.stderr, flush=True)
    for mode, (frames, why) in got.items():
        res[mode] = {"frames": len(frames), "incomplete": why, "head": _head([h for _, h in frames])}
        if frames:
            res[mode] |= {eye: explain([f[k] for f, _ in frames]) for k, eye in enumerate(("left", "right"))}
    print(json.dumps(res, ensure_ascii=False))
    return 0 if len(got) == len(MODES) and all(why is None for _, why in got.values()) else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
