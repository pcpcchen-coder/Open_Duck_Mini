# 導航（robot/navigation）

狀態：**導航核心可用，驗證層級只有單元測試與模擬（2026-11-25～26）**。沒有實機驗證：鏡頭、足底開關、充電座都還沒裝，實機也還不能走。
設計背景：[ADR-0002](../../docs/adr/ADR-0002-indoor-localization-and-navigation.md)（定位與導航）、[ADR-0004](../../docs/adr/ADR-0004-docking-and-charging.md)（回充）、[ADR-0016](../../docs/adr/ADR-0016-navigation-core-and-sim-findings.md)（這次的作法與模擬發現）。
驗證紀錄：[`docs/validation/sim-nav-2026-11-25.md`](../../docs/validation/sim-nav-2026-11-25.md)。

## 職責

在鴨子本機完成：定位（AprilTag＋短程里程，**不用步數**）、房間到房間的路徑規劃、路徑追蹤、`go_to`／`return_home` 任務、回充對位，以及導航相關的安全規則。Nous 只下「去哪裡」，不串流速度。

## 對外介面

導航核心 `duck_nav` 只依賴 numpy 與標準函式庫，**不依賴 MuJoCo、鏡頭驅動或舵機**。對外只有兩個資料型別（[`duck_nav/types.py`](duck_nav/types.py)）：

```python
from duck_nav.mapfile import load_map
from duck_nav.navigator import Navigator

nav = Navigator(load_map(path))          # 模擬或 mock 時加 mock=True，事件會帶 mock: true
nav.set_docked()                         # 選用：確定停在充電座上（電氣訊號或人工確認）
ack = nav.go_to("brother_room")          # 或 nav.return_home()、nav.cancel()
out = nav.step(frame)                    # 每個控制週期（20 ms）呼叫一次
```

### 進：`SensorFrame`

| 欄位 | 內容 | 實機上由誰提供 |
|---|---|---|
| `t`、`dt` | 單調時間與週期（s） | 呼叫端 |
| `tags` | `TagObservation` 清單：標籤 ID、在**機身座標**的位置與朝向、誤差估計 | perception（AprilTag 偵測，再用頭頸關節角換到機身座標） |
| `gyro_z` | 偏航角速度（rad/s）；沒有就 `None` | duckd（IMU） |
| `applied_cmd` | 上一個週期**實際送給步態**的 (vx, vy, yaw_rate)，也就是 safety 夾限與加速度限制之後的值 | duckd（仲裁器） |
| `obstacles`、`obstacles_valid` | 前方障礙點（機身座標，m） | perception（雙目深度）；模擬的 mock 深度 |
| `front` | 前方鏡頭的最新一包（`duck_nav.front.FrontObs`；過期或沒收到是 None）。只有 `NavConfig.front_vision` 打開時才看（ADR-0029） | 執行器收 UDP `127.0.0.1:8796` |
| `fallen` | safety 判定跌倒 | duckd |
| `lifted` | 被抱起來（對應 duck-link 的 `picked_up`）；收到就丟掉目前的定位 | duckd（足底開關＋IMU） |
| `stepping` | 有沒有在踏步；`None` 表示不知道 | duckd（足底開關） |
| `track_speed` | 鏈輪量到的車身中心速率（m/s）；`None` 表示沒有或太舊。履帶（`odom_source`）：前進速度用它 × k（`--odom-cal` 本機校正檔，沒給＝1.0 未校正；ADR-0028 §2.9）；也和指令交叉檢查：直行中卡住或沒出力就停車（`blocked`／`drive_mismatch`，§2.8） | duckd（履帶 `odometry` 增量，讀值時間 `odometry.t`） |
| `charging`、`charging_mock` | 電氣上的充電訊號；`None` 表示沒有這個感測器 | duckd（充電板或電流感測） |
| `head_yaw` | 頭部偏航回讀 | duckd |

### 出：`NavOutput`

| 欄位 | 內容 |
|---|---|
| `vx`、`vy`、`yaw_rate` | 速度指令目標（m/s、rad/s）。**沒有做加速度限制**，那是身體端 safety 的事 |
| `head` | 頭部目標（rad）。走路時一律回正，停下找標籤時才轉 ±0.3 rad（2026-12-04 從 ±0.5 縮小） |
| `events` | duck-link v0 `event` 訊息形狀的清單：`mission_progress`、`mission_done`、`mission_failed`、`undocked`、`docked`（`charging_started` 只由 duckd 送，ADR-0033 §6.2）。`go_to` 的 `mission_done` 與所有 `mission_failed` 另帶 `travel`：以任務開始時的估計姿態為原點的 `forward_m`（前）、`left_m`（左）、`turn_deg`，和估計路徑長 `path_m`，給實機量誤差時直接和捲尺比；只有相對量，不帶地圖座標。履帶的 `go_to` 目的地有 yaw 時，`mission_done` 另帶 `final_yaw`：`{ok, err_deg, tol_deg, fixes, stop}`，終點轉向停下再量的真實結果（`stop`：`within_tol`／`max_fixes`／`min_turn`；容差 `final_yaw_fix_tol` 0.5°、最多補 3 次；回充與等門站位照舊用 `final_yaw_tol`；補不到也照實回報 `ok: false`，ADR-0028 §2.10） |
| `yaw_check` | 診斷用：第一個有航向的 frame（`start`）和任務結束那一拍（`end`，完成、失敗、取消都記）的 duckd `heading.yaw_deg`／`heading.t`、執行器時間 `runner_t`、導航自己的偏航 `nav_yaw_deg`。命令列結束時印一行 `{"diag": "yaw_check", …}` 到 stdout，含 `duckd_turn_deg`、`nav_turn_deg`、`diff_deg`。起因：2026-12-20 L 形實機，導航 turn_deg 和任務後 duckd yaw 差約 0.9°，原因未知。不進事件、不改 schema |
| `active` | `False` 表示導航不要求控制權（速度一定是 0）。`True` 時 duckd 的 `control_source` 是 `mission` |

給 duckd（A 線）的接法：把導航當成仲裁器的一個指令來源。每圈組一個 `SensorFrame` → `step()` → 把 `NavOutput` 的速度與頭部目標交給仲裁器夾限 → 把事件送上 duck-link。手把接管、緊急停止、租約失效時，仲裁器不採用導航的輸出即可；導航會從 `applied_cmd` 知道指令沒有被執行。

### 底盤設定檔（2026-12-12）

同一套導航可以接雙足或履帶，差在「指令 → 機身速度」表、指令常數與幾個設定值，寫在 `duck_nav/data/chassis/<name>.json`（[`duck_nav/chassis.py`](duck_nav/chassis.py)）：

```python
from duck_nav.chassis import load_chassis, make_navigator

nav = make_navigator(load_map(path), "tracks_legless", mock=True)
# 等於 Navigator(map, config=prof.nav_config(), gait=prof.gait(), mock=True)，prof = load_chassis("tracks_legless")
```

| 設定檔 | 內容 | 狀態 |
|---|---|---|
| `biped` | 雙足。**和不給設定檔完全一樣**（`NavConfig()`＋`gait_response.sim.json`），測試會檢查 | 雙足線暫停（2026-12-11），數值不動 |
| `tracks_legless` | 拆腿版履帶（ADR-0026）：前進 0.100、後退 −0.06、原地轉 0.572／0.286 rad/s（2026-12-19 起以 0.11 m/s 為頂，見 ADR-0027 §2.4）；`require_gyro`；規劃半徑 0.23 m、停止區半寬 0.18 m；回充校正量 0、對位容許量 6 mm、倒退時 0.25 m 內只維持航向。由 `sim/tracks_sim/profile.py` 從 parts.json 與 `duck_tracks` **產生**，不要手改 | **模擬值**；有效比例 0.61 是實機 2026-12-19 量的（木地板、0.5 rad/s、三次），只用來算上限與讓路；duckd 給導航的 gyro_z 還沒進 duck-link（寫在檔案的 `assumptions`） |

不給設定檔時行為和以前一樣（雙足）。之後由 duckd 回報的機體類型選設定檔；duck-link 現在沒有這個欄位，現在由呼叫端指定。
模擬結果：[`docs/validation/tracks-chassis-profile-sim-2026-12-12.md`](../../docs/validation/tracks-chassis-profile-sim-2026-12-12.md)（車寬 309.4 mm）；縮窄到 269.4 mm 後重跑：[`tracks-narrow-dock-sim-2026-12-13.md`](../../docs/validation/tracks-narrow-dock-sim-2026-12-13.md)。

### 給走路指令來源的介面（2026-12-04 整理給 A 線）

以下是**雙足**設定檔的數字；履帶的指令值看上面的設定檔。

A 線要把走路指令來源做成可換的（操作頁「按住才走」、duck-link `walk`、導航），全部經過同一個安全仲裁器。導航這個來源的輸出規格：

| 項目 | 內容 |
|---|---|
| 頻率 | 每個控制週期一次，**50 Hz（20 ms）**，跟上游步態主迴圈同步；`SensorFrame.dt` 用實際間隔 |
| 格式 | `NavOutput.vx`（m/s，前正）、`vy`（m/s，左正）、`yaw_rate`（rad/s，逆時針正）、`head`（4 個頭頸目標，rad，上游 runtime 慣例）、`active`、`events` |
| 實際送出的值 | `vx ∈ {0, +0.15, −0.15}`、**`vy` 恆為 0**、`yaw_rate ∈ [−1.0, +1.0]`。原地轉用 ±1.0 或 ±0.6；前進或後退時轉向連續可調 |
| 不做的事 | **不做加速度限制、不夾限**：那是仲裁器的事（ADR-0009 §2.5）。導航只送「目標」 |
| 回饋 | 仲裁器實際送給步態的值要放回下一個 `SensorFrame.applied_cmd`（定位的短程里程用它）；被手把或緊急停止接管時，`applied_cmd` 就是接管後的值 |
| 讓出控制權 | `active=False` 時速度一定是 0，仲裁器不用採用；任務結束、失敗、取消的那一個週期就會變成 `False` |
| 頭 | 走路時頭目標一律 0；停下找標籤時才轉 head_yaw ±0.3（只在速度為 0 時；2026-12-04 從 ±0.5 縮小） |

最小速度門檻（模擬，[週末預演 §4.1](../../docs/validation/walk-weekend-sim-2026-12-04.md)、[sim-nav §4.1](../../docs/validation/sim-nav-2026-11-25.md)）：

| 指令 | 從站立起步需要 | 說明 |
|---|---|---|
| 前進 | **≥ 0.10 m/s；現在的頭（2026-12-04 的估計質量）要 ≥ 0.12** | 導航固定用 0.15，兩種頭都穩 |
| 後退 | ≤ −0.12 m/s（舵機弱時 −0.15 也不一定起步） | 導航只在回充倒退時用 −0.15 |
| 原地轉 | \|yaw\| ≥ 0.6 rad/s；+0.3 會起步、−0.3 不會 | 導航用 ±1.0／±0.6 |
| 側移 | 只有 +0.2 會起步 | 導航不用 |
| 前後＋轉向 | 前後速度到門檻時，加任何轉向都會起步 | — |

低於門檻的指令，鴨子會留在原地、兩腳著地（不是故障）。仲裁器如果把導航的 0.15 夾到更小，鴨子可能不走，導航會在 3 秒後判定「沒起步」，3 次後回報 `blocked`。

**速度上限已定（使用者 2026-12-04 同意）**：前進 0.15 m/s、轉向 0.6 rad/s、側移 0（原本 ADR-0009 草案的室內上限前進是 0.10）。導航的假設（`vx ∈ {0, +0.15, −0.15}`、`vy = 0`、仲裁器上限不低於 0.15／0.6）跟這個一致；導航從不送側移，側移上限 0 沒有影響。導航原地轉會送 ±1.0，被夾到 ±0.6 一樣起步（±0.6 是可靠的起步值），只是轉得慢一點。**還沒定的**：回座要倒退 −0.15，ADR-0022 §5.3 第 4 項列為回充之前要重新看的事。

### 對應 duck-link 的指令

| duck-link `action` | 呼叫 | 回傳 |
|---|---|---|
| `go_to` | `nav.go_to(place, request_id)` | `{"status": "accepted", "mission_id"}` 或 `rejected`＋`busy_mission`／`unknown_name` |
| `return_home` | `nav.return_home(request_id)` | 同上；沒有充電座回 `unsupported` |
| `cancel_mission` | `nav.cancel(mission_id)` | `accepted`，或 `rejected`＋`no_mission` |
| `mission_status` | `nav.mission_status(mission_id)` | `data`：任務 ID、種類、階段、進度、狀態、原因 |
| `where` | `nav.where()` | 地點 ID、房間 ID、是否定位、不確定度、是否在充電座上。**不含座標** |
| `places` | `nav.places()` | 地圖版本與地點 ID 清單。**不含座標** |
| `state.location`、`state.mission` | `nav.location_state()`、`nav.mission_state()` | 可以直接放進 `state` 訊息 |

同時只有一個任務。失敗原因是固定代碼：`door_closed`、`lost`、`blocked`、`forbidden`、`timeout`、`fell`、`cancelled`、`dock_failed`（後兩個不在協定目前的文字說明裡，見 [`protocol/proposals/c-nav-mission-events.md`](../../protocol/proposals/c-nav-mission-events.md)）。

## 內容

| 路徑 | 內容 |
|---|---|
| [`duck_nav/mapfile.py`](duck_nav/mapfile.py) | 地圖檔格式 `duck-map` 第 1 版：載入、驗證、查詢（欄位定義在檔頭） |
| [`duck_nav/localization.py`](duck_nav/localization.py) | EKF：標籤觀測＋短程里程，帶不確定度；未定位判定；被搬動後重新定位 |
| [`duck_nav/planner.py`](duck_nav/planner.py) | 拓撲層（房間與門）＋柵格 A*；外形膨脹、禁區保留邊界、會過期的動態障礙 |
| [`duck_nav/navigator.py`](duck_nav/navigator.py) | 路徑追蹤、任務狀態機、找標籤的掃描、回充、安全規則 |
| [`duck_nav/gait.py`](duck_nav/gait.py) | 步態反應表（指令 → 實際機身速度）與導航可用的指令集合 |
| [`duck_nav/data/gait_response.sim.json`](duck_nav/data/gait_response.sim.json) | **模擬量測**的步態反應表 |
| [`duck_nav/data/dock_trim.sim.json`](duck_nav/data/dock_trim.sim.json) | **模擬量測**的回充橫向校正量 |
| [`duck_nav/chassis.py`](duck_nav/chassis.py) | 底盤設定檔的載入（`load_chassis`、`make_navigator`） |
| [`duck_nav/data/chassis/`](duck_nav/data/chassis/) | 底盤設定檔：`biped.json`（現況）、`tracks_legless.json`（**模擬值，產生的**） |
| [`duck_nav/data/gait_response.tracks_legless.sim.json`](duck_nav/data/gait_response.tracks_legless.sim.json) | 履帶的「指令 → 機身速度」表（產生的；2026-12-19 起是**運動學＋本機轉速內迴路**：實際轉速＝指令、夾在 0.6221 rad/s，vx 照「轉速優先、vx 讓路」；yaw_eff 維持 1.0，打滑由鴨子本機補，見 ADR-0027 §2.4） |
| [`duck_nav/runner.py`](duck_nav/runner.py) | **導航執行器**（ADR-0028，家中導航第一階段）：在 Pi 上當 duckd 本機控制介面的客戶端，`drive-status` → `SensorFrame`、`NavOutput` → `drive-cmd`（duration 0.3 s 每拍重送）；純里程模式（固定起點、不掃標籤）；看門狗、別人開車就讓。**只用假 duckd（mock）測過，沒上 Pi、沒上實機** |
| [`duck_nav/tagscan.py`](duck_nav/tagscan.py)、[`duck_nav/tagview.py`](duck_nav/tagview.py) | 停車、抬頭、找標籤、修正位置的流程，與鏡頭看不看得到標籤的幾何（ADR-0037；**預設關**，單元測試＋模擬，沒有實機） |
| [`duck_nav/look_link.py`](duck_nav/look_link.py) | 停車抬頭看的收送（**預設關**）：向感知端要標籤觀測（`--find-tags`）或門口上方通不通（`--door-look`），UDP 8797／8798，只走本機。先有任務心跳才送請求；格式不對、不是這次請求、拍攝時間不對的丟掉；`valid: false` 當成沒有觀測；真實地圖不收 `mock`。結果行的 `look` 有收了幾包、丟掉的原因。單元測試＋假 duckd，請求用感知端真的解析程式核對；沒上 Pi、沒實機 |
| [`duck_nav/tagpredict.py`](duck_nav/tagpredict.py) | 回充的出發前檢查把路上的標籤算進去（ADR-0037 §6）：沿路推算、少一張也要過得了、去程真的看到過；單元測試＋[離線重算](../../docs/validation/precheck-tags-trial-2026-12-25.md)，沒有實機 |
| [`duck_nav/dockalign.py`](duck_nav/dockalign.py) | 倒退進充電座前的精準對位：遠、近各停一次看充電座上的標籤，對不準就不倒退，`dock_failed`＋`cause: dock_align`（`tapgo run --return-home --dock-align`，**預設關**；[怎麼接](#回程對位的參數給-duckd-接2026-12-25)；見[驗證紀錄](../../docs/validation/dock-align-sim-2026-12-24.md)；單元測試＋模擬，沒有實機） |
| [`duck_nav/mock_sensors.py`](duck_nav/mock_sensors.py) | **mock**：幾何合成的標籤觀測與障礙點、幾何判定的充電訊號、假前方鏡頭（`MockFrontCamera`，測試與模擬共用） |
| [`duck_nav/testing.py`](duck_nav/testing.py) | **mock**：運動學假鴨與共用的閉迴路（測試用，不是物理模擬） |
| [`duck_nav/vacuum_import.py`](duck_nav/vacuum_import.py) | 掃地機的房間向量圖（`duck_space.json`：`bbox_mm`、`rooms[].outline_mm／floor_mm`、`doors[].center_mm／width_mm`、`unknown_rects[].mm`，公釐；也接受合成 fixture 的 `outline／floor` 等寫法）→ `duck-map`。公釐→公尺、Y 翻轉、旋轉、平移；房間 ID 用代號（來源的名稱不寫進輸出）；沒掃到的區域預設當禁區；地點與起點由另一份本機設定檔補。2026-12-19 在本機唯讀核對過真實檔案的欄位名與形狀，內容沒進 repo（驗證層級：單元測試＋合成 fixture） |
| [`tests/fixtures/vacuum_space.synthetic.json`](tests/fixtures/vacuum_space.synthetic.json) | **合成的** 掃地機房間圖 fixture（三個房間，含 L 形、Y 軸顛倒）與它的設定檔，不是任何真實住家 |
| [`maps/synthetic_home.duckmap.json`](maps/synthetic_home.duckmap.json) | **合成的家**（fixture）。由 `maps/make_synthetic_home.py` 產生，不是任何真實住家 |
| [`maps/firstrun_line.duckmap.json`](maps/firstrun_line.duckmap.json) | **合成的直線空地**（fixture，ADR-0028 §6 首跑量誤差用）。由 `maps/make_firstrun_line.py` 產生：起點 (0, 0) 朝 +x，`line_1m`…`line_4m`，沒有任何障礙；現場淨空由人確認 |
| [`duck_nav/homebase.py`](duck_nav/homebase.py) | **鴨子的家**（ADR-0028 §2.7）：充電座貼牆、推起點與家附近的目的地、檢查、地圖旁的覆蓋檔 `<名稱>.home.json`；命令列 `show`／`check`／`set`／`serve`（JSON），給控制台呼叫。只用合成地圖測過 |
| [`duck_nav/tapgo.py`](duck_nav/tapgo.py) | **點地圖出發**（ADR-0030，第一批）：出發前依序檢查（任務鎖、人正在開車或剛按停、位姿、地圖內、沒掃到、禁區、站得下、已經在這、規劃得通、距離上限），再用定位器沿規劃路線預估終點不確定度，超過 0.30 m 就不出發（回 `code`、中文 `message`、`reach_m`、`reach_at`、站不下時的 `suggest`）；位姿檔 `~/duck/nav/state/pose.json`（記當下 duckd 的里程、航向、boot_id，被開過、搬過、重開機就失效；陀螺儀重新初始化過（`heading.epoch` 變了，A 線 #363）也失效，原因 `heading_reset`）；任務鎖 `mission.lock`（`flock`，家分頁的 `set` 也查）；命令列 `check`／`serve`（閒置 120 s 自己結束）／`pose show｜set-home｜set`／`run`（JSON 行：`accepted` → 每 0.5 s `progress` → `event` → `result`；任意點目的地 `map_point`、可選終點方向、時間上限＝預估 × 1.5 ＋ 30 s；stdin EOF、SIGTERM、SIGINT 都取消並送 `drive-stop`；完成、失敗、取消都寫位姿檔）。SSH 手動跑的 `duck_nav.runner go` 也拿同一個鎖、寫同一份位姿檔（`--state-dir`）。驗證層級：單元測試＋假 duckd（mock），合成地圖；預估和假 duckd 整趟模擬比對 3/3 一致 |
| [`duck_nav/front.py`](duck_nav/front.py) | **前方鏡頭的接收**（ADR-0029 §8）：檢查 `front_obstacles` 封包、留最新一包、0.3 s 過期、UDP 接收、近車圖層（看到的點記在地圖座標，90 s、2 m、只在 `coverage` 內清）。navigator 的鏡頭模式（`front_vision`）：停止區看當拍的點＋近車圖層（走廊半寬 0.16 m）、看不清楚不前進（可以原地轉）、停滿 4 s 才把近車圖層併進規劃重新繞（障礙後方被擋住、`seen` 沒記到是地面的 0.30 m 當成延伸）、每個障礙各繞兩次（離上次被擋 1 m 歸零）、想前進卻看不清楚連續 10 s 失敗（`lost`＋`vision_unavailable`；中間收到一包看得清楚的就重算）、頭被借走另計 60 s、頭停放直接失敗、繞兩次都失敗是 `blocked`＋`front_obstacle`。離座、靠座、退出充電座往前走時也過同一個判斷（不繞路，被擋就等，連續 20 s 失敗；靠座時充電座本身不算障礙）；倒退沒有鏡頭保護，第一次倒退時記 `mission_progress`（`front_camera_not_covering`）。停止區（機身 x 0.05～0.30）整段在鏡頭盲區，全靠近車圖層的記憶，直接在 0.35 m 內出現的東西看不到。執行器與 `tapgo run` 加 `--front-camera` 才打開；沒給＝第一階段，行為不變。驗證層級：單元測試＋假 duckd＋假鏡頭（mock，照假箱子幾何算點，不是雙目偵測） |
| 看路請求（[`duck_nav/runner.py`](duck_nav/runner.py)，2026-12-21） | **移動時低頭看路、到點抬頭**（使用者 2026-12-21；介面是 A 線 #295 的 `head-look`）：執行器（`runner go` 與 `tapgo run`）從任務開始到結束每 0.5 s 送 `{"cmd":"head-look","source":"mission","ttl_s":1.0}`，有沒有鏡頭都送，停下、原地轉、重新規劃、離座靠座、倒退也照送；只有回充確認窗開著時不送（見下面「回充確認窗」）；停車抬頭看標籤、門口、充電座時改送下面「抬頭看的姿勢」。結束時先停車再放開：到點 `release`＋`rise: true`（抬到對話姿勢待命，不自己講話）；失敗時低電壓、傾斜或讀不到傾角（`tilt`、`tilt_unknown`）、緊急停止、`imu_*`、連不上 duckd、履帶卡住、讀不到里程帶 `rise: false`，其他（被停下、被擋、看不清楚、迷路）帶 `rise: true`（`release_rise`）。duckd 自己也擋抬頭（`look.last.rise_veto`），runner 當掉過期時也擋得到。目的地是鴨子的家（`start`／`home_spot` 0.15 m 內）時看 `--rise-at-home auto｜yes｜no`：`auto` 照 ADR-0031 的醒著時段：讀設定 `head.awake_start`／`head.awake_end`（`--settings-dir`，預設 `$DUCK_SETTINGS_DIR` 或 `~/duck/settings` 的 `settings.json`；導航不 import duck_settings，照同樣規則自己讀），醒著抬、休息不抬；讀不到用預設 06:00～23:00；Pi 沒對時（和 duckd 同樣的判斷）當成休息、不抬（2026-12-21 改，原本寫死 23:00–06:00）。頭不能用（`look.blocked`）只記一筆 `mission_progress`（`detail: head_unavailable`）、照樣走（沒有鏡頭時頭的姿勢不影響導航；有鏡頭時照 ADR-0029 從鏡頭資料的 `head` 判斷）。舊版 duckd 回 unknown cmd 也照樣走。`tapgo run` 的 `result` 與 `runner go` 的 `{"diag":"head_look"}` 帶紀錄。驗證層級：單元測試＋假 duckd＋假頭（mock） |
| 抬頭看的姿勢（[`duck_nav/runner.py`](duck_nav/runner.py)，2026-12-25） | 停車找標籤、看門口、座前對位時，抬頭的請求多帶 `"pose":"look_up"`（只有名稱，**不帶角度**），看完之前每 0.5 s 重送。到點、結束、回充確認的抬頭不帶，照舊是對話姿勢。duckd 用固定角度回應，連續抬頭上限 60 s；導航每一段抬頭不超過 9 s、之後一定低頭或結束，正常流程碰不到。被 duckd 擋下的原因（`look.last.blocked`）記在結果的 `head_look.raised[].blocked`，只供查原因，不影響走法。`tapgo check --errand` 的結果多帶 `"look_pose":"look_up"`（擋下時也帶），讓 duckd 出發前知道這一版導航會要固定姿勢。**姿勢不夠高時**（感知端一直回 `head_pose`）：找標籤當成沒看到、照里程走；看門口維持 2D 的判斷；座前對位放棄、不倒退。**看到一半有人開始對話**：頭給對話用，時間照算；8 s 內說完就在同一次裡接著看，超過就當成沒看到，不延長、不為此多看一次（看門口若已經看清楚過才被打斷，維持 2D 的判斷）。所以在座前說話說太久，這次回座會放棄。驗證層級：單元測試＋假 duckd＋假感知端（mock） |
| 座前看低的標籤（[`duck_nav/dockalign.py`](duck_nav/dockalign.py)，2026-12-25） | 充電座標籤的中心都不高於 0.50 m 時，座前對位的請求改帶 `"pose":"dock_look"`，不用另外開參數。`tapgo check --dock-align` 多帶 `"dock_look_pose"`（`dock_look` 或 `look_up`），duckd 要先確定自己有這個姿勢才出發。標籤比 150 mm 小時，距離與朝向誤差照比例放大。給感知端的 `tag_look` 請求也多帶 `"pose":"dock_look"`，讓它接受接近平視的角度；座前的請求只列充電座上的標籤。**部署順序**：先更新 duckd 與感知端，或三邊一起更新。更舊的 duckd 不看 `dock_look_pose`，照樣會出發；舊的感知端會忽略姿勢名稱、一直回 `head_pose`。兩種情況都是看不到標籤、停在座前，不倒退。**三邊都更新之前，不要在實機打開 `--errand-dock-align`。**驗證層級：單元測試＋假 duckd＋假感知端、[平面模擬 32／40](../../docs/validation/dock-paper-tags-sim-2026-12-25.md)（mock） |
| 傾角停車（[`duck_nav/runner.py`](duck_nav/runner.py)、[`duck_nav/tapgo.py`](duck_nav/tapgo.py)，2026-12-24） | duckd 因傾斜（`tilt`）或讀不到傾角（`tilt_unknown`）停車或拒絕出發時（A 線 PR #345），任務直接結束、不重試、不抬頭，`cause` 就是這兩個代碼。`tapgo check`／`run` 出發前也看 `drive-status.tilt`：還沒解除、現在角度到門檻或讀不到就不出發。舊版 duckd 沒有這個欄位時不擋。偵測與門檻都在 duckd，15° 還沒實機校準。驗證層級：單元測試＋假 duckd（mock），`tests/test_tilt.py`；沒有實機 |
| 用說的出發的導航端（[`duck_nav/tapgo.py`](duck_nav/tapgo.py)、[`duck_nav/runner.py`](duck_nav/runner.py)，2026-12-21，ADR-0032） | **目的地**：`check`／`run` 用 `--at`、`--place <id>`（地圖上的地點，有朝向就用）或 `--return-home`（回充）其中一個；地點不存在 `unknown_place`。**回充**：沒給 `--dock-installed`（duckd 的 `dock_installed`）一律拒絕 `dock_not_installed`，不做「只到座前」；充電座位置只取控制台設的鴨子的家（覆蓋檔 `dock_wall`，觸點平面＝牆點往房間 0.07 m、倒退前站位離觸點 0.5 m；**兩個都未校準**：取自 ADR-0004 設計 v0（照雙足畫的），實體是履帶版但沒量過，待 ADR-0032 §2.4.1 實機步驟第 1、2 步量過；不用改程式，用 `--dock-contact-m`、`--dock-staging-m` 調），沒有就 `no_dock`（不用地圖本體的 dock 段）；接上導航核心的靠座流程（座前 → 轉身 → 倒退 → 等充電訊號 → 退出重試，3 次失敗 `dock_failed`），時間上限多 180 s。**鴨子側沒有充電量測**：倒退到底後改用充電座插座的報告確認（見「回充確認窗」那列）；沒有報告或確認不到就以 `dock_failed`（`no_charging_signal`）結束，不會說接上或在充電；從座上出發見下面「出座」那列。**任務心跳**：每 0.5 s 送 `{"cmd":"mission","id","origin","phase","ttl_s":1.0}`，結束送 `release`；出發前 `phase` 是 `preparing`；舊版 duckd 回 unknown cmd 只記一筆照走。**對外階段**：`departing`（第一筆前進或轉動之前）、`turning`、`moving`、`stopped_obstacle`、`replanning`、`arriving`、`docking`、`undocking`，階段變了才發 `mission_progress`（`data.phase_change: true`、內部階段在 `detail`），最快每 2 s 一則。**語音任務**（`--origin voice --mission-id ID`）：出發前送心跳、最多等 1 s 讀 `drive-status.mission_listen`（id 對、`listening: true`、`age_s` ≤ 1），否則 `voice_not_listening`、車不動；`degraded` 不擋。**語音停車**：被停下時 `drive-status.voice_stop`（A 線 2026-12-21 的欄位；沒有就看 `last_stop.cause`）是任務開始後新出現的 `local_voice`／`voice_not_listening`，就以 `cancelled`＋該原因結束、抬頭；`mission_id` 對不上照算、標 `stale`。出發前（拿鎖後、檢查與等 `mission_listen` 時）被停下也照樣認（語音任務帶這一趟 id 的那筆就算），不出發；stdin 被關時先看 `voice_stop`，沒有才記 `console_gone`。第一版語音任務照樣做失敗的頭暈表情（不帶 `--no-fail-express`，ADR-0032 §3.3）。`where`／`places` 見下一列。`mission`、`mission_listen`、`voice_stop` 是照 ADR-0032 §4.1.2 與 A 線的訊息先寫的，**A 線的 duckd 還在做**，測試用包一層的假 duckd（mock）。驗證層級：單元測試＋假 duckd（mock），合成地圖；沒上 Pi、沒實機 |
| 地點清單與「現在在哪」（`tapgo places`／`tapgo where`，2026-12-24，ADR-0032 §2.3） | 給 duck-link 的 `places`、`where`：**輸出只有 id、代碼、布林、null**，不給座標、σ、距離、路徑、名稱（Nous 沒有地圖；測試鎖住鍵集合，整份輸出也掃不到數字）。`places`：`{ok, places: [地點 id…], home, mock}`，`home` 是控制台有沒有設充電座位置；不用問 duckd。`where`：`{ok, localized, at, near, why, mock}`；`at` 是在某地點的到點容許距離內，`near` 是**可通行距離**（導航規畫器的路徑長，繞牆、避禁區，不是直線）1.5 m 內最近的地點；位姿不可用（沒有、讀不懂、地圖改版、重開機、被開過或搬過、σ 超過 0.30 m、問不到 duckd）一律 `localized:false`、`at`／`near` 都 `null`，原因代碼在 `why`，不猜；位姿沒有時間時效（停著不動不會變舊）。兩個都不拿鎖、只讀 `drive-status`，有任務在跑也照樣回答。**整條鏈還沒接**：A 線 duckd 的 `where`／`places` 仍回 `unsupported`，Nous 端（AIOS #169）也還沒開這兩個工具。驗證層級：單元測試＋假 duckd（mock），合成地圖；沒上 Pi、沒實機 |
| 出座（`tapgo pose set-dock`、`run` 先直線出座，2026-12-24，ADR-0032 §2.4.1 第 9 項） | 位姿檔多一個 `maybe_on_dock`（**可能**在座上，不是「已接上」或「在充電」：鴨子側沒有充電量測）。真的時下一趟 `check`／`run` 從「出座開完的位置」做出發前檢查，`run` 先直線往前開出（`undocking`，不轉彎、不規畫）再規畫；`accepted` 與 `result` 帶 `undock_first`，`result` 另有 `undocked`、`maybe_on_dock`。**哪些情況記成可能在座上**：控制台說「鴨子在充電座上」（`pose set-dock`，位置由控制台設的充電座推出）、回充倒退段走完卻等不到訊號（最後一次不退出來，`dock.reached_contact: true`）、倒退到底之後在確認窗內或退出途中結束（還沒開出 `undock_m`）、回充成功、出座沒開完就結束（被停、被擋、失敗）。倒退段沒走完（被停、被擋、逾時）不記。**哪些情況清掉**：位姿檔失效（Pi 重開機、地圖改版、里程或航向比對不過）、控制台重新設位姿（`pose set`、`set-home`）、出座開完。可能在座上但控制台沒設充電座位置：不出發（`no_dock`）。**兩種判斷錯的後果**：以為在座上其實不在（比較危險）→ 直線前進 0.55 m、不規畫，沒開前方鏡頭時沒有防護；以為不在其實在 → 在扶手之間原地轉，卡住或磨扶手。**保護**：出座是前進。開了 `--front-camera` 時照 ADR-0029 §8.6 的閘門：看不清楚不前進、連續 10 s `lost`；停車區有東西不前進、不繞、連續 20 s（暫定）`blocked`；被擋、看不清楚時出座的 15 s 不計時，不會還在扶手之間就照「已出座」進規畫。**往前開滿 15 s 還沒開出**（沒被擋，例如卡住、鏈輪沒轉）：任務失敗 `undock_failed`（`detail: undock_timeout`），不規畫、不發 `undocked`、保留「可能在座上」；原因不用 `dock_failed`，免得 Nous 說成「沒有接上充電座」（`event.reason` 是 name 格式，不用改 schema）。失敗表現照現有的：頭暈表情只在看不清楚、被鏡頭擋住兩種失敗做，這個不做（同 `dock_failed`）。**限制**：出座距離是里程推算的，履帶打滑而鏈輪照轉時推算照樣走滿，逾時抓不到；實機前只有前方鏡頭（有開的話）與人在旁邊這兩道（直線打滑要實機量，第 7 項）。沒開鏡頭（第一階段）出座**沒有鏡頭保護**。停止句各段都有保護（duckd 停車）。控制台設的充電座沒有地圖結構物，「忽略充電座結構」不認得它；扶手若伸進鴨子前方 0.30 m 內，出座會被當成障礙擋住、20 s 後失敗（往安全方向）。**速度**：出座用 `gait.FWD_CMD`，這是雙足時代留下的名字，值是履帶設定檔的前進指令，`tapgo` 一律改成 `--speed`（第一階段 0.06 m/s），和其他段同一個上限（測試鎖住）。**未校準**：出座距離 0.55 m、時間上限 15 s（`--undock-m` 0.3～1.0、`--undock-timeout-s` 5～60）、機身到觸點 0.162 m、座上位姿的不確定度（同「鴨子在家」0.02 m、0.05 rad）、出座的航向修正增益（模擬調的）。**只有命令列**：A 線 duckd 的 `NavConfig` 還沒帶 `--dock-contact-m`、`--dock-staging-m` 與出座參數，控制台也還沒有「鴨子在充電座上」的按鈕（A、J 線後續）。實機前要先解決 ADR-0031 記的脖子角度衝突（5° 對 4.6°）。驗證層級：單元測試＋假 duckd（mock），合成地圖；沒上 Pi、沒實機 |
| 叫人起床的導航端（[`duck_nav/errand.py`](duck_nav/errand.py)、[`duck_nav/doorview.py`](duck_nav/doorview.py)、`tapgo run --errand`，ADR-0035 批 5，**預設關**） | duckd 跑兩次 `tapgo run --errand`：去（`--place`）、回（`--return-home`）；中間叫人、計時、決定回不回去都是 duckd 的事。一定要 `--front-camera` 與 `--origin voice`，前進速度讀設定（2026-12-27 起，之前固定 0.06 m/s），原地轉固定 0.29 rad/s，不符合就不出發（`errand_*` 代碼）；沒給 `--errand` 時不會有這些行為。結果行多一段 `errand: {leg, code, call, door, near}`，代碼表見 ADR-0035 §6.1。**門口過不去時**：退到離門中心 0.6 m，左右各轉一次看完整個門寬，再分成 `door_closed`（整片、平的、在門口那條線附近、後面看不到地）或 `room_unreachable`。和門一樣寬的平面箱子分不出來；加 `--door-look`（預設關）會再抬頭看門口上方，明確是通的才不說門關著。**進了目的地房間、被擋在目標點前面**：`room_reached`、`call: inside`，就地叫（2026-12-25）；把位置不確定度算進去，剛進門不確定的不算。失敗的頭暈表情：停在門口要叫人時不做，休息時段也不做。驗證層級：單元測試＋假 duckd、假鏡頭、假插座＋平面模擬；沒上 Pi、沒實機 |
| 扶手會不會被鏡頭當成障礙（`tests/test_dock_arms_camera.py`，2026-12-24，ADR-0032 §2.4.1 第 11 項） | 控制台設的充電座在地圖上沒有結構物，「忽略充電座結構」不認得它。合成測試把設計 v0 的靠背與扶手（**未校準**）套到控制台的充電座、只給假鏡頭看，跑回充與出座：看得到扶手但最近 0.41 m，停車區（0.05～0.30 m）從沒有東西，沒停、沒繞、沒規劃不到；出座看不到扶手。沒發現問題，所以沒加修正。**只是合成尺寸、一個充電座位置**，實物量過扶手後要重跑。驗證層級：單元測試＋假鏡頭（mock） |
| 移動速度（[`duck_nav/speed.py`](duck_nav/speed.py)，2026-12-27） | 每趟出發前讀設定 `motion.nav_speed_cm_s`（整數公分／秒，預設 6），走到一半改設定不變速。範圍 4～10，寫超過會夾住；讀不到或不是整數用 6。設定頁的項目由 E 線加，還沒有那一項時就是 6。`--speed` 有給就用它。**不跟著變快**（最高 0.06）：出座、路徑最後 30 cm、座前對位、進座、退出、原地轉。點地圖、用說的出發、回充電座、叫人起床（`--errand`）與手動 `runner` 都用這一個設定。算法見下面〈移動速度的上限〉 | 單元測試＋假 duckd（mock）；平面模擬。實機只跑過 0.06 |
| 走到一半有人講話（[`duck_nav/navigator.py`](duck_nav/navigator.py)，2026-12-25，[ADR-0029](../../docs/adr/ADR-0029-front-obstacle-stop.md)） | `head-look` 回覆的 `look.blocked` 是 `conversation` 就停著等，有沒有鏡頭、三種來源（控制台、用說的、委託單）都一樣。等的時候照送 0 速度與任務心跳，各階段的計時都停住；一趟累計 300 秒就停在原地失敗（`timeout`、`cause: conversation_timeout`）。`progress` 行：`waiting` 是 `conversation` 或 null；等待算進 `paused_s`（和回充確認窗合計，最長 300＋480＝780 秒）；`resumes` 是「單次停超過 10 秒、講完接著走」的累計次數，duckd 看到變大就播「我繼續走了」，**導航不等它播完、也不知道有沒有播成**。播的一兩秒沒有回音消除，喊停可能聽漏，漏多少沒量過。抬頭看標籤或門口時照原本的規則（8 秒內沒看成就算沒看到）。有開鏡頭時，鏡頭資料的 `head.blocked` 是 `conversation` 也算在對話（兩邊各自讀 duckd，會差一點時間）；`gesture`、`tracking`、`local` 是另外的 60 秒上限（2026-12-25 起才照 ADR-0029 做；之前鏡頭資料一帶這些值就直接失敗）；`parked`、`relaxed`、`rest`、`estop` 等不到，直接失敗。1.6 秒沒有新的看路回覆就不再當成對話中。**對話狀態停了 3 秒（`talk_settle_s`，暫定）才接著走**：Nous 查東西時是 `working`，duckd 不算對話，中間會空一段；這 3 秒也算進 `paused_s`，所以 `resumes` 比講完晚 3 秒加，「超過 10 秒」也含這 3 秒（講 9 秒、停 12 秒，會說）；300 秒上限同樣含這 3 秒，所以一趟只講一次、講超過約 297 秒就會逾時。**已知現象**：空超過 3 秒（例如 3.6 秒）車會動一下又停，先不改。**聽到喚醒詞就停是故意的**（可能是要叫它停或改去別處），所以誤喚醒也會停：Nous 沒接手時 8 秒自己結束；Nous 接手後，沒人講話就等「喚醒後等多久」的設定（預設 10 秒，可設 10～60 秒），再長也不超過 300 秒；停超過 10 秒也會說「我繼續走了」。單元測試＋假 duckd（mock），沒有實機 |
| 回充確認窗（[`duck_nav/dock_confirm.py`](duck_nav/dock_confirm.py)，2026-12-24，ADR-0033 §6） | 倒退到底後先停車；`drive-status.measured.moving` 讀到 `false` 才算停下，然後開窗讀 `drive-status.dock_power`（充電座插座的報告，慢幾十秒，**不是**即時充電訊號，不接到 `SensorFrame.charging`，不進安全判斷）。**確認**：`drawing`、`usable`、最舊那筆依據在停下 5 s 之後；雲端讀值還要先看過「空的」。**窗長**（暫定）：語音任務區網 60 s、控制台區網 90 s、雲端 120 s。Nous 把補讀關掉時語音區網應該用 90 s，但導航不知道這個設定，仍用 60 s。**不開窗或提早結束**：沒有報告、報告超過 30 s、沒設插座、插座關著、和 Nous 斷線、雲端沒看過「空的」、5 s 內讀不到停下。停下後又動就重新起算，最多讓窗延後 30 s（`NavConfig.dock_confirm` 可調）。沒確認就開出來重試，共 3 次。窗內持續送 0 速度，扭力與開車權不斷，停止句照常。開窗送一次 `mission_progress`（`phase: dock_confirm`、`attempt`、`window_s`），例行進度、對外階段、`mission_failed`、`mission_status` 與 `tapgo` 的進度行都是 `docking`。**頭**：窗開著時放開看路、頭回對話姿勢（休息時段不抬），開出去重試時再低頭；紀錄在 `head_look.raised`。**確認後的位置**：改成充電座的位置；重試後才確認的可能是誤認，不確定度放寬到 0.10 m、5°（`PLUG_RETRY_SIGMA`，暫定）。**結果**：`mission_done` 帶 `docked: true`、`charging_signal: dock_plug`；成功與 `dock_failed` 都帶 `dock_confirm`（每次的結果與等了幾秒）。**時限**：確認的秒數不算進任務時限（走路與對位的上限不變），整趟可能超過 600 s。`tapgo` 每筆 `progress` 帶 `paused_s`（不計入時限的累計秒數，目前只有確認窗；理論上限區網 300 s、雲端 480 s），duckd 照它延長委託單的外層時限（最多 600 s，暫定）。**可能在座上**：倒退到底後不論怎麼結束都記，開出 `undock_m` 才清。驗證層級：單元測試＋假 duckd＋假插座（mock），`tests/test_dock_confirm.py`；沒接過真的插座，沒上 Pi、沒實機，停下到確認要多久沒量過 |
| 任務結果的供電欄位（[`duck_nav/runner.py`](duck_nav/runner.py)，2026-12-24） | `mission_done`／`mission_failed` 的 `data`（與 `tapgo run` 的 `result`）：`pi_unmonitored_s`＝這一趟有幾秒讀不到 Pi 供電旗標，大於 0 才帶（語音任務由 duckd 補的值蓋掉）；`low_voltage_kind`＝低電壓停車是 `drive_servo` 或 `pi_under_voltage`，只在 `cause: low_voltage`、而且 `last_trip` 是這一趟新出現的才帶。`cause` 維持 `low_voltage`。驗證層級：單元測試＋假 duckd（mock） |
| `tests/` | 499 項（其中 1 項標 `slow`） |

真的家的地圖含格局資料，**不進 repo**，只存在 Nous 與鴨子本機（`CLAUDE.md` 隱私規則）。

匯入真實地圖（在 repo 外操作；Mac 建議放 `~/NousDuckPrivate/maps/`）：

```bash
cd nous_duck/robot/navigation
python -m duck_nav.vacuum_import ~/NousDuckPrivate/maps/duck_space.json --describe      # 只印欄位與筆數，不印座標與名稱
python -m duck_nav.vacuum_import ~/NousDuckPrivate/maps/duck_space.json ~/NousDuckPrivate/maps/import.config.json ~/NousDuckPrivate/maps/home.duckmap.json
```

設定檔欄位（`map_version`、`transform`、`room_ids`、`places`、`start`、`no_stairs` 等）寫在 `vacuum_import.py` 的檔頭；範例是 `tests/fixtures/vacuum_import.synthetic.config.json`。哪個代號是哪個房間由使用者決定，對照只放本機。

## 導航執行器（家中導航第一階段，2026-12-19）

設計見 [ADR-0028](../../docs/adr/ADR-0028-home-nav-tracks-stage1.md)（草案）。在 Pi 上（A 線的部署腳本 [`deploy/pi4/deploy_nav.sh`](../deploy/pi4/deploy_nav.sh) 裝到 `~/duck/nav/`，服務單元 `duck-nav` 只安裝不啟動；第一階段先在 SSH 下手動跑 `~/duck/nav/duck-nav`）：

```bash
python -m duck_nav.runner --map ~/duck/nav/maps/home.duckmap.json --start start go <place>
python -m duck_nav.runner --map ~/duck/nav/maps/home.duckmap.json --pose 0.6,0.6,0 go <place>
```

- 每個任務都從人擺好的起點出發（`--start` 是地圖裡帶 yaw 的地點，或用 `--pose`）。
- 純里程模式（`NavConfig.dead_reckoning`）：不停下來找標籤。位置不確定度超過 0.30 m，或累積走超過 8 m（`--max-distance`），就停車、任務失敗（`lost`，`cause: dead_reckoning_limit`）。定位的 `vel_frac` 用 0.05。
- 標籤定位（`NavConfig.tag_localization`，[ADR-0037](../../docs/adr/ADR-0037-tag-localization-stop-and-look-up.md)，**預設關**）：純里程模式下，位置不確定度超過 0.12 m 而且附近有看得到的標籤，就停車、抬頭、修正位置、低頭再走；真的看了（收到有效影像）卻不在的標籤，這趟不再為它停車，記在事件的 `tags_gone`；頭被擋下、姿勢不對、太暗都不算看過。一直找不到照上一條停車失敗。看到的標籤全部對不上：`lost`，`cause: tag_mismatch`。命令列是 `tapgo run --front-camera --find-tags`，向 `camera_service --tags` 要觀測；沒有回覆就照舊用里程走。單元測試＋模擬（mock 標籤），沒有實機。
- 時間基準：執行器用 `time.monotonic()`（Pi 上是開機秒數，不從 0 起算）。執行器在第一拍之前就 `go_to`，任務的時間起點（`started_t`、階段起點）一律在任務開始後的下一個 frame 補上（之後常駐的呼叫端閒置很久再開任務也不會一開始就逾時）。2026-12-20 Pi 首跑曾因為起點用了初值 0 而一開始就 `timeout`（沒有送出任何 `drive-cmd`）；測試的假時鐘改成從 10000 s 起算，並另外測 0、100、800、1e6。
- 慢速跑（ADR-0028 §6，首跑用慢速）：`--speed`（前進 m/s）、`--turn-rate`（原地轉 rad/s）只能比設定檔慢，大於設定檔就拒絕、不連 duckd；小角度轉用一半，邊走邊修方向的轉向也不超過原地轉速。走得慢會讓里程不確定度更快到 0.30 m（底噪隨時間累積），不要比 0.06 m/s 更慢。驗證層級：單元測試＋假 duckd（mock），沒上實機。
- 停車的情況：
  - 陀螺儀讀不到：`require_gyro`；
  - duckd 連不上超過 0.3 s：`cause: duckd_unreachable`；
  - 急停、IMU 錯誤；
  - 執行器被殺掉：最多 0.3 s 後 duckd 自己照斜坡停；
  - 人（控制台）在開車：導航讓，停止送指令、不重試、不搶回來、不去停人的操作。
    - 導航送的 `drive-start`／`drive-cmd`／`drive-stop` 都帶 `source: "mission"`（ADR-0028 §2.3 第 3 點，A 線 #258）；導航不用 `drive-turn`。
    - duckd 有來源仲裁時（自己的 `drive-cmd` 回覆帶 `owner.source == "mission"` 之後）以 duckd 為準：任何一筆回 `reason: "preempted"`，
      或 `drive-status` 的 `owner` 是別的來源 → 任務 `cancelled`，`cause: operator_preempted`；`RunResult.preempted` 記下當時的回覆。
    - `drive-start` 回 `{ok: true, already: true}` 當成功；任務結束送的 `drive-stop` 被回 `preempted` 是預期的（人在開車），不改任務結果。
    - 舊版 duckd（`owner` 一直是 null 或沒有）：退回第一階段的偵測，`cause: console_override`。
    - 外部停止（人按停止、安全條件、匯流排被借走）：送出過指令之後 `state` 變成 `stopping`／`off` → 任務 `cancelled`，
      `cause: stopped_externally`，**不再 `drive-start`**、不送指令（人的 `drive-stop` 會清掉擁有權，只看 `owner` 抓不到；
      2026-12-20 整合線審 #262 時發現）。重新 `drive-start` 只在任務一開始、還沒送出過指令時做（等零偏）。
      `drive-start` 回 `preempted`（A 線預定讓 start 也看擁有權）也當 `operator_preempted`。偵測只比 `vx_requested`（duckd 有 `yaw_requested` 時也比轉速）與別人的「轉到角度」，**不比 `last.cmd`**（那是 track_core 的輸出）；
    沒有 `yaw_requested` 時，只改轉速的搶車偵測不到。
- 使用條件（ADR-0028 §2.5）：有人看著、路上淨空、門開著、沒有樓梯。

測試是 `tests/test_runner_fake_duckd.py`，對手是 `servo_console/fake_duckd.py`。**驗證層級是單元測試＋假 duckd（mock）**：

- 假 duckd 裡跑真的 `track_core`；陀螺儀是「輪速 × 0.61＋零偏」的模擬。
- 「真實位置」是測試自己用送出的履帶速度與模擬航向積出來的。假 duckd 的 `odometry` 是鏈輪里程（和真 duckd 同一種算法），不是真實位置。
- 假 duckd 的 `drive-status` 欄位已和真的對齊（J 線 #257，ADR-0028 §5 第 6 項）：有 `odometry`、`last`、`limits`、`ids`、`torque_off`，另標 `mock: true`。`last.cmd` 和真的一樣是 track_core 這一圈的輸出，不是客戶端送的值。
- 讀值欄位（A 線 #255）：`heading.t` 有就拿來算轉速的時間差，沒有就退回「收到時間 − `age_s`」；`measured.moving` 有值就當「有在動」，是 null 或沒有這個欄位時不當成沒在動，退回 `not drive.stopped`。兩種情況（新版、拿掉這些欄位的舊版假 duckd）都測過。
- 來源仲裁：直接對假 duckd 的仲裁（J 線 #264 的 `servo_console/drive_owner.py`，mock；規則照 duckd 的 `TrackDrive`）跑整趟：
  人從 `drive-cmd` 回覆搶走、從 `drive-status` 的 `owner` 看到、任務開始前人已經在開（`drive-start` 被擋）、結束的 `drive-stop` 被擋、
  `already: true`、人按停止後不再起步、保留期內開新任務被擋與保留期過了可以開。
  以前自己包的 `ArbiterRig`（模擬仲裁）已拿掉，避免和假 duckd 的仲裁變成兩份。
- 舊版 duckd／後備偵測的測試一律用 `LegacyRig`（mock）：送給假 duckd 前拿掉 `source`、回覆拿掉 `owner` 等仲裁欄位。
- 驗證層級：單元測試＋假 duckd（mock）。沒有上過實機，也沒有和真的 `duck-nav` 在 Pi 上一起跑過。

| 情況 | 結果（假 duckd） |
|---|---|
| 合成的家：客廳起點穿過門到走廊 | 完成；模擬 30 s、送 604 筆指令；「真實位置」離目標 0.06 m |
| 任務中 IMU 斷線 | 停車、任務失敗 |
| 執行器停止 tick（被殺掉） | 0.5 s 內履帶速度歸零 |
| 控制台搶車 | 導航讓，不送 `drive-stop`；控制台的指令照常生效 |
| duckd 連不上 | 放棄任務；duckd 照期限停車 |
| 零偏還沒估好 | `drive-start` 隔 1 s 重試，之後完成 |
| 距離上限 | 超過 1 m 就停（測試設定） |
| 補上真 duckd 式的 `last.cmd`（track_core 輸出，mock）：有／沒有 `yaw_requested` | 都走到走廊，不會誤判搶車（2026-12-19 回歸） |
| 只改轉速的搶車 | 有 `yaw_requested` 才偵測得到；沒有時偵測不到（已知限制） |

## 打開叫人起床之前要做的

- [x] 門口認錯房間：目標在兩間重疊的地方時，可能在別間的門口叫人。已改（2026-12-25，單元測試，沒有實機）。
- [ ] **用家裡的地圖逐一確認每個要叫人的地點給得出 `room_reached` 和 `at_door`。** 外接長方形和別間重疊的房間可能兩種都給不出來：走得到就照常叫，半路被擋就不會叫。要解決得讓地圖存房間的真正形狀（還沒做）。

## 回程對位的參數（給 duckd 接，2026-12-25）

倒退進充電座前，先停車抬頭看貼在充電座上的標籤，對準了才倒退。回來的路上也會找牆上的標籤修正位置。**預設關**；沒給時 `tapgo` 的行為和之前完全相同。

```text
去：tapgo run --errand --front-camera --origin voice --mission-id <id> --place <地點> [--find-tags] [--door-look]
回：tapgo run --errand --front-camera --origin voice --mission-id <新 id> --return-home --dock-installed [--find-tags] --dock-align
```

（兩趟都還要 `--map`、`--state-dir`、`--speed 0.06`、`--turn-rate 0.29` 等既有參數。）

- `--dock-align` 只給 `--return-home`，`run` 還要 `--front-camera`；給錯是用法錯誤（結束碼 2，車不動）。它同時打開「把原地轉的位移算進里程」：模擬裡兩件缺一不可，所以不分開給。
- 給了 `--dock-align`，**路上也會停車找牆上的標籤**，等於同時給 `--find-tags`（2026-12-25 改；原本互相獨立）。只給 `--find-tags` 就只找標籤、不對位。兩個都向 `camera_service --tags` 要觀測。
- **出發前檢查會把路上的標籤算進去**（下面「遠處的回程」）。`check` 也收 `--find-tags`；只開找標籤、沒開對位時，`check` 要一起帶，不然會照舊只算里程。
- 地圖上要有貼在充電座上的標籤，沒有就不出發：`no_dock_tags`。有的貼高、有的貼低（以中心離地 0.50 m 分）也不出發：`dock_tags_mixed`，要把沒在用的從地圖移除。出發前可以先問 `tapgo check --return-home --dock-installed --dock-align`。充電座附近牆上的標籤也會被當成充電座的（觸點平面前後 30 cm、左右 50 cm 內，方向差 20° 內），位置同樣要量準。
- **時限變長**：給了 `--dock-align`，任務時限多 400 s，上限從 600 s 改成 900 s（對不準會開出去重來，模擬最久 719 s）。外層的逾時要比 `accepted` 行的 `time_limit_s` 長。

結果行（回程）：

| 情況 | `ok` | 原因 | `errand.code` | 鴨子在哪 |
|---|---|---|---|---|
| 接上，插座確認 | true | | `docked` | 座上 |
| 倒到底，等不到確認 | false | `reason: dock_failed`、`dock.detail: no_charging_signal` | `dock_unconfirmed` | 座上 |
| 對不準，重來 2 次仍不行 | false | `reason: dock_failed`、`cause: dock_align`，細節在 `dock.detail` | `return_failed` | 充電座附近，沒有接上 |
| **出發前檢查擋下**（沒有標籤可定位） | false | `code` 和 `cause` 都是 `no_tag_to_localize`，原因在 `tag_check.why`，沒有 `accepted` 行 | `not_started` | **留在原地，完全沒動** |
| 地圖上沒有充電座的標籤 | false | `code: no_dock_tags` | `not_started` | 留在原地，完全沒動 |
| 地圖上充電座的標籤有高有低 | false | `code: dock_tags_mixed` | `not_started` | 留在原地，完全沒動 |

- `not_started` 時 `errand.near` 是 null：通知「我留在哪裡」要用**去程**結果的 `near`。沒動過，所以位姿檔不變，也不送看路或開車指令。
- **遠處的回程**（[ADR-0037](../../docs/adr/ADR-0037-tag-localization-stop-and-look-up.md) §6）：只算里程就過得了的照舊放行。過不了時，下面都成立才放行，否則 `no_tag_to_localize`：

  | `tag_check.why` | 意思 |
  |---|---|
  | `tags_off` | 這趟沒開找標籤，也沒開對位 |
  | `none_in_time` | 位置估不準之前，路上沒有看得到的標籤 |
  | `not_enough` | 標籤不夠密，中間有一段會估不準 |
  | `one_missing` | 只要有一張沒看到，就會估不準 |
  | `not_seen_yet` | 沒有靠標籤修正成功過，或最近一次找標籤沒看到、對不上（位姿檔的 `tag_seen`；整趟不需要找時沿用之前的值） |

  放行不等於一定回得到：沒算失焦、反光、太暗、標籤被擋、打滑、繞路（ADR-0037 §6.4）。

  去程、點地圖出發，以及沒開這兩個功能的一般回充都沒有改，太遠時仍是 `too_far_uncertain`。
- `dock.detail` 的值：`not_seen`、`inconsistent`、`uncertain`、`lateral`、`look_budget`、`turn_out_timeout`、`no_dock_tag`。
- 結果行多一段 `dock_align: {realigns, looks: [{at, result, tags, lateral_mm, end_95_mm}]}`，除錯用。

驗證層級：單元測試，用真的命令列跑整趟；duckd、鏡頭、標籤、插座、車身都是假的（mock）。**沒上 Pi、沒實機**；旋轉中心與每次抬頭的角度差還沒量過，量過之前不要在實機打開。

## 鴨子的家（控制台改充電座位置，2026-12-20）

規則與介面見 ADR-0028 §2.7。控制台用 nav-venv 的 python 以子行程呼叫，stdout 一個 JSON（`serve` 一行一個）：

```
python -m duck_nav.homebase show  --map M.duckmap.json
python -m duck_nav.homebase check --map M.duckmap.json --at 0.3,2.2          # 沒給面向：找最近的牆、背牆
python -m duck_nav.homebase check --map M.duckmap.json --at 2.0,0.3,1.5708   # 給面向（鴨子停好時面向，rad）
python -m duck_nav.homebase set   --map M.duckmap.json --at 0.3,2.2          # 通過才寫；先問 duckd 有沒有任務在跑
echo '{"at": [0.3, 2.2], "id": 1}' | python -m duck_nav.homebase serve --map M.duckmap.json
```

- 結束碼：0 通過（set：已寫入）、1 檢查沒過（set：沒寫）、2 用法或地圖讀不了。
- 原因代碼：`outside_map`、`on_obstacle`、`no_wall`、`dock_overlaps_obstacle`、`dock_in_zone`、`start_blocked`、`no_home_spot`、`unreachable`（`detail.place`）、`mission_running`、`duckd_unreachable`、`write_verify_failed`、`map_version_mismatch`；`start_in_zone_margin` 與 `home_file_unreadable` 是警告。中文說明在 `message`，頁面照顯示。
- 執行器載入地圖時，旁邊有 `<名稱>.home.json` 就套上去：`--start start` 出發、`go home_spot` 回家。
- 覆蓋檔壞掉（0 byte、JSON 壞、欄位不對）：`show` 照樣給地圖、`home` 是 null、警告 `home_file_unreadable`；`check`／`serve` 不讀它；`set` 先備份壞檔再蓋掉。**執行器拒絕啟動**（結束碼 2），不悄悄退回地圖本體的 `start`。
- `set` 寫完會讀回比對，一致才回 `written: true`（不一致是 `write_verify_failed`）；另回 `changed`（和原本的位置不同）。改名後對目錄 fsync（斷電考量）。
- 耗時（合成的家，Mac）：`check` 單次約 0.10 s；`serve` 每筆約 36 ms。Pi 4 還沒量；拖曳時建議用 `serve`，或放手才查。
- 驗證層級：單元測試（合成地圖）。沒在真實地圖、Pi、控制台頁面上跑過。

## 執行測試

```bash
cd nous_duck/robot/navigation
uv venv --python 3.11 .venv && uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/python -m pytest tests -q            # 65 通過、1 跳過，約 13 秒
.venv/bin/python -m pytest tests -q --runslow  # 66 通過，約 21 秒
python maps/make_synthetic_home.py --check     # 合成的家跟產生器一致
python maps/make_firstrun_line.py --check      # 直線空地跟產生器一致
```

物理層級（MuJoCo＋上游步態策略）的端到端在 [`sim/nav_sim`](../../sim/README.md)。

## 行為摘要

- **速度指令**：上游步態策略在模擬裡有起步門檻，所以只用前進 0.15、後退 −0.15、原地轉 ±1.0／±0.6，轉向連續可調，不用側移。
- **定位**：看不到標籤時不確定度一直長。偏高時先停下轉頭看；超過「未定位」門檻就不再前進，原地轉身找標籤；找不到回報 `lost`。
- **門關著**：走到門前 0.5 m 停下，回報 `door_closed`（帶門的 ID）。
- **被擋住**：重新規劃；真的沒路，有限次數後回報 `blocked`。
- **禁區**：規劃時留 0.45 m 的邊界；估計位置離禁區小於 0.20 m ＋不確定度就立刻停下，回報 `forbidden`。
- **回充**：走到充電座前 1.25 m → 看著標籤沿對位線前進到預備點 → 停下確認 → 原地轉 180° → 倒退進座 → 收到充電訊號才算完成。倒退是盲退，沒對準會退出重來，最多 3 次。

## 已知限制與待辦

- 步態反應表與回充校正量都是模擬值，**實機能走之後要重量**；量法寫在 `sim/walk_sim/measure.py` 的 `gait_table()` 與 `dock_trim.sim.json` 的說明。
- 短程里程是「指令 → 步態反應表」＋陀螺儀的替身，還不是視覺慣性里程。
- 標籤觀測與障礙點在這個目錄裡只有 mock；真的偵測器屬於 `robot/perception/`。
- 抬頭看（`look_link`）的「新的一次停車」兩端算法不同：導航用累計走過的路程，感知端用離上次停車處的直線距離，都以 20 cm 為界。繞了一圈回到附近時，導航以為可以再看，感知端卻不回覆，會白等最多 8 秒，然後照「沒有觀測」處理。等下次和感知端一起改時對齊。
- 「真實地圖不收 mock 觀測」只看地圖檔的 `synthetic` 欄位。**真的家的地圖一定要是 `synthetic: false`**，寫錯就擋不住合成的觀測。
- 沒有做：太暗就不走、落差偵測、跨樓層、建圖工具、`find_person`、`follow_me`、`wait_here`。
- 前方鏡頭模式（ADR-0029，2026-12-21 第一批）還沒做的：
  - **失敗時的頭暈表情與音效**（ADR-0029 §8.8，2026-12-21 接上）：看不清楚 10 s（`lost`＋`vision_unavailable`）或繞兩次都失敗（`blocked`＋`front_obstacle`）時，執行器在放開看路之後送 duckd 本機 `express`（`dizzy`、4 s、`sound: true`；duckd 配 `dizzy_wobble`）。其他失敗不送（範圍暫定）。duck-voice 的靜音、夜間、對話中、冷卻照舊，**不保證有聲音**：回覆的 `sound`（`played` true／false／null）照實記進 `RunResult.fail_express`、`tapgo run` 的 result 與執行器的 `{"diag":"fail_express"}`。`--no-fail-express` 關掉（之後 Nous 下的任務用，由 Nous 決定怎麼表現）。驗證層級：單元測試＋假 duckd＋假表情（mock）；沒有在 Pi 上看過眼睛、沒聽過聲音。
  - `seen`（2026-12-21 接上，做法比原本講的窄）：只用來判斷**障礙後方被擋住、看不到的部分**。停滿 4 s 重新規劃時，近車圖層每個點從鏡頭看過去的後方 0.30 m 內、沒記到是地面的格子，當成障礙的延伸（只膨脹機身半寬 0.14 m，記 30 s，之後看到是地面就清掉）。**沒有**把整個視野裡沒看過的地方都擋掉：`seen` 的格式是「從中線往兩側連續」，中線被擋住的整列不給，照那樣擋的話，門前放一個箱子，整個門口都會過不去（合成地圖模擬）。視野外（兩側、盲區）照舊當成空的，繞路時側面仍可能擦到完全沒看過的東西。數值都是暫定。
  - 洞點（`point_src: hole`）和凸起點一樣膨脹 0.28 m，**決定不放小**（2026-12-21）：停止區（半寬 0.16 m）對洞點照樣停車（ADR-0029 §8.2「停車兩種都算」），洞點膨脹放小到 0.16～0.24 m 時，新路線擦著停止區過去，又被同一塊地墊擋下，繞三次失敗；照 0.28 m 一次就繞過（合成地圖、假鏡頭的平面地墊，mock）。要放小，得先改「停車時洞點怎麼算」，那是安全規則，要另外決定。
  - D 線的鏡頭送出服務（#297）已合併、duckd 的看路請求（A 線 #295）已合併、導航已接（上面「看路請求」），三者還沒在 Pi 上一起跑過；導航這邊只用假鏡頭（mock）測過。假鏡頭 2026-12-21 改成只看得到箱子朝向鏡頭的那一面（照實有遮蔽），也會送 `seen`。
- 還沒跟 duckd 實際接起來。

### 履帶實機測試前要注意（2026-12-12）

- **2026-12-19 實機打滑**：2026-12-19 實機量到原地轉有效約 61 %（木地板、0.5 rad/s、拆腿履帶版，三次：開迴路一次，指令 12.6 s、鏈輪估 356°、陀螺儀原始讀值 225°，套陀螺儀比例係數 0.972 後 225 × 0.972 ÷ 356 ≈ 0.614；閉迴路左轉停在 719.8°、鏈輪推算 1177.7° → 0.611；右轉 −719.6°、−1180.5° → 0.610。A 線回報、J 線核算、整合線轉述，C 線沒有另外查證；三次都是沒進 repo 的實驗腳本、沒有內迴路）。**更正**：先前寫的「約 63 %」是 225 ÷ 356，沒有套陀螺儀比例係數 0.972；原始讀值 356°／225° 不變。使用者決定移動一律用 BNO055 當航向回饋、IMU 讀不到要停車，所以「沒陀螺儀」（`gyro_z = None`）是不允許的情況，那幾格只留作對照。導航本來就是「有 `gyro_z` 時轉角用陀螺儀、距離用里程」。2026-12-19 依 ADR-0027 §2.4 改了：履帶設定檔打開 `require_gyro`（讀不到 0.3 s 送 0、3 s 任務失敗 `lost`／`cause: imu_unavailable`，本機 0.3 s 停車之外的第二層），反應表與指令改成本機轉速內迴路模型（[記錄](../../docs/validation/tracks-rate-loop-profile-2026-12-19.md)，單元測試＋單趟模擬，回座統計沒重跑）。直線打滑沒量（模擬用的是假設的 2 %）、弧線的效率算不出來（陀螺儀的實際角度沒有回報）、舵機負載與電壓下降在模擬裡沒有模型。2026-12-19 使用者決定最高速維持 0.11 m/s（整合線轉述）。
- **陀螺儀接進 duckd 之前**：落差只靠地圖禁區（落差感測器使用者決定先不加），而模擬裡沒有陀螺儀時定位誤差曾到 1.49 m（[tracks-chassis-profile-sim §4.1](../../docs/validation/tracks-chassis-profile-sim-2026-12-12.md)）。實機測試範圍要**遠離樓梯和落差，或用實體擋板**；導航建議只做短距離回充。
- **第一次回充測試裝著充電座扶手**（使用者 2026-12-13 決定，取代 12-12 的「先拆扶手」）。依據只有模擬：車寬縮窄成 269.4 mm 後，有扶手回座 160／160、沒有一趟碰扶手（[tracks-narrow-dock-sim-2026-12-13](../../docs/validation/tracks-narrow-dock-sim-2026-12-13.md)）；扶手最近 5.0 mm、V 形座餘裕約 5.5 mm 都是模擬值，**還沒有實機驗證**。履帶碰扶手時會不會卡住、車尾壓上 V 形座會不會被導正，模擬都沒有涵蓋。實機第一次要有人在旁邊看著，碰到扶手就按開關停、不要讓它自己重試；做法見[給使用者的選擇 §3「第一次回充（裝著扶手）」](../../hardware/tracks/options-2026-12-11.md)。導航用的地圖裡，充電座結構要是有扶手的版本（模擬對應 `tracks_sim` 的 `dock_arms=True`，預設）。
- 規劃中、還沒做：卡住偵測、被抱起偵測、回充「判斷接上」改成「頂住了＋充電電流」兩段，都排在陀螺儀之後（[路線圖](../../docs/roadmap.md)）。

## 移動速度的上限（2026-12-27，推算與模擬，沒有實機）

| 巡航速度（m/s） | 0.06 | 0.08 | 0.10 | 0.11 |
|---|---:|---:|---:|---:|
| 停下時離前方東西，反應 0.8 秒（cm） | 14.6 | 12.9 | 11.1 | 10.2 |
| 停下時離前方東西，反應 1.0 秒（cm） | 13.4 | 11.3 | 9.1 | 8.0 |
| 只靠里程直走到「未定位」（m） | 4.0 | 4.2 | 4.4 | — |
| 不用降前進速度就能修的轉速（rad/s） | 0.31 | 0.21 | 0.10 | 0.05 |

- **停車**：19.6 cm −（速度 × 反應時間 ＋ 速度² ÷ 2）。幾何與減速度照 [ADR-0029 §3.1](../../docs/adr/ADR-0029-front-obstacle-stop.md)，反應時間還沒在鴨子上量過。**沒開 `--front-camera` 時，任何速度都不會因為前方有東西而停。**
- **定位**：`Localizer.predict` 從在家的不確定度直走到 `localized` 變 false。假設打滑比例不隨速度變大，沒有量過。
- **轉彎**：履帶上限 0.1195 m/s、轉向有效比例 0.61、輪距 0.2344 m。超過時 duckd 保住轉向、降前進速度。上限 0.10 是底盤設定檔留好轉向餘裕的前進指令。
- **模擬**：合成的家、mock 標籤與鏡頭，`tracks_sim.errand_study.trip`（配置 `paper`、目的地 `room`、種子 3000～3019，`err` 用 `BASE_ERR`，`nav` 加 `cruise_mps`）。0.06 與 0.10 都是 20／20 走到、去程沒有碰到東西；回座接上 16 與 17；去程時間中位數 126 與 106 秒。20 趟分不出接上率高低。
