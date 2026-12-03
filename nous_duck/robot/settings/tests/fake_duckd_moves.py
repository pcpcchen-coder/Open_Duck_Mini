"""假的 duckd 本機控制介面（**mock**），只為了測設定頁的「語音動作」區與試播。不是 duckd、不碰任何硬體。

照 A 線（duckd）2026-11-29 定的格式回答：
- `status`：多了 `moves`（頭部上限、動作庫名稱、讀到的 moves.json 版本）與 `try_move`（試播進度）
- `try_move`：`{"id": …}` 或 `{"move": …}`；回覆立刻回，不等播完
- `try_move_stop`

失敗情境用旁邊的控制檔（`<socket>.mode`）切換，內容是下面其中一個：
`ok`（預設）、`clamp`（成功但有被夾到）、`engaged`（頭有出力：status 多 `bounds_now_deg`）、`engage_failed`、`busy`、
`blocked`、`disabled`、`unavailable`（duckd 讀不到對應表，例如 Pi 上的 duck_settings 是舊版）、`no_moves`（舊版 duckd：
status 沒有 moves、不認得 try_move）。

成功的回覆照 A 線（duckd/moves.py 的 compile_move）帶 `slowed_steps`（哪幾步因為限速被拉長，從 0 算）與 `duration_s`
（實際總長）：這裡用同一個公式估（min-jerk 最大速度＝1.875 × 距離 ÷ 時間，限速 30°/s，從 0° 起算；動作庫的動作算 2 秒）。

    python tests/fake_duckd_moves.py --socket /tmp/x/duckd.sock --settings-dir /tmp/x/settings
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from duck_settings import moves as mv  # noqa: E402

#: duckd 預設上限換成度（limits.default_head_range；test_moves.py 核對過）
LIMITS = {"neck_pitch": [-18.0, 63.0], "head_pitch": [-43.0, 17.2], "head_yaw": [-45.0, 45.0], "head_roll": [-28.0, 28.0]}
GESTURES = ["look_around", "nod", "shake", "tilt"]
FAIL = {
    "engage_failed": "舵機控制台占著匯流排，不能接手頭部（模擬）",
    "busy": "已經有一個動作在播（模擬）",
    "blocked": "過熱保護中：頭部舵機 61 °C（模擬）",
    "disabled": "具名動作在設定裡關著（features.gestures）（模擬）",
    "unavailable": "匯入不了 duck_settings.moves（Pi 上的設定頁程式是舊版）（模擬）",
}
SPEED_DEG_S = 30.0
MIN_JERK_PEAK = 1.875
#: 頭有出力時，以接手位置算出的實際可動範圍（模擬：接手位置 head_pitch +20.8°、視窗 35°）
BOUNDS_NOW = {"neck_pitch": [-18.0, 35.0], "head_pitch": [-14.2, 17.2], "head_yaw": [-35.0, 35.0], "head_roll": [-28.0, 28.0]}


def estimate(move: dict) -> tuple[float, list[int]]:
    cur = {f: 0.0 for f in mv.POSE_AXES}
    t, slowed = 0.0, []
    for i, st in enumerate(move["steps"]):
        if st["kind"] == "gesture":
            t += 2.0
            cur = {f: 0.0 for f in cur}
            continue
        goal = {f: (st.get(f, cur[f]) if st["kind"] == "pose" else 0.0) for f in cur}
        need = MIN_JERK_PEAK * max(abs(goal[f] - cur[f]) for f in cur) / SPEED_DEG_S
        dur = max(st["duration_s"], need)
        if dur > st["duration_s"] + 1e-6:
            slowed.append(i)
        t += dur + st.get("hold_s", 0.0)
        cur = goal
    return round(t, 3), slowed


class FakeDuckd:
    def __init__(self, path: str, settings_dir: str | None = None, play_s: float = 1.2):
        self.path, self.settings_dir, self.play_s = str(path), settings_dir, play_s
        self.requests: list[dict] = []
        self.play: dict | None = None
        self.n = 0
        self.mode_override: str | None = None
        self.eyes_reinits = {"auto": 3, "auto_hard": 1, "manual": 0}
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(self.path)
        self.sock.listen(8)
        threading.Thread(target=self._serve, daemon=True).start()

    def mode(self) -> str:
        if self.mode_override:
            return self.mode_override
        try:
            return Path(self.path + ".mode").read_text().strip() or "ok"
        except OSError:
            return "ok"

    def close(self) -> None:
        # Linux：另一個執行緒卡在 accept() 時光 close() 叫不醒，檔案描述子被重用後會搶走別人的連線。先 shutdown
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()

    def _progress(self) -> dict | None:
        if not self.play:
            return None
        p = self.play
        if p["state"] in ("done", "aborted"):
            return {k: p[k] for k in ("play_id", "state", "reason", "step")}
        t = time.monotonic() - p["t0"]
        if t < 0.2 and p["engaged_temporarily"]:
            p["state"] = "engaging"
        elif t < self.play_s:
            p["state"], p["step"] = "playing", min(p["steps"] - 1, int(t / self.play_s * p["steps"]))
        elif t < self.play_s + 0.3 and p["engaged_temporarily"]:
            p["state"] = "releasing"
        else:
            p["state"] = "done"
        return {k: p[k] for k in ("play_id", "state", "reason", "step")}

    def _moves_revision(self):
        if not self.settings_dir:
            return None
        return mv.load_moves(Path(self.settings_dir)).revision

    def handle(self, req: dict) -> dict:
        mode = self.mode()
        cmd = req.get("cmd")
        if cmd == "status":
            r = {"ok": True, "engaged": mode == "engaged", "connected": False, "eyes": None, "can_express": False,
                 "state": {"mode": "limp", "mock": True, "presence": "idle", "tracking": "none", "faults": []}}
            if mode != "no_moves":
                r["moves"] = {"head_limits_deg": LIMITS, "gestures": GESTURES, "revision": self._moves_revision(), "problems": []}
                if mode == "engaged":
                    r["moves"]["bounds_now_deg"] = BOUNDS_NOW
                r["try_move"] = self._progress()
                r["hold_watch"] = {"state": "parked", "reason": "", "since": 0, "relaxes": 0, "last_relax_reason": None}
                r["parked"], r["rest_pose_deg"] = True, {"neck_pitch": -66.2, "head_pitch": -33.0, "head_yaw": 0.0, "head_roll": 0.0}
            if mode in ("eyes_hw", "eyes_virtual"):
                r["eyes"] = ({"panel": "gc9a01", "refresh_s": 30.0, "panel_reinits": dict(self.eyes_reinits), "last_reinit_age_s": 12.0}
                             if mode == "eyes_hw" else {"panel": "virtual_png", "frames": 5})
            return r
        if cmd == "eyes-reinit" and mode == "eyes_hw":
            self.eyes_reinits["manual"] += 1
            return {"ok": True, "status": "confirmed", "hard": req.get("hard"), "note": "sent to SPI; the panel has no readback, check the screen"}
        if cmd == "eyes-reinit" and mode == "eyes_virtual":
            return {"ok": False, "error": "no hardware panel (panel: virtual_png)", "hardware_error": None}
        if mode == "no_moves":
            return {"ok": False, "error": f"unknown cmd {cmd!r}"}
        if cmd == "rest":
            if mode == "rest_noop":
                return {"ok": True, "rested": False, "hold_watch": {"state": "relaxed"}}
            if mode == "rest_timeout":
                return {"ok": False, "rested": True, "hold_watch": {"state": "resting"}}
            return {"ok": True, "rested": True, "hold_watch": {"state": "relaxed", "reason": "local operator"}}
        if cmd == "try_move_stop":
            if self.play and self.play["state"] not in ("done", "aborted"):
                self.play.update(state="aborted", reason="使用者在設定頁按了停止")
            return {"ok": True}
        if cmd != "try_move":
            return {"ok": False, "error": f"unknown cmd {cmd!r}"}
        if "move" in req:
            try:
                move = mv.normalize_move({"id": "draft", **req["move"]}, head_limits={k: tuple(v) for k, v in LIMITS.items()}, gestures=GESTURES)
            except mv.MoveError as exc:
                return {"ok": False, "code": "invalid", "error": "這一筆不合格", "errors": exc.errors}
            source = "draft"
        else:
            by = mv.load_moves(Path(self.settings_dir) if self.settings_dir else None).by_id()
            move = by.get(req.get("id"))
            if move is None:
                return {"ok": False, "code": "not_found", "error": f"沒有 {req.get('id')!r} 這個動作"}
            source = "saved"
        if mode in FAIL:
            return {"ok": False, "code": mode, "error": FAIL[mode]}
        self.n += 1
        self.play = {"play_id": f"t_{self.n}", "state": "engaging", "reason": None, "step": 0, "t0": time.monotonic(),
                     "steps": len(move["steps"]), "engaged_temporarily": True}
        clamp = {"head_pitch_deg": {"asked": 30, "applied": 17.2}} if mode == "clamp" else {}
        total, slowed = estimate(move)
        return {"ok": True, "play_id": self.play["play_id"], "source": source, "engaged_temporarily": mode != "engaged",
                "duration_s": total, "clamped": bool(clamp), "clamp_detail": clamp, "slowed_steps": slowed}

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                try:
                    req = json.loads(conn.makefile("r", encoding="utf-8").readline())
                    self.requests.append(req)
                    reply = self.handle(req)
                except Exception as exc:  # noqa: BLE001
                    reply = {"ok": False, "error": f"fake duckd: {exc}"}
                conn.sendall((json.dumps(reply, ensure_ascii=False) + "\n").encode())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket", required=True)
    ap.add_argument("--settings-dir")
    a = ap.parse_args()
    if os.path.exists(a.socket):
        os.unlink(a.socket)
    FakeDuckd(a.socket, a.settings_dir)
    print("fake duckd (mock) listening on", a.socket, flush=True)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
