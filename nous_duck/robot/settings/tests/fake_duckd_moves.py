"""假的 duckd 本機控制介面（**mock**），只為了測設定頁的「語音動作」區與試播。不是 duckd、不碰任何硬體。

照 A 線（duckd）2026-11-29 定的格式回答：
- `status`：多了 `moves`（頭部上限、動作庫名稱、讀到的 moves.json 版本）與 `try_move`（試播進度）
- `try_move`：`{"id": …}` 或 `{"move": …}`；回覆立刻回，不等播完
- `try_move_stop`
- 走路交接（照 A 線 PR #138 的 `localctl`／`walk_session`）：`walk-status`、`walk-start`、`walk-resume`、`walk-pause`、
  `walk-stop`、`walk-hold`、`walk-release`、`estop`。狀態機是簡化的模擬（preparing 0.3 s → launching 0.4 s → walking，
  步態以暫停開始；stop → finishing 0.3 s → reclaiming 0.2 s → idle），**不是**步態 host。
  `walk_hold_s` 記每一筆 walk-hold 收到的時間，測試用來看頁面放開後還有沒有在送。

失敗情境用旁邊的控制檔（`<socket>.mode`）切換，內容是下面其中一個：
`ok`（預設）、`clamp`（成功但有被夾到）、`engaged`（頭有出力：status 多 `bounds_now_deg`）、`engage_failed`、`busy`、
`blocked`、`disabled`、`unavailable`（duckd 讀不到對應表，例如 Pi 上的 duck_settings 是舊版）、`no_moves`（舊版 duckd：
status 沒有 moves、不認得 try_move）。走路：`no_legs`（duckd 沒用 --legs 啟動）、`walk_refuse`（walk-start 條件不符）、
`walk_owner`（walk-hold 被別的來源占著）、`walk_slow`（walk-hold 回得很慢，超過頁面的逾時）。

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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from duck_settings import moves as mv  # noqa: E402
from fake_errands import FakeErrands  # noqa: E402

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
        self.walk = {"state": "idle", "t": 0.0, "paused": True, "estop": None, "suspended": False, "owner": None, "owner_at": 0.0,
                     "vel": [0.0, 0.0, 0.0], "until": 0.0, "rejected": 0, "last_reject": None, "events": []}
        self.walk_hold_s: list[float] = []
        self.projector: dict = {}  # `projector` 這個 key 有放才回報；`reply` 是對 projector 指令的回覆
        self.errands = FakeErrands()  # 「叫人起床」的預約（mock，fake_errands.py）
        self.state_extra: dict = {}  # 頂端系統資訊的讀值（battery、temperature_c…）；也可以寫 <socket>.state 檔（JSON）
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

    # ---------------------------------------------------------------- 走路（模擬）
    def _walk_tick(self) -> dict:
        w, now = self.walk, time.monotonic()
        nxt = {"preparing": (0.3, "launching", "步態 host PID 4242（模擬）"), "launching": (0.4, "walking", "步態 host 已就緒（暫停中）"),
               "finishing": (0.3, "reclaiming", "步態 host 正常結束"), "reclaiming": (0.2, "idle", "收回完成")}
        while w["state"] in nxt and now - w["t"] >= nxt[w["state"]][0]:
            dur, st, why = nxt[w["state"]]
            w["t"] += dur
            w["state"], w["reason"] = st, why
            w["events"].append({"t": round(w["t"], 2), "kind": st, "detail": why})
        if now >= w["until"]:
            w["vel"] = [0.0, 0.0, 0.0]
        return w

    def _walk_status(self) -> dict:
        w = self._walk_tick()
        gait = None
        if w["state"] in ("walking", "finishing"):
            moving = any(w["vel"])
            gait = {"kind": "status", "paused": w["paused"], "want_pause": not moving, "velocity": w["vel"], "lease_ok": True,
                    "fallen": False, "falling": False, "estop": w["estop"], "tilt_deg": 2.1, "rel_tilt_deg": 0.8 if not moving else 3.4,
                    "tilt_stop": False, "feet": [True, True] if not moving else [True, False], "touchdowns": [3, 3],
                    "both_off_max_s": 0.0, "leg_target_fault": None, "rejected": w["rejected"], "last_reject": w["last_reject"],
                    "imu": True, "finishing": w["state"] == "finishing"}
        owner = w["owner"] if time.monotonic() - w["owner_at"] < 1.0 else None
        return {"ok": True, "state": w["state"], "reason": w.get("reason", ""), "since": round(w["t"], 2), "suspended": w["suspended"],
                "fake": False, "owner": owner, "preempted": [], "pid": 4242 if gait else None, "gait": gait, "bye": None,
                "result": w.get("result"), "events": w["events"][-10:]}

    def _walk(self, cmd: str, req: dict, mode: str) -> dict:
        if mode == "no_legs":
            return {"ok": False, "error": "這個 duckd 沒有走路交接（要用 --legs 啟動；ADR-0022）"}
        w, now = self._walk_tick(), time.monotonic()
        if cmd == "walk-status":
            return self._walk_status()
        if cmd == "walk-start":
            if w["state"] not in ("idle", "failed"):
                return {"ok": False, "error": f"走路交接正在進行（{w['state']}）"}
            if mode == "walk_refuse":
                return {"ok": False, "error": "要先站好（姿勢是 crouched）；架高試跑用 --suspended（模擬）"}
            w.update(state="preparing", t=now, reason="頭回正", paused=True, estop=None, suspended=bool(req.get("suspended")),
                     rejected=0, last_reject=None, result=None)
            w["events"].append({"t": round(now, 2), "kind": "preparing", "detail": "頭回正"})
            return {"ok": True, "state": "preparing", "suspended": w["suspended"], "fake": False}
        if cmd == "walk-stop":
            if w["state"] == "walking":
                w.update(state="finishing", t=now, reason="walk-stop", vel=[0.0, 0.0, 0.0], result={"ok": True, "reasons": ["walk-stop"], "fallen": False, "settled": True})
                return {"ok": True, "state": "finishing"}
            if w["state"] == "preparing":
                w.update(state="idle", t=now, reason="取消（還沒放開匯流排）")
                return {"ok": True, "state": "idle"}
            return {"ok": False, "error": f"沒有在走路（{w['state']}）"}
        if w["state"] != "walking":
            return {"ok": False, "error": f"不在走路狀態（{w['state']}）"}
        if cmd == "walk-resume":
            if w["estop"]:
                w["rejected"] += 1
                w["last_reject"] = "resume locked: estop"
            else:
                w["paused"] = False
            return {"ok": True}
        if cmd == "walk-pause":
            w.update(paused=True, vel=[0.0, 0.0, 0.0])
            return {"ok": True}
        if cmd == "walk-release":
            w["vel"] = [0.0, 0.0, 0.0]
            if w["owner"] == (req.get("source") or "operator_page"):
                w["owner"] = None
            return {"ok": True}
        # walk-hold
        self.walk_hold_s.append(now)
        if mode == "walk_slow":
            time.sleep(1.0)
        if mode == "walk_owner":
            return {"ok": False, "error": "local_cli 正在控制（operator_page 的優先順序沒有比較高）（模擬）", "owner": "local_cli"}
        w["owner"], w["owner_at"] = "operator_page", now
        if w["paused"] or w["estop"]:
            w["rejected"] += 1
            w["last_reject"] = "paused: resume required before walk" if w["paused"] else "locked: estop"
            return {"ok": True}
        w["vel"] = [float(req.get("vx", 0)), float(req.get("vy", 0)), float(req.get("yaw", 0))]
        w["until"] = now + 0.3
        return {"ok": True}

    def handle(self, req: dict) -> dict:
        mode = self.mode()
        cmd = req.get("cmd")
        if isinstance(cmd, str) and cmd.startswith("walk-") and mode != "no_moves":  # no_moves＝舊版 duckd：不認得
            return self._walk(cmd, req, mode)
        if isinstance(cmd, str) and cmd.startswith("errand-") and mode != "no_moves":
            if cmd == "errand-test":  # 只有測試用：擺出某種情況（真的 duckd 沒有）
                getattr(self.errands, req["do"])(*req.get("args", []))
                return {"ok": True}
            return self.errands.handle(cmd, req)
        if cmd == "estop":
            w = self._walk_tick()
            if w["state"] == "walking":
                w.update(estop="local operator", paused=True, vel=[0.0, 0.0, 0.0])
            return {"ok": True}
        if cmd == "status":
            r = {"ok": True, "engaged": mode == "engaged", "connected": False, "eyes": None, "can_express": False,
                 "state": {"mode": "limp", "mock": True, "presence": "idle", "tracking": "none", "faults": []}}
            r["state"].update(self.state_extra)
            try:
                r["state"].update(json.loads(Path(self.path + ".state").read_text()))
            except (OSError, ValueError):
                pass
            if "connected" in r["state"]:
                r["connected"] = bool(r["state"].pop("connected"))
            if mode != "no_moves":
                r["moves"] = {"head_limits_deg": LIMITS, "gestures": GESTURES, "revision": self._moves_revision(), "problems": []}
                if mode == "engaged":
                    r["moves"]["bounds_now_deg"] = BOUNDS_NOW
                r["try_move"] = self._progress()
                r["hold_watch"] = {"state": "parked", "reason": "", "since": 0, "relaxes": 0, "last_relax_reason": None}
                r["parked"], r["rest_pose_deg"] = True, {"neck_pitch": -66.2, "head_pitch": -33.0, "head_yaw": 0.0, "head_roll": 0.0}
            if "projector" in self.projector:
                r["projector"] = self.projector["projector"]
            if mode in ("eyes_hw", "eyes_virtual"):
                r["eyes"] = ({"panel": "gc9a01", "refresh_s": 30.0, "panel_reinits": dict(self.eyes_reinits), "last_reinit_age_s": 12.0}
                             if mode == "eyes_hw" else {"panel": "virtual_png", "frames": 5})
            return r
        if cmd == "projector" and "reply" in self.projector:
            return self.projector["reply"]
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
                try:
                    conn.sendall((json.dumps(reply, ensure_ascii=False) + "\n").encode())
                except OSError:
                    pass  # 對方等不及先走了（walk_slow）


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
