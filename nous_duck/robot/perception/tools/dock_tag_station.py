"""充電座標籤的單站檢查（在 Pi 上跑）：重送 `dock_look`、到位後開 `dock_tag_check --no-calib` 看一次、收尾。影像不落地，只記數字。

**會動頭、會開鏡頭**：使用者在場、當場同意才跑。車不動。

    python3 tools/dock_tag_station.py far        # 記到 ~/duck/tag-check/far.log

到位要同時符合：`look.last.reached`、姿勢是 `dock_look`、讀回角度離目標 1.5° 以內（左右 2°），連續 3 次。只看 `look.at_pose` 不夠：
2026-12-25 前一版因此誤判沒到位，沒開鏡頭就結束。

驗證層級：這一版 2026-12-25 在鴨子上跑過兩次，都因 `dock_look` 不設定左右、頭偏 2.2° 與 3.4° 而中止，收尾正常、沒開鏡頭。
把擺頭換成 `duckd-ctl look`（左右固定 0°）後，其餘部分在 1.25 m 與 0.72 m 各正常跑完一次。途中收到停止信號的收尾只有單元測試。
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time

HOME = os.path.expanduser
CTL, PY = HOME("~/duck/duckd/duckd-ctl"), HOME("~/duck/perception-venv/bin/python")
CHECK = [PY, "-m", "duck_perception.dock_tag_check", "--no-calib", "--tag", "100:0.075", "--tag", "101:0.075"]
HOLD_S, REACH_S, CAMERA_S = 45, 18, 25


def ctl(*a: str) -> subprocess.CompletedProcess:
    return subprocess.run([CTL, *a], capture_output=True, text=True, timeout=5)


def snap() -> dict:
    d = json.loads(ctl("status").stdout)
    s, eyes = d["state"], d["eyes"]
    thr = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=5).stdout.strip()
    return {"thr": thr, "v": s["battery"]["voltage_v"], "faults": s["faults"], "pres": s["presence"], "trk": d["tracks"]["state"], "eng": d["engaged"],
            "act": d["head"]["actual_deg"], "look": d["head"]["look"], "ring": eyes.get("ring"), "cam": eyes.get("camera_streaming"), "lent": d["bus_lent"]}


def bad(s: dict) -> str | None:
    if s["thr"] != "throttled=0x0":
        return "throttled"
    if s["faults"]:
        return "faults"
    if s["pres"] != "idle":
        return f"presence:{s['pres']}"
    if s["trk"] != "off":
        return "tracks"
    return None if s["eng"] else "not engaged"


def at_pose(s: dict, before) -> bool:
    last, a = s["look"].get("last") or {}, s["act"]
    return bool(last.get("at") != before and last.get("pose") == "dock_look" and last.get("reached")
                and abs(a["neck_pitch"]) <= 1.5 and abs(a["head_pitch"] + 10) <= 1.5 and abs(a["head_yaw"]) <= 2)


def stop_camera(p: subprocess.Popen) -> None:
    p.send_signal(signal.SIGINT)
    try:
        p.wait(5)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()


def main(name: str) -> int:
    folder = HOME("~/duck/tag-check")
    os.makedirs(folder, exist_ok=True)
    log = open(os.path.join(folder, f"{os.path.basename(name)}.log"), "a", encoding="utf-8")  # 只有數字

    def say(k, v) -> None:
        line = json.dumps({"t": round(time.time(), 2), k: v}, ensure_ascii=False)
        print(line, flush=True)
        log.write(line + "\n")
        log.flush()

    stop, replies = threading.Event(), []

    def hold() -> None:
        end = time.monotonic() + HOLD_S
        while not stop.is_set() and time.monotonic() < end:
            r = ctl("head-look", "--release", "--dock-look")
            if not replies or r.returncode:
                replies.append((r.returncode, (r.stdout + r.stderr)[-400:]))
            stop.wait(1)

    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

    def quit_(*_):
        for g in signals:
            signal.signal(g, signal.SIG_IGN)  # 收尾途中不再被打斷：收尾沒做完，頭會一直留在 dock_look
        raise SystemExit(130)

    for g in signals:
        signal.signal(g, quit_)
    p = holder = None
    try:
        s = snap()
        say("before", s)
        why = bad(s) or ("bus_lent" if s["lent"] else None) or (None if s["v"] >= 7.4 else "low v")
        if why:
            say("abort", why)
            return 2
        before = (s["look"].get("last") or {}).get("at")
        holder = threading.Thread(target=hold)
        holder.start()
        t0, ok = time.monotonic(), 0
        while ok < 3:
            if time.monotonic() - t0 >= REACH_S:
                say("abort", {"not_at_pose": s, "hold": replies})
                return 3
            time.sleep(0.4)
            s = snap()
            if bad(s):
                say("abort", bad(s))
                return 2
            ok = ok + 1 if at_pose(s, before) else 0
        say("at_pose", {"after_s": round(time.monotonic() - t0, 1), **s})
        p = subprocess.Popen(CHECK, cwd=HOME("~/duck/d-line/perception"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        say("camera_pid", p.pid)
        t1 = time.monotonic()
        while p.poll() is None:
            s = snap()
            say("during", {k: s[k] for k in ("thr", "v", "act", "ring", "cam", "pres")})
            why = bad(s) or ("time" if time.monotonic() - t1 > CAMERA_S else None)
            if why:
                say("stop_camera", why)
                stop_camera(p)
                break
            time.sleep(0.5)
        out, err = p.communicate()
        say("camera", {"rc": p.returncode, "secs": round(time.monotonic() - t1, 1), "out": out.strip(), "err": err.strip()[-800:]})
        say("after", snap())
        return 0 if p.returncode == 0 else 1
    finally:
        stop.set()
        if p is not None and p.poll() is None:
            stop_camera(p)
        # 先等重送停下，再放開姿勢；順序反過來頭又會回去
        if holder is not None:
            holder.join()
            r = ctl("head-look", "--release")
            say("release", [r.returncode, (r.stdout + r.stderr)[-200:]])
            time.sleep(7)
        say("end", snap())
        say("hold", replies[:4])
        log.close()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("用法：dock_tag_station.py 站名（會動頭、會開鏡頭）")
    raise SystemExit(main(sys.argv[1]))
