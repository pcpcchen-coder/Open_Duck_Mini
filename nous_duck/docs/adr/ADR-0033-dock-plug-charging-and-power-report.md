# ADR-0033：用充電座的智慧插座判斷「充電中」，以及電量的完整回報

- 狀態：**提議（未採用）**。O 線 2026-12-24 起草，整合線同意方向（判斷放 Nous、`dock_power` 只新增不升版號、逾時算「不知道」不算「沒在充」、插座訊號不當倒退進座時的即時停止訊號、不說百分比、安全判斷不讀充電訊號）。§8 的題目還沒問使用者。
- **前提（目前未確認）**：充電座那顆插座要**有功率計量**，而且中控要**走區網輪詢**讀它。這兩件事都還沒看過。如果插座沒有計量，這份設計要整個重來；如果只能走雲端（至少 5 分鐘一次），回充確認（§6）就不實用。
- 這份文件定案時**沒有讀插座的程式**：這一批只有本文與 duck-link schema（`nous_duck/protocol/`）。duckd、AIOS、導航、控制台的實作另開 PR（§9）。
- 日期：2026-12-24
- 相關：
  - [ADR-0004](ADR-0004-docking-and-charging.md)：充電座；「已充電」以電氣訊號為準。§4 不加電流感測（2026-11-26 使用者決定）。
  - [ADR-0012](ADR-0012-low-battery-return-interaction.md)：電量等級與電壓對照表（§3.5）、快沒電時眼睛警示（2026-12-05 補充）。
  - [ADR-0018](ADR-0018-docked-interaction.md)：坐在充電座上。
  - [ADR-0031](ADR-0031-awake-head-up.md) §2.6：沒有充電量測時少了的五種保護。
  - [ADR-0032](ADR-0032-voice-go-to-attended.md) §2.4、§2.4.1：回家＝回充電座；上實機前的缺口（第 3 項是鴨子側的充電量測）。
  - AIOS `docs/12_SmartHome_Integration_Plan_2026-10.md`：Nous 怎麼接家裡的智慧家庭中控（HomeBridge）。

## 1. 背景與使用者的話

使用者 2026-12-24（整合線轉述）：充電座的電源是一顆 AC 110 V 轉 DC 5 V 3 A 的變壓器，插在一顆 Tuya 智慧插座上；那顆插座在家裡的智慧家庭中控裡有名字。「你可以透過監控這個智慧插座，知道鴨子有沒有成功的接上充電」，並且要做出「充電中」的狀態，使用者問鴨子的電量時，要能完整回報所有電壓現況（舵機、Pi、充電狀態等等）。

本文件與程式裡，那顆插座一律叫 **`dock_plug`**，家裡的中控叫「中控」。插座在中控裡的真實名稱與設備 ID、中控的位址與權杖只放 Nous 本機設定，不進 repo（[CLAUDE.md](../../../CLAUDE.md) 的隱私規則）。

## 2. 現況（查證過的，2026-12-24）

### 2.1 插座怎麼讀

```
Tuya 插座 ──(區網或 Tuya 雲端)──► 中控（Mac 上，自己背景輪詢）──REST v1＋權杖──► Nous 的 HomeBridge
```

- 中控是 SmartHomeAI（AIOS docs/12）。Nous 端的整合是 **HomeBridge**（AIOS `server/home/`），讀 `GET /api/v1/home` 或單一設備 `GET /api/v1/devices/{id}`。Nous **程式上讀得到**那顆插座；實際上權杖有沒有設、插座有沒有匯入中控，O 線沒看（不讀金鑰與設定）。
- 中控對插座的讀值（看的是正在跑的那份中控程式，不是設定）：插座的 Tuya 對應表裡有 `cur_power`、`cur_current`、`cur_voltage`、`add_ele` 才會有**功率（W）**、電流（mA）、市電電壓（V）、累積用電（kWh）。另外有開關狀態、`available`、`fresh`（90 秒內才算新）、讀值時間（**中控收到的時間，不是插座量測的時間**）、讀值來源（區網／雲端）。
- **有些 Tuya 插座沒有計量**，那就只知道開關，判斷不了充電。這顆有沒有，要看中控畫面（§7 第 0 步）。
- 更新頻率：中控背景輪詢，區網預設 **35 秒**一次（每台可在中控設 15 秒～1 天）；走 Tuya 雲端控制路徑的設備**至少 300 秒**一次。中控有 `POST /devices/{id}/refresh`（立刻讀一次，不開關插座）和 **30 天的讀值歷史**。
- 端到端延遲（推估，未量）：中控輪詢 0～35 s＋Nous 讀中控（建議 10 s 一次）→ 最壞約 45～50 s。
- 讀不到時：插座離線 → 中控 `available: false`、讀值變過期或沒有；中控連不到 → HomeBridge 回 `timeout`／`unreachable`／`auth` 等錯誤。AIOS 的慣例是讀值為 null 時說「沒有讀值」，不說 0。

### 2.2 鴨子端量得到什麼

| 項目 | 現況 |
|---|---|
| 舵機那一路 | duck-link `state.battery.voltage_v`：舵機控制器過濾後的各顆中位數，0.1 V 一格，負載下讀的。**只有 duckd 握著舵機匯流排時才有**；頭放鬆、放開匯流排、控制台借走時是 `source: none` |
| 電量預警 | duckd `battery_watch.py`：10 s 中位數、持續 30 s、遲滯 0.15 V；預警 7.2 V（設定頁可調 6.8～7.8）、拒絕 6.6 V（不能調）。**只在 duckd-ctl 看得到，duck-link 沒有** |
| 履帶驅動舵機 | 每顆的電壓只在 duckd 裡；低電壓停車預設 7.3 V（`--drive-low-voltage-stop-v`） |
| 充電 | `battery.charging` 與 `awake.docked_charging` 永遠是 null（鴨子側沒有充電量測） |
| Pi 那一路 | **沒有電壓數值**。Pi 4 只有韌體的欠壓／降頻旗標（`get_throttled`：bit 0 現在欠壓、bit 16 開機以來欠壓過、bit 2／18 降頻）。`vcgencmd measure_volts` 量的是晶片的核心電壓，不是 5 V 輸入；能讀 5 V 輸入的 `pmic_read_adc` 是 Pi 5 才有。duck-link 目前沒有這些旗標，只有 duckd-ctl 與設定頁有 |
| Pi 的電池 | 現在 Pi 和舵機**共用同一顆 2S**（K 線 2026-12-11 的判讀；O 線沒上機核對）。使用者打算之後給 Pi 第二顆 2S，**那顆完全沒有量測** |
| 溫度 | `state.temperature_c.cpu`、`servo_max` |

AIOS 的 `app.duck.status` 現在給模型的只有 `battery: {voltage_v, source, charging: null}`，沒有讀值多舊、沒有預警等級、沒有欠壓旗標。被問「鴨子還有多少電」時，模型只能看到一個電壓數字，很可能自己換算成百分比。

## 3. 決定一：判斷放在 Nous，用 duck-link 告訴鴨子

- **鴨子不連中控**、不拿中控的權杖（鴨子不該自己連智慧家庭；權杖只留在 Nous 本機核心，AIOS docs/12 §5）。
- Nous 端新增一個監看模組，每 10 s 讀一次那**一台**設備，依 §4 分類，用新指令 **`dock_power`** 送給鴨子（每 10 s 一次，狀態改變時立刻送）。
  - 旗標 `NOUS_DUCK_DOCK_PLUG`（預設關）。要讀哪一台由本機設定 `NOUS_DUCK_DOCK_PLUG_DEVICE` 指定。關著時不讀、不送，行為和現在一樣。
- 協定：照 [`protocol/README.md`](../../protocol/README.md) 的版本規則「只新增」，`protocol_version` 維持 `"0.1"`（細節見 README 的「充電座插座與電量回報」一節）：
  - `hello.dock_power: true`（鴨子才有）：收得下 `dock_power`。**Nous 只送給帶了它的鴨子**。舊的 duckd 驗不過 schema 回 `ack rejected invalid`；用了新 schema、還沒實作的 duckd 回 `unsupported`。兩種都不是假成功。
  - 指令 `dock_power` 的 params：`state`、`watts`、`plug_on`、`reading_age_s`、`source`、`why`。**沒有**設備 ID 或名稱的欄位。
  - `reading_age_s` 是中控時鐘上「中控收到讀值」到「Nous 送出」的秒數；鴨子用自己的接收時間減掉它，**不跨機器比牆上時間**。
- **過期**：鴨子 **30 s** 沒收到 `dock_power`（連漏 3 次），或與 Nous 斷線，`battery.charging` 就變 `null`（`charging_why: expired`），**不是** `false`。Nous 讀到中控的讀值超過 90 s（中控自己的「新」的門檻）就送 `unknown`／`stale`。
- 為什麼用指令、不放 heartbeat：heartbeat 是租約（500 ms），把插座的資料混進去，租約失效和插座失效會糾纏在一起；指令有 ack，鴨子也能照實回報最後一次是什麼時候收到的。

## 4. 決定二：充電狀態

### 4.1 Nous 端：插座分類

門檻**全部是設定值、暫定、未量測**（放 Nous 本機設定，可調）。依據只有「5 V 3 A 變壓器輸出最多 15 W、空載通常不到 0.5 W」的一般常識。很多插座在 5 W 以下量得不準，這也要量過才知道。

| `state` | 條件（暫定） | 意思 |
|---|---|---|
| `drawing` | 讀值新（≤ 90 s）、插座開、`watts ≥ 2.0 W` 連續 2 筆 | 變壓器在供電給某個東西 |
| `idle` | 讀值新、插座開、`watts < 1.0 W` 連續 2 筆 | 變壓器空載：沒有鴨子、沒接觸好、或鴨子關機且充飽 |
| `plug_off` | 讀值新、插座開關是關的 | 充電座沒電 |
| `foreign_load` | `watts > 20 W` | 超過這顆變壓器吸得到的上限：插座上接了別的東西 |
| `unknown` | 離線、過期、沒有功率讀值、中控連不到、介於 1.0～2.0 W（保留前一個分類最多 60 s 之後變 unknown） | 不知道（`why` 說原因） |

### 4.2 鴨子端：`battery.charging`

| `charging` | 條件 | Nous 怎麼說 |
|---|---|---|
| `true` | 插座 `drawing`，且鴨子不在行駛中的任務裡；導航定位在離充電座 1 m 以外時改 `null`（`away_from_dock`，矛盾就當不知道） | 「充電座有在供電，我應該在充電。」不說充了幾成 |
| `false` | 插座 `idle` 或 `plug_off`（讀值新） | 「現在沒有在充電。」`plug_off` 加「充電座那顆插座是關的」。**不說「不在座上」**：空座和「在座上但沒接觸好」插座分不出來 |
| `null` | `unknown`、`foreign_load`、30 s 沒收到、斷線、旗標沒開 | 「我現在不知道有沒有在充電」，加上原因 |

**充飽分不分得出來：目前分不出來，要量過才知道。**鴨子關機時，充電板充飽後應該會停，功率掉到接近空載，但那和「推出座」一樣是 `idle`。鴨子開機時 Pi 和舵機一直在用電，充電板可能永遠不會停，功率停在鴨子的耗電附近。量了 §7 的第 5 步才知道有沒有分得出來的平台。量之前**不做 `charge_complete`**。

### 4.3 插座知道的、不知道的

- 知道：充電座那顆變壓器有沒有在用電、用多少。
- **不知道**：電流進了哪顆電池（Pi 換第二顆電池之後，充電座充不充得到它也不知道）、充到多少、淨充電是正還是負（鴨子邊充邊用時）、電池老化。這些只能靠舵機那一路的電壓趨勢（頭出力時才有讀值）間接看。

## 5. 決定三：插座訊號不進任何安全判斷

- 低電壓（6.6 V 拒絕、7.2 V 預警、履帶 7.3 V 停車）、過熱、通訊中斷、跌倒、禁區，**全部不讀** `charging`／`dock_power`。在充電中也照樣擋、照樣停。duckd 的實作要有行為測試和靜態檢查固定這一點（§9 批 2）。
- 插座訊號只會讓鴨子**說**「在充電」，不會讓鴨子**多做**什麼：不放寬任何門檻、不打開 `--dock-installed`、不讓鴨子自己離座。
- **不用它來切換座上的頭頸範圍**（ADR-0018）：訊號慢又可能是「不知道」，不知道時照不在座上算，範圍就不會收緊。座上範圍要靠導航的座上位姿或人確認。

## 6. 決定四：和回充流程的關係

- 倒退進座時，導航在迴圈裡等鴨子側的充電訊號才停（`navigator.py` 的 `_dock_back_step`）。插座延遲數十秒，**不能**當這個即時訊號：等它來，鴨子早就倒退超過觸點平面了。所以 `SensorFrame.charging` 仍然只接鴨子側的量測（目前沒有），倒退段的判斷不變。
- 建議 C 線的接法（細節由 C 線定、使用者決定）：
  1. 倒退段走完、到了觸點平面卻沒有即時訊號 → 照 [#324](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/324) 記「可能在座上」（`maybe_on_dock`）。
  2. 開一個**確認窗**（暫定 60 s，設定值；中控走區網 35 s 輪詢時才有意義）：只採信「接收時間減 `reading_age_s` 晚於倒退段結束」的 `drawing`。出門前在座上充電留下的舊 `drawing` 不算。
  3. 窗內確認 → 任務結束時 `data.docked: true`、`data.charging_signal: "dock_plug"`（不是 `"electrical"`），並送 `docked`、`charging_started`（`data.signal: "dock_plug"`）。
  4. 窗內沒確認 → 照現在的 `dock_failed`（`no_charging_signal`），「可能在座上」保留。之後才來的 `drawing` 只送 `charging_started`，**不改寫已經結束的任務結果**。
- 能縮短延遲的選項：倒退結束時請中控立刻讀一次（`refresh`）。**使用者同意之前不呼叫**（§8 第 4 題）。

## 7. 要使用者配合量的數字

都是**看**插座的讀值（中控畫面或歷史曲線）。**不開關插座**。會讓鴨子出力或開關機的步驟屬於 A 線，要使用者當場同意；共用電源時照規則記 throttled 與舵機電壓。

| 步驟 | 使用者要做什麼 | 大約多久 | 會不會動到鴨子 |
|---|---|---|---|
| 0 | 打開中控畫面，找到那顆插座：有沒有「功率」？讀值來源是「區網」還是「雲端」？背景更新多久一次？看功率的歷史曲線，12-24 推進去那次有沒有一段功率上升（記下大概幾 W、持續多久）。截圖或口頭回報就好，不用改任何設定 | 5 分鐘 | 不會 |
| 1 | 空座：變壓器插著、鴨子不在座上，看功率 5 分鐘 | 5 分鐘 | 不會 |
| 2 | 鴨子**關機**，用手推進座，看前 10 分鐘的功率 | 10 分鐘 | 推動鴨子，不開機 |
| 3 | 鴨子在座上**開機**（Pi 開、頭放鬆），看 10 分鐘 | 10 分鐘 | 開機（A 線，當場同意） |
| 4 | 鴨子在座上，頭抬起來出力（醒著時段的樣子），看 10 分鐘 | 10 分鐘 | 舵機出力（A 線，當場同意） |
| 5 | 一直放到充飽：關機一次、開機一次，記功率什麼時候掉下來、掉到多少 | 各數小時（5000 mAh 的 2S 用 5 V 3 A 充，推估 3 小時以上，未量） | 第二次要開機（A 線） |
| 6 | 從座上推出來，記多久之後功率掉回第 1 步的數字 | 2 分鐘 | 推動鴨子 |

量到之後依實際數字定 `drawing`／`idle`／`foreign_load` 的門檻與確認窗長度，寫進 `docs/validation/`。

## 8. 要使用者決定的事

| # | 題目 | 選項 | 建議 |
|---|---|---|---|
| 1 | 插座有沒有計量、走區網還是雲端 | 不是決定，是 §7 第 0 步要看的 | 沒有計量就建議換有計量的插座，本文重來 |
| 2 | 插座訊號算不算「電氣確認」（影響眼睛的 `charging` 表情和 `docked` 事件；`docs/eye_expressions.md` 第 22 列寫「只有電氣確認在充電才顯示」） | 甲：算，標來源 `dock_plug`，說法加「充電座有在供電」；`docked` 只在確認窗或導航的座上位姿成立時送。乙：不算，只在控制台與 Nous 的回答裡說 | 甲 |
| 3 | 電量要不要說百分比 | 甲：不說，只說電壓與等級。乙：說「粗估約 X 成」，註明是 ADR-0012 §3.5 的代表值表、誤差約 ±20%。丙：等站立放電實測後再說 | 甲 |
| 4 | 回充時能不能請中控立刻讀一次插座（`refresh`：不開關插座、不改設定，但中控會多連一次插座） | 甲：可以，每趟回充最多一次。乙：不行，只等中控自己輪詢 | 甲 |
| 5 | 中控讀這顆插座的間隔 | 甲：維持 35 s（確認窗約 60 s）。乙：使用者自己在中控改成 15 s（確認窗可縮到約 30 s） | 先甲，量過第 6 步再看 |
| 6 | 那顆插座專用給充電座 | 同意／不同意 | 同意；不專用的話，小負載會被誤判成充電中 |

## 9. 分批

| 批 | repo | 內容 | 誰 | 驗收（mock 層級） |
|---|---|---|---|---|
| 1 | 本 repo | 本文＋duck-link 只新增（`hello.dock_power`、指令 `dock_power`、`state.battery` 新欄位、`state.pi_power`、事件的 `data.signal: dock_plug`）＋範例與 schema 測試＋README 中英 | O 線 | schema 測試 |
| 2 | 本 repo | duckd：§10 的規格 | A 線 | 單元測試＋假 Nous |
| 3 | AIOS | Nous 端插座監看（旗標預設關）：讀單一設備、分類、送 `dock_power`；假中控 fixture 測試 | O 線 | 單元測試＋假中控＋假 duck-link |
| 4 | AIOS | 唯讀工具 `app.duck.battery`（§11） | O 線 | 單元測試 |
| 5 | 本 repo | 回充確認窗與 `docked` 事件（§6） | C 線 | 單元測試＋假 duckd |
| 6 | 本 repo | 控制台顯示（J 線）、眼睛休息時的 `charging` 表情（等 §8 第 2 題） | J 線、A 線 | 單元測試＋無頭瀏覽器 |
| 7 | 本 repo | `docs/validation/` 紀錄與「要真的能用，使用者要做什麼」 | O 線 | — |

批 2～4 要等使用者確認插座有計量（§7 第 0 步）。

## 10. 給 duckd 的規格（批 2，A 線實作）

**收 `dock_power`**
- `hello` 帶 `dock_power: true`。
- 收到就回 `ack accepted`（只代表收到，不代表確認在充電），記下報告與接收時間（`time.monotonic()`）。
- **不是動作指令**：任何模式下都收，包括 `paused`、`estop`、`controller_active`、頭停放中、休息時段（不放進 `REST_GUARDED_ACTIONS`）、語音任務中。不算控制權、不續租約、不改 `control_source`、不回 `busy_mission`。它不動任何舵機。`ttl_ms` 照一般指令（過期回 `expired`）。

**`state.battery`**（新欄位都可省略；舊欄位不變）

| 欄位 | 怎麼算 |
|---|---|
| `reading_age_s` | `battery_watch.status()["reading_age_s"]` |
| `alert_level` | `battery_watch` 的 `ok`／`warn`／`critical`；故意不叫 `level`，ADR-0012 §8 的 `level` 是還沒做的 L0～L4 |
| `warn_v`、`refuse_v` | `battery_watch` 的門檻 |
| `charging` | §4.2 的表 |
| `charging_source` | `"dock_plug"`；沒有報告時 null |
| `charging_age_s` | 現在 −（接收時間 − `reading_age_s`） |
| `charging_why` | `charging` 是 null 時：`not_supported`（沒收過任何報告）、`expired`（超過 30 s）、`plug_unknown`、`foreign_load`、`away_from_dock` |
| `dock_power` | 最後一次報告原樣＋`received_age_s` |

`awake.docked_charging` 跟著 `battery.charging`。

**`state.pi_power`**
- 每 10 s 讀一次 `get_throttled`，用現有的 `read_throttled`；**不要每一拍都讀**，`vcgencmd` 是子行程。
- 輸出各個旗標、`raw`、`source`、`age_s`。
- `supply` 是 duckd 的設定值（啟動參數或設定檔），預設 `unknown`。使用者確認接法後才改成 `shared_servo_battery`；裝了第二顆電池後改成 `separate_unmetered`。
- **沒有電壓欄位**：schema 不收。

**事件**
- `charging` 從非 true 變 true 時送 `charging_started`，從 true 變 false 時送 `charging_stopped`，`data: {signal: "dock_plug", watts}`。
- 變成 null **不送** `charging_stopped`（不知道不等於停了），只在 state 照實寫。
- 開機後的第一筆報告如果就是 drawing，照樣送 `charging_started`。
- 同一個狀態不重送。

**測試要求**
1. 從 `idle` 到 `drawing` → `charging: true`，送一次 `charging_started`；回到 `idle` → `charging: false`，送一次 `charging_stopped`。
2. 30 s 沒報告、斷線、`unknown`、`foreign_load` → `charging: null`，原因正確，**不送** `charging_stopped`。收到 `drawing` 但 `charging_age_s` 超過 90 s → null（`plug_unknown`）。
3. 導航定位在離座 1 m 外卻是 `drawing` → null（`away_from_dock`）。
4. **安全隔離**：`charging: true` 時，低於 6.6 V 照樣拒絕動作；`battery_watch` 照樣預警；履帶 7.3 V 照樣停車；過熱照樣擋。外加靜態檢查：`battery_watch.py`、`limits.py`、`tracks.py`、`fall.py`、`arbiter.py` 不引用 `charging`／`dock_power`。
5. `pi_power` 在讀不到 `vcgencmd`（不是 Pi）時，全部是 null、`source: none`，不丟例外。
6. 每一則送出的 state、ack、event 都通過 schema（duckd 既有的驗證）。
7. `estop`、`paused`、操作員接手中、任務中收到 `dock_power` 都回 `accepted`，而且 `control_source` 與租約不變。

## 11. 電量回報（批 4，AIOS `app.duck.battery`）

- 唯讀工具（effect `read`），**不塞進** `app.duck.status`：`status` 的 data 已經逼近 AIOS 的 4096 bytes 上限。
- 資料有兩個來源：
  - 鴨子的 state：舵機、Pi、`charging`。
  - Nous 自己讀的插座：就算鴨子斷線，插座那一項也還能報。
- 每一項都附來源與多久前；量不到的照實寫量不到。
- **一句話版本**（例）：
  - 「舵機電池 7.8 伏，正常；Pi 供電正常；充電座有在供電，應該在充電。」
  - 「舵機電池現在讀不到（頭在休息，沒握著匯流排）；Pi 開機以來欠壓過；不知道有沒有在充電，充電座插座 3 分鐘沒更新。」
- **完整版本**：
  1. 舵機那一路：電壓（各顆中位數、0.1 V 一格、負載下讀的）、等級、預警與停機門檻、幾秒前。讀不到時說原因。
  2. Pi 那一路：照實說「Pi 4 沒有電壓讀值，只有欠壓旗標」：現在有沒有欠壓、開機以來有沒有、有沒有降頻。共用電池時說「Pi 和舵機用同一顆電池，電量看第 1 項」；`separate_unmetered` 時說「Pi 那顆電池沒有量測」。**工具結果和模型規則都不能讓模型推出 Pi 的電壓或電量數字**。
  3. 充電：充電中／沒在充／不知道（原因）、插座功率、讀值多舊、來源。不說充到幾成。
  4. 溫度：CPU、舵機最高溫。
- **百分比**：照 §8 第 3 題。決定之前不說。

## 12. 後果

- 有了插座之後**補得上**的缺口：
  - ADR-0032 §2.4.1 第 3 項：部分補上，只能事後確認、有延遲。
  - ADR-0031 §2.6 第 4 項：`charging` 狀態與表情。
  - ADR-0031 §2.6 第 1 項：部分補上，觸點被拉開時，數十秒後知道充電中斷，但來不及停止動作。
  - ADR-0012 §3.4：只有確認在充電才重設等級。充電中這一半補得上，充飽補不上。
- **仍然補不了**的缺口：
  - 哪一顆電池在充、充到多少、淨充電的正負、電池老化。
  - 座上的頭頸範圍（§5）。
  - 對位精度、打滑、倒退沒鏡頭：和插座無關。
- 這顆插座要專用；有人在上面多接東西，小負載分不出來（§8 第 6 題）。
- 中控或 Nous 停了，鴨子只會變成「不知道有沒有在充電」，其他行為不受影響。

## 13. 驗證層級

本文定案時（批 1）：**只有 schema 單元測試**（`nous_duck/protocol/tests`），加上 duckd、導航、模擬的既有測試照跑（它們用同一份 schema）。沒有讀插座的程式、沒有連過中控或 Nous、沒有上 Pi、沒有實機。所有門檻都是暫定、未量測。
