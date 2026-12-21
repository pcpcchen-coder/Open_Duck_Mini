# ADR-0032：用說的叫鴨子去家裡某處（在場版）

- 狀態：**草案**。§5 的六題使用者已在 2026-12-21 決定，其中四題和 C 線原本的建議不同，本文已照決定改寫。對話的定義（§3.2）C 線提案、A 線 2026-12-21 確認並補充。D 線 2026-12-21 評估 §4.1：做得到，但有一個硬卡點（複誦時聽不清楚，§4.1.1）和三個介面缺口（§4.1.2），已寫進本文，新增第 11 題。**沒有程式、沒上過 Pi、沒有實機。**
- 日期：2026-12-21（初稿 #296；同日依使用者的決定修訂）
- 編號：A 線的「醒著時段」ADR 用 0031，這份用 0032（C 線 2026-12-21 和 A 線對過）。
- 相關：
  - [ADR-0001 §7](ADR-0001-duck-role-in-nous.md#7-2026-11-12-修訂行動夥伴)：長時間任務，`confirmed` 只代表「已出發」。
  - [ADR-0003](ADR-0003-mobile-terminal-wake-and-find.md)：鴨子的喚醒詞；指令以鴨子的名字開頭。
  - [ADR-0004](ADR-0004-docking-and-charging.md)：充電座。
  - [ADR-0007 §6](ADR-0007-follow-me-and-wait-here.md#6-停下來鴨子你在這等我)：多條停止管道、本機停止句。
  - [ADR-0010 §4](ADR-0010-duck-voice.md#4-收音回音消除與關鍵詞)：停止句在鴨子說話時也不暫停。
  - [ADR-0028](ADR-0028-home-nav-tracks-stage1.md)：第一階段只靠里程＋陀螺儀。仲裁「人優先、導航讓」在 §2.3，使用條件在 §2.5。
  - [ADR-0029](ADR-0029-front-obstacle-stop.md)：前方有東西就停。
  - [ADR-0030](ADR-0030-tap-to-go-console.md)：點地圖出發。本文沿用它的檢查、鎖、位姿檔、時間上限與 `tapgo run`。

## 1. 背景與使用者的話

### 1.1 使用者原話（2026-12-21，整合線轉述）

> 鴨子在家時就抬著頭東張西望，我要跟他對話就喚醒他跟他互動．我叫他去家中哪邊，他就會開始出發（邊低頭走路邊碎念），去完成我要他做的事（可能是去叫人起床或是看看某房間或區域的狀況），平常醒著沒事都是在對話抬頭模式．低頭放鬆休息只發生在半夜1100-0600，但是當我叫他時，他還是會抬頭回應，也跟白天一樣可以接受命令．整體的情境是這樣．你比對看看．控制台的行為如果是我要他移動到哪個點，他就是低頭看路移動到那邊後，抬頭進入對話模式．

### 1.2 之後的決定（整合線問、使用者答，2026-12-21）

| 整合線的問題 | 使用者的回答 |
|---|---|
| 用說的叫他去某處，要先做「你在場才出發」的版本嗎？（另一個選項：等可以沒人看著再做） | 「先做在場版」 |
| 23:00–06:00 休息時被叫醒後，鴨子可以移動和出聲嗎？ | 「可以，跟白天一樣」 |
| §5 的六題（整合線把 C 線的建議和另一個選項列成表；第 6 題註明整合線的看法是「之後再說」） | 「1. 只要第一道 2. 複誦後直接執行（有不對我會叫停）3.整段對話都要有效啊！4.只說要去哪不用提 5. 10m 6. 要！回家就是回充電座」 |

- 在家整天抬頭的意思是：在充電座上邊充電邊醒著。使用者原話：「整天抬頭，在充電座上，並不會要常換電池」。醒著時段由 A 線另寫 ADR-0031。
- 整合線定的預設，跟使用者說過、他沒有反對（之後他有意見再改）：
  - 回到充電座：白天抬頭，休息時段不抬。
  - 沒到達時：被停下、被擋、看不清楚就抬頭；低電壓、緊急停止不抬。
  - 「到了進入對話模式」：抬到對話姿勢待命，不自己開始講話。

### 1.3 現況

- Nous 端已有 `app.duck.go_to {place}`（`nous_adapter/`），duck-link 也已有 `go_to`、`return_home` 指令，但鴨子一律回 `unsupported`（ADR-0028 §2.3：「Nous 的 `go_to` 先不開放」）。
- 導航任務只能在本機啟動：控制台點地圖（ADR-0030，每趟開一個 `tapgo run` 子行程），或 SSH 跑 `duck-nav … go`。
- 控制台出發前要勾三條：有人看著、路上淨空、門開著（ADR-0028 §2.5、ADR-0030 §7）。用說的沒辦法勾，§3 說明「在場」改用什麼成立。
- 任務中「低頭看路、到點抬頭」：導航送 `head-look`（A 線 #295 的介面，C 線 #298）。

## 2. 指令從哪裡進來、誰啟動任務

### 2.1 路徑

```
使用者對鴨子說話
  → duck-voice 本機喚醒（wake_word，UDP 8793 → duckd）
  → 鴨子頁面的對話（路線 2，Pi 上的 Chromium）→ Nous 理解「去 X」或「回家」
  → Nous 把 X 對到地點 id → app.duck.go_to {place: id}／app.duck.return_home
  → duck-link 指令 → duckd
  → duckd 做在場檢查（§3）與出發前檢查 → 複誦 → 開 tapgo run（§2.2）
  → tapgo 的 JSON 行 → duckd 轉成 duck-link 事件 mission_progress／done／failed → Nous
```

### 2.2 誰開導航任務：duckd 每趟開一個 `tapgo run` 子行程

| | A. duckd 開 `tapgo run` 子行程（採用） | B. 常駐的 `duck-nav` 服務，duckd 經 socket 叫它 |
|---|---|---|
| 和控制台的關係 | 和控制台**同一個執行器、同一份檢查、同一個鎖**（`mission.lock`）。控制台開的任務和 duckd 開的任務互相擋 | 控制台也要改成叫常駐服務，否則兩條路各自一套 |
| duckd 當掉或重啟 | 子行程讀到 stdin EOF，就取消任務、送 `drive-stop`（ADR-0030 §4.4 已做）；0.3 s deadman 也會停車 | 任務照跑，要另外設計誰能停、怎麼回報 |
| 依賴 | duckd 不 import 導航，只用導航的 venv python 開子行程（和控制台一樣） | 多一個 systemd 服務、多一套 socket 協定 |
| 要改的 | A 線：duckd 加子行程管理、事件轉譯。C 線：`tapgo run` 加 `--place`、`--return-home` | 執行器改成常駐狀態機，三條線都要改 |

- **選 A**，這是 C 線的推論。ADR-0030 §4.1 當初說 Nous 的 `go_to` 開放時再評估 B。評估結果是 A 仍然夠用：
  - 同一時間只有一個任務，鎖已經在 `tapgo` 裡。
  - duckd 本來就是 duck-link 的端點，也是唯一知道「剛才是不是本機喚醒」的地方（§3）。
- **同時只能一個任務**：`tapgo` 拿不到鎖就回 `busy`，duckd 轉成 ack `rejected`、`reason: busy`。
  - 控制台在跑點地圖任務時，用說的叫會被擋；反過來也一樣。
  - ADR-0001 §7.2 第 4 點：第一版**一律拒絕**新任務，不自動取消舊任務。
- **停止都不靠子行程配合**：duckd 用操作者身分送 `drive-stop`，再關 stdin，2 s 沒結束就送 SIGTERM（同 ADR-0030 §4.3 控制台的 `stop`）。

### 2.3 地點與距離（使用者決定第 5 題：10 m）

- **只能去地圖上有名字的地點**（地圖的 place id），不收座標。Nous 沒有地圖，也不該有。
- **人話名稱和 id 的對照只放在 Nous 本機設定**（ADR-0011 §7.1）：不進 repo；duck-link 上只傳 id，`app.duck.places` 也只回 id。
- **距離與誤差**：路徑長上限 10 m，σ 上限 0.30 m，都不放寬。用 `tapgo` 同一份檢查（ADR-0030 §2.1）。
- **到不了要講原因**：duckd 回 ack `rejected`，`reason` 是 `tapgo` 的 `code`，例如 `pose_unknown`、`no_path`、`too_far_distance`、`too_far_uncertain`、`forbidden`。Nous 照原因用人話說給使用者聽。
  - 這些代碼都符合 duck-link 現在的 `name` 格式，**不改 schema**。
  - 中文說明由 Nous 端維護一張對照表，不經 duck-link 傳中文。

### 2.4 「回家」＝回充電座（使用者決定第 6 題）

使用者原話：「要！回家就是回充電座」。`return_home` 和 `go_to` 同一批開放，在場檢查相同。

**照實寫的現況**：
- **充電座還沒有實機**：沒有做出來，鴨子也沒有實機回充過。ADR-0004 只決定了觸點放背後、外型 v0；CAD 見 `docs/validation/dock-cad-2026-11-13.md`。
- 導航程式裡的 `return_home` 有完整的靠座流程：走到座前 → 轉身 → 倒退進座 → 等充電訊號 → 沒對準就退出重試 → 失敗回 `dock_failed`。
  - 這套流程只在**平面運動學模擬**與單元測試跑過，最近一次是 [`tracks-narrow-dock-sim-2026-12-13.md`](../validation/tracks-narrow-dock-sim-2026-12-13.md)（模擬，1440 趟）。
  - 充電訊號是 mock。
  - 現在的執行器沒有充電訊號來源（`SensorFrame.charging` 一直是空的），所以在實機上倒退進去之後一定等不到訊號。
- 倒退時鏡頭看不到後面，沒有前方鏡頭保護（ADR-0029 §8.6）。

**充電座到位之前的做法**（C 線的提案）：
- duckd 啟動參數或鴨子本機設定加 `dock_installed`，預設 false。實機回充驗過以前不打開。
- `dock_installed` 是 false 時，`return_home` **只走到座前那一點**，也就是地圖的 `start`，鴨子的家。不轉身、不倒退。到了以後：
  - 任務以 `mission_done` 結束，`data` 帶 `docked: false`、`detail: "dock_not_installed"`。
  - Nous 照實說：「我回到充電座前了，充電座還沒裝好，沒辦法自己接上充電。」
  - 不說「已在充電」。依 ADR-0001，「已充電」以電氣訊號為準。
- `dock_installed` 是 true 時，才走完整的靠座流程。打開的前提是：充電座做出來、觸點與充電訊號接進 duckd、實機回充驗過。每一步都要使用者在 A 線當場同意，不在這份 ADR 的範圍。
- 頭：到了家照 #298 的 `--rise-at-home`，白天抬頭、休息時段不抬（暫定，之後改讀 ADR-0031 的醒著時段）。
- C 線：`tapgo run --return-home`，沒有充電座時走到 `start`；ADR-0030 的出發前檢查照用，`start` 不在地圖上就回 `no_home`。

## 3. 「在場」怎麼成立（核心）

### 3.1 使用者的決定（第 1～4 題）

- **只要第一道**：指令必須來自鴨子自己麥克風喚醒的那段對話，由 duckd 在本機判斷。C 線原本建議的「出發前問一句、要說確認句」**不做**。
- **複誦後直接執行**：鴨子複誦要去哪，說完就出發。使用者原話：「有不對我會叫停」。
- **整段對話都有效**，不是固定 120 s。
- **複誦只說要去哪**，不提路上淨空與門。

整合線的解讀（使用者原話沒有逐字說的部分）：
- 第 2 題的「複誦」是鴨子說一句「我要去某處」。
- 第 3 題的「整段對話」是從喚醒到對話結束，結束的定義由 C 線和 A 線定（§3.2）。

**這個決定的後果**（C 線照實寫）：
- 使用者把「有不對我會叫停」當成主要的把關，所以**本機停止句從「多一條停止管道」變成這個功能的前提**（§4.1）。
- 控制台那三條使用條件，在這裡只剩方案一證明「出發前有人在鴨子旁邊說過話」。「路上淨空、門開著」改成由使用者自己負責，鴨子不問。

### 3.2 方案一：只收鴨子自己喚醒的那段對話（duckd 本機判斷）

**一段對話的定義**（C 線提案，A 線 2026-12-21 確認並補充；A 線實作）：
- 開始：duck-voice 送來本機 `wake_word`（UDP 8793 → duckd，duckd 自己記時間）。
- 進行中：presence 是 `wake`、`listening`、`thinking`、`speaking`、`working` 任一種。
- 結束：presence 回到 `idle`、`sleeping` 或 `error`，而且**連續停在那裡超過 30 s**（尾巴暫定 30 s）。中間短暫回 idle 又回來，算同一段。
- 這是**給在場檢查用的定義**，和 duckd 的 `CONVERSATION_STATES`（`wake`／`listening`／`thinking`／`speaking`，沒有 `working`，管頭的自動接手與放開）是兩個不同的定義，不互相影響。
- duckd 現在只有 `presence.state` 和 `since`（每換一次狀態就重設），沒記「這段從本機喚醒開始」與「上次活躍的時間」。A 線會加對話追蹤：`started_by_local_wake`、`started_at`、`last_active_at`、這段裡 Nous 有沒有送過 presence，status 也回報。
- 和 duckd 本機的 8 s 退路一致：本機喚醒後 Nous 8 s 沒接手（`WAKE_LOCAL_HOLD_S`），presence 回 idle，再過 30 s 尾巴（約 38 s 後）才算結束。這段時間 Nous 沒在對話、不會送指令，不衝突。

**duckd 收到 `go_to`／`return_home` 時檢查**（全部要成立）：
- 目前有一段還沒結束的對話；
- 這段對話是從本機 `wake_word` 開始的；
- 這段裡 **Nous 至少送過一次 presence**（只有 duckd 本機 presence 是 `wake`、Nous 從來沒接手的那段不算對話；A 線補充）；
- duck-link 的心跳租約正常（`lease_ok`）。租約斷掉時 presence 停在最後的狀態、不會自己回 idle，所以斷線不等於對話結束，要另外檢查（A 線補充）。

不符合就回 ack `rejected`、`reason: not_present`，Nous 用人話說：「我旁邊要有人才能出發，請到我旁邊叫我。」

**擋得住的**：
- 從別的終端（Mac、手機、其他房間的終端）下的指令；
- 排程或模型自己決定的出發；
- 對話已經結束很久之後的指令。

**殘餘風險**（照實寫）：
1. **presence 是 Nous 送的**。duckd 只能確定開頭的喚醒是本機的；「對話還在進行」要相信 Nous。Nous 的狀態卡住、一直不回 idle，在場就會一直成立。
   - 第 7 題：要不要加硬上限，例如喚醒後 10 分鐘。
2. **方案一只證明出發前有人在旁邊**，不能證明那個人會一路看著。人沒跟著走、超出收音範圍，停止句就喊不到，只剩控制台、緊急停止與實體開關。
3. **Nous 聽錯地點**：現在只剩複誦這一道。使用者要在複誦時聽出地點不對並叫停（§3.3 的空檔）。Nous 把「回房間」理解成另一個房間、把別人的話當成指令，都只能靠這一句複誦。
4. **路上淨空與門**：鴨子不問。第一階段（沒有鏡頭）的導航看不到障礙與門板。路上有東西、門關著，要靠人叫停或其他停止管道。
5. **複誦那幾秒，鴨子聽不清楚人說話**（D 線 2026-12-21 評估，§4.1.1）。第 3 點說「只剩複誦這一道」，但複誦正在播的時候，停止句最可能漏聽。所以使用者實際上要等複誦說完才能可靠地叫停。這也是第 8 題（固定空檔）和第 11 題的由來。
   - 注意：複誦期間 duck-voice 回的是 `listening: true`＋`degraded: "self_playback"`（§4.1.2）。`listening: true` 只代表偵測在跑，**不代表那幾秒聽得清楚**，不能讀成保證。

**Nous 那邊也擋**（建議性，不算安全措施）：只在鴨子終端的對話裡提供 `go_to`、`return_home` 工具。Nous 擋漏了，鴨子本機還會擋。

### 3.3 時序

1. duckd 收到 `go_to`（或 `return_home`）：
   - 做方案一的檢查。
   - 用 `tapgo check --place`（或 `--return-home`）做出發前檢查（不拿鎖、不動）。
   - 做和控制台一樣的身體檢查（ADR-0030 §7「頭」第 3 點）：頭出力時 `battery_alert.filtered_v` ≥ 7.8 V、throttled 的目前狀態位是 0。這是 A 線的工作。
   - 任一項沒過：ack `rejected`＋原因，結束。
2. 都通過：ack `accepted`＋`mission_id`，同時發 `mission_progress {phase: "announcing", place}`，**停止句偵測從這時打開**（§4.1）。
3. Nous 收到 `announcing`，讓鴨子說複誦句：「我要去〈地點名稱〉」或「我要回充電座」。地點名稱只有 Nous 知道，所以複誦由 Nous 生成、鴨子播。
4. duckd 等複誦播完再開 `tapgo run`：
   - 以 presence 從 `speaking` 回到其他狀態為準；
   - 最多等 10 s。逾時就照樣出發，並在事件裡記 `announce_timeout`。
   - 第 8 題如果決定加固定空檔：從複誦播完起算，等滿空檔才開 `tapgo run`。
   - `tapgo run --origin voice` 出發前檢查 duck-voice 這個任務的 `listening: true`（§4.1.2）；沒有就不出發（`voice_not_listening`）。
5. `tapgo run` 再檢查一次（ADR-0030 §4.2），然後出發。
   - 出發後的第一筆前進或轉動之前，發 `mission_progress {phase: "departing"}`。
   - 之後照 ADR-0030 §6.2 轉事件。
6. 第 2～5 步之間聽到停止句，或收到 `cancel_mission`／`stop`：任務以 `cancelled` 結束（`cause: local_voice` 等），車不會動。

**複誦說完到履帶開始動之間的空檔**（照現有流程，**都沒在 Pi 上量過**）：

| 段落 | 大約多久 | 依據 |
|---|---|---|
| duckd 開 `tapgo run` 子行程：Python 啟動、import numpy、讀地圖、規劃、再檢查一次 | 估計 1～3 s | 沒量過（Pi 上要量；這是 C 線的估計） |
| `drive-start` 之後陀螺儀零偏要靜止約 1 s 才能開（`imu_bias_not_ready`） | 約 1 s | runner 的重試間隔 1 s（`restart_every_s`） |
| 低頭看路（`head-look`，約 3～4 s） | 0：邊走邊低，不等 | A 線提案、C 線 #298 |

- 合起來大約 **2～4 s**。這段時間車還沒動、環境安靜，是叫停最可靠的時候。所以停止句偵測要從複誦開始就打開（第 2 步），不是等出發後才開。
- 抬頭和量電壓在第 1 步，複誦**之前**就做完，不算在這段空檔裡：鴨子在對話中，頭本來就抬著、出力。
- **第 8 題：要不要在複誦後加一段固定空檔**，例如保證複誦說完後至少 3 s 才動。要不要加、加多少，由使用者決定。
  - 和 §4.1.1 的硬卡點有關：複誦那幾秒鴨子聽不清楚，複誦說完後的安靜時間，是使用者能可靠叫停的第一個時機。自然空檔（2～4 s）沒量過，而且會隨 Pi 的負載變；加固定空檔才保證有這段時間。
  - 整合線（2026-12-21，看完 D 線評估後）建議**加**。C 線原本建議不加，看到這個卡點後也改成建議加，暫定 3 s（從複誦播完起算，和自然空檔重疊，不是另外加 3 s）。

**`confirmed` 的語意**（整合線提醒）：
- ADR-0001 §7 說 `confirmed` 代表「已出發」。照上面的時序，ack `accepted` 的時候還在複誦、車還沒動，比「已出發」早一步。
- 兩個做法，由 **B 線和使用者決定**（AIOS 那邊的事）：
  - a. Nous 收到 ack 時先回 `unconfirmed`，等 `departing` 事件才算 `confirmed`。
  - b. 維持收到 ack 就 `confirmed`，工具說明寫清楚「`confirmed` 代表已受理、正在複誦，還沒出發」。
- 鴨子這邊兩種都支援：ack 與 `departing` 事件都會送。

- **schema 不用改**：`announcing`、`departing` 是 `phase`；`not_present` 用 `reason`；`docked`、`detail` 放 `data`，都是現有欄位。

## 4. 停止、頭、到了以後

### 4.1 停止：任務中隨時有效，本機停止句是前提

| 管道 | 判斷在哪 | 做法 | 狀態 |
|---|---|---|---|
| 本機停止句（「鴨子，停」等，ADR-0007 §6.2） | 鴨子本機（duck-voice） | duck-voice 送 UDP `stop_phrase` → duckd 用**操作者**身分送 `drive-stop`（人停車，有 3 s 保留期）→ 任務以 `cancelled`、`cause: local_voice` 結束 | **還沒做**。duck-voice 目前只有喚醒詞，而且 presence 不是 idle 時不偵測。要改成從 `announcing` 到任務結束都偵測停止句 |
| Nous 的 `stop`／`cancel_mission` | Nous 理解後送 | duckd 送操作者 `drive-stop`、關子行程 stdin | 要 A 線做 |
| 控制台停止鈕、搖桿 | 控制台 | 照現行仲裁（ADR-0028 §2.3），任務以 `operator_preempted` 結束 | 已有 |
| 緊急停止（手把組合鍵、機身按鈕、`duckd-ctl estop`） | duckd | 不看來源 | 已有 |
| 實體切電開關 | 硬體 | | 已有 |

**用說的出發上實機之前，一定要先有**：
1. 本機停止句做好：從 `announcing` 到任務結束都在偵測，鴨子自己說話時也不暫停（ADR-0010 §4）。
2. 在實機上量過**行駛中**的漏聽率與反應時間，而且達到門檻。暫定值如下，**待使用者決定**（第 9 題）：
   - 人在鴨子旁 1 m 內，用平常音量說停止句 20 次，履帶行駛中，**漏聽不超過 1 次**（≤ 5 %）。
   - 從說完到 duckd 送出 `drive-stop`：每次 ≤ 1.0 s。關鍵詞偵測（KWS）的端點延遲在 Pi 上沒量過，D 線估 0.3～0.6 s。
   - 另外量車還沒動（複誦後的空檔）時的漏聽率，當作對照。
   - 這個門檻量的是「複誦說完到抵達」。複誦**期間**預期達不到（§4.1.1），另外記，第 11 題決定怎麼處理。
3. 缺口 2（§4.1.2）做好：出發前沒有 `listening: true` 不出發，語音任務中約 1 s 沒收到就停車（`voice_not_listening`）。
4. 沒達到門檻：語音出發不開放。可以改成先在控制台開（照 ADR-0030 的三條使用條件），或由使用者決定其他做法。

走路噪音的背景：ADR-0003 §3、ADR-0007 §6.3 都指出，履帶走動時停止句最可能漏聽。

#### 4.1.1 硬卡點：複誦那幾秒聽不清楚人說話（D 線 2026-12-21 評估）

- 複誦句是 Nous 生成的，由 Chromium 直接播到 USB 喇叭。這一路沒有經過 XVF3800，XVF3800 拿不到回音消除的參考訊號：它的參考（RefSink）只接 duck-voice 自己播的聲音。
- Chromium 的 echoCancellation 只清 Chromium 自己的收音。duck-voice 經 dsnoop 收到的音訊，仍然帶著鴨子自己的聲音；喇叭和麥克風又都在頭上，距離很近。
- D 線預期「鴨子說話中」的漏聽率很高，上面第 2 點的門檻（≤ 5 %）在這段**達不到**。這是預期，還沒量過。
- ADR-0010 §4 說停止句在鴨子說話時也不暫停：偵測會繼續跑，但聽不聽得到是另一回事。
- 三個做法，**第 11 題由使用者決定**：

| 做法 | 內容 | 代價與不確定 |
|---|---|---|
| a | Chromium 的輸出也分一份給 XVF3800 當回音消除的參考 | XVF3800 會不會真的拿來消回音沒量過，要使用者在場實測。成功的話，說話中也聽得清楚 |
| b | 在 Pi 上做軟體回音消除（PipeWire echo-cancel） | 要先量 CPU；這片 Pi 4 還跑著步態、感知、鏡頭 |
| c | 規則上接受複誦那幾秒聽不清楚：門檻只量「複誦說完到抵達」，請使用者等複誦說完再叫停 | 不用新做東西；代價是複誦那幾秒喊停可能沒效，要靠第 8 題的固定空檔補 |

- 不管選哪個，複誦期間的漏聽率都要量並照實記下（實機步驟 2），不拿來混進門檻。
- **`listening: true` 不等於聽得清楚**：§4.1.2 的格式裡，複誦期間 duck-voice 仍回 `listening: true`，另帶 `degraded: "self_playback"`，只記錄、不停車。這是為了不讓 Nous 一說話就停車，不是說這幾秒聽得到；這幾秒的漏聽照本節處理（殘餘風險第 5 點）。
- 整合線建議使用者先用 **c**，加上複誦後的固定空檔（第 8 題）；a 等使用者在場時另外約時間實測。D 線不宣稱解決這個卡點。
- C 線同意：第一版用 **c**，同時第 8 題加固定空檔；a 量過可行再換。理由：c 不用新做東西，而且叫停窗口清楚（說完後那幾秒），使用者容易記；a 要改音訊路徑，沒實測前不能當前提。

#### 4.1.2 介面缺口與合併後的格式（2026-12-21）

D 線提出三個缺口（經整合線轉給 A、C 線）。A 線提了合併格式，D 線同意並補 `degraded`，C 線決定採用（下面）。整合線說：先不寫程式，等格式定下來、使用者回完第 7～11 題再正式派工。

- **缺口 1**：duck-voice 不知道任務什麼時候開始、結束。
- **缺口 2（安全前提）**：停止句沒在聽時，任務要知道。出發前沒有 `listening: true` 不准語音出發；語音任務中超過約 1 s 沒收到就停車。只套用在語音發起的任務（整合線同意），控制台任務有停止鈕，不受影響。
- **缺口 3**：停止句的偵測開關和喚醒詞分開。任務期間一律開；對話中、播音效時也開。D 線自己做。

**格式**（A 線提案＋D 線補充，C 線決定；沿用現有的埠，不開新埠；數值暫定）：

1. **duck-nav → duckd**（本機控制介面，和 `head-look` 同一個樣子）：
   - `{"cmd":"mission","id":"…","origin":"voice"|"console","phase":"…","ttl_s":1.0}`，每 0.5 s 送一次，`ttl_s` 上限 1 s，不再送就過期。
   - 結束送 `{"cmd":"mission","id":"…","release":true}`。
   - `phase` 的值由 C 線定，duckd 只轉送、不解讀：`announcing`、`departing`、`turning`、`moving`、`stopped_obstacle`、`replanning`、`arriving`、`undocking`、`docking`（同 §4.3，之後增減照 §4.3）。
   - **C 線的調整**：語音任務的 `announcing` 那段，`tapgo run` 還沒開（duckd 等複誦播完才開），導航送不了。所以語音任務由 **duckd 自己**從 ack `accepted` 開始送心跳（第 2 段），`tapgo run` 開起來後再由導航送 `mission` 補上 `phase`；兩者用同一個 `id`（duckd 給的 `mission_id`，用 `tapgo run --mission-id` 傳進去）。控制台任務只有導航送。
   - **duckd 自己送的那段要有結束條件**（A 線 2026-12-21；數值暫定）：duckd 開 `tapgo run` 後 5 s 內沒收到同 `id` 的 `mission`，就結束：送 `active:false`，事件原因 `mission_not_started`。Nous 取消、使用者說停止句、對話結束（§3.2 的定義）也都結束。A 線原本提議從複誦播完起算；C 線改成從開 `tapgo run` 起算，因為第 8 題的空檔（暫定 3 s）加上 `tapgo run` 啟動（估 1～3 s）可能超過 5 s。
   - **交接**（A 線）：導航送來的 `mission` 和 duckd 自己送的那筆 `id` 一樣就接續，`phase` 改用導航給的；`id` 不一樣時，舊的那筆先送 `active:false` 再開新的。duckd 同一時間只有一筆任務心跳。
   - **交接後的歸屬**（A 線）：由導航送的 `mission` 維持 ttl，duckd 只轉送、不再自己續；導航斷掉超過 1 s 就照 ttl 過期（語音任務接著觸發 `voice_not_listening` 的停車：duck-voice 收不到心跳就不回 ack）。
2. **duckd → duck-voice**（UDP `127.0.0.1:8794`，和 presence 同一個 socket）：
   - `{"v":1,"kind":"mission","id":"…","active":true,"origin":"voice"|"console","ttl_s":1.0}`，每 0.5 s 一次；結束送 `active:false`，duck-voice 超過 ttl 沒收到也當結束。
   - 這就是 D 線的 `stop_listen`，取代 C 線上一版寫的 `kind: "stop_listen"`。
3. **duck-voice → duckd**（UDP `127.0.0.1:8793`，`wake_word` 現在走的感知埠）：
   - 每收到一次 `active:true` 的心跳就回一次：`{"v":1,"kind":"mission_ack","id":"…","listening":true|false,"reason":"…"|null,"degraded":null|"self_playback"}`。沒有任務時不聽停止句、也不回。
   - `listening`：偵測有沒有在跑。出發前的檢查，和行駛中「約 1 s 沒收到就停車」，**都只看這個欄位**。
   - `reason`（`listening:false` 時才帶）：`disabled`、`no_mic`、`model_not_loaded`、`starting`、`error`。
   - `degraded`：偵測在跑，但鴨子正在播複誦或音效，可能聽不清楚（§4.1.1）。**只記錄、顯示，不觸發停車**；要不要因此停下看第 11 題。D 線的理由：如果複誦時回 `listening:false`，任務中 Nous 一說話或播音效超過 1 s 鴨子就會停車，和「整段對話都有效」衝突。
   - 停止句：`{"v":1,"kind":"stop_phrase","keyword_id":"…","t_ms":…,"mission_id":"…"}`，帶最後一次心跳的 `id`。比照 `wake_word`，只有代號和時間，沒有音訊。duckd 收到重複的 `t_ms` 就丟掉。

**誰判斷什麼**：
- **任務中約 1 s 沒收到 `listening:true` 就停車：duckd 判斷**（A 線）。ack 先到 duckd，`drive-stop` 也在 duckd，本機安全不用經過導航。只套用在 `origin:"voice"`。停車原因 `voice_not_listening`，`last_stop` 照 #288 的做法記。
- **出發前沒有 `listening:true` 就不出發：duck-nav 的出發前檢查判斷**（C 線）。
  - duckd 在 `status` 與 `drive-status` 回報 `mission_listen {id, listening, reason, degraded, age_s}`。
  - `tapgo run --origin voice` 出發前讀這個欄位：`id` 對得上、`listening:true`、`age_s` ≤ 1.0 才放行，否則拒絕，原因 `voice_not_listening`。
  - 複誦期間回的是 `listening:true`＋`degraded:"self_playback"`，所以複誦不會擋出發，也不會觸發停車。出發時機照 §3.3 第 4 步（複誦播完＋第 8 題的空檔）。
- **收到 `stop_phrase`**（A 線）：duckd 用操作者身分 `drive-stop`（3 s 保留期）；結束看路請求，頭抬回對話姿勢（照 #295 的 release，`rise:true`：人在旁邊，不算安全原因）；發事件 `stop_phrase` 帶 `mission_id`。`mission_id` 對不上（舊任務）照樣停車，寧可多停，事件裡標 `stale`。
- **導航端**（C 線）：收到帶自己 `mission_id` 的 `stop_phrase` 事件，任務以 `cancelled`、`cause: local_voice` 結束；收到 `voice_not_listening` 的停車，任務以 `cancelled`、`cause: voice_not_listening` 結束。兩者都在假 duckd 上測。
- D 線：duck-voice 的停止句偵測、心跳的收與回、假 duckd 的單元測試。D 線不宣稱解決 §4.1.1 的硬卡點。
  - **進度（2026-12-21，D 線）**：duck-voice 端照上面的格式做了（`robot/audio/duck_audio/stop_phrase.py`、`config/stop_phrases.json`），驗證層級是單元測試（假 duckd 走真的 UDP、假麥克風、假引擎）＋真的引擎吃合成語音；**沒有量漏聽率、反應時間、CPU**，§4.1.1 的硬卡點沒有解決（[紀錄](../validation/stop-phrase-synthetic-2026-12-21.md)）。
  - **進度（2026-12-21，A 線）**：duckd 端照上面的格式做了（`robot/duckd/duckd/voice_mission.py`，見 [duckd README](../../robot/duckd/README.md#用說的出發go_toreturn_homeadr-0032)）。驗證層級：單元測試（假 tapgo、假履帶、假 duck-voice；一個測試開真的子行程，一個測試對照 D 線的 `duck_audio.stop_phrase` 格式）。**沒上 Pi、沒有實機。**
    - 和 §2.3 的出入：`ack.reason` 在 duck-link v0 是**固定列舉**，`not_present`、`busy`、`pose_unknown` 等放不進去。先用列舉裡最接近的（`not_allowed`、`busy_mission`、`not_localized`、`out_of_range`…），精確代碼放 `data.code` 與 `detail`；要不要改 schema 由整合線決定。
    - `return_home` 在 `--dock-installed` 沒加時不拒絕，照 §2.4 交給 `tapgo run --return-home` 走到座前。

### 4.2 頭

- 移動時低頭看路：導航送 `head-look`（A 線 #295 的介面，C 線 #298）。
- 到點：`release`＋`rise: true`，抬到對話姿勢待命，**不自己開始講話**。到了要說什麼，由 Nous 收到 `mission_done` 後決定。
- 回到家：照 `--rise-at-home`。
- 沒到點：照 §1.2 的預設。被停下、被擋、看不清楚就抬頭；低電壓、緊急停止不抬，duckd 也會自己擋（`rise_veto`）。
- 複誦期間：頭維持對話姿勢，還沒有 `head-look`。

### 4.3 到了以後與後續的掛點

- **「到了做事」不在這份範圍**，例如叫人起床、看看某區域，列為後續。ADR-0003 §5 有情境範例。
- **「邊走邊碎念」也列為後續**，先留掛點：
  - 導航在階段改變時發 `mission_progress`。`data.phase` 有 `announcing`、`departing`、`turning`、`moving`、`stopped_obstacle`、`replanning`、`arriving`、`undocking` 等，另帶 `data.detail`。
  - 同一階段不重發，最快每 2 s 一則。
  - 語音那邊之後訂這些事件就能決定要不要說話。導航**不生成語句**，鴨子不生成語言（ADR-0010）。
  - 這只是補齊階段名稱與節流，不改 schema。
- **休息時段（23:00–06:00）被叫醒**：使用者決定跟白天一樣，可以移動、出聲。不另設時段限制。

## 5. 題目與決定

| # | 題目 | 決定（2026-12-21，使用者原話見 §1.2） | C 線原本的建議 |
|---|---|---|---|
| 1 | 「在場」要哪幾道檢查 | **只要方案一**（只收鴨子自己喚醒的對話） | 方案一＋方案二（確認句） |
| 2 | 出發前怎麼確認 | **複誦要去哪後直接出發**；不對使用者會叫停 | 說「鴨子，出發」才走 |
| 3 | 喚醒後多久內的指令有效 | **整段對話**（定義見 §3.2，A 線已確認） | 120 s |
| 4 | 複誦要不要提「路上淨空、門開著」 | **只說要去哪** | 每次都提 |
| 5 | 距離上限 | **10 m**，σ 0.30 m 不變 | 同 |
| 6 | 「回家」同一批開放 | **要，回家就是回充電座**（使用者決定）。C 線提案、使用者還沒確認：充電座到位前只走到座前（§2.4） | 同一批（整合線：之後再說） |

還要使用者決定的（新增）：

| # | 題目 | 選項（建議在前） |
|---|---|---|
| 7 | 「整段對話」要不要加硬上限（防 Nous 的對話狀態卡住） | **加，喚醒後 10 分鐘**／不加 |
| 8 | 複誦說完後要不要保證一段固定空檔才動 | **加，至少 3 s**（整合線建議；C 線看到 §4.1.1 的卡點後也改成建議加，原本建議不加）／不加，靠自然空檔約 2～4 s（沒量過） |
| 9 | 停止句的門檻（上實機的前提） | **行駛中 20 次漏聽 ≤ 1 次、每次 ≤ 1.0 s**／其他數字 |
| 10 | 充電座到位前，`return_home` 只走到座前 | **照 §2.4**／先不開放 `return_home` |
| 11 | 複誦那幾秒聽不清楚（§4.1.1）怎麼處理 | **c：接受，門檻只量複誦說完到抵達，請等複誦說完再叫停（搭配第 8 題加空檔）**／a：Chromium 輸出分一份給 XVF3800 當參考（要實測）／b：Pi 上軟體回音消除（要量 CPU） |

## 6. 要動哪些線、哪些 PR

| 線 | 內容 | 驗證層級 |
|---|---|---|
| C 線（導航） | 1. `tapgo check`／`run` 加 `--place <id>`（地圖上的地點）與 `--return-home`（沒有充電座時走到 `start`，`mission_done` 帶 `docked: false`）。<br>2. 階段改變事件與節流（§4.3），含 `departing`。<br>3. `head-look`：#298。<br>4. §4.1.2：`tapgo run --origin voice --mission-id`、任務中送 `mission` 心跳、出發前讀 `mission_listen`（`voice_not_listening`）、收到 `stop_phrase`／`voice_not_listening` 停車時以 `cancelled` 結束。 | 單元測試＋假 duckd（mock），合成地圖 |
| A 線（duckd） | 1. `go_to`、`return_home` 從 `unsupported` 改成：在場檢查（§3.2，記本機 `wake_word` 時間與 presence）→ `tapgo check` → 身體檢查 → ack → `announcing` → 等複誦播完（最多 10 s）→ 開 `tapgo run`。<br>2. 子行程管理、JSON 行轉 duck-link 事件。<br>3. `cancel_mission`、`stop`、`mission_status`、`where`、`places`。<br>4. 收 duck-voice 的 `stop_phrase`，用操作者身分停車。<br>5. 任務心跳（§4.1.2）：本機指令 `mission`（導航送）；語音任務從 ack 起自己送；轉成 UDP 8794 `kind: mission`（每 0.5 s、ttl 1 s）。不沿用 presence，因為 presence 歸 Nous 管、會帶動頭和眼睛，任務狀態歸 duckd 管。`PresenceRelay` 加 `mission()`。<br>5b. 收 8793 的 `mission_ack`，在 `status`／`drive-status` 回報 `mission_listen`；語音任務中約 1 s 沒收到 `listening:true` 就停車（`voice_not_listening`）。收 `stop_phrase` 停車、release 看路、發事件。<br>6. `dock_installed`（預設 false）。<br>7. `capabilities.navigation` 照實回報。<br>8. §3.2 的對話追蹤（`started_by_local_wake`、`started_at`、`last_active_at`、Nous 送過 presence）與 `lease_ok` 檢查。 | duckd 單元測試（mock，用假的 `tapgo`），之後實機 |
| duck-voice（整合線指派） | **停止句（前提）**：<br>• 停止句的偵測開關和喚醒詞分開（缺口 3）：有 `kind: mission`、`active:true` 的心跳（UDP 8794）就偵測，到任務結束為止；presence 不是 idle 時也要偵測。<br>• 每收到一次心跳回一次 `mission_ack`（`listening`、`reason`、`degraded`，§4.1.2）。<br>• 鴨子自己說話時不暫停（ADR-0010 §4）。但複誦那幾秒預期聽不清楚（§4.1.1，第 11 題）；履帶噪音也可能吃掉停止句，要實機量。<br>• 透過 UDP 8793 送給 duckd。<br>• 確認句**不做**（使用者第 1、2 題）。 | 單元測試（合成語音 fixture，**不是辨識率**）；實機量行駛中漏聽率（§4.1） |
| B 線（AIOS，**C 線不動 AIOS**） | 在 `~/AIOS-duck-link` 的分支，`NOUS_DUCK` 旗標預設關：<br>1. 地點名稱 → id 的對照，只放 Nous 本機設定。<br>2. `go_to`、`return_home` 只在鴨子終端的對話提供。<br>3. 收到 `announcing` 讓鴨子說複誦句：只說要去哪；回家說「回充電座」。<br>4. ack 原因與 `mission_failed` 原因的人話對照（`not_present`、`busy`、`pose_unknown`、`no_path`、`too_far_distance`、`too_far_uncertain`……），以及 `docked: false` 的說法。<br>5. `confirmed` 的語意，照 §3.3 選 a 或 b，和使用者定。<br>AIOS 的 PR 合不合，由使用者決定。 | AIOS 的 fixture 測試（mock 鴨子） |
| J 線（控制台） | 顯示「語音任務進行中」與停止鈕；現在的停止鈕本來就有效。`navgo check` 撞鎖時回 `busy`，已經有。 | 單元測試＋假 duckd |
| 整合線 | `nous_adapter/` 的 `go_to`、`return_home` 工具說明同步（中英雙語）；ADR-0028 §2.3「Nous 的 `go_to` 先不開放」改成指向本文 | 文件 |

- **協定**：schema 不用改。`mission_failed` 的原因列舉仍是提案（`c-nav-mission-events.md`）；本文多一個 ack 原因 `not_present`。初稿的 `not_confirmed` 拿掉了。
- **實機步驟**：只列出來，**每一步都要使用者在 A 線當場同意才做**。
  1. 部署新版。用 `duckctl go_to`（不經語音）確認不在場時會被擋（`not_present`）。
  2. 停止句：車不動，說 20 次，記漏聽數與反應時間（說完到 duckd 送出 `drive-stop`）。另外在鴨子**正在說話**時說 20 次，記複誦期間的漏聽率（§4.1.1，照實記，不混進門檻）。
  3. 停止句：台上（履帶離地）行駛中說 20 次，量法同上。
  4. 落地行駛中說 20 次（§4.1 的門檻）。沒過就停在這一步。
  4b. 誤觸與混淆：「鴨子聽」（和停止句、喚醒詞相近的說法）與電視、旁人說話的聲音，各放一段，記誤觸次數。誤觸的後果是停下，方向安全，但要記。
  4c. 低頭看路時（`head-look`，麥克風朝向改變）再量一次第 4 步，和抬頭時比較。
  4d. 缺口 2：任務中停掉 duck-voice，確認約 1 s 內停車、任務以 `voice_not_listening` 結束；duck-voice 沒起來時，語音出發被擋（`voice_not_listening`）。
  5. 第一趟：喚醒後說「去〈2 m 內的地點〉」。聽複誦，人跟在旁邊；**等複誦說完**，在空檔說停止句，確認車沒動、任務以 `cancelled` 結束。
  6. 再一趟走到點：頭抬到對話姿勢、不自己講話。
  7. 說「回家」：充電座還沒到位時，確認只走到座前、`docked: false`、沒有倒退。
  8. 共用電源時記 throttled 和舵機電壓（既有規則）。

## 7. 明確不放寬的事

- **沒人看著也能去，這一版不做。** 要等鏡頭避障（ADR-0029）與定位修正（標籤或其他方式，ADR-0002）都在實機上過關，之後**另外問使用者**。不因為這份 ADR 合併就放寬。
- 距離與誤差上限（σ 0.30 m、10 m）不因為用說的而放寬。
- 「人優先、導航讓」不變：任何人的停止都有效，任務不搶回車。
- 安全判斷（電壓、緊急停止、IMU、禁區）照舊在鴨子本機，Nous 沒有任何工具能關掉。
- 充電座沒驗過之前，不倒退進座、不宣稱已在充電。

## 8. 隱私

- duck-link 上只有地點 id，沒有座標、地圖、路線。
- 地點名稱和 id 的對照、真實地圖，都不進 repo、commit、PR、共用筆記。
- 停止句用本機關鍵詞偵測，和喚醒詞一樣：沒觸發的音訊不寫檔、不進 log、不外傳（ADR-0003 §6）。
- 測試只用合成地圖與合成語音 fixture，標成 mock。

## 9. 驗證層級（本文）

- 這份是設計，沒有程式。
- 引用的現況都是單元測試＋假 duckd（mock）的層級：`tapgo` 的檢查、鎖、時間上限，以及 `head-look` 的介面與導航端（#298）。
- 靠座流程只在平面運動學模擬跑過。
- **沒有上過 Pi，也沒有上過實機。**
