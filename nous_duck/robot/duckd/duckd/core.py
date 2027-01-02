"""duckd 核心：duck-link 訊息處理與每圈的控制。

不做 I/O（WebSocket 在 `link.py`、硬體在身體後端），時間由呼叫端傳入，所以整個流程可以單元測試。
對外四個入口，全部回傳「要送給 Nous 的訊息」清單：

- `on_open(now)`：連上了 → `hello`，加上斷線期間累積的事件（例如 `link_lost`）。
- `on_text(text, now)`：收到一則訊息 → 心跳回聲、`ack`（每個 command 恰好一個）。
- `tick(now)`：50 Hz 控制迴圈的一圈 → 事件、每秒一次 `state`。
- `on_close(now)`：斷線。

duck-link 的指令處理裡**沒有**關扭力、解除緊急停止、接手／釋放硬體；那些只有本機入口
（`engage`、`begin_release`、`local_estop`、`local_clear_estop`）。
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
from collections import OrderedDict, deque
from dataclasses import replace
from pathlib import Path

from . import SOFTWARE
from ._paths import ensure_sibling_packages
from .awake import AwakeSchedule, Glance
from .arbiter import Decision, SafetyArbiter
from .auto_off import ENABLED_KEY as AUTO_OFF_KEY, NOTICE_S as AUTO_OFF_NOTICE_S, VOLT_KEY as AUTO_OFF_VOLT_KEY, AutoOff
from .battery_watch import REST_GAP_S, BatteryNotifier, BatteryWatch
from .body import BodyReading, EngageError
from .gestures import GestureLibrary, GesturePlayer
from .light import LightError
from .projector import DISABLED as PROJECTOR_DISABLED, why_text as projector_why
from .moves import MoveCompileError, compile_move
from .limits import HEAD_JOINTS, REST_POSE_DEFAULT, rest_range
from .posture import PostureMotion
from .presence import CONVERSATION_STATES, EXPRESSION, PresenceState, head_target
from .protocol import PROTOCOL_VERSION, Protocol
from .track import SoundTrackConfig, SoundTracker
from .tracks import LOW_V_RANGE_V, LOW_V_STOP_DEFAULT_V
from .voice_mission import START_MIN_V as NAV_START_MIN_V, VoiceMissions, ack_reason
from .dock_plug import DockPlug
from .festive_eyes import FestiveEyes
from .places import Places
from .voice_move import SPEED_KEY, START_MIN_V as VOICE_START_MIN_V, VoiceMoves
from .volt_limits import DRIVE_STOP_KEY, NAV_START_KEY, REFUSE_KEY, VOICE_START_KEY, VoltLimits, volts as volts_in
from .voice_photo import VoicePhotos

ensure_sibling_packages()
try:
    from servo_console.body_profile import BodyProfile  # noqa: E402  duckd、控制台、步態 host 共用的機體設定
except ImportError as exc:  # 模擬身體也需要：機體設定決定哪些指令可用
    raise ImportError(
        f"duckd 找不到 servo_console.body_profile（{exc}）。repo 裡要有 nous_duck/robot/servo_console；"
        "Pi 上要用 deploy_duckd.sh 部署（會複製到 ~/duck/duckd/servo_console）"
    ) from exc

log = logging.getLogger("duckd.core")

STATE_PERIOD_S = 1.0
DEDUPE_SIZE = 256
RELEASE_TIMEOUT_S = 8.0
#: 「對話時讓頭出力」（ADR-0014 補充 §A）：對話結束（presence 回到 idle 等）多久後放開頭部。
AUTO_RELEASE_IDLE_S = 120.0
#: 設定頁「沒有對話多久後頭放到休息姿勢」（分鐘，總時間）：前 AUTO_RELEASE_IDLE_S 秒是「出力中、等下一句」，
#: 其餘是「停放」（扭力保持、duckd 監看）。總時間比 AUTO_RELEASE_IDLE_S 短時，到時間就放開，停放後下一圈就放到休息姿勢。
REST_AFTER_MIN_RANGE = (1.0, 60.0)
#: 喚醒後等人開口的秒數（設定頁 audio.wake_silence_s；用 hello.wake_silence_s 告訴 Nous，真正計時的是 Nous）
WAKE_SILENCE_DEFAULT_S = 10
WAKE_SILENCE_RANGE_S = (10, 60)
#: 記憶的開關（設定頁 memory.use／memory.write；用 hello.memory 告訴 Nous，真正執行的是 Nous，記憶不在鴨子上）
MEMORY_KEYS = {"memory.use": "use", "memory.write": "write"}
#: Nous 回報的 hello.memory.status → 為什麼現在不能用（ready 以外）。不認得的值當成不能用。
MEMORY_STATUS_WHY = {
    "no_layer": "這個 Nous 還沒有記憶功能",
    "route_off": "Nous 的設定把鴨子的記憶關掉了（NOUS_DUCK_MEMORY=off）",
    "not_setup": "Nous 的記憶還沒設定",
    "disabled": "Nous 的記憶總開關關著，要在 Mac 的記憶管理打開",
    "no_account": "Nous 還沒登入語音用的帳號",
    "no_consent": "現在登入的帳號還沒同意用記憶，要在 Mac 的記憶管理允許",
    "route_disabled": "Nous 現在用的語音路徑沒有開放記憶",
    "unavailable": "Nous 打不開記憶檔或金鑰",
}
#: 快沒電時眼睛插播 low_battery（2026-12-05，ADR-0012 補充）：每次顯示幾秒、多久插一次
BATTERY_ALERT_SHOW_S = 5.0
BATTERY_ALERT_EVERY_S = {"warn": 60.0, "critical": 20.0}
#: 這些對話狀態不插播：預警（warn）整段對話都不插；低電壓（critical）只在 thinking 時插，不打斷喚醒、聆聽與說話
BATTERY_ALERT_QUIET = {"warn": ("wake", "listening", "thinking", "speaking"), "critical": ("wake", "listening", "speaking")}
#: 自動接手失敗（匯流排被占、緊急停止、低電壓…）後，多久才再試。
AUTO_RETRY_S = 30.0


#: 匯流排借出期間 duckd 暫停的判斷（拿不到舵機回讀）。跌倒判斷要 IMU，duckd 本來就還沒讀 IMU（capabilities.imu），不在這裡
LEND_PAUSED_CHECKS = (
    "舵機過熱（溫度回讀）",
    "低電壓（舵機匯流排電壓回讀）",
    "舵機讀不到／通訊中斷",
)


def _pid_alive(pid: int) -> bool:
    import os  # noqa: PLC0415

    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError, ValueError):
        return True
    return True
TRACK_FRESH_S = 0.5  # 觀測超過這麼久就不拿來用
TRACK_LOST_S = 2.0  # 這麼久沒有觀測 → tracking_lost
CAMERA_STATUS_FRESH_S = 3.0  # 鏡頭狀態（感知每秒一次）超過這麼久沒收到 → 當作鏡頭沒開
TRACK_GAIN = 0.6
WAKE_FRESH_S = 2.0  # 喚醒放超過這麼久就不轉給 Nous（控制迴圈卡住時不補送舊的）
WAKE_BEARING_FRESH_S = 2.0  # 補方位時，聲音方位最多可以多舊
WAKE_LOCAL_HOLD_S = 8.0  # Nous 沒有接手 presence 時，本機設的 wake 最多維持這麼久（同喚醒服務的退路時間）
#: look 到位後至少停留這麼久，期間對話小動作、轉向說話的人、說話點頭都不接手頭部（2026-11-29 診斷：
#: Nous 送的 ttl 只有「到位時間＋1 秒」，Nous 一開口回話 presence 就變，頭被拉回正面）
LOOK_HOLD_DEFAULT_S = 10.0  # 設定 head.look_hold_s（使用者 12-24：停 10 秒，期間不跟著說話的人轉）
LOOK_HOLD_RANGE_S = (3.0, 60.0)
#: 放開後保持扭力的「停放」（ADR-0014 §G）：duckd 繼續讀頭部 4 顆的電壓與溫度；沒有對話這麼久就放到休息姿勢、關扭力
PARK_IDLE_S = 600.0
REST_SPEED = math.radians(15.0)  # 放到休息姿勢的速度（比一般的 30°/s 慢）
TALK_NECK_DEFAULT_DEG = -16.0  # 坐下3 的脖子（2026-12-04 使用者選的參考姿勢）
RISE_SPEED = math.radians(15.0)  # 叫醒時從休息姿勢抬到對話姿勢的速度（和放下去一樣慢；ADR-0014 補充 §H）
#: 匯流排讀取失敗時要寫進 log 的電壓歷史：每 0.5 s 一筆，留約 10 s
BUS_VOLT_EVERY_S = 0.5
BUS_VOLT_HISTORY = 20
RISE_MIN = math.radians(3.0)  # 離對話姿勢不到這麼多就不另外抬
RISE_TOL = math.radians(6.0)  # 回讀和目標差這麼多以內算抬到了
RISE_EXTRA_S = 3.0  # 最多等「距離／速度＋這麼多秒」；到時沒抬到就放棄：放回休息姿勢、關扭力
RISE_HOLD_MAX_S = 60.0  # 本機 rise 的 hold_s 上限（ADR-0030：控制台任務期間每 20 s 續一次）
#: 看路請求（ADR-0029 §2.1、ADR-0030；A 線 PR 5）：導航想前進時每 0.5 s 送一次 `head-look`，有效 ≤ 1 s（deadman）。
#: 看路姿勢只在這裡定（請求不帶角度）：脖子、左右、側傾 0，只低頭。左右固定 0：12-19 head_yaw 往左轉時眼睛螢幕花過。
NAV_LOOK_TTL_MAX_S = 1.0
#: 任務中停車抬頭看（找標籤、看門口）的固定姿勢（度；整合線 2026-12-25）。**名目值，沒有實機量測**；照頭部範圍夾。
#: 和使用者設定的對話姿勢無關：對話姿勢可以調低，低了就看不到牆上的標籤
#: 左右、側傾固定 0：不寫的話，頭會停在東張西望或轉向說話的人時的角度（2026-12-25 實機：停車看標籤時左右留在 2.2°、3.4°）
LOOK_UP_POSE_DEG = {"neck_pitch": 5.0, "head_pitch": 17.0, "head_yaw": 0.0, "head_roll": 0.0}
#: 座前對位看充電座上的矮標籤（中心離地約 0.34 m）：接近平視、略低（整合線 2026-12-25）。**名目值，沒有實機量測**；照頭部範圍夾
DOCK_LOOK_POSE_DEG = {"neck_pitch": 0.0, "head_pitch": -10.0, "head_yaw": 0.0, "head_roll": 0.0}
#: 導航可以要的固定姿勢（`head-look` 的 `pose`）。停留、時限、不抬的規則都一樣，只有角度不同
TASK_POSES_DEG = {"look_up": LOOK_UP_POSE_DEG, "dock_look": DOCK_LOOK_POSE_DEG}
#: 導航每 0.5 s 重送一次抬頭看的請求；這麼久沒再收到（導航當掉）就回對話姿勢
LOOK_UP_HOLD_S = 5.0
#: 一直重送也最多抬這麼久（導航自己看一次最多 8 s；暫定）。導航低頭、任務結束，或停送超過 LOOK_UP_HOLD_S 之後重新算
LOOK_UP_MAX_S = 60.0
#: 醒著時段在充電座上整天抬頭（ADR-0031，草案）的保護。安全門檻不上設定頁（ADR-0019 §2.6）；數值都是暫定，待實機量。
AWAKE_TEMP_REST_C = 55  # 頭部任一顆 ≥ 這個溫度：放到休息姿勢
AWAKE_TEMP_RESUME_C = 45  # 降到這個溫度以下才再抬（遲滯）
AWAKE_TEMP_COOL_S = 15 * 60.0  # 頭放鬆後匯流排關著、讀不到溫度：過熱休息至少這麼久才再試；再接手時仍 > 45 °C 就再休息
#: 休息時段的本機強制（ADR-0031 §2.11，使用者 2026-12-21 第 7 題「照建議」，整合線轉述）：
#: 只有本機喚醒詞開始的對話才讓頭出力；presence 離開對話狀態超過這麼久，這段對話就算結束（同 ADR-0032 的尾巴，暫定）
LOCAL_CONV_TAIL_S = 30.0
#: Nous 的這些頭部指令在休息時段、不是本機喚醒開始的對話裡，照頭沒出力時的方式拒絕
REST_GUARDED_ACTIONS = ("look", "gesture", "track")
#: 拍照的請求還沒有結果時不收（頭要停著，ADR-0039）
PHOTO_HELD_ACTIONS = ("look", "gesture", "track")
ACTIVE_STATES = ("wake", "listening", "thinking", "speaking", "working")  # 算「對話還在」的 presence 狀態
NAV_LOOK_HEAD_PITCH_DEFAULT_DEG = -38.0  # 暫定（ADR-0029 §2.1；鏡頭實際俯角待實機量）
NAV_LOOK_HEAD_PITCH_RANGE_DEG = (-45.0, 0.0)
NAV_LOOK_TOL = math.radians(5.0)  # 到位容差（重力下垂，暫定 ±5°，待實機量；容差只在這裡定）
#: 抬到對話姿勢途中被斷線判定打斷、頭還低著（使用者 2026-12-25：「抬頭被中斷就自動再抬一次」）：隔多久再抬、最多幾次（都是暫定，沒有量測）
RISE_AGAIN_GAP_S, RISE_AGAIN_MAX = 10.0, 3
#: 時間到了但還不能抬（欠壓、頭有別的用途、履帶在動…）最多再等多久；過了就不抬，免得很久以後突然抬頭（暫定）
RISE_AGAIN_WAIT_S = 60.0
#: 判斷卡住時，讀回對得上的時間只抵掉這個比例：讀回在容差上下跳時也會累積到，不會一直出力（**暫定**，沒有實測依據）
RISE_OFF_DECAY = 0.2
RISE_RETRY_S = 120.0  # 抬不起來之後，這麼久之內不再自動接手（不在對話中一直抬、一直失敗）
REST_TIMEOUT_S = 10.0  # 放到休息姿勢最多等這麼久（systemd 的 TimeoutStopSec 是 15 s）
MISSION_ACTIONS = ("where", "places", "go_to", "find_person", "return_home", "follow_me", "wait_here")


_NAME = re.compile(r"^[a-z0-9_]{1,48}$")

#: 指令處理延後 ack（語音任務的背景檢查）
DEFER = object()


class Duckd:
    def __init__(
        self,
        protocol: Protocol,
        body,
        arbiter: SafetyArbiter,
        library: GestureLibrary,
        *,
        eyes=None,
        percept=None,
        voice=None,
        duck_id: str = "duck1",
        hardware_profile: str = "stock_head_direct_hold",
        allow_unverified_gestures: bool = False,
        head_reason: str = "direct head control; full range not verified on hardware",
        sound_track: SoundTrackConfig | None = None,
    ):
        self.protocol = protocol
        self.body = body
        self.arbiter = arbiter
        self.library = library
        self.eyes = eyes
        self.festive = FestiveEyes()  # 節日前兩天起，待機時不定時插播節慶圖示
        self.percept = percept
        self.voice = voice  # 把 presence 送回喚醒服務（voice_out.PresenceRelay）；None＝不送
        self.duck_id = duck_id
        self.hardware_profile = hardware_profile
        #: 機體設定（servo_console.body_profile）：雙足或拆腿版。__main__ 依設定檔／命令列換掉
        self.body_profile = BodyProfile()
        self.allow_unverified_gestures = allow_unverified_gestures
        self.head_reason = head_reason
        self.tracking_reason = {"sound": "XVF3800 DOA, head yaw only; accuracy not characterised"}
        self.lock = threading.RLock()
        self.connected = False
        self.peer: dict | None = None
        self.player = GesturePlayer()
        self.presence = PresenceState()
        self.presence_motion = False
        #: 閒置小動作被什麼叫停："stop"、"manual"（手動接手，頭留在原地）到下次 presence 改變或
        #: 自動接手為止；"link_lost" 到連回來為止。None＝沒有
        self._idle_halt: str | None = None
        #: 頭部優先順序（ADR-0014 補充 §F）：look／具名動作的停留期間，presence 不接手。
        #: {"kind": "look"|"gesture", "until": 時間, "request_id": …}；None＝沒有
        self.head_hold: dict | None = None
        #: 具名動作（語音動作對應表，moves.json）；__main__ 有 --settings-dir 時設成 moves.MovesSource
        self.moves = None
        #: 語音辨識詞（用說的改設定與叫表情，ADR-0021）；__main__ 有 --settings-dir 時設成 voice_in.VoicePhrases
        self.voice_phrases = None
        #: 本機試播（duckd-ctl try_move，設定頁用）：{"play_id","state","reason","step", ...}；最後一次的留著給 status 看
        self.try_play: dict | None = None
        self._try_n = 0
        self._play_local = False  # 目前在播的是本機試播：不需要 Nous 的租約
        self._hello_sig = None
        self._hello_check_at = -math.inf
        self.hello_resends = 0
        self._local_wake_until: float | None = None  # 本機因喚醒詞設的 wake，等 Nous 接手；到期回 idle
        self.wake_stats = {"received": 0, "forwarded": 0, "dropped_no_link": 0, "dropped_stale": 0}
        #: 鴨子設定（ADR-0019）給的功能開關與幅度；沒有設定來源時就是這些內建預設
        self.features = {"track_sound": True,
                         # 使用者 2026-12-24「當鴨子在家充電時，忽略背後聲音！」
                         "ignore_behind_docked": True,
                         "gestures": True, "presence_head_motion": True, "speaking_bob": True,
                         # 對話時讓頭出力（ADR-0014 補充 §A）：預設關；關著時 duckd 只有本機 engage 才會接手頭部
                         "head_auto_engage": False,
                         # 醒著時段（ADR-0031，使用者 2026-12-21「可以，直接做」）：醒著閒置時頭在對話姿勢＋東張西望；
                         # 在充電座上（確認在充電）整天抬頭。休息時段照舊。要「對話時讓頭出力」也開著才會自己出力
                         "awake_head_up": True,
                         # 快沒電時眼睛警示（2026-12-05）：預設開；音效照表情音效的規則（ADR-0024），那邊預設關
                         "low_battery_alert": True,
                         # 用說的短距離移動（ADR-0034）：使用者 2026-12-24 決定預設開。沒有防撞、行駛噪音下停止句的
                         # 漏聽率沒量過；鴨子放在桌上時要先在設定頁關掉
                         "voice_move": True}
        self.battery = BatteryWatch()
        self.volts = VoltLimits(VOICE_START_MIN_V, NAV_START_MIN_V)  # 設定頁可調的電壓門檻
        self._drive_stop_unused: float | None = None  # 沒有履帶時收到的行駛停車電壓：照樣回報，但寫明沒有效果
        self.battery_notifier = BatteryNotifier()
        self.auto_off = AutoOff()  # 快放光時關機；__main__ 給了 --auto-off systemctl 才真的會關
        self._estop_volt_at = -math.inf  # 緊急停止中，上一次把自己的電壓當成休息讀值的時間
        self._relaxed_since: float | None = None  # 匯流排放開（頭放鬆）的時間
        self.awake = AwakeSchedule()
        self.glance = Glance()
        #: 充電座插座的報告（ADR-0033）；鴨子身上沒有充電量測（INA219 沒裝）
        self.dock = DockPlug()
        #: 跟著 `self.dock.charging`，沒有報告就是 None＝不知道。只回報，不影響整天抬頭（2026-12-21 起醒著時段不論在不在座上都抬到電池預警）
        self.docked_charging: bool | None = None
        self._awake_temp_hot = False
        self._awake_hot_since: float | None = None
        self._awake_temp_recheck = False
        self._awake_engaged_since: float | None = None
        self.awake_last_rest: dict | None = None
        #: 本機喚醒開始的對話：{"started_at", "last_active_at"}；None＝沒有（或已結束）
        self._local_conv: dict | None = None
        self.rest_guard_stats = {"auto_engage": 0, "look": 0, "gesture": 0, "track": 0, "presence_motion": 0}
        self.rest_guard_last: dict | None = None
        self._rest_guard_idle_noted = False
        #: 用說的出發（ADR-0032）：__main__ 給了 --voice-go-to 才打開（missions.cfg）
        self.missions = VoiceMissions(self, None)
        #: Pi 供電旗標的快取（pi_power.py，__main__ 接上背景讀取）；沒接就是「不知道」。**不能在這裡開子行程**
        self.read_throttled = lambda: None
        self._bus_volts: deque[tuple[float, float]] = deque(maxlen=BUS_VOLT_HISTORY)  # 匯流排讀得到時的 (時間, 電壓)
        self._bus_failing = False
        self.pi_power = None
        #: Pi 的電源從哪來：人在啟動參數 `--pi-supply` 設定，不是量到的（state.pi_power.supply）
        self.pi_supply = "unknown"
        #: 用說的短距離移動（duck-link `move`，ADR-0034）：有 --tracks 與 duck-voice 通道才支援
        self.drive_moves = VoiceMoves(self)
        self.light = None  # 鴨子燈（light.py）；`--light` 才有。安全判斷不讀它
        self.projector = None  # 地面投影（projector.py 的 ProjectorService）；`--projector` 才有。安全判斷不讀它
        self._projector_unused: dict = {}  # 沒有 `--projector` 時設定頁的值：照樣回報，但寫明沒有效果
        self.photos = VoicePhotos(self)  # 對話裡拍一張（ADR-0039）；設定頁或 `--photo` 打開
        self._battery_next = -math.inf  # 下一次可以插播的時間
        self._battery_shown_level = "ok"  # 最近一次插播（並提示音效）時的等級：等級升高才再提示音效
        self.battery_alerts = 0  # 插播了幾次
        self.errands = None  # 委託單（ADR-0035，errand_service.py）：給了 --errands 才有；不在控制迴圈裡跑
        self.errand_link = None  # 委託單的 duck-link 那一端（errand_link.py）；和 errands 一起接上
        self.places = Places(self)  # 地圖上的地點 ID（duck-link `places`）：給了 --nav-places 才打開
        self.presence_amplitude = 1.0
        #: 講話時抬頭的角度（rad；設定頁 head.talk_pitch_deg）：對話中頭部俯仰往上加這麼多
        self.talk_pitch = 0.0
        self.look_hold_s = LOOK_HOLD_DEFAULT_S
        #: 對話時脖子的角度（rad；設定頁 head.talk_neck_pitch_deg，ADR-0014 補充 §H）
        self.talk_neck = math.radians(TALK_NECK_DEFAULT_DEG)
        #: 喚醒後等人開口幾秒（只是轉給 Nous；Nous 在自己的 hello 回報它在用的值才算生效）
        self.wake_silence_s = WAKE_SILENCE_DEFAULT_S
        self.memory = {"use": True, "write": True}
        self._rise: dict | None = None  # 叫醒後正在抬到對話姿勢：{goal, until, t0, kind}；kind=nav 是低頭到看路姿勢
        self._nav_look: dict | None = None  # 看路請求：{until, since, source}（ADR-0029 §2.1）
        self._nav_pose_held = False  # 頭已經往看路姿勢走（接手視窗改以看路姿勢為中心）；結束或對話時要抬回對話姿勢
        self._look_up_t: tuple[float, float] | None = None  # 這一次抬頭看：(第一則請求, 最近一則請求) 的時間
        self._look_up_held: str | None = None  # 頭在（或正往）任務中停車看的固定姿勢（`TASK_POSES_DEG` 的名稱）；停留結束、對話或任務結束時要回對話姿勢
        self.nav_look_pose = {"neck_pitch": 0.0, "head_pitch": math.radians(NAV_LOOK_HEAD_PITCH_DEFAULT_DEG),
                              "head_yaw": 0.0, "head_roll": 0.0}
        self.nav_look_last: dict | None = None  # 上一次看路請求結束：{at, why, rise, seconds}
        self.nav_move_last: dict | None = None  # 上一次低頭到看路姿勢的結果（和 rise_last 同格式）
        self._reading_t: float | None = None
        self.rise_last: dict | None = None  # 最近一次抬起的結果（duckd-ctl status）
        self._rise_again: dict | None = None  # 抬頭被斷線打斷，等著再抬：{n: 已經再抬幾次, seen: 上一圈的時間, off_s: 讀回累積對不上指令多久, at: 最早什麼時候（None＝不再抬）, waiting: 在等什麼}
        self.expression_map = dict(EXPRESSION)
        self.tracking = "none"
        self.tracking_paused = False
        self._track_until = math.inf
        self._track_acquired = False
        self._track_seen = -math.inf
        lo, hi = arbiter.limits.head_range["head_yaw"]
        base = sound_track or SoundTrackConfig()
        self._sound_yaw_limit = min(base.yaw_limit, -lo, hi)
        self.sound = SoundTracker(SoundTrackConfig(**{**base.__dict__, "yaw_limit": self._sound_yaw_limit}))
        #: 對話中自己轉向說話的人（ADR-0014 補充 §E）：Nous 不必送 track；只在「在聽」時更新方向
        self._follow_active = False
        self.voice_follow = {"active": False, "turns": 0, "last_bearing_deg": None, "face_yaw_deg": 0.0,
                             "at_limit": False, "ignored_self_noise": 0, "ignored_behind": 0, "last_basis": None}
        self.reading = BodyReading()
        self._home: dict[str, float] | None = None
        self._release_target: dict[str, float] | None = None
        self._release_relax = False
        #: 休息姿勢（rad；--rest-pose 可以改）。預設是 2026-11-29 實機找的（limits.REST_POSE_DEFAULT）；None＝退回接手時的位置
        self.rest_pose: dict[str, float] | None = dict(REST_POSE_DEFAULT) if not body.mock else None
        self.park_idle_s = PARK_IDLE_S
        #: 對話結束多久後放開（停放）；和 park_idle_s 加起來就是設定頁的總時間（head.rest_after_min）
        self.auto_release_idle_s = AUTO_RELEASE_IDLE_S
        self.parked_since: float | None = None
        #: 保持扭力時誰在監看（status 的 hold_watch）：
        #: active＝duckd 在控制、parked＝放開控制但匯流排開著、繼續讀電壓溫度、resting＝正在放到休息姿勢、relaxed＝已關扭力
        self.hold_watch = {"state": "off", "reason": "", "since": None, "relaxes": 0, "last_relax_reason": None}
        #: 匯流排借給舵機控制台（調校模式，ADR-0019 補充 2026-12-03）：{"holder", "pid", "since", "was_engaged"}。
        #: 借出期間 engage、對話時自動接手、試播都不接手；借走的行程不在了就自己收回（不重新接手）。
        self.bus_lent: dict | None = None
        self.stopping = False  # 程式正在結束（begin_shutdown）：不再接手
        #: 上一次借出怎麼結束的（給設定頁與 status 看，例如「控制台異常結束，已收回、頭沒有出力」）
        self.bus_lend_last: dict | None = None
        #: 走路時的匯流排交接（ADR-0022，walk_session.WalkSession）；只有 --legs 時由 __main__ 建立
        self.walk = None
        #: 拆腿版的履帶驅動（duckd/tracks.TrackDrive）；只有 --tracks 時由 __main__ 建立
        self.tracks = None
        #: 拆腿版 duckd 常駐持有的 BNO055（duckd/imu.DuckdImu，ADR-0027）；只有 --tracks 時由 __main__ 建立
        self.imu = None
        self._lend_check_at = 0.0
        #: 上一次「放到休息姿勢再放鬆」的結果：有沒有在時限內到位、扭力有沒有回讀確認關掉
        self.last_relax: dict | None = None
        self._release_reached: bool | None = None
        self._releasing_until: float | None = None
        self._acks: OrderedDict[str, dict] = OrderedDict()
        self._backlog: deque = deque(maxlen=50)
        self._out: list[dict] = []
        self._event_n = 0
        self._last_state = -math.inf
        self._state_dirty = False
        self._last_tick: float | None = None
        self._hz_t0: float | None = None
        self._hz_n = 0
        self.loop_hz = 0.0
        self.overruns = 0
        self.invalid_messages = 0
        self.stats = {"commands": 0, "heartbeats": 0}
        # 量測用：動作指令被接受 → 仲裁器第一次送出不同的頭部設定值，中間隔多久（ms）
        self._latency_from: float | None = None
        self._prev_head_out: dict[str, float] | None = None
        self.motion_latency_ms: deque = deque(maxlen=50)
        #: 各 action 收到幾次、最後一次 presence（診斷：Nous 到底送了什麼）
        self.commands_by_action: dict[str, int] = {}
        self.presence_log: deque = deque(maxlen=20)
        self.speech_level_seen = 0
        # 只給「轉向說話的人」的紀錄用：什麼時候進入現在的 presence、最後一次收到大於 0 的說話音量
        self._presence_since: float | None = None
        self._spoke_at: float | None = None
        self.speech_emotions_received = 0  # 收過幾次「這段話的情緒」（express until=speech_end，ADR-0023）
        #: 「對話時讓頭出力」的狀態（本機 status 與設定頁用）
        self._auto_engaged = False  # 這次接手是不是自動的（本機 engage 的不自動放開）
        self._auto_idle_since: float | None = None
        self._auto_next_try = -math.inf
        self.auto_engage = {"state": "off", "reason": "", "engages": 0, "releases": 0, "failures": 0}
        #: 原地蹲低／起立（ADR-0020 草案）：只有身體後端支援腿（`--legs`）才有；只能從本機控制
        self.posture: PostureMotion | None = PostureMotion() if getattr(body, "legs_supported", False) else None
        self.posture_events: deque = deque(maxlen=50)

    # ================================================================ 輸出
    def _flush(self) -> list[dict]:
        out, self._out = self._out, []
        return out

    def _event(self, name: str, **fields) -> None:
        self._event_n += 1
        msg = self.protocol.make("event", event=name, event_id=f"e_{self._event_n:06d}", **fields)
        (self._out if self.connected else self._backlog).append(msg)

    # ================================================================ 能力
    def capabilities(self) -> dict:
        r = self.reading
        caps: dict[str, dict] = {}

        def put(name: str, status: str, reason: str | None = None) -> None:
            caps[name] = {"status": status, **({"reason": reason[:120]} if reason else {})}

        if self.body_profile.legless and self.tracks is not None:
            put("walk", "unsupported", "no biped gait on the legless body; use the move command (short track moves), not verified on hardware")
        elif self.body_profile.legless:
            put("walk", "unsupported", "legless body profile: biped gait removed; track drive not enabled (--tracks)")
        else:
            put("walk", "unsupported", self.arbiter.walk_unsupported_reason or "gait host not integrated")
        if self.parked:
            put("head", "unsupported", "head parked: torque held, duckd monitoring voltage/temperature; re-engages on conversation")
            put("battery", "degraded", "voltage read from head servos only; no charge sensing")
        elif not r.engaged:
            put("head", "unsupported", "servo bus not engaged (auto engage on conversation is "
                + ("on" if self.features["head_auto_engage"] else "off") + "; or local engage)")
            put("battery", "unsupported", "servo bus not engaged")
        elif self.body.mock:
            put("head", "mock")
            put("battery", "mock")
        else:
            put("head", "degraded", self.head_reason)
            put("battery", "degraded", "voltage read from head servos only; no charge sensing")
        put("antennas", "unsupported", "antenna servos not installed")
        if self.eyes is None:
            put("eyes", "unsupported", "GC9A01 panels not installed; renderer not running")
        elif self.eyes.panel_kind == "gc9a01":
            put("eyes", "degraded", "GC9A01 panels driven over SPI; no pixel readback (expression read back from renderer)")
        elif getattr(self.eyes, "hardware_error", None):
            put("eyes", "mock", f"virtual panel only; GC9A01 panels failed: {self.eyes.hardware_error}"[:200])
        else:
            put("eyes", "mock", "virtual panel only (PNG preview); GC9A01 panels not in use")
        put("speaker", "unsupported", "audio is not wired into duckd yet")
        put("microphone", "unsupported", "no microphone")
        put("camera", *self.photos.capability(self.photos.clock()))
        for kind in ("face", "sound"):
            src = self.percept.source(kind, 5.0) if self.percept else None
            if kind == "sound" and not self.features["track_sound"]:
                put("tracking_sound", "unsupported", "disabled in duck settings")
            elif src is None:
                put(f"tracking_{kind}", "unsupported", "no perception source is feeding duckd")
            elif not src.ok:
                put(f"tracking_{kind}", "unsupported", f"source reports a fault: {src.detail}")
            elif kind == "face" and self.photos.camera_in_use():  # 鏡頭開著是為了拍照，沒有在找臉
                put("tracking_face", "unsupported", "camera is open for a photo; not looking for faces")
            elif src.mock:
                put(f"tracking_{kind}", "mock", "perception source is synthetic")
            elif not self.engaged:
                put(f"tracking_{kind}", "unsupported", "head is not engaged")
            else:
                put(f"tracking_{kind}", "degraded", self.tracking_reason.get(kind, "not verified on hardware"))
        if self.missions.enabled:
            put("navigation", "degraded", "voice go_to/return_home via duck_nav tapgo; not verified on hardware")
        elif self.places.enabled:  # Nous 端用這一項決定要不要送 places，所以不能報 unsupported
            put("navigation", "degraded", "place list only; voice go_to/return_home are off")
        else:
            put("navigation", "unsupported", "voice go_to and the place list are both off")
        put("dock", "unsupported", "no dock")
        put("imu", "unsupported", "BNO055 not calibrated; not read by duckd")
        put("feet", "unsupported", "feet switches not wired")
        return caps

    def _gestures_available(self) -> bool:
        # 「對話時讓頭出力」開著時，對話一開始就會自動接手：先列出來，Nous 才知道有哪些動作（指令到時頭沒出力照實回 unsupported）
        return self.features["gestures"] and (self.engaged or self.features.get("head_auto_engage", False))

    def listed_gestures(self) -> list[str]:
        """列給 Nous 的動作名稱：動作庫裡實機驗證過的，加上啟用中、可以播的具名動作（同一個名稱空間）。"""
        if not self._gestures_available():
            return []
        lib = self.library.listed(self.hardware_profile, self.allow_unverified_gestures)
        return sorted(set(lib) | {m["id"] for m in self._playable_moves(lib)})

    def _playable_moves(self, lib: list[str] | None = None) -> list[dict]:
        """啟用中、而且裡面的動作庫動作都有列出來的具名動作（沒有實機驗證的動作庫動作不能藉具名動作偷渡）。"""
        if self.moves is None or not self.moves.available:
            return []
        lib = set(self.library.listed(self.hardware_profile, self.allow_unverified_gestures) if lib is None else lib)
        return [m for m in self.moves.enabled()
                if all(st["kind"] != "gesture" or st.get("name") in lib for st in m["steps"])]

    def public_moves(self) -> list[dict]:
        if not self._gestures_available():
            return []
        return [{"name": m["id"], "label": m["label"], "phrases": list(m["phrases"])} for m in self._playable_moves()]

    def _hello(self) -> dict:
        return self.protocol.make(
            "hello",
            role="duck",
            software=SOFTWARE,
            duck_id=self.duck_id,
            mock=bool(self.body.mock),
            capabilities=self.capabilities(),
            gestures=self.listed_gestures(),
            **({"moves": self.public_moves()} if self.moves is not None and self.moves.available else {}),
            expressions=self.eyes.expressions if self.eyes else [],
            **({"speech_emotions": self.eyes.speech_emotions} if self.eyes else {}),
            sounds=[],
            wake_silence_s=self.wake_silence_s,
            memory=dict(self.memory),
            look_relative=True,
            dock_power=True,
            **({"move_limits": self.drive_moves.limits_view()} if self.drive_moves.supported else {}),
            **({"errands": self.errand_link.hello()} if self.errand_link is not None else {}),
            **({"photo": True} if self.photos.enabled else {}),
            **({"light": self._light_hello()} if self.light is not None else {}),
            **({"projector": p} if (p := self._projector_hello()) is not None else {}),
            **self._voice_hello(),
        )

    def _voice_hello(self) -> dict:
        """hello 的 voice_settings／voice_expressions（ADR-0021）。沒有設定來源就不帶（舊的一端本來就不認得）。"""
        vp = self.voice_phrases
        if vp is None or not vp.available:
            return {}
        out = {"voice_settings": vp.public_settings()}
        if self.eyes is not None:
            exprs = vp.public_expressions(lambda n: self.eyes.known(n) and self.eyes.can_request(n))
            if exprs:
                out["voice_expressions"] = exprs
        return out

    def _mode(self) -> str:
        if self.arbiter.estop_reason:
            return "estop"
        if self.arbiter.fallen:
            return "fallen"
        # limp＝duckd 沒有接手任何舵機（不代表舵機沒出力：可能有別的程式讓它出力中）
        return "holding" if self.reading.engaged else "limp"

    def state_fields(self) -> dict:
        r, a = self.reading, self.arbiter
        faults = list(r.faults)
        if a.estop_reason:
            faults.append("estop_latched")
        fields: dict = {
            "mock": bool(self.body.mock),
            "mode": self._mode(),
            "control_source": "duck_link" if (a.lease_ok and r.engaged) else "none",
            "capabilities": self.capabilities(),
            "faults": faults,
            "presence": self.presence.state,
            "tracking": self.tracking,
            "velocity_cmd": {"vx": a.vel_cmd[0], "vy": a.vel_cmd[1], "yaw_rate": a.vel_cmd[2], "remaining_s": 0.0},
            "battery": self._battery_fields(),
            "pi_power": self._pi_power_fields(),
            "tilt_deg": None,
            "mission": self._mission_state(),
            "location": None,
            "link": {"lease_ok": a.lease_ok, "rtt_ms": None},  # 往返時間由 Nous 端用心跳回聲量
            "loop": {"hz": round(self.loop_hz, 1), "overruns": self.overruns},
        }
        fields["move"] = self.drive_moves.ready_view(self._last_tick or 0.0)
        if self.light is not None:
            v = self.light.view()
            fields["light"] = {"on": v["on"], "mock": v["mock"]}
        if self.projector is not None and (shown := self.projector.state()) is not None:
            fields["projector"] = shown
        if self.eyes is not None:
            fields["expression"] = self.eyes.expression
        if r.head is not None:
            fields["head"] = {n: round(r.head[n], 4) for n in HEAD_JOINTS}
            fields["head"]["age_ms"] = int(r.head_age_ms or 0)
        temp: dict = {}
        if r.servo_temp_max_c is not None:
            temp["servo_max"] = r.servo_temp_max_c
        cpu = _cpu_temp()
        if cpu is not None:
            temp["cpu"] = cpu
        if temp:
            fields["temperature_c"] = temp
        return fields

    def _bus_fail_step(self, now: float, r: BodyReading) -> None:
        """舵機匯流排開始讀取失敗的那一刻，把失敗前的電壓與 Pi 供電旗標記進 log（2026-12-24 整條匯流排沒回應過一次，
        當時沒留電壓，分不出是不是舵機電源中斷）。只記錄，不改任何保護；每次失敗只記一筆。"""
        if not r.engaged:
            self._bus_failing = False
            self._bus_volts.clear()  # 放開後電壓不再更新，下次接手重新記
            return
        if "servo_comm" not in r.faults:
            if self._bus_failing:
                self._bus_failing = False
                log.warning("舵機匯流排恢復讀取（電壓 %s V）", r.voltage_v)
            if r.voltage_v and (not self._bus_volts or now - self._bus_volts[-1][0] >= BUS_VOLT_EVERY_S):
                self._bus_volts.append((now, r.voltage_v))
            return
        if self._bus_failing:
            return
        self._bus_failing = True
        if self._bus_volts:
            t, v = self._bus_volts[-1]
            volts = (f"最後電壓 {v:.2f} V（{now - t:.1f} s 前），"
                     f"失敗前 {now - self._bus_volts[0][0]:.0f} s 內最低 {min(x for _, x in self._bus_volts):.2f} V")
        else:
            volts = "沒有失敗前的電壓"
        thr = self.read_throttled()
        log.warning("舵機匯流排讀取失敗：%s；Pi throttled=%s；履帶 %s；%s", volts, "讀不到" if thr is None else f"0x{thr:x}",
                    "沒啟用" if self.tracks is None else self.tracks.state, getattr(self.body, "comm_error", None) or "沒有錯誤說明")

    def _battery_fields(self) -> dict:
        now = self._last_tick or 0.0
        b = self.battery.status(now)
        volt = {"voltage_v": self.reading.voltage_v, "source": "servo_bus"} if self.reading.voltage_v else {"source": "none"}
        if self.battery.resting and not self.reading.engaged and self.bus_lent is None:  # 太舊也照實帶年齡，由 Nous 判斷
            volt |= {"rest_voltage_v": round(b["rest_v"], 2), "rest_reading_age_s": max(b["rest_age_s"], 0.0)}
        return {**volt, "reading_age_s": b["reading_age_s"], "alert_level": b["level"], "warn_v": b["warn_v"],
                "refuse_v": b["refuse_v"], **self.dock.battery_fields(now)}

    def _pi_power_fields(self) -> dict:
        """Pi 4 只有韌體旗標，沒有電壓數值。旗標是背景讀的快取（pi_power.py），太舊或讀不到就全部是 null。"""
        v = self.read_throttled()
        age = self.pi_power.view()["age_s"] if self.pi_power is not None and v is not None else None

        def bit(n: int) -> bool | None:
            return None if v is None else bool(v >> n & 1)

        return {"undervoltage_now": bit(0), "undervoltage_since_boot": bit(16), "throttled_now": bit(2),
                "throttled_since_boot": bit(18), "raw": None if v is None else f"0x{v:x}",
                "source": "none" if v is None else "vcgencmd", "age_s": age, "supply": self.pi_supply}

    def _dock_step(self, now: float) -> None:
        """充電狀態與事件（ADR-0033 §10）。在履帶這一圈送完速度之後呼叫。"""
        t, m = self.tracks, self.missions.m
        owner = None if t is None else t.owner_view(now)
        before = (self.dock.charging, self.dock.why)
        event = self.dock.step(now, connected=self.connected, last_motion_t=None if t is None else t.last_motion_t,
                               bus_lent=self.bus_lent is not None,
                               in_mission=(m is not None and m.get("id") is not None)
                               or (owner is not None and owner["source"] == "mission"))
        self.docked_charging = self.dock.charging
        if (self.dock.charging, self.dock.why) != before:
            self._state_dirty = True
        if event is not None:
            self._event(event, data={"signal": "dock_plug", "watts": self.dock.report.get("watts"),
                                     **({"mock": True} if self.body.mock else {})})

    # ================================================================ 連線
    def _hello_signature(self):
        return (tuple(self.listed_gestures()), repr(self.public_moves()), repr(self._voice_hello()), self.wake_silence_s, repr(self.memory),
                self.drive_moves.supported, repr(self.drive_moves.limits_view()), self.errand_link is not None, self.photos.enabled,
                repr(self._light_hello()), repr(self._projector_hello()))

    def _maybe_resend_hello(self, now: float) -> None:
        """動作清單、語音辨識詞、喚醒後等待秒數或記憶的開關變了（對應表改了、頭接手或放開、功能開關、設定頁）→ 重送 hello
        （協定 2026-11-29：沒有 moves_changed 事件）。"""
        if not self.connected or now < self._hello_check_at:
            return
        self._hello_check_at = now + 1.0
        sig = self._hello_signature()
        if sig != self._hello_sig:
            self._hello_sig = sig
            self._out.append(self._hello())
            self.hello_resends += 1
            log.info("動作清單、語音辨識詞、喚醒後等待秒數或記憶的開關變了，重送 hello：%s；wake_silence_s=%s；memory=%s",
                     ", ".join(sig[0]) or "（沒有）", self.wake_silence_s, self.memory)

    def on_open(self, now: float) -> list[dict]:
        with self.lock:
            self.connected = True
            self._out.append(self._hello())
            self._hello_sig = self._hello_signature()
            self._hello_check_at = now + 1.0
            while self._backlog:
                self._out.append(self._backlog.popleft())
            self._state_dirty = True
            return self._flush()

    def on_close(self, now: float) -> None:
        with self.lock:
            self.connected = False
            self.peer = None
            self.photos.drop()
            self._out.clear()
            self.arbiter.link_down(now)

    # ================================================================ 收訊息
    def on_text(self, text: str, now: float, received_at: float | None = None) -> list[dict]:
        with self.lock:
            try:
                msg = json.loads(text)
            except (ValueError, TypeError):
                self.invalid_messages += 1
                return self._flush()
            errors = self.protocol.errors(msg)
            if errors:
                self.invalid_messages += 1
                if isinstance(msg, dict) and msg.get("type") == "command" and isinstance(msg.get("request_id"), str):
                    why = "protocol_version" if msg.get("protocol_version") != PROTOCOL_VERSION else errors[0]
                    self._ack(msg["request_id"], Decision(False, "invalid", why[:200]))
                return self._flush()
            kind = msg["type"]
            if kind == "heartbeat":
                if "echo_of" not in msg:
                    self.stats["heartbeats"] += 1
                    self.arbiter.heartbeat(now)
                    self._out.append(self.protocol.make("heartbeat", seq=msg["seq"], echo_of=msg["seq"]))
            elif kind == "hello":
                if msg.get("role") == "nous":
                    ws = msg.get("wake_silence_s")
                    # Nous 回報它在用的喚醒後等待秒數（回讀）；沒帶＝舊版 Nous，不知道這個設定
                    self.peer = {"software": msg.get("software"), "mock": msg.get("mock", False),
                                 "wake_silence_s": ws if isinstance(ws, int) and not isinstance(ws, bool) else None,
                                 "memory": msg.get("memory"),  # 它在用的記憶開關與狀態（回讀）；沒帶＝舊版 Nous
                                 "errands": "errands" in msg}  # 看得懂委託單的事件
            elif kind == "command":
                self._command(msg, now, now if received_at is None else received_at)
            # ack／state／event 是鴨子送的；Nous 送來就忽略
            return self._flush()

    def _ack(self, request_id: str, d: Decision, data: dict | None = None) -> None:
        ack = self.protocol.make(
            "ack",
            request_id=request_id,
            status="accepted" if d.accepted else "rejected",
            reason=None if d.accepted else (d.reason or "internal"),
            detail=d.detail,
            applied=d.applied,
            clamped=True if d.clamped else None,
            data=data,
            cause=None if d.accepted else d.cause,
        )
        self._acks[request_id] = ack
        while len(self._acks) > DEDUPE_SIZE:
            self._acks.popitem(last=False)
        self._out.append(ack)

    def _command(self, msg: dict, now: float, received_at: float) -> None:
        rid = msg["request_id"]
        if rid in self._acks:  # 重複的 request_id：回原本的 ack，不再執行
            self._out.append(self._acks[rid])
            return
        self.stats["commands"] += 1
        action, params, ttl_ms = msg["action"], msg.get("params") or {}, msg["ttl_ms"]
        self.commands_by_action[action] = self.commands_by_action.get(action, 0) + 1
        if now - received_at > ttl_ms / 1000.0:
            self._ack(rid, Decision(False, "expired"))
            return
        if action in REST_GUARDED_ACTIONS and self._rest_guard(now):
            self._note_rest_guard(action, now)
            self._ack(rid, Decision(False, "unsupported", "head is not engaged (rest period: not a local wake)",
                                    cause="rest_period"))
            return
        if action in PHOTO_HELD_ACTIONS and self.photos.head_frozen() and params.get("target") != "none":
            self._ack(rid, Decision(False, "not_allowed", "taking a photo", cause="photo_pending"))
            return
        try:
            handler = getattr(self, f"_do_{action}", None)
            if handler is None:
                d, data = Decision(False, "unsupported", f"{action}: not implemented in duckd"), None
            else:
                result = handler(params, ttl_ms, now, rid)
                if result is DEFER:  # 背景檢查中：ack 之後由 _voice_ack 送（恰好一個）
                    return
                d, data = result if isinstance(result, tuple) else (result, None)
        except Exception:  # noqa: BLE001 指令處理出錯也要回恰好一個 ack
            log.exception("處理 %s 失敗", action)
            d, data = Decision(False, "internal"), None
        self._ack(rid, d, data)
        if d.accepted:
            self._state_dirty = True
            if action in ("look", "gesture"):
                self._latency_from = now

    def _voice_ack(self, rid: str, accepted: bool, mission_id: str | None = None, code: str | None = None,
                   detail: str | None = None, cause: str | None = None, applied: dict | None = None,
                   clamped: bool = False) -> None:
        """語音任務與 move 延後送的 ack。拒絕時 reason 用 duck-link 的列舉（ADR-0032 新增的值），精確代碼放 detail。"""
        ack = self.protocol.make("ack", request_id=rid, status="accepted" if accepted else "rejected",
                                 reason=None if accepted else ack_reason(code or ""), detail=None if accepted else (detail or code)[:200],
                                 mission_id=mission_id, cause=None if accepted else cause, applied=applied,
                                 clamped=True if clamped else None)
        self._acks[rid] = ack
        while len(self._acks) > DEDUPE_SIZE:
            self._acks.popitem(last=False)
        self._out.append(ack)
        self._state_dirty = True

    def late_ack(self, rid: str, d: Decision, data: dict | None = None) -> None:
        """在別的執行緒處理完的指令（委託單）。斷線了就只記著：Nous 重連後重送同一個 request_id 會拿到它。"""
        with self.lock:
            try:
                self._ack(rid, d, data)
            except ValueError:  # 不合 schema 是程式錯誤，還是要回一個 ack
                log.exception("%s 的 ack 不合 schema", rid)
                self._ack(rid, Decision(False, "internal"))
            if not self.connected:
                self._out.clear()

    def errand_events(self, events: list[tuple[str, dict]]) -> None:
        """委託單的變動。只送給 hello 帶了 `errands` 的 Nous；斷線時不排隊，重連後 Nous 用 errand_list 補齊。"""
        with self.lock:
            if self.connected and self.peer is not None and self.peer.get("errands"):
                for name, data in events:
                    self._event(name, data=data)

    def _mission_state(self) -> dict | None:
        m = self.missions.m
        if m is None or m.get("id") is None:
            return None
        phase = m.get("phase")
        out = {"mission_id": m["id"], "kind": m["kind"]}
        if isinstance(phase, str) and _NAME.match(phase):
            out["phase"] = phase
        return out

    # ---------------------------------------------------------------- 各動作
    def _do_status(self, params, ttl_ms, now, rid):
        return Decision(True), self.state_fields()

    def _do_stop(self, params, ttl_ms, now, rid):
        self.drive_moves.stop(now, "stop")
        self.photos.cancel("cancelled", "喊停")
        self.missions.cancel(now, "stop")  # 語音任務：操作者身分停車、取消（ADR-0032 §6）
        d = self.arbiter.stop(now)
        self._cancel_gesture("stop")
        self.presence_motion = False
        self._idle_halt = "stop"
        self._clear_hold("stop")
        self._end_tracking()
        return d

    def _do_photo(self, params, ttl_ms, now, rid):
        return self.photos.request(params, rid, now)

    def _light_hello(self) -> dict | None:
        if self.light is None:
            return None
        v = self.light.view()
        return {"status": v["status"], "reason": v["reason"][:120]}

    def _do_light(self, params, ttl_ms, now, rid):
        """開或關鴨子燈。`applied.on` 是回讀到的腳位電位，不代表燈真的亮了。不看時段、對話或頭的狀態。"""
        if self.light is None:
            return Decision(False, "unsupported", "light is not enabled (--light)", cause="light_disabled")
        self._state_dirty = True  # 失敗也馬上回報現在的狀態
        try:
            return Decision(True, applied={"on": self.light.set(params["on"])})
        except LightError as exc:
            reason = "unsupported" if exc.cause == "light_closed" else "hardware_fault"
            return Decision(False, reason, exc.detail[:200], cause=exc.cause)

    # ---------------------------------------------------------------- 地面投影（ADR-0040，projector.py）
    def _projector_hello(self) -> dict | None:
        return self.projector.hello() if self.projector is not None else None

    def _do_show(self, params, ttl_ms, now, rid):
        return self._projector_request("show", params, ttl_ms, rid)

    def _do_show_off(self, params, ttl_ms, now, rid):
        return self._projector_request("show_off", params, ttl_ms, rid)

    def _projector_request(self, action: str, params, ttl_ms, rid):
        if self.projector is None:
            return PROJECTOR_DISABLED
        d = self.projector.request(action, params, ttl_ms, rid)
        return DEFER if d is None else d

    def projector_changed(self) -> None:
        """投影的執行緒：狀態變了，馬上送一次 `state`。"""
        with self.lock:
            self._state_dirty = True

    def projector_event(self, name: str, rid: str | None, reason: str | None, data: dict) -> None:
        """投影的執行緒：Nous 要求的畫面有結果了。斷線時不排隊，重連後 Nous 看 `state.projector.request_id`。"""
        with self.lock:
            if self.connected:
                self._event(name, request_id=rid, reason=reason, data=data or None)

    def _do_resume(self, params, ttl_ms, now, rid):
        return self.arbiter.resume(now)

    def _do_walk(self, params, ttl_ms, now, rid):
        if self.body_profile.legless:  # 拆腿版沒有步態：照實說，不要回雙足的理由
            return Decision(False, "unsupported", self.capabilities()["walk"].get("reason"), cause="legless")
        return self.arbiter.request_walk(params, ttl_ms, now)

    def _do_move(self, params, ttl_ms, now, rid):
        d = self.drive_moves.request(params, ttl_ms, rid, now)
        return DEFER if d is None else d

    def _head_cause(self) -> str:
        """頭沒出力時的細原因（ack.cause）：對話中正要自動接手（很短）是 head_engaging，Nous 等一下再送一次。"""
        if (self.presence.state in CONVERSATION_STATES and self.features["head_auto_engage"]
                and self.auto_engage["state"] != "blocked"):
            return "head_engaging"
        return "head_not_engaged"

    def _busy_head(self) -> Decision | None:
        if self._releasing_until is not None:
            return Decision(False, "unsupported", "head is being released", cause="head_releasing")
        return None

    def _do_look(self, params, ttl_ms, now, rid):
        busy = self._busy_head()
        if busy:
            return busy
        # 對話中（使用者叫它轉頭）不受接手視窗（±head.window_deg）限制，只受各軸上下限（頭左右預設 ±45°）。
        # 使用者 2026-12-24「可以，最多到左右 45°」（整合線轉述）。對話外（Nous 主動、閒置）視窗照舊
        talking = self.presence.state in CONVERSATION_STATES
        if not self.arbiter.head_enabled:
            return Decision(False, "unsupported", "head is not engaged", cause=self._head_cause())
        if params.get("relative"):  # 各軸是相對「目前頭部目標」的位移；ack 的 applied 一律是絕對目標
            goal = self.arbiter.head_goal
            params = {k: goal[k] + float(v) if k in HEAD_JOINTS else v for k, v in params.items() if k != "relative"}
        d = self.arbiter.request_look(params, ttl_ms, now, window=not talking)
        if d.accepted:
            self._cancel_gesture("interrupted")
            self._end_tracking()
            # 明確的 look 蓋過 presence 的頭部編排（包括轉向說話的人），停留到 ttl 與「到位＋head.look_hold_s」較晚的那個；
            # 之後交還。新的 look／gesture 進來就蓋掉（最後指令優先）
            move_s = float(d.applied.get("duration_s", 0.0))
            hold = max(ttl_ms / 1000.0, move_s + self.look_hold_s)
            # ack 的 applied 多帶 hold_s：到位之後頭停在那裡幾秒才交還（Nous 照實說「停 10 秒後回到原本的姿勢」；整合線 12-24）
            d.applied["hold_s"] = round(hold - move_s, 3)
            self._set_hold("look", now + hold, rid)
            log.info("look：%s，停留到 %.1f 秒後%s", _fmt_angles(d.applied), hold, "（有夾限）" if d.clamped else "")
        return d

    def _do_gesture(self, params, ttl_ms, now, rid):
        name = params["name"]
        move = self.moves.by_id().get(name) if self.moves is not None else None
        if move is not None and not move["enabled"]:
            move = None  # 停用的具名動作：同名的動作庫動作（內建 nod／shake／tilt）照舊
        g = self.library.gestures.get(name)
        if g is None and move is None:
            return Decision(False, "unknown_name", f"gesture {name}")
        busy = self._busy_head()
        if busy:
            return busy
        if not self.features["gestures"]:
            return Decision(False, "unsupported", "gestures: disabled in duck settings")
        if not self.arbiter.head_enabled:
            return Decision(False, "unsupported", "head is not engaged", cause=self._head_cause())
        if name not in self.listed_gestures():
            return Decision(False, "unsupported", f"gesture {name} is not verified on hardware profile {self.hardware_profile}")
        gate = self.arbiter.check_motion(now)
        if gate:
            return gate
        if self.player.active:
            # ADR-0015 §2.4：一次只做一個。協定的 reason 還沒有 busy，先用 invalid＋detail（見 protocol/proposals）
            return Decision(False, "invalid", f"busy: gesture {self.player.gesture.id} in progress")
        clamped = False
        if move is not None:
            try:
                g = self._compile(move)
            except MoveCompileError as exc:
                return Decision(False, "invalid", f"move {name}: {exc}"[:200])
            clamped = g.clamped
        self.player.start(g, rid, now)
        self._play_local = False
        self._end_tracking()
        self._set_hold("gesture", math.inf, rid)  # 播完（gesture_done）才交還
        log.info("gesture：%s（%.1f 秒%s）", name, g.duration_s, "，具名動作" if move is not None else "")
        return Decision(True, applied={"name": name, "duration_s": round(g.duration_s, 3)}, clamped=clamped)

    def _compile(self, move: dict):
        a = self.arbiter
        bounds = {n: a.head_bounds(n) for n in HEAD_JOINTS}
        return compile_move(move, a.head_cmd, bounds, a.limits.head_max_speed, self.library.gestures)

    def _do_express(self, params, ttl_ms, now, rid):
        if self.eyes is None:
            return Decision(False, "unsupported", "eyes: no panel or renderer")
        name = params["expression"]
        if not self.eyes.known(name):
            return Decision(False, "unknown_name", f"expression {name}")
        if not self.eyes.can_request(name):
            return Decision(False, "unsupported", f"expression {name} is local-only (reflects real duck state)")
        until = params.get("until")
        if until == "speech_end" and not self.eyes.speech_emotion_ok(name):
            return Decision(False, "unsupported", f"expression {name} is not a speech emotion (see hello.speech_emotions)")
        speaking = self.presence.state == "speaking"
        self.eyes.express(name, params.get("duration_s"), until=until, speaking=speaking)
        if until == "speech_end":
            self.speech_emotions_received += 1
            log.info("說話情緒：%s（%s）", name, "說話中" if speaking else f"等開口，目前 {self.presence.state}")
        else:
            self._cue_expression_sound(name, "nous_express")  # 說話情緒不播（ADR-0024 §2.3）
        return Decision(True, applied=dict(params))

    def _cue_expression_sound(self, expression: str, cause: str) -> None:
        """表情有音效就提示 duck-voice（ADR-0024）。播不播（總開關、靜音、對話中、夜間、節流）由它決定；沒有它就什麼都不做。"""
        sound = self.eyes.sound_of(expression) if self.eyes is not None and hasattr(self.eyes, "sound_of") else None
        if sound and self.voice is not None and hasattr(self.voice, "expression_sound"):
            self.voice.expression_sound(sound, expression, cause)

    def _do_settings_get(self, params, ttl_ms, now, rid):
        """讀設定（read）：目前的值與有沒有生效。Nous 改完設定後用它回讀確認（ADR-0021 §4）。"""
        from .voice_in import VoiceReject  # noqa: PLC0415
        if self.voice_phrases is None:
            return Decision(False, "unsupported", "duck settings not available (duckd started without --settings-dir)")
        try:
            return Decision(True), self.voice_phrases.read(params.get("keys"))
        except VoiceReject as exc:
            return Decision(False, exc.reason, exc.detail)

    def _do_settings_change(self, params, ttl_ms, now, rid):
        """用說的改一項設定（reversible_write）。來源固定是 duck_link；方向規則在 duck_settings.voice，**不夾限**。

        ack 的 accepted 只表示「寫進設定檔了」：要等負責的服務套用，Nous 用 settings_get 讀到新值且 effective 才算完成。"""
        from .voice_in import CHECK_AFTER_S, VoiceReject  # noqa: PLC0415
        if self.voice_phrases is None:
            return Decision(False, "unsupported", "duck settings not available (duckd started without --settings-dir)")
        try:
            r = self.voice_phrases.change(params)
        except VoiceReject as exc:
            return Decision(False, exc.reason, exc.detail)
        data = {"from": r["from"], "to": r["to"], "changed": r["changed"], "apply": r["apply"],
                "effective": self.voice_phrases.effective(r["key"]), "check_after_s": CHECK_AFTER_S}
        return Decision(True, applied={"key": r["key"], "direction": r["direction"], "value": r["to"]}), data

    def _do_antennas(self, params, ttl_ms, now, rid):
        return Decision(False, "unsupported", "antennas: servos not installed")

    def _do_sound(self, params, ttl_ms, now, rid):
        return Decision(False, "unsupported", "sound: Nous cannot request sounds yet; expression sounds are local (ADR-0024)")

    def _do_presence(self, params, ttl_ms, now, rid):
        if not self.arbiter.lease_ok:
            return Decision(False, "link_degraded", "no heartbeat lease")
        self._local_wake_until = None  # Nous 接手了對話狀態
        if self._local_conv is not None:
            self._local_conv["nous_presence_seen"] = True  # 在場檢查（ADR-0032 §3.2）：這段對話裡 Nous 送過 presence
        if "speech_level" in params:
            self.speech_level_seen += 1
        self.presence_log.append({"t": round(now, 2), "state": params["state"], **({"speech_level": params["speech_level"]} if "speech_level" in params else {})})
        self._set_presence(params["state"], params.get("speech_level"), now)
        applied = {"state": self.presence.state}
        if "speech_level" in params:
            applied["speech_level"] = params["speech_level"]
        return Decision(True, applied=applied)

    def _set_presence(self, state: str, speech_level: float | None, now: float) -> None:
        changed = state != self.presence.state
        self.presence.set(state, speech_level, now)
        if speech_level:
            self._spoke_at = now
        if changed:
            self._presence_since = now
            self._idle_halt = None
            if self.head_hold is None:  # 停留中不打開；停留結束時 _clear_hold 會交還
                self.presence_motion = True
            self._state_dirty = True
            if self.eyes is not None:
                self.eyes.presence_changed(state)
        self._sync_eyes(now)

    def _do_track(self, params, ttl_ms, now, rid):
        target = params["target"]
        if target == "none":
            self._end_tracking()
            return Decision(True, applied={"target": "none"})
        if target == "sound" and not self.features["track_sound"]:
            return Decision(False, "unsupported", "tracking_sound: disabled in duck settings")
        if target == "face" and self._nav_requested(now):
            return Decision(False, "unsupported", "tracking_face: navigation is looking at the road (nav_look)")
        busy = self._busy_head()
        if busy:
            return busy
        if not self.arbiter.head_enabled:
            return Decision(False, "unsupported", "head is not engaged", cause=self._head_cause())
        src = self.percept.source(target, 5.0) if self.percept else None
        if src is None or not src.ok:
            return Decision(False, "unsupported", f"tracking_{target}: no perception source is feeding duckd")
        gate = self.arbiter.check_motion(now)
        if gate:
            return gate
        self._cancel_gesture("interrupted")
        self._clear_hold("track")
        self.tracking = target
        self._track_until = now + float(params.get("timeout_s", 600.0))
        self._track_acquired = False
        self._track_seen = now
        self.presence_motion = False  # 追蹤期間 presence 不搶頭；presence 狀態改變會再打開
        if target == "sound":
            # 實際可用範圍要看接手後的視窗（例如 ±15°），不是只看靜態上限
            lo, hi = self.arbiter.head_bounds("head_yaw")
            self.sound.cfg = replace(self.sound.cfg, yaw_limit=max(0.0, min(self._sound_yaw_limit, -lo, hi)))
            self.sound.reset(now, self.arbiter.head_cmd.get("head_yaw", 0.0))
        wants_body = bool(params.get("body", False))
        # 轉身需要走路；走路還不支援，所以只動頭並回報被改掉
        return Decision(True, applied={"target": target, "body": False}, clamped=wants_body)

    # ---------------------------------------------------------------- 用說的出發（ADR-0032，voice_mission.py）
    def _mission_request(self, kind: str, place, rid: str, now: float):
        m = self.missions.m
        if m is not None and m.get("rid") == rid:
            return DEFER  # 同一個 request_id 還在檢查：等那一個 ack
        code = self.missions.request(kind, place, rid, now)
        if code is None:
            return DEFER
        self.missions.stats["rejected"] += 1
        return Decision(False, ack_reason(code), code)

    def _do_go_to(self, params, ttl_ms, now, rid):
        return self._mission_request("go_to", params["place"], rid, now)

    def _do_return_home(self, params, ttl_ms, now, rid):
        return self._mission_request("return_home", None, rid, now)

    def _do_cancel_mission(self, params, ttl_ms, now, rid):
        m = self.missions.m
        want = params.get("mission_id")
        if m is None or m["state"] == "checking" or (want is not None and want != m["id"]):
            return Decision(False, "no_mission")
        self.missions.cancel(now, "cancel_mission")
        return Decision(True), {"mission_id": m["id"]}

    def _do_mission_status(self, params, ttl_ms, now, rid):
        st = self.missions.status(now)
        if not st["active"] and st["last"] is None:
            return Decision(False, "no_mission")
        return Decision(True), st

    def _mission_unsupported(self, params, ttl_ms, now, rid):
        return Decision(False, "unsupported", "not integrated into duckd yet")

    def _do_dock_power(self, params, ttl_ms, now, rid):
        """Nous 告訴鴨子充電座插座讀到什麼。不是動作：任何模式都收，不碰控制權與租約。"""
        self.dock.receive(params, now)
        return Decision(True)

    def _do_places(self, params, ttl_ms, now, rid):
        d = self.places.request(rid)
        return DEFER if d is None else d

    # ---------------------------------------------------------------- 委託單（ADR-0035，errand_link.py）
    def _errand(self, action: str, params, ttl_ms, rid):
        if self.errand_link is None:
            return Decision(False, "unsupported", "duckd started without --errands", cause="errands_off")
        d = self.errand_link.submit(action, params, ttl_ms, rid)
        return DEFER if d is None else d

    def _do_errand_list(self, params, ttl_ms, now, rid):
        return self._errand("errand_list", params, ttl_ms, rid)

    def _do_errand_create(self, params, ttl_ms, now, rid):
        """用說的預約：只收鴨子旁邊、本機喚醒開始的對話（和 go_to 同一個在場檢查）。"""
        if self.errand_link is not None and self.missions._presence_code(now) is not None:
            return Decision(False, "not_present", "errand_create needs a conversation started at the duck")
        return self._errand("errand_create", params, ttl_ms, rid)

    def _do_errand_cancel(self, params, ttl_ms, now, rid):
        return self._errand("errand_cancel", params, ttl_ms, rid)

    def _do_errand_notice(self, params, ttl_ms, now, rid):
        return self._errand("errand_notice", params, ttl_ms, rid)

    def _do_errand_unattended_off(self, params, ttl_ms, now, rid):
        return self._errand("errand_unattended_off", params, ttl_ms, rid)

    _do_where = _do_find_person = _mission_unsupported
    _do_follow_me = _do_wait_here = _mission_unsupported

    # ================================================================ 本機入口（不在 duck-link 上）
    def _require_bus(self) -> None:
        if self.bus_lent is not None:
            raise EngageError(f"匯流排借給{self.bus_lent['holder']}（調校模式）中；結束調校（控制台按「釋放」）後才接手")

    def lend_bus(self, holder: str, pid: int, now: float) -> dict:
        """把匯流排借給舵機控制台：頭照 ADR-0014 §G 放到休息姿勢、關扭力、放開匯流排；借出期間不接手。

        腿的扭力不改（和 rest 一樣只放頭）。回傳後呼叫端要等 `body.engaged` 變 False 才算讓出來了。"""
        with self.lock:
            if self.bus_lent is not None and self.bus_lent["pid"] != pid:
                return {"ok": False, "error": f"匯流排已經借給{self.bus_lent['holder']}（PID {self.bus_lent['pid']}）"}
            was = bool(self.engaged or self.parked or getattr(self.body, "engaged", False))
            if self.bus_lent is None:
                self.bus_lent = {"holder": str(holder)[:40], "pid": int(pid), "since": round(now, 2), "was_engaged": was,
                                 # 借出前頭是 duckd 自動接手、而且沒停放：歸還時照自動接手處理（醒著時段抬回去）
                                 "was_auto": bool(self._auto_engaged and self.engaged and not self.parked),
                                 # 借出期間 duckd 拿不到舵機回讀：這幾項判斷暫停，由借用者（控制台）自己的保護負責
                                 "paused_checks": list(LEND_PAUSED_CHECKS)}
                self.last_relax = None
                log.info("匯流排借給 %s（PID %s）；頭%s", holder, pid, "放到休息姿勢後放鬆" if was else "本來就沒出力")
            started = self.rest(now, f"lend bus to {holder}") if getattr(self.body, "engaged", False) else False
            return {"ok": True, "was_engaged": self.bus_lent["was_engaged"], "resting": started}

    def reclaim_bus(self, now: float, pid: int | None = None, how: str = "returned", message: str | None = None) -> dict:
        """收回匯流排。借出前頭有出力（接手或停放）才重新接手；接手失敗照實回原因。

        借出前是自動接手（不是停放、不是手動）的，醒著時段會抬回對話姿勢（`_resume_auto_engage`）。"""
        with self.lock:
            info = self.bus_lent
            if info is None:
                return {"ok": True, "lent": False, "reengaged": False}
            if pid is not None and info["pid"] != pid:
                return {"ok": False, "error": f"匯流排是借給 PID {info['pid']}，不是 {pid}"}
            self.bus_lent = None
            log.info("收回匯流排（借給 %s）", info["holder"])
            self.bus_lend_last = {"at": round(now, 2), "how": how, "holder": info["holder"], "pid": info["pid"],
                                  "message": message or f"{info['holder']}結束調校，已還給 duckd"}
            if not info["was_engaged"]:
                return {"ok": True, "lent": True, "reengaged": False}
            try:
                self.engage(now)
            except EngageError as exc:
                return {"ok": False, "lent": True, "reengaged": False, "error": f"收回了，但重新接手頭部失敗：{exc}"}
            if info.get("was_auto") and self.features["head_auto_engage"]:
                self._resume_auto_engage(now)
            return {"ok": True, "lent": True, "reengaged": True}

    def _resume_auto_engage(self, now: float) -> None:
        """歸還匯流排後接回「自動接手」：閒置照常放開；醒著時段、沒有保護擋著就抬回對話姿勢（頭在借出時放到了休息姿勢）。

        借出前是停放或手動接手的不走這裡，照舊只在原地出力；緊急停止時 `engage` 已經拒絕。"""
        self._auto_engaged = True
        self._idle_halt = None
        self._auto_idle_since = None
        self.auto_engage.update(state="engaged", reason="")
        if self._awake_hold_wants(now) and self._awake_veto(now, self.reading) is None:
            self._begin_rise(now)

    def _lend_step(self, now: float) -> None:
        """借走匯流排的行程不在了（當掉、被停掉）：自己收回，不重新接手（頭沒人看著時不出力）。"""
        if self.bus_lent is None or now < self._lend_check_at:
            return
        if self.bus_lent.get("kind") == "gait":
            return  # 走路交接（ADR-0022）由 walk_session 自己收回並重新接手
        self._lend_check_at = now + 1.0
        if not _pid_alive(self.bus_lent["pid"]):
            info = self.bus_lent
            log.warning("借走匯流排的 %s（PID %s）不在了：收回，不重新接手", info["holder"], info["pid"])
            self.bus_lent = None
            self.bus_lend_last = {"at": round(now, 2), "how": "holder_died", "holder": info["holder"], "pid": info["pid"],
                                  "message": f"{info['holder']}異常結束（PID {info['pid']} 不在了）：已收回匯流排，頭沒有出力"}

    def _refuse_when_stopping(self) -> None:
        if self.stopping:
            raise EngageError("duckd 正在結束，不再接手")

    def engage(self, now: float) -> dict[str, float]:
        """接手身體（開匯流排、頭部出力）。失敗丟 EngageError。"""
        with self.lock:
            self._refuse_when_stopping()
            self._require_bus()
            if self.arbiter.estop_reason:
                raise EngageError(f"緊急停止鎖定中：{self.arbiter.estop_reason}")
            actual = self.body.engage()
            self.arbiter.enable_head(actual)
            self._home = dict(actual)
            self._rise_again = None
            self._idle_halt = "manual"  # 自動接手的呼叫端隨後清掉
            self.parked_since = None
            self.hold_watch.update(state="active", reason="", since=round(now, 2))
            self.reading = self.body.read(now)
            self._event("capability_changed", data={"capability": "head", "status": self.capabilities()["head"]["status"]})
            self._state_dirty = True
            return actual

    # ================================================================ 腿與姿勢（本機；不在 duck-link 上）
    def _posture_log(self, now: float, kind: str, **fields) -> None:
        entry = {"t": round(now, 3), "event": kind, **fields}
        self.posture_events.append(entry)
        log.info("posture %s %s", kind, fields)

    def engage_legs(self, now: float) -> dict:
        """接手腿（`--legs` 模式）。失敗丟 EngageError。"""
        with self.lock:
            if self.posture is None:
                raise EngageError(self.body_profile.legs_unavailable_reason() or "這個 duckd 沒有用 --legs 啟動，不能接手腿")
            self._refuse_when_stopping()
            self._require_bus()
            if self.arbiter.estop_reason:
                raise EngageError(f"緊急停止鎖定中：{self.arbiter.estop_reason}")
            actual = self.body.engage_legs()
            state = self.posture.attach(actual)
            self.reading = self.body.read(now)
            self._posture_log(now, "legs_engaged", posture=state)
            return {"legs_rad": actual, "posture": self.posture.snapshot()}

    def relax_legs(self, now: float, why: str) -> dict:
        """關掉腿的扭力（倒地後用）。回傳 body 的結果 {torque_off_confirmed, error}。失敗丟 EngageError。"""
        with self.lock:
            if self.posture is None:
                raise EngageError(self.body_profile.legs_unavailable_reason() or "這個 duckd 沒有用 --legs 啟動")
            self._require_bus()
            out = self.body.relax_legs()
            self.posture.detach()
            self.reading = self.body.read(now)
            self._posture_log(now, "legs_relaxed", reason=why, confirmed=out.get("torque_off_confirmed"),
                              error=out.get("error") or None)
            return out

    def posture_command(self, target: str, duration_s: float | None, now: float) -> dict:
        """開始蹲低（crouch）或起立（stand）。回傳 {ok, ...}；拒絕時 ok=False 並附原因。"""
        with self.lock:
            p, r, a = self.posture, self.reading, self.arbiter
            if p is None:
                return {"ok": False, "reason": "unsupported",
                        "error": self.body_profile.legs_unavailable_reason() or "duckd was not started with --legs"}
            if not r.legs_engaged or r.legs is None:
                return {"ok": False, "reason": "unsupported", "error": "legs are not engaged (duckd-ctl engage-legs)"}
            if a.estop_reason:
                return {"ok": False, "reason": "estop_latched", "error": a.estop_reason}
            if a.fallen:
                return {"ok": False, "reason": "fallen", "error": "duck is marked fallen"}
            if not r.legs_torque:
                return {"ok": False, "reason": "hardware_fault", "error": "not all leg servos have torque"}
            # 低電壓、過熱警告等 block：不開始新動作；但收手後停在半路時，允許慢慢回站姿（ADR-0020 §2.2）
            if r.block and not (target == "stand" and p.state == "holding_partial"):
                return {"ok": False, "reason": r.block[0], "error": r.block[1]}
            err = p.start(target, r.legs, duration_s)
            if err:
                return {"ok": False, "reason": "invalid", "error": err, "posture": p.snapshot()}
            self._posture_log(now, "start", target=target, recovering=p.recovering)
            return {"ok": True, "posture": p.snapshot()}

    def posture_stop(self, now: float, why: str = "stop") -> dict:
        with self.lock:
            if self.posture is None:
                return {"ok": False, "error": self.body_profile.legs_unavailable_reason() or "duckd was not started with --legs"}
            was = self.posture.state
            state = self.posture.hold()
            if was == "moving":
                self._posture_log(now, "aborted", reason=why, posture=state)
            return {"ok": True, "posture": self.posture.snapshot()}

    def posture_status(self) -> dict | None:
        if self.posture is None:
            return None
        return {**self.posture.snapshot(), "legs_engaged": self.reading.legs_engaged, "events": list(self.posture_events)[-10:]}

    def _posture_step(self, now: float, dt: float, r: BodyReading) -> dict[str, float] | None:
        p = self.posture
        if p is None:
            return None
        if not r.legs_engaged:
            if p.state != "unknown":
                p.detach()
            return None
        if p.state == "moving":
            why = None
            if self.arbiter.estop_reason or r.estop:
                why = "estop"
            elif r.block and not p.recovering:  # 回站姿的那一段不因 block 再停
                why = r.block[0]
            elif not r.legs_torque:
                why = "hardware_fault"
            if why:
                self.posture_stop(now, why)
        was = p.state
        target = p.step(dt, r.legs, now)
        if was == "moving" and p.state != "moving":
            if p.last_fault is not None:
                self._posture_log(now, "aborted", reason=p.last_fault.code, detail=p.last_fault.detail, posture=p.state)
            else:
                self._posture_log(now, "done", posture=p.state)
        return target

    def local_look(self, targets: dict[str, float], hold_s: float, now: float) -> dict:
        """本機的 look（`duckd-ctl look`，給量測與之後的試播用）：不需要 Nous 的租約，其他檢查照仲裁器。

        一樣夾限、限速；停留 hold_s 秒（0.5～30）期間對話小動作不接手（ADR-0014 補充 §F）。

        頭沒出力或停放中（A2，2026-12-19，給控制台的操控頁）：照「對話時讓頭出力」的方式自動接手
        （記成自動接手：閒置照常放開、停放，叫醒照常抬到對話姿勢），不用本機 engage（那會變 manual）。
        「對話時讓頭出力」關著時不自動接手，照舊回錯誤。回覆的 `auto_engaged` 說這一次有沒有接手。
        """
        with self.lock:
            a = self.arbiter
            if self._releasing_until is not None:
                return {"ok": False, "error": "head is being released（放回中，等放完再送）"}
            auto = False
            if not a.head_enabled:
                why = self._engage_for_local(now)
                if why:
                    return {"ok": False, "error": why}
                auto = True
            gate = a._gate(now)
            if gate is not None and gate.reason != "link_degraded":
                return {"ok": False, "error": gate.reason + (f": {gate.detail}" if gate.detail else "")}
            bad = [n for n in targets if n not in HEAD_JOINTS]
            if bad or not targets:
                return {"ok": False, "error": f"只接受 {', '.join(HEAD_JOINTS)}（收到 {bad or '沒有角度'}）"}
            if any(not math.isfinite(float(v)) for v in targets.values()):
                return {"ok": False, "error": "non-finite angle"}
            goal, clamped = a._clamp_head({n: float(v) for n, v in targets.items()})
            self._cancel_gesture("interrupted")
            self._end_tracking()
            a.local_head_goal(goal)
            hold = min(max(float(hold_s), 0.5), 30.0)
            need = max((abs(goal[n] - a.head_cmd[n]) for n in goal), default=0.0) / a.limits.head_max_speed
            self._set_hold("look", now + need + hold, "local")
            log.info("本機 look：%s，停留 %.1f 秒%s", _fmt_angles(goal), hold, "（有夾限）" if clamped else "")
            bounds = {n: [round(math.degrees(x), 1) for x in a.head_bounds(n)] for n in goal}
            return {"ok": True, "goal_deg": {n: round(math.degrees(v), 1) for n, v in goal.items()},
                    "clamped": clamped, "bounds_deg": bounds, "reach_s": round(need, 2), "hold_s": hold,
                    "auto_engaged": auto}

    def local_rise(self, now: float, auto: bool = False, hold_s: float | None = None) -> dict:
        """本機「抬到對話姿勢」（`duckd-ctl rise`；使用者 2026-12-20：移動測試時頭要抬起來，不要垂著）。

        和叫醒時一樣（`_begin_rise`）：脖子、頭同步慢慢抬（15°/s），不受接手視窗限制，接手視窗改以對話姿勢為中心；
        抬不到就放回休息姿勢、關扭力。左右與側傾不動。已經在對話姿勢附近（< 3°）就不動。
        抬完停留在對話姿勢，閒置的 presence 小動作不接手；對話一開始停留就結束、交給 presence（對話動作照常）；
        手勢會取代停留、播完交給 presence；`rest`、`release`、`stop`、急停時結束。

        - 預設（手動，`auto` 關、沒有 `hold_s`）：頭要先出力（`duckd-ctl engage`），不自己接手、不解除停放；
          停留沒有期限。
        - `auto`（ADR-0030 頁面啟動的任務）：頭沒出力或停放中，照「對話時讓頭出力」的自動接手方式接手
          （`_engage_for_local`，和操控頁 look 一樣；那個開關關著就拒絕）。自動接手的頭在停留結束、閒置後照既有規則放開。
        - `hold_s`（0～RISE_HOLD_MAX_S）：停留期限。同一個指令再送一次＝續約：已經是 rise 的停留就只延長、不動。
          有 `hold_s` 時，別人正在控制頭（look 停留、手勢、追蹤）就不動、回 `superseded`（呼叫端停止續約，不搶回來）。
        - 對話中（presence 在對話狀態）：不動，回 `conversation`（對話時頭給對話用）。

        回覆有 `reason`：`""`（開始抬）、`already`、`renewed`、`superseded`、`conversation`、`invalid`、`not_engaged`、
        `parked`、`releasing`、`estop`、`fallen`、`auto_engage_off`、`engage_failed`。
        """
        def fail(reason: str, msg: str) -> dict:
            return {"ok": False, "reason": reason, "error": msg}

        if hold_s is not None:
            if isinstance(hold_s, bool) or not isinstance(hold_s, (int, float)) or not 0 < hold_s <= RISE_HOLD_MAX_S:
                return fail("invalid", f"hold_s 要是 0～{RISE_HOLD_MAX_S:g} 秒")
        until = math.inf if hold_s is None else now + float(hold_s)
        with self.lock:
            a = self.arbiter
            deg = lambda d: {n: round(math.degrees(v), 1) for n, v in d.items()}  # noqa: E731
            if self._releasing_until is not None:
                return fail("releasing", "head is being released（放回中，等放完再送）")
            if a.estop_reason:
                return fail("estop", f"estop: {a.estop_reason}")
            if a.fallen:
                return fail("fallen", "fallen")
            if self._nav_requested(now):
                return {"ok": True, "reason": "superseded", "owner": "nav_look", "rising": False, "already": False,
                        "detail": "導航任務在看路（nav_look）：任務中頭低著看路，到點後 duckd 自己抬回對話姿勢"}
            h = self.head_hold
            if a.head_enabled and not self.parked:
                if hold_s is not None and (self.player.active or self.tracking != "none"
                                           or (h is not None and h["kind"] != "rise")):
                    return {"ok": True, "reason": "superseded", "rising": False, "already": False,
                            "owner": ("gesture" if self.player.active or h is not None and h["kind"] == "gesture"
                                      else "tracking" if self.tracking != "none" else "local"),
                            "detail": "頭正由別的來源控制（look、手勢或追蹤），不搶回來"}
                if self.presence.state in CONVERSATION_STATES:
                    return {"ok": True, "reason": "conversation", "rising": False, "already": False,
                            "detail": "對話中，頭給對話用；對話結束後再送一次會重新抬頭"}
            if self.parked or not a.head_enabled:
                if not auto:
                    if self.parked:
                        return fail("parked", "head is parked（停放中；先 duckd-ctl engage）")
                    return fail("not_engaged", "head is not engaged（先 duckd-ctl engage）")
                if not self.features["head_auto_engage"]:
                    return fail("auto_engage_off", "「對話時讓頭出力」關著，不自動接手（先 duckd-ctl engage 或打開這個開關）")
                why = self._engage_for_local(now)
                if why:
                    return fail("engage_failed", f"engage_failed:{why}")
                h = self.head_hold
            goal = {n: min(max(v, a.limits.head_range[n][0]), a.limits.head_range[n][1]) for n, v in self._talk_pose().items()}
            if self._rise is not None and self._rise.get("kind") != "look_up":
                if h is not None and h["kind"] == "rise":
                    h["until"] = until
                return {"ok": True, "reason": "renewed" if hold_s is not None else "already", "rising": True,
                        "already": True, "goal_deg": deg(self._rise["goal"])}
            far = max(abs(goal[n] - a.head_cmd[n]) for n in goal)
            leaving = self._look_up_held  # 正往（或在）抬頭看的姿勢：就算現在離對話姿勢很近也要改目標
            if far < RISE_MIN and not leaving:
                renewed = h is not None and h["kind"] == "rise"
                if renewed:
                    h["until"] = until
                else:
                    self._clear_hold("rise")
                    self._set_hold("rise", until, "local")
                return {"ok": True, "reason": "renewed" if renewed else "already", "rising": False, "already": True,
                        "goal_deg": deg(goal)}
            self._cancel_gesture("interrupted")
            self._end_tracking()
            self._clear_hold("rise")
            self._begin_rise(now, force=leaving)
            if self._rise is None:
                return fail("engage_failed", "仲裁器沒有接受抬頭（急停、跌倒或頭沒出力）")
            # 抬完停在對話姿勢，不讓閒置的 presence 小動作把頭拉回平視（idle 時 head_pitch 目標是 0）；
            # rest／release／stop／急停時照舊清掉；有 hold_s 就到期交給 presence。owner 顯示 local。
            self._set_hold("rise", until, "local")
            log.info("本機 rise：抬到對話姿勢（auto=%s、hold_s=%s）", auto, hold_s)
            return {"ok": True, "reason": "", "rising": True, "already": False, "goal_deg": deg(self._rise["goal"]),
                    "reach_s": round(self._rise["until"] - now - RISE_EXTRA_S, 2)}

    # ---------------------------------------------------------------- 看路請求（ADR-0029 §2.1，A 線 PR 5）
    def set_nav_look_head_pitch(self, deg: float) -> float:
        lo, hi = NAV_LOOK_HEAD_PITCH_RANGE_DEG
        v = min(max(float(deg), lo), hi)
        self.nav_look_pose["head_pitch"] = math.radians(v)
        return v

    def _nav_goal(self) -> dict[str, float]:
        rng = self.arbiter.limits.head_range
        return {n: min(max(v, rng[n][0]), rng[n][1]) for n, v in self.nav_look_pose.items()}

    def _nav_requested(self, now: float) -> bool:
        r = self._nav_look
        return r is not None and now < r["until"]

    def local_head_look(self, now: float, ttl_s=NAV_LOOK_TTL_MAX_S, release: bool = False, rise: bool = True,
                        source: str = "mission", pose: str | None = None) -> dict:
        """看路請求（`duckd-ctl head-look`，本機 unix socket；ADR-0029 §2.1）。

        - 導航想前進時每 0.5 s 送一次，`ttl_s` 上限 1.0（超過就夾）；不再送就在 ttl 後過期（像 drive-cmd 的 deadman）。
        - 不帶角度：看路姿勢只在 duckd 定（`nav_look_pose`，`--nav-look-head-pitch-deg`）。
        - **不會讓頭出力、不解除停放、不解除急停**：頭放鬆、停放、休息、急停時請求照收，`look.blocked` 照實回報
          （parked／relaxed／rest／estop），導航照 ADR-0029 直接失敗。
        - 優先序在本機 look 停留之下、presence 閒置動作之上；對話（wake／listening／thinking／speaking）、手勢、追蹤、
          本機 look 都在它前面。對話時頭抬回對話姿勢（對話動作照常），對話結束、請求還有效就再低頭。
        - 請求有效時：不算閒置（不會自動放開頭）、不開始追臉、rise 回 superseded（看路優先於 rise 的停留）。
        - 結束（`release: true` 或過期）：頭從看路姿勢抬回對話姿勢並停留 RISE_HOLD_MAX_S（到點後進入對話模式；
          ADR-0030 改版）。`rise: false`（導航因安全條件失敗時）不抬，交給 presence。
        - 結束時帶 `pose`（任務中停車看標籤或門口）：`look_up` 或 `dock_look`（座前對位），到固定角度 `TASK_POSES_DEG`，不看使用者設定的對話姿勢。
          導航看的時候每 0.5 s 重送同一則：已經在抬或到位就只延長停留；被對話打斷的，對話結束後收到下一則再抬。
          沒帶、或不認得的名稱照舊抬到對話姿勢。實際用了哪個、夾過後的角度在 `look.last` 的 `pose`、`goal_deg`。
        """
        with self.lock:
            if source != "mission":
                return {"ok": False, "reason": "invalid", "error": "source 只能是 mission"}
            if release:
                self._end_nav_look(now, "release", rise=bool(rise), pose=pose if isinstance(pose, str) and pose in TASK_POSES_DEG else None)
                return {"ok": True, "released": True, "look": self._look_view(now)}
            if isinstance(ttl_s, bool) or not isinstance(ttl_s, (int, float)) or not math.isfinite(ttl_s) or ttl_s <= 0:
                return {"ok": False, "reason": "invalid", "error": f"ttl_s 要是 0～{NAV_LOOK_TTL_MAX_S:g} 秒"}
            ttl = min(float(ttl_s), NAV_LOOK_TTL_MAX_S)
            new = not self._nav_requested(now)
            if new and self._nav_look is not None:
                self._end_nav_look(now, "expired", rise=False)  # 上一個已過期（tick 還沒收）：不抬，馬上接著看路
            since = now if new else self._nav_look["since"]
            self._nav_look = {"until": now + ttl, "since": since, "source": source}
            self._look_up_t = None
            if new:
                if self._rise is not None and self._rise.get("kind") == "look_up":
                    self._end_rise(now, None, "nav_look")
                if self.tracking == "face":
                    self._end_tracking()  # 導航任務中追臉不搶頭（ADR-0029 §2.1，整合線定）
                h = self.head_hold
                if h is not None and h["kind"] == "rise":
                    self._clear_hold("nav_look")  # 看路優先於 rise 的停留（ADR-0029 §2.1）
                log.info("看路請求開始（%s）：頭低到看路姿勢 head_pitch %.0f°", source,
                         math.degrees(self._nav_goal()["head_pitch"]))
            return {"ok": True, "look": self._look_view(now)}

    def _pose_goal(self, pose: str) -> dict[str, float]:
        """抬頭的目標（rad，照頭部範圍夾過）：`TASK_POSES_DEG` 裡的是任務中停車看的固定姿勢，其他＝使用者設定的對話姿勢。"""
        want = {n: math.radians(v) for n, v in TASK_POSES_DEG[pose].items()} if pose in TASK_POSES_DEG else self._talk_pose()
        rng = self.arbiter.limits.head_range
        return {n: min(max(v, rng[n][0]), rng[n][1]) for n, v in want.items()}

    def up_pitch_deg(self, pose: str = "talk") -> float:
        """這個姿勢脖子＋頭合計抬多高（度，夾過範圍後）。出發前檢查用。"""
        goal = self._pose_goal(pose)
        return math.degrees(goal["neck_pitch"] + goal["head_pitch"])

    def pose_off_deg(self, pose: str) -> float | None:
        """這個固定姿勢被頭部範圍夾掉多少（度，最多的那一軸）；不認得的名稱是 None。出發前檢查用。"""
        if pose not in TASK_POSES_DEG:
            return None
        goal = self._pose_goal(pose)
        return max(abs(math.degrees(goal[n]) - v) for n, v in TASK_POSES_DEG[pose].items())

    def _leave_look_up(self, now: float, rise: bool) -> None:
        """離開任務中抬頭看的姿勢。`rise`＝去對話姿勢；否則停在原地交給 presence。呼叫端拿著鎖。
        頭正在放下、放鬆、停放、急停時只忘掉這件事，不動頭（不能把放下的動作改成抬頭）。"""
        self._look_up_held = None
        if not self._can_raise():
            return
        if self._rise is not None and self._rise.get("kind") == "look_up":
            self._end_rise(now, None, "look_up_end")
        if self.head_hold is not None and self.head_hold["kind"] == "rise":
            self._clear_hold("look_up_end")
        if self.head_hold is None:
            self.presence_motion = True
        if rise:
            self._begin_rise(now, force=True)

    def _look_up_step(self, now: float) -> None:
        """每圈：有人開始對話，或停留到期（導航沒再接手）→ 回對話姿勢。頭放鬆、停放、急停時只忘掉這件事，之後不會自己動。"""
        if not self._can_raise():
            self._look_up_held = None
        elif self.player.active or self.tracking != "none" or (self.head_hold is not None and self.head_hold["kind"] != "rise"):
            pass  # 手勢、追蹤、本機 look 用著頭：等它結束
        elif self.presence.state in CONVERSATION_STATES:
            self._leave_look_up(now, rise=True)
        elif self._nav_requested(now):
            pass  # 導航又要看路：由看路那一層低頭
        elif self.head_hold is None or now >= self.head_hold["until"]:
            self._leave_look_up(now, rise=self._nav_rise_veto(now) is None)

    def _can_raise(self) -> bool:
        a = self.arbiter
        return (a.head_enabled and not self.parked and self._releasing_until is None
                and not a.estop_reason and not a.fallen)

    def _look_up_block(self, now: float) -> str | None:
        """現在不能抬頭看的原因（名稱同 `look.blocked`、`rise_veto`，另有 `time_limit`）；None＝可以。"""
        a, h = self.arbiter, self.head_hold
        if a.estop_reason:
            return "estop"
        if a.fallen:
            return "fallen"
        if self._releasing_until is not None:
            return "rest"
        if self.parked:
            return "parked"
        if not a.head_enabled:
            return "relaxed"
        if (veto := self._nav_rise_veto(now)) is not None:
            return veto
        if self.presence.state in CONVERSATION_STATES:
            return "conversation"
        if self.player.active or (h is not None and h["kind"] == "gesture"):
            return "gesture"
        if self.tracking != "none":
            return "tracking"
        if h is not None and h["kind"] != "rise":
            return "local"
        if self._look_up_t is not None and now - self._look_up_t[0] >= LOOK_UP_MAX_S:
            return "time_limit"
        return None

    def _look_up(self, now: float, pose: str) -> str | None:
        """到（或留在）任務中停車看的姿勢 `pose`；重送也走這裡。對話、手勢、追蹤、本機 look 用著頭時不搶，
        不會讓放鬆的頭出力。回傳沒抬的原因；None＝頭在這個姿勢或正往那裡去。呼叫端拿著鎖。"""
        t = self._look_up_t
        self._look_up_t = (now if t is None or now - t[1] > LOOK_UP_HOLD_S else t[0], now)
        why = self._look_up_block(now)
        if why is not None:
            return why
        if self._look_up_held != pose:
            # 離目標很近也要下指令：頭可能才剛開始往對話姿勢走，不改目標它會繼續走開
            self._begin_rise(now, goal=self._pose_goal(pose), kind="look_up", force=True)
            if self._rise is None or self._rise["kind"] != "look_up":
                return "refused"
            self._look_up_held = pose
        self._set_hold("rise", min(now + LOOK_UP_HOLD_S, self._look_up_t[0] + LOOK_UP_MAX_S), "local")
        return None

    def _look_up_again(self, now: float, pose: str) -> None:
        """沒有看路請求時收到抬頭看＝重送。真的再抬、或擋下的原因變了，才改 `look.last`。"""
        was, last = self._look_up_held == pose, self.nav_look_last or {}
        why = self._look_up(now, pose)
        if why is None and was or why is not None and why == last.get("blocked"):
            return
        goal = {n: round(math.degrees(v), 1) for n, v in self._pose_goal(pose).items()}
        self.nav_look_last = {"at": round(now, 2), "why": "again", "rise": why is None,
                              "rise_veto": self._nav_rise_veto(now) if why is not None else None, "seconds": 0.0,
                              "pose": pose if why is None else None, "goal_deg": goal if why is None else None, "blocked": why}
        log.info("任務中停車看（%s）：%s", pose, "再到位一次" if why is None else f"頭沒有動（{why}）")

    def _end_nav_look(self, now: float, why: str, rise: bool, pose: str | None = None) -> None:
        """看路請求結束。頭往看路姿勢走過（接手視窗改到看路姿勢）就抬回對話姿勢（`pose`：任務中停車看的固定姿勢）並停留；
        否則交給 presence。呼叫端拿著鎖。"""
        req = self._nav_look
        if req is None:
            if pose is not None and rise:
                self._look_up_again(now, pose)
                return
            self._look_up_t = None
            if self._look_up_held:  # 抬頭看的途中任務結束：不留在抬頭看的姿勢
                up = rise and self._can_raise() and self._nav_rise_veto(now) is None
                self._leave_look_up(now, rise=up)
                if up and self.presence.state not in CONVERSATION_STATES and self.head_hold is None:
                    self._set_hold("rise", now + RISE_HOLD_MAX_S, "local")
            return
        self._nav_look = None
        held, self._nav_pose_held = self._nav_pose_held, False
        if self._rise is not None and self._rise.get("kind") == "nav":
            self._end_rise(now, None, "nav_look_end")
        can = self._can_raise()
        safety = self._nav_rise_veto(now)  # 過期（runner 當掉）也擋得到：不靠 runner 記得帶 rise:false
        raised, look_up, pose = False, pose is not None, pose or "talk"
        goal = self._pose_goal(pose)
        blocked = None
        if look_up:
            blocked = self._look_up(now, pose) if rise else None
            raised = rise and blocked is None
        elif rise and held and can and safety is None:
            self._begin_rise(now)
            if self._rise is not None:
                raised = True
                if self.presence.state not in CONVERSATION_STATES and self.head_hold is None:
                    # 到點後抬頭進入對話模式（使用者 2026-12-21）；停多久照 rise 的上限，之後交給 presence、照既有規則放開
                    self._set_hold("rise", now + RISE_HOLD_MAX_S, "local")
        if not raised and self.head_hold is None:
            self.presence_motion = True
        self.nav_look_last = {"at": round(now, 2), "why": why, "rise": raised, "rise_veto": safety if rise and (held or look_up) else None,
                              "seconds": round(now - req["since"], 2), "pose": pose if raised else None,
                              "goal_deg": {n: round(math.degrees(v), 1) for n, v in goal.items()} if raised else None,
                              "blocked": blocked}
        log.info("看路請求結束（%s）：%s", why, "交給 presence" if not raised else
                 f"到任務中停車看的姿勢（{pose}）" if look_up else "抬回對話姿勢")

    def _nav_rise_veto(self, now: float) -> str | None:
        """看路結束時不抬頭的安全原因（duckd 自己判斷；C 線、J 線、整合線 2026-12-21）。None＝可以抬。

        行駛低電壓停車保持期、履帶安全停車（IMU、堵轉、過熱…，下次 drive-start 前都在 fault）、頭部的電壓或溫度保護、
        電池預警或危險：不再多出一次抬頭出力，交給 presence（之後照既有規則放開）。急停、跌倒另外在呼叫端擋。"""
        t = self.tracks
        if t is not None:
            if t._low_v_held(now, "mission") is not None:  # 舵機低電壓與 Pi 欠壓都算
                return "low_voltage"
            if t.fault:
                return "drive_fault"
        r = self.reading
        if r is not None and r.block:
            return f"head_block:{r.block[0]}"
        b = getattr(self, "battery", None)
        if b is not None and b.level != "ok":
            return f"battery_{b.level}"
        return None

    def _nav_step(self, now: float) -> None:
        """頭部仲裁鏈的看路層：還沒低頭就同步慢慢低到看路姿勢（不受接手視窗限制，視窗改以看路姿勢為中心）；
        到了就一直送看路姿勢（本機，不需要 Nous 租約）。"""
        a = self.arbiter
        goal = self._nav_goal()
        if not self._nav_pose_held:
            self._nav_pose_held, self._look_up_held = True, None
            far = max(abs(goal[n] - a.head_cmd[n]) for n in goal)
            if far >= RISE_MIN:
                self._begin_rise(now, goal=goal, kind="nav")
                if self._rise is not None:
                    return
        a.stream_head(goal, now, local=True)

    def _look_view(self, now: float) -> dict:
        """status `head.look`（ADR-0029 §2.1）：看路請求的狀態。`at_pose` 由 duckd 判斷（容差只在這裡）。"""
        a, r, h = self.arbiter, self.reading, self.head_hold
        req = self._nav_requested(now)
        goal = self._nav_goal()
        at = None
        if r is not None and r.head is not None:
            at = all(abs(r.head[n] - goal[n]) <= NAV_LOOK_TOL for n in goal if n in r.head)
        blocked = None
        if req:
            if a.estop_reason:
                blocked = "estop"
            elif self._releasing_until is not None:
                blocked = "rest"
            elif self.parked:
                blocked = "parked"
            elif not a.head_enabled:
                blocked = "relaxed"
            elif self.presence.state in CONVERSATION_STATES:
                blocked = "conversation"
            elif self.player.active or (h is not None and h["kind"] == "gesture"):
                blocked = "gesture"
            elif self.tracking != "none":
                blocked = "tracking"
            elif h is not None:
                blocked = "local"
        return {"requested": req, "active": req and blocked is None, "source": self._nav_look["source"] if req else None,
                "target_deg": {n: round(math.degrees(v), 1) for n, v in goal.items()},
                "at_pose": at, "tol_deg": round(math.degrees(NAV_LOOK_TOL), 1), "blocked": blocked,
                "expires_in_s": round(self._nav_look["until"] - now, 2) if req else None,
                "last": self.nav_look_last}

    def _engage_for_local(self, now: float) -> str | None:
        """本機 look 要動頭但頭沒出力／停放中：照自動接手的方式接手。回傳錯誤原因（None＝接手了）。呼叫端拿著鎖。"""
        if not self.features["head_auto_engage"]:
            return "head is not engaged：「對話時讓頭出力」關著，不自動接手（先 duckd-ctl engage）"
        if self.arbiter.estop_reason:
            return f"estop: {self.arbiter.estop_reason}"
        if self.arbiter.fallen:
            return "fallen"
        block = self.reading.block if self.reading is not None else None
        if block:
            return f"{block[0]}: {block[1]}"
        try:
            self.engage(now)
        except EngageError as exc:
            return str(exc)
        self._auto_engaged = True
        self._idle_halt = None
        self._auto_idle_since = None
        self.auto_engage["engages"] += 1
        self.auto_engage.update(state="engaged", reason="local look")
        log.info("本機 look：頭沒有出力，照對話的方式自動接手")
        return None

    def head_view(self, now: float) -> dict:
        """status 的 `head`（給控制台操控頁）：實際角度、目標、誰在控制頭、停留到期、範圍、限速。"""
        a, r = self.arbiter, self.reading
        h = self.head_hold
        if a.estop_reason:
            owner = "estop"
        elif self._releasing_until is not None:
            owner = "rest"
        elif self.parked:
            owner = "parked"
        elif not a.head_enabled:
            owner = "relaxed"
        elif self.player.active or (h is not None and h["kind"] == "gesture"):
            owner = "gesture"
        elif h is not None and h.get("request_id") == "local":
            owner = "local"
        elif self._nav_requested(now) and self.presence.state not in CONVERSATION_STATES and self.tracking == "none":
            owner = "nav_look"
        else:
            owner = "conversation"
        until = None if h is None or h.get("until") in (None, math.inf) else round(max(h["until"] - now, 0.0), 2)
        deg = lambda d: {n: round(math.degrees(d[n]), 1) for n in HEAD_JOINTS if n in d}  # noqa: E731
        return {
            "owner": owner,
            "actual_deg": deg(r.head) if r is not None and r.head is not None else None,
            # 讀回時間（time.monotonic() 時鐘，和 drive-status 的 heading.t 同一個；ADR-0029 §2.1）
            "actual_t": (None if r is None or r.head is None or self._reading_t is None
                         else round(self._reading_t - (r.head_age_ms or 0) / 1000.0, 3)),
            "goal_deg": deg(a.head_goal) if a.head_enabled else None,
            "hold_until_s": until,
            "bounds_deg": {n: [round(math.degrees(x), 1) for x in a.head_bounds(n)] for n in HEAD_JOINTS},
            "max_speed_deg_s": round(math.degrees(a.limits.head_max_speed), 1),
            "auto_engage": self.auto_engage["state"],
            "look": self._look_view(now),
        }

    def begin_release(self, now: float, relax: bool = False, why: str = "") -> bool:
        """開始釋放（ADR-0014 §G）。

        - `relax=False`（對話後的自動放開、試播結束、本機 release）：頭以限速回到接手時的位置，然後**停放**：
          扭力保持、匯流排開著、duckd 繼續讀電壓與溫度；閒置 `park_idle_s`、低電壓、過熱時自己 `rest`。
        - `relax=True`（rest）：頭慢慢放到休息姿勢，到位（或逾時）後關頭部扭力、放開匯流排。
        """
        with self.lock:
            if self.posture is not None:
                self.posture_stop(now, "release")
            if self.tracks is not None:
                self.tracks.stop(now, f"release: {why}")  # 頭回位期間履帶照減速斜坡停下（通常 0.2 s 內停穩、關扭力）
            if not self.reading.engaged and not getattr(self.body, "engaged", False):
                return False
            self._nav_pose_held, self._look_up_held = False, None  # 頭要回位／休息：之後請求還在就重新低頭
            if self.parked and not relax:
                return False  # 已經停放
            if self._releasing_until is not None and (self._release_relax or not relax):
                return True  # 已經在放
            self._cancel_gesture("interrupted")
            self._end_tracking()
            self.presence_motion = False
            self._rise_again = None
            self._clear_hold("release")
            if self._rise is not None:
                self._end_rise(now, None, "release")
            if self.parked:  # 停放中：暫時接回控制，才能慢慢放下
                self.parked_since = None
                self.arbiter.enable_head(self.reading.head or self.body.read(now).head or {}, window=False)
            target = (self.rest_pose or self._home) if relax else self._home
            self._release_target = dict(target) if target else None
            self._release_relax = relax
            self._releasing_until = now + (REST_TIMEOUT_S if relax else RELEASE_TIMEOUT_S)
            if relax:
                self.hold_watch.update(state="resting", reason=why, since=round(now, 2))
                log.info("頭部放到休息姿勢後放鬆（%s）%s", why or "—", "" if self.rest_pose else "；還沒設休息姿勢，用接手時的位置")
            if self._release_target:
                if relax:
                    self.arbiter.rest_goal(self._release_target, REST_SPEED)
                else:
                    self.arbiter.local_head_goal(self._release_target)
            return True

    def tracks_active(self) -> bool:
        """履帶有在出力（ready 或 stopping）。對話結束自動放開、停放閒置放下頭都等它回到 off（停著 10 s 自己關扭力）。
        低電壓、過熱、緊急停止照舊立刻放（安全優先）。"""
        return self.tracks is not None and self.tracks.state != "off"

    def halt_tracks(self, why: str) -> None:
        """放開匯流排之前：履帶還沒停穩就直接寫 0、關扭力（TrackDrive.halt_now），狀態回 off，
        之後的控制迴圈不會再去要匯流排、也不會記一筆「匯流排不在 duckd 手上」的誤導 fault。"""
        if self.tracks is not None:
            self.tracks.halt_now(why)

    def _finish_release(self, now: float) -> None:
        self._releasing_until = None
        relax, self._release_relax = self._release_relax, False
        try:
            if relax or self.arbiter.estop_reason:
                self.halt_tracks("release bus")
                self.body.release(relax=True)
                lr = getattr(self.body, "last_release", None) or {}
                self.last_relax = {"at": round(now, 2), "reached_rest": self._release_reached if relax else None,
                                   "torque_off_confirmed": lr.get("torque_off_confirmed"), "error": lr.get("error", "")}
                self._release_reached = None
                self.parked_since = None
                reason = self.hold_watch.get("reason") or ("estop" if self.arbiter.estop_reason else "")
                self.hold_watch.update(state="relaxed", since=round(now, 2), last_relax_reason=reason)
                self.hold_watch["relaxes"] += 1
                log.info("頭部已放鬆（扭力關、匯流排放開）：%s", reason or "—")
            else:
                # 停放：扭力保持、匯流排不放，duckd 繼續讀電壓與溫度（ADR-0014 §G）。腿不再送目標（同以前的 release）
                if getattr(self.body, "legs_engaged", False):
                    self.body.legs_engaged = False
                self.parked_since = now
                self.hold_watch.update(state="parked", reason="", since=round(now, 2))
                log.info("頭部停放：扭力保持，繼續監看電壓與溫度；%d 秒沒有對話就放到休息姿勢", self.park_idle_s)
        finally:
            self.arbiter.disable_head()
            self.reading = self.body.read(now)
            self._event("capability_changed", data={"capability": "head", "status": "unsupported"})
            self._state_dirty = True

    def _park_step(self, now: float, r: BodyReading) -> None:
        """停放中的監看：低電壓、過熱、讀不到、緊急停止、閒置太久 → 放到休息姿勢、關扭力。"""
        if self.parked_since is None or self._releasing_until is not None:
            return
        if getattr(self.arbiter, "_halt_pending", False):
            return  # block 剛出現：仲裁器這一圈會先停下所有目標；下一圈再開始放，才不會被蓋掉
        if not r.engaged:
            self.parked_since = None
            self.hold_watch.update(state="relaxed", reason="bus closed", since=round(now, 2))
            return
        why = None
        if r.estop:
            why = f"estop: {r.estop}"
        elif r.block:
            why = f"{r.block[0]}: {r.block[1]}"
        elif (self.presence.state not in CONVERSATION_STATES and now - self.parked_since >= self.park_idle_s
              and not self.tracks_active()):  # 履帶在開時不因閒置放下頭（放下會關匯流排、履帶跟著停）
            why = f"idle {int(self.park_idle_s)} s"
        if why:
            log.warning("停放中：%s → 放到休息姿勢、放鬆", why)
            if r.estop:  # 舵機控制台核心已經放鬆了：直接關匯流排
                self._release_relax = True
                self.hold_watch["reason"] = why
                self._finish_release(now)
            else:
                self.rest(now, why)

    @property
    def engaged(self) -> bool:
        """duckd 在控制頭部（停放時不算：匯流排開著、扭力保持，但不接受動作）。"""
        return self.reading.engaged and self.parked_since is None

    @property
    def parked(self) -> bool:
        return self.parked_since is not None

    def begin_shutdown(self, now: float, why: str = "duckd stopping") -> bool:
        """要結束程式了：把頭放到休息姿勢後放鬆，而且從現在起**不再接手**（自動或本機指令都不行）。

        2026-12-24 實機：放鬆 0.3 s 後，醒著時段的自動抬頭又接手，程式接著結束，頭的扭力開著沒人看管。
        """
        with self.lock:
            self.stopping = True
            return self.rest(now, why)

    def rest(self, now: float, why: str) -> bool:
        """把頭慢慢放到休息姿勢，再關頭部扭力、放開匯流排（閒置、低電壓、過熱、停止服務、本機 duckd-ctl rest）。"""
        return self.begin_release(now, relax=True, why=why)

    def local_estop(self, reason: str, now: float) -> None:
        with self.lock:
            self.arbiter.estop(reason, now)
            if self.posture is not None:
                self.posture_stop(now, "estop")
            self._cancel_gesture("estop")
            self._end_tracking()
            if self.walk is not None:
                self.walk.forward_estop(reason, now)  # 走路中匯流排在步態 host 手上：轉給它（ADR-0022 §2.5）
            if self.tracks is not None:
                self.tracks.estop(reason, now)  # 照減速斜坡停下、鎖住（再一次就直接關扭力）
            if hasattr(self.body, "estop"):
                self.body.estop(reason)

    def local_clear_estop(self) -> bool:
        with self.lock:
            if hasattr(self.body, "reset_estop"):
                self.body.reset_estop()
            return self.arbiter.clear_estop_local()

    # ================================================================ 鴨子設定（本機；不在 duck-link 上）
    def apply_settings(self, values: dict) -> dict:
        """套用鴨子設定（ADR-0019）裡可以即時生效的項目，回傳實際在用的值（key 同設定的 key）。

        值的範圍由 `duck_settings.schema` 檢查過；這裡只認得的 key 才用，其他忽略。安全上限不從這裡來。
        """
        with self.lock:
            self.photos.configure(values.get("camera.photo"), values.get("camera.photo_per_talk"))  # 放最前面：後面出錯也關得掉
            for name in self.features:
                v = values.get(f"features.{name}")
                if isinstance(v, bool):
                    self.features[name] = v
            self._apply_volts(values)
            self.drive_moves.set_speed_cm_s(values.get(SPEED_KEY))  # 用說的前進、後退；沒有這個 key 就用預設
            self.drive_moves.set_limits(values)  # 用說的每次最多走多遠、轉多少
            neck, head = values.get("head.rest.neck_pitch_deg"), values.get("head.rest.head_pitch_deg")
            if all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in (neck, head)):
                # 休息姿勢（設定頁「機體量測值」）：範圍由 schema 檢查過，這裡再夾一次到 rest_range
                rng = rest_range(self.arbiter.limits.head_range)
                self.rest_pose = {"neck_pitch": min(max(math.radians(neck), rng["neck_pitch"][0]), rng["neck_pitch"][1]),
                                  "head_pitch": min(max(math.radians(head), rng["head_pitch"][0]), rng["head_pitch"][1]),
                                  "head_yaw": 0.0, "head_roll": 0.0}
            ra = values.get("head.rest_after_min")
            if isinstance(ra, (int, float)) and not isinstance(ra, bool) and math.isfinite(ra):
                total = min(max(float(ra), REST_AFTER_MIN_RANGE[0]), REST_AFTER_MIN_RANGE[1]) * 60.0
                self.auto_release_idle_s = min(AUTO_RELEASE_IDLE_S, total)
                self.park_idle_s = total - self.auto_release_idle_s
            tn = values.get("head.talk_neck_pitch_deg")
            if isinstance(tn, (int, float)) and not isinstance(tn, bool) and math.isfinite(tn):
                self.talk_neck = math.radians(min(max(float(tn), -18.0), 40.0))
            bw = values.get("eyes.low_battery_warn_v")
            if isinstance(bw, (int, float)) and not isinstance(bw, bool) and math.isfinite(bw):
                self.battery.set_warn_v(bw)
            for key, fn in (("head.awake_start", lambda v: self.awake.set_window(start=v)),
                            ("head.awake_end", lambda v: self.awake.set_window(end=v))):
                v = values.get(key)
                if isinstance(v, str):
                    try:
                        fn(v)
                    except ValueError:
                        log.warning("設定 %s 格式不對：%r（維持原本的值）", key, v)
            num = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None  # noqa: E731
            self.glance.set_amplitude(yaw_deg=num(values.get("head.glance_yaw_deg")),
                                      pitch_deg=num(values.get("head.glance_pitch_deg")))
            ws = values.get("audio.wake_silence_s")
            if isinstance(ws, (int, float)) and not isinstance(ws, bool) and math.isfinite(ws):
                self.wake_silence_s = int(min(max(round(ws), WAKE_SILENCE_RANGE_S[0]), WAKE_SILENCE_RANGE_S[1]))
            for key, name in MEMORY_KEYS.items():
                if isinstance(values.get(key), bool):
                    self.memory[name] = values[key]
            tp = values.get("head.talk_pitch_deg")
            if isinstance(tp, (int, float)) and not isinstance(tp, bool) and math.isfinite(tp):
                self.talk_pitch = math.radians(min(max(float(tp), 0.0), 30.0))
            lh = values.get("head.look_hold_s")
            if isinstance(lh, (int, float)) and not isinstance(lh, bool) and math.isfinite(lh):
                self.look_hold_s = min(max(float(lh), LOOK_HOLD_RANGE_S[0]), LOOK_HOLD_RANGE_S[1])
            amp = values.get("head.presence_amplitude")
            if isinstance(amp, (int, float)) and not isinstance(amp, bool):
                self.presence_amplitude = min(1.0, max(0.0, float(amp)))
            cfg = self.sound.cfg
            num = lambda key, cur: float(values[key]) if isinstance(values.get(key), (int, float)) and not isinstance(values.get(key), bool) else cur  # noqa: E731
            self.sound.cfg = replace(
                cfg,
                deadzone=math.radians(num("hearing.deadzone_deg", math.degrees(cfg.deadzone))),
                settle_s=num("hearing.settle_s", cfg.settle_s),
                recenter_s=num("hearing.recenter_s", cfg.recenter_s),
                min_confidence=num("hearing.min_confidence", cfg.min_confidence),
            )
            if self.eyes is not None:
                b, fps, fps_rest = values.get("eyes.brightness"), values.get("eyes.fps"), values.get("eyes.fps_rest")
                if isinstance(b, (int, float)) and not isinstance(b, bool):
                    self.eyes.set_brightness(float(b))
                if isinstance(fps, (int, float)) and not isinstance(fps, bool):
                    self.eyes.set_fps(float(fps))
                if isinstance(fps_rest, (int, float)) and not isinstance(fps_rest, bool):
                    self.eyes.set_fps_rest(float(fps_rest))
                blink = values.get("eyes.auto_blink")
                if isinstance(blink, bool):  # 沒有這個 key、型別不對：維持原本的（預設開）
                    self.eyes.set_auto_blink(blink)
                festive = values.get("eyes.festive")
                if isinstance(festive, bool):
                    self.festive.enabled = festive
                ring = {f: values[k] for k, f in self.eyes.RING_KEYS.items() if k in values}
                if ring:  # 鏡頭開著的提示不受這些影響（duck_eyes.status.ring_spec）
                    self.eyes.set_ring_style(**ring)
                for key, setter in self.eyes.REFRESH_KEYS.items():  # 螢幕定期重新初始化（設定頁的值蓋過啟動參數）
                    v = values.get(key)
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        getattr(self.eyes, setter)(float(v))
            if self.projector is not None:
                self.projector.configure(values)
            else:
                self._projector_unused = {k: v for k, v in values.items() if k.startswith("projector.")}
            for state in self.expression_map:
                name = values.get(f"eyes.presence.{state}")
                if isinstance(name, str) and (self.eyes is None or self.eyes.known(name)):
                    self.expression_map[state] = name
            if not self.features["track_sound"] and self.tracking == "sound":
                self._event("tracking_lost", reason="disabled", data={"target": "sound"})
                self.tracking = "none"
            if not self.features["gestures"]:
                self._cancel_gesture("interrupted")
            self._state_dirty = True
            return self.settings_applied()

    def _apply_volts(self, values: dict) -> None:
        """電壓門檻（`volt_limits`）。安全門檻同時給電池監看與身體後端，兩邊一定一樣。"""
        self.volts.configure(values)
        self.auto_off.configure(values)
        self.battery.refuse_v = self.volts.refuse_v
        if hasattr(self.body, "volt_refuse_v"):
            self.body.volt_refuse_v = self.volts.refuse_v
        if values.get(DRIVE_STOP_KEY) is None:
            return  # 沒給就維持啟動參數的值
        v = volts_in(values[DRIVE_STOP_KEY], LOW_V_RANGE_V, LOW_V_STOP_DEFAULT_V)
        if self.tracks is not None:
            self.tracks.set_low_voltage_stop_v(v)
        else:
            self._drive_stop_unused = v

    def settings_applied(self) -> dict:
        cfg = self.sound.cfg
        out = {f"features.{k}": v for k, v in self.features.items()}
        if self.rest_pose is not None:
            out["head.rest.neck_pitch_deg"] = round(math.degrees(self.rest_pose["neck_pitch"]), 1)
            out["head.rest.head_pitch_deg"] = round(math.degrees(self.rest_pose["head_pitch"]), 1)
        out.update({
            SPEED_KEY: self.drive_moves.speed_cm_s,
            **self.drive_moves.limits_applied(),
            VOICE_START_KEY: self.volts.voice_start_v,
            NAV_START_KEY: self.volts.nav_start_v,
            REFUSE_KEY: self.volts.refuse_v,
            AUTO_OFF_KEY: self.auto_off.enabled,
            AUTO_OFF_VOLT_KEY: self.auto_off.off_v,
            DRIVE_STOP_KEY: round(self.tracks.low_v_stop_v, 2) if self.tracks is not None else self._drive_stop_unused,
            "camera.photo": self.photos.enabled,
            "camera.photo_per_talk": self.photos.limit,
            "head.presence_amplitude": self.presence_amplitude,
            "head.talk_pitch_deg": round(math.degrees(self.talk_pitch), 1),
            "head.look_hold_s": self.look_hold_s,
            "head.talk_neck_pitch_deg": round(math.degrees(self.talk_neck), 1),
            "head.rest_after_min": round((self.auto_release_idle_s + self.park_idle_s) / 60.0, 2),
            "audio.wake_silence_s": self.wake_silence_s,
            **{key: self.memory[name] for key, name in MEMORY_KEYS.items()},
            "eyes.low_battery_warn_v": round(self.battery.warn_v, 2),
            "head.awake_start": self.awake.window_text()[0],
            "head.awake_end": self.awake.window_text()[1],
            "head.glance_yaw_deg": round(math.degrees(self.glance.yaw_max), 1),
            "head.glance_pitch_deg": round(math.degrees(self.glance.pitch_max), 1),
            "hearing.deadzone_deg": round(math.degrees(cfg.deadzone), 6),
            "hearing.settle_s": cfg.settle_s,
            "hearing.recenter_s": cfg.recenter_s,
            "hearing.min_confidence": cfg.min_confidence,
        })
        out.update({f"eyes.presence.{k}": v for k, v in self.expression_map.items()})
        if self.eyes is not None:  # 沒有眼睛渲染時不回報：設定頁就不會說「已生效」
            out["eyes.brightness"] = self.eyes.brightness
            out["eyes.fps"] = int(round(self.eyes.fps))
            out["eyes.fps_rest"] = int(round(self.eyes.fps_rest))
            out["eyes.auto_blink"] = self.eyes.auto_blink
            out["eyes.festive"] = self.festive.enabled
            out.update(self.eyes.ring_settings())
            out.update(self.eyes.refresh_settings())
        out.update(self._projector_settings())
        return out

    def _projector_settings(self) -> dict:
        """沒有 `--projector` 也回報收到的值，設定頁才說得出為什麼沒有效果，不會說成程式太舊。"""
        return self.projector.settings.to_values() if self.projector is not None else self._projector_unused

    def settings_inactive(self) -> dict[str, str]:
        """設定讀到了、但現在不會有效果的項目與原因（設定頁顯示用；誠實規則：不要讓「已生效」誤導）。"""
        out: dict[str, str] = {}
        r = self.reading
        head_keys = ("presence_head_motion", "speaking_bob", "gestures", "track_sound")
        if not self.engaged:
            if self.features["head_auto_engage"]:
                why = "頭部現在沒有出力：開著「對話時讓頭出力」，對話開始時才會接手"
                if self.auto_engage["state"] == "blocked":
                    why = f"頭部沒有出力：自動接手失敗（{self.auto_engage['reason']}）"[:180]
            else:
                why = "頭部沒有出力：duckd 沒有接手頭部（「對話時讓頭出力」關著），這些現在不會動"
            for k in head_keys:
                if self.features[k]:
                    out[f"features.{k}"] = why
        if self.features["speaking_bob"] and "features.speaking_bob" not in out and self.speech_level_seen == 0:
            out["features.speaking_bob"] = "還沒收到說話音量（speech_level）：Nous 目前沒有送，說話時頭不會點"
        if self.features["track_sound"] and "features.track_sound" not in out:
            src = self.percept.source("sound", 5.0) if self.percept else None
            if src is None or not src.ok:
                out["features.track_sound"] = "聽聲轉頭的來源（duck-doa）沒有在跑"
        if self.features["ignore_behind_docked"] and self.docked_charging is None:
            out["features.ignore_behind_docked"] = (
                "現在不知道有沒有在充電" + ("（Nous 沒有送過充電座插座的狀態）" if self.dock.report is None else "")
                + "：背後的聲音照舊會跟著轉")
        if self.features["voice_move"] and not self.drive_moves.available:
            out["features.voice_move"] = "duckd 沒有開履帶（--tracks）或沒有和 duck-voice 的通道：不能用說的移動"
        out.update(self.volts.inactive(self.battery.warn_v, None if self.tracks is None else self.tracks.low_v_stop_v))
        if self.features["low_battery_alert"]:
            if self.eyes is None:
                out["features.low_battery_alert"] = "duckd 沒有開眼睛渲染：不會顯示"
            elif self._rest_blind():
                out["features.low_battery_alert"] = self._rest_blind() + "：這段時間不會新觸發警示"
        if self.auto_off.enabled:
            why_off = self.auto_off.unavailable() or self._rest_blind()
            if why_off:
                out[AUTO_OFF_KEY] = out[AUTO_OFF_VOLT_KEY] = why_off
        else:
            out[AUTO_OFF_VOLT_KEY] = "「電量過低時自動關機」關著"
        if self.projector is not None and self.projector.settings.enabled:
            why = self.projector.view()["why"]
            if why:
                out["projector.enabled"] = "現在不能投影：" + why
        out.update({k: "duckd 沒有打開投影功能（--projector）" for k in self._projector_unused})
        why_photo = self.photos.inactive(self.photos.clock())
        if why_photo:
            out["camera.photo"] = why_photo
        why_ws = self.wake_silence_inactive()
        if why_ws:
            out["audio.wake_silence_s"] = why_ws
        out.update(self.memory_inactive())
        if self.eyes is not None and self.eyes.panel_kind != "gc9a01":
            for key in self.eyes.REFRESH_KEYS:
                out[key] = f"實體眼睛螢幕沒有在用（{self.eyes.panel_kind}），重新初始化不會做"
        return out

    def wake_silence_inactive(self) -> str | None:
        """喚醒後等待秒數還沒在 Nous 生效的原因；None＝Nous 回報它在用的值和 duckd 送出的一樣。

        計時的是 Nous，所以只有 Nous 在自己的 hello 帶回 wake_silence_s 才算數（誠實規則：不寫成已生效）。"""
        if not self.connected:
            return f"Nous 沒有連上：連上時會送出 {self.wake_silence_s} 秒，要等 Nous 回報才算生效"
        if self.peer is None:
            return f"已送出 {self.wake_silence_s} 秒，還沒收到 Nous 的 hello，不知道它有沒有套用"
        nous = self.peer.get("wake_silence_s")
        if nous is None:
            return "Nous 沒有回報支援這個設定（還是舊版）：通話照 Nous 自己的預設時間結束"
        if nous != self.wake_silence_s:
            return f"已送出 {self.wake_silence_s} 秒給 Nous，Nous 回報現在用 {nous} 秒（等它套用）"
        return None

    def memory_inactive(self) -> dict[str, str]:
        """記憶的開關還沒在 Nous 生效、或開著但現在不能用的原因。

        執行的是 Nous：它在自己的 hello 帶回同樣的值才算套用；開著的時候，還要它說記憶能用（status＝ready）。"""
        word = lambda on: "開" if on else "關"  # noqa: E731
        nous = (self.peer or {}).get("memory")
        out: dict[str, str] = {}
        for key, name in MEMORY_KEYS.items():
            want = self.memory[name]
            if not self.connected:
                out[key] = f"Nous 沒有連上：連上時會送出「{word(want)}」，要等 Nous 回報才算生效"
            elif self.peer is None:
                out[key] = f"已送出「{word(want)}」，還沒收到 Nous 的 hello，不知道它有沒有套用"
            elif nous is None:
                out[key] = "Nous 沒有回報支援這個設定（還是舊版）：在這裡開或關都不會有作用"
            elif nous[name] != want:
                out[key] = f"已送出「{word(want)}」給 Nous，Nous 回報現在是「{word(nous[name])}」（等它套用）"
            elif name == "write" and want and not self.memory["use"]:
                out[key] = "「在鴨子旁邊使用記憶」關著，所以現在也不能記"
            elif want and nous.get("status") != "ready":
                out[key] = "現在不能用記憶：" + MEMORY_STATUS_WHY.get(nous.get("status"), "Nous 沒有說明原因")
        return out

    # ---------------------------------------------------------------- 頭放鬆時的電壓（2027-01-02，ADR-0012 補充）
    def _at_rest(self) -> bool:
        """頭沒有出力、匯流排沒有借出去。緊急停止時扭力已經關了，也算。"""
        return self.bus_lent is None and (not self.reading.engaged or bool(self.reading.estop))

    def rest_voltage(self, v, now: float) -> dict:
        """舵機控制台在頭放鬆時讀到的電壓（本機 `rest-voltage`）。"""
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and 2.0 <= v <= 10.0
        if not ok:
            return {"ok": False, "code": "invalid", "error": "v 要是 2～10 的電壓"}
        with self.lock:
            if self.reading.engaged or self.bus_lent is not None:
                return {"ok": False, "code": "not_resting", "error": "頭在出力或匯流排借出去了：不用這筆"}
            self._rest_reading(float(v), now)
            return {"ok": True, "level": self.battery.level, "auto_off": self.auto_off.view(now)}

    def _rest_reading(self, v: float, now: float) -> None:
        # 插座確定在取電時不新觸發預警、不算進關機；不知道就只看電壓。出力中的所有低電壓保護都不看插座（ADR-0033 §5）
        plugged = self.docked_charging is True
        self.battery.rest_update(now, v, hold=plugged)
        if not plugged:
            self.auto_off.reading(now, v)

    def _rest_blind(self) -> str | None:
        """現在判斷不了電池電壓的原因；有新的讀值是 None。剛放鬆、還沒輪到控制台讀的那幾分鐘不算。"""
        if self.reading.voltage_v is not None:
            return None
        if self.reading.engaged:
            return "現在讀不到舵機電壓"
        if self.bus_lent is not None:
            return "匯流排借出去了（調校模式），duckd 讀不到電池電壓"
        if self._relaxed_since is None:
            return None  # 剛啟動
        now = self._last_tick or 0.0
        since = max(self._relaxed_since, self.battery.rest_at or -math.inf)
        return None if now - since <= REST_GAP_S[1] else "頭放鬆了，超過 10 分鐘沒有收到電池電壓（由舵機控制台讀）"

    def _auto_off_step(self, now: float) -> None:
        r, rest = self.reading, self._at_rest()
        if r.engaged:
            self._relaxed_since = None
            if rest and self.battery.filtered_v is not None and r.voltage_v and now - self._estop_volt_at >= 180.0:
                self._estop_volt_at = now  # 緊急停止：匯流排還開著，控制台不會來讀
                self._rest_reading(self.battery.filtered_v, now)
        elif self._relaxed_since is None:
            self._relaxed_since = now
        if self.auto_off.step(now, resting=rest, charging=self.docked_charging, talking=self.presence.state in ACTIVE_STATES) and self.connected:
            self._event("battery_low", data={**self._battery_low_data(now, "critical", self.battery.latest_v),
                                             "threshold_v": self.auto_off.off_v, "action": "power_off", "action_in_s": AUTO_OFF_NOTICE_S})

    def _battery_step(self, now: float, r) -> None:
        """快沒電預警（2026-12-05）：過濾後的舵機電壓到預警線、或已經因低電壓擋下動作，就定時讓眼睛插播 low_battery。

        不永久蓋掉其他表情：每次 BATTERY_ALERT_SHOW_S 秒；不打斷喚醒、聆聽與說話。等級升高時（第一次預警、
        進入低電壓）提示表情音效，播不播照 ADR-0024 的規則（總開關、靜音、對話中、夜間、battery_low 自己的冷卻）。"""
        fault = "low_voltage" in (r.faults or ())
        level = self.battery.update(now, r.voltage_v, fault)
        if self.projector is not None:
            self.projector.battery(level != "ok")
        worse = self.battery_notifier.step(now, self.battery, level)
        if worse is not None and self.connected:  # 斷線時不留著補送：Nous 連上後看 state.battery.alert_level
            self._event("battery_low", data=self._battery_low_data(now, worse, r.voltage_v if fault else self.battery.latest_v))
        if level == "ok":
            self._battery_shown_level = "ok"
            if self.eyes is not None and self.eyes.alert == "low_battery":
                self.eyes.clear_alert()
            return
        if self.eyes is None or not self.features["low_battery_alert"]:
            return
        if self.presence.state in BATTERY_ALERT_QUIET[level]:
            if self.eyes.alert == "low_battery":
                self.eyes.clear_alert()  # 開始聽或說話了：馬上讓出來
            return
        rank = ("ok", "warn", "critical").index
        escalated = rank(level) > rank(self._battery_shown_level)
        if now < self._battery_next and not escalated:
            return
        self.eyes.show_alert("low_battery", BATTERY_ALERT_SHOW_S)
        self._battery_next = now + BATTERY_ALERT_EVERY_S[level]
        self.battery_alerts += 1
        if escalated:
            log.warning("舵機電池%s：%s V（預警線 %.1f V）", "低電壓" if level == "critical" else "快沒電",
                        self.battery.latest_v, self.battery.warn_v)
            if not self.battery.resting or self.awake.period(now)[0] == "awake":  # 休息時段頭放鬆著：只有眼睛和通知，不出聲
                self._cue_expression_sound("low_battery", "low_battery")
        self._battery_shown_level = level

    def _battery_low_data(self, now: float, level: str, volts: float | None) -> dict:
        """事件 `battery_low` 的 data（protocol/README「快沒電事件」）。只給 Nous 說話用，不是安全判斷。"""
        st = self.battery.status(now)
        data = {"level": level, "threshold_v": st["refuse_v"] if level == "critical" else st["warn_v"], "source": "servo_bus"}
        if volts:
            data["voltage_v"] = round(volts, 2)
        age = st["rest_age_s"] if self.battery.resting else st["reading_age_s"]
        if age is not None:
            data["reading_age_s"] = age
        return data

    def _talk_pose(self) -> dict[str, float]:
        return {"neck_pitch": self.talk_neck, "head_pitch": self.talk_pitch}

    def _begin_rise(self, now: float, goal: dict[str, float] | None = None, kind: str = "talk", force: bool = False) -> None:
        """叫醒時頭在低處（例如休息姿勢）：各軸同步慢慢抬到對話姿勢，接手視窗改以對話姿勢為中心（ADR-0014 補充 §H）。
        停放的位置也改成對話姿勢，對話結束後停在這裡，閒置久了才放到休息姿勢。
        `force`：離目標不到 RISE_MIN 也下指令（正往別的姿勢走、剛起步時要用）。"""
        a = self.arbiter
        if goal is None:
            goal = self._pose_goal("talk")
        if kind == "talk":
            self._look_up_held = None
            self._rise_again = None  # 別的原因開始抬：次數重新算（`_rise_again_step` 自己抬時會留著）
        start = {n: a.head_cmd[n] for n in goal}
        far = max(abs(goal[n] - start[n]) for n in goal)
        if (far < RISE_MIN and not force) or not a.rise_goal(goal, RISE_SPEED):
            return
        if self._home is not None and kind == "talk":  # 看路姿勢不當停放位置
            self._home.update({n: goal[n] for n in goal if n in self._home})
        self._rise = {"goal": goal, "t0": now, "until": now + far / min(RISE_SPEED, a.limits.head_max_speed) + RISE_EXTRA_S,
                      "from": start, "kind": kind}
        log.info({"nav": "低頭到看路姿勢", "look_up": "任務中停車看"}.get(kind, "叫醒後抬到對話姿勢") + "：脖子 %.0f° → %.0f°、頭 %.0f° → %.0f°",
                 math.degrees(start["neck_pitch"]), math.degrees(goal["neck_pitch"]),
                 math.degrees(start["head_pitch"]), math.degrees(goal["head_pitch"]))

    def _rise_step(self, now: float, r: BodyReading) -> None:
        a, rise = self.arbiter, self._rise
        if a.head_source != "local":  # look 等更高優先的指令接手了：不再等
            cut = a.head_source == "none" and a.halted_by_link and rise["kind"] == "talk"
            self._end_rise(now, None, "link_lost" if cut else "superseded")
            if cut:
                self._rise_cut(now)
            return  # 別人接手了頭，或被停止、急停叫停：`_rise_again_step` 看 `halted_by_link` 就會收掉
        goal = rise["goal"]
        near = r.head is not None and all(abs(r.head[n] - goal[n]) <= RISE_TOL for n in goal)
        if a.head_settled() and near:
            self._end_rise(now, True, "")
            self._rise_again = None
        elif now >= rise["until"]:
            # 抬不到（新頭殼重、電壓掉）：不一直頂著（脖子低於一般範圍時，仲裁器只准往上，在原地接手也會一直頂），
            # 放回休息姿勢、關扭力；一段時間內不再自動接手
            self._end_rise(now, False, "timeout")
            self._rise_failed(now)

    def _rise_cut(self, now: float) -> None:
        """抬到對話姿勢途中被斷線判定叫停。抬頭是本機的事、不需要 Nous，但斷線會停下所有動作，之後沒有別的地方會再抬。"""
        n = 0 if self._rise_again is None else self._rise_again["n"]
        if n >= RISE_AGAIN_MAX:
            log.warning("抬頭被斷線打斷，已經再抬 %d 次，不再試（下次對話開始或重新接手時才會再抬）", n)
            self._rise_again = {"n": n, "seen": now, "off_s": 0.0, "at": None, "waiting": "gave_up"}
            return
        self._rise_again = {"n": n, "seen": now, "off_s": 0.0, "at": now + RISE_AGAIN_GAP_S, "waiting": None}
        log.info("抬頭被斷線打斷：頭還低著的話，%.0f 秒後再抬一次（第 %d／%d 次）", RISE_AGAIN_GAP_S, n + 1, RISE_AGAIN_MAX)

    def rise_again_view(self, now: float) -> dict | None:
        g = self._rise_again
        return None if g is None else {"retries": g["n"], "max": RISE_AGAIN_MAX, "waiting": g["waiting"],
                                       "next_in_s": None if g["at"] is None else round(max(0.0, g["at"] - now), 1)}

    def _rise_again_step(self, now: float, r: BodyReading) -> None:
        """抬頭被斷線打斷之後再抬。只在原本就該抬著（醒著時段整天抬頭、自動接手的頭、沒有保護擋著）而且頭還低著時做；
        別的來源在用頭、履帶在動時先等，等太久就算了。每次再抬都有 `_rise_step` 的時限：抬不到就放回休息姿勢、關扭力。"""
        g, a = self._rise_again, self.arbiter
        if g is None or self._rise is not None:
            return
        if (self.stopping or not r.engaged or self.parked or not self._auto_engaged or self._releasing_until is not None
                or a.estop_reason or a.fallen or not a.halted_by_link or self._nav_requested(now) or self._look_up_held):
            # 放鬆、停放、手動接手的頭、匯流排借出，或之後又被停止、急停、跌倒、保護叫停：不是這裡該抬的。
            # 導航在看路：要不要抬回來由看路的結束決定（安全原因時不抬）
            self._rise_again = None
            return
        if r.head is None:
            return
        joints = ("neck_pitch", "head_pitch")
        # 卡住＝沒有人在動頭、讀回卻一直對不上指令。讀回落後指令多少沒有實機量過，所以要累積 RISE_EXTRA_S（暫定）才算；
        # 對得上的時間慢慢抵掉，不是一次就歸零；別的來源在動頭就重新算；控制迴圈卡住的時間不算
        dt = min(now - g["seen"], 0.1)
        if a.head_source != "none":
            g["off_s"] = 0.0
        elif any(abs(a.head_cmd[n] - r.head[n]) > RISE_TOL for n in joints):
            g["off_s"] += dt
        else:
            g["off_s"] = max(0.0, g["off_s"] - RISE_OFF_DECAY * dt)
        g["seen"] = now
        if g["off_s"] >= RISE_EXTRA_S:
            self.rise_last = {**(self.rise_last or {}), "at": round(now, 2), "reached": False, "reason": "stuck",
                              "actual_deg": {n: round(math.degrees(r.head[n]), 1) for n in joints}}
            log.warning("抬頭被斷線打斷後，頭沒有跟上已經送出的角度（停在 %s）：放回休息姿勢、關扭力", self.rise_last["actual_deg"])
            self._rise_failed(now)
            return
        if g["at"] is None or now < g["at"]:
            return
        goal = self._pose_goal("talk")
        if max(goal[n] - r.head[n] for n in joints) <= RISE_TOL:
            self._rise_again = None  # 已經不低了
            return
        if now >= g["at"] + RISE_AGAIN_WAIT_S:
            log.info("抬頭被斷線打斷後等了 %.0f 秒還不能抬（%s）：不再自己抬", RISE_AGAIN_WAIT_S, g["waiting"])
            g.update(at=None, waiting="expired")
            return
        v, t = self.read_throttled(), self.tracks
        # 履帶上一次的停車原因（`tracks.fault`）不看：它要到下次出發才清，和頭能不能抬無關；平常的自動抬頭也不看
        g["waiting"] = why = (
            "rest_period" if not self._awake_hold_wants(now) else
            self._awake_veto(now, r) or ("under_voltage" if v is not None and v & 0x1 else None) or
            ("low_voltage" if t is not None and t._low_v_held(now, "mission") is not None else None) or
            ("head_in_use" if self.player.active or self.tracking != "none" or self._hold_active(now) else
             "driving" if self.tracks_active() else None))
        if why is not None:
            return
        g["n"] += 1
        log.info("抬頭被斷線打斷過、頭還低著：再抬（第 %d／%d 次）", g["n"], RISE_AGAIN_MAX)
        self._begin_rise(now)
        self._rise_again = g if self._rise is not None else None  # 沒有真的開始抬：收掉，不要每一圈重來

    def _rise_failed(self, now: float) -> None:
        """抬不到：放回休息姿勢、關扭力，一段時間內不再自動接手。"""
        self._auto_next_try = now + RISE_RETRY_S
        self.auto_engage.update(state="blocked", reason=f"叫醒後抬不到對話姿勢，{int(RISE_RETRY_S)} 秒內不再自動出力")
        self.auto_engage["failures"] += 1
        self.begin_release(now, relax=True, why="rise timeout")

    def _end_rise(self, now: float, reached: bool | None, why: str) -> None:
        rise, self._rise = self._rise, None
        head = self.reading.head or {}
        if rise.get("kind") == "nav":
            self.nav_move_last = {"at": round(now, 2), "reached": reached, "reason": why, "seconds": round(now - rise["t0"], 2),
                                  "goal_deg": {n: round(math.degrees(v), 1) for n, v in rise["goal"].items()},
                                  "actual_deg": {n: round(math.degrees(head[n]), 1) for n in rise["goal"] if n in head}}
            if reached is False:
                log.warning("低頭到看路姿勢沒到位（%s）：%s，放回休息姿勢、關扭力", why, self.nav_move_last["actual_deg"])
            return
        if rise.get("kind") == "look_up":
            if self.nav_look_last is not None:  # 導航從 `look.last` 看得到抬到了沒
                self.nav_look_last.update(reached=reached, reached_why=why, actual_deg={
                    n: round(math.degrees(head[n]), 1) for n in rise["goal"] if n in head})
            log.log(logging.WARNING if reached is False else logging.INFO, "任務中停車看（%s）：%s", self._look_up_held or "已離開", "到位" if reached else why)
            return
        self.rise_last = {"at": round(now, 2), "reached": reached, "reason": why, "seconds": round(now - rise["t0"], 2),
                          "goal_deg": {n: round(math.degrees(v), 1) for n, v in rise["goal"].items()},
                          "actual_deg": {n: round(math.degrees(head[n]), 1) for n in rise["goal"] if n in head}}
        if reached is False:
            log.warning("叫醒後沒抬到對話姿勢（%s）：停在 %s，放回休息姿勢、關扭力", why, self.rise_last["actual_deg"])
        else:
            log.info("叫醒後抬到對話姿勢：%s", "到位" if reached else why)

    # ---------------------------------------------------------------- 醒著時段（ADR-0031，草案）
    def _awake_idle(self, now: float) -> bool:
        """醒著閒置：醒著時段、開關開著、presence 閒置。這時閒置的頭部目標是對話姿勢＋東張西望（不是平視）。"""
        return (self.features["awake_head_up"] and self.presence.state == "idle"
                and self.awake.period(now)[0] == "awake")

    def _idle_off(self, now: float) -> str | None:
        """醒著閒置時為什麼沒有東張西望（None＝有，或正準備開始）。順序照 `tick` 的頭部仲裁鏈。"""
        a, h = self.arbiter, self.head_hold
        return (
            "estop" if a.estop_reason else
            "fallen" if a.fallen else
            "parked" if self.parked else
            "releasing" if self._releasing_until is not None else
            "not_engaged" if not a.head_enabled or self.reading is None or not self.reading.engaged else
            "rising" if self._rise is not None else
            "gesture" if self.player.active or (h is not None and h["kind"] == "gesture") else
            "photo" if self.photos.head_frozen() else
            "tracking" if self.tracking != "none" else
            "hold" if h is not None and now < h["until"] else
            "conversation" if self.presence.state in CONVERSATION_STATES else
            "nav_look" if self._nav_requested(now) or self._look_up_held else
            "presence" if self.presence.state != "idle" else
            "rest_period" if self.awake.period(now)[0] != "awake" else
            "feature_off" if not (self.features["awake_head_up"] and self.features["presence_head_motion"]) else
            None if self.presence_motion else
            "stopped" if self._idle_halt == "stop" else
            "link_lost" if self._idle_halt == "link_lost" and not a.lease_ok else
            "rise_retry" if self._rise_again is not None else  # 什麼時候再抬、最多幾次由 `_rise_again_step` 決定
            "manual" if not self._auto_engaged or self._idle_halt == "manual" else None)

    def _glance_view(self, now: float) -> dict:
        """`state`：on＝在動（含先看正前方的 20～40 秒），其他是沒在動的原因。`reach_deg`：左右實際轉得到的範圍，
        接手視窗以接手時的位置為中心，接手時頭偏一邊就會比設定的小。"""
        g, off = self.glance, self._idle_off(now)
        p, y = g._current(now) if off is None else (0.0, 0.0)
        reach = None
        if self.arbiter.head_enabled:
            lo, hi = self.arbiter.head_bounds("head_yaw")
            reach = [round(math.degrees(max(lo, -g.yaw_max)), 1), round(math.degrees(min(hi, g.yaw_max)), 1)]
        return {"state": off or "on",
                "next_in_s": None if off or g._next is None else round(max(0.0, g._next - now), 1),
                "yaw_max_deg": round(math.degrees(g.yaw_max), 1), "pitch_max_deg": round(math.degrees(g.pitch_max), 1),
                "reach_deg": reach,
                "now_deg": {"head_pitch": round(math.degrees(p), 1), "head_yaw": round(math.degrees(y), 1)}}

    def _awake_hold_wants(self, now: float) -> bool:
        """醒著時段整天抬頭（使用者 2026-12-21「抬到電壓偏低才放下」，整合線轉述）：醒著時段、開關開著就自己接手、
        閒置不放；在不在充電座上都一樣（不需要充電量測）。放下只靠 `_awake_veto`（電池預警、過熱、頭部保護），不看抬了多久。"""
        return self.features["awake_head_up"] and self.awake.period(now)[0] == "awake"

    def _awake_veto(self, now: float, r: BodyReading) -> str | None:
        """醒著時段整天抬頭的保護（安全保護一律保留）：過熱（55 °C 放下、45 °C 才再抬）、電池預警或危險、頭部保護。
        沒有「出力多久就休息」：那是自訂的暫定值，2026-12-27 拿掉（ADR-0031 §2.5）。"""
        t = r.servo_temp_max_c if r.engaged else None  # 頭放鬆時匯流排關著，讀值不新
        if t is not None:
            if t >= AWAKE_TEMP_REST_C or (self._awake_temp_recheck and t > AWAKE_TEMP_RESUME_C):
                if not self._awake_temp_hot:
                    self._awake_hot_since = now
                self._awake_temp_hot = True
            elif t <= AWAKE_TEMP_RESUME_C:
                self._awake_temp_hot = False
            self._awake_temp_recheck = False
        elif self._awake_temp_hot and self._awake_hot_since is not None and now - self._awake_hot_since >= AWAKE_TEMP_COOL_S:
            self._awake_temp_hot = False  # 讀不到溫度：時間到了再試一次，接手後第一筆 > 45 °C 就再休息
            self._awake_temp_recheck = True
        if self._awake_temp_hot:
            return "temperature"
        if self.battery.level != "ok":
            return f"battery_{self.battery.level}"
        if r.block:
            return f"head_block:{r.block[0]}"
        return None

    def _awake_rest(self, now: float, why: str) -> None:
        self.awake_last_rest = {"at": round(now, 2), "why": why}
        self._awake_engaged_since = None
        log.info("醒著時段整天抬頭：%s → 放到休息姿勢", why)
        self.begin_release(now, relax=True, why=f"awake: {why}")

    def awake_view(self, now: float) -> dict:
        period, reason = self.awake.period(now)
        r = self.reading
        veto = self._awake_veto(now, r) if r is not None else None
        return {"rest_guard": self.rest_guard_view(now),
                "enabled": self.features["awake_head_up"], "period": period, "reason": reason,
                "clock_synced": self.awake.synced(now), "window": self.awake.window_text(),
                "idle_pose": "talk" if self._awake_idle(now) else "level",
                "glance": self._glance_view(now),
                "docked_charging": self.docked_charging,
                "all_day": {"wants": self._awake_hold_wants(now), "veto": veto,
                                 "engaged_s": None if self._awake_engaged_since is None
                                 else round(now - self._awake_engaged_since, 1),
                                 "break_remaining_s": None,  # 沒有定時休息了；欄位留給還在讀它的控制台
                                 "last_rest": self.awake_last_rest}}

    # ---------------------------------------------------------------- 休息時段的本機強制（ADR-0031 §2.11）
    def _local_conv_step(self, now: float) -> None:
        c = self._local_conv
        if c is None:
            return
        if self.presence.state in ACTIVE_STATES:
            c["last_active_at"] = now
        elif now - c["last_active_at"] > LOCAL_CONV_TAIL_S:
            self._local_conv = None

    def local_conversation(self, now: float) -> bool:
        """現在是不是在本機喚醒詞開始的那段對話裡（含結束後 LOCAL_CONV_TAIL_S 的尾巴）。"""
        c = self._local_conv
        return c is not None and (self.presence.state in ACTIVE_STATES or now - c["last_active_at"] <= LOCAL_CONV_TAIL_S)

    def _rest_guard(self, now: float) -> bool:
        """休息時段（含 Pi 沒對時），而且不在本機喚醒開始的對話裡：Nous 不能讓頭出力或動頭。本機操作（duckd-ctl、
        控制台）不經過這裡，不受影響。"""
        return self.awake.period(now)[0] == "rest" and not self.local_conversation(now)

    def _note_rest_guard(self, what: str, now: float) -> None:
        self.rest_guard_stats[what] += 1
        self.rest_guard_last = {"at": round(now, 2), "what": what, "presence": self.presence.state}
        log.info("休息時段：%s 被擋（不是本機喚醒開始的對話；presence=%s）", what, self.presence.state)

    def rest_guard_view(self, now: float) -> dict:
        c = self._local_conv
        return {"active": self._rest_guard(now), "local_conversation": self.local_conversation(now),
                "local_conversation_started_at": None if c is None else round(c["started_at"], 2),
                "tail_s": LOCAL_CONV_TAIL_S, "blocked": dict(self.rest_guard_stats), "last": self.rest_guard_last}

    def _auto_engage_step(self, now: float, r: BodyReading) -> None:
        """「對話時讓頭出力」：對話開始（presence 進入 wake／listening／thinking／speaking）時接手頭部，
        對話結束 AUTO_RELEASE_IDLE_S 秒後放開。只接手頭部（和本機 engage 一樣），腿的規則不變。"""
        if self.stopping:
            return  # 正在結束：放下的動作由釋放流程做完，不再接手
        st = self.auto_engage
        engaged = self.engaged or (getattr(self.body, "engaged", False) and not self.parked)
        if not self.features["head_auto_engage"]:
            if self._auto_engaged and engaged and self._releasing_until is None:
                self.begin_release(now)  # 開關被關掉：自動接手的頭放開（本機 engage 的不動）
                st["releases"] += 1
            self._auto_engaged = False
            st.update(state="off", reason="")
            return
        active = self.presence.state in CONVERSATION_STATES
        if not engaged and self.bus_lent is not None:
            self._auto_engaged = False
            st.update(state="blocked", reason=f"匯流排借給{self.bus_lent['holder']}（調校模式）")
            return
        hold = self._awake_hold_wants(now)
        if not engaged:
            self._auto_engaged = False
            self._auto_idle_since = None
            self._awake_engaged_since = None
            if hold and not active and self._awake_veto(now, r) is None:
                active = True  # 醒著時段：照對話的方式接手、抬到對話姿勢（ADR-0031 §2.6）
            if not active:
                if st["state"] != "blocked" or now >= self._auto_next_try:
                    st.update(state="waiting", reason="")
                return
            if self._rest_guard(now):  # 休息時段、不是本機喚醒開始的對話（Nous 主動開口）：不接手
                if st.get("reason") != "rest_period":
                    self._note_rest_guard("auto_engage", now)
                st.update(state="blocked", reason="rest_period")
                return
            if now < self._auto_next_try or self._releasing_until is not None:
                return
            why = None
            if self.arbiter.estop_reason:
                why = f"estop: {self.arbiter.estop_reason}"
            elif self.arbiter.fallen:
                why = "fallen"
            if why is None:
                try:
                    self.engage(now)
                except EngageError as exc:
                    why = str(exc)
            if why:
                self._auto_next_try = now + AUTO_RETRY_S
                st["failures"] += 1
                st.update(state="blocked", reason=why[:160])
                log.warning("對話時讓頭出力：接手失敗（%s），%d 秒後再試", why, AUTO_RETRY_S)
                return
            self._auto_engaged = True
            self._idle_halt = None
            self._awake_engaged_since = now if hold else None
            st["engages"] += 1
            st.update(state="engaged", reason="")
            log.info("對話時讓頭出力：已接手頭部（presence=%s）", self.presence.state)
            self._begin_rise(now)
            return
        if not self._auto_engaged:
            st.update(state="manual", reason="")
            return
        if active and self._rest_guard(now):
            # 休息時段、本機喚醒的對話已結束（含尾巴）：Nous 自己送的對話狀態不算對話，閒置計時照走，頭照時間放下
            # （ADR-0031 §2.11）。看路（_nav_requested）、本機停留（head_hold）、履帶在開（tracks_active）照舊不放
            active = False
            if not self._rest_guard_idle_noted:
                self._rest_guard_idle_noted = True
                self._note_rest_guard("auto_engage", now)
        else:
            self._rest_guard_idle_noted = False
        if r.block and self._releasing_until is None:  # 低電壓、過熱等：放開，過一陣子再試
            self.begin_release(now)
            st["releases"] += 1
            self._auto_next_try = now + AUTO_RETRY_S
            st.update(state="blocked", reason=f"{r.block[0]}: {r.block[1]}"[:160])
            return
        if hold and self._releasing_until is None:
            veto = self._awake_veto(now, r)
            if self._awake_engaged_since is None:
                self._awake_engaged_since = now
            if veto is not None and not active and not self._nav_requested(now) and not self.tracks_active():
                self._awake_rest(now, veto)
                st["releases"] += 1
                st.update(state="releasing", reason=f"awake: {veto}")
                return
            if veto is None:
                self._auto_idle_since = None  # 醒著時段：閒置不放開（整天抬頭，直到 veto）
                return
        if active or self.head_hold is not None or self._nav_requested(now):  # 對話中、本機 look／動作停留中、看路中：不算閒置
            self._auto_idle_since = None
            if self._releasing_until is None and active:  # 正在放（例如抬不起來、放回休息姿勢）時保留 blocked 的原因
                st.update(state="engaged", reason="")
            return
        if self._auto_idle_since is None:
            self._auto_idle_since = now
        if (now - self._auto_idle_since >= self.auto_release_idle_s and self._releasing_until is None
                and not r.legs_engaged  # 腿接手中（--legs）不自動放：那是有人在旁邊的試跑
                and not self.tracks_active()):  # 履帶在開：放開頭會讓履帶停下；等履帶停穩、關扭力（off）後再放
            self.begin_release(now)
            st["releases"] += 1
            st.update(state="releasing", reason="idle")
            log.info("對話時讓頭出力：對話結束 %d 秒，放開頭部", self.auto_release_idle_s)

    # ================================================================ 每圈
    def _cancel_gesture(self, reason: str) -> None:
        if self.player.active:
            self._end_play(False, reason)

    def _end_play(self, completed: bool, reason: str | None) -> None:
        """動作（動作庫或具名動作）結束：Nous 送的回 gesture_done（播完或中止都送，中止帶原因）；本機試播更新 try_move。"""
        name, rid, clamped = self.player.finish()
        local, self._play_local = self._play_local, False
        if not local:
            if completed:
                self._event("gesture_done", request_id=rid, data={"name": name, "completed": True, "clamped": clamped})
            else:
                self._event("gesture_done", request_id=rid, reason=reason, data={"name": name, "completed": False, "clamped": clamped})
            return
        tp = self.try_play
        if tp is None:
            return
        if completed:
            tp["state"] = "releasing" if tp["engaged_temporarily"] else "done"
        else:
            tp.update(state="aborted", reason=reason)
        tp["step"] = max(tp.get("steps", 1) - 1, 0) if completed else tp.get("step", 0)
        tp["release_pending"] = tp["engaged_temporarily"]
        log.info("試播 %s：%s%s", tp["play_id"], "播完" if completed else "中止", f"（{reason}）" if reason else "")

    def _try_step(self, now: float) -> None:
        """試播時才接手的：播完或中止後放開（回到接手位置，扭力保持，ADR-0014 §G）；放開完成才算 done。"""
        tp = self.try_play
        if tp is None:
            return
        if self._play_local and self.player.active and tp["state"] == "playing":
            g = self.player.gesture
            tp["step"] = g.step_at(now - self.player.t0) if hasattr(g, "step_at") else 0
        if tp.get("release_pending") and not self.player.active:
            tp["release_pending"] = False
            if not self.begin_release(now) and tp["state"] == "releasing":
                tp["state"] = "done"
            tp["releasing"] = True
        elif tp.get("releasing") and not self.engaged:
            tp["releasing"] = False
            if tp["state"] == "releasing":
                tp["state"] = "done"

    def try_move(self, request: dict, now: float) -> dict:
        """本機試播（設定頁）：`{"id": …}` 播已存的，`{"move": {…}}` 播還沒存的。立刻回覆，進度看 status 的 try_move。

        頭沒出力時短暫接手、播完放開（提案 §5.1）；接手失敗照實回原因，不回成功。
        """
        with self.lock:
            src = self.moves
            if src is None or not src.available:
                why = "；".join(src.problems) if src is not None and src.problems else "duckd 沒有讀語音動作對應表（沒帶 --settings-dir）"
                return {"ok": False, "code": "unavailable", "error": why}
            if not self.features["gestures"]:
                return {"ok": False, "code": "disabled", "error": "具名動作在鴨子設定裡關著（features.gestures）"}
            if self.player.active or self._releasing_until is not None or (
                    self.try_play is not None and self.try_play["state"] in ("engaging", "playing", "releasing")):
                what = self.player.gesture.id if self.player.active else "放開頭部"
                return {"ok": False, "code": "busy", "error": f"正在播 {what}，等它結束再試"}
            if "move" in request:
                try:
                    move = src.normalize_draft(request["move"])
                except src.move_error_type() as exc:
                    return {"ok": False, "code": "invalid", "error": "這一筆不合格", "errors": getattr(exc, "errors", {"_": str(exc)})}
                source = "draft"
            else:
                mid = request.get("id")
                move = src.by_id().get(mid)
                if move is None and mid in self.library.gestures:
                    move = {"id": mid, "steps": [{"kind": "gesture", "name": mid}]}
                if move is None:
                    return {"ok": False, "code": "not_found", "error": f"沒有 {mid!r} 這個動作"}
                source = "saved"
            gate = self.arbiter._gate(now, lease=False)
            if gate is not None:
                return {"ok": False, "code": "blocked", "error": gate.reason + (f"：{gate.detail}" if gate.detail else "")}
            temporary = False
            if not (self.engaged and self.arbiter.head_enabled):
                try:
                    self.engage(now)
                except EngageError as exc:
                    return {"ok": False, "code": "engage_failed", "error": f"接手頭部失敗：{exc}"}
                temporary = True
            try:
                compiled = self._compile(move)
            except MoveCompileError as exc:
                if temporary:
                    self.begin_release(now)
                return {"ok": False, "code": "invalid", "error": str(exc), "errors": {f"{move['id']}.steps": str(exc)}}
            self._cancel_gesture("interrupted")
            self._end_tracking()
            self.player.start(compiled, None, now)
            self._play_local = True
            self._set_hold("gesture", math.inf, None)
            self._try_n += 1
            self.try_play = {"play_id": f"t_{self._try_n}", "state": "playing", "reason": None, "step": 0,
                             "steps": compiled.steps, "engaged_temporarily": temporary, "id": move["id"], "source": source}
            log.info("試播 %s：%s（%s，%.1f 秒%s）", self.try_play["play_id"], move["id"], source, compiled.duration_s,
                     "，短暫接手" if temporary else "")
            return {"ok": True, "play_id": self.try_play["play_id"], "source": source, "engaged_temporarily": temporary,
                    "duration_s": compiled.duration_s, "clamped": compiled.clamped, "clamp_detail": compiled.clamp_detail,
                    "slowed_steps": compiled.slowed}

    def try_move_stop(self, now: float) -> dict:
        with self.lock:
            tp = self.try_play
            if tp is None or tp["state"] not in ("playing", "engaging"):
                return {"ok": True, "stopped": False}
            if self._play_local and self.player.active:
                self._end_play(False, "try_move_stop")
            # 停在目前位置：仲裁器的目標設成目前的設定值
            self.arbiter.local_head_goal(dict(self.arbiter.head_cmd))
            return {"ok": True, "stopped": True}

    def try_view(self) -> dict | None:
        tp = self.try_play
        return None if tp is None else {k: tp.get(k) for k in ("play_id", "state", "reason", "step")}

    def moves_status(self) -> dict | None:
        if self.moves is None:
            return None
        from .moves import head_limits_deg  # noqa: PLC0415
        out = {"head_limits_deg": head_limits_deg(self.arbiter.limits.head_range),
               "gestures": sorted(self.library.gestures), "revision": self.moves.revision,
               "problems": list(self.moves.problems)}
        if self.arbiter.head_enabled:
            out["bounds_now_deg"] = {n: [round(math.degrees(x), 1) for x in self.arbiter.head_bounds(n)] for n in HEAD_JOINTS}
        return out

    def _set_hold(self, kind: str, until: float, rid: str | None) -> None:
        self.head_hold = {"kind": kind, "until": until, "request_id": rid}
        self.presence_motion = False

    def _clear_hold(self, why: str) -> None:
        """停留結束（或被取代）。到期／播完時交還給 presence；stop、釋放、斷線時不交還（頭停在原地）。"""
        if self.head_hold is None:
            return
        self.head_hold = None
        if why in ("expired", "gesture_done", "conversation"):
            self.presence_motion = True

    def _hold_active(self, now: float) -> bool:
        h = self.head_hold
        if h is None:
            return False
        if h["kind"] == "gesture":
            if not self.player.active:
                self._clear_hold("gesture_done")
                return False
            return True
        if h["kind"] == "rise" and self.presence.state in CONVERSATION_STATES:
            # rise 的停留只擋閒置的小動作；對話一開始就交給 presence（對話姿勢是同一個，交接不會跳），
            # 對話的動作照常（使用者：「對話的動作也都要可用！…不要再切開！」）。對話結束後頭回閒置姿勢，要再抬就再 rise
            self._clear_hold("conversation")
            return False
        if now >= h["until"]:
            self._clear_hold("expired")
            return False
        return True

    def _end_tracking(self, lost: bool = False) -> None:
        if self.tracking != "none":
            if lost:
                self._event("tracking_lost", data={"target": self.tracking})
            self.tracking = "none"

    def camera_streaming(self) -> bool:
        """鏡頭是不是真的在串流：感知（D 線）每秒送的 `face` 來源狀態 `ok: true` 且不是合成來源。

        超過 CAMERA_STATUS_FRESH_S 沒再收到就當作沒開（感知關掉時會送 `ok: false`，那時立刻變回沒開）。
        """
        src = self.percept.source("face", CAMERA_STATUS_FRESH_S) if self.percept else None
        return bool(src is not None and src.ok and not src.mock)

    def _sync_eyes(self, now: float) -> None:
        if self.eyes is None:
            return
        camera = self.camera_streaming()
        self.eyes.set_base(self.expression_map[self.presence.state], camera_streaming=camera)
        self.eyes.set_device(
            camera_streaming=camera,  # 外環：鏡頭開著一定是青色（ADR-0006 §4.2.2）
            conversation_active=self.arbiter.lease_ok and self.presence.state in ("wake", "listening", "thinking", "speaking"),
            needs_help=bool(self.arbiter.estop_reason or self.arbiter.fallen),
        )
        level = self.presence.level(now)
        self.eyes.set_inputs(level if self.presence.state == "speaking" else None, None)
        self.eyes.set_resting(self._eyes_resting(now))
        self.eyes.set_festive(self.festive.step(now, self.eyes.festival_on(self.awake.today()), self._festive_idle(now)))

    def _festive_idle(self, now: float) -> bool:
        """可以插播節慶圖示的待機：醒著時段（沒對時算休息，日期也就不會用錯）、沒有對話、沒有任務、沒有警示、
        頭沒有在做動作、沒有別人指定的表情。任何一項不成立，那一圈就讓開。
        充電中照樣顯示（整合線 2026-12-30 裁定）：待機多半就在座上，充電也還沒有自己的眼睛畫面。"""
        if self.awake.period(now)[0] != "awake" or self.presence.state != "idle" or self.local_conversation(now):
            return False
        if self.arbiter.estop_reason or self.arbiter.fallen or self.battery.level != "ok" or (self.reading and self.reading.faults):
            return False
        if self.player.active or self._on_task(now):
            return False
        return self.eyes.base_showing()

    def _on_task(self, now: float) -> bool:
        """有任務：用說的出發、履帶在開、走路中、看路請求。"""
        walking = self.walk is not None and getattr(self.walk, "state", "idle") != "idle"
        return bool(self.missions.active() or self.tracks_active() or walking or self._nav_requested(now))

    def _eyes_resting(self, now: float) -> bool:
        """眼睛用休息幀率（eyes.fps_rest）的條件：休息時段（含 Pi 沒對時），而且沒有對話也沒有任務。

        對話：presence 在對話狀態，或還在本機喚醒對話的尾巴（半夜被叫醒時用平時的幀率，結束後回到休息的）。
        任務：用說的出發、履帶在開、走路中、看路請求。快沒電警示與指定表情在 EyesOutput 那層另外判斷。"""
        if self.awake.period(now)[0] != "rest":
            return False
        if self.presence.state in ACTIVE_STATES or self.local_conversation(now):
            return False
        return not self._on_task(now)

    def _track_step(self, now: float) -> dict[str, float] | None:
        if now >= self._track_until:
            self._end_tracking()
            return None
        if self.tracking == "sound":
            return self._track_sound(now)
        obs = self.percept.get(self.tracking, TRACK_FRESH_S) if self.percept else None
        if obs is None:
            if now - self._track_seen > TRACK_LOST_S:
                self._end_tracking(lost=True)
            return None
        if obs.received <= self._track_seen and self._track_acquired:
            return None  # 同一筆觀測只用一次
        self._track_seen = obs.received
        if not self._track_acquired:
            self._track_acquired = True
            self._event("tracking_acquired", data={"target": self.tracking, "mock": obs.mock})
        head = self.reading.head or self.arbiter.head_cmd
        # face：方位相對鏡頭光軸，在目前頭部角度上修正
        return {
            "head_yaw": head["head_yaw"] + TRACK_GAIN * obs.yaw,
            "head_pitch": head["head_pitch"] + TRACK_GAIN * obs.pitch,
        }

    def _track_sound(self, now: float) -> dict[str, float] | None:
        """聽聲轉頭：安靜是正常的，不算追丟；來源整個不見（麥克風拔掉、程式停了）才算。"""
        src = self.percept.source("sound", 5.0) if self.percept else None
        if src is None or not src.ok:
            self._end_tracking(lost=True)
            return None
        obs = self.percept.get("sound", TRACK_FRESH_S)
        moving = not self.arbiter.head_settled(tol=0.002)
        if obs is not None and obs.frame == "head":
            # 麥克風裝在頭上：方位相對頭部，加上目前的頭部 yaw 才是相對身體。
            # 頭在動時的觀測反正會被丟掉，所以這裡用的 yaw 是靜止時的回讀。
            head = self.reading.head or self.arbiter.head_cmd
            body_yaw = (obs.yaw + head["head_yaw"] + math.pi) % (2 * math.pi) - math.pi
            obs = replace(obs, yaw=body_yaw)
        yaw, what = self.sound.update(obs, now, moving)
        if what == "turn":
            # 協定的 state 沒有欄位放「轉到極限」，先用事件帶（見 protocol/proposals）
            self._event("tracking_acquired", data={
                "target": "sound", "mock": bool(obs.mock), "bearing_rad": round(self.sound.bearing, 3),
                "head_yaw_rad": round(yaw, 3), "at_limit": self.sound.at_limit,
            })
            self._state_dirty = True
        elif what == "recenter":
            self._event("tracking_lost", reason="quiet", data={"target": "sound", "recentered": True})
        return {"head_yaw": yaw, "head_pitch": self.talk_pitch, "head_roll": 0.0, "neck_pitch": self.talk_neck}

    def _follow_voice(self, now: float) -> None:
        """對話中轉向說話的人（ADR-0014 補充 §E）：更新 presence 的 `face_yaw`，頭部小動作照樣疊在上面。

        - 只在 `listening`（對方在講話）時採用新方向；`thinking`／`speaking` 維持面向，因為那時聽到的
          是鴨子自己的喇叭或頭在晃的舵機聲。對話一結束 `face_yaw` 就清掉（PresenceState.set）。
        - 頭在動或剛停下 `settle_s` 內的方位一律丟掉（SoundTracker）。
        - 安靜不回正：對方停下來想事情時，頭還是朝著他。
        """
        st = self.presence.state
        fs = self.voice_follow
        if st not in CONVERSATION_STATES or not self.features["track_sound"] or not self.features["presence_head_motion"]:
            self._follow_active = fs["active"] = False
            return
        src = self.percept.source("sound", 5.0) if self.percept else None
        if src is None or not src.ok:
            fs["active"] = False
            return
        if not self._follow_active:
            self._follow_active = fs["active"] = True
            lo, hi = self.arbiter.head_bounds("head_yaw")
            self.sound.cfg = replace(self.sound.cfg, yaw_limit=max(0.0, min(self._sound_yaw_limit, -lo, hi)))
            self.sound.reset(now, self.presence.face_yaw)
            self.sound.ignored_self_noise = 0
            fs["ignored_behind"] = 0
        if st != "listening":
            return
        obs = self.percept.get("sound", TRACK_FRESH_S)
        got = obs  # 換算前的，寫紀錄用
        if obs is not None and obs.frame == "head":
            head = self.reading.head or self.arbiter.head_cmd
            obs = replace(obs, yaw=(obs.yaw + head["head_yaw"] + math.pi) % (2 * math.pi) - math.pi)
        if obs is not None and self._ignore_behind(obs.yaw):
            fs["ignored_behind"] += 1  # 每圈算一次，不是幾個聲音
            if fs["ignored_behind"] == 1:
                log.info("充電中：忽略頭轉不到的聲音（方位 %.0f°；這段對話只記第一次）", math.degrees(obs.yaw))
            obs = None
        yaw, what = self.sound.update(obs, now, not self.arbiter.head_settled(tol=0.002))
        fs["ignored_self_noise"] = self.sound.ignored_self_noise
        if what == "turn":
            self.presence.face_yaw = yaw
            fs["turns"] += 1
            fs["last_bearing_deg"] = round(math.degrees(self.sound.bearing), 1)
            fs["face_yaw_deg"] = round(math.degrees(yaw), 1)
            fs["at_limit"] = self.sound.at_limit
            log.info("轉向說話的人：方位 %.0f°，頭 %.0f°%s", fs["last_bearing_deg"], fs["face_yaw_deg"],
                     "（到極限）" if fs["at_limit"] else "")
            fs["last_basis"] = self._follow_basis(got, now)
            log.info("轉頭依據：%s", json.dumps(fs["last_basis"], ensure_ascii=False))
        # what == "recenter"：對話中不回正，忽略

    def _ignore_behind(self, yaw: float) -> bool:
        """在充電座上充電時，頭轉不到的方向（身體座標，超出頭左右的上下限）傳來的聲音不跟。

        只有確定在充電（`docked_charging is True`）才忽略；不知道、沒在充都照舊。只影響頭往哪邊看，不是安全判斷。"""
        lo, hi = self.arbiter.limits.head_range["head_yaw"]
        return self.features["ignore_behind_docked"] and self.docked_charging is True and not lo <= yaw <= hi

    def _follow_basis(self, got, now: float) -> dict:
        """這次轉頭憑什麼（只做紀錄，不影響判斷）：查「聽聲轉頭左右來回」用（2026-12-24）。

        `speech_level_ago_s` 是 Nous 送來的說話音量，不是喇叭的實際狀態：duckd 不知道喇叭是不是真的停了。
        語音能量、麥克風原始角度 duck-doa 沒有送，這裡沒有。
        """
        def ago(t):
            return None if t is None else round(now - t, 2)
        b = self.sound.basis or {}
        still = b.get("head_still_s")
        head = self.reading.head
        return {"heard_deg": None if got is None else round(math.degrees(got.yaw), 1),
                "frame": None if got is None else got.frame,
                "head_yaw_deg": None if not head else round(math.degrees(head["head_yaw"]), 1),
                "n": b.get("n"), "confidence": b.get("conf"),
                "head_still_s": None if still is None else round(still, 2),
                "listening_s": ago(self._presence_since), "speech_level_ago_s": ago(self._spoke_at)}

    def _sound_bearing(self, max_age_s: float) -> tuple[float, str, bool] | None:
        """最新的聲音方位：（rad、座標 "body"｜"head"、是不是合成的）。沒有夠新的就 None。

        麥克風在頭上、又不知道頭在哪（沒接手）時，只能照實回報相對頭部的方位。
        """
        obs = self.percept.get("sound", max_age_s) if self.percept else None
        if obs is None:
            return None
        if obs.frame != "head":
            return obs.yaw, "body", obs.mock
        head = self.reading.head or (self.arbiter.head_cmd if self.arbiter.head_enabled else None)
        if not head:
            return obs.yaw, "head", obs.mock
        return (obs.yaw + head["head_yaw"] + math.pi) % (2 * math.pi) - math.pi, "body", obs.mock

    def _mission_inputs(self, now: float) -> None:
        """duck-voice 的任務回覆與停止句（UDP 8793，ADR-0032 §4.1.2）。"""
        p = self.percept
        for a in (p.take_mission_acks() if hasattr(p, "take_mission_acks") else ()):
            self.missions.on_ack(a, now)
        for sp in (p.take_stop_phrases() if hasattr(p, "take_stop_phrases") else ()):
            self.missions.on_stop_phrase(sp, now)

    def _wake_step(self, now: float) -> None:
        """喚醒服務偵測到喚醒詞 → duck-link 的 `wake_word` 事件，加上本機的反應（presence: wake）。

        連不上 Nous 時不轉送、也不補送：晚到的喚醒會讓 Nous 在沒有人叫的時候開始對話。
        """
        take = getattr(self.percept, "take_wakes", None)  # 感知來源是鴨子型別；測試用的假來源可以沒有
        for w in take() if take else ():
            self.wake_stats["received"] += 1
            if now - w.received > WAKE_FRESH_S:
                self.wake_stats["dropped_stale"] += 1
                continue
            if not (self.connected and self.arbiter.lease_ok):
                self.wake_stats["dropped_no_link"] += 1
                log.warning("喚醒詞 %s：連不上 Nous，沒有轉送", w.keyword_id)
                continue
            data: dict = {"keyword_id": w.keyword_id, "doa_deg": None, "mock": w.mock}
            face_yaw = None
            if w.doa_deg is not None:
                data.update(doa_deg=round(w.doa_deg, 1), doa_frame="body", doa_source="wake_service")
                face_yaw = math.radians(w.doa_deg)
            else:
                bearing = self._sound_bearing(WAKE_BEARING_FRESH_S)
                if bearing is not None:
                    yaw, frame, mock = bearing
                    data.update(doa_deg=round(math.degrees(yaw), 1), doa_frame=frame, doa_source="duck_doa")
                    if mock:
                        data["doa_mock"] = True
                    if frame == "body":
                        face_yaw = yaw
            self._event("wake_word", data=data)
            self.wake_stats["forwarded"] += 1
            if self.presence.state in ("idle", "sleeping", "error"):
                # 本機先反應（真的聽到喚醒詞了）；之後的 listening／thinking… 由 Nous 的 presence 接手
                self._set_presence("wake", None, now)
                self._local_wake_until = now + WAKE_LOCAL_HOLD_S
                self._local_conv = {"started_at": now, "last_active_at": now}
                if face_yaw is not None and self.features["track_sound"] and not self._ignore_behind(face_yaw):
                    lim = self._sound_yaw_limit
                    self.presence.face_yaw = max(-lim, min(lim, face_yaw))
        if self._local_wake_until is not None and now >= self._local_wake_until:
            self._local_wake_until = None
            if self.presence.state == "wake":  # Nous 沒有接手（例如 NOUS_DUCK 關著）：回到 idle
                self._set_presence("idle", None, now)

    def tick(self, now: float) -> list[dict]:
        with self.lock:
            dt = 0.02 if self._last_tick is None else min(max(now - self._last_tick, 0.0), 0.1)
            self._last_tick = now
            a = self.arbiter
            self.reading = r = self.body.read(now)
            self._bus_fail_step(now, r)
            self._reading_t = now
            self._local_conv_step(now)
            self._mission_inputs(now)
            self.missions.step(now)
            self.places.step(now)
            self.drive_moves.step(now)
            self.photos.step(now)
            if r.estop and not a.estop_reason:
                a.estop(r.estop, now)
                self._cancel_gesture("estop")
                self._clear_hold("estop")
                self._end_tracking()
            a.set_block(*(r.block or (None, "")))
            self._wake_step(now)
            self._park_step(now, r)
            self._lend_step(now)
            if self.walk is not None:
                self.walk.step(now)
            if self.tracks is not None:
                self.tracks.pi_throttled = self.read_throttled()
                self.tracks.step(now)
            self._dock_step(now)
            self._auto_engage_step(now, r)
            r = self.reading  # 接手或放開後重讀過
            try:
                self._rise_again_step(now, r)
            except Exception:  # noqa: BLE001 不能讓後面的安全檢查跟著跳過；清掉狀態，不會每一圈重來
                log.exception("抬頭被打斷後再抬的檢查出錯：不再自己抬")
                self._rise_again = None
            if self._nav_look is not None and not self._nav_requested(now):
                self._end_nav_look(now, "expired", rise=True)  # 導航當掉（不再續送）：像 deadman，頭抬回對話姿勢
            if self._look_up_held:
                self._look_up_step(now)

            if not self.presence_motion and self._idle_off(now) is None:
                # 醒著閒置、頭是自己接手的、沒有別人在用：不必等 presence 改變（開機後可能一直沒有對話）。先看正前方一陣子
                self.glance.reset()
                self.presence_motion = True
            if r.engaged and a.head_enabled:
                if self._releasing_until is not None:
                    # 沒出力就回不去：不等了，直接釋放
                    done = not r.head_torque or (
                        a.head_settled()
                        and (r.head is None or self._release_target is None
                             or all(abs(r.head[n] - self._release_target[n]) < 0.03 for n in HEAD_JOINTS))
                    )
                    if done or now >= self._releasing_until or a.estop_reason:
                        self._release_reached = bool(done)
                        self._finish_release(now)
                elif self._rise is not None:
                    self._rise_step(now, r)
                elif self.player.active:
                    targets, finished = self.player.sample(now)
                    full = {n: targets.get(n, 0.0) for n in HEAD_JOINTS}
                    ok, clamped = a.stream_head(full, now, local=self._play_local)
                    self.player.clamped |= clamped
                    if not ok:
                        self._cancel_gesture("interrupted" if (a.lease_ok or self._play_local) else "link_lost")
                    elif finished and (a.head_settled() or now - self.player.t0 > self.player.gesture.duration_s + 2.0):
                        self._end_play(True, None)
                elif self.photos.head_frozen():
                    pass  # 等頭停穩、拍照中（ADR-0039）：不跟著對話與聲音動，仲裁器走完原本的目標就停
                elif self.tracking != "none":
                    # 聽聲轉頭只在對話中動（電視開著時才不會被帶走；2026-11-26 實機紀錄）。對話外頭停在原地
                    if self.tracking == "sound" and self.presence.state not in CONVERSATION_STATES:
                        self.tracking_paused = True
                    else:
                        self.tracking_paused = False
                        targets = self._track_step(now)
                        if targets:
                            a.stream_head(targets, now)
                elif self._hold_active(now):
                    pass  # look 停留中：仲裁器自己走向 look 的目標，presence 不接手（ADR-0014 補充 §F）
                elif self._nav_pose_held and self.presence.state in CONVERSATION_STATES:
                    # 看路中開始對話：頭抬回對話姿勢（接手視窗跟著回來），對話動作照常；對話結束、請求還在就再低頭
                    self._nav_pose_held = False
                    self.presence_motion = True
                    self._begin_rise(now)
                elif self._nav_requested(now) and self.presence.state not in CONVERSATION_STATES:
                    self._nav_step(now)
                elif (self.presence_motion and self.presence.state in CONVERSATION_STATES
                      and self._rest_guard(now)):
                    # 休息時段、不是本機喚醒開始的對話（Nous 主動開口）：頭不跟著對話動作，停在原地（ADR-0031 §2.11）
                    if self.rest_guard_last is None or self.rest_guard_last.get("what") != "presence_motion":
                        self._note_rest_guard("presence_motion", now)
                elif self.presence_motion:  # 停留結束、或 presence 狀態改變時打開
                    self._follow_voice(now)
                    tgt = head_target(
                        self.presence, now, amplitude=self.presence_amplitude,
                        motion=self.features["presence_head_motion"], speaking_bob=self.features["speaking_bob"], look_up=self.talk_pitch, neck=self.talk_neck,
                    )
                    awake_idle = self._awake_idle(now)
                    win = a.limits.head_window
                    if awake_idle and win is not None:
                        lo_hi = a.limits.head_range
                        talk = {k: min(max(v, lo_hi[k][0]), lo_hi[k][1]) for k, v in self._talk_pose().items()}
                        far = max(abs(talk[k] - a.head_cmd[k]) for k in talk)
                    else:
                        far = 0.0
                    if far > (win or 0.0) + self.glance.pitch_max:
                        self._begin_rise(now)  # 接手位置離對話姿勢太遠（例如從休息姿勢手動接手）：先同步慢慢抬上去
                    if awake_idle:
                        # 醒著閒置（ADR-0031）：對話姿勢＋東張西望，不是平視；本機產生，不需要 Nous 的租約
                        dp, dy = self.glance.offset(now) if self.features["presence_head_motion"] else (0.0, 0.0)
                        tgt["head_pitch"] += self.talk_pitch + dp
                        tgt["head_yaw"] += dy
                    else:
                        self.glance.reset()
                    a.stream_head(tgt, now, local=awake_idle)

            self._try_step(now)
            self._maybe_resend_hello(now)
            out = a.update(now, dt)
            for name, fields in out.events:
                if name == "link_lost":
                    self._cancel_gesture("link_lost")
                    self._clear_hold("link_lost")
                    self._end_tracking()
                    self.presence.set("idle", None, now)
                    if self.eyes is not None:  # 斷線：這段話的情緒、有時限的表情都不留（ADR-0023 §3）
                        self.eyes.presence_changed("idle")
                    self.presence_motion = False
                    self._idle_halt = self._idle_halt or "link_lost"  # 先前喊過停的照舊算喊停
                    self._local_wake_until = None
                self._event(name, **fields)
                self._state_dirty = True
            legs = self._posture_step(now, dt, r)
            if legs is not None:
                self.body.step(out.head, out.velocity, now, legs=legs)
            else:
                self.body.step(out.head, out.velocity, now)
            if self._latency_from is not None and out.head and self._prev_head_out and out.head != self._prev_head_out:
                self.motion_latency_ms.append(round((now - self._latency_from) * 1000.0, 1))
                self._latency_from = None
            self._prev_head_out = out.head
            self._sync_eyes(now)
            self._battery_step(now, self.reading)
            self._auto_off_step(now)
            if self.voice is not None:
                self.voice.presence(self.presence.state, now)

            self._hz_n += 1
            if self._hz_t0 is None:
                self._hz_t0 = now
            elif now - self._hz_t0 >= 1.0:
                self.loop_hz = self._hz_n / (now - self._hz_t0)
                self._hz_t0, self._hz_n = now, 0

            if self.connected and (self._state_dirty or now - self._last_state >= STATE_PERIOD_S):
                self._last_state, self._state_dirty = now, False
                self._out.append(self.protocol.make("state", **self.state_fields()))
            return self._flush()


def _fmt_angles(applied: dict) -> str:
    """給 log 看的角度（度）；只有關節角度與時間，沒有對話內容。"""
    parts = [f"{n} {math.degrees(v):+.0f}°" for n, v in applied.items() if n in HEAD_JOINTS]
    return "、".join(parts) or "沒有角度"


def _cpu_temp() -> float | None:
    try:
        return round(int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000.0, 1)
    except (OSError, ValueError):
        return None
