"""本機控制介面：UNIX socket（只有同一個使用者能連），給在鴨子旁邊的人（或部署腳本）用。

這些操作**刻意不在 duck-link 上**：接手／釋放硬體、緊急停止、解除緊急停止，以及腿：
`engage-legs`、`posture`（`{"cmd": "posture", "target": "crouch"|"stand", "duration_s": 3}`）、`posture-stop`
（ADR-0020 草案；只有 `--legs` 啟動時有效），以及 `eyes-reinit`（`{"cmd": "eyes-reinit", "hard": true}`，重新初始化眼睛螢幕）。
鴨子燈是 `{"cmd": "light", "on": true}`（不給 `on` 只看狀態；light.py）。
地面投影是 `{"cmd": "projector", "action": "test"|"off"|"ir-power"}`（不給 `action` 只看狀態；projector.py）。
一行 JSON 請求、一行 JSON 回覆：`{"cmd": "engage"}` → `{"ok": true, ...}`。
"""
from __future__ import annotations

import json
import math
import os
import socket
import threading
import time
from pathlib import Path

from .body import EngageError
from .light import LightError


SYSTEM_SOCKET = Path("/run/duckd/duckd.sock")  # systemd 服務（RuntimeDirectory=duckd）用的位置


def default_socket_path() -> Path:
    env = os.environ.get("DUCKD_SOCKET")
    if env:
        return Path(env)
    if SYSTEM_SOCKET.exists():
        return SYSTEM_SOCKET
    base = os.environ.get("XDG_RUNTIME_DIR") or str(Path.home() / ".cache" / "nous-duck")
    return Path(base) / "duckd.sock"


def light_command(light, on) -> dict:
    """鴨子燈：`on` 是 true／false 就開關，沒給就只看狀態。`ok` 只代表腳位的電位回讀正確，不代表燈真的亮了。"""
    if light is None:
        return {"ok": False, "cause": "light_disabled", "error": "duckd 沒有打開鴨子燈（要加 --light gpio）"}
    if on is None:
        return {"ok": True, "light": light.view()}
    if not isinstance(on, bool):
        return {"ok": False, "cause": "invalid", "error": "on 要是 true 或 false"}
    try:
        light.set(on)
    except LightError as exc:
        return {"ok": False, "cause": exc.cause, "error": exc.detail, "light": light.view()}
    return {"ok": True, "light": light.view()}


def projector_command(projector, action) -> dict:
    """地面投影：`test` 投測試圖，`off` 關掉，`ir-power` 只送一次遙控器的電源鍵，沒給只看狀態。`test` 的 `ok` 只代表開始做，有沒有顯示看狀態。"""
    if projector is None:
        return {"ok": False, "cause": "projector_disabled", "error": "duckd 沒有打開投影功能（要加 --projector fb）"}
    if action is None:
        return {"ok": True, "projector": projector.view()}
    if action not in ("test", "off", "ir-power"):
        return {"ok": False, "cause": "invalid", "error": "action 要是 test、off 或 ir-power"}
    return projector.local(action)


def handle(core, link, request: dict, now: float | None = None) -> dict:
    """now 只給測試用（假時間）；實際執行時是 time.monotonic()，和控制迴圈同一個時鐘。"""
    cmd = request.get("cmd")
    now = time.monotonic() if now is None else now
    if cmd == "photo-ready":  # 這兩個不拿 core.lock（鏡頭服務不用等接手頭部；voice_photo.py）
        return core.photos.ready(request)
    if cmd == "photo-result":
        return core.photos.result(request)
    if cmd == "light":  # 也不拿 core.lock：燈有自己的鎖
        return light_command(getattr(core, "light", None), request.get("on"))
    if cmd == "projector":  # 會等投影的執行緒，不能拿著 core.lock
        return projector_command(getattr(core, "projector", None), request.get("action"))
    if cmd == "rest-voltage":  # 舵機控制台：頭放鬆時讀到的電池電壓
        return core.rest_voltage(request.get("v"), now)
    if cmd == "status":
        with core.lock:
            s = core.state_fields()
            caps = s.pop("capabilities", None) or {}
            photo = core.photos.view() if hasattr(core, "photos") else None
            light, projector = getattr(core, "light", None), getattr(core, "projector", None)
            return {
                "ok": True,
                **({"photo": photo} if photo is not None else {}),
                "light": light.view() if light is not None else None,
                "projector": projector.view() if projector is not None else None,
                "capabilities": {k: caps[k] for k in ("camera",) if k in caps},  # 和送給 Nous 的 state 同一個值；其他項目不列
                "connected": core.connected,
                "connects": link.connects if link else None,
                "engaged": core.engaged,
                "state": s,
                "stats": dict(core.stats),
                "tick_ms_max": round(link.tick_ms_max, 2) if link else None,
                "motion_latency_ms": list(getattr(core, "motion_latency_ms", [])),
                "eyes": core.eyes.stats() if core.eyes else None,
                "festive": core.festive.view() if hasattr(core, "festive") else None,
                "gestures_rejected": core.library.rejected,
                "can_express": core.eyes is not None,
                "settings": getattr(core, "settings_status", None),
                "wake": dict(getattr(core, "wake_stats", {})),
                "voice_relay": core.voice.stats() if getattr(core, "voice", None) else None,
                "pi_power": core.pi_power.view() if getattr(core, "pi_power", None) is not None else None,
                "voice_move": core.drive_moves.view(now) if getattr(core, "drive_moves", None) is not None else None,
                "voice_mission": core.missions.view(now) if getattr(core, "missions", None) is not None else None,
                "posture": core.posture_status() if hasattr(core, "posture_status") else None,
                "imu": core.imu.summary() if getattr(core, "imu", None) is not None else None,
                "tracks": core.tracks.snapshot(now) if getattr(core, "tracks", None) is not None else None,
                "body_profile": {**core.body_profile.snapshot(), **dict(getattr(core, "body_profile_notes", {})),
                                 "hips_locked": getattr(core.body, "locked_report", None)} if hasattr(core, "body_profile") else None,
                "auto_engage": dict(getattr(core, "auto_engage", {})),
                "commands_by_action": dict(getattr(core, "commands_by_action", {})),
                "presence_log": list(getattr(core, "presence_log", []))[-10:],
                "speech_level_seen": getattr(core, "speech_level_seen", None),
                "speech_emotions_received": getattr(core, "speech_emotions_received", None),
                "tracking_paused": getattr(core, "tracking_paused", None),
                "voice_follow": dict(getattr(core, "voice_follow", {})),
                "head_hold": _hold_view(getattr(core, "head_hold", None)),
                "head": core.head_view(now) if hasattr(core, "head_view") else None,
                "moves": core.moves_status() if hasattr(core, "moves_status") else None,
                "voice_phrases": core.voice_phrases.status() if getattr(core, "voice_phrases", None) is not None else None,
                "hold_watch": dict(getattr(core, "hold_watch", {})),
                "bus_lent": dict(core.bus_lent) if getattr(core, "bus_lent", None) else None,
                "bus_lend_last": dict(core.bus_lend_last) if getattr(core, "bus_lend_last", None) else None,
                "parked": getattr(core, "parked", None),
                "rest_pose_deg": None if getattr(core, "rest_pose", None) is None else {n: round(math.degrees(v), 1) for n, v in core.rest_pose.items()},
                "talk_pose_deg": {"neck_pitch": round(math.degrees(core.talk_neck), 1), "head_pitch": round(math.degrees(core.talk_pitch), 1)} if hasattr(core, "talk_neck") else None,
                "rising": getattr(core, "_rise", None) is not None,
                "rest_after_s": {"release_after": getattr(core, "auto_release_idle_s", None), "park": getattr(core, "park_idle_s", None),
                                 "total": (getattr(core, "auto_release_idle_s", 0) or 0) + (getattr(core, "park_idle_s", 0) or 0)},
                "rise_last": getattr(core, "rise_last", None),
                "rise_again": core.rise_again_view(now) if hasattr(core, "rise_again_view") else None,
                "try_move": core.try_view() if hasattr(core, "try_view") else None,
                "hello_resends": getattr(core, "hello_resends", None),
                "awake": core.awake_view(now) if hasattr(core, "awake_view") else None,
                "battery_alert": {**core.battery.status(now), "alerts": getattr(core, "battery_alerts", None)} if hasattr(core, "battery") else None,
                "auto_off": core.auto_off.view(now) if hasattr(core, "auto_off") else None,
                "wake_silence_s": {"sent": getattr(core, "wake_silence_s", None),
                                   "nous": (getattr(core, "peer", None) or {}).get("wake_silence_s")},
                "memory": {"sent": dict(getattr(core, "memory", {})), "nous": (getattr(core, "peer", None) or {}).get("memory")},
                "settings_inactive": core.settings_inactive() if hasattr(core, "settings_inactive") else None,
            }
    if isinstance(cmd, str) and cmd.startswith("errand-"):
        # 委託單（ADR-0035）：只有設定頁與本機用。service 自己有鎖，這裡不能拿著 core.lock 呼叫
        errands = getattr(core, "errands", None)
        if errands is None:
            return {"ok": False, "code": "errands_off", "error": "duckd started without --errands"}
        return errands.handle(cmd, request)
    if cmd == "express":
        # 本機預覽表情（設定頁的「在鴨子上預覽」）：最多 10 秒，之後回到 presence 決定的表情。
        # 這是站在鴨子旁邊的人在看樣子，不是 Nous 的要求，所以不套用「Nous 能叫哪些表情」的限制。
        if core.eyes is None:
            return {"ok": False, "error": "eyes renderer is not running"}
        name = request.get("name")
        if not isinstance(name, str) or not core.eyes.known(name):
            return {"ok": False, "error": f"unknown expression {name!r}"}
        try:
            seconds = min(10.0, max(0.5, float(request.get("duration_s", 5.0))))
        except (TypeError, ValueError):
            return {"ok": False, "error": "duration_s is not a number"}
        core.eyes.express(name, seconds, source="local")
        out = {"ok": True, "expression": name, "seconds": seconds, "panel": core.eyes.panel_kind}
        if request.get("sound") is True:
            # 操控頁的手動表情要有音效（使用者 2026-12-19 決定，ADR-0024）；設定頁的預覽不帶 sound，不出聲。
            # 在這條本機控制執行緒裡等 duck-voice 回覆（最多 0.3 s）：沒拿 core.lock，控制迴圈照常跑。
            out["sound"] = local_expression_sound(core, name)
        return out
    if cmd == "expressions":
        if core.eyes is None:
            return {"ok": False, "error": "eyes renderer is not running"}
        return {"ok": True, "expressions": core.eyes.catalog(), **core.eyes.expression_state()}
    if cmd == "eyes-reinit":
        return eyes_reinit(core.eyes, bool(request.get("hard", True)))
    try:
        if cmd == "engage":
            actual = core.engage(now)
            return {"ok": True, "head_rad": actual}
        if cmd == "release":
            # 停放：扭力保持、duckd 繼續監看（ADR-0014 §G）。要放鬆用 rest
            started = core.begin_release(now)
            end = time.monotonic() + 10.0
            while started and core.engaged and time.monotonic() < end:
                time.sleep(0.05)
            return {"ok": not core.engaged, "released": started, "parked": core.parked}
        if cmd == "rest":
            # 頭慢慢放到休息姿勢、關扭力、放開匯流排（之後舵機控制台才拿得到匯流排）
            started = core.rest(now, "local operator")
            end = time.monotonic() + 12.0
            while started and getattr(core.body, "engaged", False) and time.monotonic() < end:
                time.sleep(0.05)
            return {"ok": not getattr(core.body, "engaged", False), "rested": started, "hold_watch": dict(core.hold_watch)}
        if cmd == "lend_bus":
            # 舵機控制台要用匯流排（調校模式）：頭放到休息姿勢、關扭力、放開匯流排，借出期間不接手
            try:
                pid = int(request.get("pid"))
            except (TypeError, ValueError):
                return {"ok": False, "error": "要給借用者的 pid"}
            r = core.lend_bus(str(request.get("holder") or "舵機控制台"), pid, now)
            if not r.get("ok"):
                return r
            end = time.monotonic() + 12.0
            while getattr(core.body, "engaged", False) and time.monotonic() < end:
                time.sleep(0.05)
            why = None
            if getattr(core.body, "engaged", False):
                why = "頭沒有在 12 秒內放開匯流排"
            elif r.get("was_engaged") and r.get("resting"):
                lr = core.last_relax or {}
                if lr.get("reached_rest") is False:
                    why = "頭沒有在時限內放到休息姿勢（逾時就放鬆了）"
                elif lr.get("torque_off_confirmed") is not True:
                    why = "沒有回讀確認頭部扭力已關" + (f"（{lr['error']}）" if lr.get("error") else "")
            if why:
                back = core.reclaim_bus(time.monotonic(), pid, how="lend_failed", message=f"沒有借給{r.get('holder') or '舵機控制台'}：{why}")
                return {"ok": False, "error": f"{why}，沒有借出（duckd 照舊持有）" + ("" if back.get("ok") else f"；{back.get('error')}"),
                        "hold_watch": dict(core.hold_watch), "last_relax": core.last_relax}
            return {**r, "ok": True, "released": True, "hold_watch": dict(core.hold_watch), "last_relax": core.last_relax,
                    "paused_checks": list(core.bus_lent["paused_checks"])}
        if cmd == "reclaim_bus":
            pid = request.get("pid")
            return core.reclaim_bus(now, int(pid) if isinstance(pid, int) and not isinstance(pid, bool) else None)
        if cmd == "imu-status":
            imu = getattr(core, "imu", None)
            if imu is None:
                return {"ok": False, "code": "imu_unavailable",
                        "error": "這個 duckd 沒有持有 BNO055（只有拆腿版加 --tracks 時才開；雙足時是步態 host 在讀）"}
            t = getattr(core, "tracks", None)
            with core.lock:
                heading = t.core.heading_snapshot(now) if t is not None else None
            return imu.status(now, heading)
        if cmd in ("drive-start", "drive-cmd", "drive-stop", "drive-status", "drive-turn"):
            t = getattr(core, "tracks", None)
            if t is None:
                legless = getattr(getattr(core, "body_profile", None), "legless", False)
                return {"ok": False, "error": "這個 duckd 沒有啟用履帶驅動（拆腿版加 --tracks）" if legless
                        else "履帶驅動只在拆腿版（body_profile=legless）加 --tracks 時可用"}
            source = request.get("source", "operator")  # 沒帶＝operator（現有客戶端都是人，ADR-0028 §2.3）
            with core.lock:
                if cmd == "drive-status":
                    vm = getattr(core, "missions", None)
                    extra = {} if vm is None else {"mission_listen": vm.listen_view(now), "voice_stop": vm.voice_stop}
                    extra["dock_power"] = core.dock.report_view(now)  # 給導航的回充確認窗（ADR-0033 §6.1）
                    return {"ok": True, **t.snapshot(now), **extra}
                if cmd == "drive-stop":
                    return t.stop(now, f"local drive-stop（{source}）", source=source)
                if cmd == "drive-start":
                    if core.bus_lent is not None:
                        return {"ok": False, "error": f"匯流排借給{core.bus_lent['holder']}中"}
                    if core.arbiter.estop_reason:
                        return {"ok": False, "error": f"緊急停止鎖定中：{core.arbiter.estop_reason}"}
                    return t.start(now, source=source)
                if cmd == "drive-turn":
                    if core.arbiter.estop_reason:
                        return {"ok": False, "reason": "estop", "error": f"緊急停止鎖定中：{core.arbiter.estop_reason}"}
                    return t.turn(request.get("deg"), request.get("turn_id"), request.get("duration", 0.5),
                                  request.get("max_yaw"), now, source=source)
                try:
                    vals = [float(request.get(k, 0.0)) for k in ("vx", "vy", "yaw")] + [float(request.get("duration", 1.0))]
                except (TypeError, ValueError):
                    return {"ok": False, "error": "vx、vy、yaw、duration 要是數字"}
                if core.arbiter.estop_reason:
                    return {"ok": False, "error": f"緊急停止鎖定中：{core.arbiter.estop_reason}"}
                return t.command(vals[0], vals[1], vals[2], vals[3], now, source=source)
        if cmd == "engage-legs":
            return {"ok": True, **core.engage_legs(now)}
        if cmd == "posture":
            duration = request.get("duration_s")
            if duration is not None:
                try:
                    duration = float(duration)
                except (TypeError, ValueError):
                    return {"ok": False, "error": "duration_s is not a number"}
            return core.posture_command(str(request.get("target")), duration, now)
        if cmd == "try_move":
            if not isinstance(request.get("move", {}), dict) or ("move" not in request and not isinstance(request.get("id"), str)):
                return {"ok": False, "code": "invalid", "error": "要給 id（已存的動作）或 move（一筆還沒存的內容）"}
            return core.try_move(request, now)
        if cmd == "try_move_stop":
            return core.try_move_stop(now)
        if cmd == "rise":
            # 本機：頭抬到對話姿勢（叫醒時同一條路）。開始抬就等它抬完（最多 12 秒）再回，回覆帶 rise_last。
            # auto：頭沒出力時照自動接手的方式接手；hold_s：停留期限，再送一次＝續約（ADR-0030）
            hold = request.get("hold_s")
            r = core.local_rise(now, auto=bool(request.get("auto", False)), hold_s=hold)
            r["reached"] = None
            if r.get("ok") and r.get("rising") and not r.get("already"):
                end = time.monotonic() + 12.0
                while core._rise is not None and time.monotonic() < end:
                    time.sleep(0.05)
                r["rise_last"] = core.rise_last
                r["reached"] = bool(core.rise_last and core.rise_last.get("reached"))
                r["ok"] = r["reached"]
                if not r["ok"]:
                    r["reason"] = "timeout"
            t = time.monotonic()
            h = core.head_hold
            r["hold_until_s"] = (None if h is None or h.get("kind") != "rise"
                                 else (None if h["until"] == math.inf else round(max(h["until"] - t, 0.0), 2)))
            r["actual_deg"] = core.head_view(t).get("actual_deg")
            b = core.battery.status(t) if hasattr(core, "battery") else {}
            r["filtered_v"], r["filtered_v_age_s"] = b.get("filtered_v"), b.get("reading_age_s")
            if hasattr(core, "volts"):
                r["start_min_v"] = core.volts.nav_start_v  # 控制台點地圖的出發門檻用這個（設定 power.nav_start_volt）
            r["throttled"] = core.read_throttled()  # 背景讀的快取；讀不到（不是 Pi）是 null
            return r
        if cmd == "mission":
            # 任務心跳（ADR-0032 §4.1.2）：導航每 0.5 s 送一次 {id, origin, phase, ttl_s ≤ 1}；release:true 結束。
            # duckd 轉成給 duck-voice 的 kind: mission（停止句只在心跳有效時聽）
            vm = getattr(core, "missions", None)
            if vm is None:
                return {"ok": False, "error": "這個 duckd 沒有任務心跳"}
            try:
                ttl = float(request.get("ttl_s", 1.0))
            except (TypeError, ValueError):
                return {"ok": False, "error": "ttl_s 要是數字"}
            phase = request.get("phase")
            with core.lock:
                return vm.nav_heartbeat(now, request.get("id"), request.get("origin", "console"),
                                        phase if isinstance(phase, str) else None, ttl, bool(request.get("release", False)))
        if cmd == "head-look":
            # 看路請求（ADR-0029 §2.1）：導航想前進時每 0.5 s 送一次，ttl ≤ 1 s；release 立刻放開（rise:false 不抬頭）
            return core.local_head_look(now, ttl_s=request.get("ttl_s", 1.0), release=bool(request.get("release", False)),
                                        rise=bool(request.get("rise", True)), source=request.get("source", "mission"),
                                        pose=request.get("pose"))
        if cmd == "look":
            raw = request.get("targets_deg") or {}
            try:
                targets = {str(n): math.radians(float(v)) for n, v in raw.items()}
                hold = float(request.get("hold_s", 3.0))
            except (TypeError, ValueError, AttributeError):
                return {"ok": False, "error": "targets_deg 要是 {關節: 度}、hold_s 要是數字"}
            return core.local_look(targets, hold, now)
        if cmd in ("walk-start", "walk-cmd", "walk-resume", "walk-pause", "walk-stop", "walk-status", "walk-hold", "walk-release", "walk-recover"):
            w = getattr(core, "walk", None)
            if w is None:
                legless = core.body_profile.legs_unavailable_reason() if hasattr(core, "body_profile") else None
                if legless:
                    why = legless
                elif getattr(core, "posture", None) is None:
                    why = "這個 duckd 沒有用 --legs 啟動：走路交接要 duckd 管腿（ADR-0022）"
                elif getattr(core.body, "mock", False):
                    why = "這個 duckd 用的是模擬身體（--body mock）：模擬身體不支援走路交接（沒有步態 host 可以接手）"
                else:
                    why = "這個 duckd 沒有建立走路交接（ADR-0022）"
                return {"ok": False, "error": why}
            if cmd == "walk-status":
                return {"ok": True, **w.status()}
            if cmd == "walk-start":
                t = request.get("tilt_stop_deg")
                try:
                    t = None if t is None else float(t)
                except (TypeError, ValueError):
                    return {"ok": False, "error": "tilt_stop_deg 要是數字"}
                return w.start(now, suspended=bool(request.get("suspended")), fake=bool(request.get("fake")), tilt_stop_deg=t)
            if cmd == "walk-stop":
                return w.finish(now, "walk-stop")
            if cmd == "walk-recover":
                return w.recover(now)
            if cmd == "walk-resume":
                return w.send_simple("resume", now)
            if cmd == "walk-pause":
                return w.send_simple("stop", now)
            # 來源由入口決定，請求不能自己宣稱（walk-hold＝操作頁、walk-cmd＝本機指令）：
            # 之後的 mission、duck_link 走它們自己的程式入口，本機 socket 上的程式不能冒充較高的優先順序（ADR-0022 §2.7）
            if cmd == "walk-release":
                return w.release(now, "operator_page")
            if cmd == "walk-hold":
                try:
                    vx, vy, yaw = (float(request.get(k, 0.0)) for k in ("vx", "vy", "yaw"))
                except (TypeError, ValueError):
                    return {"ok": False, "error": "vx、vy、yaw 要是數字"}
                return w.hold(vx, vy, yaw, now, "operator_page")
            try:
                vx, vy, yaw = (float(request.get(k, 0.0)) for k in ("vx", "vy", "yaw"))
                ttl = int(float(request.get("duration_s", 1.0)) * 1000)
            except (TypeError, ValueError):
                return {"ok": False, "error": "vx、vy、yaw、duration_s 要是數字"}
            return w.forward_walk(vx, vy, yaw, ttl, now)
        if cmd == "posture-stop":
            return core.posture_stop(now, "local operator")
        if cmd == "estop":
            core.local_estop("local operator", now)
            return {"ok": True}
        if cmd == "clear-estop":
            return {"ok": True, "cleared": core.local_clear_estop()}
        if cmd == "reset-fallen":
            return {"ok": True, "reset": core.arbiter.reset_fallen_local()}
    except EngageError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": False, "error": f"unknown cmd {cmd!r}"}


def eyes_reinit(eyes, hard: bool, timeout_s: float = 3.0) -> dict:
    """要求重新初始化眼睛螢幕，等送的那一端回報做完（`panel_reinits.manual` 變大）。

    `confirmed` 只代表初始化指令與整幀畫面送進了 SPI；面板沒有回讀，畫面有沒有回來要人看。
    """
    if eyes is None:
        return {"ok": False, "error": "eyes renderer is not running"}
    if eyes.panel_kind != "gc9a01":
        return {"ok": False, "error": f"no hardware panel (panel: {eyes.panel_kind})", "hardware_error": eyes.hardware_error}
    before = (eyes.stats().get("panel_reinits") or {}).get("manual", 0)
    eyes.request_panel_reinit(hard)
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        st = eyes.stats()
        if (st.get("panel_reinits") or {}).get("manual", 0) > before:
            return {"ok": True, "status": "confirmed", "hard": hard, "reinit_ms_max": st.get("reinit_ms_max"),
                    "note": "sent to SPI; the panel has no readback, check the screen"}
        time.sleep(0.1)
    return {"ok": False, "status": "unknown", "hard": hard, "error": f"no report within {timeout_s:g} s"}


class LocalControl:
    def __init__(self, core, link, path: Path | None = None):
        self.core, self.link = core, link
        self.path = Path(path) if path else default_socket_path()
        self._sock: socket.socket | None = None

    def start(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            self.path.unlink()
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            sock.bind(str(self.path))
        finally:
            os.umask(old)
        sock.listen(4)
        sock.settimeout(0.5)
        self._sock = sock
        threading.Thread(target=self._serve, name="duckd-ctl", daemon=True).start()

    def _serve(self) -> None:
        while self._sock is not None:
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn: socket.socket) -> None:
        with conn:
            try:
                conn.settimeout(15.0)
                try:
                    msg = json.loads(conn.makefile("r", encoding="utf-8").readline())
                except ValueError as exc:  # 例外裡有原文（可能是照片）：只說種類
                    raise ValueError(type(exc).__name__) from None
                reply = handle(self.core, self.link, msg)
            except Exception as exc:  # noqa: BLE001
                reply = {"ok": False, "error": repr(exc)}
            try:
                conn.sendall((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
            except OSError:
                pass

    def stop(self) -> None:
        sock, self._sock = self._sock, None
        if sock:
            sock.close()
        try:
            self.path.unlink()
        except OSError:
            pass


def request(cmd: str, path: Path | None = None, timeout: float = 15.0, **fields) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(str(path or default_socket_path()))
        s.sendall((json.dumps({"cmd": cmd, **fields}) + "\n").encode("utf-8"))
        return json.loads(s.makefile("r", encoding="utf-8").readline())


def local_expression_sound(core, name: str) -> dict:
    """本機手動表情的音效（cause `local_express`）：`{requested, sound, cue_sent, played, reason}`。
    `played` 是 true（duck-voice 已開始播，不代表喇叭真的有聲音）／false（沒播，帶原因）／null（不知道）。"""
    sound = core.eyes.sound_of(name) if hasattr(core.eyes, "sound_of") else None
    base = {"requested": True, "sound": sound}
    if not sound:
        return {**base, "cue_sent": False, "played": False, "reason": "no_sound"}  # 這個表情沒有音效
    voice = getattr(core, "voice", None)
    if voice is None or not hasattr(voice, "expression_sound_wait"):
        return {**base, "cue_sent": False, "played": False, "reason": "voice_relay_off"}  # duckd 沒開 presence 轉送
    return {**base, **voice.expression_sound_wait(sound, name, "local_express")}


def _hold_view(hold: dict | None) -> dict | None:
    """頭部停留（look／具名動作）給 status 看；動作的停留沒有固定結束時間（播完為止）時 until 是 null。"""
    if hold is None:
        return None
    until = hold.get("until")
    return {**hold, "until": None if until is None or until == float("inf") else round(until, 2)}
