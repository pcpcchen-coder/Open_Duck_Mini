"""拆腿版：控制台的「操控」頁**經 duckd** 控制整隻鴨子（`--tracks-via-duckd`；拆腿版的部署預設，A 線 #243）。

2026-12-19 使用者決定（整合線轉述，原話）：「我要鴨子移動都要參考055(IMU) ，包含控制台．此外，對話的動作也都要可用！
脖子的動作跟表情也要正常．不要再切開！」「我要鴨子整體可以一起控制，不要再分只控頭 或是只控輪子！通通一起控制！」

所以平常只有這一條路：匯流排、BNO055、眼睛都在 duckd 手上，這個模組只把頁面的操作轉成 duckd 本機控制介面的指令
（介面是 A 線、J 線 2026-12-19 在共用筆記對齊的；duckd 那一側是 A 線：A2a #245、A2b #248，2026-12-19 都已合併）：

- 搖桿／方向鍵 → `drive-cmd {vx, vy:0, yaw, duration 0.5}`，頁面每 0.15 s 送一次。A2a 之後 yaw 是**車身真的轉速**
  （duckd 的 track_core 用陀螺儀追），上限 `yaw_max_body`；A2a 之前的 duckd 沒有航向回饋，yaw 是運動學轉速，照實寫。
- 轉到角度 → `drive-turn {deg, turn_id, duration 0.5}`，同一個 turn_id 每 0.15 s 重送當心跳；放開／離開頁面就停送。
- 頭頸滑桿 → `look {targets_deg, hold_s 2}`（每 0.2 s）：最後指令優先，放手 2 s 交還對話（使用者選「最後指令優先」）。
  範圍、限速、低電壓／過熱／緊急停止全部在 duckd 判斷，這裡不重做。
- 表情按鈕 → `express {name, duration_s 5, sound: true}`（使用者「加表情按鈕」「要有音效」）。
  清單從 duckd 的 `expressions` 拿，只列 `nous_allowed`；音效回報 played true／false＋原因／null（不知道）照實轉給頁面。
- 鴨子燈 → `light {on}`（duckd/light.py，2026-12-27）：狀態只用 duckd 回讀的 `on`，不記「按了什麼」。沒回讀到就寫未確認。
- 履帶出力 → duckd 的頭沒有接手時先 `engage` 再 `release`（頭維持目前位置、停放），再 `drive-start`。
  A2a 之後 `drive-start` 會查 IMU：讀不到、零偏還沒估過、IMU 校正檔壞了就拒絕（錯誤碼 imu_*），照實顯示。
- 緊急停止 → duckd `estop`（履帶照斜坡停、頭也停）；解除 → `clear-estop`。
- IMU 讀值（感測分頁）→ `imu-status`：duckd 持有 BNO055，控制台**不開 I2C**。

duckd 是舊版（沒有對應的指令，回 `unknown cmd`；航向、轉到角度、IMU 要 A2a，頭頸、表情清單、音效回報要 A2b）、連不上、匯流排借出時，`features` 照實寫哪些功能不能用、為什麼。

調校（維修）模式（控制台向 duckd 借匯流排）：不能開車、不能從這裡動頭（頭由關節滑桿控制）；履帶狀態改由
`local`（tracks.TrackDrive，只讀）讀，進來時扭力開著就照規則關掉。

驗證層級：單元測試（假的 duckd：`fake_duckd.py` 與測試裡的回覆，欄位對齊 #245／#248）；沒有和真的 duckd 程式接起來測。
實機（整合線轉述）：A 線 2026-12-19 部署後左轉 90° 驗收一次通過；右轉、搖桿、頁面動頭頸、表情音效還沒在實機驗。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

from .handoff import duckd_request
from .track_core import CalibrationStatus, DriveConfig, Limits
from .tracks import DEFAULT_SPEED_MPS, NO_DRIVE_IN_SERVICE, SPEED_CHOICES_MPS, TrackError

#: 每筆 drive-cmd 管多久（秒）：等於 deadman，頁面不再送就停
COMMAND_S = DriveConfig().deadman_s
#: 開車指令的來源（ADR-0028 §2.3 第 3 點，duckd #258）：控制台是人在操作，明確帶 operator（優先序比導航的 mission 高）。
#: 舊版 duckd 不認得這個欄位也沒關係（沒帶本來就當 operator）。
SOURCE = "operator"
DRIVE_STATUS_EVERY_S = 0.25
STATUS_EVERY_S = 1.0
FAST_TIMEOUT_S = 1.0
SLOW_TIMEOUT_S = 15.0  # engage／release 會等頭到位
EXPRESS_TIMEOUT_S = 2.0  # duckd 最多等 duck-voice 0.3 s
LOOK_HOLD_S = 2.0  # 放手 2 s 交還對話（使用者選「最後指令優先」）
EXPRESS_S = 5.0
TURN_MAX_DEG = 720.0
IMU_EVERY_S = 0.5
EXPR_EVERY_S = 30.0
HEAD_JOINTS = ("neck_pitch", "head_pitch", "head_yaw", "head_roll")
OLD = "執行中的 duckd 是舊版"
#: duckd 開關燈失敗的 cause → （結果, 說明）。後兩種可能已經動了，不能說「沒有開」（protocol/README「鴨子燈」）
LIGHT_FAILED = {
    "light_disabled": ("refused", "這隻鴨子的燈還沒啟用"),
    "light_closed": ("refused", "duckd 正在結束，沒有動燈"),
    "light_open_failed": ("refused", "控制燈的腳位打不開，這次沒有動到燈"),
    "light_write_failed": ("failed", "讀寫控制燈的腳位時出錯，不確定燈現在是開還是關"),
    "light_readback_mismatch": ("failed", "回讀和要求的不同，不確定燈現在是開還是關"),
}
RISE_TIMEOUT_S = 15.0  # duckd 的 rise 最多等約 12 s


def low_voltage_text(retry_after_s) -> str:
    """行駛中低電壓停車（A 線 #288）之後被擋的原因：不是被別人接手。"""
    left = f"，約 {float(retry_after_s):.0f} 秒後才能再出發" if isinstance(retry_after_s, (int, float)) else "，等一下才能再出發"
    return f"驅動電壓太低，鴨子剛自己停車{left}（電壓還撐不住會再停一次）"


def _unknown(reply: dict | None) -> bool:
    return bool(reply) and not reply.get("ok") and "unknown cmd" in str(reply.get("error") or "")


class DuckdTrackDrive:
    via = "duckd"

    def __init__(self, controller, calibration: CalibrationStatus, socket_path: Path | str,
                 request: Callable[[Path | str, dict, float], dict | None] = duckd_request,
                 clock: Callable[[], float] = time.monotonic, local=None):
        self.controller = controller
        self.calibration = calibration
        self.path = Path(socket_path)
        self._request = request
        self.clock = clock
        self.log = controller.log
        #: 取鎖順序固定「controller.lock → self.lock」（控制迴圈就是這樣拿）。`local` 用的是 controller.lock，
        #: 所以會呼叫 `local` 的方法要先拿 controller.lock，反過來會互相卡死（2026-12-24 實機發生過）。
        self.lock = threading.RLock()
        self.speed_mps = DEFAULT_SPEED_MPS
        self._cfg = DriveConfig()
        self._limits = Limits()
        self.reason: str | None = "還沒讀到 duckd 狀態"
        self._estop: str | None = None
        self._drive_status: dict | None = None
        self._status: dict | None = None
        self._next_drive = 0.0
        self._next_status = 0.0
        self._next_imu = 0.0
        self._next_expr = 0.0
        #: 調校（維修）模式裡讀履帶狀態用（tracks.TrackDrive，只讀）；None＝不讀
        self.local = local
        self.service = False  # 控制台借著匯流排（調校模式）
        self._imu: dict | None = None
        self._imu_reason: str | None = "還沒讀到 duckd 的 IMU"
        self._expr: list[dict] | None = None
        self._expr_reason: str | None = "還沒讀到 duckd 的表情清單"
        self._reachable = False
        self.last_express: dict | None = None
        self.last_look: dict | None = None
        self.last_light: dict | None = None
        self.last_turn: dict | None = None

    # ------------------------------------------------------------ duckd
    def _call(self, cmd: str, timeout: float = FAST_TIMEOUT_S, **fields) -> dict:
        reply = self._request(self.path, {"cmd": cmd, **fields}, timeout)
        if reply is None:
            raise TrackError(f"連不上 duckd（{self.path}）：duckd 有在跑嗎？不知道履帶的狀態，請看車子、必要時切舵機電源")
        return reply

    def _ok(self, cmd: str, timeout: float = FAST_TIMEOUT_S, **fields) -> dict:
        reply = self._call(cmd, timeout, **fields)
        if not reply.get("ok"):
            err = str(reply.get("error") or reply)
            if reply.get("reason") == "low_voltage":  # 行駛中低電壓停車之後的 10 s（A 線 #288）
                err = low_voltage_text(reply.get("retry_after_s"))
            if "unknown cmd" in err:
                err = "執行中的 duckd 是舊版，還不會開履帶；請更新 duckd 並加 --tracks"
            raise TrackError(f"duckd {cmd}：{err}")
        return reply

    @property
    def drive(self):
        """伺服器迴圈看 `drive.estop_reason` 決定要不要把控制台的緊急停止轉給履帶。"""
        d = (self._drive_status or {}).get("drive") or {}
        return SimpleNamespace(estop_reason=self._estop or d.get("estop"))

    def _heading_on(self) -> bool:
        """duckd 有航向回饋（A2a 之後的 drive-status 有 heading 欄位）。"""
        return isinstance((self._drive_status or {}).get("heading"), dict)

    def yaw_max(self) -> float:
        """搖桿轉向的上限（rad/s）。

        A2a 之後是**車身真的轉速**：duckd 回報的 yaw_max_body（最高速度 0.11 m/s 時原地轉做得到的轉速），
        照頁面選的速度檔位按比例縮（檔位同時限制前進與轉向）。A2a 之前是運動學上限（沒有航向回饋）。"""
        body = (self._drive_status or {}).get("yaw_max_body")
        if self._heading_on() and isinstance(body, (int, float)) and body > 0:
            return float(body) * self.speed_mps / max(SPEED_CHOICES_MPS)
        return self.speed_mps / (self._cfg.track_width_m / 2)

    # ------------------------------------------------------------ 伺服器的連線／釋放（經 duckd 時不用做事）
    def attach(self) -> None:
        """控制台「進入調校模式」借走匯流排：duckd 已經先讓履帶停下、關扭力。這裡只讀（`local`），不能開車。"""
        self.service = True
        if self.local is not None:
            self.local.attach()

    def detach(self) -> None:
        """結束調校：`local` 照規則停下、關扭力（應該本來就關著），匯流排還給 duckd。"""
        if self.local is not None:
            self.local.detach()
        self.service = False
        self._next_drive = self._next_status = 0.0

    # ------------------------------------------------------------ 指令
    def _not_in_service(self) -> None:
        if self.service:
            raise TrackError(NO_DRIVE_IN_SERVICE)

    def command(self, vx: float, yaw: float) -> dict:
        with self.lock:
            self._not_in_service()
            if self._estop:
                raise TrackError(f"履帶緊急停止中（{self._estop}），先按「解除緊急停止」")
            v = max(-self.speed_mps, min(self.speed_mps, vx))
            w = max(-self.yaw_max(), min(self.yaw_max(), yaw))
            notes = []
            if abs(v - vx) > 1e-3 or abs(w - yaw) > 1e-2:
                notes.append(f"超過速度上限，夾到 {v:.3f} m/s、{w:.2f} rad/s")
            reply = self._ok("drive-cmd", vx=v, vy=0.0, yaw=w, duration=COMMAND_S, source=SOURCE)
            if reply.get("clamped"):
                notes.append("duckd 又夾了一次（履帶速度上限）")
            return {"notes": notes}

    def stop(self) -> None:
        """放開方向鍵：速度 0（照斜坡停下、扭力保持）。履帶沒在 ready 就不用送。"""
        with self.lock:
            if ((self._drive_status or {}).get("state")) != "ready":
                return
            try:
                self._ok("drive-cmd", vx=0.0, vy=0.0, yaw=0.0, duration=COMMAND_S, source=SOURCE)
            except TrackError as exc:  # 停不了要讓使用者知道；duckd 自己 0.5 s 後也會停
                self.log("error", f"履帶停止指令沒送到：{exc}")
                raise

    def turn(self, deg: float, turn_id: str) -> dict:
        """轉到角度（相對開始時的航向，正值左轉，|deg| ≤ 720）。同一個 turn_id 重送＝心跳。"""
        with self.lock:
            self._not_in_service()
            if self._estop:
                raise TrackError(f"履帶緊急停止中（{self._estop}），先按「解除緊急停止」")
            if not isinstance(turn_id, str) or not turn_id or len(turn_id) > 64:
                raise TrackError("turn_id 要是 1～64 字的字串")
            if abs(deg) > TURN_MAX_DEG:
                raise TrackError(f"角度最多 ±{TURN_MAX_DEG:g}°")
            reply = self._call("drive-turn", FAST_TIMEOUT_S, deg=float(deg), turn_id=turn_id, duration=COMMAND_S, source=SOURCE)
            if _unknown(reply):
                raise TrackError(f"{OLD}（要 A2a）：還不會「轉到角度」（要有 IMU 航向回饋）")
            if not reply.get("ok"):
                raise TrackError(f"duckd drive-turn：{reply.get('error') or reply}")
            self.last_turn = reply.get("turn")
            return {"turn": self.last_turn}

    def look(self, targets_deg: dict) -> dict:
        """頭頸目標（度）。duckd 夾範圍、限速、判斷能不能動；停留 2 s（放手 2 s 交還對話）。"""
        with self.lock:
            if self.service:
                raise TrackError("調校（維修）模式：頭由左邊的關節滑桿控制；結束調校才能從「操控」頁動頭")
            bad = [n for n in targets_deg if n not in HEAD_JOINTS]
            if bad or not targets_deg:
                raise TrackError(f"只能動 {'、'.join(HEAD_JOINTS)}（收到 {bad or '沒有角度'}）")
            reply = self._call("look", FAST_TIMEOUT_S * 2, targets_deg={k: float(v) for k, v in targets_deg.items()},
                               hold_s=LOOK_HOLD_S)
            if _unknown(reply):
                raise TrackError(f"{OLD}（要 A2b）：不會 look")
            if not reply.get("ok"):
                raise TrackError(f"duckd look：{reply.get('error') or reply}")
            self.last_look = {k: reply.get(k) for k in ("goal_deg", "clamped", "bounds_deg", "reach_s", "hold_s", "auto_engaged")}
            self._next_status = 0.0
            return {"look": self.last_look}

    def express(self, name: str) -> dict:
        """手動表情 5 s、要音效（播不播由 duck-voice 決定）。回 duckd 的結果（眼睛、聲音分開）。

        duckd 最多等 duck-voice 0.3 s 才回覆，所以**等的時候不拿鎖**：搖桿、轉向心跳、頭頸、讀狀態不會被表情卡住。"""
        if not isinstance(name, str) or not name:
            raise TrackError("表情名稱要是字串")
        with self.lock:
            allowed = {e.get("id") for e in self._expr or [] if e.get("nous_allowed")}
            known = self._expr is not None
        if known and name not in allowed:
            raise TrackError(f"這個表情不能手動按：{name}")
        reply = self._call("express", EXPRESS_TIMEOUT_S, name=name, duration_s=EXPRESS_S, sound=True)
        if not reply.get("ok"):
            raise TrackError(f"duckd express：{reply.get('error') or reply}")
        snd = reply.get("sound")
        result = {
            "name": name, "t": round(time.time(), 1),
            "eyes": {"ok": True, "seconds": reply.get("seconds"), "panel": reply.get("panel")},
            # duckd 沒回 sound（A2b 之前的本機 express 不提示 duck-voice）：這版不會出聲
            "sound": snd if isinstance(snd, dict) else {"requested": True, "played": False, "reason": "duckd_no_sound"},
        }
        with self.lock:
            self.last_express = result
            self._next_status = 0.0
        return {"express": result}

    def set_speed(self, mps: float) -> None:
        with self.lock:
            if mps not in SPEED_CHOICES_MPS:
                raise TrackError(f"履帶速度上限只能是 {SPEED_CHOICES_MPS} m/s")
            self.speed_mps = mps
            self.log("info", f"履帶速度上限 {mps:.2f} m/s")

    def set_torque(self, on: bool) -> str:
        with self.controller.lock, self.lock:
            if self.service:
                if on:
                    raise TrackError(NO_DRIVE_IN_SERVICE)
                return self.local.set_torque(False) if self.local is not None else "調校模式：履帶沒有出力"
            if not on:
                self._ok("drive-stop", source=SOURCE)
                self.log("info", "履帶照減速斜坡停下後放鬆（duckd）")
                self._next_drive = 0.0
                return "先照減速斜坡停下，停了再放鬆"
            if self._estop:
                raise TrackError(f"履帶緊急停止中（{self._estop}），先按「解除緊急停止」")
            st = self._ok("status", FAST_TIMEOUT_S * 2)
            if st.get("bus_lent"):
                raise TrackError(f"匯流排借給{st['bus_lent'].get('holder', '別的程式')}中：先按「結束調校模式」")
            if st.get("tracks") is None:
                raise TrackError("這個 duckd 沒有啟用履帶驅動（拆腿版要加 --tracks）")
            msg = ""
            if not st.get("engaged") and not st.get("parked"):
                # 頭沒接手（匯流排沒開）：接手後馬上停放，頭維持目前位置、扭力保持；叫醒時照常抬頭對話
                self._ok("engage", SLOW_TIMEOUT_S)
                rel = self._ok("release", SLOW_TIMEOUT_S)
                msg = "duckd 接手匯流排（頭維持目前位置並停放）；"
                self.log("info", f"履帶：duckd 先接手匯流排，頭停放（parked={rel.get('parked')}）")
            reply = self._call("drive-start", FAST_TIMEOUT_S * 3, source=SOURCE)
            if not reply.get("ok"):
                code = reply.get("reason") or reply.get("code")
                raise TrackError(f"duckd drive-start：{reply.get('error') or reply}" + (f"（{code}）" if code else ""))
            self._next_drive = 0.0
            self.log("info", "履帶出力（duckd，目標速度 0）")
            return msg + "履帶出力"

    def stop_mission(self) -> str:
        """「停止導航」：送 operator 的 drive-stop（人的停止一律有效）。duckd 照減速斜坡停車、停穩後放鬆；
        導航之後再送的指令會被擋（ADR-0028 §2.3：導航收到 preempted 就結束任務）。"""
        with self.lock:
            self._not_in_service()
            owner = (self._drive_status or {}).get("owner") or {}
            self._ok("drive-stop", source=SOURCE)
            self._next_drive = 0.0
            who = "導航（mission）" if owner.get("source") == "mission" else (owner.get("source") or "沒有人")
            self.log("info", f"按了「停止導航」：送 operator 的 drive-stop（當時開車的是 {who}），車照減速斜坡停下後放鬆")
            return "已送停止：車照減速斜坡停下後放鬆"

    def rise(self, hold_s: float) -> dict:
        """頭抬到對話姿勢並停留 `hold_s`（A 線 #289：`rise {auto: true, hold_s}`；ADR-0030 §7「頭」）。
        再送一次＝續約。duckd 等抬好才回（最多約 12 s）。回覆照原樣交給呼叫的人判斷（`ok: false` 不丟例外）；
        連不上 duckd 丟 TrackError。"""
        return self._call("rise", RISE_TIMEOUT_S, auto=True, hold_s=float(hold_s))

    def head_status(self) -> dict | None:
        """**當下**問 duckd 的 status `head`（不用快取；點地圖出發看「看路請求」結束後頭有沒有抬回，A 線 #295）。
        問不到、舊版沒有 head 欄位回 None。"""
        try:
            st = self._ok("status", FAST_TIMEOUT_S * 2)
        except TrackError:
            return None
        head = st.get("head")
        return head if isinstance(head, dict) else None

    def light(self, on: bool) -> dict:
        """開關鴨子燈。回讀等於要求的才算 confirmed；回了 ok 但沒有回讀是 unconfirmed；沒回覆是 unknown。

        拿著鎖送：這樣送出之前開始的 `status` 輪詢不會晚一步把舊的狀態蓋回來。"""
        if not isinstance(on, bool):
            raise TrackError("on 要是 true 或 false")
        with self.lock:
            reply = self._request(self.path, {"cmd": "light", "on": on}, FAST_TIMEOUT_S)
            view = (reply or {}).get("light")
            cause = None
            if reply is None:
                result, text = "unknown", "沒有收到 duckd 的回覆，不確定燈有沒有動"
            elif _unknown(reply):
                result, text = "refused", f"{OLD}，還不會控制燈"
            elif not reply.get("ok"):
                cause = reply.get("cause")
                result, text = LIGHT_FAILED.get(cause, ("failed", f"duckd light：{reply.get('error') or reply}"))
            elif isinstance(view, dict) and view.get("on") is on:
                result, text = "confirmed", f"已{'開' if on else '關'}，duckd 回讀確認"
            else:
                result, text = "unconfirmed", "未確認：duckd 收到了，但沒有回讀到燈的狀態"
            if reply is None:
                self._status = None  # 之前讀到的狀態不能再當成現在的
            elif isinstance(view, dict) and self._status is not None:
                self._status = {**self._status, "light": view}
            self._next_status = 0.0
            self.last_light = {"requested": on, "result": result, "cause": cause, "text": text, "t": round(time.time(), 1)}
            if result not in ("confirmed", "unconfirmed"):
                raise TrackError(f"鴨子燈：{text}")
            return {"light": self.last_light}

    def _light_snapshot(self, st: dict) -> dict:
        """頁面用的燈：`ok` 是能不能按，`on` 是 duckd 回讀的腳位狀態（true／false／null 讀不到）。"""
        v = st.get("light")
        if self._status is None:
            reason = f"連不上 duckd（{self.path}）"
        elif "light" not in st:
            reason = f"{OLD}，還不會控制燈"
        elif not isinstance(v, dict):
            reason = LIGHT_FAILED["light_disabled"][1]
        else:
            on = v.get("on")
            return {"ok": True, "reason": None, "on": on if isinstance(on, bool) else None, "mock": bool(v.get("mock")),
                    "problem": v.get("problem"), "last": self.last_light}
        return {"ok": False, "reason": reason, "on": None, "mock": False, "problem": None, "last": self.last_light}

    def homebase_block(self) -> str | None:
        """「鴨子的家」存檔前**當下**問 duckd 誰在開車（不用快取的 drive-status）。None＝可以存；否則是不能存的原因。
        問不到、舊版 duckd 不回報 owner 時也不存：確認不了導航沒在開車，就不改它要用的地圖。"""
        try:
            ds = self._ok("drive-status")
        except TrackError as exc:
            return f"問不到 duckd 現在誰在開車（{exc}），先不存"
        if "owner" not in ds:
            return f"{OLD}，不回報誰在開車，確認不了導航沒有在開車，先不存"
        if ((ds.get("owner") or {}).get("source")) == "mission":
            return "導航任務正在開車，不能改鴨子的家：先在「操控」按「停止導航」，或等任務結束"
        return None

    def estop(self, reason: str) -> None:
        with self.controller.lock, self.lock:
            if self.local is not None and self.service:
                self.local.estop(reason)
            first = self._estop is None
            self._estop = reason
            try:
                self._ok("estop")
            except TrackError as exc:
                self.log("error", f"履帶緊急停止沒送到 duckd：{exc}。請直接切斷舵機電源")
                return
            if first:
                self.log("error", f"履帶緊急停止：{reason}（duckd 照減速斜坡停下並鎖住）")

    def reset_estop(self) -> None:
        with self.controller.lock, self.lock:
            if self.local is not None and self.service:
                self.local.reset_estop()
            if self._estop is None and not self.drive.estop_reason:
                return
            try:
                self._ok("clear-estop")
            except TrackError as exc:
                self.log("error", f"解除緊急停止沒送到 duckd：{exc}")
                return
            self.log("info", f"履帶解除緊急停止（原因：{self._estop or self.drive.estop_reason}）。要再按「履帶出力」")
            self._estop = None

    # ------------------------------------------------------------ 每個週期：讀 duckd 狀態
    def tick(self, force: bool = False) -> None:
        with self.controller.lock, self.lock:
            now = self.clock()
            if self.service and self.local is not None:
                self.local.tick(force)
            if force or now >= self._next_status:
                self._next_status = now + STATUS_EVERY_S
                self._status = self._request(self.path, {"cmd": "status"}, FAST_TIMEOUT_S)
                was = self._reachable
                self._reachable = self._status is not None
                # 連上（含 duckd 重新啟動後）重新拿表情清單；之後每 30 s 再拿一次（duckd 換版也跟得上）
                if self._reachable and (not was or now >= self._next_expr):
                    self._next_expr = now + EXPR_EVERY_S
                    self._load_expressions()
            if force or now >= self._next_imu:
                self._next_imu = now + IMU_EVERY_S
                self._read_imu()
            if not force and now < self._next_drive:
                return
            self._next_drive = now + DRIVE_STATUS_EVERY_S
            reply = self._request(self.path, {"cmd": "drive-status"}, FAST_TIMEOUT_S)
            if reply is None:
                self._drive_status = None
                self.reason = f"連不上 duckd（{self.path}）"
            elif not reply.get("ok"):
                self._drive_status = None
                err = str(reply.get("error") or reply)
                self.reason = ("執行中的 duckd 是舊版，還不會開履帶；請更新 duckd 並加 --tracks"
                               if "unknown cmd" in err else err)
            else:
                self._drive_status = reply
                lent = (self._status or {}).get("bus_lent")
                self.reason = f"匯流排借給{lent.get('holder', '別的程式')}中（調校模式）" if lent else None

    def _load_expressions(self) -> None:
        reply = self._request(self.path, {"cmd": "expressions"}, FAST_TIMEOUT_S)
        if reply is None:
            self._expr, self._expr_reason = None, f"連不上 duckd（{self.path}）"
        elif _unknown(reply):
            self._expr, self._expr_reason = None, OLD + "（要 A2b）：沒有表情清單"
        elif not reply.get("ok"):
            self._expr, self._expr_reason = None, str(reply.get("error") or reply)
        else:
            self._expr = [e for e in reply.get("expressions") or [] if isinstance(e, dict) and e.get("id")]
            self._expr_reason = None

    def _read_imu(self) -> None:
        reply = self._request(self.path, {"cmd": "imu-status"}, FAST_TIMEOUT_S)
        if reply is None:
            self._imu, self._imu_reason = None, f"連不上 duckd（{self.path}）"
        elif _unknown(reply):
            self._imu, self._imu_reason = None, OLD + "（要 A2a）：還沒有 imu-status（duckd 還沒持有 BNO055）"
        elif not reply.get("ok"):
            # 讀值過期或 duckd 沒持有（code imu_unavailable）：照實寫 error；控制台仍不開 I2C（imu_owned）
            self._imu, self._imu_reason = None, str(reply.get("error") or reply)
        else:
            # duckd（A2a #245）的欄位放在最上層，ok 也是讀值本身的 ok；舊草案的巢狀 {"imu": {...}} 也收
            self._imu = dict(reply["imu"]) if isinstance(reply.get("imu"), dict) else dict(reply)
            self._imu_reason = None

    def duckd_status(self) -> dict | None:
        """最近一次輪詢到的 duckd `status`（只讀、不另外問）；連不上是 None。"""
        with self.lock:
            return self._status

    def imu_owned(self) -> bool:
        """duckd 在跑、而且是持有 BNO055 的版本（有 imu-status）：控制台不能自己開 I2C。

        舊版 duckd（沒有 imu-status）不碰 BNO055，連不上 duckd 時也沒人用它：這兩種情況控制台可以自己讀（不能開車）。"""
        with self.lock:
            return self._reachable and not (self._imu is None and (self._imu_reason or "").startswith(OLD))

    def imu_snapshot(self) -> dict:
        """感測分頁的 IMU 欄位：由 duckd 提供（控制台不開 I2C）。"""
        with self.lock:
            if self._imu is None:
                return {"ok": False, "via": "duckd", "error": self._imu_reason or "沒有資料"}
            return {**self._imu, "via": "duckd"}

    def _features(self, ds: dict, st: dict) -> dict:
        """每個功能能不能用、為什麼（頁面照這個 disabled 並顯示原因）。"""
        def f(ok: bool, reason: str | None = None) -> dict:
            return {"ok": bool(ok), "reason": None if ok else reason}
        if self.service:
            why = "調校（維修）模式：先結束調校才能開車"
            return {"drive": f(False, why), "turn": f(False, why), "heading": f(False, why),
                    "head": f(False, "調校（維修）模式：頭由左邊的關節滑桿控制"),
                    "expressions": f(self._expr is not None and bool(st.get("can_express", True)), self._expr_reason or "眼睛沒在跑"),
                    "imu": f(self._imu is not None, self._imu_reason)}
        if self._status is None:
            down = f"連不上 duckd（{self.path}）"
            return {k: f(False, down) for k in ("drive", "turn", "heading", "head", "expressions", "imu")}
        drive_ok = self.reason is None and bool(ds) and bool((ds.get("calibration") or {}).get("calibrated"))
        drive_why = self.reason or ("方向未校正" if ds else "沒有 drive-status")
        h = ds.get("heading")
        if not isinstance(h, dict):
            heading = f(False, OLD + "（要 A2a）：這條路徑還沒有航向回饋（開車沒有參考 IMU）")
        else:
            heading = f(bool(h.get("ok")), h.get("reason_text") or h.get("reason") or "IMU 不能用")
        state = ds.get("state")
        if not heading["ok"]:
            turn = f(False, heading["reason"])
        elif state != "ready":
            turn = f(False, "履帶還沒出力：先按「履帶出力」")
        else:
            turn = f(drive_ok, drive_why)
        head = st.get("head")
        if st.get("bus_lent"):
            head_f = f(False, "匯流排借給控制台（調校模式）中")
        elif not isinstance(head, dict):
            head_f = f(False, OLD + "（要 A2b）：status 沒有 head 欄位，頭頸滑桿不能用")
        elif head.get("owner") == "estop":
            head_f = f(False, "緊急停止中")
        else:
            head_f = f(True)
        if st.get("can_express") is False:
            expr = f(False, "duckd 的眼睛沒在跑（eyes renderer is not running）")
        else:
            expr = f(self._expr is not None, self._expr_reason)
        return {"drive": f(drive_ok, drive_why), "turn": turn, "heading": heading, "head": head_f,
                "expressions": expr, "imu": f(self._imu is not None, self._imu_reason)}

    # ------------------------------------------------------------ 狀態（欄位和 tracks.TrackDrive.snapshot 相同，多 via／duckd）
    def snapshot(self) -> dict:
        with self.controller.lock, self.lock:
            snap = self._snapshot_drive()
            ds = self._drive_status or {}
            st = self._status or {}
            if self.service and self.local is not None:  # 調校模式：履帶狀態由控制台只讀
                loc = self.local.snapshot()
                snap.update(wheels=loc["wheels"], warnings=loc["warnings"], service_reason=loc.get("reason"))
            snap["service"] = self.service
            snap["features"] = self._features(ds, st)
            for k in ("heading", "applied", "turn", "yaw_max_body", "rate_saturated", "vx_yielded", "vx_requested",
                      "owner", "preempted_count", "last_preempted", "last_stop", "low_voltage", "mock_mission"):
                snap[k] = ds.get(k)
            # 舊版 duckd（#258 之前）沒有 owner 欄位：頁面不顯示「誰在開車」，也不報錯
            snap["owner_known"] = "owner" in ds
            head = st.get("head") if isinstance(st.get("head"), dict) else None
            snap["head"] = head
            snap["presence"] = (st.get("state") or {}).get("presence")
            # 醒著時段（A 線 #301，ADR-0031）；舊版 duckd 沒有這個欄位 → None，頁面照實說
            snap["awake"] = st.get("awake") if isinstance(st.get("awake"), dict) else None
            # 電池預警的門檻（設定頁 eyes.low_battery_warn_v）與等級；舊版 duckd 沒有 → None
            ba = st.get("battery_alert") if isinstance(st.get("battery_alert"), dict) else None
            snap["battery_alert"] = None if ba is None else {"level": ba.get("level"), "warn_v": ba.get("warn_v")}
            eyes = st.get("eyes") if isinstance(st.get("eyes"), dict) else None
            snap["eyes"] = None if eyes is None else {k: eyes.get(k) for k in ("expression", "expression_source", "expression_until_s", "panel", "fps_actual")}
            snap["expressions"] = [e for e in self._expr or [] if e.get("nous_allowed")]
            snap["last_express"] = self.last_express
            snap["last_look"] = self.last_look
            snap["light"] = self._light_snapshot(st)
            snap["mock_duckd"] = bool(st.get("mock"))
            return snap

    def _snapshot_drive(self) -> dict:
        with self.lock:
            ds = self._drive_status or {}
            st = self._status or {}
            d = ds.get("drive") or {}
            state = ds.get("state")
            fault = list(ds.get("fault") or [])
            wheels = list(ds.get("wheels") or [])
            for w in wheels:  # duckd 停在 off 時扭力讀值可能是 None：照狀態補
                if w.get("torque") is None:
                    w["torque"] = state in ("ready", "stopping") if state else None
            return {
                "via": self.via,
                "available": not self.service and self.reason is None and bool(ds) and bool((ds.get("calibration") or {}).get("calibrated")),
                "reason": ("調校（維修）模式：先結束調校才能開車" if self.service else None) or self.reason
                          or (None if (ds.get("calibration") or {}).get("calibrated", True) else "方向未校正"),
                "wheels": wheels,
                "drive": {
                    "cmd_vx": d.get("cmd_vx", 0.0),
                    "cmd_yaw": d.get("cmd_yaw", 0.0),
                    "left_mps": d.get("left_mps", 0.0),
                    "right_mps": d.get("right_mps", 0.0),
                    "stopped": d.get("stopped", True),
                    "deadman": bool(d.get("deadman")),
                    "clamped": bool(d.get("clamped")),
                    "estop": self._estop or d.get("estop"),
                    "pending_torque_off": state == "stopping",
                },
                "limits": {
                    "speed_mps": self.speed_mps,
                    "speed_choices_mps": list(SPEED_CHOICES_MPS),
                    "yaw_max_rad_s": round(self.yaw_max(), 3),
                    "accel_mps2": self._cfg.accel,
                    "decel_mps2": self._cfg.decel,
                    "deadman_s": self._cfg.deadman_s,
                    "track_width_m": self._cfg.track_width_m,
                    "temp_warn_c": self._limits.temp_warn_c,
                    "temp_stop_c": self._limits.temp_stop_c,
                    "volt_stop_v": self._limits.volt_stop_v,
                    "stall_current_a": self._limits.stall_current_a,
                },
                "warnings": list(ds.get("warnings") or []) + [f"停車原因：{f}" for f in fault],
                "calibration": ds.get("calibration") or self.calibration.snapshot(),
                "duckd": {
                    "state": state,
                    "engaged": st.get("engaged"),
                    "parked": st.get("parked"),
                    "auto_engage": (st.get("auto_engage") or {}).get("state"),
                    "bus_lent": bool(st.get("bus_lent")),
                    "odometry": ds.get("odometry"),
                },
                "unverified": "經 duckd 操控（開車、轉到角度、頭頸、表情）只有單元測試與假 duckd（mock），還沒有在實機上跑過；"
                              "速度單位與方向 12-19 架空 T3 量過；舊的借匯流排開法 12-19 落地跑過（已拿掉）",
            }
