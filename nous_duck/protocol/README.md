> [繁體中文](README.md) | [English](README.en.md)

# ② duck-link 協定（protocol）

狀態：**v0 草案可用**（2026-11-25）：[`schemas/duck-link.v0.schema.json`](schemas/duck-link.v0.schema.json)、合法與不合法範例、schema 測試（層級：單元測試）。欄位仍可能變動；隱私設定文件的 schema 還是規劃中。兩端實作見[夥伴功能分步進度](../docs/companion/steps.md)。

## v0 內容（2026-11-25）

| 路徑 | 內容 |
|---|---|
| [`schemas/duck-link.v0.schema.json`](schemas/duck-link.v0.schema.json) | 單一檔案，六種訊息：`hello`、`heartbeat`、`command`、`ack`、`state`、`event`；`protocol_version` 固定 `"0.1"`（2026-11-29 加了可省略的 `hello.moves`，見下面） |
| [`examples/valid.jsonl`](examples/valid.jsonl)、[`examples/invalid.jsonl`](examples/invalid.jsonl) | 每行一則訊息；兩端測試共用 |
| [`tests/test_schema.py`](tests/test_schema.py) | 合法範例全部通過、不合法範例全部被拒；確認協定裡沒有關扭力、重開機、寫偏移這類操作 |

```bash
uv run --no-project --with jsonschema --with pytest python -m pytest nous_duck/protocol/tests -q
```

v0 的重點：

- **傳輸**：WebSocket 文字框，一框一則 JSON。鴨子是 client，連自己的 `127.0.0.1:<port>/duck-link`，由 SSH 通道接到 Mac 的 loopback（[ADR-0009](../docs/adr/ADR-0009-duck-link-transport-and-command-bridge.md) §2.1）。
- **租約**：Nous 每 500 ms 送 `heartbeat`；鴨子 1.5 s 沒收到就停下動作、送 `link_lost`。
- **指令**（`action`）：`settings_get`、`settings_change`（2026-12-04）、`status`、`stop`、`resume`、`walk`、`look`、`track`、`gesture`、`express`、`antennas`、`sound`、`presence`、`where`、`places`、`mission_status`、`go_to`、`find_person`、`return_home`、`follow_me`、`wait_here`、`cancel_mission`、`dock_power`（2026-12-24，ADR-0033 提議）、`move`（ADR-0034）、`errand_*`（ADR-0035，見[委託單](#叫人起床的委託單2026-12-24不升版號)）、`light`（2026-12-27，見[鴨子燈](#鴨子燈2026-12-27不升版號)）、`show`、`show_off`（2026-12-30，見[投影](#把畫面投影在地面上2026-12-30不升版號)）。
- **`presence`**：Nous 語音工作階段的真實狀態（`idle`／`wake`／`listening`／`thinking`／`speaking`／`working`／`error`／`sleeping`），鴨子依此做眼睛、頭、天線的動作。
- **`track`**：視覺或聲音連動的頭部（可選身體）跟隨，在鴨子本機計算；Nous 只開關。
- **`capabilities`**：每項能力回報 `available`／`degraded`／`unsupported`／`mock`。硬體沒裝或沒驗證過，不能回 `available`。
- 模擬或 mock 的一端，`hello` 與 `state` 必須帶 `mock: true`。

## 版本規則：什麼時候可以不升版號（2026-12-21 寫明）

[CLAUDE.md](../../CLAUDE.md) 的規則是「改協定先改 schema 並升版」。v0 之後幾次「不升版號」都是例外，以前只在各段各自說明理由；這裡把例外的條件寫成一條規則，之後的變更照這條判斷。

**為什麼現在不升版號**：兩端遇到不認得的 `protocol_version` 都不收——AIOS 會斷線；duckd 會丟掉那則訊息，丟掉 `heartbeat` 就會因租約到期而停下。所以升版號要先有版本協商；在那之前，升版號等於「新舊兩端完全不能連」。

**可以不升版號的變更**（「只新增」），三個條件都要成立：

1. **只加，不改、不刪**：只新增可省略的欄位、新的指令（`action`）、新的事件名稱，或在列舉裡**新增**值。已有欄位的型別、意思、單位、必填與否都不變；已有的列舉值不改名、不移除、不換意思。
2. **舊的一端收到新東西時，結果只會是「沒做」或「不知道」，不會是假成功**。依位置分成三種：
   - **舊的一端會忽略的位置**（`hello` 這一層沒有 `additionalProperties: false`）：新欄位被忽略，行為和以前一樣。
   - **舊的一端會整則拒收的位置**（例如 `command.params`、`ack.reason` 這種封閉的列舉）：要寫明拒收之後會怎樣，而且必須落在下面兩種之一：
     - 送出的一端先確認對方支援才送（例如 `express.until` 只送給 `hello` 帶了 `speech_emotions` 的鴨子）；或
     - 收到的一端丟掉那則訊息後，結果是「不知道」而不是成功。以 `ack` 為例：舊的 Nous 驗不過新的 `reason`，整則 ack 丟掉，指令等不到 ack 就逾時，工具結果是 `unknown`（「指令已送出，但鴨子沒有在時限內回覆，結果不明，請看一下鴨子。」），不會說成功，也不會說沒執行。
   - **只有新的一端會送的東西**：舊的一端不會遇到，但上面兩條一樣要成立。
3. **安全判斷不靠新欄位**：鴨子本機的安全檢查（跌倒、過熱、低電壓、通訊中斷、禁區、在場檢查）不能因為對方是舊版就放寬。

**其他變更都要升版號**（而且要先做版本協商）：改名、移除、改型別或單位、改已有值的意思、把可省略改成必填、把開放的位置改成封閉。

**每次「只新增」都要**：在下面加一段（標「不升版號」與日期）、寫明舊的一端會怎樣、加 `examples/valid.jsonl`／`invalid.jsonl` 的例子與測試，並記在[變更紀錄](#變更紀錄)。

## 具名動作（2026-11-29，不升版號）

使用者在鴨子設定頁設定「說什麼 → 做什麼動作」（[提案](../nous_adapter/docs/voice-move-mapping-proposal.md)）。協定只加一個**舊的一端會忽略**的欄位，`protocol_version` 維持 `"0.1"`：

- **`hello.moves`**（鴨子才有、可省略）：啟用中的具名動作，每筆只有 `name`、`label`、`phrases`（使用者會說的話）。**沒有角度與時間**，那些留在鴨子（ADR-0001）。和 `gestures` 並列，不放進 `capabilities`（`capabilities` 的每一項是「能不能用」，而且放進去舊的驗證會整則拒收）。
- **對應表改了就重送 `hello`**（整份新的 `moves` 與 `gestures`），不用重連，也沒有新事件。AIOS 本來就會用重送的 `hello` 更新紀錄（`server/duck/link.ts`）。
- **執行沿用 `gesture`**：`name` 可以是動作庫的名稱，也可以是具名動作的 `name`（同一個名稱空間；具名動作也要列在 `gestures`）。
- **`label` 與 `phrases` 的字元規則**（2026-11-29）：只收字母（ASCII、漢字、假名、諺文）、數字、ASCII 空白與 `，、。！？,.!?-`，1～20 字（`$defs/move_text`）。這些字會進到 Nous 給模型的說明，所以三層（設定頁、schema、AIOS）用同一份規則與樣本：[`examples/move-text.json`](examples/move-text.json)；定義見[提案 §7.1](../nous_adapter/docs/voice-move-mapping-proposal.md)。
- **為什麼不升版號**：現在兩端遇到不認得的版本都不收——AIOS 會斷線；duckd 會丟掉那則訊息，丟掉 `heartbeat` 就會因租約到期而停下。升版號要先有版本協商，這次用不到。

## 用說的改設定與叫表情（2026-12-04，不升版號）

使用者在鴨子設定頁替設定項目與眼睛表情填「語音辨識詞」，Nous 聽到就改設定或叫表情（[ADR-0021](../docs/adr/ADR-0021-voice-settings.md)）。和具名動作一樣只加**舊的一端會忽略**的東西，`protocol_version` 維持 `"0.1"`，不放進 `capabilities`：

- **`hello.voice_settings`**（鴨子才有、可省略）：能用語音改的項目，每項 `key`、`label`、`type`（`bool`／`number`）、數字的 `min`／`max`／`step`／`unit`，以及允許的方向與說法 `directions: [{direction: down|up|off|on, phrases}]`。**不帶目前的值**。
- **`hello.voice_expressions`**（鴨子才有、可省略）：`[{name, label, phrases}]`，例如「眼睛給我愛心」→ `love`；用原本的 `express` 叫（建議 `duration_s: 5`）。
- 說法改了就重送 `hello`。
- 新指令 **`settings_change`** `{key, direction, value?}`：`value` 省略＝調一格（`step`）。沒有 `source`：來源由鴨子決定（`duck_link`）。**新指令 `settings_get`** `{keys?}`：目前的值、`effective`、最後是誰改的。
- 新的 ack `reason` **`not_allowed`**：方向不允許（例如會讓舵機動的功能「語音只能關不能開」）。隱私往寬的方向回 `privacy`，超出範圍回 `out_of_range`（不夾限）。
- 回讀：ack `accepted` 只表示寫進設定檔；`settings_get` 讀到新值而且 `effective: true` 才算 `confirmed`（ADR-0021 §5）。
- `label` 與說法用同一份字元規則（`$defs/move_text`）。

## 說話時的情緒表情（2026-12-04，不升版號）

鴨子說話時，眼睛跟著 Nous 正在說的那句話的情緒換表情（[ADR-0023](../docs/adr/ADR-0023-speech-emotion-eyes.md)）。Nous 判斷情緒，鴨子顯示：

- **`hello.speech_emotions`**（鴨子才有、可省略）：說話時可以依那句話的情緒換的表情（每個也在 `expressions` 裡）。duckd 送 `happy`、`joy`、`love`、`sad`、`sorry`、`surprised`、`curious`、`confused`、`proud`、`greeting`、`grumpy`。
- **`express` 多一個可省略的 `until: "speech_end"`**：這個表情是這段話的情緒。鴨子在進入 `speaking` 時不清掉它，說完（離開 `speaking`）就回到對話狀態的表情；還沒開始說就去了 `thinking`／`working` 以外的狀態也清掉。`duration_s` 是這句估計念多久，沒給或超過 30 秒時鴨子用 30 秒。
- **只對 hello 帶 `speech_emotions`、而且列了那個表情的鴨子送 `until`**：舊的 duckd 會拒收（`express` 的 params 不收多的欄位）。
- 不是說話情緒的表情帶 `until` 回 `unsupported`。回讀照舊：`state.expression` 讀到才算 `confirmed`。

## 喚醒後等你開口的時間（2026-12-04，不升版號）

使用者在鴨子設定頁調「喚醒後等你開口的時間」（`audio.wake_silence_s`，10～60 秒，預設 10）。計時的是 Nous（鴨子終端頁面的 `no_voice`），鴨子只是把值轉過去。和前面一樣只加**舊的一端會忽略**的欄位，`protocol_version` 維持 `"0.1"`：

- **`hello.wake_silence_s`**（兩端都可以帶、可省略，整數 10～60）：
  - **鴨子送**：使用者設的秒數。設定頁改了之後，duckd 約 1 秒內重送 `hello`（和動作清單變了一樣）；斷線重連時也會帶。鴨子沒帶時 Nous 用自己的預設（10）。
  - **Nous 送**：它**現在在用**的秒數（回讀）。收到鴨子帶不同值的 `hello` 後，從**下一次喚醒**開始用（正在進行的通話不變），並重送自己的 `hello` 帶新值。Nous 沒帶＝不支援這一項。
- **生效判斷**：Nous 回報的值和鴨子送出的一樣，設定頁才顯示「已生效」；Nous 沒連上、沒回報（舊版）、或回報的值不同時，照實顯示原因。
- **隱私代價**：時間越長，誤喚醒時麥克風聲音送到 Nous 的時間也越長；設定頁的說明寫了這一點。

以下「預計內容」是 2026-11-12 的原規劃，保留當紀錄；v0 把 command／state／event／mission 合成一個檔案。

## 用說的叫鴨子去家裡某處：ack 原因（2026-12-21，不升版號）

[ADR-0032](../docs/adr/ADR-0032-voice-go-to-attended.md)：使用者在鴨子旁邊用喚醒詞叫它「去〈地點〉」「回家」。`go_to`／`return_home` 被拒絕時，使用者要聽到**為什麼**，原本的 `ack.reason` 列舉不夠分。照上面的[版本規則](#版本規則什麼時候可以不升版號2026-12-21-寫明)只在 `$defs/reason` **新增** 10 個值，`protocol_version` 維持 `"0.1"`。

**原則**（整合線 2026-12-21 定）：語意真的相同才沿用現有值；使用者要聽到不同說法的，各給一個新值。duckd／tapgo 的精確代碼放 `ack.detail`（純文字，給人看記錄用；Nous **不靠它選話**）。不另外開 `data.code` 這種私下約定。下面的對應表由 A、B、C 三線定案（2026-12-21 A、C 線都已同意）。

新增的值：

| `reason` | 什麼時候 | 使用者聽到的意思 | 精確代碼（放 `detail`） |
|---|---|---|---|
| `not_present` | 在場檢查沒過：不是本機喚醒詞開始的對話、這段沒收到 presence、租約不正常。（舊版 duckd 還包含「喚醒超過 10 分鐘」，2026-12-28 拿掉） | 要在鴨子旁邊用喚醒詞叫它才會出發 | `not_present` |
| `voice_not_listening` | 停止句現在聽不到（duck-voice 沒在聽）。目前 duckd 在 ack 時不判斷，只在出發後以 `mission_failed` 出現；值保留給 ack 用 | 鴨子現在聽不到「停」，先不出發 | `voice_not_listening` |
| `no_path` | 走不到或那裡站不下 | 從這裡走不到那裡 | `no_path`、`unknown_area`、`not_standable`、`outside_map`、`blocked_goal` |
| `forbidden` | 目的地在禁區或太靠近禁區 | 那裡是禁區 | `forbidden` |
| `too_far_distance` | 路徑超過距離上限（10 m） | 太遠了，超過能走的距離 | `too_far_distance` |
| `too_far_uncertain` | 只靠里程，走到一半位置就會估不準（σ 上限 0.30 m） | 太遠了，走過去會不知道自己在哪 | `too_far_uncertain` |
| `dock_not_installed` | 回充功能還沒開（duckd 啟動時沒有加 `--dock-installed`；要實機回充驗過才打開）：`return_home` 直接拒絕，不走到座前（使用者 2026-12-21 決定，ADR-0032 §2.4） | 充電座還沒設定好，我還不能自己回去充電 | `dock_not_installed` |
| `no_dock` | 控制台沒有設定充電座的位置 | 地圖上沒有充電座的位置 | `no_dock` |
| `already_there` | 已經在目的地（回充例外：已經在座前不算，照樣轉身、倒退） | 已經在那裡了 | `already_here` |
| `cancelled` | `tapgo check` 還在跑時收到 Nous 的 `stop`，這一則被後來的停止取消（和 `paused` 不同：`paused` 是鴨子現在的狀態，語音任務不看它，下次照樣可以叫它出發） | 剛剛叫停了，這次不出發 | `cancelled` |

沿用現有值（語意相同）：

| 現有 `reason` | 精確代碼（放 `detail`） |
|---|---|
| `busy_mission` | `busy` |
| `controller_active` | `operator_driving` |
| `not_localized` | `pose_unknown`、`pose_stale`、`not_localized` |
| `unknown_name` | `unknown_place` |
| `unsupported` | `navigation_off` |
| `low_battery` | `low_voltage` |
| `hardware_fault` | `voltage_unknown`、`throttled`、`head_not_engaged` |
| `estop_latched` | `estop` |
| `internal` | `check_failed`、`check_timeout`、`lock_unreadable`、`duckd_unreachable`、`usage`（tapgo 參數錯誤） |

- **舊的 Nous 收到新的值**：驗不過 schema，整則 ack 丟掉；指令等不到 ack 逾時，工具結果是 `unknown`，不會說成功。舊的 duckd 不會送新的值。
- **出發後的失敗**（`mission_failed`）用 `event.reason`，它本來就是開放的 name 格式，不受這張表影響。`reason` 直接放導航或 duckd 的代碼：導航（`duck_nav/navigator.py` 的 `FAIL_REASONS`）有 `door_closed`、`lost`、`blocked`、`forbidden`、`timeout`、`fell`、`cancelled`、`dock_failed`、`undock_failed`（2026-12-24 補：出座往前開滿時間上限還沒開出，`data.detail: undock_timeout`、`data.moved_m`；刻意不用 `dock_failed`）；duckd（`duckd/voice_mission.py`）有 `announce_timeout`（複誦 10 s 內沒播完，不出發；同名的 `data.announce_timeout: true` 旗標也會出現在之後的結束事件裡）、`nav_start_failed`（開不了 `tapgo run`）、`mission_not_started`、`conversation_ended`、`voice_not_listening`、`nav_exited`、`nav_bad_output`。這份清單是舉例，之後新增的代碼照樣是 name 格式，細的原因在 `data.cause` 或 `data.detail`（例如停止句：`cancelled`＋`data.cause: local_voice`）。
- **兩個 `cancelled` 不一樣**：ack 的 `reason: cancelled`＝這一則 `go_to`／`return_home` 在路線檢查途中被 `stop` 取消，**沒有受理、沒有 `mission_id`、車沒動**；事件 `mission_failed` 的 `reason: cancelled`＝已經受理、出發後的任務被取消（停止句、控制台、Nous 的 `cancel_mission`），細的原因看 `data.cause`。Nous 用訊息類型（ack 或 event）分辨，不會混在一起。
- **回充的確認**（ADR-0033 §6，2026-12-24）：停下後開確認窗時送**一次** `mission_progress`，`data` 帶 `phase: "dock_confirm"`、`attempt`、`window_s`（沒有 `phase_change`）；窗內其他進度、`mission_failed` 與 `mission_status` 的 `phase` 都是 `docking`，所以每看到一次 `dock_confirm` 就是一個新的窗。Nous 只從這一則 `mission_progress` 開始補讀。確認到時 `docked` 帶 `data.signal: "dock_plug"`，`mission_done` 帶 `data.docked: true`、`data.charging_signal: "dock_plug"`。`data.dock_confirm` 是每次嘗試的紀錄，只供除錯。只有單元測試與 mock，沒有實機。
- 階段改變的 `mission_progress` 帶 `data.phase_change: true`，`data.phase` 是對外的名稱（ADR-0032 §4.3）。
- **ack 會晚**：duckd 要等 `tapgo check` 跑完才回 accepted／rejected，通常 1～3 秒，最長約 20 秒（檢查逾時）。Nous 等 `go_to`／`return_home` 的 ack 要等得比這久，也比 `ttl_ms` 久。`ttl_ms` 是 duckd 收到指令、開始處理前判斷的（`expired`），檢查跑多久不影響。
- 受理之後的階段：ack `accepted`＋`mission_id`，接著 `mission_progress {phase: "announcing", place}`；Nous 念完複誦句後才有 `departing`。

## 充電座插座與電量回報（2026-12-24，不升版號，ADR-0033 提議）

[ADR-0033](../docs/adr/ADR-0033-dock-plug-charging-and-power-report.md)（**提議、未採用**）：充電座的變壓器插在一顆智慧插座上，Nous 從家裡的智慧家庭中控讀那顆插座的功率，判斷「充電座有沒有在供電」，再告訴鴨子；另外把鴨子量得到的電量資訊放進 `state`，讓 Nous 能完整回報。插座有功率計量（使用者 2026-12-24 確認）；中控走區網還是雲端讀它還沒釐清，兩條路都支援。鴨子端 2026-12-24 實作（ADR-0033 批 2，只有單元測試，沒有接過真的 Nous 或插座）；Nous 端的插座監看另外做。照[版本規則](#版本規則什麼時候可以不升版號2026-12-21-寫明)只新增，`protocol_version` 維持 `"0.1"`：

- **`hello.dock_power: true`**（鴨子才有、可省略）：鴨子收得下 `dock_power`。**Nous 只送給帶了它的鴨子。**
- **新指令 `dock_power`**（Nous → 鴨子，約每 10 s 一次，狀態一變就立刻送）。
  - **不是動作指令**：鴨子在任何模式下都收，包括 `paused`、`estop`、`controller_active`、頭停放中、休息時段、語音任務中。它不算控制權、不續租約、不改 `control_source`，也不會因為在跑任務回 `busy_mission`。
  - `ttl_ms` 照一般指令的規則：鴨子開始處理時已經超過就回 `expired`。這和讀值多舊（`reading_age_s`）是兩件事；建議 Nous 送 5000。
  - params 是封閉物件：
  - `state`：`drawing`（插座開、功率到充電門檻）、`idle`（插座開、功率低於空載門檻）、`plug_off`（插座開關是關的，充電座沒電）、`foreign_load`（超過 5 V 3 A 變壓器吸得到的上限，插座上接了別的東西）、`unknown`（沒有可用的讀值）。
  - `watts`、`plug_on`、`source`（`lan`／`cloud`）。只要知道讀值來源就要帶 `source`，`unknown` 也一樣；沒帶會被當成來源不明（ADR-0033 §4.1）。
  - `valid_s`（10～900）：從中控收到讀值算起，Nous 認為它還算「現在」的秒數。`state` 不是 `unknown` 時必填。Nous 依路徑給：區網輪詢短（暫定 90），雲端讀值稀疏時長（暫定 360，中控背景讀雲端至少 300 s 一次）。
  - `evidence_age_s`（選填，2026-12-24 修訂加入）：這次分類所依據的讀值裡**最舊一筆**的年齡，算法和 `reading_age_s` 一樣。`drawing`、`idle` 是最近連續 2 筆（讀值時間不同的兩筆，同一筆重複讀到不算）中較舊的那筆；`plug_off`、`foreign_load` 就是最新那筆。它會隨新讀值往前移，**不是**「這個狀態從多久前開始」，也不會小於 `reading_age_s`。回充用它只認「停下之後才讀到」的讀值（ADR-0033 §6）；沒帶時當「不知道」、不能用來確認進座，**不能當 0**。JSON Schema 比不了兩個欄位：鴨子收到 `evidence_age_s` 比 `reading_age_s` 小的報告時，照樣接受報告，但把這個欄位當成沒帶。`unknown` 不能帶。
  - **不另加支援旗標**：從這次修訂起，`hello.dock_power` 的意思包含「認得 `evidence_age_s`」。宣告它的 duckd 必須用這一版以後的 schema；只有前一版 schema 的 duckd 不可以宣告。所以這次修訂要比 duckd 的實作（ADR-0033 批 2）先合併。
  - `reading_age_s`：中控收到這筆讀值到 Nous 送出的秒數（中控的時鐘）。鴨子用自己的接收時間減掉它，**不跨機器比牆上時間**。`state` 不是 `unknown` 時必填，而且必須是數字（不能是 null）；`unknown` 時可以是 null。
  - `why`：`state` 是 `unknown` 時必填，其他時候不能帶。值有 `not_configured`、`hub_unreachable`、`hub_error`、`plug_offline`、`stale`、`no_metering`、`no_reading`、`between_thresholds`。
  - **沒有**設備 ID、插座名稱、中控位址的欄位：那些只放 Nous 本機設定。
  - 分類的門檻全部是 Nous 端的設定值，**暫定、未量測**。
- **`state.battery` 新增欄位**（都可省略）：`reading_age_s`、`alert_level`（`ok`／`warn`／`critical`／null，鴨子本機的快沒電預警；故意不叫 `level`，ADR-0012 §8 的 `level` 是還沒做的 L0～L4）、`warn_v`、`refuse_v`、`charging_source`（`dock_plug`；`contacts` 留給將來鴨子身上的量測）、`charging_age_s`、`charging_why`（`charging` 是 null 的原因，見下一點）、`dock_power`（最後收到的報告：`state`、`watts`、`plug_on`、`source`、`why`，加上鴨子收到後經過的 `received_age_s`；報告裡的 `reading_age_s` 不照抄，讀值的總年齡看 `charging_age_s`）。
  - **休息時的讀值**（2027-01-02）：`rest_voltage_v`、`rest_reading_age_s`。頭放鬆、匯流排沒有借出，而且最新一筆是休息時讀的才帶；這時沒有 `voltage_v`（`source` 是 `none`）。頭一出力就不帶。
    - 兩個欄位**一起帶或一起不帶**。沒有讀值就省略，不送 null 或 0。
    - `rest_reading_age_s` 算到送出這則 `state` 的當下，和 `reading_age_s` 一樣；Nous 再加上收到之後經過的時間。平常約 3 分鐘讀一次。
    - 讀值太舊也照實帶年齡，由 Nous 判斷：**超過 10 分鐘當作不知道**。
  - `charging_why` 是開放的 name 字串，不是封閉列舉（和 `event.reason` 同一種做法）：它只是說明用的，多一個原因不該讓舊的 Nous 丟掉整則 state。目前已知的值（舉例，之後可能增加）：`not_supported`、`no_report`、`expired`、`plug_unknown`、`foreign_load`、`away_from_dock`（離座 1 m 以外）、`in_mission`（任務進行中，還沒判定）、`await_reading`（動過之後，還在等停下之後的讀值）。接收端遇到不認得的值，要當成「不知道原因」，**不是拒收**。
  - `charging` 的意思不變，仍是 true／false／null，**null＝不知道，不是沒在充**。鴨子 30 s 沒收到 `dock_power` 或與 Nous 斷線就是 null（`charging_why: expired`）。
  - **讀值過期**：Nous 讀到的讀值超過它自己給的 `valid_s` 就送 `unknown`／`stale`。鴨子這端也自己檢查：就算收到的是 `drawing`，只要 `charging_age_s`（接收後經過的時間＋`reading_age_s`）超過 `valid_s`，就當 null（`plug_unknown`）。
- **`state.pi_power`**（新、可省略、封閉物件）：Pi 4 自己的供電旗標 `undervoltage_now`、`undervoltage_since_boot`、`throttled_now`、`throttled_since_boot`、`raw`、`source`、`age_s`，以及由人設定的 `supply`（`shared_servo_battery`／`separate_unmetered`／`unknown`）。**刻意沒有電壓欄位**：Pi 4 讀不到 5 V 輸入電壓，只有韌體的欠壓旗標。
- **事件** `charging_started`／`charging_stopped`：`data.signal` 多一個值 `dock_plug`（`data` 本來就是開放的；導航的模擬用 `mock`、將來鴨子身上的量測用 `electrical`）。`charging` 變成 null 時**不送** `charging_stopped`。
  - duckd 記住上一次產生的是哪個事件：判成 false 而上一次是 `charging_started` 才送 `charging_stopped`（中間經過 null 也一樣）；判成 true 而上一次已經是 `charging_started` 就不重送。
  - **每個事件最多送一次**：斷線時可能遺失，不補送。現在有沒有在充，一律看 `state.battery.charging`，不要靠事件推。
  - duckd 重啟後當成沒送過：可能連續收到兩個 `charging_started`，也可能有開始沒有停止。
  - `charging_stopped` 的意思是「現在知道停了」，不是停下的時間；可能在離座幾十秒後、鴨子行駛中才到，不要說成充電異常中斷。
- **方向與用途**：`dock_power` 是 Nous 把「插座讀到的事實」告訴鴨子。鴨子只能拿它當「充電中」的佐證，顯示在 `battery.charging`，**不能拿來放寬任何檢查**（ADR-0001：安全與狀態判斷在鴨子本機）。
- **安全判斷不讀這些欄位**（版本規則第 3 條；ADR-0033 §5）：低電壓、過熱、通訊中斷等保護一律只看鴨子本機量到的值。`warn_v`、`refuse_v`、`alert_level` 只是回報給 Nous 看的，鴨子本機的低電壓判斷不能改成依賴插座讀值或 Nous 送來的 `dock_power`。

**舊的一端會怎樣**：
- `hello`、`state`、`state.battery` 都沒有 `additionalProperties: false`，是「舊的一端會忽略的位置」；新欄位全部可省略，舊的 duckd 不送也照樣通過 schema（AIOS 的 `server/duck/link.ts` 會丟掉驗不過的訊息，所以這點要成立）。`state.pi_power` 本身是封閉物件，但它在 `state` 這個開放的位置上。
- `dock_power` 屬於「送出的一端先確認對方支援才送」（和 `express.until` 先看 `hello.speech_emotions` 一樣）：Nous 只送給 `hello` 帶了 `dock_power` 的鴨子。
- 萬一舊的 duckd 還是收到 `dock_power`：驗不過 schema（`action` 是封閉列舉），回 `ack rejected`、`reason: invalid`。這是照 duckd `core.py` 的 `on_text`（v2 97bca39）：有 `request_id` 的 command 驗不過時會回 ack，不是丟掉；heartbeat 等其他訊息驗不過才是直接丟掉。
- 用了新 schema、還沒實作的 duckd 回 `unsupported`。
- 兩種都不是假成功，而且 Nous 本來就只送給 `hello` 帶了 `dock_power` 的鴨子。
- 舊的 Nous 忽略 `hello.dock_power`、`state.battery` 的新欄位與 `state.pi_power`（這幾個位置都是開放的）。

## 用說的短距離移動與相對轉頭（2026-12-24，不升版號）

[ADR-0034](../docs/adr/ADR-0034-voice-control-head-and-tracks.md)：使用者對鴨子說「往前 10 公分」「右轉 90 度」「再往右看一點」。照[版本規則](#版本規則什麼時候可以不升版號2026-12-21-寫明)只新增，`protocol_version` 維持 `"0.1"`。介面 A、B 線 2026-12-24 對過（A 線提 `move`／`walk_done`，B 線定欄位）；上限是使用者 2026-12-24 的決定（整合線轉述）。

- **指令 `move`**（新 action，params 封閉）：`distance_m`（直行，前正後負）和 `turn_deg`（原地轉，逆時針＝往鴨子自己的左為正）**二選一**，不能是 0；可選 `speed_mps`（0～0.12，鴨子可以更慢，實際值在 `applied`）。
  - 速度由鴨子決定，預設是 `hello.move_limits.speed_mps`（使用者決定慢速；A 線提 0.06 m/s，和導航第一階段相同）。
  - 轉向用 BNO055 航向閉迴路；直行用陀螺儀維持方向，距離用鏈輪里程（打滑、跳齒量不到）。
  - **只在有人在場時**：在場檢查和語音出發同一套（`not_present`，見「用說的叫鴨子去家裡某處」）。
  - **超過上限一律拒絕、不夾限**：回 `out_of_range`，`detail` 寫上限。schema 的 ±2 m、±360° 只是格式界限，實際上限看 `hello.move_limits`。
  - 導航任務（點地圖或用說的出發）進行中：回 `busy_mission`（使用者 2026-12-24 決定：拒絕，Nous 問「要先停下來嗎」）。新的 `move` 會取消還在跑的舊 `move`。
  - 其他拒絕沿用現有的值：`voice_not_listening`、`low_battery`、`hardware_fault`、`controller_active`、`estop_latched`、`fallen`。
  - **停車**：本機停止句、Nous 的 `stop`、控制台、低電壓、緊急停止都要能立刻停。
  - **結果**：ack `accepted` 只代表「開始動」，**沒有** `mission_id`（不是任務）。做完、被停或失敗時送現有的事件 `walk_done`，帶同一個 `request_id`：
    - `data.kind: "move"`，`data.result` 是 `done`／`stopped`／`failed`；
    - `data.requested`（原本要的距離或角度）、`data.actual {distance_m, turn_deg}`（里程與陀螺儀讀值）、`data.duration_s`；
    - `event.reason` 放原因（name 格式，A 線 2026-12-24 確認）。`stopped`：`local_voice`（停止句）、`voice_not_listening`、`stop`（Nous 的 stop）、`operator`（控制台）、`superseded`（新的 `move`）。`failed`：`low_voltage`、`imu_lost`、`timeout`、`estop`、`fell`、`hardware_fault`、`tilt`（車身傾斜停車）、`tilt_unknown`（讀不到傾角）、`not_started`（履帶開不起來，例如沒有校正檔或 IMU 零偏還沒好）。
    - `reason: low_voltage` 時帶 `data.cause`：`drive_servo`（驅動舵機量到低電壓）或 `pi_under_voltage`（Pi 回報欠壓）。其他原因不帶。
    - `data.pi_unmonitored_s`（可省略）：這一趟有幾秒讀不到 Pi 供電旗標；沒有就不帶。語音任務的 `mission_done`、`mission_failed` 也可能帶。有這個欄位時，沒停下來不代表沒欠壓。
    - `data.low_voltage_kind`（可省略，只在 `go_to`／`return_home` 的 `mission_failed`）：`data.cause` 是 `low_voltage` 時說明是哪一種，`drive_servo` 或 `pi_under_voltage`。導航的低電壓停車是 `reason: cancelled`、`data.cause: low_voltage`，和 `walk_done`（`reason: low_voltage`，種類放 `data.cause`）不同。分不出是不是這一趟的就不帶。
    - 注意：任務事件的 `data.cause` 是導航失敗或取消的原因，和 `walk_done` 的這個欄位不是同一組值。
    - 傾斜（`tilt`、`tilt_unknown`）從 duckd 的傾角停車（本 repo PR 345）開始才會出現。出發前就被擋下時，ack 是 `fallen`（傾斜中）或 `hardware_fault`（讀不到傾角），精確代碼在 `move` 的 `cause` 或 `go_to`、`return_home` 的 `detail`。Nous 看到精確代碼是 `tilt` 時不要說成「跌倒了」。
    - 開始前就被拒絕的走 ack 的 `reason`，不會有 `walk_done`。
- **`hello.move_limits`**（鴨子才有、可省略）：`{forward_m, backward_m, turn_deg, speed_mps}`，使用者決定的是 0.5、0.2、180，慢速。**有帶才代表有這個功能而且打開了**（這一刻能不能動看下面的 `state.move`），超過上限在 Nous 端就拒絕並說出上限。
  - `hello.look_relative: true` 的鴨子認得 `move`（兩者同一版加入）。這種鴨子沒帶 `move_limits` 時，Nous 照送、不查上限，由鴨子的 ack 決定：`unsupported` 加 `cause: move_disabled` 是設定頁的開關還沒打開，`cause: move_not_available` 是履帶或停止句的通道沒有開。Nous 因此說得出真正的原因。
  - 兩個欄位都沒有的鴨子不送，說還不支援。
- **`state.move`**（2026-12-28 加，可省略）`{ready, reason}`：現在能不能開始一次 `move`，讓 Nous 事先說得出「方向感測器暫時沒讀到」這種原因。
  - **只供 Nous 說明原因；能不能動仍然由 duckd 收到指令時判斷**。`ready: true` 不保證會動；`ready: false` 時，使用者要求移動，Nous 照樣送 `move`，以 `ack` 為準（這則 `state` 最多約 1 秒舊，對話剛開始時頭也可能正在接手）。
  - `ready` 必填；`ready: false` 時 `reason` 必填，是第一個擋住的原因；`ready: true` 時不帶。整個 `move` 沒帶＝不知道（舊的鴨子），不是不能動。
  - `reason` 是 name 字串，不是列舉；不認得的值就說「現在暫時不能移動」，不要猜原因。目前的值：

    | `reason` | 意思 |
    |---|---|
    | `move_not_available`、`move_disabled` | 履帶或停止句的通道沒有開；設定頁的開關關著 |
    | `estop_latched`、`fallen` | 緊急停止還沒解除；跌倒 |
    | `low_battery`、`overheat`、`hardware_fault` | duckd 本機保護擋住（電量太低、過熱、硬體故障） |
    | `head_not_engaged`、`voltage_unknown` | 頭沒出力或正在放下；讀不到舵機電壓 |
    | `low_voltage`、`throttled` | 電壓低於出發門檻，或行駛中低電壓停車後的保留期；Pi 欠壓、降頻，或讀不到旗標 |
    | `tilt`、`tilt_unknown` | 車身傾斜；方向感測器沒讀到傾角 |
    | `imu_unavailable`、`imu_bias_not_ready`、`imu_calibration_invalid` | 方向感測器讀不到航向；零點偏差還沒估好（要靜止約 1 秒）；校正檔壞了 |

  - 和 `ack` 的對應：`ack.cause` 有帶時是同一個代碼，沒帶時看 `ack.reason`。例外是 `imu_*` 三個：`ack` 的 `cause` 是 `not_started`，精確代碼在 `detail`。
  - **不含**每次指令才知道的：超過上限、在場（`not_present`）、忙碌（`busy_mission`、`controller_active`）、停止句有沒有在聽。
- **`look.relative`**（可省略）：`true` 時各軸的值是相對鴨子目前頭部目標的位移（弧度），不是絕對角度。只送給 `hello.look_relative: true` 的鴨子：舊的 duckd 會拒收（`look` 的 params 不收多的欄位）。
- **look 的 `ack.applied`**：一律是絕對目標（`relative` 也一樣），另外可帶 `hold_s`（到位後停幾秒才交還給鴨子自己的頭部編排；使用者決定 10 s，停留中不跟說話的人轉，這部分是 duckd 設定，不在協定）。`clamped: true` 時 Nous 照實說「只能轉到這裡」。
- **`ack.cause`**（可省略，只在 rejected）：比 `reason` 細的原因，name 格式，讓 Nous 說得出真正的原因，不要說成「沒有這項能力」。例如 `reason: unsupported` 加上 `cause`：`head_not_engaged`（頭沒出力）、`head_engaging`（正在自動接手，很短，Nous 稍等再送；接手失敗後的 30 s 內回 `head_not_engaged`）、`head_releasing`（正在放回）、`rest_period`（休息時段，不是本機喚醒開始的對話）。舉例；ack 是開放物件，舊的 Nous 忽略它。
- **舊的一端**：舊的 duckd 收到 `move` 或 `look.relative` 回 `rejected invalid`，不會動；Nous 本來就只送給 hello 帶了支援欄位（`move` 是 `move_limits` 或 `look_relative`，`relative` 是 `look_relative`）的鴨子。舊的 Nous 忽略 `hello` 的新欄位、`ack.cause`、`applied.hold_s`；`walk_done` 本來就在事件列舉裡。
- **安全不靠新欄位**：在場、電壓、急停、停止句都在鴨子本機判斷；Nous 沒送 `move` 就不會動。

## 快沒電事件（2026-12-24，不升版號）

事件 `battery_low` 的名稱原本就有，這裡定 `data` 的內容。用途是讓 Nous 決定要不要說一句；**不是安全判斷**，鴨子低電壓的保護照舊在本機做。schema 沒有變（`data` 本來就是開放的物件）。

| 欄位 | 內容 |
|---|---|
| `level` | `warn`（到預警線）或 `critical`（已因低電壓擋下動作，或持續低於安全門檻） |
| `threshold_v` | 這次跨過的門檻：`warn` 是 `state.battery.warn_v`，`critical` 是 `refuse_v` |
| `voltage_v` | 判定用的電壓，沒有就不帶。`warn` 是最近 10 秒的過濾值；`critical` 由舵機控制器當場擋下時是那一刻的讀值，可能已經回升到門檻以上 |
| `reading_age_s` | 送出時最近一筆讀值多舊，沒有就不帶 |
| `source` | 固定 `servo_bus`：只有舵機電池，不含 Pi 的電源，不能說成整隻鴨子的電量 |

- **只在變嚴重時送一次**：正常→`warn`、正常→`critical`、`warn`→`critical`。回升不送；回升超過門檻 0.15 V 以上之後再變低才會再送。
- **不補送**：斷線時發生的不留著。duckd 重啟時電壓本來就低，也不送；**啟動後有電壓讀值的頭 10 秒都算「本來就這樣」**，這段時間裡動作因低電壓被擋下也不送。Nous 連上時看 `state.battery.alert_level`。
- 頭放鬆時（2027-01-02 起）用每 3 分鐘一次的讀值，沒有在充電而且連續兩筆低於門檻才送；這時 `voltage_v` 是那一筆讀值，回升要超過門檻 0.45 V 才算恢復。匯流排借出時讀不到電壓，不會有新的事件。
- ADR-0012 §8 規劃的 `L0`～`L4`、餘裕倍數、回家時間都還沒做，不在這裡。

### 電量過低要關機（2027-01-02，不升版號）

鴨子休息時電池低於關機線，會在關機前再送一次 `battery_low`，`level` 是 `critical`，多兩個選填欄位：

| 欄位 | 內容 |
|---|---|
| `action` | 固定 `power_off`：鴨子要讓自己的 Pi 關機。沒有這個欄位就是一般的快沒電通知 |
| `action_in_s` | 大約幾秒後關（現在是 60）。正在對話會再等，最多多 5 分鐘 |

- `threshold_v` 是關機線，`voltage_v` 是最近一筆休息時的讀值。
- 這是**通知，不是請求**：不等 Nous 回覆，斷線也照關。之後連線會中斷，鴨子要人重新上電才會回來。
- 可能取消（頭又出力、開始充電、使用者關掉功能），取消**不另外送事件**；過了時間連線還在，就是沒有關成。每次放電只送一次。
- 沒有關機權限的鴨子不送帶 `action` 的事件。
- 同一時間可能先收到一則沒有 `action` 的 `critical`。
- 舊的 Nous 不認得 `action`，會當成一般的 `critical`。
- 休息時段（23:00～06:00）鴨子自己不出聲；Nous 收到時也不要用鴨子的喇叭說。

## 隱私模式回報（2026-12-24，不升版號）

`state` 多一個選填欄位 `privacy_mode`，讓 Nous 知道鴨子現在的隱私模式（[ADR-0006 §2.3](../docs/adr/ADR-0006-privacy-settings.md)）。第一個用途是鴨子旁邊的對話能不能用家人記憶（[ADR-0011 §3.2](../docs/adr/ADR-0011-duck-memory.md)）。**鴨子端沒有實作**，所以鴨子現在不送這個欄位：設定頁的 `privacy.mode` 仍是規劃中。Nous 端已合併進 AIOS（[#178](https://github.com/pcpcchen-coder/AIOS/pull/178)、[#183](https://github.com/pcpcchen-coder/AIOS/pull/183)），只通過單元測試。

**不做訪客模式**（使用者 2026-12-24 決定，[ADR-0011 §11.1](../docs/adr/ADR-0011-duck-memory.md#111-2026-12-24-的補充決定) 第 14 項）。欄位與 `guest` 這個值都保留，不刪、不升版；鴨子不會送 `guest`。

| 值（由寬到嚴） | Nous 對鴨子旁邊對話的記憶 |
|---|---|
| `normal` | 照常 |
| `guest`、`night`、`full` | 不取用、不寫入，並照實說 |
| 其他值 | 當成最嚴的 `full` |

- **`night` 不用記憶。** 這是使用者 2026-12-24 同意的規則，要放寬由使用者決定。當初的理由是避免訪客用一句話切到 `night` 來打開記憶，不做訪客模式之後已經不適用。
- **不是列舉。** 格式是 `name`（小寫英數與底線）。以後多一個模式時，舊的 Nous 不會因為驗不過而丟掉整則 `state`。
- **沒有這個欄位、還沒收到 `state`、或已經斷線**：照常用記憶（使用者 2026-12-24 決定，原本是先不用）。鴨子最後一次回報的是 `normal` 以外的值時，斷線不會放寬，仍照那個值。
- **一段對話往最嚴的算**：對話中只要出現過 `normal` 以外的值，到下一次喚醒之前都不用記憶。切換時 Nous 會結束已經帶著記憶的通話並重新開始；已經送給語音模型的內容收不回來。
- **只有鴨子送給 Nous。** Nous 不能用它改鴨子的模式。放寬的規則照 ADR-0006 §3。
- **鴨子還沒真的做到的模式不要送。** 例如 ADR-0006 的夜間模式還包括不主動走動、不出聲；這些沒生效前，不能回報 `night`。
- 鴨子切換模式時要立刻補送一則 `state`，正常連線時 Nous 約 1 秒內就會知道。鴨子讀不到自己的設定時送 `full`（ADR-0006 §3）。

## 叫人起床的委託單（2026-12-24，不升版號）

「幾點去哪個房間叫人起床」是一張存在鴨子上的委託單，由 duckd 自己看時間、自己決定能不能出發（[ADR-0035](../docs/adr/ADR-0035-wake-errand-unattended.md) §3、§9、§10）。協定只讓 Nous 看單子、取消、代替使用者建立，以及回報通知。**沒有「執行」指令，也沒有打開總開關的指令。** duckd 已有存檔與到點判斷（只有單元測試），但這些指令和事件兩端都還沒接上。

**先看對方支不支援**：`hello.errands`（兩端都能帶、可省略）。

- 鴨子帶 `{"max": 50}`：收得下下面的指令。`max` 是還沒結束的單子最多幾張，由鴨子決定，50 只是現在的預設。Nous 只對帶了 `errands` 的鴨子送這些指令。
- Nous 帶 `{}`：看得懂下面的事件。鴨子只對帶了 `errands` 的 Nous 送這些事件。
- 帶了只代表看得懂，不代表現在能出發。

**指令**（都不是動作指令，暫停或緊急停止時照收）：

| 指令 | `params` | 成功時 `ack.data` |
|---|---|---|
| `errand_list` | 無 | `{errands: [單子…], unattended: {enabled, changed_at_ms}}` |
| `errand_create` | `kind`（目前只有 `wake`）、`place`（地點 ID）、`due_at_ms` | `{errand: 單子}` |
| `errand_cancel` | `errand_id` | `{errand: 單子}` |
| `errand_notice` | `errand_id` | 無 |
| `errand_unattended_off` | 無 | `{unattended: {enabled: false, changed_at_ms}}` |

- **`errand_create`** 只給在鴨子旁邊用說的預約。在場檢查由 duckd 做（`not_present`）。Nous 要先念出地點和時間、聽到明確說「對」才送；duckd 查不到使用者有沒有說。`accepted` 代表**存好了**，不代表到時一定會出發。
- **`errand_cancel`** 任何終端都能用，重複取消也算成功。
  - **`accepted` 不等於已取消，要看 `data.errand.state`。** 只有 `cancelled` 才能說「取消了」。已經出發的單子，鴨子收到後才開始停車，這時回的還是 `running`：Nous 只能說「我叫它停了」，等 `errand_changed` 帶結束的 `state` 才說結果。結果不一定是 `cancelled`，例如剛好已經叫完，或停車時偵測到傾斜。
  - 等不到事件就說不知道，用 `errand_list` 再查，不推定已經停下。
- **`errand_notice`** 的意思是「macOS 收下了這張單子的通知，沒有回錯誤」，**不代表跳出來了，也不代表有人看到**。duckd 先寫進檔案才回 `accepted`，重複收到也回 `accepted`。只給設定頁顯示，**不影響單子能不能出發**。Nous 沒收到回覆就再送。
- **`errand_unattended_off`** 只能關。已經關著也算成功。如果鴨子正在去叫人的路上，會停在原地，Nous 回覆時要說清楚；那張單子的結果一樣等 `errand_changed`。

**單子的欄位**（`errand_changed` 的 `data` 和 `errand_list` 的每一筆完全相同）：

| 欄位 | 內容 |
|---|---|
| `errand_id` | 單號，由鴨子產生。修改＝作廢舊的、建立新的，所以會換單號 |
| `kind`、`place`、`due_at_ms` | 種類、地點 ID、預定時間（epoch 毫秒） |
| `state` | 還沒結束：`active`、`preparing`、`running`。已結束：`completed`、`reminded`（時間到了只提醒、沒有出發：總開關關著，或那個房間還沒走順）、`failed`、`missed`、`voided`（作廢）、`cancelled` |
| `source` | `settings_page`、`voice` |
| `notice_accepted` | 選填。Mac 收下通知了沒；用說的建立的不帶 |
| `reason` | 選填。沒有順利完成時的原因 |

- `kind`、`state`、`source`、`reason` 是開放的名稱，不是列舉。**不認得的 `state` 要當成「不知道」，不能說成完成。**
- **沒有姓名、稱呼、備註欄。** 要叫誰只存在 Nous 本機，用地點 ID 去對。
- `errand_list` 一定列出全部還沒結束的單子，已結束的只附最近幾張（一框上限 64 KiB）。清單上找不到的單子是「不知道」，不是完成。

**事件**：

- **`errand_changed`**：單子新增、改變狀態或 `notice_accepted` 改變時送。
- **`errand_unattended_changed`**：總開關變動時送，`data` 是 `{enabled, changed_at_ms, reason?}`。鴨子也可能自己關掉，這時帶 `reason`。
- 斷線時的變動不排隊補送。Nous 每次連上都用 `errand_list` 補齊，再補跳該跳的通知。
- 總開關打開時 Nous 要跳 Mac 通知：`enabled` 是 `true`，而且 `changed_at_ms` 和上次通知過的**不同**（只比不同、不比大小，鴨子調過時鐘也不會漏），就跳一次並記下來。沒有紀錄時也跳一次。

**拒絕的原因**：`reason` 沿用現有的，細的原因放 `cause`。

| `reason` | `cause` | 意思 | Nous 怎麼說 |
|---|---|---|---|
| `not_allowed` | `errand_duplicate` | 同一個地點、同一分鐘已經有一張還沒結束的；`data.errand_id` 是那一張 | 「那個時間已經設好了」，不說成失敗 |
| `not_allowed` | `errand_full` | 還沒結束的太多張 | 預約滿了，要先取消幾張 |
| `not_allowed` | `errand_clock_unsynced` | 鴨子還沒對時 | 鴨子還不知道現在幾點，等一下再設 |
| `out_of_range` | `errand_too_far` | 太久以後（現在的上限是 30 天） | 太久以後的還不能設 |
| `out_of_range` | `errand_past` | 時間已經過了 | 那個時間已經過了 |
| `forbidden` | `room_not_allowed` | 那個房間設定成不讓鴨子進去。沒帶 `cause` 的 `forbidden` 照舊是地圖禁區。**這個房間設定還是規劃中（ADR-0006），鴨子上沒有，暫時不會送** | 那個房間設定成不讓我進去 |
| `unknown_name` | `errand_unknown` | 沒有這張單子 | 找不到那個預約 |
| `unknown_name` | `errand_closed` | 這張已經結束（取消過的再取消一次不算） | 那個預約已經結束了 |
| `internal` | `store_write_failed` | 鴨子寫不進檔案。實際情況看是哪個指令，見下表 | 見下表，不能一律說「失敗」 |
| `internal` | `store_unreadable` | 鴨子讀不到預約檔案。**什麼都沒做**，也不會出發 | 我現在讀不到預約。取消或關開關時不能說「叫它停了」；`errand_list` 被這樣拒絕時不能說「沒有預約」 |
| `internal` | `map_unreadable` | 鴨子讀不到地圖，不知道有哪些地點 | 我現在讀不到地圖 |
| `internal` | `places_loading` | 鴨子正在讀地點清單。單子沒有存，Nous 等一兩秒換新的 `request_id` 再送 | 等一下再試 |
| `unsupported` | `places_off`、`errands_off` | 鴨子沒有打開地點清單，或沒有打開預約功能（後者正常不會發生，因為 `hello` 不會帶 `errands`） | 我現在不能預約 |

**`store_write_failed` 在各指令的意思不同**：

| 指令 | 鴨子上的實際情況 | Nous 怎麼說 |
|---|---|---|
| `errand_create` | 沒有存，單子不存在 | 沒有設成 |
| `errand_cancel`（還沒出發的） | 還沒存成取消。鴨子會自己再試，期間不會出發；重開後那張可能還在 | 還沒取消好，等一下再確認一次 |
| `errand_unattended_off` | **現在已經關了**，進行中的也會停；但沒存好，重開後可能沿用舊的「開」 | 現在關掉了，可是沒有存好 |
| `errand_notice` | 沒有記到 | 不用告訴使用者，之後再送 |

取消執行中的單子不寫檔，不會收到這個代碼。

- 地點 ID 不存在也是 `unknown_name`，沒有 `cause`。時間格式不對是 `invalid`，沒有 `cause`。
- 不認得的 `cause` 照 `reason` 說，不猜。
- 同一個 `request_id` 重送，鴨子回原本那一則 `ack`。換了 `request_id`，或 duckd 重啟過，才會看到 `errand_duplicate`。
- Nous 對 `errand_notice` 收到 `errand_unknown` 或 `errand_closed` 時，不用再送。

**duckd 存檔怎麼轉成協定**（A 線接線時照這張表；duckd 端的檔案格式以 `robot/duckd/duckd/errands.py` 為準）：

| duckd 存檔 | 協定 |
|---|---|
| `id` | `errand_id` |
| `state`：`active`、`preparing`、`running` | `state`，同名 |
| `state: "ended"` 加 `result` | 把 `result` 的值直接放進 `state`。**協定沒有 `ended`，也沒有 `result`** |
| `reason: null` | **省略這個欄位**，送 `null` 會驗不過 |
| `state` 是 `completed` 時的 `reason` | 省略 |
| `kind`、`place`、`due_at_ms`、`source`、`notice_accepted` | 同名照送；存檔裡沒有 `notice_accepted` 就省略 |
| `created_at_ms`、`used`、`ended_at_ms`，以及本機介面的 `waiting_for`、`stopping`、`switch.checking` | 不送 |
| `switch`：`enabled`、`changed_at_ms`、`reason` | `unattended`，同名；`reason` 只放在 `errand_unattended_changed`，清單和 `ack` 不送，`null` 省略 |
| 拒絕代碼 `unknown_place` | `reason: "unknown_name"`，不帶 `cause` |
| 重複時附帶的 `errand_id` | `data.errand_id`，同名 |

- `state` 是開放的名稱，所以送了 `ended` **schema 不會擋**，但 Nous 不認得，會當成「不知道」。
- 單子現在會用到的 `reason`，都是 duckd 的代碼原樣送出（舉例，不是列舉）：只提醒是 `unattended_off`、`room_not_ready`、`prerequisites_not_met`；錯過是 `window_passed`，或當時在等的原因 `nous_disconnected`、`busy`、`switch_checking`、`clock_unsynced`；失敗是 `duckd_restarted`、`store_write_failed`、`prepare_failed`、`departure_not_available`（還沒接出發流程）；作廢是 `tilt`、`tilt_unknown`、`replaced`；取消是 `cancelled`、`unattended_off`。
- 總開關的 `reason`：設定頁關的是 `settings_page`，Nous 用 `errand_unattended_off` 關的是 `nous`，自動關的是 `stopped_…`（途中停車，例如 `stopped_tilt`）或 `prerequisite_…`（重查時前提不成立，例如 `prerequisite_tilt_stop`）。
- 總開關從沒動過時，`changed_at_ms` 是 0。

**內容不合 schema 時**：Nous 丟掉那一則、記進 log，連線不斷（AIOS `server/duck/link.ts`；協定版本不合才會關閉連線）。所以送錯一個欄位的 `errand_changed`，Nous 完全看不到。`ack` 不一樣：schema 不知道它回的是哪個指令，**不檢查 `ack.data`**，所以 Nous 讀之前要另外照 `$defs/errand_list_data`、`errand`、`errand_unattended` 驗，不合就當成「不知道」。

**舊的一端會怎樣**：舊的 Nous 和 duckd 都忽略 `hello.errands`，所以對方不會送新的指令和事件。就算舊的 duckd 收到，也會回 `rejected invalid`，不會動；舊的 Nous 收到新事件會驗不過而丟掉。`ack.reason` 沒有新值，`cause` 本來就是開放的名稱。

**安全不靠這些欄位**：出發前的檢查、在場檢查和停車都在鴨子本機。取消和關開關只會讓鴨子不動。

**這一批沒有**：叫人時的階段與「請說第 n 次」事件、叫人的結果欄位（2026-12-25 的提案見下一段）、斷線期間的結果補送、每天重複的預約（ADR-0035 §3.6、§12）。這些要另外談。

### 叫人時由 Nous 說名字（2026-12-25，提案，不升版號）

鴨子到了以後，由 Nous 說「〈人名〉，起床了」；Nous 沒接上時，鴨子播自己存的、沒有名字的那一句（ADR-0035 §5、ADR-0036 §3.4）。**這一段是提案，兩端都還沒實作。** 協定裡沒有姓名，也沒有要說的句子：Nous 用地點 ID 在本機對出名字。

**先看對方支不支援**：Nous 在 `hello.errands` 帶 `call_voice: true`。鴨子只對帶了它的 Nous 送 `errand_call`。Nous 只在收到 `errand_call` 之後才送 `errand_call_voice`，所以不會送給不認得的鴨子。

**一次叫人的順序**（每個 `n` 各走一次）：

| 步驟 | 誰 | 內容 |
|---|---|---|
| 1 | 鴨子 → Nous | 事件 `errand_call`：`{errand_id, call_id, n, place, where, reply_within_ms, finish_within_ms}`。`call_id` 由鴨子給，每問一次換一個新的。`where` 是 `inside`（房間裡）或 `at_door`（門口） |
| 2 | Nous | 開一條只播不收的連線，不開麥克風。還不出聲 |
| 3 | Nous → 鴨子 | 指令 `errand_call_voice`，`phase: "ready"`：連好了，可以說嗎。`errand_id`、`call_id`、`n` 照事件原樣帶回，第 5 步也一樣 |
| 4 | 鴨子 → Nous | `accepted`＝這一次讓 Nous 說，鴨子不播自己的句子。拒絕＝Nous 不出聲，直接掛斷 |
| 5 | Nous → 鴨子 | 說完之後再送一次 `errand_call_voice`，`phase` 是下表其中一個 |

| `phase` | 意思 | 鴨子接著做什麼 |
|---|---|---|
| `done` | 頁面播出聲音，也播完了。不代表有人聽到 | 算一次播完，開始聽回答 |
| `not_spoken` | 句子確定沒送出去 | 可以用自己的句子補這一次 |
| `unknown` | 可能已經出聲，但不確定播完 | 不重播這一次，也不算播完；照樣聽回答 |

- **等不到就自己播**：`reply_within_ms` 內沒有收到 `ready`，鴨子播自己的句子。之後才到的 `ready` 要拒絕：`not_allowed`，`cause: "errand_call_over"`。同一次不會兩邊都說。
- **`call_id` 對不上就拒絕**，`cause` 也是 `errand_call_over`。被對話打斷時，鴨子會重叫同一個 `n`，只看 `errand_id` 和 `n` 分不出是哪一次。
- **說完的期限**：`finish_within_ms` 由鴨子定，從 Nous 收到 `accepted` 起算。到時 Nous 一定要已經停止出聲，並送出結果。
- **答應之後沒有下文**（逾時或斷線）：鴨子比 `finish_within_ms` 多等 2 秒，才當成 `unknown`。更晚到的結果照樣回 `accepted`，但不採計。
- **這條連線不送 `presence`**：`speaking`、`listening` 等都不送。送了鴨子會當成有人在對話，先暫停叫人，之後再叫一遍。
- 單子已經結束或不存在：`unknown_name`，`cause` 沿用 `errand_closed`、`errand_unknown`。
- 結果的三種 `phase` 重複送時，鴨子只認第一個，照樣回 `accepted`。
- 使用者這時開始和鴨子說話：Nous 馬上停、送 `unknown` 或 `not_spoken`；鴨子照自己的對話暫停規則走。對話中才到的 `ready`，鴨子會拒絕；對話結束後用新的 `call_id` 再問。
- 從答應到收到結果，鴨子要當成「自己在出聲」，不把這段聲音當成有人回答。
- 頁面停播之後，Chromium 可能再占著音效卡約 5 秒（讀原始碼得知，沒有在 Pi 上量過）。鴨子要補播時，喇叭打不開要重試幾秒，不能一次失敗就當成沒播。

**叫人的結果**：單子多一個選填欄位 `call`：`{result, calls, where}`，正常叫完才帶。**沒有這一欄不代表沒叫過**：叫到一半被叫停或逾時也不會有。

- `result` 是開放的名稱：`answered`、`no_answer`、`not_listening`、`not_played`、`interrupted`、`unconfirmed`（前五個是 duckd `errand_launch.py` 現有的 `CALL_RESULTS`，`unconfirmed` 還沒加進去）。不認得的當成「不知道」。
- `answered` 只能說「有人回答」，不能說「已經叫醒」。`not_listening` 不能說成「沒有人回答」。
- `unconfirmed`：可能叫了，但每一次都不確定有沒有播完，也沒有人回答。單子算失敗。
- `calls` 是確定播完幾次，兩邊說的都算。`unknown` 不算在內，所以 `answered` 時也可能是 0，**不要說成「叫了 0 次」**。

**舊的一端會怎樣**：舊的鴨子忽略 `call_voice`，照樣播自己的句子。舊的 Nous 不帶 `call_voice`，不會收到 `errand_call`，也會忽略單子的 `call`。新的 `cause` 是開放的名稱，`ack.reason` 沒有新值。

**安全不靠這些欄位**：Nous 不能用它讓鴨子出發、移動，或多叫幾次；次數、間隔、什麼時候停都由鴨子決定。

## 對話裡拍一張（2026-12-26，不升版號）

使用者在喚醒詞開始的對話裡叫鴨子看東西時，拍**單張**照片（[ADR-0039](../docs/adr/ADR-0039-look-and-tell-photo.md)，設計理由與鴨子內部介面見[提案](proposals/d-photo.md)）。兩端都寫好了，開關都預設關：duckd 是 `--photo`（[說明](../robot/duckd/README.md#對話裡拍一張photoadr-0039)），Nous 是 `NOUS_DUCK_SEE`（[AIOS #192](https://github.com/pcpcchen-coder/AIOS/pull/192)）。驗證層級：**兩端真的行程在 Mac 上對接；鏡頭畫面、身體、青色環與看圖後端都是 mock**（[2026-12-26 紀錄](../docs/validation/photo-e2e-mac-2026-12-26.md)）。沒上 Pi，沒開過真的鏡頭，真的雲端只送過一張合成圖，沒試過語音，**現在還不能用**。使用者 2026-12-26 決定：照片到了 Nous 之後，可以送給對話用的雲端模型看（範圍見 ADR-0039 §3）。

- **`hello.photo`**（鴨子，可省略）：認得 `photo` 指令，而且功能開關開著。隱私關閉、眼睛沒亮這類暫時狀況**不拿掉它**，鴨子才說得出原因；開關改變時重送 `hello`。Nous **只送給帶了 `photo: true` 的鴨子**。
- **指令 `photo`** `{want}`：`open` 只打開鏡頭、`photo` 拍一張新的（鏡頭沒開就先開）、`close` 關掉。`ack` 只代表收下，不代表拍到。
- **訊息 `photo`**（鴨子 → Nous）：每個被接受的 `open`、`photo` **最多一則**。`ok: true` 的照片帶 `jpeg_b64`（最多 44,000 bytes，整則放得進一框 64 KiB）、`width`、`height`、`age_s`、`luma`、`chroma`；`want: open` 的 `ok: true` 代表鏡頭開著而且青色環亮了；`ok: false` 一定帶 `reason`。

| `reason` | 意思 |
|---|---|
| `privacy` | 隱私設定不准，或讀不到隱私設定 |
| `busy` | 鏡頭被工具借走，或別的程式在用 |
| `mission` | 導航任務要用鏡頭 |
| `eyes_down` | 眼睛螢幕沒在顯示 |
| `ring_not_shown` | 青色環沒畫出來 |
| `no_camera` | 找不到鏡頭或中途掉線 |
| `timeout` | 時限內沒有結果 |
| `too_large` | 壓到最小還是放不下 |
| `cancelled` | 說了「關掉」、喊停、對話結束，或拍到一半拍照功能被關掉 |
| `moving` | 鴨子開始移動，那一張放棄 |
| `internal` | 程式出錯 |

`reason` 是開放的字串：不認得的值當成「拍不到，原因不明」。

指令被拒絕時：不是喚醒詞開始的對話回 `not_present`；其他用 `not_allowed` 加 `cause`：`photo_pending`（前一張還沒有結果）、`photo_limit`（到了一段對話的張數上限，鴨子的設定頁可以改，預設 20 張）。`conversation_too_long`（對話超過 10 分鐘）**duckd 從 2026-12-28 起不再送**，代碼保留給舊版。

拍照可以在鴨子的設定頁開關，不用重啟；開關變了 duckd 會重送 `hello`，關著時沒有 `photo`，指令回 `unsupported`、`cause: photo_off`。**拍到一半被關掉時，`reason` 可能是 `cancelled`（duckd 先看到）或 `privacy`（鏡頭服務先看到）**，Nous 兩種都要接得住；每個請求仍然只有一則 `photo`。

- **時限**：duckd 最多 12 秒一定給結果（等頭停穩最多 3 秒，加拍照 8 秒）；Nous **從收到 `ack` 起算**等 15 秒，沒收到就是 `unknown`，**不能讓模型猜**；接著補送 `close`，晚到的照片丟掉。
- **工具結果**：`ok: true` 是 `confirmed`；`timeout`、`too_large`、`internal` 是 `failed`（試了沒成功）；其他原因是 `refused`。`mock: true` 時要說是模擬畫面。
- **只交給提出請求的那一方**：Nous 用 `request_id` 對應；對不上、沒人在等、已逾時的一律丟掉，不交給事件監聽者。
- **鴨子送出前一定要檢查大小**：超過 64 KiB 時 hub 會關掉整條連線，其他等待中的指令也會跟著失敗。放不下就回 `too_large`。
- **照片不留下**：兩端都不寫檔、不進 log、trace 與觀察紀錄；斷線就丟掉，不補送。容易漏掉的地方與程式做不到的部分見[提案 §3](proposals/d-photo.md#3-為什麼不放在-ack-或-event-裡)。
- **驗證失敗只能記欄位名稱與規則，不能帶欄位的值**，兩端都要有測試。`jsonschema` 的錯誤訊息會把值印出來，`jpeg_b64` 太長時，前 160 個字就是照片資料。
- **`capabilities.camera`**：開關關著、鏡頭服務不在或隱私不准是 `unsupported` 加原因；假鏡頭是 `mock`；可以用是 `degraded`，並註明實機驗證到哪裡。
- **舊的一端**：舊的 Nous 忽略 `hello.photo`，也不會送指令，所以收不到 `photo` 訊息；舊的 duckd 對指令回 `rejected`、`invalid`。安全判斷不讀這些欄位。

## 鴨子燈（2026-12-27，不升版號）

鴨子身上一盞白光 LED，由 GPIO 控制，**只有開和關**。照[版本規則](#版本規則什麼時候可以不升版號2026-12-21-寫明)只新增，`protocol_version` 維持 `"0.1"`；內容經 A、B 線與整合線 2026-12-27 對過。鴨子端寫好了、預設關（[說明](../robot/duckd/README.md#鴨子燈--light預設關)），Nous 端還沒做。驗證層級：**單元測試，GPIO 是假的**；零件還沒到，沒有上 Pi。

- **`hello.light`**（鴨子，可省略）`{status, reason?}`：有帶代表認得 `light` 指令，而且功能有打開；`status` 的意思和 `capabilities` 的一項相同。Nous **只送給帶了它的鴨子**。變了就重送 `hello`。`unsupported` 是腳位現在打不開或讀不到，指令還是可以送，鴨子會再試一次。
- **指令 `light`** `{on}`：封閉物件，沒有亮度、時間或閃爍。重複送同一個狀態是合法的。
- **`ack`**：`accepted` 一定帶 `applied.on`，是寫完之後**回讀到的 GPIO 輸出**，不是照抄指令。
- **`state.light`**（可省略）`{on, mock}`，兩個欄位都必填。`on` 是當場讀的，讀不到是 `null`。從鴨子本機改了開關，下一則 `state`（約 1 秒內）會反映。
- **鴨子沒有感測器知道燈真的亮了**：線鬆了、模組壞了、5 V 沒來，回讀一樣是「開」。可以說「我把燈打開了」，不能說「燈亮了」。

指令沒做成時，要分清楚「沒動」和「不知道」：

| `reason` | `cause` | 意思 | 燈的狀態 |
|---|---|---|---|
| `unsupported` | `light_disabled` | 功能沒有打開 | 沒動 |
| `unsupported` | `light_closed` | duckd 正在結束 | 沒動（結束時會關燈） |
| `hardware_fault` | `light_open_failed` | 腳位打不開 | 這次沒動 |
| `hardware_fault` | `light_write_failed` | 寫入或回讀時出錯 | **不知道**，可能已經動了 |
| `hardware_fault` | `light_readback_mismatch` | 回讀和要求的不同 | **不知道**，看之後的 `state.light` |

- **工具結果**：`applied.on` 等於要求的值是 `confirmed`；`accepted` 但沒帶 `applied.on` 是 `unconfirmed`；沒動的是 `refused`；不知道的兩種是 `failed`，並說不確定燈現在的狀態；沒等到 `ack` 是 `unknown`。`hello.light.status` 或 `state.light.mock` 任一邊說是模擬，就當模擬的說。
- **不受其他狀態影響**：不需要喚醒詞、不看時段；`stop`、緊急停止、低電壓、Nous 斷線都不動燈。重連後看 `state.light`，不沿用斷線前的值。duckd 啟動與結束時是關。
- **以後可能加欄位**：`hello.light` 和 `state.light` 是開放物件，不認得的欄位要忽略。例如連續亮太久會不會過熱還在評估，需要限時的話會加在這裡。
- **舊的一端**：舊的 Nous 忽略兩個新欄位，也不會送指令；舊的 duckd 對指令回 `rejected`、`invalid`，不會動。沒有放進 `capabilities`，因為它的項目名稱是封閉的，多一項會讓舊的 Nous 丟掉整則 `hello` 和 `state`。安全判斷不讀這些欄位。

## 把畫面投影在地面上（2026-12-30，不升版號）

投影機插在 Pi 的 HDMI，鴨子把卡片、圖片或測試圖投在地上（[ADR-0040](../docs/adr/ADR-0040-floor-projector.md)）。照[版本規則](#版本規則什麼時候可以不升版號2026-12-21-寫明)只新增，`protocol_version` 維持 `"0.1"`。給 Nous 的工具介面見[提案 §6](proposals/f-projector.md#6-給-b-線的工具介面)。驗證層級：**schema 與單元測試**。duckd 端接好了，**預設關**（要 `--projector`，加上設定頁的總開關），沒有上過鴨子；Nous 端還沒做；沒有接過投影機。

- **`hello.projector`**（鴨子，可省略）：有帶代表認得 `show`、`show_off`，而且功能開著。Nous **只送給帶了它的鴨子**；變了就重送 `hello`。`kinds`、`icons`、`card` 是能用的種類、圖示與字數上限，以鴨子回報的為準。
- **指令 `show`**：`params` 是封閉物件，依 `kind` 三選一。投影中再送，直接換畫面。

| `kind` | 其他欄位 |
|---|---|
| `card` | `title`、`lines`（字串陣列）至少一個；`icon` 可省略 |
| `image` | `jpeg_b64`，最多 44,000 bytes（58,668 字元），和 `photo` 相同 |
| `test` | 沒有 |

- **指令 `show_off`**：沒有參數。
- 停留多久、方向、亮底暗底是鴨子的設定，**不在指令裡**。
- **字數**：收到的原文有幾個 Unicode code point，不先整理空白。兩端都要跑[共用範例](examples/show-text.json)。JavaScript 的 `length` 算的不一樣，要用 `[...text].length`。
- **畫不出來的字**：鴨子拒收，不刪字、不畫成方框。要圖案請用 `icon`，不要用 emoji。

**`ack`**

- `show` 的 `accepted` 只代表**開始做**，帶 `applied.expect_s`：最多幾秒內會有結果，包含暖機。暖機最長可以設到 120 秒，所以它可能大於 Nous 願意等的時間。
- `show_off`：本來就關著，帶 `applied.on: false`。原本開著就**不帶** `on`，關完後馬上送一次 `state`。
- 鴨子正在關上一個畫面時，`ack` 可能晚幾秒；超過 `ttl_ms` 就回 `expired`，沒有動。
- `detail` 只有固定的句子與欄位名稱，**不帶標題、內文、圖片，也不帶是哪個字**。
- 拒絕的原因（`cause` 是開放的，不認得就說「投影不了，原因不明」）：

| `reason` | `cause` | 意思 |
|---|---|---|
| `unsupported` | `projector_disabled` | 功能關著 |
| `unsupported` | `projector_closed` | duckd 正在結束 |
| `low_battery` | `low_battery` | 電池電壓偏低，恢復之前不投 |
| `unsupported` | `renderer_missing` | 鴨子沒有裝畫圖套件 |
| `unsupported` | `font_missing` | 鴨子沒有可以用的中文字型 |
| `hardware_fault` | `hdmi_disconnected` | HDMI 沒有偵測到裝置 |
| `hardware_fault` | `hdmi_unknown` | 讀不到 HDMI 狀態 |
| `hardware_fault` | `screen_unavailable` | 畫面輸出打不開 |
| `invalid` | `too_long` | 字數、行數或圖片超過上限；不會自動截斷 |
| `invalid` | `unsupported_char` | 有鴨子的字型畫不出來的字（例如 emoji） |
| `invalid` | `unknown_icon` | 沒有這個圖示 |
| `invalid` | `bad_image` | 圖片解不開 |
| `invalid` | `bad_content` | 種類或欄位不對，或卡片是空的 |

**事件**：只送 Nous 要求的；在鴨子上投的測試圖不送。斷線時不補送。

- **`show_result`**：每個 `accepted` 的 `show` **剛好一則**，帶同一個 `request_id`。`data.ok: true` 代表畫面記憶體讀回來一樣，而且 HDMI 仍有裝置，**不代表光照到地上了**。`ok: false` 必帶 `reason`：

| `reason` | 意思 |
|---|---|
| `superseded` | 還沒顯示就被新的取代 |
| `cancelled` | 還沒顯示就被叫關或功能被關掉 |
| `power_failed` | 電源打不開 |
| `render_failed` | 畫不出來 |
| `screen_unavailable` | 畫面輸出打不開 |
| `screen_write_failed` | 寫不進去，或讀回來不一樣 |
| `hdmi_disconnected` | HDMI 沒有裝置 |
| `low_battery` | 還沒顯示，電池電壓就偏低了 |
| `timeout` | 太久沒畫好，或到了最長連續開的時間 |

- **`show_ended`**：顯示過的畫面關掉時一則，`request_id` 是**最後顯示成功的那一個**。電源關不掉時帶 `data.power_off_failed: true`。

| `reason` | 意思 |
|---|---|
| `hold` | 停留時間到 |
| `requested` | Nous 叫關 |
| `local` | 在鴨子上關的 |
| `max_on` | 到了最長連續開的時間 |
| `hdmi_disconnected` | HDMI 斷線 |
| `disabled` | 功能被關掉 |
| `low_battery` | 電池電壓偏低，鴨子自己關的 |
| `screen_failed` | 換畫面失敗，整個關掉 |
| `shutdown` | duckd 結束（這時多半已經斷線，不一定收得到） |

**兩個容易弄錯的情況**

- **暖機中就叫關**：只有那個 `show` 的 `show_result`（`cancelled`）。從沒顯示過，所以沒有 `show_ended`；用 `state` 確認已關。
- **換畫面失敗**：整個關掉，舊畫面不會留著。新的收到失敗的 `show_result`，舊的收到 `show_ended`（`screen_failed`）。

**`state.projector`**（可省略；`hello` 帶了 `projector` 才有）

- `ready`：現在能不能投。`false` 必帶 `reason`，值和上面的 `cause` 相同。只供說明原因，以 `ack` 為準。
- `on`：鴨子在投影或準備中，包含暖機。
- `kind`、`request_id`：**正在顯示的**那一個。還沒顯示過或關著是 `null`；換畫面時，新的好了才變。重連後靠 `request_id` 知道剛才那張有沒有顯示。在鴨子上投的，`request_id` 是 `null`。
- `power`：`unknown` 代表鴨子不管電源，或讀不到。
- `power_off_failed`：畫面關了，但投影機的電源關不掉。下次電源操作成功才清掉。

**其他**

- **不能洩漏內容**：兩端都不把 `title`、`lines`、`jpeg_b64` 寫進檔案、log 或 trace。格式驗證失敗只能記欄位名稱與規則，不能帶值。
- `stop`、緊急停止、移動與 Nous 斷線都不動投影；安全判斷也不讀這些欄位。
- **電池電壓偏低會自動關**（使用者 2026-12-30 決定）：`state.battery.alert_level` 是 `warn` 或 `critical` 時，正在投的關掉，新的回 `low_battery`，回到 `ok` 才能再投。讀不到舵機電壓時等級不會變。
- **舊的一端**：舊的 Nous 忽略 `hello.projector` 與 `state.projector`，不會送指令，也就收不到兩個新事件。舊的 duckd 對兩個指令回 `rejected`、`invalid`。沒有放進 `capabilities`，理由和鴨子燈相同。

## 記憶的開關（2027-01-01，不升版號）

使用者在鴨子設定頁開關記憶（`memory.use`、`memory.write`，都預設開，[ADR-0011](../docs/adr/ADR-0011-duck-memory.md)）。記憶在 Nous，執行的也是 Nous，鴨子只轉達開關，**不傳任何記憶內容**。做法和 `wake_silence_s` 一樣，`protocol_version` 維持 `"0.1"`。兩端都寫好並合併；Nous 端 2027-01-01 晚上已上線（AIOS #210）。**鴨子端還沒更新到鴨子上**，所以這個欄位在兩端之間只有單元測試與本機接線測試，沒有實機（2027-01-02 更新）。記憶本身當晚在實機上記住了（[紀錄](../docs/validation/duck-memory-live-2027-01-01.md)）。

- **`hello.memory`**（兩端都可以帶、可省略）：

| 欄位 | 誰送 | 意思 |
|---|---|---|
| `use` | 兩端，必填 | 鴨子旁邊的對話可以用記憶。`false` 時也不能記新的 |
| `write` | 兩端，必填 | 可以用說的記住與更正。`false` 時照樣可以說「忘記…」 |
| `status` | 只有 Nous | 不看這兩個開關，記憶本身能不能用 |

- **鴨子送**：使用者設的值。設定頁改了之後，duckd 約 1 秒內重送 `hello`，重連時也帶。鴨子沒帶＝兩項都當成開。
- **Nous 送**：它現在在用的值（回讀）與 `status`。關掉要**立刻**套用，正在進行的通話也停用；打開從**下一次喚醒**開始。套用後重送自己的 `hello`。Nous 沒帶＝不支援。
- **`status`** 的已知值：`ready`、`no_layer`（這個 Nous 沒有記憶功能）、`route_off`（被 `NOUS_DUCK_MEMORY=off` 關掉）、`not_setup`、`disabled`、`no_account`（還沒登入語音用的帳號）、`no_consent`、`route_disabled`（現在用的語音路徑沒有開放記憶）、`unavailable`（打不開記憶檔或金鑰）。這個清單是開放的，不認得的值當成不能用。
- **生效判斷**：Nous 回報的值和鴨子送出的一樣，而且（開著時）`status` 是 `ready`，設定頁才顯示「已生效」；其他情況照實寫原因。
- **為什麼不放進 `privacy_mode`**：那是「現在是哪一種模式」，由人切換；這是使用者的固定偏好。兩個分開判斷，任何一個說不行就不用記憶。

## 變更紀錄

v0 之後的變更（都沒有升版號；規則見[版本規則](#版本規則什麼時候可以不升版號2026-12-21-寫明)）：

| 日期 | 變更 | 舊的一端 |
|---|---|---|
| 2026-11-29 | `hello.moves`（具名動作） | 忽略 |
| 2026-12-04 | `hello.voice_settings`、`hello.voice_expressions`，指令 `settings_get`、`settings_change`，ack reason `not_allowed` | 忽略新欄位；新指令與新 reason 驗不過 schema 就丟掉 |
| 2026-12-04 | `hello.speech_emotions`、`express.until` | 忽略；`until` 只送給 hello 帶了 `speech_emotions` 的鴨子 |
| 2026-12-04 | `hello.wake_silence_s` | 忽略 |
| 2026-12-21 | ack reason 新增 `not_present`、`voice_not_listening`、`no_path`、`forbidden`、`too_far_distance`、`too_far_uncertain`、`dock_not_installed`、`no_dock`、`already_there`、`cancelled`（ADR-0032） | 舊的 Nous 丟掉那則 ack，工具結果 `unknown` |
| 2026-12-24 | `hello.dock_power`、指令 `dock_power`、`state.battery` 新欄位、`state.pi_power`、`charging_*` 的 `data.signal: dock_plug`（ADR-0033 提議；鴨子端 2026-12-24 實作，只有單元測試） | 舊的 duckd 對 `dock_power` 回 `rejected invalid`（Nous 只送給 hello 帶了 `dock_power` 的鴨子）；舊的 Nous 忽略新欄位 |
| 2026-12-24（修訂） | `dock_power` 的 params 與 `state.battery.dock_power` 多一個選填欄位 `evidence_age_s`；`state.battery.charging_why` 多一個已知值 `in_mission`，並從封閉列舉改成開放的 name 字串（ADR-0033 §6、§10） | params 是封閉物件，只認得前一列 schema 的鴨子會回 `rejected invalid`。加入時沒有任何鴨子宣告 `hello.dock_power`，第一個宣告的 duckd（批 2）就認得它，所以 Nous 不會送到不認得的一端。`state.battery` 端：#326 之前的 Nous 忽略這些欄位。**放寬 `charging_why` 是版本規則「只新增」之外的例外**，根據是這個欄位當天才由 #326 加入，還沒有任何一端實作或送出，放寬不會讓任何已存在的訊息變成不合法。這個例外只適用這一個欄位，其他封閉列舉不能照辦；只認得前一列 schema 的 Nous 會丟掉帶 `in_mission` 的整則 state，所以 AIOS 直接同步這一版，不先發布前一列那版 |
| 2026-12-24 | 指令 `move`、`look.relative`、`hello.move_limits`、`hello.look_relative`、`ack.cause`、look 的 `applied.hold_s`（ADR-0034） | 忽略新欄位；新指令與 `relative` 驗不過就回 `rejected invalid`；只送給 hello 帶了支援欄位的鴨子 |
| 2026-12-24（修訂） | 什麼時候送 `move`：從「只對帶了 `move_limits` 的鴨子」改成「帶了 `move_limits` 或 `look_relative` 的鴨子」，並寫明 `cause` 的 `move_disabled`、`move_not_available`。只改說明，schema 的驗證不變 | 兩個欄位都沒有的鴨子還是收不到 `move`；沒帶 `move_limits` 的新鴨子回 `rejected unsupported`，不會動 |
| 2026-12-24 | 事件 `battery_low` 的 `data` 欄位（鴨子端只有單元測試） | schema 不變；不認得的 Nous 忽略 |
| 2026-12-24（修訂二） | `state.battery.charging_why` 多一個已知值 `await_reading`（ADR-0033 §4.2） | schema 不變：它是開放的 name 字串，不認得的 Nous 當成「不知道原因」 |
| 2026-12-24 | `state.privacy_mode`（鴨子端沒有實作；不做訪客模式，欄位保留） | 舊的 Nous 忽略這個欄位，記憶照舊；舊的鴨子不送，新的 Nous 照常用記憶 |
| 2026-12-24 | `hello.errands`，指令 `errand_list`、`errand_create`、`errand_cancel`、`errand_notice`、`errand_unattended_off`，事件 `errand_changed`、`errand_unattended_changed`（ADR-0035；兩端都還沒實作） | 忽略 `hello.errands`；新的指令與事件只送給帶了它的一端 |
| 2026-12-24（修訂） | 委託單的說明：duckd 存檔與協定的對照表、存檔與地點清單的拒絕代碼、取消執行中的單子不能說「已取消」、範例的原因換成 duckd 實際的代碼 | schema 不變；兩端都還沒實作 |
| 2026-12-25（提案） | `hello.errands.call_voice`、事件 `errand_call`、指令 `errand_call_voice`、單子的 `call`、`cause` 的 `errand_call_over`（兩端都還沒實作） | 忽略 `call_voice` 與 `call`；事件只送給帶了 `call_voice` 的 Nous，指令只用來回應那個事件 |
| 2026-12-26 | `hello.photo`、指令 `photo`、訊息類型 `photo`、`cause` 的 `photo_pending`、`photo_limit`、`conversation_too_long`（ADR-0039；兩端都寫好、預設關；兩端真的行程在 Mac 上對接；鏡頭畫面、身體、青色環與看圖後端都是 mock） | 忽略 `hello.photo`；指令只送給帶了它的鴨子，舊的 duckd 回 `rejected invalid`；`photo` 訊息只回給送過指令的 Nous |
| 2026-12-27 | `hello.light`、指令 `light`、`state.light`、`cause` 的 `light_disabled`、`light_closed`、`light_open_failed`、`light_write_failed`、`light_readback_mismatch`（鴨子端寫好、預設關，只有單元測試；Nous 端還沒做） | 忽略兩個新欄位；指令只送給帶了 `hello.light` 的鴨子，舊的 duckd 回 `rejected invalid` |
| 2026-12-28（修訂） | `go_to`、`return_home`、`move` 與「現在去叫」不再限制「喚醒後 10 分鐘內」（使用者決定，ADR-0032 §1.4）；原本超過時回的是 `not_present`，不是 `conversation_too_long`（鴨子端只有單元測試） | schema 不變；`not_present` 其他情況照舊 |
| 2026-12-28（修訂） | 拍照改由鴨子的設定頁開關與調整張數；拍到一半被關掉時 `reason` 是 `cancelled` 或 `privacy`；duckd 不再送 `conversation_too_long`（鴨子端只有單元測試） | schema 不變；`cancelled` 與 `privacy` 本來就有 |
| 2026-12-28 | `state.move` `{ready, reason}`：現在能不能開始短距離移動，只供說明原因；同時把 `hello.move_limits` 的說明改清楚（有這個功能而且打開了，不是這一刻一定能動；鴨子送的時機沒變）（鴨子端只有單元測試；Nous 端還沒做） | 忽略新欄位（`state` 是開放的）；舊的鴨子不送，新的 Nous 當成不知道，照樣送 `move`、以 `ack` 為準 |
| 2026-12-30（修訂） | 投影的 `low_battery`：`show` 的 `reason` 與 `cause`、`show_result` 與 `show_ended` 的 `reason`、`state.projector.reason`（單元測試） | `reason` 沿用現有的值；`cause` 與事件的 `reason` 是開放的，不認得就說原因不明 |
| 2026-12-30 | `hello.projector`、指令 `show`、`show_off`、事件 `show_result`、`show_ended`、`state.projector` 與對應的 `cause`（ADR-0040；只有單元測試；duckd 端預設關，Nous 端還沒做） | 忽略兩個新欄位；指令只送給帶了 `hello.projector` 的鴨子，舊的 duckd 回 `rejected invalid`；事件只在送過 `show` 後才有 |
| 2027-01-01 | `hello.memory` `{use, write, status?}`（ADR-0011；2027-01-02 更新：兩端都已合併，Nous 端已上線，鴨子端還沒更新到鴨子上；這個欄位沒有實機） | 忽略；鴨子看到 Nous 沒帶，設定頁就寫「Nous 還是舊版，沒有作用」 |
| 2027-01-02 | 事件 `battery_low` 的 `data.action`（`power_off`）、`data.action_in_s`；休息時也會送 `battery_low`（鴨子端只有單元測試） | schema 不變；不認得的 Nous 當成一般的 `critical` |
| 2027-01-02 | `state.battery` 的 `rest_voltage_v`、`rest_reading_age_s`（一起帶或一起不帶；鴨子端只有單元測試） | 都是選填；不認得的 Nous 忽略，沒有這兩個欄位的鴨子等於沒有休息讀值 |

## 職責

duck-link 是鴨子（Pi Zero 2 W）與 Nous（Mac mini）之間**唯一**的介面。兩邊不共用程式碼，只共用這裡的版本化 JSON Schema；Mac 端（TypeScript）與鴨子端（Python）都用同一份 schema 驗證收到與送出的訊息。

## 預計內容

| 路徑 | 內容 | 狀態 |
|---|---|---|
| `schemas/command.schema.json` | Nous → 鴨子：意圖指令（walk、stop、look、gesture、antennas、express），含 `request_id`、`ttl_ms` | 規劃中 |
| `schemas/state.schema.json` | 鴨子 → Nous：狀態快照（模式、電池電壓、姿態、溫度摘要、可用能力、時間戳） | 規劃中 |
| `schemas/event.schema.json` | 鴨子 → Nous：事件（fell、picked_up、battery_low、overheat、motor_error、link_lost／link_restored、estop）與指令的 ack | 規劃中 |
| `schemas/mission.schema.json` | 長時間任務：開始（go_to、find_person、return_home、follow）、取消、進度、完成、失敗（原因代碼）（[ADR-0001 §7.2](../docs/adr/ADR-0001-duck-role-in-nous.md#72-長時間任務mission)） | 規劃中 |
| `schemas/wake_config.schema.json` | 喚醒詞設定（鴨子的名字、門檻；版本化），由 Nous 同步到鴨子，鴨子回讀版本才算生效（[ADR-0003 §3.1](../docs/adr/ADR-0003-mobile-terminal-wake-and-find.md#31-喚醒詞設定預設hey-鴨子可以改2026-11-26-使用者決定)） | 規劃中 |
| `schemas/privacy_policy.schema.json` | 隱私設定文件（全域、房間、家人、模式、時段；只含 ID、版本化），由 Nous 同步到鴨子（[ADR-0006](../docs/adr/ADR-0006-privacy-settings.md)） | 規劃中 |
| `examples/` | 每個 schema 的合法與不合法範例，供兩端測試共用 | 規劃中 |

R-001（2026-11-12）後，`state` 還要加入：所在房間／地點、位姿與定位不確定度、地圖版本、充電狀態與電量估算；`event` 加入 `mission_*`、`lost`、`door_closed`、`docked`／`undocked`、`wake_detected`（含聲源方向）。[ADR-0018](../docs/adr/ADR-0018-docked-interaction.md)（2026-11-26，草案）再加：`state` 的 `docked` 子狀態（`docked_idle`／`docked_engaged`／`docked_quiet`）與充電細節（充電中、充飽、觸點不穩），`event` 的 `dock_contact_unstable` 與 `undocked` 的原因代碼（例如 `contact_lost`），以及 ack 的 `clamped`（坐在充電座上頭頸目標被夾到範圍邊界）。

R-002（2026-11-19，「跟著我來／在這等我」）後，草案再加入：mission 類型 `follow`（進度帶 `phase`）、指令 `wait_here`、事件 `follow_target_acquired`、`follow_reacquired`、`follow_falling_behind`、`follow_target_lost`、`follow_blocked`、`wait_started`、`wait_timeout`；這些訊息不帶影像或外觀特徵（[ADR-0007 §9.3](../docs/adr/ADR-0007-follow-me-and-wait-here.md#93-duck-link-新增草案正式定義放-protocol先改-schema-再改兩端)）。

**語音與影像不走 duck-link 的 JSON 訊息**（例外只有[對話裡拍的單張照片](#對話裡拍一張2026-12-26不升版號)，還沒啟用）：語音串流走另外的媒體通道（沿用 AIOS 終端的即時語音路徑或之後決定的方式，見 [ADR-0003 §2.1](../docs/adr/ADR-0003-mobile-terminal-wake-and-find.md#21-終端軟體兩條路線先做可行性-spike)）；除了這個例外，原始影像不離開鴨子，只送臉部特徵（[ADR-0003 §6](../docs/adr/ADR-0003-mobile-terminal-wake-and-find.md#6-隱私)）。

## 設計原則

1. **版本化**：每則訊息帶 `protocol_version`（semver）。不相容的變更升主版本；兩端遇到不支援的主版本要拒絕並回報，不猜測。
2. **只傳意圖**：指令是速度＋時長、目標姿態、手勢名稱，不是關節角度串流。
3. **有時效**：會產生動作的指令必須有 `ttl_ms`；鴨子端逾時自動停止（deadman）。
4. **可確認**：每個指令有 `request_id`，鴨子回 ack（accepted／rejected＋原因代碼，以及夾限後的實際值）。Mac 端依 ack 與 state 對應到 AIOS `ToolResult` 的 `confirmed`／`refused`／`unknown`。
5. **原因代碼是固定列舉**，不放自由文字或使用者內容。
6. **安全以鴨子為準**：schema 允許的範圍不等於鴨子會執行的範圍；鴨子端 safety 可以再夾限或拒絕。

## 輸入輸出

- 輸入：架構決策（[ADR-0001](../docs/adr/ADR-0001-duck-role-in-nous.md)）、上游 runtime 的指令向量定義（[`architecture.md` §4](../docs/architecture.md#4-與上游-runtime-的接點)）。
- 輸出：給 `robot/nous_link/`（Python）與 `nous_adapter/`（TypeScript）使用的 schema 與範例。

## 依賴（預計）

- JSON Schema draft 2020-12。
- 驗證器：Python 端與 TypeScript 端各選一個（待定，需鎖版本）。

## 待決

- 傳輸層（WebSocket／其他），見 [`architecture.md` §6](../docs/architecture.md#6-傳輸待決)。傳輸方式不影響 schema 本身。
- 各欄位上限與心跳間隔（需模擬與實機數據）。
