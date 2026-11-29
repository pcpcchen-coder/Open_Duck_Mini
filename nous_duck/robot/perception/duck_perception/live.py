"""真鏡頭的限時測試：人臉 → 方位 → （可選）送給 duckd 的 `face` 觀測。**只在使用者知情時跑，不是常駐服務。**

    python -m duck_perception.live --seconds 60 [--send] [--detect-hz 5]

- 鏡頭用 `uvc.UvcStereoSource`（預設 YUYV 640×240、20 fps，每眼 320×240）。每一張都抓（避免拿到舊畫面），
  只有 `--detect-hz` 那幾張轉換並偵測人臉（只用左眼）。
- 每秒印一行數字：實際幀率、偵測耗時、人臉數、方位、畫面正不正、這個行程用的 CPU。**不印、不存、不送任何影像。**
- `--send`：把方位送到 duckd（UDP 127.0.0.1:8793，`kind: face`），並每秒送來源狀態（`kind: status`，`source: face`）；
  結束或鏡頭掉線時送 `ok: false`。duckd 只在被要求追臉時才用 `face`（目前不會在對話中自己用，見驗證紀錄）。
- 有時間上限（最多 600 秒），時間到就關鏡頭。

鏡頭開著的提示（眼睛外環、渲染程式當掉就關鏡頭，ADR-0013 §2.3）**還沒接**，所以這個工具不做成服務、不開機啟動。
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
from dataclasses import dataclass, field

from .face_detect import eyes_above_mouth
from .link import UdpTargetSender
from .pipeline import FacePipeline
from .target import FaceTargetTracker
from .uvc import CameraError, CameraLost, StereoMode, UvcStereoSource

MAX_SECONDS = 600.0


@dataclass
class Second:
    frames: int = 0
    detections: int = 0
    detect_ms: list[float] = field(default_factory=list)
    faces: int = 0
    upright: int = 0
    inverted: int = 0
    yaw_deg: float | None = None
    pitch_deg: float | None = None


def run(source, detector, seconds: float, detect_hz: float, sender: UdpTargetSender | None = None,
        clock=time.monotonic, cpu_clock=time.process_time, out=print, status_detail: str = "camera test run (user present)") -> dict:
    """主迴圈（可注入假的來源與偵測器做測試）。回傳總結（只有數字）。"""
    seconds = min(float(seconds), MAX_SECONDS)
    pipe = FacePipeline(source, detector, FaceTargetTracker(), sender)
    t0, c0 = clock(), cpu_clock()
    next_detect, next_report = t0, t0 + 1.0
    sec = Second()
    totals = {"frames": 0, "detections": 0, "frames_with_face": 0, "upright": 0, "inverted": 0, "detect_ms": [], "sent": 0}
    result = {"ok": True, "error": None}
    c_last, t_last = c0, t0
    if sender is not None:
        sender.send_status("face", True, bool(source.mock), status_detail)
    try:
        while True:
            now = clock()
            if now - t0 >= seconds:
                break
            if not source.grab():
                continue
            sec.frames += 1
            totals["frames"] += 1
            if now >= next_detect:
                next_detect = max(next_detect + 1.0 / detect_hz, now)
                frame = source.retrieve()
                if frame is not None:
                    d0 = time.perf_counter()
                    r = pipe.process(frame)
                    ms = (time.perf_counter() - d0) * 1000
                    sec.detections += 1
                    sec.detect_ms.append(ms)
                    totals["detections"] += 1
                    totals["detect_ms"].append(ms)
                    if r.detections:
                        sec.faces = max(sec.faces, len(r.detections))
                        totals["frames_with_face"] += 1
                        best = max(r.detections, key=lambda d: d.score)
                        up = eyes_above_mouth(best)
                        if up is True:
                            sec.upright += 1
                            totals["upright"] += 1
                        elif up is False:
                            sec.inverted += 1
                            totals["inverted"] += 1
                    if r.target is not None:
                        sec.yaw_deg = round(math.degrees(r.target.bearing_yaw_rad), 1)
                        sec.pitch_deg = round(math.degrees(r.target.bearing_pitch_rad), 1)
            if now >= next_report:
                c, t = cpu_clock(), clock()
                cpu = (c - c_last) / max(t - t_last, 1e-6) * 100
                c_last, t_last = c, t
                out(json.dumps({
                    "t_s": round(now - t0, 1), "fps": sec.frames, "detect_n": sec.detections,
                    "detect_ms": round(statistics.fmean(sec.detect_ms), 1) if sec.detect_ms else None,
                    "faces": sec.faces, "upright": sec.upright, "inverted": sec.inverted,
                    "yaw_deg": sec.yaw_deg, "pitch_deg": sec.pitch_deg, "cpu_pct": round(cpu),
                }, ensure_ascii=False))
                if sender is not None:
                    sender.send_status("face", True, bool(source.mock), status_detail)
                sec = Second()
                next_report += 1.0
    except CameraLost as e:
        result = {"ok": False, "error": str(e)}
        out(f"鏡頭掉線：{e}")
    finally:
        source.close()
        if sender is not None:
            sender.send_status("face", False, bool(source.mock), "camera off" if result["ok"] else f"camera lost: {result['error']}"[:80])
            totals["sent"] = sender.sent
    wall = max(clock() - t0, 1e-6)
    ms = totals.pop("detect_ms")
    return {
        **result,
        "seconds": round(wall, 1),
        "fps": round(totals["frames"] / wall, 1),
        "detect_hz": round(totals["detections"] / wall, 2),
        "detect_ms_median": round(statistics.median(ms), 1) if ms else None,
        "detect_ms_p90": round(sorted(ms)[int(0.9 * (len(ms) - 1))], 1) if ms else None,
        "cpu_pct_of_one_core": round((cpu_clock() - c0) / wall * 100),
        **totals,
    }


def parse_mode(text: str) -> StereoMode:
    """`640x240:YUYV:20` → StereoMode。"""
    size, fourcc, fps = text.split(":")
    w, h = (int(x) for x in size.lower().split("x"))
    return StereoMode(w, h, fourcc.upper(), int(fps))


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - 需要真的鏡頭
    ap = argparse.ArgumentParser(description="真鏡頭的限時人臉方位測試（使用者知情時才跑；不存任何影像）")
    ap.add_argument("--seconds", type=float, default=60.0, help=f"跑多久（最多 {MAX_SECONDS:g} 秒）")
    ap.add_argument("--detect-hz", type=float, default=5.0)
    ap.add_argument("--mode", default="640x240:YUYV:20", help="併排影像的模式，例如 640x240:YUYV:20、1280x480:MJPG:30")
    ap.add_argument("--no-mirror", dest="mirror", action="store_false", help="不把鏡頭的左右鏡像翻回來（預設翻回來，2026-11-29 實機量到）")
    ap.add_argument("--swap-eyes", action="store_true", help="左右兩半對調（遮鏡頭檢查的結果）")
    ap.add_argument("--rotate-180", action="store_true", help="畫面轉 180°（畫面上下顛倒時）")
    ap.add_argument("--fit", choices=("squash", "crop"), default="crop", help="小畫面怎麼從原生畫面來的（camera_check --aspect 的結果）")
    ap.add_argument("--threads", type=int, default=1, help="OpenCV 執行緒數（Pi 上 CPU 很緊，預設 1）")
    ap.add_argument("--send", action="store_true", help="把方位與來源狀態送給 duckd（UDP 127.0.0.1:8793）")
    a = ap.parse_args(argv)

    import cv2

    from .face_detect import ModelMissing, YuNetDetector

    cv2.setNumThreads(a.threads)
    try:
        src = UvcStereoSource(mode=parse_mode(a.mode), mirror=a.mirror, swap_eyes=a.swap_eyes, rotate_180=a.rotate_180, fit=a.fit)
    except CameraError as e:
        print(f"鏡頭開不起來：{e}", file=sys.stderr)
        return 2
    try:
        det = YuNetDetector(src.mode.eye_size)
    except ModelMissing as e:
        src.close()
        print(str(e), file=sys.stderr)
        return 2
    print(f"鏡頭 {src.node}：{src.actual}；每眼 {src.mode.eye_size}，名目 fx={src.model.fx:.0f} fy={src.model.fy:.0f}（未校準）", file=sys.stderr)
    sender = UdpTargetSender() if a.send else None
    summary = run(src, det, a.seconds, a.detect_hz, sender)
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary["ok"] else 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
