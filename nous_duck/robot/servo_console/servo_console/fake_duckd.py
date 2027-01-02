"""**假的 duckd（mock）**：給控制台「操控」頁在電腦上預覽、測試用（`python -m servo_console --mock --fake-duckd`）。

**不是 duckd，不代表真的鴨子。** 它照 A 線、J 線 2026-12-19 對齊的本機指令（共用筆記 j-heading-console-plan 第 5、9～16 節，
A 線提案第 1、8 節）回覆，讓頁面不用真的鴨子就能開發與驗收畫面。回覆欄位對齊實際的 duckd（A2a #245、A2b #248，2026-12-19 合併）：

- 履帶：`drive-start`／`drive-cmd`／`drive-turn`／`drive-stop`／`drive-status`。裡面跑真的 `track_core.TrackCore`
  （同一份航向回饋、內迴路、轉到角度、零偏、看門狗），匯流排是 `MockBus` 的假輪模式，航向來源是 `SimGyro`：
  照輪子速度算運動學轉速 × 有效比例 0.61（模擬原地轉打滑，12-19 木地板量的數字）＋固定零偏。常數，不是地面模型。
- 頭頸：`look {targets_deg, hold_s}`（回 `auto_engaged`：頭本來沒出力或停放時自動接手）；頭照限速（30°/s）走到目標；
  `status.head` 回 actual_deg、goal_deg（頭沒出力時 null）、owner、hold_until_s、bounds_deg、max_speed_deg_s、auto_engage。範圍用 duckd 預設的頭部範圍（2026-12-19 的數字，抄過來，mock）。
  停留到期交還「對話」。沒有真的對話：presence 一直是 idle，除非測試用 `fake-presence` 改。
- 表情：`expressions`（從 `duck_eyes.EXPRESSIONS`／`NOUS_ALLOWED` 產生；匯入不了就照實回錯誤）、
  `express {name, duration_s, sound}`。**沒有眼睛、沒有聲音**：有音效的表情 `sound.played` 一律 null、reason 是 `mock`；
  沒有音效的回 `no_sound`（和 duckd 一樣）。
- `drive-status` 的欄位和 duckd/tracks.py 的 `TrackDrive.snapshot` 一樣（ADR-0028 §5 第 6 項，2026-12-19）：
  `odometry`（鏈輪位置展開取增量，轉角用模擬陀螺儀）、`last`（這一圈 track_core 的輸出：斜坡、內迴路之後給運動學的 vx、yaw，
  **不是客戶端送的值**）、`limits`、`ids`、`torque_off`、`verification`，另外標 `mock: true`。
- 開車擁有權（ADR-0028 §2.3 第 3 點，duckd #258）：drive-* 帶 `source`（operator＞mission，沒帶＝operator），
  仲裁用 `drive_owner.DriveOwnership`，規則和 duckd 的 TrackDrive 一樣（含 #263 人停車後的保留期）；`drive-status` 回
  `owner`（多 `hold`）、`preempted_count`、`last_preempted`、`last_stop`。`tests/test_fake_duckd_matches_duckd.py` 用同一串指令餵兩邊比對回覆。
- **模擬導航任務（mock）**：`fake-mission {action: start|stop, vx, yaw, seconds}`，或控制台加 `--fake-mission`。
  假 duckd 自己用 `source: "mission"` 每 0.2 s 送 drive-cmd（任務開始先送 drive-start）；收到 `preempted`
  就結束任務（照 ADR-0028 §2.3：導航被人接手就結束，不搶回來）。**沒有地圖、沒有路徑規劃，不是 duck-nav**，只是讓
  預覽頁看得到「導航在開車」與搶車的效果。
  `tests/test_fake_duckd_matches_duckd.py` 直接 import 真的 duckd 程式比對欄位名稱。
- `imu-status`：欄位和 duckd/imu.py 一樣放在最上層；模擬讀值（euler 的 yaw 跟著模擬航向）。`gyro.dead` 之後超過 1 s
  才 `ok:false`＋「讀值過期」，其他欄位留最後一次的值（和 duckd 一樣）。標 `mock: true`。
- `status`、`engage`、`release`、`estop`、`clear-estop`、`lend_bus`、`reclaim_bus`（調校模式交接）。
- 抬頭 `rise {auto, hold_s}`（A 線 #282、#289 的格式；ADR-0030 §7「頭」）：頭照 15°/s 抬到「對話姿勢」（**姿勢角度是 mock**），
  等抬好才回（最多 12 s）；回覆 `{ok, reached, reason, rising, already, hold_until_s, goal_deg, actual_deg, filtered_v,
  filtered_v_age_s, throttled}`。再送一次＝續約（`renewed`）；別人在控制頭回 `superseded`；對話中回 `conversation`；
  「對話時讓頭出力」關著回 `auto_engage_off`。**假 duckd 預設這個開關是開的**（真的 duckd 預設關），`fake-head` 可以改。
- 醒著時段（A 線 #301，ADR-0031；mock）：status 有 `awake {enabled, period, reason, clock_synced, window, idle_pose, glance,
  docked_charging, all_day, rest_guard}`（`rest_guard` 是休息時段的本機強制，假 duckd 只給形狀、不擋指令；`all_day` 原名 `dock_all_day`，A 線醒著時段整天抬頭 PR 改名：不論在不在充電座）。醒著、閒置（presence idle）、頭出力而且沒有停留時，頭走到對話姿勢並東張西望
  （**簡化**：每 30 s 換一個固定的方向，真的 duckd 是 20～40 s 隨機、平滑）。`docked_charging` 和真的 duckd 一樣是 null（沒有充電量測）。
  `fake-awake {present, enabled, period: awake|rest, reason: schedule|clock_unsynced}` 改；`present: false` 拿掉這個欄位，
  模擬 #301 之前的 duckd。**時段不看時鐘**，預設「醒著」。
- 整天抬頭被擋（A 線 #313，ADR-0031 第二版 §2.5；mock）：`fake-awake {veto: battery_warn|battery_critical|temperature|
  head_block:<原因>|null}` 設 `awake.all_day.veto`。醒著閒置、頭出力時設了 veto，頭照 duckd 放到
  休息姿勢並放鬆（`last_rest` 記原因），之後不再東張西望。`break_remaining_s` 一律 null（duckd 2026-12-27 起沒有定時休息）。**不量電壓、溫度**，只為了在
  預覽示範頁面怎麼寫原因。
- 休息時段擋 Nous 的頭部指令（A 線 #315，ADR-0031 §2.7；mock）：`awake.rest_guard` 的 `active` 是「休息時段而且不在本機喚醒的
  對話裡」。假 duckd 沒有喚醒詞、也不真的擋指令：`fake-awake {local_conversation: true|false}` 模擬本機喚醒的對話，
  `fake-awake {block: auto_engage|look|gesture|track|presence_motion}` 模擬一個被擋的指令（只計數、記 `last`）。
- 電池預警門檻（mock）：`battery_alert` 有 `level`、`warn_v`（預設 7.2 V，`fake-power {warn_v}` 改，像設定頁的
  `eyes.low_battery_warn_v`）、`refuse_v`、`alerts`；`level` 只跟著 `fake-awake` 的電池 veto 變。
- 看路請求 `head-look {source: "mission", ttl_s ≤ 1, release, rise}`（A 線 #295；ADR-0029 §2.1）：請求有效時頭低到看路姿勢
  （head_pitch −38°，**角度照 duckd 預設，mock**），`rise` 回 `superseded`（`owner: "nav_look"`），status `head.owner` 是
  `nav_look`、`head.look` 有 `requested／active／blocked／at_pose／last`。請求結束（`release` 或過期）就抬回對話姿勢並停 60 s；
  行駛低電壓停車保持期、履帶停車（fault）時不抬，原因寫在 `look.last.rise_veto`。**簡化**：沒有接手視窗、頭部保護、電池等級。
- 模擬導航程式送看路請求（mock）：`fake-head {sim_nav_look: true}`，或控制台加 `--fake-nav-look`。開著時，只要開車的是導航
  （`source: "mission"`），假 duckd 自己每個週期續送看路請求，模擬 C 線之後的導航程式。關著（預設）就是導航程式還沒送看路
  請求時的行為（頭整趟停在對話姿勢）。
- 電壓與降頻（mock）：`filtered_v`、`throttled` 是固定的模擬值，用 `fake-power {pack_v, throttled, drive_v, charging, plug_w}` 改。
- 行駛中低電壓停車（A 線 #288 的規則與欄位）：`fake-power {drive_v}` 調低之後，扭力開著時每 0.25 s 讀一次，
  連續兩筆 < 7.3 V 就停車；`drive-status.last_stop.cause` 是 `low_voltage`，10 s 內 drive-start／drive-cmd／新的 drive-turn
  回 `{ok:false, reason:"low_voltage", retry_after_s}`。**電壓是假的**，只為了在預覽示範頁面怎麼顯示。
- 鴨子燈 `light {on?}`（duckd/light.py、localctl.light_command，2026-12-27）：和真的 duckd 一樣**預設沒有啟用**
  （`status.light` 是 null、指令回 `light_disabled`）。`fake-light {enabled: true}` 或控制台加 `--fake-light` 打開；
  **沒有燈，也沒有 GPIO**，狀態標 `mock: true`。`fake-light {fault: open|write|mismatch|null}` 模擬腳位打不開、寫不進去、回讀不同。

`flags` 可以關掉某些指令，模擬「舊版 duckd」（回 `unknown cmd`），測頁面怎麼顯示不能用的原因。
"""
from __future__ import annotations

import math
import os
import socketserver
import sys
import threading
import time
from pathlib import Path

from .bus import MockBus
from .drive_owner import DEFAULT_SOURCE, LEASE_GRACE_S, DriveOwnership
from .track_core import DEG, FAST_EVERY_S, W, CalibrationStatus, TrackCore, TrackCoreError

from duck_tracks.calibration import TrackCalibration, calibrated  # noqa: E402
from duck_tracks.heading import HeadingReading  # noqa: E402
from duck_tracks.imu_calibration import ImuCalibration, ImuCalibrationStatus  # noqa: E402
from duck_tracks.odom import Odometry  # noqa: E402

HEAD_JOINTS = ("neck_pitch", "head_pitch", "head_yaw", "head_roll")
#: duckd 預設頭部範圍（duckd/limits.default_head_range，2026-12-19 算出來的度數）；這裡是抄的（mock）
HEAD_BOUNDS_DEG = {"neck_pitch": (-18.0, 63.0), "head_pitch": (-43.0, 17.2), "head_yaw": (-45.0, 45.0), "head_roll": (-28.0, 28.0)}
HEAD_SPEED_DEG_S = 30.0
#: rise（duckd #282、#289）：抬頭速度與「對話姿勢」。姿勢角度是 mock（真的看 duckd 的 _talk_pose）
RISE_SPEED_DEG_S = 15.0
TALK_POSE_DEG = {"neck_pitch": 0.0, "head_pitch": 0.0}
RISE_MIN_DEG = 3.0
RISE_EXTRA_S = 2.0
RISE_HOLD_MAX_S = 60.0
RISE_WAIT_S = 12.0
#: 醒著時段（duckd/awake.py，A 線 #301）：預設時段、東張西望的幅度（duckd 預設值，mock）與假 duckd 的固定方向序列
AWAKE_WINDOW = ["06:00", "23:00"]
GLANCE_PITCH_MAX_DEG, GLANCE_YAW_MAX_DEG = 5.0, 10.0
GLANCE_EVERY_S = 30.0
AWAKE_VETOES = frozenset({"battery_warn", "battery_critical", "temperature"})  # 再加 head_block:<原因>（ADR-0031 §2.5）
BATTERY_WARN_DEFAULT_V = 7.2  # duckd battery_watch.WARN_DEFAULT_V（設定頁 eyes.low_battery_warn_v 可改）
BATTERY_REFUSE_V = 6.6  # duckd limits.VOLT_REFUSE_V
REST_GUARD_WHATS = ("auto_engage", "look", "gesture", "track", "presence_motion")
GLANCE_SEQ_DEG = ((0.0, 0.0), (3.0, -8.0), (-2.0, 6.0), (4.0, 9.0), (-4.0, -5.0))  # (head_pitch, head_yaw) 偏移
#: 看路請求（duckd/core.py，A 線 #295）：姿勢、請求有效秒數上限、到位容差。角度是 duckd 預設（mock）
NAV_LOOK_POSE_DEG = {"neck_pitch": 0.0, "head_pitch": -38.0, "head_yaw": 0.0, "head_roll": 0.0}  # duckd 的 nav_look_pose 四軸都有
NAV_LOOK_TTL_MAX_S = 1.0
NAV_LOOK_TOL_DEG = 5.0
CONVERSATION_STATES = frozenset({"conversation", "listening", "thinking", "speaking"})
#: 行駛中低電壓停車（duckd/tracks.py，A 線 #288）：門檻、連續幾筆、停車後擋多久、多久讀一次
LOW_V_STOP_V, LOW_V_CONFIRM, LOW_V_HOLD_S, LOW_V_EVERY_S = 7.3, 2, 10.0, 0.25
MOCK_CAL = calibrated(TrackCalibration(40, 41, -1, 1, "mock（假 duckd；數值同 2026-12-19 實機 T3）"))
COMMAND_MAX_S = 3.0
READY_IDLE_S = 10.0
IMU_STALE_S = 1.0  # duckd/imu.py 的 STALE_S
LOOP_S = 0.05
ALL_CMDS = frozenset({"status", "engage", "release", "rest", "estop", "clear-estop", "lend_bus", "reclaim_bus",
                      "drive-start", "drive-cmd", "drive-stop", "drive-status", "drive-turn", "imu-status",
                      "look", "express", "expressions", "rise", "fake-presence", "fake-imu", "fake-mission",
                      "fake-power", "fake-head", "head-look", "fake-awake", "light", "fake-light"})
#: A2a 之前的 duckd（#241 合併後、A2a 部署到 Pi 之前的版本）有的指令
PRE_A2_CMDS = frozenset({"status", "engage", "release", "rest", "estop", "clear-estop", "lend_bus", "reclaim_bus",
                         "drive-start", "drive-cmd", "drive-stop", "drive-status", "look", "express"})


class SimGyro:
    """mock 航向來源：輪子速度暫存器 → 運動學轉速 × 有效比例＋零偏。`dead=True` 讀不到。"""

    def __init__(self, core: TrackCore, bus: MockBus, eff: float = 0.61, true_bias: float = 0.003):
        self.core, self.bus, self.eff, self.true_bias = core, bus, eff, true_bias
        self.bias, self.scale, self.sign = 0.0, 1.0, 1
        self.dead = False
        self.yaw = 0.0
        self.true_yaw = 0.0
        self._t: float | None = None
        self.errors = 0
        self.samples = 0
        self.last_ok_t: float | None = None  # 最後一次讀到的時間（imu-status 的 age_s）

    def describe(self) -> str:
        return "模擬陀螺儀（mock：輪速 × 0.61＋固定零偏）"

    def set_bias(self, b: float) -> None:
        self.bias = float(b)

    def body_rate(self) -> float:
        cfg = self.core.drive.cfg
        if not all(self.bus.torque.get(i) for i in self.core.ids):
            return 0.0

        def steps(i):
            raw = self.bus.speed_reg[i]
            return -(raw & 0x7FFF) if raw & 0x8000 else raw
        spm = cfg.steps_per_meter
        vl = steps(self.core.left_id) * cfg.left_sign / spm
        vr = steps(self.core.right_id) * cfg.right_sign / spm
        return self.eff * (vr - vl) / cfg.track_width_m

    def raw_rate(self):
        return None if self.dead else self.true_bias + self.body_rate()

    def read(self, now):
        true = self.body_rate()
        if self._t is not None and now > self._t:
            self.true_yaw += true * (now - self._t)
        raw = self.raw_rate()
        if raw is None:
            self.errors += 1
            self._t = now
            return None
        self.samples += 1
        self.last_ok_t = now
        rate = self.scale * (raw - self.bias)
        if self._t is not None and now > self._t:
            self.yaw += rate * (now - self._t)
        self._t = now
        return HeadingReading(now, self.yaw, rate)


def load_expressions() -> tuple[list[dict] | None, str | None]:
    """從 duck_eyes 產生表情清單（不手寫）。匯入不了（沒有 numpy、找不到 robot/eyes）就回原因。"""
    here = Path(__file__).resolve()
    for cand in (here.parents[2] / "eyes", here.parents[1]):
        if (cand / "duck_eyes").is_dir() and str(cand) not in sys.path:
            sys.path.append(str(cand))
    try:
        from duck_eyes import EXPRESSIONS, NOUS_ALLOWED  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        return None, f"假 duckd 讀不到 duck_eyes 的表情清單：{type(exc).__name__}: {exc}"
    return [{"id": k, "name_zh": e.name_zh, "sound": e.sound, "nous_allowed": k in NOUS_ALLOWED}
            for k, e in EXPRESSIONS.items()], None


class FakeDuckd:
    def __init__(self, *, calibration: CalibrationStatus = MOCK_CAL, cmds: frozenset[str] = ALL_CMDS,
                 expressions: list[dict] | None = None, clock=time.monotonic):
        self.cmds = cmds
        self.clock = clock
        self.lock = threading.RLock()
        self.bus = MockBus([calibration.left_id, calibration.right_id])
        self.bus.open()
        self.bus._wheel_init()
        self.bus.mode.update({calibration.left_id: 1, calibration.right_id: 1})
        self.bus.drive_dt = LOOP_S
        self.calibration = calibration
        self.core = TrackCore(calibration, removed_ids=())
        self.gyro = SimGyro(self.core, self.bus)
        self.heading_on = "drive-turn" in cmds  # A2a 之後才有航向回饋
        if self.heading_on:
            self.core.set_heading(self.gyro, calibration=ImuCalibrationStatus(
                "mock", ImuCalibration(1.0, "mock（假 duckd）")), required=True)
        self.state = "off"
        self.fault: list[str] = []
        self._cmd_until: float | None = None
        self._idle_since: float | None = None
        self.estop_reason: str | None = None
        self.engaged = False
        self.parked = True
        self.bus_lent: dict | None = None
        self.dock_power: dict | None = None  # drive-status.dock_power 的內容（mock，測試直接設）；None＝沒收過報告
        self.presence = "idle"
        self.head_actual = {"neck_pitch": 20.0, "head_pitch": -30.0, "head_yaw": 0.0, "head_roll": 0.0}  # 休息姿勢附近（mock）
        self.head_goal = dict(self.head_actual)
        self.hold_until: float | None = None
        self.hold_kind: str | None = None  # 停留是誰的："look"／"rise"
        self.head_speed = HEAD_SPEED_DEG_S
        self._rise: dict | None = None  # 正在抬：{until}
        self.rise_last: dict | None = None
        self.head_auto_engage = True  # mock：真的 duckd 預設關（設定頁「對話時讓頭出力」）；fake-head 改
        self.rise_stuck = False  # fake-head：抬不到（mock）
        self.rest_guard = {"local_conversation": False, "started_at": None,  # 休息時段擋 Nous 的頭（mock，fake-awake 改）
                           "blocked": dict.fromkeys(REST_GUARD_WHATS, 0), "last": None}
        self.warn_v = BATTERY_WARN_DEFAULT_V  # 電池預警門檻（mock，fake-power 改）
        # 醒著時段（mock，fake-awake 改）：present=False 模擬沒有 awake 欄位的舊版 duckd
        self.awake = {"present": True, "enabled": True, "period": "awake", "reason": "schedule", "clock_synced": True}
        self._nav_look: dict | None = None  # 看路請求：{until, since, source}（A 線 #295）
        self._nav_pose_held = False  # 頭往看路姿勢走過了（結束時才抬回對話姿勢）
        self.nav_look_last: dict | None = None
        self.sim_nav_look = False  # fake-head：模擬導航程式送看路請求（mock）
        # 電壓與降頻（mock，fake-power 改）
        self.pack_v = 8.1
        self.start_min_v = 7.8  # mock：真的 duckd 是設定 power.nav_start_volt
        self.charging: bool | None = None  # mock：True／False／None（不知道），`fake-power {charging}` 改
        self.throttled: int | None = 0
        self.drive_v = 8.0
        self.light = {"enabled": False, "on": False, "fault": None, "problem": None}  # 鴨子燈（mock，fake-light 改）
        self.lowv = {"consecutive": 0, "hold_until": None, "last_trip": None, "next_read": 0.0}
        if expressions is None:
            expressions, self.expr_error = load_expressions()
        else:
            self.expr_error = None
        self.expressions = expressions
        self.expression = "idle"
        self.expr_source = "presence"
        self.expr_until: float | None = None
        self.calls: list[dict] = []
        # drive-status 的 odometry／last／torque_off（照 duckd/tracks.py 的 TrackDrive；ADR-0028 §5 第 6 項）
        self.odom = Odometry(self.core.drive.cfg)
        self.unwrap = {i: W.Unwrapper() for i in self.core.ids}
        self._odom_t: float | None = None
        self.last: dict | None = None
        self.torque_off_info: dict | None = None
        self._imu_dead_since: float | None = None
        self.own = DriveOwnership(self.core)  # 開車擁有權（和 duckd 的 TrackDrive 同規則）
        self.mission: dict | None = None  # 模擬導航任務（mock；fake-mission）
        self.mission_last: dict | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._server = None

    # ------------------------------------------------------------ 迴圈
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="fake-duckd", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()

    def _run(self) -> None:
        while not self._stop.is_set():
            self.step(self.clock())
            self._stop.wait(LOOP_S)

    def step(self, now: float) -> None:
        with self.lock:
            self._step_mission(now)
            self._step_nav_look(now)
            self._step_head(now)
            self._step_low_voltage(now)
            if self.expr_until is not None and now >= self.expr_until:
                self.expression, self.expr_source, self.expr_until = "idle", "presence", None
            if self.state == "off":
                self.core.idle(now)
                return
            if self._cmd_until is not None and now >= self._cmd_until:
                self._cmd_until = None
                self.core.stop_command(now)
            res = self.core.cycle(self.bus, now)
            if res.tripped:
                self.fault.extend(r for r in res.tripped if r not in self.fault)
                self.state = "stopping"
            self._update_odometry(now)
            out = res.out
            self.last = {"t": round(now, 3), "cmd": [round(out.cmd_vx, 3), round(out.cmd_yaw, 3)],
                         "tracks_mps": [round(out.left_mps, 3), round(out.right_mps, 3)],
                         "steps": [round(out.left_steps), round(out.right_steps)], "clamped": out.clamped,
                         "deadman": out.deadman}
            if self.state == "stopping" and out.stopped:
                self._torque_off("safety" if self.fault else "stop", now)  # 人停車的保留期從這一刻重算
            elif self.state == "ready":
                busy = self._cmd_until is not None or (self.core.turn is not None and self.core.turn.active)
                if out.stopped and not busy:
                    self._idle_since = now if self._idle_since is None else self._idle_since
                    if now - self._idle_since >= READY_IDLE_S:
                        self._torque_off(f"停著超過 {READY_IDLE_S:g} s 沒有指令")
                else:
                    self._idle_since = None

    def _step_head(self, now: float) -> None:
        step = self.head_speed * LOOP_S
        for n in HEAD_JOINTS:
            d = self.head_goal[n] - self.head_actual[n]
            self.head_actual[n] += max(-step, min(step, d))
        r = self._rise
        if r is not None:
            if all(abs(self.head_actual[n] - v) < 0.5 for n, v in TALK_POSE_DEG.items()):
                self._end_rise(now, True)
            elif now >= r["until"]:
                self._end_rise(now, False)
        if self.hold_until is not None and now >= self.hold_until:
            self.hold_until = self.hold_kind = None
        if (self._awake_idle() and self.engaged and not self.parked and not self.estop_reason and not self.bus_lent
                and self.hold_until is None and self._rise is None and not self._nav_requested(now)):
            p, y = self._glance(now)  # 醒著閒置：對話姿勢＋東張西望（ADR-0031）
            self.head_goal.update(neck_pitch=TALK_POSE_DEG["neck_pitch"], head_pitch=TALK_POSE_DEG["head_pitch"] + p, head_yaw=y)

    def _awake_idle(self) -> bool:
        a = self.awake
        return ("fake-awake" in self.cmds and a["present"] and a["enabled"] and a["period"] == "awake"
                and self.presence == "idle" and self.awake.get("veto") is None)

    @staticmethod
    def _glance(now: float) -> tuple[float, float]:
        return GLANCE_SEQ_DEG[int(now // GLANCE_EVERY_S) % len(GLANCE_SEQ_DEG)]

    def _awake_view(self, now: float) -> dict | None:
        a = self.awake
        if not a["present"]:
            return None
        idle = self._awake_idle()
        p, y = self._glance(now) if idle else (0.0, 0.0)
        g = self.rest_guard  # mock：假 duckd 沒有喚醒詞；fake-awake 的 local_conversation／block 模擬
        return {"rest_guard": {"active": a["period"] == "rest" and not g["local_conversation"],
                               "local_conversation": g["local_conversation"],
                               "local_conversation_started_at": g["started_at"] if g["local_conversation"] else None,
                               "tail_s": 30.0, "blocked": dict(g["blocked"]), "last": g["last"]},
                "enabled": a["enabled"], "period": a["period"], "reason": a["reason"], "clock_synced": a["clock_synced"],
                "window": list(AWAKE_WINDOW), "idle_pose": "talk" if idle else "level",
                # state 簡化：真的 duckd 會分出更多沒在動的原因（core._idle_off）
                "glance": {"state": "not_engaged" if not self.engaged else "on" if idle else "rest_period",
                           "next_in_s": None, "reach_deg": [-GLANCE_YAW_MAX_DEG, GLANCE_YAW_MAX_DEG],
                           "yaw_max_deg": GLANCE_YAW_MAX_DEG, "pitch_max_deg": GLANCE_PITCH_MAX_DEG,
                           "now_deg": {"head_pitch": p, "head_yaw": y}},
                "docked_charging": None,  # 和真的 duckd 一樣：沒有充電量測
                "all_day": {"wants": a["enabled"] and a["period"] == "awake", "veto": None, "engaged_s": None, "break_remaining_s": None, "last_rest": None},
                "mock": True}

    def _c_fake_awake(self, req, now):
        """mock：醒著時段的狀態（不看時鐘）。"""
        a = self.awake
        for k in ("present", "enabled", "clock_synced"):
            if k in req:
                a[k] = bool(req[k])
        if "period" in req:
            if req["period"] not in ("awake", "rest"):
                return {"ok": False, "reason": "invalid", "error": "period 要是 awake／rest"}
            a["period"] = req["period"]
        if "reason" in req:
            if req["reason"] not in ("schedule", "clock_unsynced"):
                return {"ok": False, "reason": "invalid", "error": "reason 要是 schedule／clock_unsynced"}
            a["reason"] = req["reason"]
            a["clock_synced"] = req["reason"] != "clock_unsynced"
            if not a["clock_synced"]:
                a["period"] = "rest"  # 和 duckd 一樣：不知道幾點就當成休息
        g = self.rest_guard
        if "local_conversation" in req:
            g["local_conversation"] = bool(req["local_conversation"])
            g["started_at"] = round(now, 2) if g["local_conversation"] else None
        if "block" in req:  # 模擬 Nous 的一個頭部指令在休息時段被擋（只計數，不真的擋）
            if req["block"] not in REST_GUARD_WHATS:
                return {"ok": False, "reason": "invalid", "error": f"block 要是 {'／'.join(REST_GUARD_WHATS)}"}
            g["blocked"][req["block"]] += 1
            g["last"] = {"at": round(now, 2), "what": req["block"], "presence": self.presence}
        if "veto" in req:
            v = req["veto"]
            if v is not None and v not in AWAKE_VETOES and not (isinstance(v, str) and v.startswith("head_block:")):
                return {"ok": False, "reason": "invalid", "error": f"veto 要是 {'／'.join(sorted(AWAKE_VETOES))}／head_block:<原因>／null"}
            idle_before = self._awake_idle()
            a["veto"] = v
            if v is not None and idle_before and self.engaged and not self._nav_requested(now):
                a["last_rest"] = {"at": round(now, 2), "why": v}
                self._c_rest({}, now)  # 和 duckd 一樣：放到休息姿勢、放鬆（簡化：不走放下的過程）
        return {"ok": True, "mock": True, "awake": self._awake_status(now)}

    def _awake_status(self, now: float) -> dict | None:
        """status 的 `awake`：`_awake_view` 再填上整天抬頭被擋的原因（fake-awake veto；mock）。"""
        view = self._awake_view(now)
        a = self.awake
        if view is not None and view.get("all_day") is not None:
            view["all_day"].update(veto=a.get("veto"), last_rest=a.get("last_rest"))
        return view

    # ------------------------------------------------------------ 看路請求（A 線 #295 的規則，簡化；mock）
    def _nav_requested(self, now: float) -> bool:
        return self._nav_look is not None and now < self._nav_look["until"]

    def _nav_blocked(self) -> str | None:
        if self.estop_reason:
            return "estop"
        if self.parked:
            return "parked"
        if not self.engaged or self.bus_lent:
            return "relaxed"
        if self.presence in CONVERSATION_STATES:
            return "conversation"
        if self.hold_until is not None and self.hold_kind not in (None, "rise"):
            return "local"
        return None

    def _step_nav_look(self, now: float) -> None:
        if self.sim_nav_look:  # 模擬導航程式：導航在開車就續送（mock）
            o = self.own.active(now)
            if o is not None and o.get("source") == "mission" and o.get("hold") != "stop":
                self._c_head_look({"source": "mission", "ttl_s": NAV_LOOK_TTL_MAX_S}, now)
        if self._nav_look is None:
            return
        if not self._nav_requested(now):
            self._end_nav_look(now, "expired", rise=True)  # 導航不再續送（像 deadman）：抬回對話姿勢
            return
        if self._nav_blocked() is None:
            if not self._nav_pose_held:
                self._nav_pose_held = True
                self._rise = None
                self.head_speed = HEAD_SPEED_DEG_S
            self.head_goal.update(NAV_LOOK_POSE_DEG)

    def _nav_rise_veto(self, now: float) -> str | None:
        """看路結束時不抬頭的安全原因（duckd 的 _nav_rise_veto，只做行駛低電壓與履帶停車；mock）。"""
        h = self.lowv["hold_until"]
        if h is not None and now < h:
            return "low_voltage"
        if self.fault:
            return "drive_fault"
        return None

    def _end_nav_look(self, now: float, why: str, rise: bool) -> None:
        req = self._nav_look
        if req is None:
            return
        self._nav_look = None
        held, self._nav_pose_held = self._nav_pose_held, False
        can = self.engaged and not self.parked and not self.estop_reason and not self.bus_lent
        veto = self._nav_rise_veto(now)
        raised = False
        if rise and held and can and veto is None:
            raised = True
            if not self.rise_stuck:
                self.head_goal.update(TALK_POSE_DEG)
            self.head_speed = RISE_SPEED_DEG_S
            far = max(abs(v - self.head_actual[n]) for n, v in TALK_POSE_DEG.items())
            self._rise = {"until": now + far / RISE_SPEED_DEG_S + RISE_EXTRA_S}
            if self.presence not in CONVERSATION_STATES:
                self.hold_until, self.hold_kind = now + RISE_HOLD_MAX_S, "rise"
        self.nav_look_last = {"at": round(now, 2), "why": why, "rise": raised,
                              "rise_veto": veto if rise and held else None, "seconds": round(now - req["since"], 2),
                              # 簡化：任務中抬頭看（pose=look_up）沒有做，一律抬到對話姿勢並照實回報
                              "pose": "talk" if raised else None, "goal_deg": dict(TALK_POSE_DEG) if raised else None, "blocked": None}

    def _look_view(self, now: float) -> dict:
        req = self._nav_requested(now)
        at = all(abs(self.head_actual[n] - v) <= NAV_LOOK_TOL_DEG for n, v in NAV_LOOK_POSE_DEG.items())
        blocked = self._nav_blocked() if req else None
        return {"requested": req, "active": req and blocked is None, "source": self._nav_look["source"] if req else None,
                "target_deg": dict(NAV_LOOK_POSE_DEG), "at_pose": at, "tol_deg": NAV_LOOK_TOL_DEG, "blocked": blocked,
                "expires_in_s": round(self._nav_look["until"] - now, 2) if req else None, "last": self.nav_look_last}

    def _c_head_look(self, req, now):
        """看路請求（duckd 的 local_head_look 的規則，簡化；mock）。不讓頭出力、不解除停放或急停，擋住就照實回報。"""
        source = req.get("source", "mission")
        if source != "mission":
            return {"ok": False, "reason": "invalid", "error": "source 只能是 mission"}
        if req.get("release"):
            self._end_nav_look(now, "release", rise=bool(req.get("rise", True)))
            return {"ok": True, "released": True, "look": self._look_view(now)}
        ttl = req.get("ttl_s", NAV_LOOK_TTL_MAX_S)
        if isinstance(ttl, bool) or not isinstance(ttl, (int, float)) or not 0 < ttl <= NAV_LOOK_TTL_MAX_S:
            return {"ok": False, "reason": "invalid", "error": f"ttl_s 要是 0～{NAV_LOOK_TTL_MAX_S:g} 秒"}
        new = not self._nav_requested(now)
        if new and self._nav_look is not None:
            self._end_nav_look(now, "expired", rise=False)  # 上一個過期了還沒收：不抬，馬上接著看路
        since = now if new else self._nav_look["since"]
        self._nav_look = {"until": now + float(ttl), "since": since, "source": source}
        if self.hold_kind == "rise":
            self.hold_until = self.hold_kind = None  # 看路優先於 rise 的停留
        return {"ok": True, "look": self._look_view(now)}

    def _end_rise(self, now: float, reached: bool) -> None:
        self._rise = None
        self.head_speed = HEAD_SPEED_DEG_S
        self.rise_last = {"reached": reached, "t": round(now, 3), "mock": True}
        if not reached:  # 和 duckd 一樣：抬不到就放回休息姿勢、關扭力
            self.hold_until = self.hold_kind = None
            self.head_goal = {**self.head_goal, "neck_pitch": 20.0, "head_pitch": -30.0}
            self.engaged, self.parked = False, False

    def _step_low_voltage(self, now: float) -> None:
        """行駛中低電壓停車（A 線 #288 的規則）：扭力開著時每 0.25 s 讀一次，連續兩筆低就停車（mock 的電壓）。"""
        lv = self.lowv
        if self.state != "ready" or now < lv["next_read"]:
            return
        lv["next_read"] = now + LOW_V_EVERY_S
        lv["consecutive"] = lv["consecutive"] + 1 if self.drive_v < LOW_V_STOP_V else 0
        if lv["consecutive"] < LOW_V_CONFIRM:
            return
        # 句子格式照真的 duckd（#288 的 _check_low_voltage）：以 "low_voltage：" 開頭，fault 也放這句
        why = (f"low_voltage：驅動舵機電壓連續 {LOW_V_CONFIRM} 筆低於 {LOW_V_STOP_V:g} V（"
               + "、".join(f"ID {i} {self.drive_v:.1f} V" for i in self.core.ids) + "，mock）")
        lv.update(consecutive=0, hold_until=now + LOW_V_HOLD_S,
                  last_trip={"t": round(now, 3), "threshold_v": LOW_V_STOP_V, "consecutive": LOW_V_CONFIRM,
                             "readings": [{"id": i, "voltage": round(self.drive_v, 2)} for i in self.core.ids], "why": why})
        self.core.stop_command(now)
        t = self.core.turn
        if t is not None and t.active:
            t.finish("low_voltage", now, why)
        self._cmd_until = None
        self.state = "stopping"
        self.own.clear()
        self.own.last_stop = {"source": None, "cause": "low_voltage", "why": why, "t": round(now, 3)}
        if why not in self.fault:
            self.fault.append(why)

    def _lowv_view(self, now: float) -> dict:
        h = self.lowv["hold_until"]
        return {"stop_v": LOW_V_STOP_V, "confirm": LOW_V_CONFIRM, "hold_s": LOW_V_HOLD_S,
                "consecutive": self.lowv["consecutive"],
                "hold_remaining_s": None if h is None or now >= h else round(h - now, 2), "last_trip": self.lowv["last_trip"]}

    def _lowv_block(self, now: float) -> dict | None:
        h = self.lowv["hold_until"]
        if h is None or now >= h:
            return None
        return {"ok": False, "reason": "low_voltage", "retry_after_s": round(h - now, 1), "low_voltage": self._lowv_view(now),
                "error": f"驅動電壓太低剛停車，{h - now:.0f} 秒後才能再出發"}

    def _update_odometry(self, now: float) -> None:
        """和 duckd 的 TrackDrive.cycle 一樣：鏈輪位置展開取增量；有航向來源時轉角用陀螺儀的平均轉速。"""
        pos = self.core.fast_positions()
        if pos is None:
            return
        d = {}
        for sid in self.core.ids:
            u = self.unwrap[sid]
            u.update(pos[sid])
            d[sid] = u.last_delta
        rate = self.core.rate_avg if self.core.heading is not None else None
        dt = None if self._odom_t is None else now - self._odom_t
        if rate is not None and dt is not None and 0 < dt <= 0.5:
            self.odom.update(d[self.core.left_id], d[self.core.right_id], rate, dt)
        else:
            self.odom.update(d[self.core.left_id], d[self.core.right_id])
        self._odom_t = now

    def _torque_off(self, why: str = "stop", now: float | None = None) -> None:
        ok, err = self.core.torque_off(self.bus)
        self.torque_off_info = {"why": why, "confirmed": ok, "error": err}
        self.state = "off"
        self._cmd_until = None
        self._idle_since = None
        self.own.torque_off(now)
        t = self.core.turn
        if t is not None and t.active:  # 和 duckd 一樣：扭力關了轉向就在這裡結束
            t.finish("safety" if self.fault else "cancelled", self.clock(), why)

    # ------------------------------------------------------------ 模擬導航任務（mock）
    MISSION_EVERY_S = 0.2

    def _step_mission(self, now: float) -> None:
        m = self.mission
        if m is None:
            return
        if m["restart_at"] is not None:  # 自動重複（--fake-mission）：上一個任務結束後等一下再開
            if now >= m["restart_at"]:
                m.update(restart_at=None, end_at=now + m["seconds"], next_t=now)
                self._mission_send({"cmd": "drive-start", "source": "mission"})
            return
        if now >= m["end_at"]:
            self._mission_end("done", now, send_stop=True)
            return
        if now < m["next_t"]:
            return
        m["next_t"] = now + self.MISSION_EVERY_S
        r = self._mission_send({"cmd": "drive-cmd", "vx": m["vx"], "vy": 0.0, "yaw": m["yaw"], "duration": 0.5,
                                "source": "mission"})
        if r.get("reason") == "preempted":
            # 人按停之後的保留期（owner.hold "stop"）被擋＝被人停止；其他＝人接手。兩種都結束任務、不搶回來（ADR-0028 §2.3）
            held = ((r.get("owner") or {}).get("hold")) == "stop"
            self._mission_end("stopped" if held else "preempted", now)
        elif not r.get("ok"):
            self._mission_end("failed", now, detail=r.get("error"))

    def _mission_send(self, req: dict) -> dict:
        self.calls.append(dict(req))
        try:
            return getattr(self, "_c_" + req["cmd"].replace("-", "_"))(req, self.clock())
        except (TrackCoreError, TypeError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

    def _mission_end(self, result: str, now: float, *, send_stop: bool = False, detail: str | None = None) -> None:
        m = self.mission
        if send_stop:
            self._mission_send({"cmd": "drive-stop", "source": "mission"})
        self.mission_last = {"result": result, "t": round(now, 3), "detail": detail}
        if m is not None and m["repeat_s"] is not None:
            m["restart_at"] = now + m["repeat_s"]
        else:
            self.mission = None

    # ------------------------------------------------------------ 指令
    def handle(self, req: dict) -> dict:
        cmd = req.get("cmd")
        if cmd not in self.cmds:
            return {"ok": False, "error": f"unknown cmd {cmd!r}"}
        now = self.clock()
        with self.lock:
            self.calls.append(dict(req))
            try:
                rep = getattr(self, "_c_" + cmd.replace("-", "_"))(req, now)
            except TrackCoreError as exc:
                return {"ok": False, "reason": exc.code, "error": str(exc)}
            except (TypeError, ValueError) as exc:
                return {"ok": False, "reason": "invalid", "error": str(exc)}
        return self._finish_rise(rep) if cmd == "rise" else rep

    def _finish_rise(self, r: dict) -> dict:
        """和 duckd 的 localctl 一樣：開始抬就等它抬完（最多 12 s）再回，補上停留、角度、電壓、降頻。"""
        r["reached"] = None
        if r.get("ok") and r.get("rising") and not r.get("already"):
            if self._thread is None:  # 測試沒開迴圈：直接走到（卡住就是抬不到）
                with self.lock:
                    if not self.rise_stuck:
                        self.head_actual.update(TALK_POSE_DEG)
                    self._end_rise(self.clock(), not self.rise_stuck)
            end = time.monotonic() + RISE_WAIT_S
            while self._rise is not None and time.monotonic() < end:
                time.sleep(0.05)
            r["rise_last"] = self.rise_last
            r["reached"] = bool(self.rise_last and self.rise_last.get("reached"))
            r["ok"] = r["reached"]
            if not r["ok"]:
                r["reason"] = "timeout"
        now = self.clock()
        with self.lock:
            r["hold_until_s"] = (None if self.hold_kind != "rise" or self.hold_until is None
                                 else round(max(self.hold_until - now, 0.0), 2))
            r["actual_deg"] = {n: round(v, 1) for n, v in self.head_actual.items()}
            r["filtered_v"], r["filtered_v_age_s"], r["throttled"] = self.pack_v, 0.4, self.throttled
            r["start_min_v"] = self.start_min_v
        r["mock"] = True
        return r

    def _owner(self, now: float) -> str:
        if self.estop_reason:
            return "estop"
        if self.bus_lent:
            return "relaxed"
        if self.hold_until is not None and now < self.hold_until and self.hold_kind != "rise":
            return "local"
        if self._nav_requested(now) and self.presence not in CONVERSATION_STATES:
            return "nav_look"
        if self.engaged:
            return "conversation"
        return "parked" if self.parked else "relaxed"

    def _battery_fields(self) -> dict:
        """`state.battery` 的充電欄位（真的 duckd：dock_plug.battery_fields）。`dock_power` 測試或 `fake-power {plug_w}` 才有。"""
        r = self.dock_power
        if r is None:
            return {"charging": self.charging, "charging_why": None if self.charging is not None else "not_supported",
                    "charging_source": None, "charging_age_s": None, "dock_power": None}
        return {"charging": self.charging, "charging_why": None if self.charging is not None else "await_reading",
                "charging_source": "dock_plug", "charging_age_s": r.get("age_s", 3.0),
                "dock_power": {"state": r["state"], "watts": r.get("watts"), "plug_on": True, "source": "lan", "valid_s": 90,
                               "received_age_s": 1.0, "mock": True}}

    def _c_status(self, req, now):
        return {
            "ok": True, "mock": True, "engaged": self.engaged, "parked": self.parked,
            "state": {"presence": self.presence, "mock": True, "battery": self._battery_fields()},
            "auto_engage": {"state": "waiting" if not self.engaged else "engaged"},
            "bus_lent": dict(self.bus_lent) if self.bus_lent else None,
            "tracks": {"state": self.state},
            "can_express": self.expressions is not None,
            "tick_ms_max": 1.0,
            "head": {
                "actual_deg": {n: round(v, 1) for n, v in self.head_actual.items()},
                # 和 duckd 一樣：頭沒出力時 goal_deg 是 null
                "goal_deg": {n: round(v, 1) for n, v in self.head_goal.items()} if self.engaged else None,
                "owner": self._owner(now),
                "hold_until_s": None if self.hold_until is None else round(max(0.0, self.hold_until - now), 2),
                "bounds_deg": {n: list(b) for n, b in HEAD_BOUNDS_DEG.items()},
                "max_speed_deg_s": HEAD_SPEED_DEG_S,
                "auto_engage": "waiting" if not self.engaged else "engaged",
                **({"look": self._look_view(now)} if "head-look" in self.cmds else {}),
            } if "look" in self.cmds and "drive-turn" in self.cmds else None,
            "rise_last": self.rise_last,
            **({"light": self._light_view()} if "light" in self.cmds else {}),
            "battery_alert": {"level": self._battery_level(), "warn_v": self.warn_v, "refuse_v": BATTERY_REFUSE_V, "rest_v": None, "rest_age_s": None,
                              "filtered_v": self.pack_v, "reading_age_s": 0.4, "alerts": 0, "mock": True},
            **({"awake": self._awake_status(now)} if self.awake["present"] and "fake-awake" in self.cmds else {}),
            "eyes": {"panel": "mock", "expression": self.expression,
                     **({"expression_source": self.expr_source,
                         "expression_until_s": None if self.expr_until is None else round(max(0.0, self.expr_until - now), 2)}
                        if "expressions" in self.cmds else {})},
        }

    def _light_view(self) -> dict | None:
        """形狀同 duckd 的 Light.view()；沒啟用是 None。"""
        li = self.light
        if not li["enabled"]:
            return None
        on = None if li["fault"] in ("open", "write") and li["problem"] else li["on"]
        return {"pin": 16, "on": on, "mock": True, "status": "unsupported" if on is None else "mock",
                "reason": li["problem"] if on is None else "simulated output", "problem": li["problem"]}

    def _c_light(self, req, now):
        li, on = self.light, req.get("on")
        if not li["enabled"]:
            return {"ok": False, "cause": "light_disabled", "error": "duckd 沒有打開鴨子燈（要加 --light gpio）"}
        if on is None:
            return {"ok": True, "light": self._light_view()}
        if not isinstance(on, bool):
            return {"ok": False, "cause": "invalid", "error": "on 要是 true 或 false"}
        if li["fault"]:
            cause, li["problem"] = {
                "open": ("light_open_failed", "GPIO 16 打不開（mock）"),
                "write": ("light_write_failed", "GPIO 16 讀寫失敗（mock）"),
                "mismatch": ("light_readback_mismatch", "GPIO 16 回讀和要求的不同（mock）"),
            }[li["fault"]]
            return {"ok": False, "cause": cause, "error": li["problem"], "light": self._light_view()}
        li.update(on=on, problem=None)
        return {"ok": True, "light": self._light_view()}

    def _c_fake_light(self, req, now):
        """mock：啟用／停用鴨子燈、模擬壞掉。"""
        li = self.light
        if "fault" in req:
            if req["fault"] not in (None, "open", "write", "mismatch"):
                return {"ok": False, "reason": "invalid", "error": "fault 要是 open／write／mismatch／null"}
            li["fault"] = req["fault"]
            li["problem"] = "GPIO 16 打不開（mock）" if req["fault"] == "open" else None
        if "enabled" in req:
            li.update(enabled=bool(req["enabled"]), on=False)
        return {"ok": True, "light": self._light_view()}

    def _c_engage(self, req, now):
        self.engaged, self.parked = True, False
        return {"ok": True, "head_rad": {}}

    def _c_release(self, req, now):
        self.engaged, self.parked = False, True
        return {"ok": True, "released": True, "parked": True}

    def _c_rest(self, req, now):
        self.engaged = self.parked = False
        return {"ok": True, "rested": True}

    def _c_estop(self, req, now):
        self.estop_reason = "local estop"
        self.own.estop("local estop", now)
        if self.state != "off":
            self.core.drive.estop("local estop")
            self.state = "stopping"
        return {"ok": True}

    def _c_clear_estop(self, req, now):
        self.estop_reason = None
        self.core.drive.reset_estop()
        self.core.reset_monitor()
        return {"ok": True}

    def _c_lend_bus(self, req, now):
        if self.state != "off":
            self.core.stop_command(now)
            self._torque_off("匯流排借給控制台")
        was = self.engaged
        self.engaged = self.parked = False
        self.bus_lent = {"holder": req.get("holder", "舵機控制台"), "pid": req.get("pid")}
        return {"ok": True, "was_engaged": was, "resting": was}

    def _c_reclaim_bus(self, req, now):
        self.bus_lent = None
        return {"ok": True, "reengaged": False}

    def _c_drive_start(self, req, now):
        if self.bus_lent:
            return {"ok": False, "error": "匯流排借給舵機控制台中"}
        if self.estop_reason:
            return {"ok": False, "error": "緊急停止中"}
        if (lv := self._lowv_block(now)) is not None:
            return lv
        source = req.get("source", DEFAULT_SOURCE)
        if (err := self.own.check_source(source)) is not None:
            return {"ok": False, "reason": "invalid", "error": err}
        if (pre := self.own.outranked(source, now)) is not None:  # 人在開，或人剛按停（保留期）：導航不能重新開
            return pre
        if self.state == "ready":  # duckd #258：已經可以開就照實說，不當錯誤
            return {"ok": True, "state": self.state, "already": True, "owner": self.own.view(now)}
        if self.state == "stopping":
            return {"ok": False, "error": f"履帶已經在 {self.state} 狀態"}
        if not (self.engaged or self.parked):
            return {"ok": False, "error": "duckd 沒有接手匯流排（先 duckd-ctl engage），或沒有設定履帶驅動"}
        self.core.torque_on(self.bus, now)
        # duckd 的 _reset_session：每次 start 重來（里程本身累積、不歸零，和 duckd 一樣）
        self.unwrap = {i: W.Unwrapper() for i in self.core.ids}
        self._odom_t = None
        self.own.reset()
        self.fault = []
        self.state = "ready"
        return {"ok": True, "state": "ready"}

    def _c_drive_cmd(self, req, now):
        source = req.get("source", DEFAULT_SOURCE)
        if (err := self.own.check_source(source)) is not None:
            return {"ok": False, "reason": "invalid", "error": err}
        vx, vy, yaw, dur = (float(req.get(k, 0.0)) for k in ("vx", "vy", "yaw", "duration"))
        if vy:
            return {"ok": False, "reason": "unsupported", "error": "履帶不能側移"}
        if not 0 < dur <= COMMAND_MAX_S:
            return {"ok": False, "reason": "invalid", "error": f"duration 要在 0～{COMMAND_MAX_S:g} 秒"}
        if (lv := self._lowv_block(now)) is not None:
            return lv
        if (pre := self.own.outranked(source, now)) is not None:  # 先看擁有權再看 ready（duckd #263）
            return pre
        if self.state != "ready":
            return {"ok": False, "reason": "not_ready", "error": f"履帶是 {self.state}（先 drive-start）"}
        if (pre := self.own.claim(source, now, now + dur + LEASE_GRACE_S)) is not None:
            return pre
        if self.heading_on:
            r = self.core.command_body(vx, yaw, now)
        else:  # A2a 之前：直接當運動學轉速
            self.core.drive.command(vx, yaw, now)
            r = {}
        self._cmd_until = now + dur
        return {"ok": True, "clamped": bool(r.get("yaw_clamped")), "owner": self.own.view(now), **r}

    def _c_drive_turn(self, req, now):
        source = req.get("source", DEFAULT_SOURCE)
        if (err := self.own.check_source(source)) is not None:
            return {"ok": False, "reason": "invalid", "error": err}
        turn_id = req.get("turn_id")
        if not isinstance(turn_id, str) or not turn_id or len(turn_id) > 64:
            return {"ok": False, "reason": "invalid", "error": "turn_id 要是 1～64 字的字串"}
        deg, dur, max_yaw = float(req["deg"]), float(req.get("duration", 0.5)), req.get("max_yaw")
        t = self.core.turn
        heartbeat = t is not None and t.turn_id == turn_id
        if not heartbeat and (lv := self._lowv_block(now)) is not None:
            return lv
        if not heartbeat and (pre := self.own.outranked(source, now)) is not None:
            return pre
        if not heartbeat and self.state != "ready":
            return {"ok": False, "reason": "not_ready", "error": f"履帶是 {self.state}（先 drive-start）"}
        if heartbeat and self.own.heartbeat_ended(turn_id):
            # 已經結束（包括被別的來源接手，結果 preempted）：只回結果，心跳不能把它搶回來（和 duckd 一樣）
            return {"ok": True, "turn": t.snapshot(), "owner": self.own.view(now)}
        if (pre := self.own.claim(source, now, now + dur + LEASE_GRACE_S, turn_id=turn_id)) is not None:
            return pre
        turn = self.core.turn_to(deg, turn_id, now, duration_s=dur, max_yaw=None if max_yaw is None else float(max_yaw))
        if not heartbeat:
            self._cmd_until = None
        return {"ok": True, "turn": turn, "owner": self.own.view(now)}

    def _c_drive_stop(self, req, now):
        source = req.get("source", DEFAULT_SOURCE)
        if (err := self.own.check_source(source)) is not None:
            return {"ok": False, "reason": "invalid", "error": err}
        # 導航的停止不能停掉人的操作；人已經停了的保留期裡導航收尾的停止回 ok；人的停止一律有效、留保留期
        if (r := self.own.stop(source, f"local drive-stop（{source}）", now)) is not None:
            return {**r, "state": self.state} if r.get("ok") else r
        self._cmd_until = None
        if self.state == "ready":
            self.core.stop_command(now)
            self.state = "stopping"
        return {"ok": True, "state": self.state}

    def _c_drive_status(self, req, now):
        d = self.core.drive
        out = self.core.last_out
        rep = {"ok": True, "mock": True, "state": self.state, "fault": list(self.fault), "warnings": list(self.core.warnings),
               "calibration": self.calibration.snapshot(), "wheels": self.core.wheel_rows(),
               "drive": {"cmd_vx": round(d.cmd_vx, 4), "cmd_yaw": round(d.cmd_yaw, 4), "left_mps": round(d.left, 4),
                         "right_mps": round(d.right, 4), "stopped": d.stopped, "estop": d.estop_reason,
                         "deadman": bool(out and out.deadman), "clamped": bool(out and out.clamped)},
               "ids": {"left": self.core.left_id, "right": self.core.right_id},
               "last": self.last,
               "torque_off": self.torque_off_info,
               "odometry": self._odometry(now),
               # 開車擁有權（ADR-0028 §2.3 第 3 點）：和 duckd 的 TrackDrive 同規則（drive_owner.py）
               "owner": self.own.view(now), "preempted_count": self.own.preempted_count,
               "last_preempted": self.own.last_preempted,
               "last_stop": self.own.last_stop,
               # 行駛中低電壓停車（A 線 #288 的欄位；電壓是 mock）
               "low_voltage": self._lowv_view(now),
               # 充電座插座的報告（ADR-0033 §6.1）：預設沒有收到過；測試直接設 `dock_power`，要自己標 mock
               "dock_power": None if self.dock_power is None else {**self.dock_power, "mock": True},
               # 傾角停車（A 線）：只有欄位形狀，假的車永遠是平的、不會觸發
               "tilt": {"deg": 0.0, "monitored": True, "stop_deg": 15.0, "clear_deg": 10.0, "latched": False,
                        "last_trip": None, "unmonitored_s": 0.0},
               # 模擬導航任務（mock，真 duckd 沒有這個欄位）
               "mock_mission": self._mission_view(now),
               "limits": {"ready_idle_s": READY_IDLE_S, "max_track_speed_mps": round(d.cfg.max_track_speed, 3),
                          "accel_mps2": d.cfg.accel, "decel_mps2": d.cfg.decel, "deadman_s": d.cfg.deadman_s,
                          "command_max_s": COMMAND_MAX_S, "rate_hz": round(1 / FAST_EVERY_S)},
               "verification": "mock：假 duckd（servo_console/fake_duckd.py），MockBus＋模擬陀螺儀，沒有車"}
        if self.heading_on:
            rep.update(self.core.status_extras(now))
        return rep

    def _odometry(self, now: float) -> dict:
        p = self.odom.pose
        return {"x_m": round(p.x, 3), "y_m": round(p.y, 3), "theta_rad": round(p.theta, 3),
                "distance_m": round(p.distance, 3), "left_m": round(self.odom.left_m, 3),
                "right_m": round(self.odom.right_m, 3), "yaw_source": p.yaw_source, "yaw_reliable": p.yaw_reliable,
                # 和 duckd 一樣：最後一次更新里程的時間（假 duckd 的時鐘）與距今秒數；從沒更新過是 null
                "t": None if self._odom_t is None else round(self._odom_t, 4),
                "age_s": None if self._odom_t is None else round(now - self._odom_t, 3)}

    def _c_imu_status(self, req, now):
        """欄位照 duckd/imu.py 的 status()（A2a #245）：放在最上層；讀不到時 ok:false 帶 error。"""
        base = {"scale": 1.0, "scale_source": "mock", "calibration_file": "（mock：沒有校正檔）", "owner": "duckd",
                "bias_ready": self.core.bias.ready, "mock": True,
                "verification": "mock：假 duckd 的模擬陀螺儀，沒有 BNO055"}
        # 和 duckd 一樣：讀值超過 IMU_STALE_S 沒更新就 ok:false＋error，其他欄位照樣給（最後一次的值）
        g = self.gyro
        age = None if g.last_ok_t is None else max(0.0, now - g.last_ok_t)
        fresh = age is not None and age <= IMU_STALE_S
        yaw_deg = (g.yaw / DEG + 180.0) % 360.0 - 180.0
        has = g.last_ok_t is not None
        out = {"ok": fresh, "age_s": None if age is None else round(age, 3), "extra_age_s": None if age is None else round(age, 3),
               "euler_deg": [round(-yaw_deg % 360.0, 1), 0.0, 0.0] if has else None,
               "accel": [0.0, 0.0, 9.8] if has else None,
               "tilt_deg": 0.0 if has else None,
               "gyro": [0.0, 0.0, 0.0 if g.dead else round(g.body_rate(), 3)] if has else None,
               "calibration": [3, 3, 3, 0] if has else None, "temperature_c": 30 if has else None,
               "samples": g.samples, "read_errors": g.errors, "last_error": "mock：模擬 IMU 讀不到" if g.dead else None,
               "extra_errors": 0, "source": g.describe(),
               "open": {"opened": True, "retries": 0, "failed": 0, "last_error": None, "retry_in_s": None},
               "reinit": {"count": 0, "failed": 0, "last_state": None, "resets": 0, "resets_today": 0, "state": "normal",
                          "retry_in_s": None, "settling": False, "last_age_s": None}, **base}
        if not fresh:
            out["error"] = "IMU 讀值過期（讀取執行緒卡住或 I2C 一直失敗）" if has else "IMU 還沒有讀到值"
        return out

    def _c_look(self, req, now):
        raw = req.get("targets_deg") or {}
        bad = [n for n in raw if n not in HEAD_JOINTS]
        if bad or not raw:
            return {"ok": False, "error": f"只接受 {', '.join(HEAD_JOINTS)}（收到 {bad or '沒有角度'}）"}
        if self.estop_reason:
            return {"ok": False, "error": f"estop: {self.estop_reason}"}
        if self.bus_lent:
            return {"ok": False, "error": "匯流排借給舵機控制台中"}
        auto = not self.engaged or self.parked  # 頭本來沒出力或停放：照對話的方式自動接手（A2b）
        hold = min(max(float(req.get("hold_s", 3.0)), 0.5), 30.0)
        clamped = False
        goal = {}
        for n, v in raw.items():
            lo, hi = HEAD_BOUNDS_DEG[n]
            g = min(max(float(v), lo), hi)
            clamped |= g != float(v)
            goal[n] = g
        self.engaged, self.parked = True, False
        if self._rise is not None:  # look 取代正在抬的頭（和 duckd 一樣）
            self._rise = None
            self.head_speed = HEAD_SPEED_DEG_S
        self.head_goal.update(goal)
        reach = max(abs(goal[n] - self.head_actual[n]) for n in goal) / HEAD_SPEED_DEG_S
        self.hold_until, self.hold_kind = now + reach + hold, "look"
        return {"ok": True, "goal_deg": {n: round(v, 1) for n, v in goal.items()}, "clamped": clamped,
                "bounds_deg": {n: list(HEAD_BOUNDS_DEG[n]) for n in goal}, "reach_s": round(reach, 2), "hold_s": hold,
                "auto_engaged": auto}

    def _c_expressions(self, req, now):
        if self.expressions is None:
            return {"ok": False, "error": self.expr_error}
        return {"ok": True, "expressions": list(self.expressions), "expression": self.expression,
                "expression_source": self.expr_source,
                "expression_until_s": None if self.expr_until is None else round(max(0.0, self.expr_until - now), 2), "mock": True}

    def _c_express(self, req, now):
        name = req.get("name")
        known = {e["id"] for e in self.expressions or []}
        if not isinstance(name, str) or name not in known:
            return {"ok": False, "error": f"unknown expression {name!r}"}
        secs = min(10.0, max(0.5, float(req.get("duration_s", 5.0))))
        self.expression, self.expr_source, self.expr_until = name, "local", now + secs
        rep = {"ok": True, "expression": name, "seconds": secs, "panel": "mock"}
        if req.get("sound") and "expressions" in self.cmds:
            snd = next((e["sound"] for e in self.expressions if e["id"] == name), None)
            # 欄位照 duckd 的 local_expression_sound（A2b #248）；假 duckd 沒有 duck-voice，有音效的一律「不知道」
            rep["sound"] = ({"requested": True, "sound": snd, "cue_sent": False, "played": None, "reason": "mock", "waited_ms": 0}
                            if snd else {"requested": True, "sound": None, "cue_sent": False, "played": False, "reason": "no_sound"})
        return rep

    def _c_rise(self, req, now):
        """頭抬到對話姿勢（duckd 的 local_rise 的規則，簡化；mock）。等抬好的部分在 _finish_rise（鎖外面）。"""
        def fail(reason: str, msg: str) -> dict:
            return {"ok": False, "reason": reason, "error": msg}

        auto, hold = bool(req.get("auto", False)), req.get("hold_s")
        if hold is not None and (isinstance(hold, bool) or not isinstance(hold, (int, float)) or not 0 < hold <= RISE_HOLD_MAX_S):
            return fail("invalid", f"hold_s 要是 0～{RISE_HOLD_MAX_S:g} 秒")
        until = now + 1e9 if hold is None else now + float(hold)
        if self.estop_reason:
            return fail("estop", f"estop: {self.estop_reason}")
        if self.bus_lent:
            return fail("not_engaged", "匯流排借給舵機控制台中")
        holding = self.hold_until is not None and now < self.hold_until
        if self._nav_requested(now):
            return {"ok": True, "reason": "superseded", "owner": "nav_look", "rising": False, "already": False,
                    "detail": "導航任務在看路（nav_look）：任務中頭低著看路，到點後 duckd 自己抬回對話姿勢"}
        if self.engaged and not self.parked:
            if hold is not None and holding and self.hold_kind != "rise":
                return {"ok": True, "reason": "superseded", "rising": False, "already": False, "owner": "local",
                        "detail": "頭正由別的來源控制（look、手勢或追蹤），不搶回來"}
            if self.presence in CONVERSATION_STATES:
                return {"ok": True, "reason": "conversation", "rising": False, "already": False,
                        "detail": "對話中，頭給對話用；對話結束後再送一次會重新抬頭"}
        if self.parked or not self.engaged:
            if not auto:
                return fail("parked" if self.parked else "not_engaged", "頭沒出力（先 duckd-ctl engage）")
            if not self.head_auto_engage:
                return fail("auto_engage_off", "「對話時讓頭出力」關著，不自動接手（先 duckd-ctl engage 或打開這個開關）")
            self.engaged, self.parked = True, False
        goal = {n: round(v, 1) for n, v in TALK_POSE_DEG.items()}
        if self._rise is not None:
            if self.hold_kind == "rise":
                self.hold_until = until
            return {"ok": True, "reason": "renewed" if hold is not None else "already", "rising": True, "already": True,
                    "goal_deg": goal}
        far = max(abs(v - self.head_actual[n]) for n, v in TALK_POSE_DEG.items())
        if far < RISE_MIN_DEG:
            renewed = holding and self.hold_kind == "rise"
            self.hold_until, self.hold_kind = until, "rise"
            return {"ok": True, "reason": "renewed" if renewed else "already", "rising": False, "already": True, "goal_deg": goal}
        if not self.rise_stuck:
            self.head_goal.update(TALK_POSE_DEG)
        self.head_speed = RISE_SPEED_DEG_S
        self._rise = {"until": now + far / RISE_SPEED_DEG_S + RISE_EXTRA_S}
        self.hold_until, self.hold_kind = until, "rise"
        return {"ok": True, "reason": "", "rising": True, "already": False, "goal_deg": goal}

    def _c_fake_power(self, req, now):
        """mock：改模擬的電池電壓（filtered_v）、Pi 的 throttled、驅動舵機電壓（行駛中低電壓停車用）。"""
        if "pack_v" in req:
            self.pack_v = float(req["pack_v"])
        if "throttled" in req:
            self.throttled = None if req["throttled"] is None else int(req["throttled"])
        if "drive_v" in req:
            self.drive_v = float(req["drive_v"])
        if "charging" in req:
            self.charging = None if req["charging"] is None else bool(req["charging"])
        if "plug_w" in req:  # 充電座插座的功率（mock）；null＝沒有報告
            w = req["plug_w"]
            self.dock_power = None if w is None else {"state": "drawing" if w >= 2 else "idle", "watts": float(w), "usable": True}
        if "warn_v" in req:  # 設定頁的 eyes.low_battery_warn_v（mock）
            self.warn_v = float(req["warn_v"])
        if "start_min_v" in req:  # 設定頁的 power.nav_start_volt（mock）
            self.start_min_v = float(req["start_min_v"])
        return {"ok": True, "mock": True, "pack_v": self.pack_v, "throttled": self.throttled, "drive_v": self.drive_v,
                "warn_v": self.warn_v, "charging": self.charging}

    def _battery_level(self) -> str:
        """mock：不量電壓；fake-awake 的 veto 是電池的才跟著變（battery_warn → warn）。"""
        v = self.awake.get("veto") or ""
        return v.removeprefix("battery_") if v.startswith("battery_") else "ok"

    def _c_fake_head(self, req, now):
        """mock：「對話時讓頭出力」開關、抬頭會不會卡住。"""
        if "auto_engage" in req:
            self.head_auto_engage = bool(req["auto_engage"])
        if "rise_stuck" in req:
            self.rise_stuck = bool(req["rise_stuck"])
        if "sim_nav_look" in req:
            self.sim_nav_look = bool(req["sim_nav_look"])
        return {"ok": True, "mock": True, "auto_engage": self.head_auto_engage, "rise_stuck": self.rise_stuck,
                "sim_nav_look": self.sim_nav_look}

    def _c_fake_presence(self, req, now):
        self.presence = str(req.get("state", "idle"))
        return {"ok": True}

    def _c_fake_imu(self, req, now):
        self.gyro.dead = bool(req.get("dead"))
        return {"ok": True}

    def _c_fake_mission(self, req, now):
        """模擬導航任務（mock）：start 開始用 source mission 開車；stop 結束；沒帶 action 只回狀態。"""
        action = req.get("action")
        if action == "start":
            vx, yaw, seconds = float(req.get("vx", 0.04)), float(req.get("yaw", 0.15)), float(req.get("seconds", 30.0))
            repeat, delay = req.get("repeat_s"), float(req.get("delay_s", 0.0))
            if not (0 < seconds <= 600 and abs(vx) <= 0.1 and abs(yaw) <= 0.5 and 0 <= delay <= 600):
                return {"ok": False, "reason": "invalid", "error": "seconds 0～600、|vx| ≤ 0.1、|yaw| ≤ 0.5、delay_s 0～600"}
            self.mission = {"vx": vx, "yaw": yaw, "seconds": seconds, "end_at": now + seconds, "next_t": now,
                            "restart_at": now + delay if delay > 0 else None,
                            "repeat_s": None if repeat is None else float(repeat)}
            if delay > 0:  # 等一下才開始（例如控制台剛啟動、零偏還沒好）
                return {"ok": True, "mock": True, "mission": self._mission_view(now)}
            r = self._mission_send({"cmd": "drive-start", "source": "mission"})
            if not r.get("ok"):
                self.mission = None
                return {"ok": False, "error": f"模擬導航開不了車：{r.get('error')}", "mock": True}
        elif action == "stop":
            if self.mission is not None:
                self.mission["repeat_s"] = None
                self._mission_end("stopped", now, send_stop=True)
        elif action is not None:
            return {"ok": False, "reason": "invalid", "error": "action 要是 start／stop"}
        return {"ok": True, "mock": True, "mission": self._mission_view(now)}

    def _mission_view(self, now: float) -> dict | None:
        m = self.mission
        running = m is not None and m["restart_at"] is None
        if m is None and self.mission_last is None:
            return None
        return {"running": running, "remaining_s": round(m["end_at"] - now, 1) if running else None,
                "restart_in_s": round(m["restart_at"] - now, 1) if m is not None and not running else None,
                "last": self.mission_last, "note": "mock：假 duckd 的模擬導航，沒有地圖與路徑規劃"}

    # ------------------------------------------------------------ socket
    def request(self, path, req: dict, timeout: float) -> dict | None:
        """和 `handoff.duckd_request` 同樣的簽名（測試用，不開 socket）。"""
        return self.handle(req)

    def serve_unix(self, path: Path | str) -> None:
        import json  # noqa: PLC0415

        fake = self
        path = str(path)
        if os.path.exists(path):
            os.unlink(path)

        class H(socketserver.StreamRequestHandler):
            def handle(self):
                try:
                    req = json.loads(self.rfile.readline())
                    rep = fake.handle(req) if isinstance(req, dict) else {"ok": False, "error": "not an object"}
                except ValueError:
                    rep = {"ok": False, "error": "bad json"}
                self.wfile.write((json.dumps(rep, ensure_ascii=False) + "\n").encode("utf-8"))

        self._server = socketserver.ThreadingUnixStreamServer(path, H)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, name="fake-duckd-sock", daemon=True).start()
