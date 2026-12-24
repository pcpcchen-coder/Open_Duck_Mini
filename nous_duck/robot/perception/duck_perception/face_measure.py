"""看臉功能的實機量測（限時）：只印數字，不存影像、不寫檔、不送給 duckd。**每次都要使用者同意開鏡頭才跑。**

    python -m duck_perception.face_measure watch --seconds 1800     # 溫度、負載、誤報、走進畫面
    python -m duck_perception.face_measure compare --seconds 60     # 同一張畫面同時用 320 與 640 寬偵測

- `watch` 跑的就是 `camera_service` 的看臉（同樣的隱私、休息時段、任務、眼睛檢查與防抖），只是結果拿來數，不送出去。
- 會向常駐的鏡頭服務借鏡頭（`camera_lock`），不用先停服務；結束、Ctrl-C 或當掉時自動歸還。
- Pi 溫度到 80 °C，或 `get_throttled` 不是 0（含開機以來）就自己停下並關鏡頭；一開始就不是 0 時不開鏡頭。讀不到時印 null、不會停。

這裡會印出「第幾秒變成看到臉」，因為這是使用者同意的量測；常駐服務不記這個。
"""

from __future__ import annotations

import argparse
import json
import signal
import statistics
import sys
import time
from pathlib import Path
from typing import Callable

MAX_WATCH_S, MAX_COMPARE_S = 3600.0, 300.0
TEMP_LIMIT_C = 80.0
WIDTHS = (320, 640)


def _median(xs: list[float]) -> float | None:
    return round(statistics.median(xs), 1) if xs else None


def read_board() -> dict:
    """Pi 的溫度與降頻旗標；讀不到是 None。"""
    from .camera_service import add_settings_path

    out: dict = {"temp_c": None, "throttled": None}
    try:
        out["temp_c"] = round(int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000.0, 1)
    except (OSError, ValueError):
        pass
    try:
        add_settings_path()
        from duck_settings.sysinfo import throttled  # noqa: PLC0415

        t = throttled()
        if t.get("known"):
            out["throttled"] = t.get("value") or ("now" if t.get("now") else "0x0")
    except Exception:  # noqa: BLE001 讀不到就說不知道
        pass
    return out


def board_problem(b: dict) -> str | None:
    if b["temp_c"] is not None and b["temp_c"] >= TEMP_LIMIT_C:
        return f"溫度 {b['temp_c']} °C"
    if b["throttled"] not in (None, "0x0"):
        return f"get_throttled={b['throttled']}"
    return None


class Tally:
    """數 `watch` 的結果。`wrap` 包住偵測器，`on_state` 接鏡頭服務要送的 `face_state`。"""

    def __init__(self, clock: Callable[[], float], out: Callable[[str], None]) -> None:
        self.clock, self.out, self.t0 = clock, out, clock()
        self.frames = self.hits = self.seen_events = 0
        self.ms: list[float] = []
        self._key: tuple | None = None
        self._run_start: float | None = None  # 這一段連續偵測到臉的第一張
        self._last_hit: float | None = None

    def wrap(self, inner):
        tally = self

        class Counted:
            def detect(self, image):
                t = time.perf_counter()
                found = inner.detect(image)
                tally.ms.append((time.perf_counter() - t) * 1000)
                tally.frames += 1
                if found:
                    now = tally.clock()
                    tally.hits += 1
                    if tally._last_hit is None or now - tally._last_hit > 2.0:
                        tally._run_start = now
                    tally._last_hit = now
                return found

        return Counted()

    def on_state(self, m: dict) -> None:
        key = (m["seen"], m["bearing"], m["why"], m["camera"])
        if key == self._key:
            return
        now = self.clock()
        row = {"t_s": round(now - self.t0, 1), "seen": m["seen"], "bearing": m["bearing"], "why": m["why"], "camera": m["camera"]}
        if m["seen"] is True and (self._key is None or self._key[0] is not True):
            self.seen_events += 1
            row["after_first_hit_s"] = None if self._run_start is None else round(now - self._run_start, 2)
        self._key = key
        self.out(json.dumps(row, ensure_ascii=False))


def watch(svc, tally: Tally, seconds: float, *, board: Callable[[], dict] = read_board, should_stop: Callable[[], bool] = lambda: False,
          clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
          cpu_clock: Callable[[], float] = time.process_time, report_s: float = 10.0, check_s: float = 2.0) -> dict:
    """跑到時間到、被叫停或板子過熱。回傳總結；鏡頭一定會關。"""
    first = board()
    problem = board_problem(first)
    if problem:
        return {"ok": False, "stopped": f"沒開鏡頭：{problem}", **first}
    seconds = min(float(seconds), MAX_WATCH_S)
    t0, c0 = clock(), cpu_clock()
    state = {"check": t0 + check_s, "report": t0 + report_s, "stopped": None, "max_temp": first["temp_c"], "n": 0, "cpu": c0, "t": t0}

    def done() -> bool:
        now = clock()
        if now >= state["check"]:
            state["check"] = now + check_s
            b = board()
            if b["temp_c"] is not None:
                state["max_temp"] = max(state["max_temp"] or 0.0, b["temp_c"])
            bad = board_problem(b)
            if now >= state["report"] or bad:
                state["report"] = now + report_s
                c = cpu_clock()
                tally.out(json.dumps({"t_s": round(now - t0), **b, "detect_hz": round((tally.frames - state["n"]) / max(now - state["t"], 1e-6), 1),
                                      "detect_ms": _median(tally.ms[state["n"]:]), "hits": tally.hits, "seen_events": tally.seen_events,
                                      "cpu_pct": round((c - state["cpu"]) / max(now - state["t"], 1e-6) * 100)}, ensure_ascii=False))
                state.update(n=tally.frames, cpu=c, t=now)
            if bad:
                state["stopped"] = bad
        if should_stop():
            state["stopped"] = "被叫停"
        return state["stopped"] is not None or now - t0 >= seconds

    svc.run(done, sleep)
    wall = max(clock() - t0, 1e-6)
    return {"ok": state["stopped"] is None, "stopped": state["stopped"], "seconds": round(wall, 1), "detections": tally.frames,
            "frames_with_face": tally.hits, "seen_events": tally.seen_events, "detect_ms_median": _median(tally.ms),
            "cpu_pct_of_one_core": round((cpu_clock() - c0) / wall * 100), "max_temp_c": state["max_temp"], "last_error": svc.counters.last_error}


def compare(source, detectors: dict[int, object], seconds: float, *, clock: Callable[[], float] = time.monotonic,
            should_stop: Callable[[], bool] = lambda: False) -> dict:
    """同一張左眼畫面依序給每個偵測器。青色環確認之後才開始算。"""
    from .target import to_bearing
    from .uvc import CameraError

    seconds = min(float(seconds), MAX_COMPARE_S)
    ms: dict[int, list[float]] = {w: [] for w in detectors}
    yaw: dict[int, list[float]] = {w: [] for w in detectors}
    combos: dict[str, int] = {}
    n, t0, error = 0, None, None
    try:
        while not should_stop():
            if not source.ring_confirmed:
                source.grab()
                continue
            t0 = clock() if t0 is None else t0
            if clock() - t0 >= seconds:
                break
            source.grab()  # 偵測比鏡頭慢：先丟掉緩衝裡的一張
            f = source.read()
            if f is None:
                continue
            n += 1
            hit = []
            for w, det in detectors.items():
                a = time.perf_counter()
                found = det.detect(f.left)
                ms[w].append((time.perf_counter() - a) * 1000)
                if found:
                    hit.append(w)
                    yaw[w].append(to_bearing(max(found, key=lambda d: d.width_px), source.model).yaw * 57.29577951308232)
            key = "+".join(map(str, hit)) or "none"
            combos[key] = combos.get(key, 0) + 1
    except CameraError as exc:
        error = str(exc)
    finally:
        source.close()
    return {"ok": error is None, "error": error, "seconds": 0.0 if t0 is None else round(clock() - t0, 1), "frames": n, "hit_by": combos,
            **{str(w): {"hits": len(yaw[w]), "rate": round(len(yaw[w]) / n, 3) if n else None, "ms_median": _median(ms[w]),
                        "camera_yaw_deg_median": _median(yaw[w])} for w in detectors}}


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - 要真的鏡頭與 duckd
    p = argparse.ArgumentParser(description="看臉功能的實機量測（限時、只印數字；使用者同意開鏡頭才跑）")
    p.add_argument("what", choices=("watch", "compare"))
    p.add_argument("--seconds", type=float, required=True)
    p.add_argument("--settings-dir", type=Path, default=None)
    a = p.parse_args(argv)

    import cv2

    from .face_detect import DownscaledDetector, ModelMissing, YuNetDetector, detect_size
    from .uvc import DEFAULT_MODE, CameraError, UvcStereoSource

    stop: list[int] = []
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda *_: stop.append(1))
    cv2.setNumThreads(1)

    def out(text: str) -> None:
        print(text, flush=True)

    if a.what == "watch":
        from .camera_lock import BorrowLock
        from .camera_service import build_service

        tally = Tally(time.monotonic, out)
        # 自己就是借用的那一方，所以不用再看有沒有別人要借；沒有校正檔＝不跑前方障礙
        svc = build_service(None, "face_measure", send_front=lambda m: None, send_face=tally.on_state, settings_dir=a.settings_dir, face=True,
                            lock=BorrowLock, borrowed_fn=lambda: False, wrap_detector=tally.wrap)
        result = watch(svc, tally, a.seconds, should_stop=lambda: bool(stop))
    else:
        bad = board_problem(read_board())
        if bad:
            print(f"沒開鏡頭：{bad}", file=sys.stderr)
            return 2
        eye = DEFAULT_MODE.eye_size
        try:
            dets = {w: DownscaledDetector(YuNetDetector(detect_size(eye, w)), eye) for w in WIDTHS}
            src = UvcStereoSource(mode=DEFAULT_MODE)
        except (ModelMissing, CameraError) as exc:
            print(f"沒開鏡頭：{exc}", file=sys.stderr)
            return 2
        result = compare(src, dets, a.seconds, should_stop=lambda: bool(stop))
        result.update(read_board())
    out(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
