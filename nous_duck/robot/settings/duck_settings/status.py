"""系統狀態（唯讀）：服務有沒有在跑、各服務實際套用的值、duckd 的狀態、Pi 的溫度與負載。

這裡**只讀**：不啟動、不停止、不重啟任何服務，不碰舵機匯流排。讀不到就照實回報讀不到。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

from . import schema
from .reader import View, read_applied

SERVICES = (
    ("duckd", "duckd（頭部、動作、眼睛、duck-link）"),
    ("duck-doa", "duck-doa（聲源方位）"),
    ("duck-voice", "duck-voice（喚醒詞、收音、喇叭回話）"),
    ("duck-console", "duck-console（舵機控制台）"),
    ("duck-camera", "duck-camera（鏡頭）"),
    ("duck-settings", "duck-settings（這個設定頁）"),
)
DUCKD_SOCKETS = (Path("/run/duckd/duckd.sock"),)

#: 不在設定頁上的東西（ADR-0019 §2.6）。頁面的「系統狀態」會列出來，讓人知道去哪裡看。
NEVER_HERE = (
    "解除 duckd 的緊急停止：只在鴨子本機（duckd-ctl clear-estop）。緊急停止本身在這一頁最上面就按得到；控制台的解除在「舵機控制台」分區",
    "過熱、傾斜、跌倒、通訊中斷的門檻與保護、低於 6.0 V 自動關掉出力、Pi 供電不足停車：寫在程式裡（duckd、舵機控制台），不能關、不能放寬。低電壓的其他門檻在「電壓門檻」分區，只能在範圍內調",
    "頭部與腿的安全上限本身（放寬）、角速度硬上限（90°/s）：寫在 duckd/limits.py 與舵機控制台；這一頁的「舵機」區只能在上限內收緊",
    "腿的扭力、kp、零點偏移：舵機控制台（要人在場）",
    "直接接手／釋放舵機匯流排：duckd-ctl engage／release。這一頁的「舵機控制台」分區只能經控制台的「進入／結束調校模式」交接（duckd 先讓出、之後收回）",
    "隱私的固定規則（原始影像與未喚醒音訊不寫檔、不外傳，唯一例外是你在對話裡開口要求的單張照片；鏡頭開著一定有提示）：沒有開關",
)


def pid_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def service_states(runner=None) -> dict[str, dict]:
    """systemd 服務狀態。不是 systemd 的環境（例如 Mac 上開發）回 `unknown`。"""
    out: dict[str, dict] = {}
    have = shutil.which("systemctl") is not None
    for unit, label in SERVICES:
        state = "unknown"
        if runner is not None:
            state = runner(unit)
        elif have:
            try:
                r = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True, timeout=2)
                state = (r.stdout.strip() or "unknown").splitlines()[0]
            except (OSError, subprocess.SubprocessError):
                state = "unknown"
        out[unit] = {"label": label, "state": state}
    return out


def duckd_request(request: dict, sockets=None, timeout: float = 2.0) -> dict | None:
    """問 duckd 的本機控制介面（UNIX socket）。連不上回 None。"""
    env = os.environ.get("DUCKD_SOCKET")
    candidates = [Path(env)] if env else []
    candidates += list(sockets if sockets is not None else DUCKD_SOCKETS)
    candidates.append(Path(os.environ.get("XDG_RUNTIME_DIR") or str(Path.home() / ".cache" / "nous-duck")) / "duckd.sock")
    for path in candidates:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(timeout)
                s.connect(str(path))
                s.sendall((json.dumps(request) + "\n").encode("utf-8"))
                line = s.makefile("r", encoding="utf-8").readline()
            reply = json.loads(line)
            return reply if isinstance(reply, dict) else None
        except (OSError, ValueError):
            continue
    return None


def duckd_summary(sockets=None) -> dict:
    reply = duckd_request({"cmd": "status"}, sockets)
    if not reply or not reply.get("ok"):
        return {"reachable": False}
    st = reply.get("state") or {}
    return {
        "reachable": True, "engaged": bool(reply.get("engaged")), "hub_connected": bool(reply.get("connected")),
        "mode": st.get("mode"), "mock": bool(st.get("mock")), "presence": st.get("presence"), "tracking": st.get("tracking"),
        "expression": st.get("expression"), "faults": st.get("faults") or [], "has_eyes": reply.get("eyes") is not None,
        "can_preview_expression": bool(reply.get("can_express")), "settings": reply.get("settings"),
        "head": head_state(reply),
        # 匯流排借給舵機控制台（調校模式，ADR-0019 §2.9）與上一次借出怎麼結束的
        "bus_lent": reply.get("bus_lent") if isinstance(reply.get("bus_lent"), dict) else None,
        "bus_lend_last": reply.get("bus_lend_last") if isinstance(reply.get("bus_lend_last"), dict) else None,
        "moves": moves_info(reply.get("moves")),
        # 語音辨識詞（ADR-0021）：duckd 讀到的版本；舊版 duckd 沒有這一塊
        "voice_phrases": reply.get("voice_phrases") if isinstance(reply.get("voice_phrases"), dict) else None,
        "try_move": reply.get("try_move") if isinstance(reply.get("try_move"), dict) else None,
        # 頭部扭力誰在看（ADR-0014 §G）；舊版 duckd 沒有這一塊 → 設定頁的「放到休息姿勢」按鈕不能用
        "hold_watch": reply.get("hold_watch") if isinstance(reply.get("hold_watch"), dict) else None,
        "parked": reply.get("parked"), "rest_pose_deg": reply.get("rest_pose_deg"),
        "eyes_panel": _eyes_panel(reply.get("eyes")),
        # 地面投影：duckd 沒有開 --projector 是 None；舊版 duckd 連這個欄位都沒有
        "projector": _projector(reply["projector"]) if "projector" in reply else {"supported": False},
        # 舵機讀值（頂端系統資訊）：duckd 沒接手匯流排時它本來就不給（None），這裡不補舊值
        "servo_voltage_v": _num((st.get("battery") or {}).get("voltage_v")),
        "servo_temp_max_c": _num((st.get("temperature_c") or {}).get("servo_max")),
    }


def _num(x) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _eyes_panel(eyes) -> dict | None:
    """設定頁「重新初始化眼睛螢幕」要的：在用哪種螢幕、duckd 有沒有這個功能、做過幾次；以及現在的幀率。"""
    if not isinstance(eyes, dict):
        return None
    return {"panel": eyes.get("panel"), "can_reinit": eyes.get("panel") == "gc9a01" and "refresh_s" in eyes,
            "reinits": eyes.get("panel_reinits") if isinstance(eyes.get("panel_reinits"), dict) else None,
            "last_reinit_age_s": eyes.get("last_reinit_age_s"), "hardware_error": eyes.get("hardware_error"),
            # 幀率（設定頁的「平時／休息時每秒畫幾幀」旁邊顯示）：duckd 回報的目標、實際（最近 3 秒，有送出才有）、用的是哪一個
            "fps_target": _num(eyes.get("fps_target")), "fps_actual": _num(eyes.get("fps_actual")),
            "fps_mode": eyes.get("fps_mode") if eyes.get("fps_mode") in ("normal", "rest") else None}


_PROJ_PHASE = {"off": "關著", "warming": "暖機中", "drawing": "正在畫", "showing": "顯示中"}
_PROJ_KIND = {"card": "字卡", "image": "圖片", "test": "測試圖"}
_PROJ_HDMI = {"connected": "有裝置", "disconnected": "沒有裝置"}


def _projector(v) -> dict:
    """設定頁「投影現在的狀態」。只挑固定的欄位；duckd 本來就不給畫面內容。"""
    if not isinstance(v, dict):
        return {"supported": True, "enabled_in_duckd": False}
    text = lambda k: str(v[k])[:120] if isinstance(v.get(k), str) else None  # noqa: E731
    return {"supported": True, "enabled_in_duckd": True, "ready": v.get("ready") is True, "on": v.get("on") is True, "mock": v.get("mock") is True,
            "phase_label": _PROJ_PHASE.get(v.get("phase"), "不知道"), "kind_label": _PROJ_KIND.get(v.get("kind")),
            "hdmi_label": _PROJ_HDMI.get(v.get("hdmi"), "不知道"), "why": text("why"), "last_error": text("last_error_text"),
            "power_off_failed": v.get("power_off_failed") is True, "ir": v.get("ir") is True}


#: duckd 的 hold_watch.state → 給人看的話（ADR-0014 §G；A 線 PR #110）
HEAD_STATE = {
    "active": ("出力中", "duckd 在控制頭部，會照指令動"),
    "parked": ("停放", "頭停在原位、扭力保持；duckd 持續監看電壓與溫度，不接受動作指令；約 {idle} 沒有對話就會慢慢放到休息姿勢"),
    "resting": ("正在放到休息姿勢", "duckd 正在把頭慢慢放下，放好就關扭力"),
    "relaxed": ("休息", "頭部扭力已關，頭靠自己的重量停在休息姿勢附近；不會出力"),
    "off": ("沒出力", "duckd 啟動後還沒接手過頭部"),
}


def _reason_text(why) -> str:
    why = str(why or "").strip()
    if why.startswith("idle "):
        return "閒置 " + why[5:].replace(" s", " 秒")
    return {"estop": "緊急停止", "bus closed": "匯流排關了"}.get(why, why)


def head_state(reply: dict) -> dict:
    """頭部現在是出力、停放、正在放下、休息，還是沒出力。照 duckd 回報的 hold_watch，不用猜的；舊版 duckd 沒有就說不知道。"""
    hw = reply.get("hold_watch")
    if not isinstance(hw, dict) or hw.get("state") not in HEAD_STATE:
        engaged = bool(reply.get("engaged"))
        return {"state": "active" if engaged else "unknown", "label": "出力中" if engaged else "不知道",
                "detail": "duckd 在控制頭部" if engaged else "執行中的 duckd 沒有回報停放／休息狀態（舊版）"}
    state = hw["state"]
    label, detail = HEAD_STATE[state]
    idle_s = reply.get("park_idle_s") if isinstance(reply.get("park_idle_s"), (int, float)) else 600  # duckd 的 PARK_IDLE_S
    idle = f"{idle_s / 60:g} 分鐘"
    detail = detail.format(idle=idle)
    why = _reason_text(hw.get("reason") if state == "resting" else hw.get("last_relax_reason") if state == "relaxed" else "")
    if why:
        detail += f"（原因：{why}）"
    out = {"state": state, "label": label, "detail": detail[:240]}
    rp = reply.get("rest_pose_deg")
    if isinstance(rp, dict):
        out["rest_pose_deg"] = {str(k): v for k, v in rp.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    return out


def moves_info(raw) -> dict | None:
    """duckd 回報的「語音動作」資訊：頭部上限（度）、動作庫名稱、它讀到的 moves.json 版本。格式不對就當沒回報。

    `{"head_limits_deg": {"head_yaw": [-45, 45], ...}, "gestures": ["nod", ...], "revision": n, "problems": [...]}`
    """
    if not isinstance(raw, dict):
        return None
    out: dict = {"head_limits_deg": None, "gestures": None, "revision": None, "problems": []}
    lim = raw.get("head_limits_deg")
    if isinstance(lim, dict):
        ok = {}
        for joint, pair in lim.items():
            if (isinstance(joint, str) and isinstance(pair, (list, tuple)) and len(pair) == 2
                    and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in pair) and pair[0] <= pair[1]):
                ok[joint] = (float(pair[0]), float(pair[1]))
        out["head_limits_deg"] = ok or None
    g = raw.get("gestures")
    if isinstance(g, list) and all(isinstance(x, str) for x in g):
        out["gestures"] = sorted(set(g))
    if isinstance(raw.get("revision"), int) and not isinstance(raw.get("revision"), bool):
        out["revision"] = raw["revision"]
    now = raw.get("bounds_now_deg")  # 頭有出力時，以接手位置算出的實際可動範圍
    if isinstance(now, dict):
        b = {j: [float(v[0]), float(v[1])] for j, v in now.items() if isinstance(j, str) and isinstance(v, (list, tuple)) and len(v) == 2
             and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v) and v[0] <= v[1]}
        out["bounds_now_deg"] = b or None
    else:
        out["bounds_now_deg"] = None
    if isinstance(raw.get("problems"), list):
        out["problems"] = [str(x)[:200] for x in raw["problems"][:10]]
    return out


def pi_summary() -> dict:
    out: dict = {"hostname": socket.gethostname()}
    try:
        out["cpu_temp_c"] = round(int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000.0, 1)
    except (OSError, ValueError):
        out["cpu_temp_c"] = None
    try:
        out["load1"] = round(os.getloadavg()[0], 2)
    except OSError:
        out["load1"] = None
    return out


def alerts(directory: Path, services: dict[str, dict]) -> list[dict]:
    """各服務自己回報、要明確顯示的問題（例如 duck-voice 的「麥克風沒有聲音」）。回報的行程已經不在就不算。"""
    out: list[dict] = []
    for unit, label in SERVICES:
        rep = read_applied(directory, unit)
        if not rep or not pid_alive(rep.get("pid")) or not isinstance(rep.get("alerts"), list):
            continue
        out += [{"service": unit, "label": label, "text": str(a)[:200]} for a in rep["alerts"][:5]]
    return out


#: 要讀同一項設定的服務在畫面上怎麼稱呼
_WHO = {schema.CAMERA: "鏡頭服務"}


def reports_of(directory: Path) -> dict[str, dict | None]:
    """每個服務回報的值；回報的行程已經不在就當作沒有。"""
    out: dict[str, dict | None] = {}
    for unit in {u for s in schema.SETTINGS for u in s.readers}:
        rep = read_applied(directory, unit)
        out[unit] = rep if rep and pid_alive(rep.get("pid")) else None
    return out


def shown_value(view: View, s: schema.Setting, reports: dict[str, dict | None]) -> Any:
    """頁面上「目前」的值。設定檔沒寫、而服務會照啟動參數時，用服務回報的實際值；沒有回報或各說各的就回 None（不知道）。"""
    if not s.args_fallback or view.source(s.key) != "unset":
        return view.values[s.key]
    got = [(reports.get(u) or {"values": {}})["values"].get(s.key) for u in s.readers]
    if not got or any(g != got[0] for g in got):
        return None
    try:
        return s.validate(got[0])
    except schema.SettingError:
        return None


def _say(v: Any) -> str:
    return f"{v:g}" if isinstance(v, float) else "開" if v is True else "關" if v is False else str(v)


def _effect_of(s: schema.Setting, unit: str, wanted: Any, rep: dict | None, state: str | None) -> dict:
    """一個服務對一項設定的狀態。`wanted` 是 None＝設定檔沒寫，照服務的啟動參數，沒有對錯可比。"""
    active, who = state == "active", _WHO.get(unit, unit)
    if rep is None:
        if unit == schema.CAMERA:  # 分得出「沒在跑」和「不知道有沒有在跑」
            return {"state": "no_report", "label": (
                "鏡頭服務在跑，但沒有回報它用的設定（還是舊版程式）" if active
                else "讀不到鏡頭服務有沒有在跑" if state in (None, "unknown")
                else "鏡頭服務沒在跑；下次啟動時會用這個值")}
        if active:
            return {"state": "not_reading", "label": f"{who} 在跑，但沒有回報它用的設定（還是舊版程式）"}
        return {"state": "service_down", "label": f"{who} 沒在跑；下次啟動時會用這個值"}
    if s.key not in rep["values"]:
        return {"state": "not_reading", "label": f"{who} 沒有回報這一項（程式版本比較舊）"}
    running = rep["values"][s.key]
    if running is None:
        # 服務在跑、有回報這一項，但套用失敗（例如找不到喇叭）：照實說原因，不寫「已生效」
        return {"state": "failed", "label": f"{who} 套用失敗：{rep.get('note') or '沒有說明原因'}"[:200]}
    if wanted is None or running == wanted:
        why_idle = (rep.get("inactive") or {}).get(s.key) if isinstance(rep.get("inactive"), dict) else None
        if why_idle:
            # 值讀到了，但現在不會有效果（例如頭部沒有出力）：不寫「已生效」，照實說原因
            return {"state": "inactive", "label": f"已讀到，但現在沒有效果：{why_idle}"[:200], "running": running}
        return {"state": "applied", "label": "已生效", "running": running}
    if s.apply == "restart":
        return {"state": "restart_needed", "label": f"要重啟 {who} 才生效（現在用的是 {_say(running)}）", "running": running}
    return {"state": "pending", "label": f"等 {who} 套用（現在用的是 {_say(running)}）", "running": running}


def effects(view: View, directory: Path, services: dict[str, dict], reports: dict[str, dict | None] | None = None) -> dict[str, dict]:
    """每一項設定「生效了沒」。依各服務自己回報的值判斷，不是用猜的。有好幾個服務要讀的，**每一個都套用了**才算。"""
    reports = reports_of(directory) if reports is None else reports
    out: dict[str, dict] = {}
    for s in schema.SETTINGS:
        if not s.readers:
            out[s.key] = {"state": "none", "label": schema.STATUS_LABEL[s.status]}
            continue
        if s.consumer == schema.NAV:  # 不是常駐服務，沒有回報可以核對：不寫「已生效」
            out[s.key] = {"state": "next_run", "label": "導航下一趟出發時會讀"}
            continue
        unset = s.args_fallback and view.source(s.key) == "unset"
        wanted = None if unset else view.values[s.key]
        each = [_effect_of(s, u, wanted, reports.get(u), services.get(u, {}).get("state")) for u in s.readers]
        worst = next((e for e in each if e["state"] not in ("applied", "inactive")), None) or next((e for e in each if e["state"] == "inactive"), each[0])
        running = [e.get("running") for e in each]
        if unset and all(r is not None for r in running) and any(r != running[0] for r in running):
            worst = {"state": "pending", "label": "兩邊的啟動參數不一樣：" + "、".join(f"{_WHO.get(u, u)} 是 {_say(r)}" for u, r in zip(s.readers, running))}
        elif unset and worst["state"] == "applied":
            worst = {**worst, "label": "服務照啟動參數在用這個值"}
        out[s.key] = worst
    return out


# ---------------------------------------------------------------- 鏡頭的即時狀態
#: 鏡頭服務每 2 秒寫一次（放記憶體檔案系統，服務停了就消失）。和設定的回報分開，才不會一直寫 SD 卡。
CAMERA_LIVE = Path("/run/duck-camera/status.json")
CAMERA_LIVE_MAX_AGE_S = 10.0
_CAM_STATE = {"on": "開著", "off": "關著", "missing": "沒有接上", "busy": "別的程式在用"}
_CAM_DOING = {"none": "沒有在用", "front": "導航看前面", "tags": "找標籤", "door": "看門", "photo": "對話拍照", "face": "看有沒有人"}
_CAM_CALIB = {"ok": "可以用", "missing": "沒有", "invalid": "不能用"}


def camera_live(path: Path = CAMERA_LIVE, now: float | None = None) -> dict:
    """鏡頭現在開或關。讀不到、太舊、格式不對都回 `{"ok": False, "why": ...}`，不拿舊的頂替。

    只挑固定的欄位；其他的（尤其是跟人有關的）就算檔案裡有也不往外送。
    """
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"ok": False, "why": "鏡頭服務沒有在寫即時狀態（沒在跑，或還是沒有這個功能的版本）"}
    except (OSError, ValueError):
        return {"ok": False, "why": "即時狀態的檔案讀不出來"}
    at = doc.get("at") if isinstance(doc, dict) else None
    if not isinstance(at, (int, float)) or isinstance(at, bool) or not isinstance(doc.get("camera"), str) or doc["camera"] not in _CAM_STATE:
        return {"ok": False, "why": "即時狀態的格式不對"}
    if not abs((time.time() if now is None else now) - at) <= CAMERA_LIVE_MAX_AGE_S:
        return {"ok": False, "why": f"超過 {CAMERA_LIVE_MAX_AGE_S:g} 秒沒有更新"}
    out = {"ok": True, "camera": doc["camera"], "camera_label": _CAM_STATE[doc["camera"]]}
    for key, words in (("doing", _CAM_DOING), ("calibration", _CAM_CALIB)):
        v = doc.get(key)
        out[key + "_label"] = words.get(v, "不知道") if isinstance(v, str) else "不知道"
    out["why"] = str(doc["why"])[:120] if isinstance(doc.get("why"), str) and doc["camera"] != "on" else ""
    return out
