"""用說的短距離移動的 duckd 端（duck-link `move`，ADR-0034；協定見 protocol/README「用說的短距離移動與相對轉頭」）。

「往前 10 公分」「右轉 90 度」：Nous 送 `move {distance_m | turn_deg}`，duckd 自己開履帶，做完送 `walk_done`。

使用者 2026-12-24 的決定（整合線轉述）：前進最多 0.5 m、後退 0.2 m、原地轉 180°、慢速（2026-12-27 起直行速度可以在設定頁改，見 `SPEED_CAP_MPS`）；只在用鴨子喚醒詞開始的對話裡
接受；不複誦、受理後直接動；導航任務進行中拒絕；左右一律是鴨子自己的左右（`turn_deg` 正＝左＝逆時針）。

流程：
1. 立刻能判斷的先判斷：履帶有沒有、開關（設定 `features.voice_move`，預設開）、上限（**拒絕、不夾限**）、在場（和語音出發同一套）、身體（急停、跌倒、電壓、throttled）、
   導航任務（`busy_mission`）、控制台正在開（`controller_active`）。
2. 開始送任務心跳給 duck-voice，等它回「停止句在聽」。**沒在聽就不動**（`voice_not_listening`）。這段通常幾十毫秒，
   最多 `ARM_MAX_S`；ack 等這段結束才送，所以 accepted 就代表已經開始動。
3. 開履帶（來源是 `mission`：控制台搖桿一定蓋得過）。直行：陀螺儀把航向維持在出發時的方向，距離用鏈輪里程
   （打滑、跳齒量不到）。原地轉：`TrackDrive.turn`（BNO055 閉迴路）。
4. 到了、被停、或出錯：照減速斜坡停，停穩後送一次 `walk_done`，`actual` 是停穩後量到的。

**沒有防撞**：這裡不看前方鏡頭，前面有東西會撞上；後退本來就看不到。靠短距離、有人在場、停止句；速度設得越快，喊停後走得越遠。
行駛中的電壓由 `TrackDrive` 管：驅動舵機低電壓、Pi 欠壓都停車（`failed`、`low_voltage`，`data.cause` 分得出是哪一種）。
與 Nous 斷線時照走完（最多十幾秒，速度設到最慢時約 20 秒；停止句是鴨子本機的，不受影響），`walk_done` 重連後補送。

只對校正檔裡的兩顆驅動舵機下指令（經 `TrackDrive`）；鎖住的髖部舵機（10、11、20、21）不在這條路上。

驗證層級：單元測試（MockBus 履帶、假陀螺儀、假 duck-voice，都是 mock），沒上 Pi、沒有實機。
"""
from __future__ import annotations

import logging
import math

from .arbiter import Decision
from .voice_mission import LISTEN_MAX_AGE_S, ack_reason

log = logging.getLogger("duckd.voice_move")

#: 每次上限的預設值（使用者 2026-12-24）。2027-01-01 使用者要求可以自己設：設定頁的值經 `VoiceMoves.set_limits` 進來
FORWARD_MAX_M = 0.5
BACKWARD_MAX_M = 0.2
TURN_MAX_DEG = 180.0
#: 設定頁的 key → (最小, 最大, 預設)，整數公分或度。範圍是自訂的（ADR-0034 §8），都在協定的格式界限內（2 m、360°）。
#: 前進 180 公分：預設速度要走 30 秒，再久 Nous 會等不到結果。後退 100：看不到後面。轉向 360：協定的格式界限。
#: 下限是 Nous 沒聽到數字時用的量（10 公分、45 度）：再低，「往前一點」也會被拒絕
FORWARD_KEY, BACKWARD_KEY, TURN_KEY = "motion.voice_forward_limit_cm", "motion.voice_backward_limit_cm", "motion.voice_turn_limit_deg"
LIMIT_RANGES = {FORWARD_KEY: (10, 180, 50), BACKWARD_KEY: (10, 100, 20), TURN_KEY: (45, 360, 180)}
#: 直行速度的預設值（使用者 2026-12-24 選「慢速」，和導航第一階段相同）。2026-12-27 使用者要求可以自己設：
#: 設定頁的值經 `VoiceMoves.set_speed` 進來，讀不到設定就用這個。原地轉不受影響（`heading.TURN_MAX_RATE`）。
SPEED_MPS = 0.06
SPEED_MIN_MPS = 0.03  # 控制台 2026-12-19 實機走過 0.03；更慢沒試過
#: 寫死的硬上限：設定頁、Nous 給再大都夾到這裡。0.11 是使用者 2026-12-19 訂的最高速（ADR-0027 §2.6），
#: 低於履帶本機硬上限 0.1195 m/s，留一點給直行的航向修正。只有推算停得住，語音移動還沒有用這個速度實機跑過。
SPEED_CAP_MPS = 0.11
#: 設定頁的 key：整數公分／秒（除以 100 就是 m/s）。E 線與 A 線 2026-12-27 對齊
SPEED_KEY = "motion.voice_speed_cm_s"
#: 出發前的電壓（濾波後，頭出力中）至少要多少。使用者 2026-12-25：「把門檻降低到7.2V」（原本和導航同一個 7.8 V）。
#: 只用在這裡；導航與委託單是 voice_mission.START_MIN_V。2027-01-01 起都是預設值，設定頁可調（`volt_limits`）。
#: 行駛中 `TrackDrive` 的低電壓停車（預設 7.3 V）比它高，所以接近 7.2 V 時可能受理了、走沒幾步就停（`failed`、`low_voltage`）。
START_MIN_V = 7.2
#: 等「停止句在聽」與履帶可以開始，最多多久（Nous 的 ack 逾時是 1.5 s）
ARM_MAX_S = 1.0
#: 直行：航向誤差 → 車身轉速
HEADING_KP = 1.5
HEADING_MAX_RATE = 0.2
#: 直行提早多少開始停：煞車距離 v²/2a ＋ v × 這個延遲（讀位置、控制週期、舵機反應）。
#: 原本固定提前 3 mm，只適合 0.06 m/s。現在 0.06 約 5 mm、0.11 約 12 mm。0.05 s 是照模擬匯流排挑的（mock），
#: 實機的延遲可能更長：2026-12-25 實機 0.06 m/s 每次多走約 0.6 cm（鏈輪里程）。
STOP_LAG_S = 0.05
COMMAND_S = 0.3
TURN_HEARTBEAT_S = 0.5
#: 停車斜坡最多等多久才結算
SETTLE_MAX_S = 2.0

#: TurnSession 的結果 → (result, reason)
_TURN = {"reached": ("done", None), "preempted": ("stopped", "operator"), "low_voltage": ("failed", "low_voltage"),
         "imu_lost": ("failed", "imu_lost"), "timeout": ("failed", "timeout"), "heartbeat_lost": ("failed", "timeout"),
         "tilt": ("failed", "tilt"), "tilt_unknown": ("failed", "tilt_unknown"),
         "safety": ("failed", "hardware_fault"), "cancelled": ("stopped", "operator")}


class VoiceMoves:
    """一次最多一個 `move`。所有方法都在 core.lock 裡呼叫。"""

    def __init__(self, core):
        self.core = core
        self.m: dict | None = None  # state：arming → running → settling
        self.next: dict | None = None  # 新的 move 等舊的停穩
        self.last: dict | None = None
        self._n = 0
        self.speed_mps = SPEED_MPS  # 直行速度：預設值，也是 Nous 指定速度時的上限（設定頁）
        self.forward_m, self.backward_m, self.turn_deg = FORWARD_MAX_M, BACKWARD_MAX_M, TURN_MAX_DEG  # 每次上限（設定頁）
        self.stats = {"requested": 0, "accepted": 0, "rejected": 0, "done": 0, "stopped": 0, "failed": 0}

    def set_speed(self, mps) -> None:
        """設定頁的直行速度（m/s），夾在 SPEED_MIN_MPS～SPEED_CAP_MPS。下一次移動生效，正在走的不變。
        不是有限的數字就維持原本的值。"""
        if isinstance(mps, (int, float)) and not isinstance(mps, bool) and math.isfinite(mps):
            self.speed_mps = round(min(max(float(mps), SPEED_MIN_MPS), SPEED_CAP_MPS), 4)

    def set_speed_cm_s(self, value) -> None:
        """設定 `SPEED_KEY`。沒有這個 key（None）、型別不對、不是有限的數字：用預設的 6 公分／秒。"""
        ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        self.set_speed(round(value) / 100.0 if ok else SPEED_MPS)

    def set_limits(self, values: dict) -> None:
        """設定頁的每次上限，夾在 LIMIT_RANGES。沒有、型別不對、不是有限的數字：用預設。下一個請求生效，正在走的不變。"""
        got = []
        for key, (lo, hi, default) in LIMIT_RANGES.items():
            v = values.get(key)
            ok = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
            got.append(min(max(round(v), lo), hi) if ok else default)
        self.forward_m, self.backward_m, self.turn_deg = got[0] / 100.0, got[1] / 100.0, float(got[2])

    def limits_applied(self) -> dict:
        """實際在用的上限，單位同設定頁。"""
        return {FORWARD_KEY: round(self.forward_m * 100), BACKWARD_KEY: round(self.backward_m * 100), TURN_KEY: round(self.turn_deg)}

    def limits_view(self) -> dict:
        """`hello.move_limits`。受理檢查用的是同一份值。"""
        return {"forward_m": self.forward_m, "backward_m": self.backward_m, "turn_deg": self.turn_deg, "speed_mps": self.speed_mps}

    @property
    def speed_cm_s(self) -> int:
        return round(self.speed_mps * 100)

    @property
    def available(self) -> bool:
        """做得到：有履帶驅動，而且有和 duck-voice 的通道（停止句）。"""
        return self.core.tracks is not None and self.core.voice is not None

    @property
    def enabled(self) -> bool:
        """設定頁的 `features.voice_move`（預設開，使用者 2026-12-24 決定）。"""
        return self.core.features["voice_move"]

    @property
    def supported(self) -> bool:
        """做得到而且打開了，才在 hello 宣告 `move_limits`。"""
        return self.available and self.enabled

    def active(self) -> bool:
        return self.m is not None

    # ------------------------------------------------------------ 指令
    def request(self, params: dict, ttl_ms: int, rid: str, now: float) -> Decision | None:
        """None＝ack 之後送（恰好一個）。"""
        if any(x is not None and x["rid"] == rid for x in (self.m, self.next)):
            return None
        self.stats["requested"] += 1
        d = self._refuse(params, now)
        if d is not None:
            self.stats["rejected"] += 1
            log.info("move 拒絕：%s（%s）", d.reason, d.cause or "—")
            return d
        want = float(params.get("speed_mps", self.speed_mps))
        speed = min(max(want, SPEED_MIN_MPS), self.speed_mps)
        turn = "turn_deg" in params
        self._n += 1
        new = {"state": "arming", "rid": rid, "id": f"mv_{self._n:04d}_{int(now * 1000) % 1000000:06d}", "turn": turn,
               "target": float(params["turn_deg"] if turn else params["distance_m"]), "speed": speed,
               "clamped": not turn and abs(speed - want) > 1e-9, "t_request": now, "ttl_s": ttl_ms / 1000.0}
        if self.m is None:
            self._arm(new, now)
            return None
        # 最後指令優先：舊的停下、結算之後才開始新的
        if self.next is not None:
            self._reject(self.next, "cancelled")
        self.next = new
        self.stop(now, "superseded")
        return None

    def _refuse(self, params: dict, now: float) -> Decision | None:
        c = self.core
        if not self.available:
            return Decision(False, "unsupported", "move: track drive or duck-voice relay not enabled", cause="move_not_available")
        if not self.enabled:
            return Decision(False, "unsupported", "move: disabled in duck settings (features.voice_move)", cause="move_disabled")
        value = params.get("turn_deg", params.get("distance_m"))
        if value is None or not math.isfinite(float(value)) or not math.isfinite(float(params.get("speed_mps", self.speed_mps))):
            return Decision(False, "invalid", "non-finite value")
        for key, cap, name in (("distance_m", self.forward_m, "forward_m"), ("turn_deg", self.turn_deg, "turn_deg")):
            if key not in params:
                continue
            v = float(params[key])
            if key == "distance_m" and v < 0:
                cap, name = self.backward_m, "backward_m"
            if abs(v) > cap + 1e-9:
                return Decision(False, "out_of_range", f"{key} {v:g}: {name} limit is {cap:g}")
        gate = c.arbiter.check_motion(now)
        if gate is not None and gate.reason != "link_degraded":
            return gate
        code = c.missions._presence_code(now) or self._busy_code(now)
        if code is None and c._releasing_until is not None:
            code = "head_not_engaged"  # 頭正在放下：等一下履帶會被一起停掉
        code = code or c.missions._body_code(now, c.volts.voice_start_v)
        if code is not None:
            return Decision(False, ack_reason(code), code, cause=code)
        return None

    def ready_view(self, now: float) -> dict:
        """`state.move`：不看指令內容，現在能不能開始一次 move。**只給 Nous 說明原因**，受理與否一律由 `_refuse` 與
        `_arm_step` 判斷。順序和它們一樣，所以代碼和拒絕時一致。在場、忙碌、上限、停止句在不在聽要看當次指令，不放。"""
        code = self._blocked_code(now)
        return {"ready": True} if code is None else {"ready": False, "reason": code}

    def _blocked_code(self, now: float) -> str | None:
        c, a, t = self.core, self.core.arbiter, self.core.tracks
        if not self.available:
            return "move_not_available"
        if not self.enabled:
            return "move_disabled"
        if a.estop_reason:
            return "estop_latched"
        if a.fallen:
            return "fallen"
        if a.block:
            return a.block[0]
        if c._releasing_until is not None:
            return "head_not_engaged"
        code = c.missions._body_code(now, c.volts.voice_start_v)
        if code is not None:
            return code
        # 開履帶時才查的（`_arm_step`）：航向的 imu_* 會以 not_started 拒絕，detail 是這個代碼
        return t.start_blocked(now, "mission")

    def _busy_code(self, now: float) -> str | None:
        """導航任務（語音或控制台開的）→ busy；人正在用控制台開車 → operator_driving。自己正在跑的 move 不算。"""
        c, ms = self.core, self.core.missions
        mine = self.m["id"] if self.m is not None else None
        if ms.active() or (ms.hb is not None and ms.hb["id"] != mine) or c._nav_requested(now):
            return "busy"
        o = c.tracks.owner_view(now)
        if o is not None and o["source"] == "operator":
            return "operator_driving"
        if o is not None and mine is None:
            return "busy"
        return None

    def _arm(self, m: dict, now: float) -> None:
        m["t_arm"] = now
        self.m = m
        self.core.missions.hb = {"id": m["id"], "origin": "voice", "phase": "moving", "until": now + 1.0, "by": "move"}

    def _reject(self, m: dict, code: str, detail: str | None = None) -> None:
        self.stats["rejected"] += 1
        log.info("move %s 拒絕：%s", m["id"], code)
        self.core._voice_ack(m["rid"], False, code=code, detail=detail, cause=code)

    # ------------------------------------------------------------ 停
    def stop(self, now: float, cause: str) -> bool:
        """停掉進行中的 move。回傳車有沒有照這個停止去停（False＝沒有 move，或控制台正在開車）。"""
        if cause != "superseded" and self.next is not None:
            self._reject(self.next, "cancelled")
            self.next = None
        m = self.m
        if m is None:
            return False
        if m["state"] == "arming":
            self._reject(m, "cancelled")
            self._close(now)
            return True
        if m["state"] == "running":
            self._settle(m, now, "stopped", cause)
        return m.get("stop_ok", False)

    def _settle(self, m: dict, now: float, result: str, reason: str | None) -> None:
        """照減速斜坡停（來源 mission：控制台正在開時不會停到人的操作），停穩再結算。"""
        m.update(state="settling", result=result, reason=reason, t_settle=now)
        t = self.core.tracks
        if t.state != "ready":  # 已經在停或停好了（低電壓、急停、人按停止）：不蓋掉 last_stop 的原因
            m["stop_ok"] = True
            return
        m["stop_ok"] = bool(t.stop(now, f"move: {reason or result}", source="mission").get("ok"))

    # ------------------------------------------------------------ 每圈（在 tracks.step 之前）
    def step(self, now: float) -> None:
        m = self.m
        if m is None:
            return
        hb = self.core.missions.hb
        if hb is not None and hb["id"] == m["id"]:
            hb["until"] = now + 1.0
        if not self.enabled and m["state"] != "settling":  # 開關被關掉：還沒動就拒絕，在動就停
            if self.next is not None:
                self._reject(self.next, "move_disabled")
                self.next = None
            if m["state"] == "arming":
                return self._abort(m, now, "move_disabled")
            return self._settle(m, now, "stopped", "operator")
        if m["state"] == "arming":
            self._arm_step(m, now)
        elif m["state"] == "running":
            self._run_step(m, now)
        elif self.core.tracks.state == "off" or not m["stop_ok"] or now - m["t_settle"] > SETTLE_MAX_S:
            self._finish(m, now)

    def _listening(self, m: dict, now: float) -> bool:
        heard = self.core.missions.listen
        return heard is not None and heard["id"] == m["id"] and heard["listening"] is True and now - heard["t"] <= LISTEN_MAX_AGE_S

    def _arm_step(self, m: dict, now: float) -> None:
        c, t = self.core, self.core.tracks
        if now - m["t_request"] > m["ttl_s"]:
            return self._abort(m, now, "expired")
        waited = now - m["t_arm"] >= ARM_MAX_S
        if not self._listening(m, now):
            return self._abort(m, now, "voice_not_listening") if waited else None
        if t.state == "stopping" and not waited:
            return None  # 剛停完：等關扭力再開
        gate = c.arbiter.check_motion(now)
        if gate is not None and gate.reason != "link_degraded":
            return self._abort(m, now, gate.reason, gate.detail)
        code = c.missions._presence_code(now) or self._busy_code(now)
        if code is not None:
            return self._abort(m, now, code)
        res = t.start(now, source="mission")
        if res.get("ok"):
            m.update(yaw0=self._yaw(), dist0=self._dist(), t_start=now, pi_gap0=t.pi_unmonitored_s)
            res = (t.turn(m["target"], m["id"], TURN_HEARTBEAT_S, None, now, source="mission") if m["turn"]
                   else self._drive(m, now))
            if not res.get("ok"):
                t.stop(now, "move: not started", source="mission")
        if not res.get("ok"):
            log.warning("move：履帶開不起來：%s", res.get("error"))
            code = {"low_voltage": "low_voltage", "tilt": "tilt", "tilt_unknown": "tilt_unknown",
                    "preempted": "operator_driving"}.get(res.get("reason"), "not_started")
            return self._abort(m, now, code, res.get("reason") if code == "not_started" else None)
        m.update(state="running", stop0=t.last_stop,
                 deadline=None if m["turn"] else now + abs(m["target"]) / m["speed"] * 1.5 + 3.0)
        self.stats["accepted"] += 1
        applied = {"turn_deg": m["target"]} if m["turn"] else {"distance_m": m["target"], "speed_mps": round(m["speed"], 3)}
        c._voice_ack(m["rid"], True, applied=applied, clamped=m["clamped"])
        log.info("move %s：開始 %s", m["id"], applied)
        return None

    def _abort(self, m: dict, now: float, code: str, detail: str | None = None) -> None:
        self._reject(m, code, detail)
        self._close(now)

    def _yaw(self) -> float | None:
        h = self.core.tracks.core._h_last
        return None if h is None else h.yaw

    def _dist(self) -> float:
        o = self.core.tracks.odom
        return (o.left_m + o.right_m) / 2.0

    def _stop_lead(self) -> float:
        """照現在送出的速度（斜坡後，不是目標速度），從下停止到停穩大約還會走多遠。"""
        d = self.core.tracks.drive
        v = abs(d.left + d.right) / 2.0
        return v * v / (2.0 * d.cfg.decel) + v * STOP_LAG_S

    def _drive(self, m: dict, now: float) -> dict:
        yaw, y0 = self._yaw(), m["yaw0"]
        w = 0.0 if yaw is None or y0 is None else max(-HEADING_MAX_RATE, min(HEADING_MAX_RATE, HEADING_KP * (y0 - yaw)))
        return self.core.tracks.command(math.copysign(m["speed"], m["target"]), 0.0, w, COMMAND_S, now, source="mission")

    def _run_step(self, m: dict, now: float) -> None:
        c, t = self.core, self.core.tracks
        if c.arbiter.fallen:
            return self._settle(m, now, "failed", "fell")
        if t.state != "ready" or t.last_stop is not m["stop0"]:
            return self._settle(m, now, *self._why_stopped(m))
        hb = c.missions.hb
        if hb is None or hb["id"] != m["id"]:  # 別的任務接手了心跳（控制台點地圖，或用說的出發受理了）
            return self._settle(m, now, "stopped", "superseded" if hb is not None and hb["origin"] == "voice" else "operator")
        if not self._listening(m, now):
            c.missions.stats["voice_not_listening"] += 1
            log.warning("move %s：停止句沒在聽，停車", m["id"])
            return self._settle(m, now, "stopped", "voice_not_listening")
        if m["turn"]:
            res = t.turn(m["target"], m["id"], TURN_HEARTBEAT_S, None, now, source="mission")
            if res.get("ok") and not res["turn"]["active"]:
                return self._settle(m, now, *_TURN.get(res["turn"]["result"], ("failed", "hardware_fault")))
        else:
            if (self._dist() - m["dist0"]) * math.copysign(1.0, m["target"]) >= abs(m["target"]) - self._stop_lead():
                return self._settle(m, now, "done", None)
            if now >= m["deadline"]:
                return self._settle(m, now, "failed", "timeout")
            res = self._drive(m, now)
        if not res.get("ok"):
            preempted = res.get("reason") == "preempted"
            return self._settle(m, now, "stopped" if preempted else "failed", "operator" if preempted else "hardware_fault")
        return None

    def _why_stopped(self, m: dict) -> tuple[str, str]:
        """履帶不是我們停的：從 TrackDrive 的紀錄找原因。"""
        t = self.core.tracks
        if self.core.arbiter.estop_reason:
            return "failed", "estop"
        s = t.last_stop if t.last_stop is not m["stop0"] else None
        if s is not None:
            if s.get("cause") in ("low_voltage", "tilt", "tilt_unknown"):
                return "failed", s["cause"]
            why = str(s.get("why") or "")
            if why.startswith("estop"):
                return "failed", "estop"
            if why.startswith("release"):  # 頭要放下（低電壓、過熱、停止服務）：不是人停的
                return "failed", "hardware_fault"
            return "stopped", s["cause"] if s.get("cause") in ("local_voice", "voice_not_listening", "stop") else "operator"
        fault = t.core.heading_fault
        return "failed", "imu_lost" if fault is not None and fault[0] == "imu_lost" else "hardware_fault"

    # ------------------------------------------------------------ 結束
    def _finish(self, m: dict, now: float) -> None:
        yaw = self._yaw()
        actual = {"distance_m": round(self._dist() - m["dist0"], 3),
                  "turn_deg": None if yaw is None or m["yaw0"] is None else round(math.degrees(yaw - m["yaw0"]), 1)}
        key = "turn_deg" if m["turn"] else "distance_m"
        data = {"kind": "move", "result": m["result"], "requested": {key: m["target"]}, "actual": actual,
                "duration_s": round(now - m["t_start"], 2)}
        if m["reason"] == "low_voltage" and self.core.tracks.low_v_trip is not None:
            data["cause"] = self.core.tracks.low_v_trip["kind"]
        gap = self.core.tracks.pi_unmonitored_s - m["pi_gap0"]
        if gap > 0:  # 這一趟有一段時間讀不到 Pi 供電：沒停不代表沒欠壓
            data["pi_unmonitored_s"] = round(gap, 1)
        if self.core.body.mock:
            data["mock"] = True
        self.core._event("walk_done", request_id=m["rid"], data=data, **({"reason": m["reason"]} if m["reason"] else {}))
        self.stats[m["result"]] += 1
        self.last = {"id": m["id"], "at": round(now, 2), "reason": m["reason"], **data}
        log.info("move %s：%s（%s），實際 %s", m["id"], m["result"], m["reason"] or "—", actual)
        self._close(now)

    def _close(self, now: float) -> None:
        ms = self.core.missions
        if self.m is not None and ms.hb is not None and ms.hb["id"] == self.m["id"]:
            ms._end_hb(now)
        self.m = None
        self.core._state_dirty = True
        nxt, self.next = self.next, None
        if nxt is not None:
            self._arm(nxt, now)

    def view(self, now: float) -> dict:
        m = self.m
        return {"supported": self.supported, "available": self.available, "enabled": self.enabled, "limits": self.limits_view(), "stats": dict(self.stats), "last": self.last,
                "active": None if m is None else {"id": m["id"], "state": m["state"],
                                                  "turn_deg" if m["turn"] else "distance_m": m["target"]}}
