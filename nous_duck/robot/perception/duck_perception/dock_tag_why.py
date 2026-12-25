"""認不到充電座標籤時，**只用數字**分辨原因：太暗、鏡像、太糊、不在畫面裡、小畫面模式的問題。

**會開鏡頭兩次**（先平常的每眼 640×360，再原生的每眼 1280×720），每次最多 8 秒：使用者在場、當場同意才跑。

    python -m duck_perception.dock_tag_why

- 規矩和 `dock_tag_check` 一樣：不動車、不動頭；青色環沒確認就不看；隱私設定不准就不開；影像只在記憶體裡，不寫檔、不外傳、不顯示。
- 兩次都關掉鏡頭之後才開始算（`main` 在 Pi 上要多久沒量過）。只印一行 JSON，看法在 `docs/validation/dock-tag-static-check.md`。

`match`：把「兩張標籤排在一起」的圖樣縮放、模糊後在整張畫面裡找最像的地方。糊到認不出編號時仍然找得到，
可以分辨「在畫面裡但太糊」和「不在畫面裡」。`mirrored` 是同一張畫面左右翻過來再找一次，也當作對照。

驗證層級：`scan`、`scan_report`、`facing_report` 2026-12-25 在鴨子上跑過（`docs/validation/dock-tag-onsite-2026-12-25.md`）；
直接跑這個模組（`main`）只有單元測試（合成畫面 mock、假鏡頭）。
"""

from __future__ import annotations

import json
import sys
import time

import cv2
import numpy as np

from .dock_tag_check import _head, _stop_on_signals, collect, measure_uncalibrated
from .tag_detect import MAX_ID, SHARPEN_GAIN, SHARPEN_SIGMA_PX, TagDetector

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


def both_eyes(frame) -> tuple[np.ndarray, np.ndarray]:
    return tuple(e if e.ndim == 2 else cv2.cvtColor(e, cv2.COLOR_BGR2GRAY) for e in (frame.left, frame.right))


def _narrow(gray: np.ndarray) -> np.ndarray:
    h, w = gray.shape
    return gray if w == WIDTH else cv2.resize(gray, (WIDTH, round(h * WIDTH / w)), interpolation=cv2.INTER_AREA)


def match(gray: np.ndarray) -> dict:
    """最像的地方：分數（−1～1）、黑框邊長、模糊程度、紙條中心在畫面的位置（0～1，左上是 0,0）、
    那一塊的明暗差（標籤是黑白的，差很大；牆面很小）。"""
    g = _narrow(gray)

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


def look_numbers(left: np.ndarray, right: np.ndarray) -> dict:
    """一張左右眼畫面 → 數字，兩眼各一份。只用快的找法，`quads` 是找到但認不出編號的四邊形數。"""
    det, out = TagDetector(None), {}
    for eye, img in (("left", left), ("right", right)):
        gray = det.prepare(img)
        one: dict = {"light": light(gray)}
        for name, g in (("as_is", gray), ("mirrored", np.ascontiguousarray(gray[:, ::-1]))):
            sides: dict[int, float] = {}
            quads = 0
            soft = cv2.GaussianBlur(g, (0, 0), SHARPEN_SIGMA_PX)
            for finder, image in ((det._finders[1][0], g), (det._sharp_finder, cv2.addWeighted(g, 1 + SHARPEN_GAIN, soft, -SHARPEN_GAIN, 0))):
                found, ids, rejected = finder.detectMarkers(image)
                quads = max(quads, len(rejected))
                for q, i in zip(found, [] if ids is None else np.asarray(ids).ravel()):
                    q = np.asarray(q, dtype=np.float64).reshape(4, 2)
                    sides.setdefault(int(i), round(float(np.mean(np.linalg.norm(q - np.roll(q, 1, axis=0), axis=1))), 1))
            one[name] = {"side_px": sides, "quads": quads}
        out[eye] = one
    return out


def scan(source, status_fn, angles, move, n: int = 2, per_angle_s: float = 6.0, max_s: float = 90.0, tol_deg: float = 1.5, clock=time.monotonic, *, axis: str = "pitch") -> list[dict]:
    """頭逐一停在 `angles`（度；`axis` 是 "pitch" 總俯仰或 "head_yaw" 左右），每個角度收 `n` 張左右眼灰階畫面。**只收不算**，鏡頭關掉之後再交給 `scan_report`。

    `move(角度)` 由呼叫端提供：只送出指令、馬上回來；沒到之前約每秒會再叫一次。這裡不直接動頭。
    只收讀回值離目標 `tol_deg` 以內的畫面。鏡頭由呼叫端開、呼叫端關（要用 `finally`）；總共超過 `max_s` 就不再往下。
    """
    t0, out = clock(), []
    for a in angles:
        left_s = max_s - (clock() - t0)
        if left_s <= 0:
            break
        t1, frames, why = clock(), [], "not_reached"
        while len(frames) < n and clock() - t1 < min(per_angle_s, left_s):
            move(a)
            got, bad = collect(source, status_fn, n - len(frames), 1.0, clock, keep=both_eyes)
            near = [(f, h) for f, h in got if abs(getattr(h, axis) - a) <= tol_deg]
            frames += near
            why = bad or ("not_reached" if len(near) < len(got) else why)
        out.append({"target_deg": a, "frames": frames, "incomplete": None if len(frames) >= n else why})
    return out


def scan_report(steps: list[dict]) -> list[dict]:
    """`scan` 的結果 → 每個角度一個 dict，只有數字。**先關鏡頭再呼叫**。

    畫面比 640 寬時，`small` 是縮到 640 寬再認一次：原生認得到、縮小認不到，就是解析度不夠。`match` 只看左眼，縮到 640 寬算。
    """
    out = []
    for step in steps:
        r = {"target_deg": step["target_deg"], "frames": len(step["frames"]), "incomplete": step["incomplete"], "head": _head([h for _, h in step["frames"]])}
        if step["frames"]:
            left, right = step["frames"][-1][0]
            r["full"] = look_numbers(left, right)
            small = [_narrow(e) for e in (left, right)]
            if left.shape[1] > WIDTH:
                r["small"] = look_numbers(*small)
            r["match"] = {"as_is": match(small[0]), "mirrored": match(np.ascontiguousarray(small[0][:, ::-1]))}
        out.append(r)
    return out


def _where(det: TagDetector, gray: np.ndarray) -> tuple[dict[int, float], dict[int, float]]:
    """正看、左右翻過來看，各認到的標籤中心橫向位置（像素，都換回 `gray` 自己的座標）。"""
    w = gray.shape[1]
    a = {i: float(q[:, 0].mean()) for i, q in det.corners(gray, IDS).items()}
    b = {i: w - 1 - float(q[:, 0].mean()) for i, q in det.corners(np.ascontiguousarray(gray[:, ::-1]), IDS).items()}
    return a, b


def facing_report(steps: list[dict], mirror: bool, swap_eyes: bool, sizes: dict[int, float]) -> dict:
    """頭左右轉幾度時收的畫面（`scan(..., axis="head_yaw")`）→ 取幀設定的左右對不對。**先關鏡頭再呼叫**。

    - `px_per_deg`：頭每往左轉 1°，標籤在畫面裡移動幾像素。畫面沒有左右相反時是**正的**（名目約 +9）。
      只靠讀回的頭角度，不靠標籤圖案、也不靠人說左右；所以分得出「畫面相反」和「紙印反了」。
    - `disparity_px`：同一張標籤在左眼的位置減右眼的位置。兩眼順序對時是**正的**（1.25 m 名目約 +23）；整張鏡像不會改變它。
    - `use`：該用的 `mirror`、`swap_eyes`；數字不夠清楚時是 None，不猜。
    - `static`：照 `use` 把畫面轉對之後，用頭在正中間那一站算的 `measure_uncalibrated`。
    """
    det = TagDetector(None)
    pts: dict[tuple[str, int], list[tuple[float, float]]] = {}
    disp: list[float] = []
    n = read_as_is = read_mirrored = 0
    for step in steps:
        for (left, right), head in step["frames"][:5]:
            at = []
            for eye, g in (("left", left), ("right", right)):
                a, b = _where(det, g)
                n, read_as_is, read_mirrored = n + 1, read_as_is + (len(a) == 2), read_mirrored + (len(b) == 2)
                at.append(a or b)
                for i, u in at[-1].items():
                    pts.setdefault((eye, i), []).append((head.head_yaw, u))
            disp += [at[0][i] - at[1][i] for i in at[0] if i in at[1]]
    slopes = []
    for v in pts.values():
        yaw, u = np.array(v).T
        if np.ptp(yaw) >= 8.0:
            slopes.append(float(np.polyfit(yaw, u, 1)[0]))
    out: dict = {"setting": {"mirror": mirror, "swap_eyes": swap_eyes}, "eye_pictures": n, "both_tags_read": {"as_is": read_as_is, "mirrored": read_mirrored},
                 "px_per_deg": [round(min(slopes), 2), round(max(slopes), 2)] if slopes else None,
                 "disparity_px": [round(min(disp), 1), round(max(disp), 1)] if disp else None,
                 "steps": [{"target_deg": s["target_deg"], "frames": len(s["frames"]), "incomplete": s["incomplete"]} for s in steps], "use": None}
    if len(slopes) != 4 or not disp or not 4.0 < min(map(abs, slopes)) or max(map(abs, slopes)) > 16.0 or min(slopes) * max(slopes) < 0:
        return out
    if min(map(abs, disp)) < 8.0 or min(disp) * max(disp) < 0:
        return out
    flip, exchange = slopes[0] < 0, disp[0] < 0
    out["use"] = {"mirror": mirror != flip, "swap_eyes": swap_eyes != exchange}
    # 畫面照頭的轉動擺正之後還是要翻過來才認得到：反的是紙，不是鏡頭
    out["print_mirrored"] = (read_as_is if flip else read_mirrored) > (read_mirrored if flip else read_as_is)
    middle = min(steps, key=lambda s: abs(s["target_deg"]))
    # 整張翻回來會把兩眼也對調，所以翻或換只做一樣時，左眼來自原本的右眼
    k = 1 if flip != exchange else 0
    turn = (lambda g: np.ascontiguousarray(g[:, ::-1])) if flip else (lambda g: g)
    out["static"] = measure_uncalibrated([(turn(f[k]), h) for f, h in middle["frames"]], sizes)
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
    got, res = {}, {}
    try:
        for mode in MODES:
            source = UvcStereoSource(mode=parse_mode(mode))
            try:
                got[mode] = collect(source, lambda: request_duckd({"cmd": "status"}), FRAMES, MAX_S, keep=both_eyes)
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
