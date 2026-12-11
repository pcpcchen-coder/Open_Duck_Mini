"""拆腿版的履帶驅動後端：duckd 自己驅動 ID 40、41（STS3215 輪模式），安全判斷在鴨子本機。

設計（2026-12-11，A 線；寫給 J 線的 ADR-0026，也寫在 duckd/README.md「履帶驅動」）：

- **在 duckd 裡直接驅動，不走 ADR-0022 的匯流排交接。** 交接是為了上游走路程式（另一個行程、另一個 venv、
  自己開序列埠）。履帶只是 20 Hz 寫兩顆速度、讀回讀值，邏輯很小；放在 duckd 裡：
  頭在開車時照常能動、緊急停止只有一個入口、不用每次開車都先把頭放回正中再交出匯流排。
  匯流排仍然只有一個程式持有（duckd 的 HeadBody）；履帶透過 `HeadBody.drive_io()` 用同一個匯流排物件、同一把鎖。
- **重用 `robot/tracks` 的 duck_tracks（相依，不複製）**：`drive.DifferentialDrive`（差速、上限、加減速斜坡、
  指令期限）、`safety.SafetyMonitor`（溫度、電壓、狀態位元、堵轉電流、讀取失敗）、`odom.Odometry`、
  `wheel.Unwrapper`／`steps_to_reg`／`decode_position`。門檻和斜坡跟台架工具是同一份，台架修訂後這裡跟著變。
  只換掉匯流排那一層：台架工具用自己的 `sts.py` 開序列埠；這裡用 servo_console 的 FeetechBus（pypot），
  因為匯流排已經被 duckd 開著了。
- 速度指令：`vx`（m/s，往前正）、`yaw_rate`（rad/s，逆時針正）。**`vy` 不支援**（履帶不能側移），不是 0 就拒絕。
  每筆指令最多管 3 秒（`duration_s`，和 walk-cmd 一樣）；過期就照減速斜坡停下。
  `DifferentialDrive` 另外有 0.5 s 的期限：控制迴圈沒有更新指令就停。
- 停車：任何停止都照減速斜坡（預設 1.0 m/s²，J 線評估約 4 m/s² 會往前翻）降到 0，**不直接寫 0**；
  停穩之後關扭力（輪模式關扭力＝滑行）。緊急停止同樣走斜坡並鎖住；斜坡途中再一次緊急停止就直接關扭力。
  duckd 要放開匯流排（rest、借給控制台、停止服務）前，HeadBody 先寫速度 0、關扭力。
- 指令到期停下後扭力保持（速度 0），停著超過 10 s 沒有新指令就關扭力回到 off，要再 `start`。
- 開始前（`start`）：兩顆都要回應、都已經是輪模式（**不會自己改模式**，改模式用台架工具 `setup`）、
  電壓溫度正常；先寫速度 0 再開扭力，讀回確認。
- 讀值：每個控制週期讀位置、速度、電流（3 次同步讀取）；溫度、電壓、狀態位元、扭力每 0.5 s 讀一次
  （共用匯流排上頭部也在讀，不要每圈讀 9 個暫存器）。安全判斷用最新的一組。
- 里程：鏈輪轉了多少（打滑、跳齒不算）；轉角用左右差估計，**不準**（duckd 目前沒有 IMU 讀值，見下）。

還沒有、要先說清楚的：

- **沒有翻倒（傾角）保護**：BNO055 目前只有雙足的步態 host 在讀。拆腿版要接 IMU 到 duckd 才有。
- **控制端消失時輪子不會停**：STS3215 輪模式會一直照最後的速度轉；查 Feetech 公開資料沒有通訊逾時保護。
  Pi 斷電或當機但舵機電源還在（12-11 就發生過）時軟體完全救不到。Pi 5 V 供電問題解決前履帶不落地跑；
  要有能切舵機電源的實體開關。軟體緩解（systemd ExecStopPost／WatchdogSec、改用模式 3 步進短指令）
  的評估寫在 duckd/README.md「履帶驅動」，都還沒做。
- 給 Nous 的 `walk` 還是 unsupported：只有本機 `duckd-ctl drive-*` 能開車，台架驗證過再開放。
- 速度單位、方向位元、左右安裝正負號都沿用 duck_tracks 的假設，**沒有在實機核對**（台架 `calibrate` 核對）。
- pypot 的 `get_mode`／`get_present_position_raw`／`get_present_speed`／`set_goal_speed` 沒有在實機上跑過。

驗證層級：單元測試＋模擬匯流排（servo_console MockBus 的輪模式是 mock，不代表真實舵機）。
"""
from __future__ import annotations

import logging
import math
from typing import Callable

from ._paths import ensure_sibling_packages

ensure_sibling_packages()
from duck_tracks.drive import DifferentialDrive, DriveConfig  # noqa: E402
from duck_tracks.odom import Odometry  # noqa: E402
from duck_tracks.safety import Limits as SafetyLimits  # noqa: E402
from duck_tracks.safety import SafetyMonitor  # noqa: E402
from duck_tracks.wheel import MODE_WHEEL, Telemetry, Unwrapper, decode_position, steps_to_reg  # noqa: E402

log = logging.getLogger("duckd.tracks")

LEFT_ID, RIGHT_ID = 40, 41
DRIVE_IDS: frozenset[int] = frozenset({LEFT_ID, RIGHT_ID})
RATE_HZ = 20.0
SLOW_EVERY_S = 0.5
COMMAND_MAX_S = 3.0
#: 停著（速度 0、沒有指令）超過這麼久就關扭力回到 off，要再 drive-start（不讓扭力一直開著沒人管）
READY_IDLE_S = 10.0
#: servo_console/bus.py 的狀態文字 → 位元（SafetyMonitor 要原始位元）
STATUS_BIT_OF = {"電壓": 1, "角度感測器": 2, "溫度": 4, "電流": 8, "過載": 32}


class TrackDrive:
    """狀態：off（扭力關）→ start → ready（扭力開、接受指令）→ stop／緊急停止 → stopping（斜坡）→ off。
    安全條件觸發或寫入失敗：stopping 並鎖住，停穩後 off，`fault` 記原因；要再 start 才能開。"""

    def __init__(
        self,
        io: Callable[[], tuple | None],
        *,
        cfg: DriveConfig | None = None,
        safety: SafetyLimits | None = None,
        left_id: int = LEFT_ID,
        right_id: int = RIGHT_ID,
        rate_hz: float = RATE_HZ,
    ):
        self.io = io
        self.cfg = cfg or DriveConfig()
        self.safety_limits = safety or SafetyLimits()
        self.left_id, self.right_id = left_id, right_id
        self.ids = [left_id, right_id]
        self.period = 1.0 / rate_hz
        self.state = "off"
        self.fault: list[str] = []
        self.warnings: list[str] = []
        self.last: dict | None = None
        self.odom = Odometry(self.cfg)
        self._reset_session()

    def _reset_session(self) -> None:
        self.drive = DifferentialDrive(self.cfg)
        self.monitor = SafetyMonitor(self.safety_limits)
        self.unwrap = {i: Unwrapper() for i in self.ids}
        self._cmd: tuple[float, float, float] | None = None  # (vx, yaw, 到期時間)
        self._next = 0.0
        self._next_slow = 0.0
        self._slow: dict[int, dict] = {}
        self._estops = 0
        self._idle_since: float | None = None

    # ------------------------------------------------------------ 指令
    def start(self, now: float) -> dict:
        if self.state in ("ready", "stopping"):
            return {"ok": False, "error": f"履帶已經在 {self.state} 狀態"}
        got = self.io()
        if got is None:
            return {"ok": False, "error": "duckd 沒有接手匯流排（先 duckd-ctl engage），或沒有設定履帶驅動"}
        lock, bus = got
        try:
            with lock:
                found = bus.ping(self.ids)
                missing = [i for i in self.ids if i not in found]
                if missing:
                    return {"ok": False, "error": f"履帶驅動 ID {missing} 沒有回應"}
                modes = bus.read_mode(self.ids)
                wrong = [f"ID {i} 模式 {m}" for i, m in zip(self.ids, modes) if m != MODE_WHEEL]
                if wrong:
                    return {"ok": False, "error": f"不是輪模式（{'、'.join(wrong)}）；用台架工具 duck_tracks setup 改，duckd 不自己改"}
                st = bus.read_status(self.ids)
                low = [f"ID {i} {v:.1f} V" for i, v in zip(self.ids, st["voltage"]) if v < self.safety_limits.volt_stop_v]
                hot = [f"ID {i} {t} °C" for i, t in zip(self.ids, st["temperature"]) if t >= self.safety_limits.temp_stop_c]
                if low or hot:
                    return {"ok": False, "error": "電壓或溫度超出門檻：" + "、".join(low + hot)}
                bus.write_speeds({i: 0 for i in self.ids})
                bus.set_torque(self.ids, True)
                back = bus.read_status(self.ids)["torque"]
        except Exception as exc:  # noqa: BLE001
            self._torque_off("start 失敗")
            return {"ok": False, "error": f"開始失敗：{exc}"}
        if not all(back):
            self._torque_off("扭力讀回沒開")
            return {"ok": False, "error": f"開扭力後讀回 {dict(zip(self.ids, back))}，沒有全部打開"}
        self._reset_session()
        self.fault, self.warnings = [], []
        self.state = "ready"
        log.info("履帶開始：ID %s 輪模式、扭力開（讀回確認）", self.ids)
        return {"ok": True, "state": self.state}

    def command(self, vx: float, vy: float, yaw_rate: float, duration_s: float, now: float) -> dict:
        vals = (vx, vy, yaw_rate, duration_s)
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in vals):
            return {"ok": False, "reason": "invalid", "error": "vx、vy、yaw_rate、duration_s 要是數字"}
        if vy != 0:
            return {"ok": False, "reason": "unsupported", "error": "履帶不能側移：vy 不支援（只能 vx、yaw_rate）"}
        if not 0 < duration_s <= COMMAND_MAX_S:
            return {"ok": False, "reason": "invalid", "error": f"duration_s 要在 0～{COMMAND_MAX_S:g} 秒"}
        if self.state != "ready":
            return {"ok": False, "reason": "not_ready", "error": f"履帶是 {self.state}（先 drive-start）" +
                    (f"；停車原因：{'；'.join(self.fault)}" if self.fault else "")}
        self._cmd = (float(vx), float(yaw_rate), now + float(duration_s))
        self.drive.command(float(vx), float(yaw_rate), now)
        vl, vr, clamped, _ = self.drive.targets(now)
        return {"ok": True, "max_track_speed": round(self.cfg.max_track_speed, 3),
                "clamped": clamped, "target_tracks": [round(vl, 3), round(vr, 3)]}

    def stop(self, now: float, why: str = "stop") -> dict:
        """一般停止：照減速斜坡停下，停穩後關扭力。"""
        self._cmd = None
        if self.state == "ready":
            self.drive.stop()
            self.state = "stopping"
            self._stop_why = why
        return {"ok": True, "state": self.state}

    def estop(self, reason: str, now: float) -> None:
        """緊急停止：照減速斜坡停下並鎖住；斜坡途中再一次就直接關扭力（滑行）。"""
        self._cmd = None
        if self.state == "off":
            return
        self._estops += 1
        self.fault.append(f"緊急停止：{reason}")
        if self._estops >= 2:
            self._torque_off(f"第二次緊急停止：{reason}")
            return
        self.drive.estop(reason)
        self.state = "stopping"
        self._stop_why = f"estop: {reason}"

    def halt_now(self, why: str) -> None:
        """不能再寫匯流排之前（例如要放開匯流排）：速度 0、關扭力。"""
        self._cmd = None
        if self.state != "off":
            self._torque_off(why)

    # ------------------------------------------------------------ 每圈
    def step(self, now: float) -> None:
        if self.state == "off" or now < self._next:
            return
        self._next = now + self.period
        got = self.io()
        if got is None:  # 匯流排沒了（不該發生：HeadBody 放開前會關扭力）
            self.fault.append("匯流排不在 duckd 手上")
            self.state = "off"
            return
        lock, bus = got
        if self._cmd is not None and self.state == "ready":
            vx, yaw, until = self._cmd
            if now < until:
                self.drive.command(vx, yaw, now)
            else:
                self._cmd = None
                self.drive.stop()
        samples: dict[int, Telemetry | None] = {}
        fast = None
        try:
            with lock:
                fast = bus.read_drive_fast(self.ids)
                if now >= self._next_slow:
                    self._next_slow = now + SLOW_EVERY_S
                    st = bus.read_status(self.ids)
                    for k, sid in enumerate(self.ids):
                        self._slow[sid] = {key: st[key][k] for key in ("temperature", "voltage", "status", "torque", "load")}
        except Exception as exc:  # noqa: BLE001
            self.warnings = [f"讀取失敗：{exc}"]
        for k, sid in enumerate(self.ids):
            slow = self._slow.get(sid)
            if fast is None or slow is None:
                samples[sid] = None
                continue
            bits = sum(STATUS_BIT_OF.get(t, 0) for t in (slow["status"] or []))
            samples[sid] = Telemetry(sid=sid, position_raw=decode_position(int(fast["position_raw"][k])),
                                     speed_steps=float(fast["speed_steps"][k]), load_pct=float(slow["load"] or 0.0),
                                     voltage_v=float(slow["voltage"]), temp_c=int(slow["temperature"]), status=bits,
                                     moving=0, current_ma=float(fast["current_ma"][k]))
        verdict = self.monitor.check(samples, now)
        if fast is not None:
            self.warnings = verdict.warnings
        if verdict.stop and self.drive.estop_reason is None:
            self.fault.extend(r for r in verdict.reasons if r not in self.fault)
            self.drive.estop("；".join(verdict.reasons))
            self._cmd = None
            self.state = "stopping"
            self._stop_why = "safety"
            log.warning("履帶安全停車：%s", "；".join(verdict.reasons))
        out = self.drive.update(now)
        regs = {self.left_id: steps_to_reg(out.left_steps), self.right_id: steps_to_reg(out.right_steps)}
        try:
            with lock:
                bus.write_speeds(regs)
        except Exception as exc:  # noqa: BLE001 - 寫不進去：直接關扭力（滑行），寫明原因
            self.fault.append(f"寫速度失敗：{exc}")
            self._torque_off("寫速度失敗")
            return
        if fast is not None:
            d = {}
            for k, sid in enumerate(self.ids):
                u = self.unwrap[sid]
                u.update(decode_position(int(fast["position_raw"][k])))
                d[sid] = u.last_delta
            self.odom.update(d[self.left_id], d[self.right_id])
        self.last = {"t": round(now, 3), "cmd": [round(out.cmd_vx, 3), round(out.cmd_yaw, 3)],
                     "tracks_mps": [round(out.left_mps, 3), round(out.right_mps, 3)],
                     "steps": [round(out.left_steps), round(out.right_steps)], "clamped": out.clamped, "deadman": out.deadman}
        if self.state == "stopping" and out.stopped:
            self._torque_off(getattr(self, "_stop_why", "stop"))
        elif self.state == "ready":
            if out.stopped and self._cmd is None:
                self._idle_since = now if self._idle_since is None else self._idle_since
                if now - self._idle_since >= READY_IDLE_S:
                    self._torque_off(f"停著超過 {READY_IDLE_S:g} s 沒有指令")
            else:
                self._idle_since = None

    # ------------------------------------------------------------ 內部
    def _torque_off(self, why: str) -> None:
        got = self.io()
        self.state = "off"
        self._cmd = None
        if got is None:
            return
        lock, bus = got
        try:
            with lock:
                bus.write_speeds({i: 0 for i in self.ids})
                bus.set_torque(self.ids, False)
                back = bus.read_status(self.ids)["torque"]
            self.torque_off = {"why": why, "confirmed": not any(back), "error": "" if not any(back) else
                               f"讀回還有扭力：{dict(zip(self.ids, back))}，請直接關舵機電源"}
        except Exception as exc:  # noqa: BLE001
            self.torque_off = {"why": why, "confirmed": False, "error": f"關扭力失敗：{exc}，請直接關舵機電源"}
        log.info("履帶扭力關（%s）：%s", why, self.torque_off)

    def snapshot(self) -> dict:
        p = self.odom.pose
        return {
            "state": self.state,
            "ids": {"left": self.left_id, "right": self.right_id},
            "fault": list(self.fault),
            "warnings": list(self.warnings),
            "last": self.last,
            "torque_off": getattr(self, "torque_off", None),
            "odometry": {"x_m": round(p.x, 3), "y_m": round(p.y, 3), "theta_rad": round(p.theta, 3),
                         "distance_m": round(p.distance, 3), "left_m": round(self.odom.left_m, 3),
                         "right_m": round(self.odom.right_m, 3), "yaw_source": p.yaw_source, "yaw_reliable": p.yaw_reliable},
            "limits": {"ready_idle_s": READY_IDLE_S, "max_track_speed_mps": round(self.cfg.max_track_speed, 3), "accel_mps2": self.cfg.accel,
                       "decel_mps2": self.cfg.decel, "deadman_s": self.cfg.deadman_s, "command_max_s": COMMAND_MAX_S},
            "verification": "unit tests + mock bus only; units, directions and mounting signs not checked on hardware",
        }
