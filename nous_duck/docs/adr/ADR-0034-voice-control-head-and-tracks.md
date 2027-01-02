# ADR-0034：用語音操作鴨子（轉頭、短距離移動、其他動作）——現況、原因與修法

- 狀態：**草案（分析，未實作）**。使用者 2026-12-24 的決定在 §6；協定在 #330，批 1 在 AIOS #173。B 線 2026-12-24 起草，給整合線與使用者審。§6 的待決題要使用者決定；§4.2 的移動介面要和 A 線對過。**沒有改任何程式**；附帶的重現測試只對 mock 鴨子。
- 實機進度：2026-12-25 使用者在 duckd `096e19cd` 上用說的試轉頭與換表情，回報「都正常」（口頭回報，沒有逐句列出說法，也沒有量角度；用說的移動沒有試）。見[驗證紀錄](../validation/voice-look-and-dock-plug-2026-12-25.md)。
- 實機進度（移動）：2026-12-25 更新 duck-voice 後，用說的往前 10～20 公分、右轉 90° 走完，「往前 30 公分」中途喊停停下，見[驗證紀錄](../validation/voice-move-first-2026-12-25.md)。後退、左轉沒有試。同日使用者把移動的出發電壓門檻從 7.8 V 改成 7.2 V。
- 修訂（2026-12-27）：使用者要求搖桿、語音、導航的移動速度可以分開設。直行速度不再固定 0.06 m/s：0.06 是預設，duckd 夾在 0.03～0.11（[盤點與停車推算](../validation/track-speed-limits-2026-12-27.md)）。前進 0.5 m、後退 0.2 m、原地轉 180° 的上限與轉向速度沒有變。
- 修訂（2027-01-01）：使用者要求每次的上限可以在設定頁調，見 §8。預設值不變。
- 日期：2026-12-24
- 編號：v2 最後是 ADR-0032，O 線 #326 用 0033，這份用 0034。
- 起因（使用者 2026-12-24 原話）：
  - 「所有鴨子能動的都要能用語音控制，我記得之前有做，但是請幫我重看一次，我要一個可用的版本，讓我佈署上RPI。就是，讓我可以用語音對話，操作鴨子。例如: 向右看，向左看，往前移動10cm這類。現在我請鴨子做(轉頭/往左右看)，都不容易成功(有成功過，但是要換幾種不同說法)」
  - 「轉頭失敗....有時候鴨子會說他沒有頭...有時候說好但沒轉...」
- 相關：
  - [ADR-0001](ADR-0001-duck-role-in-nous.md)：安全判斷在鴨子本機。
  - [ADR-0014](ADR-0014-duckd-head-direct-and-single-process.md)：頭直接控制、接手視窗、限速。
  - [ADR-0026](ADR-0026-tracks-legless-main-locomotion.md)：拆腿版。
  - [ADR-0028](ADR-0028-home-nav-tracks-stage1.md)：履帶第一階段。
  - [ADR-0031](ADR-0031-awake-head-up.md)：醒著時段與休息時段。
  - [ADR-0032](ADR-0032-voice-go-to-attended.md)：在場檢查、停止句、任務心跳。
  - 使用者 2026-12-19 的決定：移動一律用 BNO055 回饋。
  - 舵機 11、21 已固定，任何設計都不對它們送轉動命令（拆腿版 10、11、20、21 已由 `HeadOnlyBus` 鎖成只能讀、只能關扭力，`duckd/head_real.py:63-119`）。

讀的版本：Open_Duck_Mini `v2` d30574d、AIOS `main` b11baae、使用者開發實例 `~/AIOS-duck-link` 的 d29e215。行號照這幾個版本。

## 1. 現況（先講使用者正在用的版本）

### 1.1 使用者連的開發實例

- 埠 8791 的 Nous 跑的是 `~/AIOS-duck-link` 的本機分支 `local/duck-run-main-165`，HEAD 是 d29e215（2026-12-05），等於 AIOS main #166 加 #165。
- 它**不含** #167～#171：
  - #168 網路搜尋照片；
  - #169 用說的叫鴨子出發、只給鴨子終端的工具；
  - #170 任務結果播報；
  - #171 undock_failed。
- B 線只看了它的 git 狀態，**沒有讀它的資料、trace 或環境變數**，所以它開了哪些旗標，從這裡看不到。

**和「轉頭」有關的部分，d29e215 和 main b11baae 完全一樣**。下面這些在兩版間都沒改：
- `app.duck.look` 的定義與說明；
- `DUCK_RULE`（`server/realtime.ts`）；
- `lookReadback`（`server/duck/exec.ts`）；
- 送出前的能力檢查（`runDuckCommand`）；
- 拒絕的說法（`DUCK_REJECT_TEXT`）。

兩版的差異只在 go_to 那批工具、`ToolDefinition.pages`、任務播報、照片搜尋。所以 §2 的兩種症狀，**在兩版都會發生**，更新到 main 不會自己修好。

### 1.2 模型現在拿得到哪些鴨子工具

條件是 `NOUS_DUCK=on`，加上 `NOUS_AIL` 開著且 `NOUS_AIL_SERVICES` 含 `duck`。

- **預設開給模型**（`DUCK_STAGE1_TOOLS`，`adapters/duck.ts:52`）：`status`、`stop`、`look`、`gesture`、`express`、`track`、`settings_get`、`settings_change`。
- **只給鴨子終端開始的通話**（#169 起，d29e215 沒有）：`mission_status`、`go_to`、`return_home`、`cancel_mission`。
- **定義了但關著**：`walk`、`antennas`、`where`、`places`、`find_person`、`follow_me`、`wait_here`。
- 沒找到任何依夜間或休息時段把鴨子工具拿掉的程式。夜間模式只在說明多一句語氣規則。

### 1.3 轉頭現在怎麼走

1. 使用者說「向右看」，模型要自己呼叫 `app.duck.look`。
   - 參數是**絕對弧度**（`head_yaw` 正＝往左），範圍 ±1.6（`adapters/duck.ts:113-125`）。
   - `DUCK_RULE` 只寫了「看左邊或右邊…角度是弧度、正的 head_yaw 是往左」，也寫「有具名動作就優先用 gesture」（`realtime.ts:338`）。
   - 「向右看」「看右邊」「轉頭」這些說法，在 server、shared、tests 都沒有出現。
2. Nous 送出前先看 capability `head`：`unsupported` 就不送，回「鴨子回報目前沒有這項能力（硬體沒裝或還沒驗證），沒有送出（head）」（`exec.ts:133-144`、`text.ts:10`）。
3. duckd 依序檢查（`core.py:570-580`、`arbiter.py:177-206`）：
   - 休息時段而且不是本機喚醒開始的對話：回 `unsupported`／「head is not engaged (rest period: not a local wake)」。
   - 頭正在放回：回 `unsupported`。
   - 頭沒接手：回 `unsupported`。
   - 急停、跌倒、租約、手把、過熱或低電壓：回各自的原因。
   - 都通過才夾限：先夾到範圍（`head_yaw` ±45°），再夾到「**接手位置 ±`head.window_deg`**」（預設 15°，Pi 上記錄過 15、35、45）；限速 30°/s。
4. 到位後停 `max(ttl, 到位時間＋3 s)`，然後交還給 presence 的頭部編排，頭會回到對話姿勢或東張西望（`core.py:651-652`、`LOOK_HOLD_S = 3.0`）。
5. Nous 在 `min(4 s, duration_s＋1 s)` 內讀回：
   - 每軸誤差 ≤ 0.06 rad，回 `confirmed`＋「頭已經轉到位」；
   - 有往目標走，回 `confirmed`＋`reached:false`＋「頭已經開始轉，還沒到位」；
   - 其他情況回 `unconfirmed`。

### 1.4 移動現在怎麼走

- **duck-link `walk` 一律拒絕**：duckd 啟動時固定 `walk_supported=False`（`__main__.py:93`）。capability `walk` 在拆腿版是「track drive: local control only (duckd-ctl drive-*), not verified on hardware」（`core.py:329-330`）。Nous 的 `walk` 也是關著的。
- **履帶開車只有本機 UNIX socket**：`drive-start`、`drive-cmd`、`drive-stop`、`drive-status`、`drive-turn`（`localctl.py:174-205`）。
  - `TrackDrive.turn` 會呼叫 `TrackCore.turn_to`，用 BNO055 航向回饋（`tracks.py:315-347`、`__main__.py:192-199`）。
  - **沒有依公分前進的函式**，只有里程 `odometry.distance_m` 的回報。
- 結論：「往前移動 10 cm」目前**沒有任何一段做過**。只有 `go_to`／`return_home` 間接會動車，而且要啟動時給導航地圖。

## 2. 兩種症狀對到的原因（依可能性排序）

### 2.1 「鴨子說他沒有頭」

| # | 原因 | 怎麼會發生 | 證據 | 重現 |
|---|---|---|---|---|
| 1 | **頭停放或沒接手時，capability `head` 報成 `unsupported`，Nous 回模型「沒有這項能力（硬體沒裝或還沒驗證）」** | 對話剛開始，頭的自動接手還沒完成、state 還沒更新；或 `features.head_auto_engage` 關著（預設關，Pi 上開關過好幾次），頭根本不會接手。停放時 duckd 寫的原因其實是「re-engages on conversation」，但這句沒進到給模型的字 | `core.py:335-341`、`exec.ts:133-144`、`text.ts:10` | **有**：`tests/duck-look-repro.test.ts` 第 1 項 |
| 2 | **休息時段（23:00～06:00，Pi 沒對時也算）而且不是對鴨子喚醒開始的對話，duckd 回 `unsupported`** | 從 Mac 主視窗、或沒用鴨子喚醒詞開始的對話；Pi 時間沒對 | `core.py:575-578`、`awake.py:86-91`；`DUCK_REJECT_TEXT.unsupported`「鴨子沒有這項能力（硬體沒裝或還沒驗證）」 | **有**（Nous 這一半）：第 2 項 |
| 3 | 規則字面讓模型自己推論 | `INTEGRATION_RULE`「沒有出現在工具清單上的 App 功能就是目前不能用」；`unsupported` 的中文就是「沒有這項能力」 | `realtime.ts:340-341` | 推測（要看通話紀錄才能確認） |
| 4 | 那通對話根本沒有鴨子工具 | `NOUS_AIL_SERVICES` 沒含 `duck`，或 duck-link 斷線（斷線時回「鴨子沒有連線」） | `integrations/index.ts:130-135` | 推測；要看開發實例的旗標 |

### 2.2 「說好但沒轉」

| # | 原因 | 證據 | 重現 |
|---|---|---|---|
| 1 | **轉到了，3 秒後被 presence 拉回**：工具結果是「頭已經轉到位」，但使用者看到的是轉一下又回來，覺得沒聽話 | `core.py:651-652`、`LOOK_HOLD_S`；presence 接手在 `core.py:2368-2391` | 推測：mock 沒有頭部編排，重現不了；duckd 的單元測試可以 |
| 2 | **被接手視窗夾到很小**：要 −40° 只轉了 −15°（視窗 15° 時），工具仍是 `confirmed`＋「頭已經轉到位」，夾到多少只在 `applied`／`clamped` | `arbiter.py:158-166`；`exec.ts:178,190` 只加一句「數值超出…已夾限」 | **有**：第 3 項 |
| 3 | **ttl 比轉完需要的時間短，頭停在半路**：Nous 送的 `ttl_ms = duration_s×1000＋1000`（`duration_s` 預設 1，所以是 2 s）；duckd 在 ttl 到時把目標設成當下位置（`arbiter.py:387-391`）。從 +45° 轉到 −45° 要 3 s，會停在中間 | `adapters/duck.ts:654-655`、`arbiter.py:204` | 推測（數字是算的）；duckd 單元測試可以重現 |
| 4 | **讀回時還沒到位**：回 `confirmed`＋「頭已經開始轉，還沒到位」，模型照樣說好 | `exec.ts:251-255` | **有**：第 4 項 |
| 5 | **模型沒呼叫工具就說好**：api_key 路徑的 `DUCK_RULE` 沒有「結果回來前不能說好」這一句；live 路徑有（`realtime.ts:466-469`） | — | 推測；要看通話紀錄 |
| 6 | 弧度換算錯：「向右看」要給負值，模型給錯號或給度數。度數超過 ±1.6 會被 schema 擋下，回「參數不正確」 | `adapters/duck.ts:120`、`dispatcher.ts:103-104` | 第 5 項只固定介面現況；錯號要看紀錄 |

**補充（2026-12-24 做批 1 時發現，初稿漏掉）：7. 走具名動作時，2 秒後就自動回正。** 內建的 `look_left`／`look_right`／`look_up`／`look_down` 都是「轉過去、停 2.0 秒、回正」（`duck_settings/moves.py` 的 `_pose`），而 Nous 的規則與 `gesture` 說明都叫模型**優先**用它們。所以「看右邊」走這條路時一定是轉了就回來。這是讀程式確認的行為；使用者那幾次走的是哪一條，仍是推測。它和第 1 項同樣可能是主因。

「要換幾種說法才成功」最可能是 2.1-1、2.1-2、2.2-1、2.2-2 的組合：
- 第一次說時頭還沒接手，或在休息時段，所以失敗；
- 換說法時頭已經接手了，所以成功；
- 或者成功了，但 3 秒後轉回來。

## 3. 能力對照表

驗證層級：**實機**＝在 Pi 上量過；**單元**＝有單元測試；**mock**＝只對假鴨子；**無**。

| 能力 | duckd | duck-link | Nous 工具 | 開給模型 | 驗證到哪 | 建議 |
|---|---|---|---|---|---|---|
| 頭四軸（`look`） | 有（直接控制，視窗＋限速） | `look`（絕對弧度） | `app.duck.look` | 是 | duckd 實機（11-26 方向確認）；Nous mock | 加方向介面（§4.1） |
| 內建動作（`nod`、`shake`、`tilt`、`look_around`） | 有，實機驗證 | `gesture` | `app.duck.gesture` | 是 | 實機（動作庫 `verification`） | 留 |
| 具名動作（`look_left` ±40°、`look_right`、`look_up`、`look_down`、`look_front` 等） | 有 | `gesture`＋`hello.moves` | 同上，說明裡列說法 | 是，但**只有頭接手了或 `head_auto_engage` 開著才列**（`core.py:383-392`） | 設定頁實機；Nous mock | 停 2 秒就回正，所以單純的方向改走 `look`（§4.1 第 8 點） |
| 眼睛表情 | 有（`--eyes-hw` 部署） | `express` | `app.duck.express` | 是 | 看執行時的 capability `eyes`；程式確認不了螢幕有沒有裝 | 留 |
| 音效 | 本機表情音效（ADR-0024）；Nous 不能點播 | `sound` 一律 `unsupported` | 沒有 | 否 | — | 不開（沒有實作） |
| 天線 | 沒裝 | `antennas` 一律 `unsupported` | `app.duck.antennas` | 否 | — | 不開（沒裝舵機） |
| 跟隨注視（臉／聲音） | 有 | `track` | `app.duck.track` | 是 | 聲音轉頭實機（11-29）；臉要有感知來源 | 留 |
| 履帶前進、後退 | 有 `drive-cmd`（速度×時間，≤3 s） | **沒有** | 沒有（`walk` 關著，而且是雙足語意） | 否 | duckd 單元；控制台實機 | **新增 `move`**（§4.2） |
| 履帶原地轉角度 | 有 `drive-turn`／`turn_to`（BNO055） | **沒有** | 沒有 | 否 | 單元；控制台實機 | **新增 `move`**（§4.2） |
| 去某處、回充電座 | 有（要 `--voice-go-to`、`--nav-map`、`--dock-installed`） | `go_to`／`return_home` | 有（鴨子終端） | 是（#169 起） | 單元＋mock；未上實機 | 留 |
| 停 | 有 | `stop`（不碰履帶，除非有語音任務） | `app.duck.stop` | 是 | 實機（頭） | `move` 上線時 `stop` 要能停履帶（§4.2） |
| 頭出力、放鬆 | 本機 `engage`；自動接手（`head_auto_engage`） | **沒有** | 沒有 | 否 | 實機 | 不開指令；改成說得出原因（§4.1） |
| 走路（雙足 `walk`） | 拆腿版移除 | `walk` 一律 `unsupported` | `app.duck.walk`（關） | 否 | — | 不開；拆腿版不會有 |
| `where`、`find_person`、`follow_me`、`wait_here` | 沒整合（回 `unsupported`） | 有定義 | 有定義（關） | 否 | — | 不開 |
| `places` | 2026-12-24 接上：只回地點 ID | 有定義 | 有定義（關） | 否 | 單元測試 | 給 Nous 端的房間叫法編輯頁用 |

## 4. 修法提案

> 這一節是決定之前的提案。和 §6 或 #330 不同的地方，以 §6 與 #330 為準：不加 `state.head.bounds`、不加新的 ack reason（改用 `ack.cause`）、不加 `look.hold_s`（改在 `applied.hold_s` 回報）；`move` 的欄位是 `distance_m`／`turn_deg`，沒有 `mission_id`，結果用 `walk_done`；移動前不複誦。

### 4.1 轉頭

**判準**（修好了要符合）：
1. 頭不能動時，模型說出**真正的原因**，例如：
   - 「頭現在放鬆停著，跟我說話時它會自己抬起來，請再說一次」；
   - 「現在是休息時段，要對鴨子用喚醒詞叫它才會動頭」。
   - **不說「沒有頭」「沒有這項能力」**。
2. 沒到位不能說「好了」。被夾限時要照實說只轉到多少，例如「只能轉到右邊 15 度」。
3. 「向右看、往右看、看右邊、頭轉右邊、右轉頭」這類說法，第一次就成功。這要在 mock 上有測試，實機上有量測紀錄。

**做法**：

1. **新的方向參數**（Nous 端，只改 adapter，不改 duck-link）：`app.duck.look` 加上可省略的 `direction`（`left`／`right`／`up`／`down`／`center`）和 `amount`（`a_little`／`normal`／`max`，或 `degrees` 1～90）。
   - 換算放在 adapter，目標值用度數換弧度。正負號照 duckd 已在實機確認的慣例：`head_yaw` 正＝左，`head_pitch` 正＝抬頭（`docs/validation/duckd-head-hardware-2026-11-26.md:74`）。
   - **左右一律是鴨子自己的左右**（使用者 2026-12-24：「鴨子自己的右邊」）：`right` → 負的 `head_yaw`，`left` → 正的。不依使用者站的位置換邊；工具說明寫明這一點，並有測試固定「右 → 負的 `head_yaw`」。`move` 的左轉、右轉同理（右轉 → 負的 `turn_deg`）。
   - 幅度暫定「一點」15°、「一般」30°、「到底」45°，都未校準。
   - 舊的弧度欄位**保留**，給已經會用的模型和具名動作以外的細調用；兩組同時給就拒絕（`invalid_arguments`）。
   - 取捨：方向介面讓模型不用換算正負號，這是 §2.2-6 的根本解；保留弧度不會破壞現有的說明與測試。
2. **說得出頭現在的實際可動範圍**（duck-link 只新增）：`state.head` 加可省略的 `bounds`，內容是夾完範圍與接手視窗後，每軸實際能到的 `[lo, hi]`。
   - adapter 依這個換算「到底」，並在說明裡告訴模型。
   - 舊的 duckd 不送這個欄位，adapter 就退回上面的暫定值。
   - 這個位置是開放的，舊的 Nous 會忽略。
3. **把 `unsupported` 拆成說得出原因的值**（duck-link 只新增 ack reason）：
   - `head_not_engaged`：頭沒出力；停放中、自動接手關著。
   - `head_releasing`：正在放回。
   - `rest_period`：休息時段，而且不是本機喚醒開始的對話。
   - 舊的 Nous 驗不過，整則 ack 丟掉，結果是 `unknown`，不是假成功，符合版本規則。
   - 要 A 線在 duckd 改：`arbiter.py:179-180`、`core.py:575-578`、`core.py:637-640`。
4. **不在送出前拒絕**：look 一律直接送出，由鴨子的 ack 說能不能動、為什麼。
   - 理由：`state` 每秒才送一次，對話剛開始時 Nous 手上的 capability 可能還是「頭沒出力」（A 線 2026-12-24 指出）；而且休息時段時頭也是停放中，Nous 自己判斷會說錯原因。
   - 鴨子回「還沒出力」時，最多等 3 s，下一則 `state` 說頭能動了就再送一次。
   - 拿到第 3 點的新值之前，先依 `capabilities.head.reason` 的開頭字串分類。這是過渡做法，要寫明是比對 duckd 的英文字串。
5. **結果的說法**：
   - `reached:false` 改成 `unconfirmed`，並寫明「還沒到位，不要說好了」。
   - 被夾限時，訊息說出實際轉到的度數。
   - `confirmed` 的訊息加一句「頭會停 N 秒後回到原本的姿勢」，讓模型能先講清楚，使用者不會以為沒聽話。
   - `DUCK_RULE` 兩條路徑都要加「結果回來之前不能說已經轉了」，和「`unsupported` 不是沒有頭」。
6. **ttl 跟著轉的距離**：`ttl_ms` 改成 `max(duration_s, 預估到位時間) ＋ 停留秒數 ＋ 1 s`，上限 60 s。預估用 30°/s，修掉 §2.2-3。
7. **停多久才交還，給使用者選**（§6 第 2 題）：
   - 選項：維持現在的 3 s；改 10 s；或「直到下一個指令或對話結束」。
   - duck-link 的 `look_params` 是封閉物件，要加 `hold_s` 就要只新增，而且只送給 `hello` 帶了 `look_hold` 的鴨子（照版本規則第 2 條）。
   - 也可以不動協定，只在 duckd 設定頁加一個 `head.look_hold_s`。這比較簡單，但 Nous 不知道會停多久，B 線建議用協定。
8. **說法清單**：工具說明與 catalog 例句加上「向右看、往右看、看右邊、頭轉右邊、右轉頭、看上面、抬頭、低頭、看前面、頭轉回來」。
   - 單純的方向（左右上下、看前面）一律走 `look`，**不**優先用 `hello.moves` 的 `look_left`／`look_right`：它們停 2 秒就回正，和使用者決定的停 10 秒衝突。點頭、搖頭、歪頭和使用者自己設定的動作照舊走 `gesture`。（初稿寫反了，2026-12-24 更正。）

### 4.2 短距離移動（在場版）

**判準**：
1. 「往前 10 公分」「後退一點」「原地右轉 90 度」第一次就成功。
2. 回到 Nous 的結果有實際走了多少（里程）、轉了多少（BNO055）。沒走完照實說原因。
3. 停止句、Nous 的 `stop`、控制台都能立刻停。
4. 不在場時一律不動。

**duck-link（只新增，草案，要和 A 線對）**：

- `hello.move: true`（鴨子才有、可省略）：鴨子收得下 `move`。Nous 只送給帶了它的鴨子。
- 新指令 `move`，params 是封閉物件，下面兩組擇一：
  - `{"kind": "straight", "distance_cm": -30～30}`：正＝前進、負＝後退。
  - `{"kind": "turn", "angle_deg": -180～180}`：正＝逆時針，也就是往左轉，和 `head_yaw` 同一個慣例。
  - 不收速度：速度由鴨子決定，用第一階段的慢速（ADR-0028 §5 第 5 題的 0.06 m/s，與 `turn_to` 的轉向上限）。
- ack：`accepted`＋`mission_id`，或 `rejected`。拒絕原因沿用 ADR-0032 的：
  - `not_present`、`voice_not_listening`、`low_battery`、`hardware_fault`、`controller_active`、`estop_latched`、`busy_mission`；
  - IMU 不能用時回 `hardware_fault`，`detail` 放 `imu_unavailable`。
- 結果走既有的 `mission_progress`／`mission_done`／`mission_failed`：`data.kind: "move"`；`data.moved_cm`（里程）；`data.turned_deg`（BNO055）。
  - `mission_failed` 的 `reason` 照 name 格式放 duckd 的代碼，例如 `cancelled`（＋`cause`）、`blocked`、`imu_lost`、`timeout`。
  - `state.mission.kind` 要多一個 `move`。這是封閉列舉，要只新增，而且舊的 Nous 會整則丟掉 `state`，要先確認。**這一點和 A 線、整合線再談**；替代做法是 `state.mission.kind` 不放 `move`，只看事件。

**duckd（A 線）**：
- 直行時用 BNO055 保持航向，距離用里程；轉向沿用 `turn_to`。
- 在場檢查、任務心跳、停止句、低電壓、throttled 照 ADR-0032。
- `stop` 要能停 `move`：現在 duck-link 的 `stop` 只有在有語音任務時才停履帶，`move` 要算進去。
- 舵機 11、21 不在任何路徑上：履帶是 ID 40、41（`tests/test_tracks.py` 的 fixture，數值同 12-19 實機），A 線確認。

**上限建議**（B 線初值，要和 A 線對，再由使用者決定）：

| 項目 | 建議 | 理由 |
|---|---|---|
| 一次直行 | ±30 cm | 使用者舉的例子是 10 cm；30 cm 在第一階段沒有鏡頭保護時，人還伸得到手 |
| 一次轉向 | ±180° | 轉回頭夠用；`turn_to` 本身上限 720° |
| 直行速度 | 0.06 m/s | 同 `tapgo` 第一階段（ADR-0028） |
| 轉向速度 | ≤ 0.5 rad/s | `turn_to` 現值 |
| 時間上限 | 直行 `|cm|/6＋5` s；轉向 `|deg|/360×30＋10` s | 超過就停、失敗 |
| 在場 | 鴨子本機喚醒詞開始、還沒結束的對話（「喚醒後 10 分鐘內」2026-12-28 依使用者決定拿掉，[ADR-0032 §1.4](ADR-0032-voice-go-to-attended.md#14-2026-12-28-修訂拿掉對話-10-分鐘上限)） | 同 ADR-0032 |

**Nous（B 線）**：
- 新工具 `app.duck.move`，只給鴨子終端（`pages`）。參數是 `direction`（`forward`／`backward`／`left`／`right`），加 `distance_cm` 或 `angle_deg`。
- 「往前一點」用預設 10 cm；「轉回來」轉 180°。這些換算在 adapter。
- 結果：`accepted` 後讀到 `mission_progress` 才算 `confirmed`（「已經開始動」），完成或失敗由 #170 的任務播報照實說。播報的固定句要補：
  - 「我往前走了 10 公分。」
  - 「我轉了 90 度。」
  - 「走到一半被擋住了，走了 6 公分。」

### 4.3 其他沒開給模型的

- `walk`：不開，拆腿版沒有雙足步態。等 `move` 上線後，從工具定義拿掉或標成被取代。
- `antennas`、`sound`：不開，沒裝或沒實作。
- `where`：duckd 這一版還是 `unsupported`（整合線 12-21 決定先不開），維持。
- `places`：整合線 2026-12-24 改成打開，只回地點 ID；使用者要在 Mac 上填房間叫法，編輯頁需要這份清單。
- `find_person`、`follow_me`、`wait_here`：不開，沒有實作。
- 頭出力、放鬆：不開指令。頭的出力由鴨子本機管（自動接手、休息時段守門），Nous 只要說得出原因。

### 4.4 順手修的（不屬於語音操作，但同一批）

- `app.duck.mission_status`／`cancel_mission` 的 `mission_id` 是模型自己填的自由文字，會經 duck-link 送到 Pi（N 線 2026-12-24 指出）。
- 改成只接受 name pattern，而且要是任務紀錄或鴨子 state 出現過的 id，對不上就在 adapter 直接 `refused`、不送出。

## 5. 分批與部署

| 批 | 內容 | 在哪 | 誰 | 依賴 |
|---|---|---|---|---|
| 1 | 轉頭的 Nous 端與 §4.4（`mission_id`） | AIOS #173（`NOUS_DUCK` 後面；已開 PR，未合併，只對 mock 鴨子測過） | B | 無 |
| 2 | 協定：`look.relative`、`ack.cause`、look 的 `applied.hold_s`，和批 5 的 `move` 一起 | 本 repo `nous_duck/protocol/`，#330 | B | A 線 12-24 已同意 |
| 3 | duckd：停 10 秒、對話中到 ±45°、`hold_s`（#331）；`ack.cause`、`look.relative` | 本 repo `nous_duck/robot/duckd/` | A | 後兩項要批 2 |
| 4 | Nous 跟上批 2：改讀 `ack.cause`、相對轉頭 | AIOS | B | 批 2、3 |
| 5 | 移動協定：`move`、`hello.move_limits` | 本 repo `protocol/`，#330 | B＋A | 已決定（§6） |
| 6 | duckd `move`（BNO055、在場、停止句） | 本 repo `duckd/` | A | 批 5 |
| 7 | Nous `app.duck.move`、播報固定句 | AIOS | B | 批 5、6 |

批 1 不用等協定，可以先讓「說沒有頭」「說好但沒轉」大部分消失。

**使用者要做的事**（都是使用者自己做；B 線不動正在跑的行程、它的資料或環境變數）：

1. **Nous（Mac）**：開發實例要從 d29e215 更新到含批 1 的 AIOS main。
   - 這會換掉正在用的版本，要先停 8791。更新前 B 線會在自己這條線問使用者。
   - 旗標：`NOUS_DUCK=on`；`NOUS_AIL` 開著且 `NOUS_AIL_SERVICES` 含 `duck`；`NOUS_DUCK_TERMINAL` 是鴨子終端的 ID（預設 `duck`）。
   - 用 `go_to` 的話，本機設定目錄要有 `duck-places.json`。
2. **鴨子（Pi）**，由 A 線協助：
   - 設定頁打開「對話時讓頭出力」（`features.head_auto_engage`）。不然頭永遠不會自己接手，就是 §2.1-1。
   - `head.window_deg` 設 45（過渡做法，新版 duckd 部署前）。這是 11-29 的實機值；15 會讓「向右看」只轉 15°。
   - Pi 要對時。沒對時一律當休息時段，就是 §2.1-2。
   - 用移動的話，duckd 要帶 `--tracks`（批 6 之後）；用 `go_to` 的話要帶 `--voice-go-to` 和 `--nav-map`、`--nav-python`；只要地點清單就帶 `--nav-places`，不會打開 `go_to`。
3. **怎麼說**：用鴨子的喚醒詞開始對話，鴨子本機要聽到。這樣休息時段也能轉頭，`go_to`／`move` 也才會受理。

## 6. 使用者的決定

### 6.1 使用者 2026-12-24 的決定（整合線轉述；題目由整合線列，答案是使用者選的）

> 「轉頭後停多久？停 10 秒，期間不跟著說話的人轉（建議）
> 對話中叫它轉頭，可以超過左右 15° 的小範圍嗎？可以，最多到左右 45°（建議）
> 用說的移動，每次的上限？前進最多 50 cm、後退最多 20 cm、原地轉最多 180°，慢速（建議）
> 鴨子正在去某處的路上，又說「往前 10 cm」時？拒絕，並說「我正在路上，要先停下來嗎」（建議，比較不會誤觸）」

另一題，使用者 12-24 的原話是「鴨子自己的右邊」。題目是「你說『向右看』，是誰的右邊？」。

這幾點取代 §4.1 第 7 點與 §4.2 上限表的初值：
- **使用者決定**：
  - 停留 10 s，期間不跟著說話的人轉。
  - 對話中的 look 最多到 ±45°。A 線會改 duckd，讓對話中的 look 不受接手視窗限制、只受各軸上下限。§5 的「`head.window_deg` 設 45」因此改成過渡做法：新版 duckd 部署之前可以先這樣設。
  - 前進上限 0.5 m、後退 0.2 m、原地轉 180°，慢速。
  - 導航任務中收到 `move`：拒絕（`busy_mission`），並說「我正在路上，要先停下來嗎」。
  - 方向一律以鴨子自己為準：右＝鴨子的右＝`head_yaw` 負值；`move` 的左轉、右轉也一樣。工具說明要寫明，不要依使用者站的位置換邊，並加測試固定「右 → 負的 `head_yaw`」。
- **整合線定**（不是使用者的話）：
  - 超過上限的請求，拒絕並說出上限，不默默夾限。
  - 停留秒數用 duckd 的設定值，預設 10 s。look 的 ack 在 `applied.hold_s` 帶這次實際會停幾秒，Nous 照它說。先不加 `look.hold_s` 參數，之後真的需要每次指定再加。
  - `state.mission.kind` 不為了 `move` 動封閉列舉；只看事件，state 不放 `move`。
  - `walk` 等 `move` 上線後，從工具定義拿掉或標成被取代。

協定照這些決定寫在 #330：`move`、`look.relative`、`hello.move_limits`、`ack.cause`、`applied.hold_s`。結果用現有的 `walk_done` 事件回報，不走任務（A 線提議）。

**方向的現況**：說明從沒寫是誰的左右，也沒有測試固定。
- `app.duck.look` 的 `head_yaw` 說明只寫「頭部左右轉 rad（正＝往左）」（`adapters/duck.ts:120`），`DUCK_RULE` 也只寫「正的 head_yaw 是往左」（`realtime.ts:338`），都沒說是誰的左。
- catalog 例句只有「鴨子看左邊」。
- 具名動作 `look_right` 是 −40°，是鴨子自己的右（`duck_settings/moves.py`）。所以走 gesture 時方向是對的。
- 走 look 時要模型自己推。面對面時，模型把「右」當成使用者的右而轉錯邊是可能的，這是推測，要看通話紀錄才能確認。
- 批 1 會寫明「以鴨子自己為準」，並加測試。

### 6.2 使用者 2026-12-24 的決定（第二次；整合線轉述）

原話：「都照建議」。題目與建議是：
1. **幅度**：「向右看一點／向右看／向右看到底」分別是 15°／30°／45°。
2. **移動的在場條件**：只在用鴨子喚醒詞開始的對話裡接受，和 `go_to` 一樣。
3. **移動前不複誦，直接動**。理由：距離短、人在旁邊、喊停有效。

這題只問了左右的幅度。上下是 B 線的建議值 8°／15°／20°（頭往上最多約 17°），未校準，使用者沒有另外決定。

## 7. 需要鴨子端的實際紀錄（要使用者在 A 線同意）

要分辨 §2.1 與 §2.2 的哪一條真的發生，需要使用者某次失敗前後的 duckd 紀錄：
- `look：… 停留到 …（有夾限）` 那幾行；
- `_note_rest_guard`；
- capability `head` 的原因；
- 當下 `features.head_auto_engage` 與 `head.window_deg` 的值；
- Pi 有沒有對時。

Nous 端如果要看模型有沒有呼叫工具（§2.2-5），要使用者同意讀開發實例的通話紀錄。B 線沒有讀。

## 8. 修訂（2027-01-01）：每次的上限可以在設定頁調

使用者原話（整合線轉述）：「還有！鴨子移動，很常跟我說他沒有腳也沒有履帶不能移動，要我一直叫他檢查，才會移動，這邊幫我解決！ 另外，移動距離前進後退等等上限，也讓我在設定頁面中可以設定．」前半句由 B 線查，這裡只處理上限。前半句當天已修（AIOS #207，18:06 合併並更新）：使用者 18:14 說「第一次就動了」，只試了一通、前進與後退各 10 公分（[AIOS 紀錄](https://github.com/pcpcchen-coder/AIOS/blob/main/docs/validation/duck-move-first-time-2027-01-01.md)）。

- 改掉的是「寫死」這一點。**預設值仍是 50 公分／20 公分／180°**，他沒有說要改數字。
- 超過上限照舊拒絕、說出上限，不截短（§6.1，整合線定）。

| 設定 | 預設 | 範圍（自訂） | 上限的依據 |
|---|---|---|---|
| `motion.voice_forward_limit_cm` | 50 | 10～180 公分 | 預設每秒 6 公分要走 30 秒；期限（距離÷速度×1.5＋3 秒）加停穩 2 秒剛好是 Nous 等待的 50 秒（B 線提出，Nous 端要配合從 35 秒改成 50 秒） |
| `motion.voice_backward_limit_cm` | 20 | 10～100 公分 | 後面沒有鏡頭也沒有感測器，所以比前進短。100 沒有量測依據 |
| `motion.voice_turn_limit_deg` | 180 | 45～360° | 一整圈，也是協定的格式界限。逾時：180° 是 30 秒、360° 是 40 秒 |

- **下限**是 Nous 沒聽到數字時用的量（10 公分、45 度）。再低，「往前一點」也會被拒絕。
- **實體限制**：這三項都沒有碰到機構的極限，履帶可以一直走、一直轉。協定的格式界限是 2 m 與 360°，所以不改 schema、不升版。
- **宣告**：三個上限和速度都在 `hello.move_limits`，改了約 1～2 秒內重送；Nous 每次移動都讀當下的值，通話中也一樣（B 線讀程式確認）。
- **Nous 先等不到結果的情況**：速度調到每秒 3 公分又走 150 公分以上，正常就要 50 秒以上。鴨子照走，Nous 會先說不知道有沒有走完。設定頁有寫。
- **代價**：沒有避障；後退看不到後面；鴨子不知道自己在不在充電座上；距離照鏈輪算，打滑量不到，走越遠差越多。要有人在旁邊。
- **誰能改**：只有設定頁與鴨子本機。用說的、Nous、模型都不能改。
- **驗證層級**：單元測試與模擬的服務（mock）。超過預設上限的距離與角度沒有實機。
