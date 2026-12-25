"""真鏡頭的數字檢查（使用者在場時跑；只印數字，不存、不送、不顯示任何影像）。

    python -m duck_perception.camera_check stats  [--seconds 3]   # 幀率、兩眼亮度與清晰度、左右相關、左右位移的正負號
    python -m duck_perception.camera_check cover  [--eye left]    # 請人遮住鴨子的一邊鏡頭，看哪一半變暗（決定 --swap-eyes）
    python -m duck_perception.camera_check aspect [--mode …]      # 每一眼是「整張縮小」「裁中間再縮小」還是「只取中間」（決定 --fit）
    python -m duck_perception.camera_check ring                   # 故意不告訴 duckd 鏡頭開了，看鏡頭會不會自己關（約 3 秒）

`ring` 期間鏡頭開著而眼睛**沒有**提示，跑之前要先跟使用者講清楚。它不是旁路：少了提示，鏡頭只會更早關。

畫面正不正（上下顛倒）用 `duck_perception.live` 的 `upright`／`inverted` 計數：有人站在鏡頭前時，偵測到的兩眼應該在嘴角上面。
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time

from . import camera_checks as cc
from .eyes_gate import RING_NOT_SHOWN
from .uvc import DEFAULT_MODE_TEXT, MEASURED_MIRRORED, CameraBlocked, CameraError, StereoMode, UvcStereoSource
from .live import parse_mode


def _grab_stats(src: UvcStereoSource, seconds: float) -> dict:
    t0 = time.monotonic()
    n = 0
    lb, rb, ls, rs, corr, shifts = [], [], [], [], [], []
    while time.monotonic() - t0 < seconds:
        f = src.read()
        if f is None:
            continue
        n += 1
        if n % 4:  # 每 4 張算一次，省 CPU
            continue
        gl, gr = cc.to_gray(f.left), cc.to_gray(f.right)
        lb.append(cc.brightness(gl))
        rb.append(cc.brightness(gr))
        ls.append(cc.sharpness(gl))
        rs.append(cc.sharpness(gr))
        corr.append(cc.correlation(gl, gr))
        shifts.append(cc.stereo_shift(gl, gr))
    wall = time.monotonic() - t0
    med = lambda xs: round(statistics.median(xs), 2) if xs else None  # noqa: E731
    return {
        "frames": n, "fps": round(n / wall, 1),
        "brightness": [med(lb), med(rb)], "sharpness": [med(ls), med(rs)], "lr_correlation": med(corr),
        "shift_dx_px": med([s.dx for s in shifts]), "shift_dy_px": med([s.dy for s in shifts]), "shift_peak": med([s.peak for s in shifts]),
    }


def cmd_stats(a) -> dict:
    src = UvcStereoSource(mode=parse_mode(a.mode), mirror=a.mirror, swap_eyes=a.swap_eyes, rotate_180=a.rotate_180)
    try:
        s = _grab_stats(src, a.seconds)
    finally:
        src.close()
    dx = s["shift_dx_px"]
    if dx is None or s["shift_peak"] is None or s["shift_peak"] < 0.05 or abs(dx) < 0.5:
        s["order"] = "判斷不了（畫面太遠、太平或在動）"
    else:
        s["order"] = "左右沒接反（右眼畫面偏左）" if dx < 0 else "可能接反（右眼畫面偏右）：用 cover 再確認"
    return s


def cmd_cover(a) -> dict:
    src = UvcStereoSource(mode=parse_mode(a.mode), mirror=a.mirror, swap_eyes=a.swap_eyes, rotate_180=a.rotate_180)
    side = "左" if a.eye == "left" else "右"
    try:
        print("1/2 先量沒遮的亮度（3 秒）…", file=sys.stderr, flush=True)
        b = _grab_stats(src, 3.0)
        before, before_sharp = b["brightness"], b["sharpness"]
        print(f"2/2 請站在鴨子**背後**、和牠看同一個方向，用手遮住你**{side}手邊**那顆鏡頭；{a.wait:g} 秒後量 3 秒", file=sys.stderr, flush=True)
        t_end = time.monotonic() + a.wait
        while time.monotonic() < t_end:
            src.grab()  # 一直抓，免得拿到舊畫面
        c = _grab_stats(src, 3.0)
        after, after_sharp = c["brightness"], c["sharpness"]
    finally:
        src.close()
    rb = cc.covered_half(tuple(before), tuple(after))
    r = cc.covered_half(tuple(before_sharp), tuple(after_sharp))  # 自動曝光會補亮度，所以用清晰度判斷
    out = {"asked_to_cover": a.eye, "brightness_before": before, "brightness_after": after,
           "sharpness_before": before_sharp, "sharpness_after": after_sharp,
           "sharpness_drop": [r.left_drop, r.right_drop], "brightness_drop": [rb.left_drop, rb.right_drop], "covered_half": r.covered}
    if r.covered is None:
        out["result"] = "分不出來（沒遮好或光線變了）：再試一次"
    elif r.covered == a.eye:
        out["result"] = "左右沒接反：不用 --swap-eyes" + ("（目前有加）" if a.swap_eyes else "")
    else:
        out["result"] = "左右接反：要加 --swap-eyes" + ("（目前已經加了，拿掉）" if a.swap_eyes else "")
    return out


def _one_left_eye(mode: StereoMode, rotate_180: bool, frames: int = 8):
    src = UvcStereoSource(mode=mode, rotate_180=rotate_180, fit="squash")
    try:
        f = None
        for _ in range(frames * 5):  # 前幾張可能是曝光還沒穩的
            g = src.read()
            if g is not None:
                f = g
                frames -= 1
                if frames <= 0:
                    break
        if f is None:
            raise CameraError(f"{mode} 讀不到畫面")
        return cc.to_gray(f.left)
    finally:
        src.close()


def cmd_aspect(a) -> dict:
    big = StereoMode(2560, 720, "MJPG", 30)  # AR0144 與之前那台都有；每眼原生 1280×720
    small = parse_mode(a.mode)
    n1 = _one_left_eye(big, a.rotate_180)
    s = _one_left_eye(small, a.rotate_180)
    n2 = _one_left_eye(big, a.rotate_180)
    still = cc.correlation(n1, n2)
    fit = cc.aspect_fit(n1, s)
    same_aspect = n1.shape[0] * s.shape[1] == n1.shape[1] * s.shape[0]
    cand = {k: v for k, v in fit.items() if not (same_aspect and k == "crop")}  # 寬高比相同時 crop＝squash
    ranked = sorted(cand, key=cand.get, reverse=True)
    best = ranked[0]
    out = {"native_eye": list(n1.shape[::-1]), "small_eye": list(s.shape[::-1]), "scene_still": round(still, 3), **fit}
    if still < 0.9 or fit[best] < 0.5:
        out["result"] = "判斷不了（場景在動或太暗）：對著不動的東西再試"
    elif len(ranked) > 1 and cand[best] - cand[ranked[1]] < 0.03:
        out["result"] = "差不多，判斷不了"
    elif best == "center":
        out["result"] = "只取中間、沒縮放（視角變小）：這個模式不建議用"
    else:
        out["result"] = f"--fit {best}"
    return out


def ring_test(open_source, limit_s: float = 6.0, clock=time.monotonic) -> dict:
    """不讓 duckd 知道鏡頭開了，環就不會變青色：鏡頭要自己關。`open_source(announce)` 開鏡頭。"""
    src = open_source(lambda ok, detail: None)
    t0 = clock()
    try:
        while clock() - t0 < limit_s:
            src.grab()
    except CameraBlocked as exc:
        ok = exc.kind == RING_NOT_SHOWN
        return {"ok": ok, "closed_after_s": round(clock() - t0, 2), "kind": exc.kind, "why": str(exc)}
    finally:
        src.close()
    return {"ok": False, "closed_after_s": None, "kind": None, "why": f"{limit_s:g} 秒內沒有自己關，由程式關掉"}


def cmd_ring(a) -> dict:  # pragma: no cover - 需要真的鏡頭
    return ring_test(lambda announce: UvcStereoSource(mode=parse_mode(a.mode), announce=announce))


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - 需要真的鏡頭
    ap = argparse.ArgumentParser(description="真鏡頭的數字檢查（只印數字；使用者在場時跑）")
    ap.add_argument("what", choices=("stats", "cover", "aspect", "ring"))
    ap.add_argument("--mode", default=DEFAULT_MODE_TEXT)
    ap.add_argument("--seconds", type=float, default=3.0)
    ap.add_argument("--eye", choices=("left", "right"), default="left", help="cover：請人遮鴨子的哪一邊")
    ap.add_argument("--wait", type=float, default=6.0, help="cover：給人去遮的時間（秒）")
    ap.add_argument("--mirror", action=argparse.BooleanOptionalAction, default=MEASURED_MIRRORED, help="把整張左右翻過來（預設不翻：2026-12-25 實機確認鏡頭送出的影像沒有鏡像）")
    ap.add_argument("--swap-eyes", action="store_true")
    ap.add_argument("--rotate-180", action="store_true")
    a = ap.parse_args(argv)
    import cv2

    cv2.setNumThreads(1)
    try:
        out = {"stats": cmd_stats, "cover": cmd_cover, "aspect": cmd_aspect, "ring": cmd_ring}[a.what](a)
    except CameraError as e:
        print(f"鏡頭：{e}", file=sys.stderr)
        return 2
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("ok", True) else 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
