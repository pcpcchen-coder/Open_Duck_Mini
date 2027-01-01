"""拆腿版的履帶驅動後端：duckd 自己驅動 ID 40、41（STS3215 輪模式），安全判斷在鴨子本機。

設計（2026-12-11，A 線；寫給 J 線的 ADR-0026，也寫在 duckd/README.md「履帶驅動」）：

- **在 duckd 裡直接驅動，不走 ADR-0022 的匯流排交接。** 交接是為了上游走路程式（另一個行程、另一個 venv、
  自己開序列埠）。履帶只是 20 Hz 寫兩顆速度、讀回讀值，邏輯很小；放在 duckd 裡：
  頭在開車時照常能動、緊急停止只有一個入口、不用每次開車都先把頭放回正中再交出匯流排。
  匯流排仍然只有一個程式持有（duckd 的 HeadBody）；履帶透過 `HeadBody.drive_io()` 用同一個匯流排物件、同一把鎖。
- **匯流排讀寫、出力／關扭力、安全判斷、斜坡、寫速度都在 `servo_console.track_core.TrackCore`**，控制台的
  拆腿版（servo_console/tracks.py）用同一份（2026-12-12 合成一份）；核心再重用 `robot/tracks` 的 duck_tracks
  （`DifferentialDrive`、`SafetyMonitor`、`wheel`），門檻和斜坡跟台架工具是同一份，台架修訂後兩邊跟著變。
  這裡只放 duckd 自己的部分：狀態（off／ready／stopping）、每筆最多 3 s 的指令、停著 10 s 關扭力、里程。
- 拆腿版：匯流排上還找得到腿部 ID（12～14、22～24）就拒絕 `start`（設定與實機不符，ADR-0026 §2.5）。
- 速度指令：`vx`（m/s，往前正）、`yaw_rate`（rad/s，逆時針正）。**`vy` 不支援**（履帶不能側移），不是 0 就拒絕。
  每筆指令最多管 3 秒（`duration_s`，和 walk-cmd 一樣）；過期就照減速斜坡停下。
  `DifferentialDrive` 另外有 0.5 s 的期限：控制迴圈沒有更新指令就停。
- 停車：任何停止都照減速斜坡（預設 1.0 m/s²，J 線評估約 4 m/s² 會往前翻）降到 0，**不直接寫 0**；
  停穩之後關扭力（輪模式關扭力＝滑行）。緊急停止同樣走斜坡並鎖住；斜坡途中再一次緊急停止就直接關扭力。
  duckd 要放開匯流排（rest、借給控制台、停止服務）前，HeadBody 先寫速度 0、關扭力。
- 指令到期停下後扭力保持（速度 0），停著超過 10 s 沒有新指令就關扭力回到 off，要再 `start`。
- 開始前（`start`）：兩顆都要回應、都已經是輪模式（**不會自己改模式**，改模式用台架工具 `setup`）、
  電壓溫度正常；先寫速度 0 再開扭力，讀回確認。
- 讀值：每個控制週期讀位置、速度、電流（3 次同步讀取）；溫度、電壓、狀態位元、扭力每 0.25 s 讀一次（`SLOW_EVERY_S`）
  （共用匯流排上頭部也在讀，不要每圈讀 9 個暫存器）。安全判斷用最新的一組。
- 里程：鏈輪轉了多少（打滑、跳齒不算）。有航向來源時轉角用陀螺儀（`yaw_source` 是 gyro），沒有才用左右差（不準）。

航向回饋（ADR-0027，A 線 A2，2026-12-19）：
- `__main__` 在 `--tracks` 時開 BNO055（`duckd/imu.py`，duckd 常駐持有），`TrackCore.set_heading(..., required=True)`：
  **IMU 讀不到、零偏沒估過、IMU 校正檔壞了就不能開車**，包括一般前進後退（使用者：「只要移動，就要參考 055」）。
  錯誤碼照 `TrackCoreError.code`（imu_unavailable／imu_bias_not_ready／imu_calibration_invalid）。
- 履帶 off 時每圈 `core.idle(now)`：讀航向、靜止時更新零點偏差（開機後要靜止 1 s 才能第一次出發）。
- `drive-cmd` 的 `yaw` 是**車身真的轉速**：交給 `core.command_body`，內迴路用陀螺儀追，上限 `yaw_max_body`。
- `drive-turn {deg, turn_id, duration, max_yaw?}`：`core.turn_to`；同一個 turn_id 重送＝心跳，0.5 s 沒心跳照斜坡停。
  `drive-cmd`、`drive-stop` 取消轉向。
- `drive-status` 合併 `core.status_extras(now)`：heading、applied（ADR-0027 §2.4 D）、turn、yaw_max_body……
- 沒給航向來源而且 `heading_required=False`（單元測試的舊路徑）：和 A2 之前一樣直接照運動學開。

還沒有、要先說清楚的：

- **傾角保護的門檻沒有在實機校準**（2026-12-24 做進來，只有單元測試）：這台車平放時讀到幾度、過門檻時會不會誤停、
  翻倒前來不來得及停都沒量過。它只能停車，不能防止已經在翻的車翻倒。
- **控制端消失時輪子不會停**：STS3215 輪模式會一直照最後的速度轉；查 Feetech 公開資料沒有通訊逾時保護。
  Pi 斷電或當機但舵機電源還在（12-11 就發生過）時軟體完全救不到。Pi 5 V 供電問題解決前履帶不落地跑；
  要有能切舵機電源的實體開關。軟體緩解（systemd ExecStopPost／WatchdogSec、改用模式 3 步進短指令）
  的評估寫在 duckd/README.md「履帶驅動」，都還沒做。
- 給 Nous 的 `walk` 是 unsupported（拆腿版沒有步態）；用說的短距離移動走 `move`（voice_move.py，ADR-0034），來源是 mission。
- 左右 ID 與安裝正負號讀這台車的校正檔（`~/duck/tracks_calibration.json`，`duck_tracks.calibration`；台架 CLI、
  控制台同一份，`duckd --tracks-calibration` 可以指到別的檔）。**沒有校正檔或讀不懂：`drive-start` 拒絕**，
  原因寫「方向未校正」；`drive-status` 的 `calibration` 欄位寫目前用的值與來源。
- 速度單位（比值 1.00–1.01）與這台車的方向（左 −1、右 +1）是 2026-12-19 架空 T3 用**台架 CLI** 量的；
  duckd 的履帶驅動本身沒有在實機上跑過。
- pypot 的 `get_mode`／`get_present_position_raw`／`get_present_speed`／`set_goal_speed` 沒有在實機上跑過。

驗證層級：單元測試＋模擬匯流排（servo_console MockBus 的輪模式是 mock，不代表真實舵機）＋假陀螺儀（mock）。
航向回饋在 duckd 這邊沒有上過實機。
"""

from __future__ import annotations

import logging
import math
import time
from typing import Callable

from ._paths import ensure_sibling_packages

ensure_sibling_packages()
from servo_console.body_profile import LEGLESS_REMOVED_IDS  # noqa: E402
from servo_console.track_core import (  # noqa: E402
    FAST_EVERY_S,
    W,
    DriveConfig,
    Limits,
    CalibrationStatus,
    TrackCore,
    TrackCoreError,
    load_tracks_calibration,
)
from servo_console.tracks_ids import DRIVE_IDS as _DRIVE_IDS  # noqa: E402

from duck_tracks.odom import Odometry  # noqa: E402

log = logging.getLogger("duckd.tracks")

#: 預設的驅動 ID（實際用校正檔的 left_id／right_id，見 `drive_ids`）
DRIVE_IDS: frozenset[int] = frozenset(_DRIVE_IDS)
__all__ = ["DRIVE_IDS", "TrackDrive", "drive_ids", "load_tracks_calibration"]


def drive_ids(calibration: CalibrationStatus) -> frozenset[int]:
    """匯流排允許清單要放的驅動 ID：照校正檔（未校正時是預設 40、41，只讀不出力）。"""
    return frozenset({calibration.left_id, calibration.right_id})
COMMAND_MAX_S = 3.0
#: 開車指令的來源與優先序（ADR-0028 §2.3、§5 第 1 項；「人優先、導航讓」是 §6 第 2 項，使用者 2026-12-20 已確認）。
#: operator＝人在操作（控制台、duckd-ctl）；mission＝任務（導航）。沒帶 source 的舊客戶端當 operator（現有的客戶端都是人）。
SOURCES = {"operator": 2, "mission": 1}
DEFAULT_SOURCE = "operator"
#: 擁有權（租約）在指令期限之後再留這麼久：同一個來源的下一筆指令接得上，別的低優先來源不會在兩筆之間插進來
LEASE_GRACE_S = 0.5
#: 人（高優先來源）按停止之後，擁有權再留在人身上這麼久：從停止那一刻算，停穩關扭力時再從關扭力那一刻重算。
#: 這段時間低優先來源（導航）的 drive-start／drive-cmd／drive-turn 都回 preempted、沒有效果。
#: 為什麼 3 s：導航遇到錯誤通常在 1 s 內重試，3 s 足夠讓「重送 start 繼續開」的重試一定撞到 preempted，
#: 客戶端看得到是人停的；又不會長到讓人困惑（人自己的指令不受影響，任何時候都能再開）。
#: 這只是 duckd 本機的保底：導航收到 preempted 應該結束任務，不是等保留期過了再開（ADR-0028 §2.3）。
STOP_HOLD_S = 3.0

#: 停著（速度 0、沒有指令）超過這麼久就關扭力回到 off，要再 drive-start（不讓扭力一直開著沒人管）
READY_IDLE_S = 10.0

#: 行駛中低電壓停車（使用者 2026-12-20 同意做進 duckd：「都照建議」，整合線轉述）。
#: 讀值：兩顆驅動舵機（校正檔的左右 ID，預設 40、41）自己回報的電壓（Present Voltage，0.1 V 解析度），
#: 和安全監看同一筆、每 SLOW_EVERY_S（0.25 s）讀一次；只在扭力開著（ready）時算。
#: 同一次讀值裡任一顆 < 門檻算一筆「低」；**連續兩筆**低就停車（約 0.25～0.5 s），中間有一筆不低就歸零。
#: 這和 2026-12-20 台架 guard.sh 的去抖動一樣（單筆 6.9 V 雜訊曾把 nav5 停下）。
#: 門檻預設 7.3 V，設定頁 `power.drive_stop_volt` 可改、馬上生效（使用者 2027-01-01 要求，ADR-0019 補充）；
#: 設定檔沒寫時用啟動參數 `--drive-low-voltage-stop-v`。都夾在 LOW_V_RANGE_V。
#: 這比 duck_tracks 安全監看的電壓門檻（舵機保護，鎖住）高：這是「電池快撐不住大電流」的早期停車，不鎖住。
LOW_V_STOP_DEFAULT_V = 7.3
LOW_V_RANGE_V = (6.8, 7.8)
LOW_V_CONFIRM = 2
#: 低電壓停車後這麼久之內，任何來源的 drive-start／drive-cmd／drive-turn 都回 `reason: low_voltage`。
#: 過了照常可以再出發；電壓還是撐不住就會再停一次。10 s：讓過濾後的電池電壓（10 s 中位數）反映停車後的狀態，
#: 也讓人看得到停車原因，不會被導航或搖桿馬上蓋掉。
LOW_V_HOLD_S = 10.0

#: 傾角停車（使用者 2026-12-12 同意要做；ADR-0026 §2.5 第 5 點）。傾角＝機身 z 軸和鉛直線的夾角，不分前後左右。
#: 門檻 15° 是草案值，**沒有在實機校準**：靜態翻倒角估計最壞約 27.6°。啟動參數 `--tracks-tilt-stop-deg` 可改。
TILT_STOP_DEFAULT_DEG = 15.0
TILT_STOP_RANGE_DEG = (8.0, 20.0)
#: 每一筆新讀值都在門檻以上、前後至少這麼久才停（重力約 11 Hz，等於連續 3～4 筆）；中間有一筆低於門檻就重算
TILT_CONFIRM_S = 0.2
#: 解除：自動，不用人按。停車後至少 TILT_HOLD_S，而且傾角連續 TILT_CLEAR_S 都低於「門檻 − TILT_CLEAR_MARGIN_DEG」
TILT_HOLD_S = 10.0
TILT_CLEAR_S = 2.0
TILT_CLEAR_MARGIN_DEG = 5.0
#: 任務行駛中傾角「不知道」連續這麼久就停車（之前來源自己已經等了 0.5 s 才說不知道，合計約 1 s）
TILT_LOST_S = 0.5



def odom_time(odom_t: float | None, now: float) -> dict:
    """drive-status odometry 的讀值時間欄位（C 線 2026-12-20 提案；導航用增量 ÷ 時間差算鏈輪速度）。"""
    return {"t": None if odom_t is None else round(odom_t, 4),
            "age_s": None if odom_t is None else round(now - odom_t, 3)}

class TrackDrive:
    """狀態：off（扭力關）→ start → ready（扭力開、接受指令）→ stop／緊急停止 → stopping（斜坡）→ off。
    安全條件觸發或寫入失敗：stopping 並鎖住，停穩後 off，`fault` 記原因；要再 start 才能開。"""

    def __init__(self, io: Callable[[], tuple | None], *, calibration: CalibrationStatus,
                 limits: Limits | None = None, heading=None, imu_calibration=None,
                 heading_required: bool = False, scale_source: str | None = None,
                 low_voltage_stop_v: float = LOW_V_STOP_DEFAULT_V,
                 tilt: Callable[[], tuple[float, float] | None] | None = None,
                 tilt_stop_deg: float = TILT_STOP_DEFAULT_DEG,
                 removed_ids=LEGLESS_REMOVED_IDS):
        self.io = io
        self.calibration = calibration
        self.core = TrackCore(calibration, limits=limits, removed_ids=removed_ids)
        if heading is not None or heading_required:
            # 單一路徑（ADR-0027 §2.5）：duckd 一律 required=True；heading 是 None 就是 IMU 打不開 → imu_unavailable
            self.core.set_heading(heading, calibration=imu_calibration, required=heading_required,
                                  scale_source=scale_source)
        self.left_id, self.right_id = self.core.left_id, self.core.right_id
        self.ids = self.core.ids
        self.cfg: DriveConfig = self.core.drive.cfg
        self.state = "off"
        self.fault: list[str] = []
        self.last: dict | None = None
        self.torque_off: dict | None = None
        self.last_stop: dict | None = None  # {source, why, t}：上一次停止是誰、為什麼（drive-stop 與緊急停止）
        self.low_v_stop_v = LOW_V_STOP_DEFAULT_V
        self.set_low_voltage_stop_v(low_voltage_stop_v)
        self._low_n = 0  # 連續幾筆低（扭力開著時才算）
        self.low_v_trip: dict | None = None  # 上一次低電壓停車：{t, kind, threshold_v, consecutive, readings, why}
        self._low_v_hold_until: float | None = None
        self._pi_v_hold_until: float | None = None  # Pi 欠壓停車後的保留期：只擋任務，不擋人
        self.pi_throttled: int | None = None  # core 每圈放進來的快取（pi_power.py）；None＝不知道
        #: 履帶扭力開著、卻不知道 Pi 有沒有欠壓的累計秒數（只增不減；要看某一趟就取前後的差）
        self.pi_unmonitored_s = 0.0
        self._pi_gap_t: float | None = None
        #: 最後一次送出非零履帶速度的時間（含減速斜坡，不分來源）；沒動過是 None。不看輪速回讀：停住時可能有雜訊
        self.last_motion_t: float | None = None
        #: 傾角來源（`DuckdImu.tilt`）：回 (度數, 讀到的時間)，None＝不知道。沒接來源就沒有傾角保護（只有舊的單元測試）；
        #: `__main__` 一律會接，IMU 打不開時來源回 None
        self.tilt_source = tilt
        self.tilt_stop_deg = min(max(float(tilt_stop_deg), TILT_STOP_RANGE_DEG[0]), TILT_STOP_RANGE_DEG[1])
        self.tilt_trip: dict | None = None  # 上一次傾角停車：{t, kind, tilt_deg, threshold_deg, why}
        self.tilt_latched = False  # 停過車、還沒確認回正
        self.tilt_unmonitored_s = 0.0  # 履帶扭力開著、卻不知道傾角的累計秒數（只增不減）
        self._tilt: tuple[float, float] | None = None
        self._tilt_over_t: float | None = None
        self._tilt_level_t: float | None = None
        self._tilt_lost_t: float | None = None  # 從什麼時候開始不知道（扭力開著時）
        self._tilt_step_t: float | None = None
        self.odom = Odometry(self.cfg)
        self._reset_session()

    @property
    def drive(self):
        return self.core.drive

    @property
    def warnings(self) -> list[str]:
        return self.core.warnings

    def _reset_session(self) -> None:
        self.core.reset()
        self.unwrap = {i: W.Unwrapper() for i in self.ids}
        self._cmd: tuple[float, float, float] | None = None  # (vx, yaw, 到期時間)
        self._odom_t: float | None = None
        self._estops = 0
        self._idle_since: float | None = None
        self._stop_why = "stop"
        self.owner: dict | None = None  # {source, since, until}；until 之後沒有擁有者
        self.preempted_count = 0
        self.last_preempted: dict | None = None

    # ------------------------------------------------------------ 指令
    def set_low_voltage_stop_v(self, v: float) -> float:
        self.low_v_stop_v = min(max(float(v), LOW_V_RANGE_V[0]), LOW_V_RANGE_V[1])
        return self.low_v_stop_v

    def _low_v_hold(self, now: float, source: str | None = None) -> float | None:
        """保留期到什麼時候。驅動舵機低電壓擋所有來源；Pi 欠壓只擋任務（source 是 None 時兩種都看）。"""
        ends = [self._low_v_hold_until, None if source == "operator" else self._pi_v_hold_until]
        ends = [e for e in ends if e is not None and now < e]
        return max(ends) if ends else None

    def _low_v_held(self, now: float, source: str) -> dict | None:
        """低電壓停車後的保留期：不能出發，回 `low_voltage`（導航以這個原因結束任務）。"""
        until = self._low_v_hold(now, source)
        if until is None:
            return None
        return {"ok": False, "reason": "low_voltage", "retry_after_s": round(until - now, 1),
                "error": f"行駛中電壓過低停車，{until - now:.0f} s 內不能再出發"
                         + (f"（{self.low_v_trip['why']}）" if self.low_v_trip else ""),
                "low_voltage": self.low_v_view(now)}

    def low_v_view(self, now: float) -> dict:
        until = self._low_v_hold(now)
        hold = None if until is None else until - now
        return {"stop_v": self.low_v_stop_v, "confirm": LOW_V_CONFIRM, "hold_s": LOW_V_HOLD_S,
                "consecutive": self._low_n, "hold_remaining_s": None if not hold else round(hold, 1),
                "last_trip": self.low_v_trip,
                "pi": {"throttled": self.pi_throttled, "monitored": self.pi_throttled is not None,
                       "unmonitored_s": round(self.pi_unmonitored_s, 1)}}

    def start_blocked(self, now: float, source: str) -> str | None:
        """現在送 `start` 會因為低電壓保留期或航向被拒絕的代碼；沒有就 None。只看快取，不碰匯流排、不改狀態（說明用）。
        傾角看 `tilt_problem`；匯流排與校正要真的 `start` 才知道。"""
        if self._low_v_hold(now, source) is not None:
            return "low_voltage"
        heading = self.core.heading_problem(now)
        return None if heading is None else heading[0]

    def tilt_problem(self, now: float, source: str) -> tuple[str, str] | None:
        """傾角不讓這個來源開車的原因 (代碼, 給人看的話)。傾斜擋所有來源；讀不到只擋任務（旁邊不一定有人）。"""
        if self.tilt_source is None:
            return None
        got = self.tilt_source()
        if self.tilt_latched:
            deg = "讀不到" if got is None else f"{got[0]:.0f}°"
            return "tilt", (f"傾斜停車還沒解除（現在 {deg}）：把車扶正放平，低於 {self.tilt_stop_deg - TILT_CLEAR_MARGIN_DEG:g}° "
                            f"{TILT_CLEAR_S:g} 秒、而且停車滿 {TILT_HOLD_S:g} 秒才能再開")
        if got is None:
            return None if source == "operator" else ("tilt_unknown", "讀不到傾角，任務不出發")
        if got[0] >= self.tilt_stop_deg:
            return "tilt", f"車身傾斜 {got[0]:.0f}°（門檻 {self.tilt_stop_deg:g}°），不能開車"
        return None

    def _tilt_held(self, now: float, source: str) -> dict | None:
        if self.state == "ready":  # 正在開：由 _watch_tilt 照持續時間判斷，單筆超過不能擋掉下一筆指令
            return None
        bad = self.tilt_problem(now, source)
        return None if bad is None else {"ok": False, "reason": bad[0], "error": bad[1], "tilt": self.tilt_view(now)}

    def tilt_view(self, now: float) -> dict:
        got = self.tilt_source() if self.tilt_source is not None else None
        return {"deg": None if got is None else round(got[0], 1), "monitored": got is not None,
                "stop_deg": self.tilt_stop_deg, "clear_deg": self.tilt_stop_deg - TILT_CLEAR_MARGIN_DEG,
                "latched": self.tilt_latched, "last_trip": self.tilt_trip,
                "unmonitored_s": round(self.tilt_unmonitored_s, 1)}

    def start(self, now: float, source: str = DEFAULT_SOURCE) -> dict:
        if (err := self._check_source(source)) is not None:
            return {"ok": False, "reason": "invalid", "error": err}
        if (held := self._low_v_held(now, source)) is not None:
            return held
        if (held := self._tilt_held(now, source)) is not None:
            return held
        if (pre := self._outranked(source, now)) is not None:
            # 人在開車，或人剛按停止（STOP_HOLD_S 保留期）：導航不能重新開扭力
            return pre
        if self.state == "ready":  # 導航每個任務開始都送一次：已經可以開就照實說，不當錯誤（ADR-0028 §2.2）
            return {"ok": True, "state": self.state, "already": True, "owner": self.owner_view(now)}
        if self.state == "stopping":
            return {"ok": False, "error": f"履帶已經在 {self.state} 狀態"}
        got = self.io()
        if got is None:
            return {"ok": False, "error": "duckd 沒有接手匯流排（先 duckd-ctl engage），或沒有設定履帶驅動"}
        lock, bus = got
        try:
            with lock:
                why = self.core.probe(bus)
                if why:
                    return {"ok": False, "error": why}
                self.core.torque_on(bus, now)
        except TrackCoreError as exc:
            return {"ok": False, "reason": exc.code or "refused", "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            self._torque_off("start 失敗")
            return {"ok": False, "error": f"開始失敗：{exc}"}
        self._reset_session()
        self.fault = []
        self._low_n = 0
        self.state = "ready"
        log.info("履帶開始：ID %s 輪模式、扭力開（讀回確認）", self.ids)
        return {"ok": True, "state": self.state}

    # ------------------------------------------------------------ 擁有權（ADR-0028 §2.3）
    def _active_owner(self, now: float) -> dict | None:
        o = self.owner
        if o is None:
            return None
        t = self.core.turn
        if now < o["until"] or (o.get("turn_id") and t is not None and t.active and t.turn_id == o["turn_id"]):
            return o
        return None

    def owner_view(self, now: float) -> dict | None:
        o = self._active_owner(now)
        if o is None:
            return None
        return {"source": o["source"], "since_s": round(now - o["since"], 3),
                "until_s": round(max(0.0, o["until"] - now), 3), "turn_id": o.get("turn_id"),
                "hold": o.get("hold")}  # "stop"＝停止後的保留期（STOP_HOLD_S），沒有在開車

    def _preempted(self, source: str, now: float) -> dict:
        o = self._active_owner(now)
        self.last_preempted = {"source": source, "by": o["source"] if o else None, "t": round(now, 3)}
        self.preempted_count += 1
        return {"ok": False, "reason": "preempted", "owner": self.owner_view(now),
                "error": f"{o['source'] if o else '?'} 正在開車（優先序比 {source} 高），這筆指令沒有效果"}

    def _outranked(self, source: str, now: float) -> dict | None:
        """有比 source 優先的擁有者（包括停止後的保留期）：回 preempted（會記一次），否則 None。"""
        o = self._active_owner(now)
        if o is not None and SOURCES[o["source"]] > SOURCES[source]:
            return self._preempted(source, now)
        return None

    def _check_source(self, source) -> str | None:
        return None if source in SOURCES else f"source 要是 {'／'.join(SOURCES)}（沒帶當 {DEFAULT_SOURCE}）"

    def _claim(self, source: str, now: float, until: float, turn_id: str | None = None) -> dict | None:
        """取得或延長開車擁有權。低優先來源碰到高優先的擁有者：回 preempted（呼叫端照回，不動車）。
        高優先來源接手低優先的：低優先的轉向以 preempted 結束（車身指令直接被新指令取代）。"""
        o = self._active_owner(now)
        if o is not None and SOURCES[o["source"]] > SOURCES[source]:
            return self._preempted(source, now)
        if o is not None and o["source"] != source:
            t = self.core.turn
            if t is not None and t.active and o.get("turn_id") == t.turn_id:
                self.core.stop_command(now, "preempted")
            log.info("履帶擁有權：%s 接手 %s", source, o["source"])
        since = o["since"] if o is not None and o["source"] == source else now
        self.owner = {"source": source, "since": since, "until": until, "turn_id": turn_id}
        return None

    def command(self, vx: float, vy: float, yaw_rate: float, duration_s: float, now: float,
                source: str = DEFAULT_SOURCE) -> dict:
        if (err := self._check_source(source)) is not None:
            return {"ok": False, "reason": "invalid", "error": err}
        vals = (vx, vy, yaw_rate, duration_s)
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in vals):
            return {"ok": False, "reason": "invalid", "error": "vx、vy、yaw_rate、duration_s 要是數字"}
        if vy != 0:
            return {"ok": False, "reason": "unsupported", "error": "履帶不能側移：vy 不支援（只能 vx、yaw_rate）"}
        if not 0 < duration_s <= COMMAND_MAX_S:
            return {"ok": False, "reason": "invalid", "error": f"duration_s 要在 0～{COMMAND_MAX_S:g} 秒"}
        if (held := self._low_v_held(now, source)) is not None:
            return held
        if (held := self._tilt_held(now, source)) is not None:
            return held
        if (pre := self._outranked(source, now)) is not None:  # 先看擁有權：人停的時候導航看得到 preempted，不只是 not_ready
            return pre
        if self.state != "ready":
            return {"ok": False, "reason": "not_ready", "error": f"履帶是 {self.state}（先 drive-start）" +
                    (f"；停車原因：{'；'.join(self.fault)}" if self.fault else "")}
        if (pre := self._claim(source, now, now + float(duration_s) + LEASE_GRACE_S)) is not None:
            return pre
        try:
            info = self.core.command_body(float(vx), float(yaw_rate), now)
        except TrackCoreError as exc:
            return {"ok": False, "reason": exc.code or "refused", "error": str(exc)}
        self._cmd = (float(vx), float(yaw_rate), now + float(duration_s))
        # yaw 是車身真的轉速：下一圈由內迴路（有航向來源時）換成給運動學的轉速，這裡還不知道兩邊履帶速度
        return {"ok": True, "max_track_speed": round(self.cfg.max_track_speed, 3),
                "clamped": info["yaw_clamped"], "owner": self.owner_view(now), **info}

    def turn(self, deg, turn_id, duration_s, max_yaw, now: float, source: str = DEFAULT_SOURCE) -> dict:
        """轉到角度（ADR-0027 §2.5）：新的 turn_id＝開始，同一個＝心跳。要先 drive-start（ready）。
        擁有權：轉向進行中一直屬於發起的來源；心跳也要帶同一個 source。"""
        if (err := self._check_source(source)) is not None:
            return {"ok": False, "reason": "invalid", "error": err}
        if not isinstance(turn_id, str) or not turn_id or len(turn_id) > 64:
            return {"ok": False, "reason": "invalid", "error": "turn_id 要是 1～64 字的字串"}
        nums = (deg, duration_s) + (() if max_yaw is None else (max_yaw,))
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in nums):
            return {"ok": False, "reason": "invalid", "error": "deg、duration、max_yaw 要是數字"}
        t = self.core.turn
        heartbeat = t is not None and t.turn_id == turn_id
        if not heartbeat and (held := self._low_v_held(now, source)) is not None:
            return held
        if not heartbeat and (held := self._tilt_held(now, source)) is not None:
            return held
        if not heartbeat and (pre := self._outranked(source, now)) is not None:
            return pre
        if not heartbeat and self.state != "ready":
            return {"ok": False, "reason": "not_ready", "error": f"履帶是 {self.state}（先 drive-start）" +
                    (f"；停車原因：{'；'.join(self.fault)}" if self.fault else "")}
        if heartbeat and (not t.active or self.owner is None or self.owner.get("turn_id") != turn_id):
            # 已經結束（包括被別的來源接手，結果 preempted）：只回結果，心跳不能把它搶回來或重新開始
            return {"ok": True, "turn": t.snapshot(), "owner": self.owner_view(now)}
        if (pre := self._claim(source, now, now + float(duration_s) + LEASE_GRACE_S, turn_id=turn_id)) is not None:
            return pre
        try:
            snap = self.core.turn_to(float(deg), turn_id, now, duration_s=float(duration_s),
                                     max_yaw=None if max_yaw is None else float(max_yaw))
        except TrackCoreError as exc:
            return {"ok": False, "reason": exc.code or "refused", "error": str(exc)}
        if not heartbeat:
            self._cmd = None
            self._idle_since = None
        return {"ok": True, "turn": snap, "owner": self.owner_view(now)}

    def stop(self, now: float, why: str = "stop", source: str = DEFAULT_SOURCE) -> dict:
        """一般停止：照減速斜坡停下，停穩後關扭力。
        低優先來源（導航）在高優先來源（人）開車時送的停止沒有效果，回 preempted：導航結束任務時不會把人的操作停掉。
        人的停止一律有效。緊急停止（estop）不看來源。"""
        if (err := self._check_source(source)) is not None:
            return {"ok": False, "reason": "invalid", "error": err}
        o = self._active_owner(now)
        if o is not None and SOURCES[o["source"]] > SOURCES[source]:
            if o.get("hold") == "stop":  # 人已經停了：導航收尾送的停止照樣成功（不動保留期，車本來就在停）
                return {"ok": True, "state": self.state, "owner": self.owner_view(now)}
            return self._preempted(source, now)
        # 高優先來源停車：擁有權留在它身上一段時間（STOP_HOLD_S），低優先來源不能馬上重新 start 繼續開
        self.owner = ({"source": source, "since": now, "until": now + STOP_HOLD_S, "turn_id": None, "hold": "stop"}
                      if SOURCES[source] == max(SOURCES.values()) else None)
        self.last_stop = {"source": source, "why": why, "t": round(now, 3)}
        self._cmd = None
        if self.state == "ready":
            self.core.stop_command(now)
            self.state = "stopping"
            self._stop_why = why
        return {"ok": True, "state": self.state}

    def estop(self, reason: str, now: float) -> None:
        """緊急停止：照減速斜坡停下並鎖住；斜坡途中再一次就直接關扭力（滑行）。不看來源、不看擁有權。"""
        self._cmd = None
        self.owner = None
        self.last_stop = {"source": None, "why": f"estop: {reason}", "t": round(now, 3)}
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
        self._watch_tilt(now)
        if self.state == "off":
            self._pi_gap_t = None
            self.core.idle(now)  # 扭力關著也要讀航向、靜止時估零偏（開機後第一次出發要等這個）
            return
        self._watch_pi_gap(now)
        if not self.core.due(now):
            return
        got = self.io()
        if got is None:  # 匯流排沒了（不該發生：放開前會先 halt_now）
            self.fault.append("匯流排不在 duckd 手上")
            self.state = "off"
            return
        lock, bus = got
        if self._cmd is not None and self.state == "ready":
            vx, yaw, until = self._cmd
            if now < until:
                try:
                    self.core.command_body(vx, yaw, now)  # 指令期限（0.5 s deadman）從這一圈重算
                except TrackCoreError as exc:  # 例如這一圈已經鎖住：不再送，照斜坡停
                    self._cmd = None
                    log.warning("履帶指令停送：%s", exc)
            else:
                self._cmd = None
                self.core.stop_command(now)
        with lock:
            res = self.core.cycle(bus, now)
        if res.out.left_mps or res.out.right_mps:
            self.last_motion_t = now
        for ev in res.outlier_events:  # 單筆離群（不停車）：記下來，之後判斷是不是某顆的硬體問題
            log.warning("履帶離群讀值：%s", ev.describe())
        if res.tripped:
            self.fault.extend(r for r in res.tripped if r not in self.fault)
            self._cmd = None
            self.state = "stopping"
            self._stop_why = "safety"
            log.warning("履帶安全停車：%s", "；".join(res.tripped))
        elif self.state == "ready" and res.slow_read:
            self._check_low_voltage(now)
        if self.state == "ready":
            self._check_pi_power(now)
        if res.write_error:
            self.fault.append(res.write_error)
            if res.torque_off_error:  # 例如 USB 被拔掉：寫不進去、也關不掉，只能切電
                self.fault.append(res.torque_off_error)
                log.error("履帶%s；%s", res.write_error, res.torque_off_error)
            self._torque_off("寫速度失敗")
            return
        pos = self.core.fast_positions()
        if pos is not None:
            d = {}
            for sid in self.ids:
                u = self.unwrap[sid]
                u.update(pos[sid])
                d[sid] = u.last_delta
            rate = self.core.rate_avg if self.core.heading is not None else None
            dt = None if self._odom_t is None else now - self._odom_t
            if rate is not None and dt is not None and 0 < dt <= 0.5:
                self.odom.update(d[self.left_id], d[self.right_id], rate, dt)  # 轉角用陀螺儀（ADR-0027 §2.3）
            else:
                self.odom.update(d[self.left_id], d[self.right_id])
            self._odom_t = now
        out = res.out
        self.last = {"t": round(now, 3), "cmd": [round(out.cmd_vx, 3), round(out.cmd_yaw, 3)],
                     "tracks_mps": [round(out.left_mps, 3), round(out.right_mps, 3)],
                     "steps": [round(out.left_steps), round(out.right_steps)], "clamped": out.clamped, "deadman": out.deadman}
        if self.state == "stopping" and out.stopped:
            self._torque_off(self._stop_why, now)
        elif self.state == "ready":
            turning = self.core.turn is not None and self.core.turn.active
            if out.stopped and self._cmd is None and not turning:
                self._idle_since = now if self._idle_since is None else self._idle_since
                if now - self._idle_since >= READY_IDLE_S:
                    self._torque_off(f"停著超過 {READY_IDLE_S:g} s 沒有指令")
            else:
                self._idle_since = None

    # ------------------------------------------------------------ 內部
    def _check_low_voltage(self, now: float) -> None:
        rows = [(sid, t.voltage_v) for sid, t in self.core.telemetry.items() if t is not None]
        if len(rows) != len(self.ids):
            return  # 讀不到（安全監看另外管連續讀取失敗）：不算低、也不歸零
        low = [(sid, v) for sid, v in rows if v < self.low_v_stop_v]
        self._low_n = self._low_n + 1 if low else 0
        if self._low_n < LOW_V_CONFIRM:
            return
        readings = [{"id": sid, "voltage": round(v, 2)} for sid, v in rows]
        why = (f"low_voltage：驅動舵機電壓連續 {self._low_n} 筆低於 {self.low_v_stop_v:g} V（"
               + "、".join(f"ID {sid} {v:.1f} V" for sid, v in low) + "）")
        self.low_v_trip = {"t": round(now, 3), "kind": "drive_servo", "threshold_v": self.low_v_stop_v,
                           "consecutive": self._low_n, "readings": readings, "why": why}
        self._low_v_hold_until = now + LOW_V_HOLD_S
        self._low_n = 0
        self._low_v_stop(now, why)

    def _watch_pi_gap(self, now: float) -> None:
        """行駛中讀不到 Pi 供電旗標：不停車，但要記下來，免得「沒停」被讀成「沒欠壓」。"""
        if self.pi_throttled is not None:
            if self._pi_gap_t is not None:
                log.warning("Pi 供電：又讀得到了（行駛中累計 %.1f s 沒有監看）", self.pi_unmonitored_s)
                self._pi_gap_t = None
            return
        if self._pi_gap_t is None:
            log.warning("Pi 供電：不知道（讀不到旗標），行駛中沒有欠壓監看；不停車")
        else:
            self.pi_unmonitored_s += max(0.0, now - self._pi_gap_t)
        self._pi_gap_t = now

    def _check_pi_power(self, now: float) -> None:
        """任務（導航、用說的移動）行駛中 Pi 欠壓就停車：和出發前有欠壓就拒絕同一個方向（整合線 2026-12-24 的決定，使用者還沒表示意見）。

        一次就停、不等第二筆：旗標每秒才讀一次，Pi 若因欠壓重開機，履帶就沒有人管。人自己在開（operator）時不停，
        只看得到旗標。不知道（None）也不停：那是讀取失敗，不是欠壓；驅動舵機的低電壓停車照常在看。"""
        v = self.pi_throttled
        if v is None or not v & 0x1:
            return
        o = self.owner_view(now)
        if o is None or o["source"] == "operator":
            return
        why = f"low_voltage：Pi 供電不足（throttled=0x{v:x}）"
        self.low_v_trip = {"t": round(now, 3), "kind": "pi_under_voltage", "threshold_v": None, "consecutive": 1,
                           "readings": [], "why": why}
        self._pi_v_hold_until = now + LOW_V_HOLD_S
        self._low_v_stop(now, why)

    def _watch_tilt(self, now: float) -> None:
        """傾角保護，每圈看一次快取（不碰 I2C）。扭力關著也要看，才知道扶正了沒有。"""
        if self.tilt_source is None:
            return
        dt = 0.0 if self._tilt_step_t is None else max(0.0, now - self._tilt_step_t)
        self._tilt_step_t = now
        got = self.tilt_source()
        if got is None:
            self._tilt_over_t = self._tilt_level_t = None
            if self.state == "off":
                self._tilt_lost_t = None
                return
            if self._tilt_lost_t is None:
                self._tilt_lost_t = now
                log.warning("傾角：不知道（重力讀不到或不合理），行駛中沒有傾角保護")
            else:
                self.tilt_unmonitored_s += dt
            o = self.owner_view(now)
            if (self.state == "ready" and now - self._tilt_lost_t >= TILT_LOST_S
                    and o is not None and o["source"] != "operator"):
                why = "tilt_unknown：讀不到傾角，任務停車"
                self.tilt_trip = {"t": round(now, 3), "kind": "tilt_unknown", "tilt_deg": None,
                                  "threshold_deg": self.tilt_stop_deg, "why": why}
                self._protect_stop(now, why, "tilt_unknown")
            return
        self._tilt_lost_t = None
        if got == self._tilt:
            return  # 同一筆讀值：不重複算
        self._tilt = got
        deg, t = got
        if self.tilt_latched:
            if deg >= self.tilt_stop_deg - TILT_CLEAR_MARGIN_DEG:
                self._tilt_level_t = None
            elif self._tilt_level_t is None:
                self._tilt_level_t = t
            elif t - self._tilt_level_t >= TILT_CLEAR_S and now - self.tilt_trip["t"] >= TILT_HOLD_S:
                self.tilt_latched, self._tilt_level_t, self._tilt_over_t = False, None, None
                log.warning("傾斜停車解除：傾角 %.1f°，可以再開", deg)
            return
        if deg < self.tilt_stop_deg:
            self._tilt_over_t = None
            return
        if self._tilt_over_t is None:
            self._tilt_over_t = t
        if self.state == "off" or t - self._tilt_over_t < TILT_CONFIRM_S:
            return  # 扭力關著：不用停，出發前會看當下的傾角
        why = f"tilt：車身傾斜 {deg:.0f}°（門檻 {self.tilt_stop_deg:g}°）"
        self.tilt_latched = True
        self._tilt_level_t = None
        self.tilt_trip = {"t": round(now, 3), "kind": "tilt", "tilt_deg": round(deg, 1),
                          "threshold_deg": self.tilt_stop_deg, "why": why}
        if self.state == "ready":  # 已經在停的（人停、低電壓）：不蓋掉原本的原因，只記下來、擋住再出發
            self._protect_stop(now, why, "tilt")

    def _low_v_stop(self, now: float, why: str) -> None:
        self._protect_stop(now, why, "low_voltage")

    def _protect_stop(self, now: float, why: str, cause: str) -> None:
        # 不看來源、不看擁有權：人（搖桿、duckd-ctl）和導航一樣停；擁有權清掉，導航看到的是 cause，不是被人接手
        self.owner = None
        self.last_stop = {"source": None, "why": why, "t": round(now, 3), "cause": cause}
        if why not in self.fault:
            self.fault.append(why)
        self._cmd = None
        self.core.stop_command(now, cause)  # 照減速斜坡停（不直接寫 0）；轉向結果記 cause
        self.state = "stopping"
        self._stop_why = why
        log.warning("履帶保護停車：%s", why)

    def _torque_off(self, why: str, now: float | None = None) -> None:
        got = self.io()
        self.state = "off"
        self._cmd = None
        o = self.owner
        if o is not None and o.get("hold") == "stop":  # 人停的：保留期從停穩關扭力這一刻重算
            if now is not None:
                o["until"] = max(o["until"], now + STOP_HOLD_S)
        else:
            self.owner = None
        t = self.core.turn
        if t is not None and t.active:  # 扭力關了就不會再跑 cycle：轉向在這裡結束
            t.finish("safety" if self.fault else "cancelled", time.monotonic(), why)
        if got is None:
            return
        lock, bus = got
        with lock:
            ok, err = self.core.torque_off(bus)
        self.torque_off = {"why": why, "confirmed": ok, "error": err}
        if ok:
            log.info("履帶扭力關（%s）：%s", why, self.torque_off)
        else:
            log.error("履帶扭力關（%s）沒有讀回確認：%s", why, err)

    def snapshot(self, now: float | None = None) -> dict:
        p = self.odom.pose
        now = time.monotonic() if now is None else now
        return {
            **self.core.status_extras(now),
            "state": self.state,
            "owner": self.owner_view(now),
            "preempted_count": self.preempted_count,
            "last_preempted": self.last_preempted,
            "last_stop": self.last_stop,
            # 行駛中低電壓停車（門檻、連續筆數、保留期、上一次停車的讀值）；導航看 last_trip／last_stop.cause
            "low_voltage": self.low_v_view(now),
            # 傾角保護：現在幾度、有沒有在看、停車後解除了沒有、上一次停車
            "tilt": self.tilt_view(now),
            "ids": {"left": self.left_id, "right": self.right_id},
            "calibration": self.calibration.snapshot(),
            "fault": list(self.fault),
            "warnings": list(self.warnings),
            "last": self.last,
            # 每顆驅動舵機最新讀值（電流、電壓、溫度…，和控制台同一份欄位）；控制台經 duckd 開車時顯示這個
            "wheels": self.core.wheel_rows(),
            "drive": {"cmd_vx": round(self.drive.cmd_vx, 4), "cmd_yaw": round(self.drive.cmd_yaw, 4),
                      "left_mps": round(self.drive.left, 4), "right_mps": round(self.drive.right, 4),
                      "stopped": self.drive.stopped, "estop": self.drive.estop_reason,
                      "deadman": bool(self.core.last_out and self.core.last_out.deadman),
                      "clamped": bool(self.core.last_out and self.core.last_out.clamped)},
            "torque_off": self.torque_off,
            "odometry": {"x_m": round(p.x, 3), "y_m": round(p.y, 3), "theta_rad": round(p.theta, 3),
                         "distance_m": round(p.distance, 3), "left_m": round(self.odom.left_m, 3),
                         "right_m": round(self.odom.right_m, 3), "yaw_source": p.yaw_source, "yaw_reliable": p.yaw_reliable,
                         # 最後一次讀到鏈輪位置、更新里程的時間（duckd 的單調時鐘，和 heading.t 同一個；只拿來算差）。
                         # 讀位置失敗（fast_positions 回 None）那圈不更新，t 就停在上一次；從沒更新過是 null。
                         **odom_time(self._odom_t, now)},
            "limits": {"ready_idle_s": READY_IDLE_S, "max_track_speed_mps": round(self.cfg.max_track_speed, 3),
                       "accel_mps2": self.cfg.accel, "decel_mps2": self.cfg.decel, "deadman_s": self.cfg.deadman_s,
                       "command_max_s": COMMAND_MAX_S, "rate_hz": round(1 / FAST_EVERY_S)},
            "verification": ("unit tests + mock bus + fake gyro only for duckd drive and heading feedback; speed units and this cart's mounting signs "
                             "measured with the bench CLI on hardware (T3, 2026-12-19)"),
        }
