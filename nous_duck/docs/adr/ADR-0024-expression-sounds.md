# ADR-0024：表情音效——換到有音效的表情時從鴨子喇叭播短音效

- 狀態：草案（Proposed）。驗證層級：單元測試＋離線產生音檔（Mac）；**未經實機驗證**（沒有部署、沒有在鴨子喇叭上播過）
- 日期：2026-12-04
- 相關：[ADR-0006](ADR-0006-privacy-settings.md)（隱私與夜間、只能收緊）、[ADR-0010](ADR-0010-duck-voice.md) §6、§7（本機音效、播放閘門）、
  [ADR-0017](ADR-0017-audio-playback-path-v1.md)（直接寫 ALSA）、[ADR-0019](ADR-0019-duck-settings-page.md)（設定頁）、
  [ADR-0021](ADR-0021-voice-settings.md)（語音改設定的方向規則）、[ADR-0023](ADR-0023-speech-emotion-eyes.md)（說話情緒的眼睛）、
  [眼睛表情設計](../eye_expressions.md) §5（音效原則與 21 個音效的規格）
- 驗證紀錄：[`expression-sounds-2026-12-04.md`](../validation/expression-sounds-2026-12-04.md)

## 1. 背景

使用者在設定頁看到某些表情下方標了「音效：○○」，按預覽卻沒有聲音，問了原因後決定：「做表情音效」。

2026-12-04 讀程式確認的現況（`v2` deaa54a）：

1. **聲音檔其實已經有了**。D 線 2026-11-25（D5）照 `eye_expressions.md` §5.3 寫了合成程式 `robot/audio/duck_audio/sfx_synth.py`，產生的 21 個 wav 與 `manifest.json` 已進版控（`robot/audio/sounds/`，24 kHz 單聲道，峰值 −6 dBFS，測試核對檔案和程式一致）。原創合成、沒有取樣任何錄音。**manifest 寫著 `listened: false`：沒有人聽過。**
2. 播放路徑也有：`duck-voice`（`voice_service.py`）用 `DuckAudioOut.play_sfx` 經閘門（`audio.mute`、音量上限）、冷卻時間、`aplay` 播到 USB 喇叭，目前只播一個音效——被叫醒時的 `listen_on`。播的時候暫停喚醒詞偵測。
3. **缺的是接線**：`duck_eyes` 每個表情有 `sound` 欄位，但沒有任何程式在換表情時去播；duckd 的 `_do_sound` 回 `unsupported`、hello 的 `sounds` 是空的；設定頁只把音效名稱印成文字，「音效：○○」看起來像會播。
4. 喇叭的使用者：對話的聲音由 Pi 上的 Chromium 直接播到同一張 USB 音效卡（路線 2，`--alsa-output-device=plughw:CARD=CD002AUDIO,DEV=0`），不經過 `duck-voice`。兩邊都直接開 `plughw`，**沒有 dmix**：同一時間只有一個程式打得開喇叭。

## 2. 決定

### 2.1 聲音怎麼來：沿用 D5 的合成程式

- 不重做。21 個音效沿用 `sfx_synth.py`（正弦、掃頻、顫音、帶通共振峰的「合成鴨叫」、包絡），規格在 `eye_expressions.md` §5.3。改音色就改程式、重新產生，測試會擋「檔案和程式不一致」。
- 每個 0.05～0.95 秒（`wink_click` 0.05 秒、`help_call` 0.95 秒），比任務說的 0.2～1.2 秒短的幾個（眨眼「叮」、開始聽、好奇「啾？」）照原規格，不為了湊長度改。
- 本機試聽（不用開鴨子）：
  - wav 檔就在 `robot/audio/sounds/`，Mac 上 `afplay` 逐個播。
  - `python -m duck_audio.sfx_synth --audition 檔名.wav`：把 21 個音效**照鴨子上的音量等級**（小 −12 dB、中 −6 dB）串成一個檔、中間留 0.6 秒，印出順序。
  - 設定頁的表情卡片有「在這台裝置試聽」：在手機或電腦的瀏覽器裡播同一個 wav（§2.5）。

### 2.2 誰來播：`duck-voice`，duckd 只送提示

```text
duckd（知道表情為什麼換）                         duck-voice（喇叭、閘門、喚醒詞）
  Nous 的 express（不是說話情緒）                 ┌─ 檢查（§2.4）：總開關、本機靜音、對話中、夜間、節流、冷卻、正在播
  └─ 表情有音效 ─► UDP 127.0.0.1:8794 ──────────►┤
     {"v":1,"kind":"expression_sound",            └─ 通過 ─► play_sfx（表情音效音量，夾到上限）─► aplay ─► 喇叭
      "sound":"quack_happy","expression":"happy",       播的時候和播完 0.5 秒內不偵測喚醒詞
      "cause":"nous_express"}
設定頁「用鴨子喇叭播」─► UDP（同一個埠，kind "sound_preview"）─► 同一套檢查（略過總開關、夜間、節流、冷卻；試聽之間隔 1 秒）─► 回覆結果
```

- **喇叭只有一個主人負責本機聲音**：`duck-voice` 已經在播 `listen_on`、已經有閘門與音量上限，而且已經從 duckd 收 presence（同一個埠 8794）。表情音效加在這裡，不在 duckd 另開播放程式（duckd 是 50 Hz 控制迴圈，不該等 `aplay`）。
- duckd 只判斷「這次換表情該不該有聲音」（它知道是 Nous 叫的、說話情緒、還是 presence 換的）；聲音相關的規則全在 `duck-voice` 執行，設定頁的試聽也走同一個閘門。
- 只送音效代號與原因，沒有音訊。UDP 送到沒人聽的 loopback 埠不會出錯：`duck-voice` 沒在跑時 duckd 不受影響，只是沒有聲音。
- **本機手動表情要知道有沒有出聲（2026-12-19 補充，A2b）**：提示多帶 `id`，`duck-voice` 回
  `{"v":1,"kind":"expression_sound_result","id":…,"played":true|false,"reason":…}` 到送來的位址（只回 loopback）。
  - `played: true`＝第一段聲音已經寫進播放裝置（開始播了），**不代表喇叭真的有聲音**（沒有麥克風回讀）。
  - `played: false`＝沒播，`reason` 是 §2.4 的原因代碼或 `speaker_not_found`／`playback_error`。
  - duckd 用暫時的 socket 等最多 0.3 s，只在本機控制介面那條執行緒等（不拿 core.lock、不卡控制迴圈）；等不到是
    `played: null`、`reason: no_reply`（`duck-voice` 沒在跑、舊版或太慢），不推定有播也不推定沒播。
  - 沒帶 `id` 的提示照舊不回：Nous 的 `express` 只送不等，舊版 duckd 不受影響。不動 duck-link schema。

### 2.3 什麼時候播

| 表情怎麼換的 | 播不播 | 理由 |
|---|---|---|
| Nous 的 `express`（沒有 `until`，或有 `duration_s`） | **送提示**；`duck-voice` 再檢查 | 這是 Nous 刻意叫的社交表情 |
| Nous 的 `express until: speech_end`（ADR-0023 說話情緒） | **不播**（duckd 不送） | 說話中每句換表情，每句都響會蓋住說話；而且 Chromium 正在用喇叭 |
| presence 換的（被叫醒、在聽、在想、在說、處理中、出錯、待機、睡覺） | **不播** | 被叫醒已經有 `listen_on`；其他是對話中（麥克風開著、Chromium 佔喇叭）或回到休息 |
| 有時限的表情到期、回到 presence 的表情 | 不播 | 不是新的表情 |
| 設定頁「在鴨子上預覽」（眼睛） | 不播 | 那是看樣子；聽聲音另有按鈕（§2.5） |
| 控制台操控頁的手動表情按鈕（本機 `express` 帶 `sound: true`，cause `local_express`；**使用者 2026-12-19 決定「要有音效」**，A 線 A2b） | **送提示**；`duck-voice` 照同一套規則檢查（總開關、靜音、對話中、夜間、節流、冷卻、正在播），**規則不放寬** | 站在鴨子旁邊的人刻意按的社交表情，和 Nous 的 `express` 同等。設定頁的預覽不帶 `sound`，照舊不出聲 |
| 代表真實狀態的表情（`worried` 求救、`low_battery`、`charging`、`waking`） | **現在沒有程式觸發這些表情**，所以也不會播：**低電量、求救時鴨子現在不會叫**，這些音效只有設定頁的試聽會播。2026-12-05 起 `low_battery` 由 duckd 的快沒電預警觸發（ADR-0012 補充 2026-12-05），照下面 §2.4 的規則播 `battery_low`（cause `low_battery`）；其他仍沒有程式觸發 | 等它們接上時再依 §2.4 第 6 點處理，不做假開關 |

**對話中（`duck-voice` 收到的 presence 是 wake／listening／thinking／speaking／working）一律不播**，包括 Nous 在對話中叫的表情。理由：

1. 不蓋住 Nous 說話（`eye_expressions.md` §5.1 第 3 點）。
2. 麥克風開著：Chromium 的回音消除只認得它自己播的聲音，鴨子的音效可能被 Nous 當成使用者在說話而插話或誤判；XVF3800 雖然拿得到 `duck-voice` 的參考訊號，**回音消除的效果沒有量過**。
3. Chromium 在通話中應該一直開著喇叭（WebRTC 的遠端音軌是連續的），沒有 dmix 時 `aplay` 會打不開裝置。**這一點是推論，沒有在實機上看過。**

後果（要讓使用者知道）：路線 2 的表情多半在對話中換，所以**這一版平常很少聽到表情音效**——主要是 Nous 在對話外叫表情、以及設定頁的試聽。要在對話中也播，見 §5 後續 1。

### 2.4 `duck-voice` 的檢查（依序；第一個不過就不播，回報原因）

| # | 檢查 | 原因代碼 | 試聽也檢查？ |
|---|---|---|---|
| 1 | 不認得的音效 | `unknown_sound` | 是 |
| 2 | 設定「表情音效」關著 | `disabled` | 否（按試聽就是要聽） |
| 3 | 本機靜音（`audio.mute`） | `hard_mute` | 是 |
| 4 | 對話中（presence 非 idle，30 秒沒更新就當結束） | `conversation` | 是 |
| 5 | 夜間時段而且「夜間不播」開著 | `night_quiet` | 否 |
| 6 | 節流：距上一個表情音效不到 4 秒，或最近 60 秒已經播了 6 個 | `throttled` | 否 |
| 7 | 同一個音效的冷卻時間（manifest：一般 3 秒、`help_call` 20 秒、`battery_low` 5 分鐘） | `cooldown` | 否 |
| 8 | 試聽連按：距上一次准了的試聽不到 1 秒 | `preview_gap` | 只有試聽 |
| 9 | 喇叭正在播別的本機聲音 | `busy` | 是 |
| 10 | 音量 0 | `volume_zero` | 是 |

- **試聽不看總開關，也不看夜間時段**：總開關預設關，使用者要先聽過才決定開不開，所以試聽不能被它擋住。後果要講清楚：設定頁對區網開放、不用密碼（使用者 2026-11-26 的決定），**區網裡任何裝置半夜也能按「用鴨子喇叭播」讓鴨子出聲**。擋得住的是本機靜音（`audio.mute`）與對話中；連按時兩次試聽至少隔 1 秒（`preview_gap`，另外播的當下還有 `busy`）；音量和表情音效一樣夾到提示音音量上限（`audio.volume_cap_day`）。設定頁在「用鴨子喇叭播」按鈕旁與分區說明照實寫這幾點。夜間要不要也擋試聽，見 §6 第 4 點。

- 第 6 點只算「社交」表情音效；`help_call`、`battery_low`、`charge_start` 這類代表真實狀態的不受節流限制，但有自己的冷卻時間（`battery_low` 由快沒電預警觸發，2026-12-05；其他現在沒人觸發，§2.3）。
- 音量：`audio.expression_volume`（線性增益），再夾到 `audio.volume_cap_day`（現有的提示音上限 0.5），再乘上音效自己的等級（小 −12 dB、中 −6 dB）。喇叭的硬體音量（`audio.speaker_volume`）照舊在最後。
- 夜間時段用 Pi 的本地時間（`audio.night_start`～`audio.night_end`，預設 22:00～07:00，同 ADR-0006 §5）。**這一版只有表情音效照這個時段停播**；夜間音量上限、`listen_on`、其他夜間行為還沒接（ADR-0006 待決第 4 項）。Pi 的時區是否是台灣時間沒有確認。
- 鴨子自己的麥克風：音效是從喇叭播出去、麥克風一定收得到。處理方式：播的時候與播完 0.5 秒內不偵測喚醒詞（原本只有「播的時候」）；而且只在對話外播，那時沒有任何聲音離開這個行程（喚醒前的音訊不寫檔、不外傳，照 ADR-0003 §6）。`duck-doa` 會把音效當成一個聲源，但 duckd 只在對話中用聲音方位，對話外不轉頭。
- 被擋下的不假裝播了；結果（`played`＝送到喇叭，不代表有人聽到；`aplay` 打不開喇叭是 `error`）寫進 `duck-voice` 的 log（`journalctl -u duck-voice`），試聽的結果直接回給設定頁。設定頁還看不到 duckd 提示的累計次數（後續 6）。

### 2.5 設定

| key | 標籤 | 預設 | 誰讀 | 說明 |
|---|---|---|---|---|
| `features.expression_sounds` | 表情音效 | **關** | duck-voice | 總開關 |
| `audio.expression_volume` | 表情音效音量 | 0.3 | duck-voice | 0～1，夾到提示音上限 |
| `audio.expression_night_quiet` | 夜間時段不播表情音效 | 開 | duck-voice | |
| `audio.night_start`／`audio.night_end` | 夜間開始／結束 | 22:00／07:00 | duck-voice | 從「規劃中」改成已實作，但說明寫清楚現在只影響表情音效 |

- **總開關預設關**，理由：21 個音效沒有人聽過（manifest `listened: false`），音量等級與上限都沒對著喇叭量過；家裡有其他人，第一次出聲應該是使用者自己決定的時候。使用者先在設定頁試聽（瀏覽器、鴨子喇叭），覺得可以再打開。若使用者希望預設開，改一行預設值即可。
- 這些不是隱私設定，設定頁可以開也可以關（不套用「網頁只能收緊」）。**ADR-0006 的精神套用在 Nous 身上**：這一版不把它們加進 ADR-0021 的語音改設定清單，Nous 改不到；之後若加，只能往安靜的方向改（關掉、調小、打開夜間不播）。
- 設定頁的表情卡片：
  - 「音效：○○」改成照實寫：表情音效開著時才會在對話外播；說話情緒不播。
  - 「在這台裝置試聽」：瀏覽器向設定頁要 wav（`GET /api/sound?name=…`，回 JSON 包 base64），用 Web Audio 播，照音量等級調整；不經過鴨子。
  - 「用鴨子喇叭播」：`POST /api/sound_preview` → 設定頁送 UDP 給 `duck-voice`，等它播完回覆（最多 4 秒）；回報 `played`／被擋下的原因／沒有回應（`duck-voice` 沒在跑或還是舊版）。
- 「對話提示音」（`features.sound_effects`）照舊只管 `listen_on` 等提示音，說明改成不再寫「表情音效還沒接」。

### 2.6 協定：這一版不改

- duck-link 的 `sound` 指令與 hello 的 `sounds` 早就在 schema 裡（v0），但這一版**不開放 Nous 點播**：hello 照舊送 `sounds: []`（誠實：Nous 叫不出聲音），`_do_sound` 照舊回 `unsupported`，說明改成指向這份 ADR。
- 理由：點播要決定回讀語意（`duck-voice` 播完才知道結果，ack 只能是 `unconfirmed`）、Nous 端要加工具與說明、要和 §2.3 的對話中規則一起想。範圍會擴大，列為 §5 後續 2。

## 3. 為什麼不用其他做法

| 方案 | 結果 |
|---|---|
| duckd 自己開 `aplay` | 不採用：duckd 是控制迴圈；喇叭會有兩個本機主人，閘門要寫兩份 |
| `duck-voice` 自己看眼睛換了什麼表情 | 不採用：它不知道表情是說話情緒還是 Nous 刻意叫的；duckd 知道 |
| 每次換表情都播 | 不採用：說話情緒每句都響；對話中蓋住說話、被當成人聲 |
| 這一版就上 dmix 讓對話中也能播 | 延後：要改 Chromium 的輸出裝置（影響對話的聲音），要實機確認延遲與回音消除；見 §5 後續 1 |
| 總開關預設開 | 不採用（建議）：沒人聽過、沒量過音量；見 §2.5 |

## 4. 驗證

- 單元測試：duckd 的觸發規則（說話情緒不送、有音效才送、沒有 `duck-voice` 不出錯；本機手動表情帶 `sound` 才送、等回覆不卡控制迴圈、沒回覆是 `null`）；`duck-voice` 帶 `id` 時開始播就回 `played: true`、被擋下或播放失敗回 `false` 帶原因；`duck-voice` 的檢查順序與每個原因、試聽的回覆、播完 0.5 秒內不聽喚醒詞；設定 schema、設定頁的兩個 API；`--audition` 產生的檔可重現。
- 離線：21 個 wav 由程式重新產生與版控中的一致（既有測試）。
- **沒做**：部署、在鴨子喇叭上播、量音量、確認對話中 Chromium 是否一直佔著喇叭。
- **未完成**：代表真實狀態的音效裡，`help_call`、`charge_start` 沒有任何程式觸發，只有試聽會播；鴨子求救、充電時**現在不會叫**（§2.3、§5 後續 3）。`battery_low` 2026-12-05 起由快沒電預警觸發（ADR-0012 補充 2026-12-05；單元測試，沒有在實機上觸發過）。

## 5. 後續（不在這一版）

1. **對話中也播 Nous 叫的表情音效**：喇叭改用 ALSA dmix（Chromium 與 `duck-voice` 共用），實機確認對話聲音不受影響、Nous 不會把音效當成使用者在說話，再加一個預設關的設定。說話情緒仍然不播。
2. **Nous 點播（duck-link `sound`）**：hello 回報可點播的清單（社交類），`_do_sound` 轉給 `duck-voice`，ack 標 `unconfirmed`，Nous 端加 `app.duck.sound`（`reversible_write`）。
3. 代表真實狀態的表情（求救、低電量、充電、開機）接上 duckd 時，一起決定它們的音效要不要受總開關控制（建議：求救與低電量不受社交總開關限制，但受本機靜音與夜間規則；夜間求救照 ADR-0010 待決第 5 項）。
4. 語音改設定（ADR-0021）加「關掉表情音效」「表情音效小聲一點」（只能往安靜的方向）。
5. 使用者試聽後調音色與音量等級（改 `sfx_synth.py`、重新產生），把 manifest 的 `listened` 改成 true。
6. 設定頁顯示表情音效最近播了幾次、被擋下的原因統計（現在只在 `duck-voice` 的 log）。

## 6. 待使用者決定

1. 總開關預設關（§2.5）可以嗎？
2. 這一版「對話中一律不播」可以接受嗎？還是要排後續 1（dmix）？
3. 節流數字（間隔 4 秒、每分鐘 6 個）與表情音效音量預設 0.3：試聽後再定。
4. 夜間時段要不要也擋「用鴨子喇叭播」的試聽？（現在不擋，§2.4；本機靜音擋得住。）
