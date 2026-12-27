"""導航器：定位＋規劃＋路徑追蹤＋任務狀態機＋回充＋安全規則。

用法（每個控制週期呼叫一次 `step`）：

    nav = Navigator(load_map(path))
    ack = nav.go_to("brother_room")        # 或 nav.return_home()、nav.cancel()
    out = nav.step(frame)                  # SensorFrame → NavOutput（速度、頭部目標、事件）

同時只有一個任務。任務的進度、完成、失敗以 duck-link v0 的 `event` 訊息形狀放在 `NavOutput.events`。
失敗原因是固定代碼：`door_closed`、`lost`、`blocked`、`forbidden`、`timeout`、`fell`、`cancelled`、`dock_failed`。

速度指令只用步態反應表裡可靠的組合（`gait.py`）：前進、後退各用一個固定值，原地轉用兩種大小，轉向連續可調；**不用側移**。
數值看底盤設定檔（`chassis.py`）：雙足是前進 0.15、後退 −0.15、原地轉 ±1.0 或 ±0.6（也是不給設定檔時的預設）；
履帶的由 `data/chassis/tracks_legless.json` 決定。走路時頭回正，停下才轉頭掃描（雙足模擬量測：走路時轉頭會讓步態停住）。
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

from .front import STALE, NearLayer, SeenLayer
from .gait import GaitModel
from .dock_confirm import ConfirmConfig, DockConfirm
from .doorview import above_door, door_view
from .geometry import Pose2D, compose, inverse, rect_distance, to_body, to_map, wrap
from .look_link import door_ok, tag_specs
from .localization import Localizer, LocalizerConfig
from .mapfile import DuckMap
from .planner import CostMap, Plan, PlanError, PlannerConfig, plan_path
from .dockalign import DOCK_LOOK, LOOK_UP, AlignConfig, DockLook, Look, dock_look_pose, dock_tags, solve
from .tagscan import TagScan, plan_views
from .tagview import HeadCam
from .types import HeadTarget, NavOutput, SensorFrame

PROTOCOL_VERSION = "0.1"
#: 鏡頭資料的 `head.blocked`（感知端照抄 duckd 的 `look.blocked`）裡「頭暫時被借走、會還」的值。
#: 其他（parked、relaxed、rest、estop，以及不認得的）等不到，直接失敗
HEAD_BORROWED = ("conversation", "gesture", "tracking", "local")

FAIL_REASONS = ("door_closed", "lost", "blocked", "forbidden", "timeout", "fell", "cancelled", "dock_failed", "undock_failed")

#: 機身原點到背後觸點凸台外表面的距離（m）：`robot.xml` 的 body_back 幾何在 base 的 x = −0.019，
#: 凸台外表面在列印座標 x = −0.143（`hardware/dock/cad/dock_cad/params.py` 的 `BOSS_FACE_X`）。
BASE_TO_CONTACT_M = 0.162
#: 重試後才由插座確認接上時的位置（m）與航向（rad）不確定度，和人手動設位置同一級（`tapgo` 的 SET_SIGMA_*；暫定）
PLUG_RETRY_SIGMA = (0.10, math.radians(5.0))


@dataclass
class NavConfig:
    arrive_tol_m: float = 0.12
    final_yaw_tol: float = 0.20
    #: 終點轉向（go_to 的目的地有 yaw 時；中途路點不用）停下再檢查（ADR-0028 §2.10）。0＝舊行為：轉到容差內就算到、不停下複查。
    #: 大於 0：轉到「預估滑轉後落在容差中間」就放掉指令 → 停 `final_yaw_settle_s` → 用陀螺儀的偏航再量；
    #: 還在容差外就用細轉速（`TURN_CMD_FINE`）補，最多補這麼多次。補完還不到：照樣 mission_done，
    #: 但 `final_yaw.ok` 是 false、帶最後差幾度（位置到了；duck-link 沒有「角度不準」的失敗原因，不拿別的原因充數）。
    #: 雙足維持 0；履帶設定檔打開（暫定，待實機驗證）。
    final_yaw_fixes: int = 0
    #: 停下再檢查這個流程用的容差（rad）。和 `final_yaw_tol` 分開：回充到充電座前那一點、等門站位走舊流程，
    #: 照舊用 `final_yaw_tol`（履帶設定檔不改它，維持 0.20），數值與流程都不變。
    final_yaw_fix_tol: float = 0.05
    final_yaw_settle_s: float = 1.0
    #: 放掉轉向指令後還會多轉多久（s × 陀螺儀量到的角速度）；同回充的 `dock_turn_coast_s`。
    final_yaw_coast_s: float = 0.10
    #: 每一次補轉的時間上限（s）：轉不動（低於最小可轉速）時不會一直耗著，直接進下一次複查。
    final_yaw_fix_timeout_s: float = 6.0
    #: 補轉的最低車身轉速（rad/s）：補轉速度照「誤差 ÷（2 × 學到的滑轉時間）」放慢，誤差小就轉得慢、滑得少，
    #: 但不低於這個值（太慢履帶可能轉不動；實機的最小可轉速未實測，暫定）。
    final_yaw_min_rate: float = 0.05
    lookahead_m: float = 0.35
    #: 巡航速度（m/s）：**只有沿路徑往前走時**用它；最後 `cruise_slow_m` 公尺、出座、座前對位、進座、退出、原地轉
    #: 都照 `gait` 的指令，不跟著變快。None＝沒有另外的巡航速度（整趟同一個前進指令）。
    cruise_mps: float | None = None
    cruise_slow_m: float = 0.30
    turn_enter: float = 0.70
    turn_exit: float = 0.22
    k_heading: float = 2.2
    #: 不確定度的「先停下來看一看」門檻（比「未定位」門檻低）。
    soft_pos_sigma: float = 0.16
    soft_since_tag_s: float = 4.0
    scan_hold_s: float = 1.4
    #: 找標籤時轉頭的角度（只在速度 0 時）。2026-12-04 從 0.5 縮到 0.3：頭的重量還沒秤，模擬裡頭取上限時站著轉到 −0.5 會跌倒（walk-weekend-sim §4.3）。
    scan_head_yaw: float = 0.3
    scan_rotate_rad: float = 1.6
    lost_timeout_s: float = 45.0
    mission_timeout_s: float = 600.0
    max_replans: int = 3
    max_replans_same_spot: int = 10
    #: 門關著時停在門前多遠（m，離門中心）。
    door_standoff_m: float = 0.5
    #: 停在門前後，左右各轉一次看完整個門寬，才回報這一片像不像門板（ADR-0035 §6；只在鏡頭模式有用，叫起床的任務才打開）。
    #: 看完把 `door_view` 放進 `mission_failed` 的 data；原因照舊是 `door_closed`。數值暫定。
    door_check: bool = False
    #: 往門邊看的時候，門邊離畫面中線留這麼多（rad）；最多轉離正面多少
    door_check_inset: float = 0.17
    door_check_max_turn: float = 0.75
    #: 每個方向停多久收資料（s）；看不清楚時最多等多久
    door_check_hold_s: float = 0.6
    door_check_wait_s: float = 3.0
    #: 要左右看的時候站遠一點（m）：扣掉到點容許量 0.12，門板仍在鏡頭看得到的範圍（約 0.37 m 起）裡
    door_check_standoff_m: float = 0.6
    #: 比這個站位近超過這麼多（m），先回站位再看
    door_check_close_m: float = 0.08
    #: 2D 看起來是門板時，再抬頭看門口上方通不通（感知端的 `door_view`，ADR-0035 §6.1）。預設關。只會把「門關著」改成
    #: 「進不去，不確定」，不會反過來，也不會因此往前走。數值都是假設值，沒有實機。
    door_look: bool = False
    #: 位置不確定度（1σ）超過這個就不看：門的位置差 0.8 m 以上時，關著的門可能被看成通的；3σ 要在 0.6 m 內
    door_look_max_sigma_m: float = 0.20
    door_look_min_obs: int = 3
    #: 從這個高度以下就看得到後面，才算不是門（m）
    door_look_open_m: float = 0.8
    door_look_hold_s: float = 1.5
    door_look_timeout_s: float = 8.0
    #: 估計位置離禁區的距離小於「這個值＋不確定度」就立刻停下、任務失敗。
    zone_guard_m: float = 0.20
    zone_guard_sigma_gain: float = 1.0
    #: 正前方的緊急停止區（機身座標）：x 在這個範圍、|y| 小於半寬內有障礙點就不往前走。
    stop_zone_x: tuple[float, float] = (0.05, 0.30)
    stop_zone_half_w: float = 0.13
    stop_zone_wait_s: float = 4.0
    #: 前方鏡頭模式（ADR-0029）。False＝第一階段（沒有鏡頭、有人看著），下面這些都不用，行為完全不變。
    #: True：停止區看鏡頭的點＋近車圖層；看不清楚不前進；停滿 4 s 才繞，近車圖層併進規劃；每個障礙各繞兩次。
    front_vision: bool = False
    #: 停車走廊半寬（m）：感知的走廊 0.16 m（ADR-0029 §0 第 3 點），比 `stop_zone_half_w` 寬
    front_corridor_half_w: float = 0.16
    #: 同一個障礙繞幾次（使用者決定「繞兩次都失敗就任務失敗」：第 3 次被擋就失敗）
    front_max_replans: int = 2
    #: 離上次被擋的位置超過這麼遠，這個障礙的次數歸零（C 線提，暫定）
    front_strike_reset_m: float = 1.0
    #: 想前進卻看不清楚，連續這麼久就失敗（使用者決定「超過 10 秒」；收到一包看得清楚的就歸零）
    front_blind_fail_s: float = 10.0
    #: 頭被更高優先序的來源借走（手勢、追蹤等）時另計的上限（整合線定，暫定）。對話另外算：`talk_max_s`
    front_borrowed_fail_s: float = 60.0
    #: 走到一半有人講話：停著等，一趟累計最多這麼久，不算進任務時限（使用者 2026-12-25 採用：最多等 5 分鐘）
    talk_max_s: float = 300.0
    #: 這一次停下來超過這麼久（含 `talk_settle_s`）、等完要接著走，才算一次「我繼續走了」（`resumes`；同上）
    talk_say_s: float = 10.0
    #: 對話狀態停了這麼久才算講完（暫定）。Nous 查東西時（presence `working`）duckd 不算對話，中間會空一小段
    talk_settle_s: float = 3.0
    #: 停著等時，轉速低於這個（rad/s）當成陀螺儀雜訊，不算在轉：不然等 5 分鐘光是雜訊就會估不準（假設值，沒有實機量過）
    talk_still_rate: float = 0.05
    #: navigating 以外的階段（離座、靠座、退出充電座）不繞路：前方有東西就停著等，連續這麼久就失敗（暫定）
    front_phase_block_fail_s: float = 20.0
    #: 靠座（dock_approach）時，落在地圖上充電座結構（外擴這麼多）裡的點不算障礙：面向充電座走，一定看得到它
    front_dock_ignore_m: float = 0.10
    #: 繞路時障礙往後看不到的部分（ADR-0029 §8.7；數值暫定）：停下重新規劃時，近車圖層每個點從鏡頭看過去的後方
    #: 這麼深、而且沒記到是地面（`seen`）的格子，當成障礙的延伸（只膨脹機身半寬）。鏡頭只看得到障礙的正面，
    #: 箱子有多深看不到；不延伸的話，繞過去時車身側面可能擦到它的後半段。感知沒給 `seen`（舊版）時不延伸。
    front_shadow_replan: bool = True
    front_shadow_depth_m: float = 0.30
    #: 離車中心這麼近的格子不標（車身自己站的地方，標了會規劃不出去）
    front_shadow_keep_clear_m: float = 0.30
    #: 標成不能走的格子記多久（s）；之後看到是地面就提早清掉
    front_shadow_ttl_s: float = 30.0
    progress_interval_s: float = 5.0
    #: 送出移動指令後多久還沒踏步就算沒起步。
    stall_s: float = 3.0
    max_stalls: int = 3
    # 回充。
    dock_far_m: float = 1.25  # 對位起點：機身原點離觸點平面的距離
    dock_turn_extra_m: float = 0.0
    dock_k_y: float = 3.0
    dock_k_h: float = 2.5
    dock_max_heading: float = 0.35
    dock_align_tol_m: float = 0.02
    dock_overrun_m: float = 0.05
    dock_back_heading: float = 0.07
    #: 原地轉 180° 之後、開始倒退之前的偏航容許量（rad）；超過就再轉一次（最多 4 次）。雙足沿用原本寫死的 0.09。
    dock_turn_yaw_tol: float = 0.09
    #: 放掉轉身指令後還會多轉多久（s × 目前角速度）。模擬裡步態停得很快。
    dock_turn_coast_s: float = 0.10
    #: 回充的橫向校正量（m，充電座座標的 +y）：加在轉身前的對位線上，用來補掉步態反應表沒涵蓋的系統偏差。
    #: 由實際量到的「進導引座時的平均橫向偏差」決定；模擬的值在 data/dock_trim.sim.json。
    dock_lateral_trim_m: float = 0.0
    dock_back_hold_m: float = 0.10
    dock_back_k_y: float = 2.5
    dock_back_k_h: float = 1.5
    dock_max_attempts: int = 3
    dock_max_align_retries: int = 4
    #: 回充確認窗（ADR-0033 §6）：任務從哪裡開始（`voice`／`console`）決定窗多長；其他規則見 `dock_confirm.py`
    dock_confirm_origin: str = "console"
    dock_confirm: ConfirmConfig = field(default_factory=ConfirmConfig)
    #: 出座（ADR-0032 §2.4.1 第 9 項）：前進到機身原點離觸點平面 `BASE_TO_CONTACT_M`＋這麼遠才算出座。
    #: **未校準**：0.55 m 是模擬（照 ADR-0004 設計 v0）的值，實體充電座沒量過；`tapgo --undock-m` 可調。
    undock_m: float = 0.55
    #: 出座的時間上限（s）：只算真的在往前開的時間；被鏡頭擋住、看不清楚停著時不算（不然逾時就照「已出座」進規畫，
    #: 人可能還在扶手之間）。**未校準**（模擬值）；`tapgo --undock-timeout-s` 可調。
    undock_timeout_s: float = 15.0
    #: 讀不到陀螺儀（`frame.gyro_z` 是 None）時停車，是鴨子本機 0.3 s 停車之外的第二層（ADR-0027 §2.4）。
    #: 雙足預設關（維持原本「退回反應表推偏航」）；履帶設定檔打開（2026-12-19 使用者決定移動一律參考 BNO055）。
    require_gyro: bool = False
    #: 連續讀不到超過這麼久就送 0（任務還在、階段不變）；超過 `gyro_fail_s` 任務失敗。
    #: 失敗原因暫用既有的 `lost`，`data.cause = "imu_unavailable"`；要不要成為獨立原因要改 schema 升版，列為後續。
    gyro_stop_s: float = 0.3
    gyro_fail_s: float = 3.0
    #: 鏈輪里程和指令速度交叉檢查（ADR-0028 §2.8）：補「履帶卡住、舵機沒出力，導航還以為照指令在走」的缺口。
    #: 只有 frame 帶 `track_speed`（履帶 duckd 的鏈輪里程）時才會檢查。履帶設定檔由 `stage1_navigator` 打開。
    #: 失敗原因用既有的 `blocked`，`data.cause = "drive_mismatch"`（不改 duck-link schema）。
    drive_check: bool = False
    #: 只在直行時比：|applied vx| ≥ 這個值、|applied yaw| ≤ `drive_check_max_yaw`，而且已經維持 `drive_check_settle_s`（避開加減速）。
    drive_check_min_vx: float = 0.03
    drive_check_max_yaw: float = 0.3
    drive_check_settle_s: float = 0.5
    #: 視窗內「鏈輪路徑 ÷ 指令路徑」超出範圍就停。2026-12-20 實機三趟（木地板、0.06 m/s、等速）是 0.95～1.04，邊界留寬。
    drive_check_window_s: float = 2.0
    drive_check_ratio: tuple[float, float] = (0.6, 1.4)
    #: 卡住：鏈輪速率 < 指令的這個比例，連續這麼久就停（比視窗快）。
    drive_stall_frac: float = 0.2
    drive_stall_s: float = 1.0
    #: 這個任務讀到過鏈輪里程、之後在直行中連續這麼久讀不到：停（`cause = "odometry_lost"`）。
    #: 從來沒讀到過（舊版 duckd、雙足、模擬）不檢查。
    drive_odom_lost_s: float = 1.0
    #: 距離主來源（ADR-0028 §2.9）：有 `frame.track_speed`（履帶鏈輪里程）就用「鏈輪速率 × `odom_scale`」當前進速度，
    #: 沒有才用 applied 指令＋步態反應表。方向（正負）照 applied 指令。航向照舊只用陀螺儀。
    #: 預設關（雙足、模擬沒有鏈輪）；履帶設定檔由 `stage1_navigator` 打開。
    odom_source: bool = False
    #: 鏈輪里程的比例 k（實際 ÷ 鏈輪）。預設 1.0＝**未校正**；校正值放本機校正檔（執行器 `--odom-cal`）。
    odom_scale: float = 1.0
    odom_scale_calibrated: bool = False
    #: 這個任務讀到過鏈輪里程、之後暫時讀不到而退回指令速度時，速度雜訊放大的倍數（從沒讀到過＝舊行為，不放大）。
    odom_fallback_noise: float = 2.0
    #: 純里程模式（ADR-0028 §2.4，家中導航第一階段，沒有標籤）：不停下來掃描找標籤；位置不確定度超過
    #: 「未定位」門檻，或這個任務累積走超過 `dr_max_distance_m`，就停車、任務失敗
    #: （reason `lost`，data.cause `dead_reckoning_limit`）。預設關（雙足與模擬行為不變）。
    dead_reckoning: bool = False
    dr_max_distance_m: float = 8.0
    #: 純里程模式途中停車、抬頭找牆上的標籤來修正位置（`tagscan`、ADR-0037）。預設關。數值都是**模擬**挑的，沒有實機。
    tag_localization: bool = False
    #: 位置不確定度超過這個、而且照地圖算看得到標籤，就停下來找
    tag_soft_sigma_m: float = 0.12
    #: 看完這一輪沒有改善時，不確定度再多這麼多才再停一次
    tag_retry_growth_m: float = 0.04
    #: 不確定度降到這個以下就不再看下一張
    tag_target_sigma_m: float = 0.07
    tag_max_views: int = 3
    #: 規劃時只挑這麼近的標籤（鏡頭到牆，m）
    tag_max_range_m: float = 2.4
    tag_turn_tol: float = 0.08
    tag_hold_s: float = 1.5
    tag_min_obs: int = 5
    tag_spread_m: float = 0.10
    #: 抬頭約 60°、15°/s 要 4 s，加上收觀測
    tag_look_timeout_s: float = 8.0
    tag_lower_s: float = 6.0
    #: 標籤貼的位置與方向量得多準（假設值），以及距離的比例誤差（鏡頭焦距沒校準）
    tag_map_sigma_m: float = 0.03
    tag_map_sigma_yaw: float = math.radians(3.0)
    tag_range_frac: float = 0.03
    #: 讀鏈輪里程時，也把原地轉造成的側移算進去（旋轉中心不在機身原點，轉 180° 位移約 6 cm）。旋轉中心用步態表的值，
    #: **沒有量過**，所以預設關：關著時這段位移完全沒算。
    odom_turn_shift: bool = False
    #: 倒退進座前，在遠、近兩點停車看充電座上的標籤，對不準就不倒退（`dockalign`）。預設關；只用在純里程模式。只有模擬。
    dock_align: bool = False
    align: AlignConfig = field(default_factory=AlignConfig)
    #: 路線追蹤（邊走邊修方向）的轉向指令上限。預設 1.0（原本寫死的值，雙足與模擬行為不變）；
    #: 第一階段慢速首跑（`stage1_navigator(turn_rate=...)`）設成原地轉的轉速，邊走邊轉不會比原地轉快。
    steer_yaw_max: float = 1.0
    localizer: LocalizerConfig = field(default_factory=LocalizerConfig)
    planner: PlannerConfig = field(default_factory=PlannerConfig)


@dataclass
class Mission:
    mission_id: str
    kind: str  # go_to | return_home
    place: str
    goal: Pose2D
    goal_yaw: float | None
    started_t: float
    phase: str = "starting"
    plan: Plan | None = None
    seg: int = 0
    replans: int = 0
    dock_attempts: int = 0
    align_retries: int = 0
    strikes: int = 0
    replans_here: int = 0
    replan_at: tuple[float, float] | None = None
    door_fail: str | None = None
    #: 前方鏡頭模式：上次被障礙擋住時的估計位置（每個障礙分開算次數，ADR-0029 §8.7 第 3 點）
    block_at: tuple[float, float] | None = None
    stalls: int = 0
    last_progress_t: float = -1e9
    request_id: str | None = None
    status: str = "active"  # active | done | failed
    reason: str | None = None
    progress: float = 0.0
    total_m: float = 0.0


class Navigator:
    def __init__(
        self,
        duck_map: DuckMap,
        config: NavConfig | None = None,
        gait: GaitModel | None = None,
        clock_ms=None,
        mock: bool = False,
    ):
        self.map = duck_map
        self.cfg = config or NavConfig()
        self.gait = gait or GaitModel.load()
        self.loc = Localizer(duck_map, self.cfg.localizer)
        self.cm = CostMap(duck_map, self.cfg.planner)
        self.clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        #: 這個導航器接的是 mock／模擬的感測與身體；事件的 data 會帶 `mock: true`。
        self.mock = mock
        self.mission: Mission | None = None
        self.last_mission: Mission | None = None
        self.closed_doors: set[str] = set()
        self.on_dock: bool | None = None
        #: 倒退段走完了、還沒開出來：可能在座上（ADR-0033 §6.2 第 4 點）。不代表已接上
        self.maybe_on_dock = False
        self.confirm = DockConfirm()
        #: 停著等對話：這一趟累計幾秒、這一次從幾秒開始（None＝沒在等）、等超過 `talk_say_s` 又接著走幾次
        self.talk_s = 0.0
        self._talk_from: float | None = None
        self._talk_quiet = 0.0  # 等待中，對話狀態停了多久
        self.resumes = 0
        #: 目前時間（秒）＝最後一個 `SensorFrame.t`，扣掉這一趟停著等對話的時間：等的時候各階段的計時都停住。時間基準由呼叫端決定（模擬從 0、Pi 上是 time.monotonic()，開機秒數）。
        #: 任務的時間起點（`started_t`、階段起點）一律在任務開始後的下一個 frame 補上（`_mission_t_pending`）：
        #: 開始任務時的 self.t 可能是初值 0，或很久以前最後一個 frame 的時間（常駐的呼叫端閒置很久）。
        self.t = 0.0
        self._mission_t_pending = False
        self._n_mission = 0
        self._n_event = 0
        self._last_cmd = (0.0, 0.0, 0.0)
        self._v_est = [0.0, 0.0, 0.0]
        self._turning = False
        self._scan: dict | None = None
        self._tag_reset()
        self._moving_since: float | None = None
        self._gyro_missing_since: float | None = None
        self._dr_distance = 0.0
        self._undock_s = 0.0
        self._reset_drive_check(seen=False)
        self._start_pose: Pose2D | None = None
        self._wz = 0.0
        #: 終點轉向的結果（停下複查打開時才有）：mission_done 帶出去，誠實回報最後差幾度。
        self._final_yaw: dict | None = None
        self._final = {"fixes": 0, "sign": 0.0}
        self._odom_sign = 1.0
        self._src_time = {"odometry": 0.0, "applied": 0.0}  # 這個任務移動中用了哪個距離來源（秒）
        self._stopzone_since: float | None = None
        #: 前方鏡頭模式（ADR-0029）：近車圖層、停止區累積秒數（看不清楚時暫停）、看不清楚與頭被借走的連續秒數
        self._near = NearLayer()
        self._seen = SeenLayer()
        self._seen_given = False  # 最近一包看得清楚的資料有沒有帶 `seen`
        self._front_reset()
        self._phase_t0 = 0.0
        self._events: list[dict] = []
        self._soft_skip_sigma = 0.0
        self._replan_wait_until = 0.0
        self._path_dirty = False
        self._reinit_seen = 0

    # ================================================================ 指令（對應 duck-link 的 action）
    def go_to(self, place: str, request_id: str | None = None) -> dict:
        if self.mission is not None:
            return {"status": "rejected", "reason": "busy_mission", "mission_id": self.mission.mission_id}
        p = self.map.places.get(place)
        if p is None:
            return {"status": "rejected", "reason": "unknown_name"}
        if self.map.dock is not None and place == self.map.dock.place:
            return self.return_home(request_id)
        goal = Pose2D(p.x, p.y, p.yaw if p.yaw is not None else 0.0)
        return self._start("go_to", place, goal, p.yaw, request_id)

    #: 任意點目的地的地點代號（ADR-0030 §4.2）：只出現在本機事件裡，不是 duck-link 的地點名稱
    MAP_POINT = "map_point"

    def go_to_point(self, x: float, y: float, yaw: float | None = None, request_id: str | None = None) -> dict:
        """走到地圖上的任意一點（控制台點地圖出發，ADR-0030）。`yaw` 是到了以後要面向的方向，None＝不另外轉。
        只給本機呼叫（`duck_nav.tapgo run`），duck-link 的 `go_to` 照舊只收地點名稱。檢查由呼叫的人先做。"""
        if self.mission is not None:
            return {"status": "rejected", "reason": "busy_mission", "mission_id": self.mission.mission_id}
        if not all(math.isfinite(v) for v in (x, y) + (() if yaw is None else (yaw,))):
            return {"status": "rejected", "reason": "bad_goal"}
        goal = Pose2D(float(x), float(y), wrap(yaw) if yaw is not None else 0.0)
        return self._start("go_to", self.MAP_POINT, goal, None if yaw is None else wrap(yaw), request_id)

    def return_home(self, request_id: str | None = None) -> dict:
        if self.mission is not None:
            return {"status": "rejected", "reason": "busy_mission", "mission_id": self.mission.mission_id}
        if self.map.dock is None:
            return {"status": "rejected", "reason": "unsupported"}
        d = self.map.dock.pose
        gx, gy = to_map(d, self.cfg.dock_far_m, self._dock_pre_turn_offset())
        goal = Pose2D(gx, gy, wrap(d.yaw + math.pi))
        return self._start("return_home", self.map.dock.place, goal, goal.yaw, request_id)

    def cancel(self, mission_id: str | None = None, detail: dict | None = None) -> dict:
        """取消任務。`detail` 會放進 mission_failed 事件的 data（例如執行器的 `cause`）。"""
        m = self.mission
        if m is None or (mission_id is not None and mission_id != m.mission_id):
            return {"status": "rejected", "reason": "no_mission"}
        self._fail("cancelled", detail)
        return {"status": "accepted", "mission_id": m.mission_id}

    def take_events(self) -> list[dict]:
        """拿走 step 以外產生的事件（例如 `cancel`）；之後的 `NavOutput.events` 不會再出現它們。"""
        ev, self._events = self._events, []
        return ev

    def where(self) -> dict:
        """`where` 指令與 `state.location` 的資料：只有地點 ID 與不確定度，不含座標。"""
        pose = self.loc.pose
        localized = self.loc.localized
        place = self.map.nearest_place(pose.x, pose.y) if (pose and localized) else None
        room = self.map.room_at(pose.x, pose.y) if (pose and localized) else None
        sig = self.loc.pos_sigma
        return {
            "place": place,
            "room": room,
            "localized": bool(localized),
            "uncertainty_m": round(sig, 3) if math.isfinite(sig) else None,
            "on_dock": self.on_dock,
            "map_version": self.map.map_version,
            "mock": self.mock,
        }

    def location_state(self) -> dict:
        w = self.where()
        return {k: w[k] for k in ("place", "localized", "uncertainty_m", "on_dock")}

    def places(self) -> dict:
        return {"map_version": self.map.map_version, "synthetic_map": self.map.synthetic, "places": self.map.places_summary()}

    def mission_status(self, mission_id: str | None = None) -> dict:
        m = self.mission or self.last_mission
        if m is None or (mission_id is not None and m.mission_id != mission_id):
            return {"status": "rejected", "reason": "no_mission"}
        return {
            "status": "accepted",
            "data": {
                "mission_id": m.mission_id,
                "kind": m.kind,
                "place": m.place,
                "phase": self.event_phase(m),
                "progress": round(m.progress, 3),
                "state": m.status,
                "reason": m.reason,
                "mock": self.mock,
            },
        }

    def mission_state(self) -> dict | None:
        """`state.mission` 的形狀；沒有進行中的任務回傳 None。"""
        m = self.mission
        if m is None:
            return None
        return {"mission_id": m.mission_id, "kind": m.kind, "phase": self.event_phase(m), "progress": round(m.progress, 3)}

    def set_docked(self, sigma_xy: float = 0.01, sigma_yaw: float = 0.04) -> None:
        """告訴導航「現在停在充電座上」（電氣訊號或人工確認）。位姿由充電座的機械位置決定。"""
        self.loc.set_pose(self.map.dock_base_pose(BASE_TO_CONTACT_M), sigma_xy, sigma_yaw)
        self.on_dock = True

    # ================================================================ 內部：任務與事件
    def _start(self, kind: str, place: str, goal: Pose2D, goal_yaw, request_id) -> dict:
        self._n_mission += 1
        m = Mission(f"m_{self._n_mission:04d}", kind, place, goal, goal_yaw, self.t, request_id=request_id)
        self.mission = m
        self.closed_doors.clear()  # 門可能已經開了：每個任務重新判斷
        self._reinit_seen = self.loc.reinit_count
        self._replan_wait_until = 0.0
        self._path_dirty = False
        self._turning = False
        self._scan = None
        self._tag_reset()
        self._moving_since = None
        self._stopzone_since = None
        self._near.clear()
        self._seen.clear()
        self._front_reset()
        self._dr_distance = 0.0
        self._undock_s = 0.0
        self.maybe_on_dock = False
        self.confirm = DockConfirm(self.cfg.dock_confirm_origin, self.cfg.dock_confirm)
        self._reset_drive_check(seen=False)
        self._src_time = {"odometry": 0.0, "applied": 0.0}
        self._final, self._final_yaw = {"fixes": 0, "sign": 0.0}, None
        self.talk_s, self._talk_from, self.resumes = 0.0, None, 0
        self._start_pose = self.loc.pose  # 任務開始時的估計姿態：完成時回報「相對起點」的位移（不給地圖座標）
        self._set_phase("undocking" if self.on_dock else "planning")
        # self.t 不一定是「現在」：還沒收到過 frame 時是初值 0（2026-12-20 Pi 首跑：runner 在第一拍之前 go_to，
        # started_t = 0，第一拍 t ≈ 開機秒數 > 600 s，立刻 timeout）；常駐的呼叫端閒置很久時是很久以前的 frame 時間。
        # 所以 started_t 與階段起點一律在下一個 frame 改成 frame.t。
        self._mission_t_pending = True
        return {"status": "accepted", "mission_id": m.mission_id}

    def _set_phase(self, phase: str) -> None:
        if self.mission is not None:
            self.mission.phase = phase
        self._phase_t0 = self.t
        self._turning = False
        self._moving_since = None

    def _emit(self, event: str, reason: str | None = None, data: dict | None = None) -> None:
        self._n_event += 1
        msg = {
            "protocol_version": PROTOCOL_VERSION,
            "type": "event",
            "sent_at_ms": int(self.clock_ms()),
            "event": event,
            "event_id": f"nav_{self._n_event:06d}",
        }
        m = self.mission
        if m is not None:
            msg["mission_id"] = m.mission_id
            if m.request_id:
                msg["request_id"] = m.request_id
        if reason is not None:
            msg["reason"] = reason
        d = dict(data or {})
        if self.mock:
            d["mock"] = True
        if d:
            msg["data"] = d
        self._events.append(msg)

    def event_phase(self, m: Mission | None = None) -> str | None:
        """往外報的階段（事件、`mission_status`、`tapgo` 的進度行）。`dock_confirm` 只給開窗那一則 `mission_progress` 用
        （Nous 看到它就開始補讀，ADR-0033 §6.4），其他地方一律報 `docking`。沒有任務是 None。"""
        m = m or self.mission
        if m is None:
            return None
        return {"dock_confirm": "docking", "door_check": "final_turn"}.get(m.phase, m.phase)

    @property
    def confirming(self) -> bool:
        """回充確認窗開著：車停穩了，在座上等插座的讀值。執行器據此讓頭抬起來。"""
        return self.mission is not None and self.mission.phase == "dock_confirm" and self.confirm.is_open

    def note(self, detail: str, data: dict | None = None) -> None:
        """執行器記一筆進度事件（例如頭不能用），任務沒在跑就不記。事件下一次 `step` 一起送出。"""
        m = self.mission
        if m is None:
            return
        self._emit("mission_progress", None, {"kind": m.kind, "phase": self.event_phase(), "detail": detail,
                                              "progress": round(m.progress, 3), **(data or {})})

    def _fail(self, reason: str, detail: dict | None = None) -> None:
        assert reason in FAIL_REASONS, reason
        m = self.mission
        if m is None:
            return
        m.status, m.reason = "failed", reason
        w = self.where()
        self._emit("mission_failed", reason, {"kind": m.kind, "place": m.place, "phase": self.event_phase(), "near": w["place"], **self._travel(),
                                              **(detail or {})})
        self.last_mission, self.mission = m, None
        self._scan = None
        self._tag_scan = None
        self._dock_look = None

    def _reset_drive_check(self, seen: bool | None = None) -> None:
        self._dc_since: float | None = None  # 直行條件從何時開始成立
        self._dc_win: list[tuple[float, float, float]] = []  # (t, 鏈輪路徑, 指令路徑)
        self._dc_stall_since: float | None = None
        self._dc_lost_since: float | None = None
        if seen is not None:
            self._dc_seen = seen  # 這個任務讀到過鏈輪里程

    def _drive_check(self, frame: SensorFrame) -> dict | None:
        """鏈輪里程 vs 指令速度（ADR-0028 §2.8）。有問題回失敗的 data，否則 None。"""
        cfg = self.cfg
        ts = frame.track_speed
        if ts is not None:
            self._dc_seen = True
        cmd = frame.applied_cmd
        # 不看 `stepping`（duckd 的 `measured.moving`）：履帶真的卡住時它就是 False，正是要抓的情況。
        # 扭力關著（off）時 FrameBuilder 已把 applied 設成 0，本來就進不來。
        straight = cmd is not None and abs(cmd[0]) >= cfg.drive_check_min_vx and abs(cmd[2]) <= cfg.drive_check_max_yaw
        if not straight or not self._dc_seen:
            self._reset_drive_check()
            return None
        if self._dc_since is None:
            self._dc_since = self.t
        if self.t - self._dc_since < cfg.drive_check_settle_s:
            return None
        vx = abs(cmd[0])
        if ts is None:
            self._dc_win.clear()
            self._dc_stall_since = None
            if self._dc_lost_since is None:
                self._dc_lost_since = self.t
            if self.t - self._dc_lost_since >= cfg.drive_odom_lost_s:
                return {"cause": "odometry_lost", "odometry_missing_s": round(self.t - self._dc_lost_since, 2)}
            return None
        self._dc_lost_since = None
        if ts < cfg.drive_stall_frac * vx:
            if self._dc_stall_since is None:
                self._dc_stall_since = self.t
            if self.t - self._dc_stall_since >= cfg.drive_stall_s:
                return {"cause": "drive_mismatch", "mode": "stalled", "track_mps": round(ts, 3), "cmd_vx": round(vx, 3),
                        "stalled_s": round(self.t - self._dc_stall_since, 2)}
        else:
            self._dc_stall_since = None
        dt = max(frame.dt, 0.0)
        self._dc_win.append((self.t, ts * dt, vx * dt))
        while self._dc_win and self.t - self._dc_win[0][0] > cfg.drive_check_window_s:
            self._dc_win.pop(0)
        span = self._dc_win[-1][0] - self._dc_win[0][0]
        if span >= cfg.drive_check_window_s - 0.1:
            want = sum(w[2] for w in self._dc_win)
            ratio = sum(w[1] for w in self._dc_win) / want if want > 0 else 1.0
            lo, hi = cfg.drive_check_ratio
            if not lo <= ratio <= hi:
                return {"cause": "drive_mismatch", "mode": "ratio", "ratio": round(ratio, 3), "window_s": round(span, 2)}
        return None

    def _travel(self) -> dict:
        """這趟的估計位移，以任務開始時的姿態為原點（前方 +x、左方 +y）：給實機量誤差用（實測停點直接和它比）。
        只有相對量，沒有地圖座標（真實地圖的座標不外流，ADR-0028 §2.7）。"""
        a, b = self._start_pose, self.loc.pose
        if a is None or b is None:
            return {}
        fx, ly = to_body(a, b.x, b.y)
        tr = {"path_m": round(self._dr_distance, 3), "forward_m": round(fx, 3), "left_m": round(ly, 3),
              "turn_deg": round(math.degrees(wrap(b.yaw - a.yaw)), 1)}
        if self.cfg.odom_source:  # 距離來源：鏈輪里程（× k，是否校正）與退回指令速度各用了幾秒
            tr["distance_source"] = {"odometry_s": round(self._src_time["odometry"], 1), "applied_s": round(self._src_time["applied"], 1),
                                     "odom_k": self.cfg.odom_scale, "odom_k_calibrated": self.cfg.odom_scale_calibrated}
        return {"travel": tr}

    def _done(self, data: dict | None = None) -> None:
        m = self.mission
        m.status, m.progress = "done", 1.0
        self._emit("mission_done", None, {"kind": m.kind, "place": m.place, **(data or {})})
        self.last_mission, self.mission = m, None

    # ================================================================ 主迴圈
    @property
    def paused_s(self) -> float:
        """這一趟不算進任務時限的累計等待：回充確認窗＋停著等對話。"""
        return self.confirm.spent_s + self.talk_s

    @property
    def talk_waiting(self) -> bool:
        return self._talk_from is not None

    def _talk_step(self, frame: SensorFrame) -> bool:
        """有人在講話就停著等；回傳這一拍是不是在等。抬頭看標籤或門口、回充確認窗本來就停著，照原本的規則，不在這裡等。

        兩個來源任一個說在對話就等：duckd 的回覆（`frame.talking`，每 0.5 s），和感知端照抄的 `head.blocked`（各自讀 duckd，
        對話開始與結束時會比前者早或晚一點）。"""
        head = getattr(frame.front, "head", None) if self.cfg.front_vision else None
        talking = frame.talking or (isinstance(head, dict) and head.get("blocked") == "conversation")
        self._talk_quiet = 0.0 if talking else self._talk_quiet + max(frame.dt, 0.0)
        talking = talking or (self._talk_from is not None and self._talk_quiet < self.cfg.talk_settle_s)
        if self.mission is None or self.mission.phase == "dock_confirm" or self.looking_up or not talking:
            if self._talk_from is not None:
                waited, self._talk_from = self.talk_s - self._talk_from, None  # 整段停下來的時間，含 `talk_settle_s`
                if self.mission is not None:
                    said = waited > self.cfg.talk_say_s and self._dr_distance > 0.02  # 還沒出發就在講的，不說「繼續」
                    self.resumes += said
                    self.note("conversation_over", {"waited_s": round(waited, 1), "resumes": self.resumes})
            return False
        if self._talk_from is None:
            self._talk_from = self.talk_s
            self.note("conversation_wait")
        self.talk_s += max(frame.dt, 0.0)
        return True

    def step(self, frame: SensorFrame) -> NavOutput:
        waiting = self._talk_step(frame)
        self.t = frame.t - self.talk_s
        if self._mission_t_pending:
            self._mission_t_pending = False
            if self.mission is not None:
                self.mission.started_t = self.t
                self._phase_t0 = self.t
                if self.mission.phase == "undocking":
                    self.confirm.left_dock(self.t + self.talk_s)
        cfg = self.cfg
        # ---- 1. 定位：預測＋更新 ----
        cmd = frame.applied_cmd if frame.applied_cmd is not None else self._last_cmd
        tgt = self.gait.response(cmd[0], cmd[2])
        if frame.stepping is False and abs(cmd[0]) < 1e-6 and abs(cmd[2]) < 1e-6:
            tgt = (0.0, 0.0, 0.0)
        a = min(1.0, frame.dt / self.gait.tau_s) if frame.dt > 0 else 0.0
        self._v_est = [v + (t_ - v) * a for v, t_ in zip(self._v_est, tgt)]
        if frame.stepping is False and all(abs(c) < 1e-6 for c in cmd):
            self._v_est = [0.0, 0.0, 0.0]
        if frame.lifted:
            # 被抱起來：位置不可信。丟掉定位與用舊位置記下的障礙，之後重新找標籤。
            self.loc.reset()
            self.cm.dynamic.clear()
            self.cm.unknown.clear()
            self.cm._rebuild()
            self._near.clear()
            self._seen.clear()
            self.closed_doors.clear()
            self.on_dock = self.maybe_on_dock = False
            self._v_est = [0.0, 0.0, 0.0]
            if self.mission is not None and self.mission.phase not in ("localizing",):
                self._scan = None
                self._set_phase("planning")
        gyro = frame.gyro_z is not None
        if gyro:
            self._gyro_missing_since = None
        elif self._gyro_missing_since is None:
            self._gyro_missing_since = self.t
        wz = frame.gyro_z if gyro else self._v_est[2]
        if waiting and abs(wz) < cfg.talk_still_rate and (frame.track_speed or 0.0) < 1e-3:
            wz = 0.0
        self._wz = wz
        vx, vy, noise = self._v_est[0], self._v_est[1], 1.0
        if cfg.odom_source:
            if abs(cmd[0]) > 1e-3:
                self._odom_sign = 1.0 if cmd[0] > 0 else -1.0
            if frame.track_speed is not None:
                self._dc_seen = True
                vx, vy = self._odom_sign * cfg.odom_scale * frame.track_speed, 0.0
                self._src_time["odometry"] += max(frame.dt, 0.0) if abs(vx) > 1e-3 else 0.0
            elif self._dc_seen:
                noise = cfg.odom_fallback_noise  # 讀到過、暫時讀不到：退回指令速度並放大不確定度
                self._src_time["applied"] += max(frame.dt, 0.0) if abs(vx) > 1e-3 else 0.0
            else:
                self._src_time["applied"] += max(frame.dt, 0.0) if abs(vx) > 1e-3 else 0.0
        if self.mission is not None:
            self._dr_distance += math.hypot(vx, vy) * max(frame.dt, 0.0)
        if cfg.odom_turn_shift and cfg.odom_source and frame.track_speed is not None:
            vy = -wz * self._turn_shift()[0] / 2
        self.loc.predict(frame.dt, vx, vy, wz, gyro, vel_sigma_scale=noise)
        if not cfg.dead_reckoning:  # 純里程模式：標籤只在停車抬頭時由 `tagscan` 收齊再融合一次
            self.loc.update(frame.tags)
        if frame.charging is True and self.map.dock is not None:
            self.set_docked()
        elif frame.charging is False:
            self.on_dock = False

        out = NavOutput()
        m = self.mission
        if m is None:
            self._last_cmd = (0.0, 0.0, 0.0)
            return self._finish(out)
        out.active = True
        self.confirm.watch(self.t + self.talk_s, frame.dock_power)
        if m.phase == "dock_confirm":
            self.confirm.spent_s += max(frame.dt, 0.0)
        if self.looking_up:
            self._look_s += max(frame.dt, 0.0)

        # ---- 2. 不分階段的安全規則 ----
        if frame.fallen:
            self._fail("fell")
            return self._finish(out)
        if self.t - m.started_t - self.confirm.spent_s > cfg.mission_timeout_s:
            self._fail("timeout")
            return self._finish(out)
        if cfg.drive_check:
            bad = self._drive_check(frame)
            if bad is not None:
                self._fail("blocked", bad)
                return self._finish(out)
        if cfg.require_gyro and self._gyro_missing_since is not None:
            missing = self.t - self._gyro_missing_since
            if missing >= cfg.gyro_fail_s:
                self._fail("lost", {"cause": "imu_unavailable", "gyro_missing_s": round(missing, 2)})
                return self._finish(out)
            if missing >= cfg.gyro_stop_s:
                self._moving_since = None
                self._last_cmd = (0.0, 0.0, 0.0)
                return self._finish(out)  # 送 0；任務與階段不變，陀螺儀回來就照原本的階段繼續
        pose = self.loc.pose
        if pose is not None and self.loc.initialized:
            guard = cfg.zone_guard_m + cfg.zone_guard_sigma_gain * min(self.loc.pos_sigma, 0.3)
            for z in self.map.zones.values():
                if rect_distance(pose.x, pose.y, z.rect) < guard:
                    self._fail("forbidden", {"zone": z.id, "zone_kind": z.kind})
                    return self._finish(out)

        if waiting:
            if self.talk_s > cfg.talk_max_s:
                self._fail("timeout", {"cause": "conversation_timeout", "waited_s": round(self.talk_s, 1)})
            self._moving_since = None
            self._last_cmd = (0.0, 0.0, 0.0)
            return self._finish(out)  # 照送 0；階段不變，講完照原本的階段繼續

        # ---- 3. 依階段決定指令 ----
        cmd_out, head = self._phase_step(frame)
        if self.mission is None:  # 這一步結束了任務
            return self._finish(out)
        if cfg.front_vision and self.mission.phase != "navigating":
            # 鏡頭模式的共用閘：navigating 以外會往前走的階段（離座、靠座、退出充電座）也要過同一個判斷
            cmd_out = self._front_gate(frame, cmd_out)
            if self.mission is None:
                return self._finish(out)
        if self.mission.phase == "undocking" and cmd_out[0] > 0.0:
            self._undock_s += max(frame.dt, 0.0)
        # 沒起步的偵測（有足底訊號才做）。
        moving_cmd = abs(cmd_out[0]) > 1e-6 or abs(cmd_out[2]) > 1e-6
        if moving_cmd and frame.stepping is not None:
            if frame.stepping:
                self._moving_since = self.t
            elif self._moving_since is None:
                self._moving_since = self.t
            elif self.t - self._moving_since > cfg.stall_s:
                m.stalls += 1
                self._moving_since = self.t
                if m.stalls > cfg.max_stalls:
                    self._fail("blocked", {"detail": "gait_did_not_start"})
                    return self._finish(out)
        else:
            self._moving_since = None
        out.vx, out.vy, out.yaw_rate = cmd_out
        out.head = head
        # 進度事件。
        if self.t - m.last_progress_t >= cfg.progress_interval_s:
            m.last_progress_t = self.t
            w = self.where()
            self._emit("mission_progress", None, {"kind": m.kind, "phase": self.event_phase(), "progress": round(m.progress, 3), "near": w["place"], "uncertainty_m": w["uncertainty_m"]})
        self._last_cmd = cmd_out
        return self._finish(out)

    def _finish(self, out: NavOutput) -> NavOutput:
        if self.mission is None:
            out.vx = out.vy = out.yaw_rate = 0.0
            out.head = HeadTarget()
            self._last_cmd = (0.0, 0.0, 0.0)
            out.active = False
        out.events, self._events = self._events, []
        return out

    # ================================================================ 階段
    def _phase_step(self, frame: SensorFrame):
        m = self.mission
        stop = (0.0, 0.0, 0.0)
        head0 = HeadTarget()
        ph = m.phase

        # 純里程模式：不掃描；未定位或走太遠就停（ADR-0028 §2.4）。
        if self.cfg.dead_reckoning:
            too_far = self._dr_distance > self.cfg.dr_max_distance_m
            if not self.loc.localized or too_far:
                self._fail("lost", {"cause": "dead_reckoning_limit", "pos_sigma_m": round(self.loc.pos_sigma, 3),
                                    "distance_m": round(self._dr_distance, 2), "limit": "distance" if too_far else "uncertainty"})
                return stop, head0
            if self.cfg.tag_localization:
                if self._tag_scan is None and ph == "navigating" and self.t >= self._tag_next_t:
                    self._tag_maybe_start(frame.look_ok)
                if self._tag_scan is not None:
                    return self._tag_step(frame), head0
        # 掃描（未定位或不確定度偏高）可以打斷大部分階段。
        elif ph in ("planning", "navigating", "final_turn", "final_settle", "dock_approach", "localizing"):
            need = not self.loc.localized
            soft = (
                ph == "navigating"
                and self.loc.pos_sigma > max(self.cfg.soft_pos_sigma, self._soft_skip_sigma)
                and self.loc.since_tag_s > self.cfg.soft_since_tag_s
            )
            if self.loc.since_tag_s < 1.0:
                self._soft_skip_sigma = 0.0
            if self._scan is None and (need or soft):
                self._scan = {"stage": "settle", "t0": self.t, "start": self.t, "rot": 0.0, "rot_total": 0.0, "hard": need, "resume": "planning"}
                if ph != "localizing":
                    m.phase = "localizing"
            if self._scan is not None:
                return self._scan_step(frame)

        if ph == "undocking":
            return self._undock_step(frame)
        if ph == "localizing":  # 掃描結束
            self._set_phase("planning")
            ph = "planning"
        if ph == "planning":
            return self._plan_step(), head0
        if ph == "navigating":
            return self._navigate_step(frame), head0
        if ph == "final_turn":
            return self._final_turn_step(), head0
        if ph == "final_settle":
            return self._final_settle_step(), head0
        if ph == "door_check":
            return self._door_check_step(frame), head0
        if ph == "dock_approach":
            return self._dock_approach_step(frame), head0
        if ph in ("dock_look_far", "dock_look_near"):
            self._dock_look_step(frame)
            return stop, head0
        if ph == "dock_turn_out":
            return self._dock_turn_out_step(), head0
        if ph == "dock_settle" and self.cfg.dock_align and self.cfg.dead_reckoning:
            self._dock_look_start("dock_look_near")
            return stop, head0
        if ph == "dock_settle":
            if self.t - self._phase_t0 > 1.5:
                _, yd = self._dock_xy()
                err = yd - self._dock_pre_turn_offset()
                if abs(err) <= self.cfg.dock_align_tol_m:
                    self._set_phase("dock_turn")
                else:
                    m.align_retries += 1
                    if m.align_retries > self.cfg.dock_max_align_retries:
                        self._fail("dock_failed", {"detail": "align", "attempts": m.dock_attempts})
                    else:
                        self._set_phase("dock_retreat")
            return stop, head0
        if ph == "dock_turn":
            return self._dock_turn_step(), head0
        if ph == "dock_settle2":
            if self.t - self._phase_t0 > 1.0:
                e = wrap(self.map.dock.pose.yaw - self.loc.pose.yaw)
                self._turn_fixes = getattr(self, "_turn_fixes", 0)
                if abs(e) > self.cfg.dock_turn_yaw_tol and self._turn_fixes < 4:
                    self._turn_fixes += 1
                    self._set_phase("dock_turn")
                else:
                    self._turn_fixes = 0
                    m.dock_attempts += 1
                    self._set_phase("dock_back")
            return stop, head0
        if ph == "dock_back":
            return self._dock_back_step(frame), head0
        if ph == "dock_confirm":
            return self._dock_confirm_step(frame), head0
        if ph == "dock_retreat":
            return self._dock_retreat_step(), head0
        return stop, head0

    # ---------------------------------------------------------------- 停車抬頭找標籤（純里程模式；`tagscan`）
    def _tag_reset(self) -> None:
        self._tag_scan: TagScan | None = None
        self._dock_look: DockLook | None = None
        self._looks: list[Look] = []
        self._look_prior = None
        self._look_s = 0.0  # 這個任務抬頭找標籤的時間合計
        self._tag_skip = 0.0
        self._tag_gone: set[int] = set()  # 真的看了卻不在的標籤：這趟不再為它們停車（座前對位不受影響）
        self._tag_next_t = -math.inf

    @property
    def looking_up(self) -> bool:
        """停車抬頭看標籤（路上或座前）或門口中：執行器據此放開看路，讓頭抬到對話姿勢。"""
        return self.mission is not None and (any(s is not None and s.head_up for s in (self._tag_scan, self._dock_look))
                                             or self._door_spec() is not None)

    @property
    def look_pose(self) -> str:
        """現在停著看東西要用的頭部姿勢：座前照充電座標籤的高度決定，其他都是 `look_up`。"""
        return dock_look_pose(self.map, self.cfg.align) if self._dock_look is not None else LOOK_UP

    def _door_spec(self) -> dict | None:
        m = self.mission
        return self._door_scan.get("spec") if m is not None and m.phase == "door_check" else None

    def look_request(self) -> dict | None:
        """抬著頭時要感知端看什麼：`{"tags": [...]}` 或 `{"door": {...}}`；沒有在看是 None。"""
        if not self.looking_up:
            return None
        spec = self._door_spec()
        if spec is not None:
            return {"door": spec}
        tags = tag_specs(self.map, self.loc.pose)
        if self._dock_look is None:
            return {"tags": tags}
        # 座前只列充電座上的：每列一張看不到的，感知端每張畫面就多找一次
        want: dict = {"tags": [t for t in tags if t["id"] in self._dock_look.ids]}
        if self.look_pose == DOCK_LOOK:  # 頭接近平視時感知端才不會當成「還沒抬到位」；其他時候不帶
            want["pose"] = DOCK_LOOK
        return want

    def _tag_maybe_start(self, look_ok: bool | None = None) -> None:
        if look_ok is False:  # 抬頭看的時間用完了：照原樣用里程走
            return
        if self.loc.pos_sigma <= max(self.cfg.tag_soft_sigma_m, self._tag_skip):
            return
        if self.cfg.dock_align and self._look_s + (self.cfg.tag_max_views + 2) * self.cfg.tag_look_timeout_s > self.cfg.align.look_budget_s:
            return  # 留給座前對位的兩次
        self._tag_next_t = self.t + 0.5  # 看不到標籤的地方不必每拍重算
        p = self.loc.pose
        if self.cm.blocked_xy(p.x, p.y):  # 離東西太近，不在這裡原地轉
            return
        views = [v for v in plan_views(self.map, p, HeadCam(), self.cfg.tag_max_range_m) if v[0] not in self._tag_gone]
        if views:
            self._tag_scan = TagScan(views, self.t, self.loc.pos_sigma)
            self._set_phase("localizing")

    def _tag_step(self, frame: SensorFrame):
        s = self._tag_scan
        wz, done = s.step(self, frame)
        if not done:
            return (0.0, 0.0, wz)
        self._tag_scan = None
        self._tag_gone.update(s.gone)
        data = {"tags_used": s.used, "tags_rejected": s.rejected, "views": s.looked, "tags_gone": sorted(s.gone),
                "sigma_before_m": round(s.sigma0, 3), "sigma_after_m": round(self.loc.pos_sigma, 3)}
        if s.rejected and not s.used:
            self._fail("lost", {"cause": "tag_mismatch", **data})
            return (0.0, 0.0, 0.0)
        self.note("tag_fix" if s.used else "tag_not_seen", data)
        self._tag_skip = self.loc.pos_sigma + self.cfg.tag_retry_growth_m
        self._set_phase("planning")
        return (0.0, 0.0, 0.0)

    # ---------------------------------------------------------------- 掃描找標籤
    def _scan_step(self, frame: SensorFrame):
        cfg, s = self.cfg, self._scan
        stop = (0.0, 0.0, 0.0)
        good = self.loc.confident and self.loc.since_tag_s < 1.0
        if good and s["stage"] != "rotate_stop":
            self._scan = None
            self.mission.phase = "localizing"
            return stop, HeadTarget()
        if self.t - s["start"] > cfg.lost_timeout_s:
            self._fail("lost")
            return stop, HeadTarget()
        st, el = s["stage"], self.t - s["t0"]

        def go(stage):
            s["stage"], s["t0"] = stage, self.t

        if st == "settle":
            if (frame.stepping is False and el > 0.4) or el > 1.2:
                go("left")
            return stop, HeadTarget()
        if st == "left":
            if el > cfg.scan_hold_s:
                go("right")
            return stop, HeadTarget(head_yaw=cfg.scan_head_yaw)
        if st == "right":
            if el > cfg.scan_hold_s * 1.3:
                go("center")
            return stop, HeadTarget(head_yaw=-cfg.scan_head_yaw)
        if st == "center":
            if el > 0.6:
                if not s["hard"] and self.loc.localized:
                    # 只是不確定度偏高：轉頭沒看到標籤也先繼續走，等真的超過「未定位」門檻再原地轉。
                    # 不確定度再長一截之前不重複做同樣的掃描。
                    self._soft_skip_sigma = self.loc.pos_sigma + 0.07
                    self._scan = None
                    self.mission.phase = "localizing"
                    return stop, HeadTarget()
                if s["rot_total"] >= 2 * math.pi + 0.5:
                    self._fail("lost")
                    return stop, HeadTarget()
                s["rot"] = 0.0
                go("rotate")
            return stop, HeadTarget()
        if st == "rotate":
            wz = frame.gyro_z if frame.gyro_z is not None else self._v_est[2]
            s["rot"] += abs(wz) * frame.dt
            s["rot_total"] += abs(wz) * frame.dt
            if s["rot"] >= cfg.scan_rotate_rad or el > 8.0:
                go("rotate_stop")
                return stop, HeadTarget()
            return (0.0, 0.0, self.gait.TURN_CMD), HeadTarget()
        if st == "rotate_stop":
            if (frame.stepping is False and el > 0.4) or el > 1.2:
                go("left")
            return stop, HeadTarget()
        return stop, HeadTarget()

    # ---------------------------------------------------------------- 離開充電座
    def _undock_step(self, frame: SensorFrame):
        """直線往前開出充電座（扶手之間不轉彎、不規畫），開到 `undock_m` 或開滿 `undock_timeout_s` 才進規畫。
        速度：`gait.FWD_CMD` 是雙足時代留下的名字，值是底盤設定檔的前進指令；`stage1_navigator(speed=…)` 會把它改成
        第一階段的慢速（`tapgo` 一律 0.06 m/s），和行駛、進座同一個上限。"""
        xd, yd = self._dock_xy()
        if self._undock_s > self.cfg.undock_timeout_s:
            # 往前開滿時間上限還沒開到：人可能還在扶手之間，不能當成已出座去規畫（會原地轉）。任務失敗、不發 undocked，
            # 呼叫端保留「可能在座上」（2026-12-24 整合線定）。原因不用 dock_failed：Nous 會說成「沒有接上充電座」。
            # 限制：距離是里程推算的，履帶打滑而鏈輪照轉時推算照樣走滿，這裡抓不到（實機前只有鏡頭與人在旁邊兩道）
            self._fail("undock_failed", {"detail": "undock_timeout", "moved_m": round(max(xd - BASE_TO_CONTACT_M, 0.0), 3)})
            return (0.0, 0.0, 0.0), HeadTarget()
        if xd >= BASE_TO_CONTACT_M + self.cfg.undock_m:
            self.on_dock = False
            self._emit("undocked", None, {"place": self.map.dock.place})
            self._set_phase("planning")
            return (0.0, 0.0, 0.0), HeadTarget()
        e = wrap(self.loc.pose.yaw - self.map.dock.pose.yaw)
        w = max(-0.6, min(0.6, self.cfg.dock_k_h * (-self.cfg.dock_k_y * yd * 0.3 - e)))
        return (self.gait.FWD_CMD, 0.0, w), HeadTarget()

    # ---------------------------------------------------------------- 規劃
    def _plan_step(self):
        m = self.mission
        pose = self.loc.pose
        stop = (0.0, 0.0, 0.0)
        if self.t < self._replan_wait_until:
            return stop
        try:
            m.plan = plan_path(self.cm, (pose.x, pose.y), (m.goal.x, m.goal.y), self.closed_doors)
        except PlanError as e:
            if e.reason == "forbidden":
                self._fail("forbidden")
                return stop
            door = self._door_blocked_on_route()
            if e.reason == "door_closed" or door is not None:
                self._door_closed(door or next(iter(sorted(self.closed_doors)), None))
                return stop
            # 柵格上找不到路：可能是暫時的障礙。等一下再試，次數有上限。
            m.strikes += 1
            if m.strikes > self._strike_limit():
                self._fail("blocked", {"replans": m.replans, **self._front_cause()})
                return stop
            self._replan_wait_until = self.t + 2.0
            return stop
        ex, ey = m.plan.points[-1]
        if self._door_check_on() and math.hypot(ex - m.goal.x, ey - m.goal.y) > self.cfg.arrive_tol_m:
            # 只在叫人起床的任務：目的地被看到的東西佔住，規劃器改到最近走得到的格子：照原本的目標走永遠不會「到」，會在原地一直轉
            if m.door_fail is not None:  # 門前的站位：停在走得到的地方就好
                m.goal = Pose2D(ex, ey, m.goal.yaw)
            else:
                m.strikes += 1
                if m.strikes > self._strike_limit():
                    self._fail("blocked", {"replans": m.replans, "detail": "goal_occupied", "cause": "front_obstacle"})
                    return stop
                self._replan_wait_until = self.t + 2.0
                return stop
        m.seg = 0
        if m.total_m <= 0:
            m.total_m = max(m.plan.length_m, 1e-6)
        self._set_phase("navigating")
        return stop

    def _door_closed(self, door_id: str | None) -> None:
        """門關著：走到門前停下再回報（ADR-0002 §5.3）。已經在門前就直接回報。"""
        m = self.mission
        if door_id is None or door_id not in self.map.doors:
            self._fail("blocked", {"replans": m.replans})
            return
        self.closed_doors.add(door_id)
        if m.door_fail is not None:  # 連走到門前都做不到
            self._fail("door_closed", {"door": m.door_fail})
            return
        from .planner import topo_route

        door = self.map.doors[door_id]
        pose = self.loc.pose
        here = self.map.room_at(pose.x, pose.y)
        side = None
        for room in door.between:
            if here is not None and topo_route(self.map, here, room, self.closed_doors) is not None:
                side = room
                break
        if side is None:
            self._fail("door_closed", {"door": door_id})
            return
        rc = self.map.rooms[side].center
        d = self.cfg.door_check_standoff_m if self._door_check_on() else self.cfg.door_standoff_m
        if door.axis == "x":
            sgn = 1.0 if rc[1] > door.center[1] else -1.0
            stand = (door.center[0], door.center[1] + sgn * d)
            yaw = -sgn * math.pi / 2
        else:
            sgn = 1.0 if rc[0] > door.center[0] else -1.0
            stand = (door.center[0] + sgn * d, door.center[1])
            yaw = math.pi if sgn > 0 else 0.0
        m.door_fail = door_id
        near = math.hypot(stand[0] - pose.x, stand[1] - pose.y) < 0.25
        if near and self._door_check_on():
            # 比站位近太多：門板在鏡頭看得到的範圍（約 0.37 m 起）之前，看不完整，先退回站位
            gap = abs(pose.y - door.center[1]) if door.axis == "x" else abs(pose.x - door.center[0])
            near = gap >= d - self.cfg.door_check_close_m
        if near:
            if self._door_check_on():
                m.goal, m.goal_yaw = Pose2D(pose.x, pose.y, yaw), yaw
                self._door_check_start()
            else:
                self._fail("door_closed", {"door": door_id})
            return
        m.goal = Pose2D(stand[0], stand[1], yaw)
        m.goal_yaw = yaw
        m.strikes = 0
        self._set_phase("planning")

    # ---------------------------------------------------------------- 看清楚是不是門（ADR-0035 §6）
    def _door_check_on(self) -> bool:
        return self.cfg.door_check and self.cfg.front_vision

    def _door_check_start(self) -> None:
        """停在門前、不再前進：忘掉路上記的點（可能是走開的人），左右各看一次，最後轉回正面。"""
        cfg, m, pose = self.cfg, self.mission, self.loc.pose
        door = self.map.doors[m.door_fail]
        face = m.goal_yaw
        yaws = []
        for sgn in (-1.0, 1.0):
            h = sgn * door.width_m / 2
            ex, ey = (door.center[0] + h, door.center[1]) if door.axis == "x" else (door.center[0], door.center[1] + h)
            a = wrap(math.atan2(ey - pose.y, ex - pose.x) - face)
            a = math.copysign(max(0.0, abs(a) - cfg.door_check_inset), a)
            yaws.append(max(-cfg.door_check_max_turn, min(cfg.door_check_max_turn, a)))
        self._door_scan = {"yaws": [wrap(face + a) for a in sorted(yaws)] + [face], "i": 0, "t0": self.t, "hold": 0.0}
        self._near.clear()
        self._seen.clear()
        self._set_phase("door_check")

    def _door_check_step(self, frame: SensorFrame):
        cfg, m, d = self.cfg, self.mission, self._door_scan
        stop = (0.0, 0.0, 0.0)
        pose = self.loc.pose
        if d.get("spec") is not None:
            self._door_look_step(frame)
            return stop
        e = wrap(d["yaws"][d["i"]] - pose.yaw)
        if not d.get("there"):
            if abs(e) > 0.09 and self.t - d["t0"] < 15.0:
                return (0.0, 0.0, math.copysign(self.gait.TURN_CMD_FINE, e))
            d.update(there=True, t0=self.t, hold=0.0)
        if abs(self._wz) < 0.03 and frame.front is not None and getattr(frame.front, "valid", False):
            d["hold"] += max(frame.dt, 0.0)
        if d["hold"] < cfg.door_check_hold_s and self.t - d["t0"] < cfg.door_check_wait_s:
            return stop
        d.update(i=d["i"] + 1, t0=self.t, there=False)
        if d["i"] < len(d["yaws"]):
            return stop
        view = door_view(self.map.doors[m.door_fail], (pose.x, pose.y), [(p.x, p.y) for p in self._near.pts.values()],
                         [(x, y) for _, x, y in self._seen.free.values()])
        if cfg.door_look and view["face"] == "flat":
            why = self._door_look_start(frame, view)
            if why is None:
                return stop
            view = {**view, "above": "unknown", "above_why": why}
        self._fail("door_closed", {"door": m.door_fail, "door_view": view})
        return stop

    def _door_look_start(self, frame: SensorFrame, view: dict) -> str | None:
        """開始抬頭看門口上方；不能看時回原因（維持 2D 的判斷）。"""
        door, pose = self.map.doors[self.mission.door_fail], self.loc.pose
        if self.loc.pos_sigma > self.cfg.door_look_max_sigma_m:
            return "position"
        if frame.look_ok is False:
            return "look_limit"
        x, y = to_body(pose, *door.center)
        if not door_ok(x, y, door.width_m):
            return "range"
        yaw = wrap(self.mission.goal_yaw + math.pi - pose.yaw)  # 門面朝鴨子這邊
        self._door_scan.update(spec={"x": round(x, 3), "y": round(y, 3), "yaw": round(yaw, 4), "width_m": round(door.width_m, 3)},
                               view=view, t0=self.t, looks=[], first=None)
        return None

    def _door_look_step(self, frame: SensorFrame) -> None:
        cfg, d = self.cfg, self._door_scan
        d["looks"] += frame.door_looks
        if d["first"] is None and any(o.valid for o in d["looks"]):
            d["first"] = self.t
        if self.t - d["t0"] <= cfg.door_look_timeout_s and (d["first"] is None or self.t - d["first"] < cfg.door_look_hold_s):
            return
        above, why = above_door(d["looks"], cfg.door_look_min_obs, cfg.door_look_open_m)
        view = {**d["view"], "above": above, "above_why": why}
        d["spec"] = None
        self._fail("door_closed", {"door": self.mission.door_fail, "door_view": view})

    def _door_blocked_on_route(self) -> str | None:
        """目前路線（拓撲層）會經過的門裡，有沒有哪一扇的門口整個被擋住、穿不過去。"""
        m = self.mission
        pose = self.loc.pose
        ra, rb = self.map.room_at(pose.x, pose.y), self.map.room_at(m.goal.x, m.goal.y)
        if not ra or not rb:
            return None
        from .planner import topo_route

        route = topo_route(self.map, ra, rb, self.closed_doors) or []
        for d in route:
            if not self.cm.door_passable(d):
                return d.id
        return None

    # ---------------------------------------------------------------- 路徑追蹤
    def _ingest_obstacles(self, frame: SensorFrame) -> tuple[bool, bool]:
        """把障礙點放進動態圖層。回傳（有沒有新的動態障礙, 正前方緊急停止區有沒有東西）。

        緊急停止區直接用機身座標的點判斷，不靠定位。放進地圖的動態圖層則要定位夠準才做：
        位置估錯時，牆會被當成「地圖上沒有的障礙」，進而誤判成門關著或被擋住。
        """
        cfg = self.cfg
        pose = self.loc.pose
        new = False
        in_zone = False
        self.cm.expire(self.t)
        trust = self.loc.confident
        for bx, by in frame.obstacles:
            if cfg.stop_zone_x[0] <= bx <= cfg.stop_zone_x[1] and abs(by) <= cfg.stop_zone_half_w:
                in_zone = True
            if trust:
                x, y = to_map(pose, bx, by)
                if self.cm.add_obstacle(x, y, self.t):
                    new = True
        return new, in_zone

    def _path_blocked(self) -> bool:
        m = self.mission
        pts = m.plan.points
        pose = self.loc.pose
        prev = (pose.x, pose.y)
        for p in pts[m.seg + 1 :] if m.seg + 1 < len(pts) else pts[-1:]:
            # 只看動態障礙：靜態地圖在規劃時已經考慮過。
            n = max(2, int(math.hypot(p[0] - prev[0], p[1] - prev[1]) / 0.03))
            for i in range(n + 1):
                t = i / n
                if self.cm.dynamic_xy(prev[0] + (p[0] - prev[0]) * t, prev[1] + (p[1] - prev[1]) * t):
                    return True
            prev = p
        return False

    def _carrot(self, pose: Pose2D):
        """沿路徑往前的目標點（離鴨子約 lookahead）。同時推進目前所在的線段。回傳（目標點, 到終點的路徑長）。"""
        m = self.mission
        pts = m.plan.points
        L = self.cfg.lookahead_m

        def project(i):
            a, b = pts[i], pts[i + 1]
            ab = (b[0] - a[0], b[1] - a[1])
            l2 = ab[0] ** 2 + ab[1] ** 2
            t = 0.0 if l2 < 1e-12 else max(0.0, min(1.0, ((pose.x - a[0]) * ab[0] + (pose.y - a[1]) * ab[1]) / l2))
            p = (a[0] + ab[0] * t, a[1] + ab[1] * t)
            return p, t, math.hypot(pose.x - p[0], pose.y - p[1])

        if len(pts) < 2:
            return pts[-1], 0.0
        # 推進線段：往前看幾段，取投影最近的那一段（不往回退）。
        best_i, best_d = m.seg, None
        for i in range(m.seg, min(m.seg + 4, len(pts) - 1)):
            _, t, d = project(i)
            if best_d is None or d < best_d - 1e-6:
                best_i, best_d = i, d
        m.seg = min(best_i, len(pts) - 2)
        proj, t, _ = project(m.seg)
        if t >= 1.0 and m.seg < len(pts) - 2:
            m.seg += 1
            proj, t, _ = project(m.seg)
        remaining = math.hypot(pts[m.seg + 1][0] - proj[0], pts[m.seg + 1][1] - proj[1]) + sum(
            math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(pts[m.seg + 1 :], pts[m.seg + 2 :])
        )
        # 從投影點沿路徑往前找第一個離鴨子至少 L 的點。
        cur, i = proj, m.seg + 1
        target = pts[-1]
        while i < len(pts):
            nxt = pts[i]
            if math.hypot(nxt[0] - pose.x, nxt[1] - pose.y) >= L:
                # 在 cur→nxt 上二分找離鴨子剛好 L 的點。
                lo, hi = 0.0, 1.0
                for _ in range(20):
                    mid = (lo + hi) / 2
                    q = (cur[0] + (nxt[0] - cur[0]) * mid, cur[1] + (nxt[1] - cur[1]) * mid)
                    if math.hypot(q[0] - pose.x, q[1] - pose.y) >= L:
                        hi = mid
                    else:
                        lo = mid
                target = (cur[0] + (nxt[0] - cur[0]) * hi, cur[1] + (nxt[1] - cur[1]) * hi)
                break
            cur = nxt
            i += 1
        return target, remaining

    def _steer(self, pose: Pose2D, target, allow_forward: bool = True):
        """朝目標點走：角度差大就原地轉，否則前進並用轉向修正。"""
        cfg, g = self.cfg, self.gait
        e = wrap(math.atan2(target[1] - pose.y, target[0] - pose.x) - pose.yaw)
        if self._turning:
            if abs(e) < cfg.turn_exit:
                self._turning = False
        elif abs(e) > cfg.turn_enter:
            self._turning = True
        if self._turning:
            mag = g.TURN_CMD if abs(e) > 0.6 else g.TURN_CMD_FINE
            return (0.0, 0.0, math.copysign(mag, e))
        if not allow_forward:
            return (0.0, 0.0, 0.0)
        lim = cfg.steer_yaw_max
        return (g.FWD_CMD, 0.0, max(-lim, min(lim, cfg.k_heading * e)))

    def _cruise(self, cmd, remaining: float):
        """往前走的指令換成巡航速度；停車、原地轉不動。快到終點（或離開座前那一點）時回到慢速。"""
        v = self.cfg.cruise_mps
        if v is None or cmd[0] <= 0.0 or remaining <= self.cfg.cruise_slow_m:
            return cmd
        return (v, *cmd[1:])

    def _replan(self, why: str) -> None:
        """路被新看到的障礙擋住：重新規劃。

        規劃得出新路就不算失敗（障礙通常是一點一點被看到的）；真的沒路時由 `_plan_step` 累計次數。
        同一個地方重新規劃太多次（一直繞不過去）也當成被擋住。
        """
        m, cfg = self.mission, self.cfg
        pose = self.loc.pose
        m.replans += 1
        if m.replan_at is not None and math.hypot(pose.x - m.replan_at[0], pose.y - m.replan_at[1]) < 0.4:
            m.replans_here += 1
        else:
            m.replans_here = 1
            m.replan_at = (pose.x, pose.y)
        if why == "stop_zone":
            if cfg.front_vision:
                # 每個障礙分開算：離上次被擋的地方夠遠，就是新的障礙，次數歸零（ADR-0029 §8.7 第 3 點）
                if m.block_at is not None and math.hypot(pose.x - m.block_at[0], pose.y - m.block_at[1]) > cfg.front_strike_reset_m:
                    m.strikes = 0
                m.block_at = (pose.x, pose.y)
                self._near_to_costmap()
            m.strikes += 1
        if m.replans_here > cfg.max_replans_same_spot or m.strikes > self._strike_limit():
            door = self._door_blocked_on_route()
            if door is not None:
                self._door_closed(door)
            else:
                self._fail("blocked", {"replans": m.replans, "detail": why, **self._front_cause()})
            return
        self._replan_wait_until = self.t + 0.6
        self._set_phase("planning")

    def _navigate_step(self, frame: SensorFrame):
        cfg, m = self.cfg, self.mission
        pose = self.loc.pose
        stop = (0.0, 0.0, 0.0)
        if self.loc.reinit_count != self._reinit_seen:
            # 剛重新定位（被搬動過）：之前用錯的位置記下的障礙與關門判斷都不可信。
            self._reinit_seen = self.loc.reinit_count
            self._near.clear()
            self._seen.clear()
            self.cm.dynamic.clear()
            self.cm.unknown.clear()
            self.cm._rebuild()
            self.closed_doors.clear()
            m.strikes, m.replan_at, m.door_fail = 0, None, m.door_fail
            self._set_phase("planning")
            return stop
        front = cfg.front_vision
        if front:
            # 鏡頭模式：點不進動態圖層、不觸發 `_path_blocked` 的立即重新規劃，只在停滿 4 s 後用（整合線定 A）
            can_see, in_zone = self._front_ingest(frame)
        else:
            new_obs, in_zone = self._ingest_obstacles(frame)
            if new_obs:
                self._path_dirty = True
            if self._path_dirty and self.t >= self._replan_wait_until:
                self._path_dirty = False
                if self._path_blocked():
                    self._replan("path_blocked")
                    return stop
        target, remaining = self._carrot(pose)
        total = max(m.total_m, 1e-6)
        frac = 1.0 - remaining / total
        m.progress = max(m.progress, min(0.99, frac)) if m.kind == "go_to" else max(m.progress, min(0.7, 0.7 * frac))
        d_goal = math.hypot(m.goal.x - pose.x, m.goal.y - pose.y)
        if m.seg >= len(m.plan.points) - 2 and d_goal < cfg.arrive_tol_m:
            self._set_phase("final_turn")
            self._final = {"fixes": 0, "sign": 0.0}
            return stop
        if front:
            return self._cruise(self._front_drive(frame, pose, target, can_see, in_zone), remaining)
        cmd = self._cruise(self._steer(pose, target, allow_forward=not in_zone), remaining)
        # 緊急停止區有東西：不前進（可以原地轉）；等太久就重新規劃。
        if in_zone and cmd[0] == 0.0 and cmd[2] == 0.0:
            if self._stopzone_since is None:
                self._stopzone_since = self.t
            elif self.t - self._stopzone_since > cfg.stop_zone_wait_s:
                self._stopzone_since = None
                self._replan("stop_zone")
                return stop
        else:
            self._stopzone_since = None
        return cmd

    # ---------------------------------------------------------------- 前方鏡頭（ADR-0029）
    def _front_reset(self) -> None:
        self._gate_block_s = 0.0
        self._unprotected_noted: set[str] = set()
        self._sz_acc = 0.0
        self._blind_s = 0.0
        self._borrow_s = 0.0

    def _strike_limit(self) -> int:
        m = self.mission
        if self.cfg.front_vision and m is not None and m.block_at is not None:
            return self.cfg.front_max_replans
        return self.cfg.max_replans

    def _front_cause(self) -> dict:
        m = self.mission
        return {"cause": "front_obstacle"} if self.cfg.front_vision and m is not None and m.block_at is not None else {}

    def _front_ingest(self, frame: SensorFrame, ignore_dock: bool = False) -> tuple[bool, bool]:
        """回傳（看得清楚嗎, 停止區有沒有東西）。停止區看當拍的點＋近車圖層（盲區裡的記憶），不靠定位可不可信。
        `ignore_dock`：落在地圖上充電座結構裡的點不算（靠座時）。"""
        cfg, pose, f = self.cfg, self.loc.pose, frame.front
        self._near.prune(self.t, pose)
        self._seen.prune(self.t, pose)
        if f is None or not getattr(f, "valid", False):
            return False, False
        self._blind_s = 0.0
        self._borrow_s = 0.0
        self._near.observe(f, pose, self.t)
        self._seen_given = getattr(f, "seen", None) is not None
        new_free = self._seen.observe(f, pose, self.t, self.cm.grid)
        if new_free and self.cm.unknown:
            self.cm.clear_unknown(new_free)  # 後來看到是地面：不再擋
        x0, x1 = cfg.stop_zone_x
        hw = cfg.front_corridor_half_w
        pts = list(f.points) + self._near.body_points(pose)
        zone = [(bx, by) for bx, by in pts if x0 <= bx <= x1 and abs(by) <= hw]
        if ignore_dock and zone:
            zone = [b for b in zone if not self._on_dock_structure(*to_map(pose, *b))]
        return True, bool(zone)

    def _on_dock_structure(self, x: float, y: float) -> bool:
        g = self.cfg.front_dock_ignore_m
        for st in self.map.structures:
            if st.kind == "dock":
                x0, y0, x1, y1 = st.rect
                if x0 - g <= x <= x1 + g and y0 - g <= y <= y1 + g:
                    return True
        return False

    def _front_gate(self, frame: SensorFrame, cmd):
        """navigating 以外的階段（ADR-0029 §8.6，整合線 2026-12-21）：往前走就要看得清楚、停止區沒東西。
        不繞路：被擋就停著等（階段原本的逾時照舊），連續 `front_phase_block_fail_s` 就失敗。往後退與原地轉不看鏡頭。"""
        cfg, m = self.cfg, self.mission
        stop = (0.0, 0.0, 0.0)
        can_see, in_zone = self._front_ingest(frame, ignore_dock=m.phase == "dock_approach")
        if cmd[0] < 0.0 and m.phase not in self._unprotected_noted:
            # 倒退（倒退進座、退出時背對外面）：鏡頭朝前，看不到後面——照第一階段要有人看著。記一筆讓頁面與紀錄看得到
            self._unprotected_noted.add(m.phase)
            self._emit("mission_progress", None, {"kind": m.kind, "phase": m.phase, "detail": "front_camera_not_covering",
                                                  "progress": round(m.progress, 3)})
        if cmd[0] <= 0.0:
            self._gate_block_s = 0.0
            return cmd
        if not can_see:
            self._front_blind(frame)
            return stop
        if in_zone:
            self._gate_block_s += max(frame.dt, 0.0)
            if self._gate_block_s > cfg.front_phase_block_fail_s:
                self._fail("blocked", {"cause": "front_obstacle", "detail": m.phase, "duration_s": round(self._gate_block_s, 1)})
            return stop
        self._gate_block_s = 0.0
        return cmd

    def _front_drive(self, frame: SensorFrame, pose: Pose2D, target, can_see: bool, in_zone: bool):
        cfg = self.cfg
        stop = (0.0, 0.0, 0.0)
        cmd = self._steer(pose, target, allow_forward=True)
        if cmd[0] <= 0.0:  # 原地轉（看不清楚時也可以，使用者決定）或不動
            self._sz_acc = 0.0
            return cmd
        if not can_see:  # 想前進卻看不清楚：不前進；停止區的 4 s 計時暫停、不繞（整合線定）
            self._front_blind(frame)
            return stop
        if in_zone:
            self._sz_acc += max(frame.dt, 0.0)
            if self._sz_acc > cfg.stop_zone_wait_s:
                self._sz_acc = 0.0
                self._replan("stop_zone")
            return stop
        self._sz_acc = 0.0
        return cmd

    def _front_blind(self, frame: SensorFrame) -> None:
        """想前進卻看不清楚：連續計時（收到一包看得清楚的就歸零），到了就任務失敗（`lost`＋`vision_unavailable`，不升 schema，整合線定 F）。"""
        cfg, f = self.cfg, frame.front
        reason = STALE if f is None else getattr(f, "reason", STALE)
        head = None if f is None else getattr(f, "head", None)
        blocked = head.get("blocked") if isinstance(head, dict) else None
        detail = {"cause": "vision_unavailable", "sensor_reason": reason}
        if blocked and blocked not in HEAD_BORROWED:  # 頭停放、放鬆、休息：等不到，直接失敗（導航不叫醒頭的舵機，整合線定）
            self._fail("lost", {**detail, "blocked": blocked, "duration_s": 0.0})
            return
        dt = max(frame.dt, 0.0)
        owner = head.get("owner") if isinstance(head, dict) else None
        if blocked or (reason == "head_pose" and owner not in (None, "nav_look")):
            # 頭被更高優先序的來源借走（手勢、追蹤、本機操控）：不算進 10 s，另計上限。對話在 `_talk_step` 就停著等了，不會走到這裡
            self._borrow_s += dt
            if self._borrow_s > cfg.front_borrowed_fail_s:
                self._fail("lost", {**detail, "head_owner": owner, "duration_s": round(self._borrow_s, 1)})
            return
        self._blind_s += dt
        if self._blind_s > cfg.front_blind_fail_s:
            self._fail("lost", {**detail, "duration_s": round(self._blind_s, 1)})

    def _near_to_costmap(self) -> None:
        """停滿 4 s 要重新規劃：近車圖層併進規劃柵格（照樣膨脹），地圖的牆與禁區照舊是硬限制（§8.7 第 2 點 4）。"""
        cm, g = self.cm, self.cm.grid
        cm.dynamic.clear()
        cm.unknown.clear()
        until = self.t + self._near.ttl_s
        for p in self._near.pts.values():
            r, c = g.cell(p.x, p.y)
            if g.inside(r, c) and not g.occ[r, c] and not cm.near_static[r, c]:
                cm.dynamic[(r, c)] = until
        if self.cfg.front_shadow_replan and self._seen_given:
            for k in self._hidden_behind():
                cm.unknown[k] = self.t + self.cfg.front_shadow_ttl_s
        cm._rebuild()

    def _hidden_behind(self) -> set[tuple[int, int]]:
        """近車圖層每個點，從鏡頭（機身原點，現在的位姿）看過去後方 `front_shadow_depth_m` 內、沒記到是地面的格子。

        只用在鏡頭模式停滿 4 s 後的重新規劃。用 `seen` 判斷「看過是地面」：從別的角度看過、確定是地面的格子不標。
        不把整個視野裡沒看過的地方都擋掉：`seen` 的格式是「從中線往兩側連續」，中線被擋住的那一列整列不給，
        照那樣擋的話，門前放一個箱子就整個門口都過不去（合成地圖模擬，2026-12-21）。"""
        cfg, pose, g = self.cfg, self.loc.pose, self.cm.grid
        out: set[tuple[int, int]] = set()
        step = g.resolution / 2
        n = max(1, int(math.ceil(cfg.front_shadow_depth_m / step)))
        for p in self._near.pts.values():
            dx, dy = p.x - pose.x, p.y - pose.y
            d = math.hypot(dx, dy)
            if d < 1e-6:
                continue
            ux, uy = dx / d, dy / d
            for i in range(1, n + 1):
                for w in (-step / 2, 0.0, step / 2):  # 旁邊各補半格，斜線上不留縫
                    qx, qy = p.x + ux * step * i - uy * w, p.y + uy * step * i + ux * w
                    rc = g.cell(qx, qy)
                    if (not g.inside(*rc) or g.occ[rc] or self.cm.static[rc] or rc in self._seen
                            or math.hypot(qx - pose.x, qy - pose.y) < cfg.front_shadow_keep_clear_m):
                        continue
                    out.add(rc)
        return out

    def _final_turn_step(self):
        m = self.mission
        pose = self.loc.pose
        stop = (0.0, 0.0, 0.0)
        if m.goal_yaw is None:
            self._arrived()
            return stop
        e = wrap(m.goal_yaw - pose.yaw)
        cfg = self.cfg
        # 停下再檢查只用在 go_to 的終點（ADR-0028 §2.10）；回充（到充電座前那一點）與等門的站位照舊行為
        if cfg.final_yaw_fixes <= 0 or m.kind != "go_to" or m.door_fail is not None:  # 舊行為（雙足、回充、等門）
            if abs(e) < cfg.final_yaw_tol or self.t - self._phase_t0 > 25.0:
                self._arrived()
                return stop
            mag = self.gait.TURN_CMD if abs(e) > 0.6 else self.gait.TURN_CMD_FINE
            return (0.0, 0.0, math.copysign(mag, e))
        f = self._final
        if f["sign"] == 0.0:  # 這一次轉向開始：記方向（轉過頭＝誤差變號，立刻放掉）
            f["sign"] = math.copysign(1.0, e) if abs(e) > 1e-9 else 1.0
        coast = abs(self._wz) * f.get("coast_s", cfg.final_yaw_coast_s)
        limit = 25.0 if f["fixes"] == 0 else cfg.final_yaw_fix_timeout_s
        if abs(e) <= coast + 0.25 * cfg.final_yaw_fix_tol or e * f["sign"] < 0 or self.t - self._phase_t0 > limit:
            f["rel"] = (e, abs(self._wz))  # 放掉時的誤差與角速度：停下後量實際滑了多少，學下一次的滑轉時間
            self._set_phase("final_settle")
            return stop
        if f["fixes"] > 0:  # 補轉：誤差小就轉慢，滑轉跟著變小（滑轉 ≈ 轉速 × 滑轉時間）
            cs = max(f.get("coast_s", cfg.final_yaw_coast_s), 1e-3)
            mag = min(self.gait.TURN_CMD_FINE, max(cfg.final_yaw_min_rate, abs(e) / (2.0 * cs)))
        else:
            mag = self.gait.TURN_CMD_FINE if abs(e) <= 0.6 else self.gait.TURN_CMD
        return (0.0, 0.0, math.copysign(mag, e))

    def _final_settle_step(self):
        """終點轉向後停下、等滑轉結束，再用陀螺儀的偏航量一次：夠準就到，不夠就細轉補（有次數上限）。"""
        cfg, m, f = self.cfg, self.mission, self._final
        if self.t - self._phase_t0 < cfg.final_yaw_settle_s:
            return (0.0, 0.0, 0.0)
        e = wrap(m.goal_yaw - self.loc.pose.yaw)
        rel = f.pop("rel", None)
        if rel is not None and rel[1] > 0.02:  # 這次實際滑了多少（往原方向為正）→ 下一次提早放掉
            f["coast_s"] = min(3.0, max(0.0, (rel[0] - e) * f["sign"] / rel[1]))
        # 最小可轉角：用最低補轉速轉一次，至少會多滑 coast_s × final_yaw_min_rate。比「誤差＋容差」還大，補了只會轉過頭來回擺，不補。
        min_turn = f.get("coast_s", cfg.final_yaw_coast_s) * min(cfg.final_yaw_min_rate, self.gait.TURN_CMD_FINE)
        stop_why = None
        if abs(e) < cfg.final_yaw_fix_tol:
            stop_why = "within_tol"
        elif f["fixes"] >= cfg.final_yaw_fixes:
            stop_why = "max_fixes"
        elif min_turn > abs(e) + cfg.final_yaw_fix_tol:
            stop_why = "min_turn"
        if stop_why is not None:
            self._final_yaw = {"ok": stop_why == "within_tol", "err_deg": round(math.degrees(e), 1),
                               "tol_deg": round(math.degrees(cfg.final_yaw_fix_tol), 1), "fixes": f["fixes"], "stop": stop_why}
            self._arrived()
            return (0.0, 0.0, 0.0)
        f["fixes"] += 1
        f["sign"] = 0.0
        self._set_phase("final_turn")
        return (0.0, 0.0, 0.0)

    def _arrived(self) -> None:
        m = self.mission
        if m.door_fail is not None:
            if self._door_check_on():
                self._door_check_start()
            else:
                self._fail("door_closed", {"door": m.door_fail})
        elif m.kind == "go_to":
            extra = {"final_yaw": self._final_yaw} if self._final_yaw is not None else {}
            self._done({"uncertainty_m": round(self.loc.pos_sigma, 3), **self._travel(), **extra})
        elif self.cfg.dock_align and self.cfg.dead_reckoning:
            self._dock_look_start("dock_look_far")
        else:
            self._set_phase("dock_approach")

    # ---------------------------------------------------------------- 回充
    def _dock_xy(self) -> tuple[float, float]:
        """機身原點在充電座座標的位置（x：離觸點平面的距離，往房間為正；y：往充電座的左邊為正）。"""
        return to_body(self.map.dock.pose, self.loc.pose.x, self.loc.pose.y)

    def _turn_shift(self) -> tuple[float, float]:
        """原地轉 180°（順時針、TURN_CMD）時機身原點的位移，以轉身前的機身座標表示（前, 左）。

        由步態反應表推算：原地轉其實是繞著機身原點以外的一點在轉。回充時把這段位移預先補掉。
        """
        vx, vy, w = self.gait.response(0.0, -self.gait.TURN_CMD)
        if abs(w) < 1e-6:
            return (0.0, 0.0)
        cx, cy = -vy / w, vx / w  # 轉動中心（機身座標）
        return (2 * cx, 2 * cy)

    def _back_drift_ratio(self) -> float:
        """倒退時每退 1 m 往機身左邊滑多少 m（步態反應表；負值是往右）。"""
        vx, vy, _ = self.gait.response(self.gait.BACK_CMD, self._back_trim_w())
        return vy / abs(vx) if abs(vx) > 1e-6 else 0.0

    def _back_trim_w(self) -> float:
        """倒退時讓實際偏航角速度為 0 的轉向指令（步態反應表在轉向指令 0 時不一定走直線）。"""
        if getattr(self, "_trim_w", None) is None:
            lo, hi = -0.3, 0.3
            f = lambda w: self.gait.response(self.gait.BACK_CMD, w)[2]  # noqa: E731
            if f(lo) * f(hi) > 0:
                self._trim_w = 0.0
            else:
                for _ in range(30):
                    mid = (lo + hi) / 2
                    if f(lo) * f(mid) <= 0:
                        hi = mid
                    else:
                        lo = mid
                self._trim_w = (lo + hi) / 2
        return self._trim_w

    def _dock_pre_turn_offset(self) -> float:
        """轉身前要站在充電座中線的哪一側（充電座座標的 y，m）。

        面向充電座時自己的左邊是 −Y_dock：轉身會往左移 `shift_left`；轉身後面朝外，左邊是 +Y_dock，
        倒退 `staging_distance_m` 會再滑 `drift_ratio × 距離`。兩段都預先補掉，倒退到底時剛好在中線。
        """
        _, shift_left = self._turn_shift()
        return shift_left - self._back_drift_ratio() * self.map.dock.staging_distance_m + self.cfg.dock_lateral_trim_m

    def _dock_approach_step(self, frame: SensorFrame):
        """面向充電座、看著標籤，沿充電座中線往前走到預備點，把左右誤差收斂掉。

        追的線不是正中線，而是預先偏掉「轉身 180° 會造成的橫向位移」，轉完剛好落在中線上。
        """
        cfg, dock = self.cfg, self.map.dock
        xd, yd = self._dock_xy()
        e = wrap(self.loc.pose.yaw - wrap(dock.pose.yaw + math.pi))
        self.mission.progress = max(self.mission.progress, 0.75)
        shift_fwd, _ = self._turn_shift()
        y_ref = self._dock_pre_turn_offset()
        err = yd - y_ref
        # 前進時步態也有固定的側滑：用「蟹行角」前饋抵銷，否則橫向誤差收不到 0。
        vx_f, vy_f, _ = self.gait.response(self.gait.FWD_CMD, 0.0)
        crab = -math.atan2(vy_f, vx_f) if abs(vx_f) > 1e-6 else 0.0
        near = cfg.align.near_m if cfg.dock_align and cfg.dead_reckoning else BASE_TO_CONTACT_M + dock.staging_distance_m + shift_fwd
        if xd <= near:
            self._set_phase("dock_settle")  # 先停下站穩，讓標籤觀測把位置收斂，再檢查對位
            return (0.0, 0.0, 0.0)
        des = crab + max(-cfg.dock_max_heading, min(cfg.dock_max_heading, cfg.dock_k_y * err))
        w = max(-1.0, min(1.0, cfg.dock_k_h * (des - e)))
        return (self.gait.FWD_CMD, 0.0, w)

    # ---- 倒退前的精準對位（`dockalign`，預設關）
    def _dock_look_start(self, phase: str) -> None:
        ids = dock_tags(self.map, self.cfg.align)
        if not ids:  # 充電座上沒有標籤：不退回只靠里程倒退
            self._align_fail("no_dock_tag")
        elif self._look_s + self.cfg.tag_look_timeout_s > self.cfg.align.look_budget_s:
            self._align_fail("look_budget")
        else:
            self._set_phase(phase)
            self._dock_look = DockLook(set(ids), self.t)

    def _align_fail(self, why: str, data: dict | None = None) -> None:
        self._fail("dock_failed", {"cause": "dock_align", "detail": why, "attempts": self.mission.dock_attempts,
                                   "realigns": self.mission.align_retries, "look_s": round(self._look_s, 1), **(data or {})})

    def _dock_rel(self) -> Pose2D:
        """里程估計的位姿，充電座座標。"""
        xd, yd = self._dock_xy()
        return Pose2D(xd, yd, wrap(self.loc.pose.yaw - self.map.dock.pose.yaw))

    def _dock_look_step(self, frame: SensorFrame) -> None:
        look, cfg, m = self._dock_look, self.cfg, self.mission
        if not look.step(self, frame):
            return
        self._dock_look = None
        far = m.phase == "dock_look_far"
        here = self._dock_rel()
        if far:
            self._looks, self._look_prior = [], (here, (self.loc.pos_sigma, self.loc.yaw_sigma))
        self._looks.append(Look(here, look.tags))
        fix = solve(self._looks, dock_tags(self.map, cfg.align), *self._look_prior, HeadCam().x_m, cfg.align,
                    {t.id: t.size_m for t in self.map.tags.values()}) if look.tags else None
        data: dict = {"at": "far" if far else "near", "tags": sorted(look.tags)}
        why = "not_seen" if fix is None else None
        if fix is not None:
            back = fix.pose.x - self._turn_shift()[0] - BASE_TO_CONTACT_M  # 轉身之後要倒多遠
            lateral, e95 = fix.pose.y - self._dock_pre_turn_offset(), fix.end_95_m(back, cfg.align.turn_sigma)
            data.update(lateral_mm=round(1000 * lateral), end_95_mm=round(1000 * e95), resid=round(fix.resid, 1))
            if fix.resid > cfg.align.max_resid:
                why = "inconsistent"  # 標籤貼錯、認錯，或里程差太多：不採用
            else:
                self._use_fix(fix)
                if not far and e95 > cfg.align.max_end_95_m:
                    why = "uncertain"
                elif not far and abs(lateral) > cfg.align.max_lateral_m:
                    why = "lateral"
        self.note("dock_align", {**data, "result": why or "ok"})
        if why is None:
            self._set_phase("dock_approach" if far else "dock_turn")
            return
        m.align_retries += 1
        if m.align_retries > cfg.align.max_realigns:
            self._align_fail(why, data)
        elif far:
            self._dock_look_start("dock_look_far")
        else:
            self._set_phase("dock_turn_out")

    def _use_fix(self, fix) -> None:
        """照對位結果改估計的位置。之後的里程從這裡接續，已經記下的那幾次也搬到同一個里程座標。"""
        d = self.map.dock.pose
        shift = compose(fix.pose, inverse(self._looks[-1].odom))
        self._looks = [Look(compose(shift, lk.odom), lk.tags) for lk in self._looks]
        self.loc.set_pose(compose(d, fix.pose), math.sqrt(max(fix.cov[0, 0], fix.cov[1, 1])), math.sqrt(fix.cov[2, 2]))
        self.loc.since_tag_s = 0.0

    def _dock_turn_out_step(self):
        """沒對準：轉成背對充電座再往前開回遠點。不倒車退出去，後面看不到；轉不過去就停在原地回報失敗。"""
        e = wrap(self.map.dock.pose.yaw - self.loc.pose.yaw)
        if self.t - self._phase_t0 > 30.0:  # 還朝著充電座就換階段，`_dock_retreat_step` 會倒車
            self._align_fail("turn_out_timeout")
            return (0.0, 0.0, 0.0)
        if abs(e) <= self.cfg.tag_turn_tol:
            self._set_phase("dock_retreat")
            return (0.0, 0.0, 0.0)
        return (0.0, 0.0, math.copysign(self.gait.TURN_CMD if abs(e) > 0.6 else self.gait.TURN_CMD_FINE, e))

    def _dock_turn_step(self):
        """原地轉 180°，背對充電座。角度靠陀螺儀（定位的偏航）；快到時提早放掉指令，讓它自己滑到位。"""
        cfg = self.cfg
        e = wrap(self.map.dock.pose.yaw - self.loc.pose.yaw)
        self.mission.progress = max(self.mission.progress, 0.85)
        coast = abs(self._v_est[2]) * cfg.dock_turn_coast_s + 0.03
        if abs(e) <= coast or self.t - self._phase_t0 > 30.0:
            self._set_phase("dock_settle2")
            return (0.0, 0.0, 0.0)
        mag = self.gait.TURN_CMD if abs(e) > 0.9 else self.gait.TURN_CMD_FINE
        # 一開始固定往順時針轉（位移用步態反應表預先補過），接近目標後依誤差方向修正。
        sign = -1.0 if abs(e) > 2.0 else math.copysign(1.0, e)
        return (0.0, 0.0, sign * mag)

    def _dock_back_step(self, frame: SensorFrame):
        """倒退進座。鏡頭看不到充電座，位置靠陀螺儀航向＋步態反應表推算（ADR-0004 §2.2）。

        倒退時的轉向很弱，而且一轉向機身會先往同一側滑（模擬量測），所以只做小幅修正：
        航向目標限制在 ±dock_back_heading 內，靠近導引座開口就只維持航向。
        """
        cfg = self.cfg
        xd, yd = self._dock_xy()
        e = wrap(self.loc.pose.yaw - self.map.dock.pose.yaw)
        self.mission.progress = max(self.mission.progress, 0.9)
        if frame.charging is True:
            self._docked("mock" if frame.charging_mock else "electrical",
                         {"charging": True, "charging_signal_mock": bool(frame.charging_mock)})
            return (0.0, 0.0, 0.0)
        if xd < BASE_TO_CONTACT_M - cfg.dock_overrun_m or self.t - self._phase_t0 > 40.0:
            # 推算的位置已經超過觸點平面，卻沒有充電訊號：沒對準，或訊號沒來。
            # `reached_contact`：倒退段走完（推算到了觸點）才是真，逾時是假。最後一次失敗不退出來，人可能就在座裡
            #（呼叫端據此記「可能在座上」，下一趟先直線出座；ADR-0032 §2.4.1）。
            if xd < BASE_TO_CONTACT_M - cfg.dock_overrun_m:
                self.maybe_on_dock = True
                why = self.confirm.skip_reason(frame.dock_power)
                if why is None:  # 先停車，停下後開確認窗（ADR-0033 §6.2）
                    self.confirm.begin(self.t + self.talk_s, self.mission.dock_attempts)
                    self._set_phase("dock_confirm")
                else:
                    self.confirm.skip(self.mission.dock_attempts, why)
                    self._retreat_or_fail("no_charging_signal", reached_contact=True)
            else:
                self._retreat_or_fail("no_charging_signal", reached_contact=False)
            return (0.0, 0.0, 0.0)
        gap = xd - BASE_TO_CONTACT_M
        # 倒退時，車頭往左偏（e > 0）會讓機身往 −Y 走；yd > 0 時要 e > 0。
        aligned = cfg.dock_align and cfg.dead_reckoning
        k_y, heading = (cfg.align.back_k_y, cfg.align.back_heading) if aligned else (cfg.dock_back_k_y, cfg.dock_back_heading)
        lim = heading if gap > cfg.dock_back_hold_m else 0.0
        # 控制的是「照目前的側滑退到底時會停在哪裡」，不是現在的橫向位置。
        y_final = yd + self._back_drift_ratio() * max(gap, 0.0)
        des = max(-lim, min(lim, k_y * y_final))
        w = max(-0.3, min(0.3, self._back_trim_w() + cfg.dock_back_k_h * (des - e)))
        return (self.gait.BACK_CMD, 0.0, w)

    def _docked(self, signal: str, data: dict) -> None:
        """接上了、任務完成。只送 `docked`：`charging_started` 由 duckd 在任務結束後送（ADR-0033 §6.2 第 2 點）。"""
        self.maybe_on_dock = True
        self._emit("docked", None, {"place": self.map.dock.place, "signal": signal})
        self._done({"docked": True, "charging_signal": signal, "attempts": self.mission.dock_attempts, **data,
                    **self._confirm_data()})

    def _confirm_data(self) -> dict:
        return {"dock_confirm": [dict(r) for r in self.confirm.log]} if self.confirm.log else {}

    def _dock_confirm_step(self, frame: SensorFrame):
        """停在觸點前等插座的讀值（ADR-0033 §6）。整段送 0 速度：扭力與開車權不斷，duckd 才知道任務還在；
        停止句、跌倒、陀螺儀等安全規則照常。"""
        stop, m = (0.0, 0.0, 0.0), self.mission
        if frame.charging is True:  # 日後有鴨子側的量測時，它比插座快也比較直接
            self._docked("mock" if frame.charging_mock else "electrical",
                         {"charging": True, "charging_signal_mock": bool(frame.charging_mock)})
            return stop
        state, window = self.confirm.step(self.t + self.talk_s, frame.moving, frame.dock_power)
        if state == "opened":
            self._emit("mission_progress", None, {"kind": m.kind, "phase": "dock_confirm", "attempt": m.dock_attempts,
                                                  "window_s": window, "progress": round(m.progress, 3)})
        elif state == "confirmed":
            retry = m.dock_attempts > 1
            self._docked("dock_plug", {})
            # 重試時可能把上一次的瓦數當成這一次（ADR-0033 §6.3）：位置照樣用充電座的，但不說得那麼準
            self.set_docked(*(PLUG_RETRY_SIGMA if retry else ()))
        elif state == "ended":
            self._retreat_or_fail("no_charging_signal", reached_contact=True)
        return stop

    def _retreat_or_fail(self, why: str, reached_contact: bool = False) -> None:
        m = self.mission
        if m.dock_attempts >= self.cfg.dock_max_attempts:
            self._fail("dock_failed", {"detail": why, "attempts": m.dock_attempts,
                                       "reached_contact": bool(reached_contact), **self._confirm_data()})
            return
        self._emit("mission_progress", None, {"kind": m.kind, "phase": "dock_retry", "detail": why, "attempt": m.dock_attempts, "progress": round(m.progress, 3)})
        self._set_phase("dock_retreat")
        self.confirm.left_dock(self.t + self.talk_s)

    def _dock_retreat_step(self):
        """往前走出充電座、回到對位起點重來。"""
        xd, yd = self._dock_xy()
        facing_out = abs(wrap(self.loc.pose.yaw - self.map.dock.pose.yaw)) < math.pi / 2
        if xd >= BASE_TO_CONTACT_M + self.cfg.undock_m:
            self.maybe_on_dock = False  # 開出來了（和出座同一個距離）；退出逾時不算
        if xd >= self.cfg.dock_far_m - 0.1 or self.t - self._phase_t0 > 30.0:
            self._set_phase("planning")
            return (0.0, 0.0, 0.0)
        if facing_out:
            e = wrap(self.loc.pose.yaw - self.map.dock.pose.yaw)
            return (self.gait.FWD_CMD, 0.0, max(-0.6, min(0.6, -self.cfg.dock_k_h * e)))
        e = wrap(self.loc.pose.yaw - wrap(self.map.dock.pose.yaw + math.pi))
        return (self.gait.BACK_CMD, 0.0, max(-0.6, min(0.6, -self.cfg.dock_k_h * e)))
