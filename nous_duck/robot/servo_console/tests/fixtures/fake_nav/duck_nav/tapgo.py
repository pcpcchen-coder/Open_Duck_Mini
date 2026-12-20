"""**假的** duck_nav.tapgo（mock）：只給控制台的單元測試用，照 C 線定稿的格式（ADR-0030 §6）回 JSON。

**沒有任何真的規則**（不規劃、不預估不確定度、不開車）。真的在 nous_duck/robot/navigation/duck_nav/tapgo.py（C 線）。
特殊輸入（測錯誤處理用）：
- check：x < 0 → `too_far_uncertain`（帶 reach_at）；x == 97 → 用法錯（結束碼 2）。
- run：x == 99 → 一直跑到 stdin 關掉（result 的 cause 是 console_gone）；x == 98 → 印了 accepted 就結束、沒有 result（結束碼 3）；
  x == 96 → 出發前就失敗（busy）；其他 → 印幾筆 progress 後到達。
"""
import argparse
import json
import sys
import threading
import time
from pathlib import Path

MOCK = True


def out(d):
    sys.stdout.write(json.dumps({**d, "mock": MOCK}, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def at_of(s):
    return [float(v) for v in s.split(",")] if s else None


def pose_file(state):
    return Path(state) / "pose.json"


def start_of(state):
    p = pose_file(state)
    if not p.exists():
        return None
    return json.loads(p.read_text())


def check(state, x, y, yaw=None):
    st = start_of(state)
    if st is None:
        return {"ok": False, "code": "pose_unknown", "pose_why": "no_file", "message": "假的：不知道鴨子現在在哪"}
    base = {"start": st, "goal": {"at": [x, y], "yaw": yaw}, "path": [st["pose"][:2], [x, y]], "length_m": 1.0,
            "doors": [], "predicted_sigma_m": 0.1, "predicted_time_s": 20.0, "reach_m": None, "reach_at": None,
            "limit_sigma_m": 0.3, "suggest": None}
    if x < 0:
        return {**base, "ok": False, "code": "too_far_uncertain", "message": "假的：太遠", "reach_m": 0.5, "reach_at": [0.1, y]}
    return {**base, "ok": True, "code": None, "message": "假的：可以出發"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["check", "serve", "pose", "run"])
    ap.add_argument("pose_op", nargs="?")
    ap.add_argument("--map", required=True)
    ap.add_argument("--at")
    ap.add_argument("--state-dir", default="/nonexistent")
    ap.add_argument("--socket")
    a = ap.parse_args()
    at = at_of(a.at)
    if a.action == "check":
        if at[0] == 97:
            out({"ok": False, "error": {"code": "bad_input", "message": "假的：地圖讀不了"}})
            return 2
        r = check(a.state_dir, *at)
        out({**r, "socket": a.socket})
        return 0 if r["ok"] else 1
    if a.action == "serve":
        for line in sys.stdin:
            req = json.loads(line)
            out({**check(a.state_dir, *req["at"]), "id": req.get("id")})
        return 0
    if a.action == "pose":
        if a.pose_op == "show":
            st = start_of(a.state_dir)
            if st is None:
                out({"ok": False, "known": False, "code": "pose_unknown", "pose_why": "no_file", "message": "假的：還沒有記錄過位置", "busy": False})
                return 1
            out({"ok": True, "known": True, **st, "message": "假的", "busy": False})
            return 0
        st = {"pose": [0.6, 0.6, 0.0], "sigma_xy": 0.02, "sigma_yaw": 0.05, "source": "home"} if a.pose_op == "set-home" else \
            {"pose": at, "sigma_xy": 0.1, "sigma_yaw": 0.0873, "source": "user_set"}
        Path(a.state_dir).mkdir(parents=True, exist_ok=True)
        pose_file(a.state_dir).write_text(json.dumps(st))
        out({"ok": True, "known": True, **st, "written": True})
        return 0
    # run
    x, y = at[0], at[1]
    if x == 96:
        out({"type": "result", "ok": False, "code": "busy", "message": "假的：已經有任務在跑", "pose": None})
        return 1
    gone = threading.Event()

    def watch():
        for _ in sys.stdin:
            pass
        gone.set()

    threading.Thread(target=watch, daemon=True).start()
    out({"type": "accepted", **{k: v for k, v in check(a.state_dir, x, y).items() if k not in ("ok", "code", "message")},
         "time_limit_s": 60.0})
    if x == 98:
        return 3
    n = 0
    while x == 99 or n < 4:
        if gone.is_set():
            out({"type": "result", "ok": False, "code": None, "reason": "cancelled", "cause": "console_gone",
                 "message": "假的：控制台斷了，任務取消", "pose": None, "travel_m": 0.1, "final_yaw": None, "pose_written": True})
            return 1
        out({"type": "progress", "phase": "navigating", "pose": [0.1 * n, y, 0.0], "sigma_xy": 0.05, "sigma_yaw": 0.05,
             "travel_m": 0.1 * n, "remaining_m": 1.0, "t": n * 0.05})
        n += 1
        time.sleep(0.05)
    out({"type": "event", "event": "mission_done"})
    out({"type": "result", "ok": True, "code": None, "reason": None, "cause": None, "message": "假的：到了",
         "pose": {"pose": [x, y, 0.0], "sigma_xy": 0.1, "sigma_yaw": 0.06, "source": "mission_end"}, "travel_m": 1.0,
         "final_yaw": None, "pose_written": True, "mission_id": "mock-1"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
