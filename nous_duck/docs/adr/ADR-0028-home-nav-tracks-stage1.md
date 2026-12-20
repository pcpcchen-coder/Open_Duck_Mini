# ADR-0028：家中導航接上履帶鴨，第一階段只用里程＋陀螺儀

- 狀態：**草案**。方向是使用者 2026-12-19 晚上決定的（整合線轉述）：要做家中導航，例子是「讓鴨子可以移動到我兒子的房間叫他起床」，並同意 C 線先開工第一批（「今晚先開工」）。這份 ADR 是 C 線的提案，裡面的「建議」都還沒經使用者確認，待決事項列在 §6。**沒有程式上過 Pi，也沒有上過實機。**
- 日期：2026-12-19
- 相關：
  - [ADR-0001](ADR-0001-duck-role-in-nous.md)：安全判斷在鴨子本機。
  - [ADR-0002](ADR-0002-indoor-localization-and-navigation.md)：定位與導航在鴨子本機，地圖不進版控。
  - [ADR-0016](ADR-0016-navigation-core-and-sim-findings.md)：導航核心，`NavOutput` 當成 `control_source: mission` 的指令來源。
  - [ADR-0026](ADR-0026-tracks-legless-main-locomotion.md)：履帶是移動主線。
  - [ADR-0027](ADR-0027-tracks-heading-feedback.md)：航向一律用 BNO055；本機只閉轉速，導航閉角度。
  - [`robot/navigation/`](../../robot/navigation/README.md)。

## 1. 背景

整合線把家中導航分成五段：

| 段 | 內容 | 誰 | 這份 ADR |
|---|---|---|---|
| 1 | 真實地圖轉成 `.duckmap.json`（地圖不進 repo） | C 線（匯入工具，PR #251） | §2.6 |
| 2 | 實機基本功：右轉、直走距離、過門檻 | A 線，使用者要在場 | 只列出它和這份 ADR 的關係（§2.4、§2.5） |
| 3 | 導航接上鴨子：`duck_nav` 跑在 Pi 上，吃 duckd 的陀螺儀與里程，經 duckd 開車，先不靠鏡頭 | C 線（本 ADR＋執行器） | §2.1～§2.5 |
| 4 | 從固定起點開到房門口（純里程＋陀螺儀，有人看著） | 之後 | §2.4、§2.5 是它的使用條件 |
| 5 | 標籤定位、Nous 的 `go_to`、到點叫人、回充 | 之後 | 不在這份 |

目前的狀況：

- `duck_nav` 是一個 Python 函式庫：`Navigator.step(SensorFrame) → NavOutput`，20 Hz。
  - 模擬（`sim/tracks_sim`）和單元測試裡，它接的是 mock 的感測器與身體。
  - Pi 上沒有任何程式在跑它。
- duckd 已經常駐持有 BNO055（A2a，#245）。
  - 本機控制介面已經有 `drive-start`、`drive-cmd`、`drive-turn`、`drive-stop`、`drive-status`、`imu-status`。
  - 安全判斷都在 duckd／`track_core`：IMU 0.3 s 讀不到停車、陀螺儀和鏈輪對不上停車、指令期限到了照斜坡停、急停。
- 使用者 2026-12-19 的回覆（整合線轉述）：
  - 雙目鏡頭裝在鴨子頭上；
  - 鴨子會走的範圍**沒有樓梯或落差**。
- 第一階段沒有障礙偵測、沒有落差感測器、沒有保險桿（使用者 2026-12-12 決定先不加），也沒有標籤定位。

## 2. 決定（草案）

### 2.1 程序放哪：獨立服務 `duck-nav`（建議）

| | A. 獨立服務 `duck-nav`（建議） | B. duckd 裡的一個指令來源 |
|---|---|---|
| 怎麼接 | 當 duckd 本機控制介面（unix socket，`/run/duckd/duckd.sock`）的客戶端，跟控制台一樣 | duckd 裡 import `duck_nav`，在 duckd 的控制迴圈裡呼叫 `Navigator.step` |
| 導航當掉 | duckd 不受影響；車靠指令期限自己停（下面的 deadman） | 例外沒接住會拖垮 duckd（頭、表情、對話、履帶全部一起） |
| 安全判斷 | 只在 duckd／`track_core`，導航繞不過去 | 同一個行程裡，要很小心才不會繞過 |
| 依賴與更新 | numpy 等導航依賴不進 duckd；改導航不必重啟 duckd | duckd 要多一堆依賴，每次改導航都要重啟 duckd |
| 延遲 | 每拍一次 `drive-status`＋一次 `drive-cmd`，約 40 個 socket 連線／秒（目前一個連線只處理一個請求） | 沒有 IPC |
| 仲裁 | 要另外做（§2.3），現在 duckd 的開車沒有擁有者概念 | 一樣要做，但可以直接用 duckd 內部的仲裁 |
| 和 ADR-0016 的關係 | `NavOutput` 經 socket 變成 duckd 的指令；來源標記要 duckd 加（§5） | 符合 ADR-0016 原本「duckd 把 `NavOutput` 當成 `mission` 來源」的寫法 |

**建議 A。** 理由：

- 導航是新程式、改得最頻繁，和身體安全隔開最穩。
- 控制台已經證明「本機客戶端經 duckd 開車」這條路可行。
- 延遲這一點要量：Pi 上 40 個連線／秒的往返時間 A 線還沒量過。如果太慢，先請 A 線加「長連線或一次回傳多個請求」（§5 第 3 項），不改成 B。

**deadman（導航當掉時車要自己停）**：

- 現在 duckd 會在 `drive-cmd` 的 `duration` 內每一圈自己重送指令，所以實際的期限是 `duration`，不是 `track_core` 的 0.5 s。控制台送 0.5 s、每 0.15 s 送一次。
- 導航每 0.05 s 送一次，`duration` 用 **0.3 s**。行程被殺、卡住或 socket 斷掉時，最多 0.3 s 後 duckd 開始照減速斜坡（1.0 m/s²）停車；以 0.10 m/s 來說再走約 5 mm。
- 導航自己也有看門狗，遇到下面三種情況就停止送指令、送一次 `drive-stop`，再讓任務失敗：
  - `drive-status` 連續讀不到超過 0.3 s；
  - duckd 回 `estop`；
  - duckd 回 `imu_*` 錯誤。
- 執行器的閉迴路測試要涵蓋「導航被殺掉，車會停」（執行器 PR）。

### 2.2 介面：SensorFrame 從哪來、NavOutput 怎麼送出去

每拍（20 Hz）先讀 `drive-status`，組成 `SensorFrame`：

| `SensorFrame` 欄位 | 來源（duckd `drive-status`） | 備註 |
|---|---|---|
| `t`、`dt` | 本機 `time.monotonic()` | Pi 上 duckd 和導航共用同一個單調時鐘 |
| `gyro_z` | 兩次讀到的 `heading.yaw_deg`（累積、不包）之差 ÷ 兩次讀值時間之差；讀值時間 ＝ `heading.t`（2026-12-19 起 duckd 有這個欄位，是陀螺儀實際取樣時間；舊版 duckd 沒有時用「收到回覆的時間 − `heading.age_s`」） | 這就是 ADR-0027 §2.4 E 的「這個 frame 期間的平均轉速」，已套比例係數、扣零偏。`heading.ok` 是 false、`age_s` 超過 0.3 s，或讀不到 `drive-status` 時給 None，`require_gyro` 會讓導航停（ADR-0027 第二層）。不用 `heading.rate_avg`：它是 duckd 一個控制週期（0.05 s）的平均，和導航的 frame 對不齊 |
| `applied_cmd` | `applied.vx`、`applied.yaw` → `(vx, 0, yaw)` | ADR-0027 §2.4 D 的定義：斜坡、讓路之後真的送出去的車身指令 |
| `stepping` | `not drive.stopped` | 這是指令端的斜坡值，不是量到的。2026-12-19 起 duckd 另外有量到的 `measured.moving`（驅動舵機速度回讀；null＝讀值太舊或讀不到，不能當成沒在動），卡住偵測請改用它（§5 第 4 項；導航端還沒改） |
| `charging` | None | 第一階段不回充 |
| `fallen`、`lifted` | False | 履帶車沒有跌倒偵測；被抱起要靠 IMU（之後） |
| `tags` | 空清單 | 第一階段不靠鏡頭 |
| `obstacles`、`obstacles_valid` | 空、False | 沒有障礙偵測（§2.5） |

**沒用到、但有的東西**：

- `drive-status.odometry` 有累積的 `distance_m`、`left_m`、`right_m`、`theta_rad`。
- 導航現在的做法是 `applied_cmd` 經反應表推速度，和模擬一致。
- 改成直接用鏈輪里程的增量會更準，但要先看段 2 的直走距離實測。第一階段先不改，列為待辦。

**NavOutput → duckd**：

- 任務開始：送 `drive-start`。
  - 失敗就照實回報原因（`imu_unavailable`、`imu_bias_not_ready` 等），任務不開始。
- 每拍送 `drive-cmd {vx: out.vx, vy: 0, yaw: out.yaw_rate, duration: 0.3}`。
  - `yaw` 是**車身真的轉速**（rad/s，逆時針為正），由 duckd 的內迴路追。
  - `vy` 一律 0，因為履帶沒有側移。
  - 導航停著（輸出 0）時照樣送 0，保持 ready。
  - duckd 在 ready 狀態停超過 10 s 會關扭力；這時要再送一次 `drive-start` 才能出發。
- 任務結束、失敗或取消：送 `drive-stop`。
- 頭部目標（`out.head`）第一階段**不接**。

### 2.3 和控制台同時開車的仲裁；誰可以啟動任務

**現況**：

- duckd 的開車指令沒有擁有者，也沒有租約，最後一筆 `drive-cmd` 生效。
- 任何客戶端都能送 `drive-turn` 蓋掉別人，也都能送 `drive-stop`。
- `status.control_source` 在履帶這條路上沒有實作。

**建議規則：人（控制台）優先，導航讓。**

1. **第一階段，不改 duckd**：
   - 導航每拍比對 `drive-status` 的 `vx_requested`（原本要的 vx），和自己上一拍送出的值；duckd 有 `yaw_requested` 欄位時也比轉速（A 線 #255 已加），沒有就只比 vx。有別人的「轉到角度」在跑也算。
   - **不比 `last.cmd`**：真 duckd 的 `last.cmd` 是 track_core 這一圈的輸出（vx 讓路後、轉速內迴路補過打滑；有效比例 0.61 時轉速約是要求的 1.6 倍），只要在轉就對不上。2026-12-19 J 線發現第一版這樣比，會讓任務開車兩三拍就自己取消；已改掉並加回歸測試。
   - 限制：沒有 `yaw_requested` 之前，**只偵測得到改變 vx 的操作者**；只改轉速、vx 剛好一樣的搶車（例如純原地轉）偵測不到。正式解法仍是 §5 第 1 項。
   - 連續 2 拍對不上，就當成「有別人在開車」：導航停止送指令（不送 `drive-stop`，以免把人的操作也停掉），任務以 `cancelled` 結束，`data.cause` 填 `console_override`。
   - 這只是偵測，不能防止兩邊同一拍都寫入。
2. **正式做法（請 A 線加，§5 第 1 項）**：
   - `drive-cmd`／`drive-turn` 帶上來源，至少分成「操作者（控制台、指令列）」和「任務（導航）」。
   - duckd 照優先序決定誰贏：操作者高於任務，搶走後任務的指令回 `reason: preempted`。
   - `drive-status` 回報目前的擁有者與剩餘時間。
   - 控制台的「操控」頁顯示「導航任務進行中」，並提供停止按鈕（J 線）。
3. **A 線的實作（2026-12-19，PR #258；規則使用者 2026-12-20 已確認，見 §6 第 2 項）**：
   - `drive-start`／`drive-cmd`／`drive-turn`／`drive-stop` 加 `source`：`"operator"` 或 `"mission"`。**沒帶當 `operator`**：現有的客戶端（控制台、`duckd-ctl`）都是人在操作，不改就維持原本的行為；導航一定要帶 `"mission"`。
   - 擁有權（租約）：送出的一方擁有到指令期限後再加 0.5 s；`drive-turn` 進行中一直屬於發起的來源（心跳續租）。
   - 低優先碰到高優先擁有者：`drive-cmd`、`drive-turn`、`drive-stop` 都回 `{ok: false, reason: "preempted", owner}`，**沒有效果**。導航結束任務送的 `drive-stop` 不會停掉人的操作。
   - 高優先接手低優先：低優先的轉向以 `preempted` 結束（`turn.result`），車身指令直接被新指令取代。人的擁有權到期後導航可以再取得，但照上面第 1 點，導航收到 `preempted` 就該讓任務以 `cancelled` 結束，不自己搶回來。
   - 人的 `drive-stop` 一律有效；緊急停止不看來源。
   - `drive-start` 在已經 `ready` 時回 `{ok: true, already: true}`（以前回錯誤）。
   - `drive-status` 加 `owner {source, since_s, until_s, turn_id, hold}`（沒有擁有者是 null）、`preempted_count`、`last_preempted`。
   - **人停車後的保留期（2026-12-20 補，修「人按停止後導航重送 `drive-start` 就能繼續開」的洞）**：
     - 人的 `drive-stop` 之後，擁有權留在人身上 `STOP_HOLD_S = 3 s`（`owner.hold = "stop"`）。從按停止那一刻算，停穩關扭力時從關扭力那一刻重算。
     - 這段時間導航的 `drive-start`、`drive-cmd`、`drive-turn` 都回 `preempted`，沒有效果，車維持 off。導航收尾送的 `drive-stop` 照樣回成功，不動保留期。
     - `drive-start` 也帶 `source`、檢查擁有權：人在開車時，導航的 `drive-start` 回 `preempted`。
     - 對 `drive-cmd`、`drive-turn`，擁有權先於 `ready` 檢查，所以車已經 off 時導航看到的是 `preempted`，不只是 `not_ready`。
     - 為什麼 3 s：導航遇到錯誤通常 1 s 內重試，3 s 讓「重送 start」一定撞到 `preempted`。人自己的指令不受保留期影響。
     - 這只是 duckd 本機的保底：導航收到 `preempted` 要結束任務（上面第 1 點），不是等保留期過了再開。
     - 導航自己的 `drive-stop` 不留保留期。緊急停止照舊，不看來源。
     - `drive-status` 加 `last_stop {source, why, t}`：上一次 `drive-stop` 或緊急停止是誰、為什麼，緊急停止的 `source` 是 null。安全條件停車照舊看 `torque_off.why` 與 `fault`。
     - 驗證層級：duckd 單元測試（mock）；沒有上機。假 duckd 的仲裁（同樣規則的另一份實作、含保留期）已做（J 線 #264，`servo_console/drive_owner.py`），兩份由 servo_console 的比對測試對齊。
4. **導航這邊（C 線，2026-12-20）**：
   - `drive-start`／`drive-cmd`／`drive-stop` 都帶 `source: "mission"`；導航不用 `drive-turn`，所以不會有自己的轉向被 `preempted`。
   - 自己的 `drive-cmd` 回覆帶 `owner.source == "mission"`，就認定 duckd 有仲裁，之後以它為準：任何一筆回 `preempted`，或 `drive-status` 的 `owner` 是別的來源 → 停止送指令、任務 `cancelled`，`cause: operator_preempted`；不重試、不搶回來、不送 `drive-stop`。
   - 任務結束送的 `drive-stop` 被回 `preempted` 是預期的（人在開車，duckd 不讓導航停掉人的操作），照實記下，不改任務結果。`drive-start` 回 `already: true` 當成功。
   - 舊版 duckd（`owner` 一直是 null 或沒有這個欄位）：保留第 1 點的偵測當後備（`console_override`）。
   - 外部停止：人的 `drive-stop` 在 #263 之前會把擁有權清成 null（#263 之後留 3 s 保留期，過了一樣是 null）、狀態 ready → stopping → off，只看 `owner` 抓不到；若導航照舊「off 就重新 start」，人按了停止，鴨子停一兩秒後會自己再走（2026-12-20 整合線審 #262 發現）。所以：送出過指令之後看到 `state` 變成 `stopping`／`off`（不是自己送的停止），一律當外部停止（人按停、安全條件、匯流排被借走），任務 `cancelled`，`cause: stopped_externally`，不再 `drive-start`、不送指令。任務進行中每拍都在送指令，duckd 的 10 s 閒置關扭力不會發生；重新 start 只在任務一開始、還沒送出過指令時做（等零偏）。
   - `drive-start` 回 `preempted`（duckd 端 A 線 #263 已做：人的停止之後保留 3 s 擁有權、人擁有時 mission 的 start 回 preempted，見第 3 點）也當 `operator_preempted`。兩邊各自擋，不互相依賴。
   - 有仲裁的 duckd 上，人按停止時保留期內 `drive-status` 的 `owner` 是 operator（`hold: "stop"`），執行器先看到擁有者，cause 是 `operator_preempted`；沒有仲裁時靠上面的外部停止判斷（`stopped_externally`）。兩種之後都不再送任何指令。
   - 驗證層級：單元測試＋假 duckd（mock）。J 線 #264 之後直接對假 duckd 的仲裁跑整趟（人搶車、人按停止後不再起步、保留期內開新任務 `drive-start` 被擋、保留期過了可以開）；舊版 duckd 的後備路徑用測試裡拿掉仲裁的 `LegacyRig`（mock）。沒有上過實機，也沒有和真的 `duck-nav` 在 Pi 上一起跑過。

**誰可以啟動任務**：

- 第一階段只能從**本機**啟動：Pi 上的指令列，例如 `duck-nav go <place>`，或之後控制台的按鈕。
- Nous 的 `go_to` 先不開放：鴨子收到 duck-link 的 `go_to` 一律拒絕，等段 5 再開。

### 2.4 起點約定與誤差累積

**沒有標籤時位置從哪來**：

- 地圖裡有一個起點地點 `start`（匯入工具的設定檔 `start`），位置在地上用膠帶做記號，並標出面朝的方向。
- 使用者把鴨子擺在記號上，再啟動任務。
- 導航用 `Localizer.set_pose(start, sigma_xy 0.02 m, sigma_yaw 0.05 rad)` 當起始位姿。
- 指令列也可以直接給 `--pose x,y,yaw`，給人工指定的起始姿態用。
- 第一階段**每個任務都從起點出發**。任務結束後鴨子停在終點，下一個任務要把鴨子擺回起點（或再給一次 `--pose`）。

**誤差怎麼累積**（這些都是估計，不是量測）：

- **航向**：陀螺儀扣過零偏之後剩下的漂移。A 線的實驗在靜止時只有 −0.00034 rad/s，一分鐘約 1.2°；行進中扣零偏之後剩多少沒量過。比例係數 0.972 是量過的（ADR-0027）。
- **距離**：鏈輪推的前進距離，誤差來自縱向打滑。模擬假設 2 % ± 1 %，沒量過，段 2 的直走距離會量。
  - 2026-12-11 的模擬裡，「鏈輪＋陀螺儀」走 4 m 的終點差是 0.11～0.12 m。
- **航向誤差放大成橫向誤差**：偏 2° 走 5 m 會橫向偏約 0.17 m。這個量和門寬（通常 0.7～0.8 m）比起來不能忽略。

**什麼情況要自己停**（第一階段的「純里程模式」）：

- 導航原本的「不確定度偏高就停下來轉頭找標籤」（`soft_pos_sigma`、`scan_*`）在沒有標籤時沒有意義，只會讓鴨子原地打轉。純里程模式下關掉這個掃描。
- 改成兩個硬限制，任一個超過就停車、任務失敗（`reason: lost`，`data.cause: dead_reckoning_limit`）：
  - **離起點累積走了多遠**：建議 8 m（待決，§6）；
  - **位置不確定度**：`pos_sigma` 超過 0.30 m（沿用現有的「未定位」門檻）。
- 定位的過程雜訊 `vel_frac` 現在沿用雙足的 0.35（雙足的里程很差）。純里程模式下先改成 **0.05**（縱向打滑假設 2 % 的兩倍多），段 2 量到直走距離誤差後再改。這個值只影響「什麼時候判定走不下去」，不影響車怎麼開。
- **實際上先碰到的是不確定度上限，不是距離上限。** 下表是用 `Localizer` 算的（C 線 2026-12-19；直線 0.10 m/s、有陀螺儀、沒有標籤；只是濾波器自己的估計，不是實測）。起點擺放的航向誤差影響最大：偏 3° 走 5 m 就橫向偏約 0.26 m。所以起點記號要能把方向擺準（例如沿著地上的直線或靠著治具擺）。

  | `vel_frac` | 起點航向 sigma | `pos_sigma` 到 0.30 m 時走了多遠 |
  |---|---|---|
  | 0.35（雙足現值） | 0.05 rad（約 3°） | 約 2.8 m（約 1.0 m 時已超過 0.16 m 的「停下找標籤」門檻） |
  | 0.05 | 0.05 rad | 約 4.4 m |
  | 0.05 | 0.02 rad（約 1.1°） | 約 5.7 m |

  - 所以第一階段一趟大約只能走 4～6 m（直線估計；有轉彎時航向不確定度長得更快）。
  - 從起點到目的地太遠，就要等段 5 的標籤定位；或在地圖上多設幾個起點，由人把鴨子擺過去。
  - 8 m 的距離上限只是第二道保險。
- 這些在執行器 PR 裡做成 `NavConfig` 的選項（例如 `dead_reckoning: true`）。雙足和模擬的預設行為不變。

### 2.5 第一階段的使用條件

沒有障礙偵測、落差感測器、保險桿，也沒有標籤，所以第一階段（段 3、4）只在下面的條件下使用：

1. **有人看著**，手邊有停車手段：
   - 控制台的停止或急停；
   - `duckd-ctl estop`；
   - 實體切電開關（ADR-0026）。
2. **路上淨空**：路徑上沒有東西，門是開著的。導航看不到門板，也看不到障礙。
3. **速度上限**：沿用設定檔，前進 0.10 m/s、原地轉 0.572 rad/s。第一次跑要不要再降，待決（§6）。
4. **活動範圍沒有樓梯或落差**：使用者 2026-12-19 說沒有。地圖照格式寫 `"no_stairs": true`。
   - 地圖上沒掃到的區域，匯入時預設當禁區。
5. **門檻**：段 2 驗證過門檻之前，路徑不要經過有門檻的門；或由使用者在地圖設定檔把那扇門標成禁區。
6. **共用電源**：Pi 和舵機還共用電源，每次落地都監控電壓與 throttled（既有規則）。

### 2.6 真實地圖放哪

| 哪裡 | 路徑 | 說明 |
|---|---|---|
| Mac | `~/NousDuckPrivate/maps/` | 整合線已建好空資料夾，在 repo 外。放掃地機原始檔 `duck_space.json`、匯入設定檔、輸出的 `.duckmap.json` |
| Pi | `~/duck/nav/maps/`（權限 0700，建議） | 由使用者或 A 線用 scp 手動複製過去。部署腳本**不能**清掉這個目錄（部署時要排除它） |
| repo | **永不進** | repo 裡只有合成的 fixture（`synthetic: true`） |

- 房間 ID 用代號（例如 `room_03`）。代號和真名的對照只存在 Nous 本機，不進 repo、commit、PR、共用筆記。
- 哪個代號是「兒子的房間」，由使用者指定。

**真實地圖核對（2026-12-20，C 線和使用者一題一題對；只寫結論，數值與對照只在 `~/NousDuckPrivate/maps/`）**：

- 第 1 版真實地圖已轉好，在 Mac 本機（不在 repo、Pi 上還沒有）。
- 使用者確認了：方向（不用翻）、房間代號對照與兒子的房間、起點（鴨子充電座前；圖上原本的充電座是掃地機的）、目的地（房間用門口內側，客廳用鴨子充電座前）、門（標準室內門、平常開著，淨寬沒量）、沒掃到的區域（只有 1 塊，是家具，照禁區處理）。
- 起點到每個目的地都規劃得出路徑（規劃半徑 0.22 m）。
- **但只靠航位推算不夠**：用假 duckd 在這張地圖上模擬（`vel_frac` 0.05，mock），三個門口任務都在走到一半時被「位置不確定度 0.30 m」擋下，和 §2.4 的表一致；距離上限不是瓶頸。
- 使用者決定：先上機在客廳跑一趟 3～4 m 的短任務，量實際的位置誤差，再用量到的數字重估 `vel_frac`、能不能一趟到房間（不夠就等段 5 的標籤，或多設起點）。每一步實機仍要使用者在 A 線當場同意。

## 3. 後果

- 新增一個 Pi 上的服務 `duck-nav`：程式放 `~/duck/nav/`，systemd 單元設 `After=duckd.service`。
  - 部署是 A 線的事，第一階段先由使用者在 SSH 下手動啟動。
- `duck_nav` 多一個「純里程模式」與 duckd 客戶端（執行器 PR）。
  - 閉迴路測試用 `servo_console/fake_duckd.py`，裡面跑的是真的 `track_core`，但它是 mock，驗證層級照實寫。
- 段 4 的實機測試要等三件事：A 線段 2 的實機基本功、本 ADR 的待決事項，以及使用者在場。

## 4. 不做的事（第一階段）

- 不用鏡頭、不認標籤、不做障礙偵測。
- 不接 Nous 的 `go_to`。
- 不回充。
- 不改 duck-link schema。
- 不改 duckd：要改的地方列成 §5，請 A 線做。
- 頭部不跟著導航動。

## 5. 請 A 線（duckd）、J 線（控制台）加的東西

C 線不自己改。整合線轉達。

| # | 誰 | 什麼 | 為什麼 | 急不急 |
|---|---|---|---|---|
| 1 | A 線 | 開車指令帶來源與優先序（操作者 > 任務），被搶走時回 `reason: preempted`；`drive-status` 回報擁有者與剩餘時間。**A 線已做（§2.3 第 3 點，PR #258；規則使用者 2026-12-20 已確認）**；人停車後的 3 s 保留期與 `drive-start` 檢查擁有權（A 線 #263）。驗證層級：duckd 單元測試（mock）；假 duckd 的仲裁已做（J 線 #264）；導航（C 線）已送 `source: "mission"` 並處理 `preempted`（§2.3 第 4 點；單元測試＋假 duckd，沒上實機）；控制台（J 線）已顯示 `owner`（J 線 #264，本機預覽） | §2.3：現在最後一筆生效，導航和控制台會互搶 | 段 4 實機前要有；在那之前用 §2.3 第 1 點的偵測代替 |
| 2 | A 線 | `heading` 加讀值時間戳 `t`（duckd 的 `time.monotonic()`）。**已完成（A 線 #255，2026-12-19 合併）**；執行器有就用（#260） | 現在用「收到回覆的時間 − `age_s`」推算，會多一點誤差 | 可以晚點 |
| 3 | A 線 | 量 Pi 上 40 個 socket 連線／秒的往返時間；太慢就加長連線，或一次查詢多個指令 | §2.1 選 A 的代價 | 段 4 前量 |
| 4 | A 線 | `drive-status` 加量到的「有在動」（驅動舵機速度回讀），和 `drive.stopped`（指令端）分開。**已完成（A 線 #255 的 `measured`，2026-12-19 合併）**；執行器有就用（#260） | `stepping` 現在是指令端的值，卡住偵測要用量到的值 | 可以晚點 |
| 5 | A 線 | 部署 `duck-nav`：`~/duck/nav/`、systemd 單元、地圖目錄 0700，部署時不清掉地圖。**部署腳本已完成（A 線 #259 的 `deploy/pi4/deploy_nav.sh`，已合併）；實際部署等使用者同意** | §2.6、§3 | 段 4 前 |
| 6 | J 線 | `fake_duckd` 補上真 duckd 有、它沒有的欄位（`odometry`、`last`、`limits`），`imu-status` 的形狀和真的一致。**已完成（J 線 #257，已合併）**：另有 `ids`、`torque_off`，標 `mock: true`；`last.cmd` 和真的一樣是 track_core 的輸出 | 閉迴路測試才能代表真的 duckd | 已完成 |
| 7 | J 線 | 控制台顯示「導航任務進行中」與停止按鈕（依第 1 項）。**已完成（J 線 #264）**。驗證層級：單元測試＋假 duckd（mock）＋本機預覽；沒上實機 | §2.3 | 第 1 項之後 |

## 6. 待決（要使用者決定）

1. **§2.1 選 A（獨立服務）還是 B（duckd 裡）**。C 線建議 A。
2. **§2.3 的仲裁規則**：人（控制台）優先、導航讓。**已決定：使用者 2026-12-20 確認**（實作在 A 線 #258）。
3. **純里程模式的上限**：不確定度 0.30 m（照上表，一趟約 4～6 m），加上距離 8 m 當第二道保險。超過就停、任務失敗。0.30 m 和門寬相比夠不夠，要看段 2 的實測。使用者 2026-12-20 選距離上限放寬到 10 m（執行時 `--max-distance 10`）；不確定度上限不放寬，先實測誤差（§2.6）。
4. **起點**：**已決定（使用者 2026-12-20）**：鴨子充電座前、背對充電座；位置只在本機設定檔。
5. **第一次實機跑的速度**：照設定檔前進 0.10 m/s，還是先降（例如 0.06）。
6. **哪個房間代號是「兒子的房間」**，以及目的地放在房門口還是房內。**已決定（使用者 2026-12-20）**：代號已指定（對照只在本機）；目的地用門口內側。
7. 第一階段是不是 **SSH 下手動啟動**就好，還是要控制台按鈕。

## 7. 驗證層級

這份 ADR 是設計，**沒有程式、沒有實機**。

- 介面欄位是讀 2026-12-19 v2（e58f780）的 duckd 與 `fake_duckd` 原始碼整理的，沒有在 Pi 上呼叫過。
- 誤差數字是估計與模擬，出處寫在各段。
