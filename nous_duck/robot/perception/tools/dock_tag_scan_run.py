"""充電座標籤診斷的執行程式（在 Pi 上跑）：動頭、監看、收尾在這裡，看與算用 `duck_perception.dock_tag_why`。只印數字。

**會動頭、會開鏡頭**：使用者在場、當場同意才跑。車不動。

    cd ~/duck/d-line/perception && PYTHONPATH=. ~/duck/perception-venv/bin/python tools/dock_tag_scan_run.py pitch    # 總俯仰 −25°～+15° 每 5°，原生畫面
    cd ~/duck/d-line/perception && PYTHONPATH=. ~/duck/perception-venv/bin/python tools/dock_tag_scan_run.py facing   # 左右 0°、−8°、+8°，平常的 640×360：判斷畫面左右對不對

- 每次讀狀態都檢查：電源（throttled 要是 0）、舵機故障、有沒有人在對話、履帶沒出力、頭有接手。不對就中止、關鏡頭、頭回對話姿勢。
- 收到 INT、TERM、HUP 也會先關鏡頭、頭回對話姿勢再結束。

驗證層級：這一版的 `facing` 2026-12-25 在鴨子上**跑過兩次**，正常結束。`pitch` 是 A 線的原版當天在鴨子上跑過一次，
整理後的這一版只有單元測試（假的頭與鏡頭）。中途中止的收尾也只有單元測試。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

from duck_perception import dock_tag_why as why
from duck_perception.dock_tag_check import _stop_on_signals

CTL = os.path.expanduser("~/duck/duckd/duckd-ctl")
TALK = (5, 20)  # 對話姿勢：脖子、頭（度）
SIZES = {100: 0.075, 101: 0.075}
PITCH_MODE, FACING_MODE = "2560x720:MJPG:30", "1280x360:YUYV:20"
T0 = time.monotonic()


def say(k: str, **v) -> None:
    print(json.dumps({"t": round(time.monotonic() - T0, 1), "k": k, **v}, ensure_ascii=False), flush=True)


def look(neck: float, head: float, yaw: float, hold_s: float) -> None:
    r = subprocess.run([CTL, "look", "--neck-pitch", str(neck), "--head-pitch", str(head), "--head-yaw", str(yaw), "--head-roll", "0", "--hold", str(hold_s)],
                       capture_output=True, text=True, timeout=5)
    if r.returncode or '"ok": false' in r.stdout:
        raise SystemExit("look 失敗：" + (r.stdout + r.stderr)[-300:])


def move_pitch(p: float) -> None:
    h = max(float(p), -15.0)  # 頭最多低 15°，其餘由脖子低
    look(p - h, h, 0, 6)


def move_yaw(a: float) -> None:
    look(0, -10, a, 6)


def bad(s: dict | None) -> str | None:
    if not s or not s.get("ok"):
        return "no_status"
    if (s.get("pi_power") or {}).get("throttled") != 0:
        return "throttled"
    if s["state"]["faults"]:
        return "faults"
    if s["state"]["presence"] != "idle":
        return f"presence_{s['state']['presence']}"
    if s["tracks"]["state"] != "off":
        return "tracks"
    return None if s["engaged"] else "not_engaged"


class Watch:
    """讀 duckd 狀態，順便檢查；不對就中止。"""

    def __init__(self, ask) -> None:
        self.ask, self.last, self.volts, self.rings = ask, -10.0, [], []

    def __call__(self) -> dict:
        s = self.ask()
        why_not = bad(s)
        if why_not:
            say("abort", why=why_not)
            raise SystemExit(3)
        t, ring = time.monotonic(), s["eyes"].get("ring")
        self.volts.append(s["state"]["battery"]["voltage_v"])
        if not self.rings or self.rings[-1][1] != ring:
            self.rings.append((round(t - T0, 1), ring))
        if t - self.last > 2:
            self.last = t
            say("head", deg=s["head"]["actual_deg"], v=self.volts[-1], ring=ring)
        return s


def run(open_source, ask, first_move, look_through, settle_s: float = 2.0):
    """`look_through(鏡頭, 讀狀態)` 只收畫面。回它的結果；不管怎麼結束，都先關鏡頭、再讓頭回對話姿勢。"""
    watch = Watch(ask)
    watch()
    source, t = None, 0.0
    try:
        first_move()
        time.sleep(settle_s)
        watch()
        try:
            t = time.monotonic()
            source = open_source()
            say("camera_open")
            got = look_through(source, watch)
        finally:
            if source is not None:
                source.close()
                say("camera_closed", open_s=round(time.monotonic() - t, 1))
    finally:
        try:
            look(*TALK, 0, 1)
        finally:
            say("head_back")
    say("summary", vmin=min(watch.volts), rings=watch.rings)
    return got


def pitch(open_source, ask, angles=tuple(range(-25, 16, 5))) -> None:
    steps = run(open_source, ask, lambda: move_pitch(angles[0]), lambda src, st: why.scan(src, st, angles, move_pitch))
    for r in why.scan_report(steps):
        print(json.dumps(r, ensure_ascii=False), flush=True)


def facing(open_source, ask, still_frames: int = 30) -> None:
    def through(src, st):
        middle = why.scan(src, st, [0], move_yaw, n=still_frames, per_angle_s=12.0, max_s=12.0, axis="head_yaw")
        return middle + why.scan(src, st, [-8, 8], move_yaw, n=5, max_s=12.0, axis="head_yaw"), src.mirror, src.swap_eyes

    steps, mirror, swap = run(open_source, ask, lambda: move_yaw(0), through)
    print(json.dumps(why.facing_report(steps, mirror, swap, SIZES), ensure_ascii=False), flush=True)


def main(argv: list[str]) -> int:  # pragma: no cover - 要真的鏡頭與 duckd
    from duck_perception.camera_service import read_privacy
    from duck_perception.eyes_gate import request_duckd
    from duck_perception.live import parse_mode
    from duck_perception.uvc import UvcStereoSource

    if argv not in (["pitch"], ["facing"]):
        print("用法：dock_tag_scan_run.py pitch｜facing（會動頭、會開鏡頭）", file=sys.stderr)
        return 2
    p = read_privacy()
    if not p.camera or p.mode not in ("normal", "guest", "night"):
        print("隱私設定不准開鏡頭", file=sys.stderr)
        return 1
    _stop_on_signals()
    what, mode = (pitch, PITCH_MODE) if argv == ["pitch"] else (facing, FACING_MODE)
    what(lambda: UvcStereoSource(mode=parse_mode(mode)), lambda: request_duckd({"cmd": "status"}))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
