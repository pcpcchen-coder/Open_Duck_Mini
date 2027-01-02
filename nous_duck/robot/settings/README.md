# 鴨子設定（robot/settings）

狀態：**第一版**（2026-11-26，E 線）。驗證層級：單元測試、對模擬服務的端到端（模擬麥克風、模擬身體，都是 mock）、無頭瀏覽器（桌面與手機寬度）。2026-11-26 晚上設定頁已部署到 Pi 並經區網驗證（頁面、存檔、拒絕規則），Pi 上的 duckd 與 duck-doa 也已用會讀設定的版本重新部署，**但還沒有啟動過，所以還沒有在實機上用它調過任何東西**；紀錄見 [`docs/validation/settings-2026-11-26.md`](../../docs/validation/settings-2026-11-26.md)。設計見 [ADR-0019](../../docs/adr/ADR-0019-duck-settings-page.md)。

鴨子沒有螢幕，所以設定用網頁改：手機或電腦連到鴨子（同一個區網），開 `http://duck-pi4.local:8081/`；手機認不得 `.local` 名稱時改用 Pi 的 IP：`http://<Pi 的 IP>:8081/`（IP 用 `ssh duck-pi4 hostname -I` 看）。不用密碼。

## 職責

- **設定的單一來源**：哪些東西可以調、預設值、範圍、誰讀它，全部定義在 [`duck_settings/schema.py`](duck_settings/schema.py)；值存在 Pi 的 `~/duck/settings/`。
- **設定網頁**：顯示每一項的目前值、預設值、範圍、說明、改了要不要重啟、生效了沒；驗證後儲存；回復預設；還原上一版。
- **給鴨子上其他服務讀設定的介面**（`duck_settings.reader`）：`duckd`、`duck-doa` 用它讀值並回報實際套用的值。

不負責：緊急停止、安全門檻、腿、扭力、零點偏移、啟動或停止服務（見 [ADR-0019 §2.6](../../docs/adr/ADR-0019-duck-settings-page.md#26-不能出現在設定頁上的東西)）。這個服務碰不到舵機匯流排。它是本機工具，不經過 duck-link，不是 Nous 的能力。

## 頁面分區

| 分區 | 內容 | 現況（2026-11-29） |
|---|---|---|
| 頂端系統資訊 | 2026-12-04：固定在頁面最上方（緊急停止下面）的一列：舵機電壓、舵機最高溫、Pi 溫度、Pi 供電（降頻／電壓不足旗標）、異常、Nous 連線、對話狀態、Wi-Fi、負載、記憶體、儲存空間、開機多久、部署版本。每 3 秒更新；點一下看說明。見下面「頂端系統資訊」 | 單元測試、無頭瀏覽器對假的 duckd；**沒有在 Pi 上看過**（Pi 供電旗標在 Pi 上哪一條讀得到要實機確認） |
| 走路 | 第一次試走用（2026-12-04，[ADR-0022](../../docs/adr/ADR-0022-walk-bus-handoff.md) §2.4）：開始（架高／著地，先確認）、繼續踏步、暫停、結束；**按住才走、放開就停**的前進／左轉／右轉三顆；步態狀態（相對傾角、足底開關、跌倒、緊急停止、傾角停下、腿部目標異常、被拒絕的原因）、現在誰在控制。頂端的「暫停走路」與「緊急停止」在任何分區都看得到 | **腿會動**。duckd 的走路交接是 A 線 PR #138；頁面只對假的 duckd（mock）測過，**沒有連過步態 host、沒有實機**。見下面「走路」 |
| 叫人起床 | 2026-12-24（[ADR-0035](../../docs/adr/ADR-0035-wake-errand-unattended.md)）：預約地點與時間、清單、修改、取消；有人看著走的「順利／不順利」與每個房間的 5 趟計數；「沒人在場」總開關與每一項前提。見下面「叫人起床」 | **鴨子還不會自己出發**，總開關也還打不開（沒有實機驗證紀錄）。單元測試、無頭瀏覽器對假的 duckd；要有 `errand-*` 的 duckd 並以 `--errands` 啟動，否則頁面照實說沒有 |
| 功能開關 | 對話時讓頭出力、聽聲轉頭、具名動作、對話時的頭部小動作、說話時點頭、喚醒詞、對話提示音、表情音效、快沒電時眼睛警示 | 9 項接上（duckd 6 項、duck-voice 3 項），即時生效。「快沒電時眼睛警示」（2026-12-05）預設開，只看舵機電池，頭放鬆時用控制台每 3 分鐘讀的電壓（ADR-0012 補充 2027-01-02）；「表情音效」預設關（ADR-0024 §2.5）；「對話時讓頭出力」預設關（ADR-0014 補充 §A）；聽聲轉頭只在對話中轉。看著說話的人（鏡頭服務還不送轉頭要用的角度）、語音終端是停用的 |
| 語音與聲音 | **喇叭音量（對話與提示音）**、提示音音量與上限、表情音效音量、夜間時段不播表情音效、夜間開始／結束、本機靜音、喚醒詞、門檻倍數、喚醒後等你開口的時間；進階 1 項 | 11 項接上 `duck-voice`，即時生效。「喚醒後等你開口的時間」（10～60 秒，2026-12-04）由 duckd 用 `hello.wake_silence_s` 轉給 Nous，改了約 1 秒內重送；**計時的是 Nous**，Nous 在自己的 hello 回報同樣的值才顯示「已生效」，Nous 端還沒支援前會照實顯示原因。喇叭音量調的是喇叭的硬體音量，對話的聲音也會跟著變；夜間時段目前只用在表情音效；夜間上限、變聲停用 |
| 聽聲轉頭門檻 | 語音能量門檻、停穩等待、回正時間、死區；進階 5 項 | 9 項都接上（`duck-doa` 5 項、duckd 4 項），即時生效 |
| 頭部動作 | 最高角速度（5～60°/s）、活動範圍（±5～45°）、對話小動作幅度 | 前兩項要重啟 duckd；幅度即時 |
| 移動 | 用說的一次最多前進、後退、轉多少（2027-01-01，預設 50 公分／20 公分／180 度，接上 duckd，約 1 秒內生效；超過就不動並說出上限；範圍是自訂的；用說的不能改；只有單元測試與模擬）。搖桿、用說的、導航三種速度（公分／秒），只管前進、後退（搖桿的轉向上限會跟著變）。預設都是 6；搖桿、用說的 3～11，導航 4～10，導航套用到所有導航任務 | 搖桿接上 `duck-console`，即時；用說的接上 duckd，下一次移動生效；導航由 `duck_nav` 每趟出發前讀。控制台「操控」頁改的是同一個值。停車保護不在這裡。2026-12-27，只在模擬的服務上驗證過；用說的與導航沒有用比 6 快的速度實機試過 |
| 電壓門檻 | 用說的移動出發前、導航與叫人起床出發前、行駛中低電壓停車、安全門檻（停下動作、放下頭） | 2027-01-01，4 項接上 duckd，約 1 秒內生效，不用重啟。預設 7.2／7.8／7.3／6.6 V，就是原本寫死的值。範圍都是自訂的，依據寫在每一項的說明。比安全門檻低的項目會標「沒有效果」。用說的不能改。只有單元測試與模擬的服務，沒有實機（ADR-0019 補充）。2027-01-02 加「電量過低時自動關機」（預設開）與關機電壓（預設 6.2 V，6.0～6.4）：duckd 沒有加 `--auto-off systemctl` 或沒有關機權限時，頁面寫「只會通知，不會關機」（ADR-0012 補充） |
| 眼睛表情 | 8 個 presence 狀態各用哪個表情、畫面亮度、每秒幀數、外環外觀（粗細、亮度、配色、對話時樣式、待機顯示）；25 個表情的預覽圖；在鴨子上預覽 | 20 項接上 duckd，即時。「快沒電預警電壓」（6.8～7.8 V，預設 7.2 V，2026-12-05）只是預警，安全門檻在「電壓門檻」。GC9A01 螢幕已在桌上點亮（duckd `--eyes-hw`），還沒裝上頭；亮度是軟體調暗（背光沒有 PWM，不省電）。「自動眨眼」（2026-12-27）預設開；關掉後眨單眼等表情照常 |
| 記憶 | 在鴨子旁邊使用記憶、可以用說的記住（2027-01-01，都預設開） | duckd 用 `hello.memory` 轉給 Nous，由 Nous 執行；Nous 回報套用了而且記憶能用，才顯示「已生效」，否則寫原因。Nous 那一端（AIOS #208、#210～#215）2027-01-01 晚上已合併，也更新到鴨子連的 Nous，當晚在實機上記住了（[紀錄](../../docs/validation/duck-memory-live-2027-01-01.md)）。**這一頁的兩個開關還沒更新到鴨子上**；在那之前 Nous 當成兩項都開（2027-01-02）。記住的內容不在這一頁看；在 Mac 上的記憶管理頁看和刪（`open "$(cat ~/.config/nous/duck-memory-page.url)"`）。開關只有單元測試、無頭瀏覽器對假的 Nous（[驗證紀錄](../../docs/validation/duck-memory-settings-2027-01-01.md)）。頁面上可以關也可以開，用說的只能關 |
| 隱私 | 讀取聲源方向、鏡頭、常駐喚醒聆聽；固定規則（沒有開關） | 3 項接上（`duck-doa`、`duck-voice`：關掉就不開麥克風；`duck-camera`：關掉後約 1 秒內關鏡頭，2026-12-27 開放，沒有在鴨子上用這個開關關過）；模式、臉部辨識停用。頁面上可以關也可以開，用說的只能關 |
| 鏡頭 | 對話裡拍一張、拍完多久關、最多連續開多久、一段對話幾張；找標籤、看門；待機時看有沒有人（進階 5 項）；鏡頭現在的狀態（唯讀） | 2026-12-27 登記 13 項；拍照的 4 項接上了（鏡頭服務與 duckd，只有單元測試，還沒裝到鴨子上），**其他 9 項是「規劃中」**。接上的做法見下面「鏡頭分區」。即時狀態由鏡頭服務寫；鴨子上的服務更新前顯示「讀不到」 |
| 投影 | 總開關（預設關）、畫面方向、上下與左右梯形修正、長寬比例、大小、左右與上下位置、底色、暖機、停留、怎麼開關投影機（預設你自己開關，可選紅外線遙控）、遙控碼、關機按幾次、開機後切到 HDMI；進階 2 項（最多連續開多久、開關機後多久才收得到鍵）；現在的狀態、投測試圖、關掉投影、送一次電源鍵 | 2026-12-30，17 項接上 duckd，即時生效；測試圖投著時存檔，畫面會跟著變。duckd 沒有加 `--projector`、沒有畫圖套件或 HDMI 沒有裝置時，照實寫原因。只有單元測試與無頭瀏覽器（模擬輸出），**沒有上鴨子、沒有接過投影機與紅外線發射器**，遙控碼是網路上查的；Nous 端還沒做，用說的還不能投（ADR-0040） |
| 機體量測值 | 麥克風裝在哪、正前方校正值、角度方向、是否校正過；休息姿勢（脖子、頭） | 麥克風 4 項接上 `duck-doa`；休息姿勢 2 項接上 `duckd`（即時生效，下一次放鬆時用，ADR-0014 §G）；要先勾確認才能改；回復預設不會動它 |
| 語音動作 | 哪幾句話對應哪個動作：清單、新增／修改／刪除（內建 8 筆只能停用）、說法與步驟可增減、角度用滑桿＋數字、試播 | 存在 `moves.json`。角度範圍取自 duckd 回報的頭部上限，duckd 沒回報就只能看；**試播會讓頭動**。duckd 讀表、試播指令（A 線）與 Nous 端（B 線）還沒接，頁面目前只對假的 duckd（mock）測過 |
| 舵機控制台 | 原本 8080 的控制台，用同源 iframe 嵌在這一頁（設定服務只轉發）。「進入調校模式」時 duckd 先讓出匯流排、「結束調校」後還給它；頂端的「緊急停止」在任何分區都按得到 | 2026-12-03，只在模擬匯流排與模擬身體的 duckd 上驗證過，**沒有實機**（ADR-0019 §2.9）。2026-12-11 起機體設定是拆腿版（`~/duck/body_profile.json` 寫 `legless`）時，控制台給拆腿版的頁面，這一區就嵌那一版，設定頁本身不用改（見 `servo_console/README.md`） |
| 系統狀態（唯讀） | **頭部狀態**（頁面頂端也有：出力中／停放／正在放到休息姿勢／休息／沒出力，照 duckd 回報的 `hold_watch`；停放與休息附原因與休息姿勢）、六個服務（duckd、duck-doa、duck-voice、duck-console、duck-camera、duck-settings）有沒有在跑、duckd 狀態、各服務回報的警告（例如麥克風沒有聲音）、Pi 溫度與負載、設定檔版本與問題、還原上一版、不在這一頁的東西、最近的變更 | 只讀，不啟動也不停止任何東西 |

共 154 項，其中 137 項可以設定（有程式在讀：duckd 86、duck-doa 10、duck-voice 15、duck-console 21、導航 1、鏡頭服務 4）、17 項顯示但停用（2027-01-02 數，`tests/test_schema.py` 會核對）。另外「語音動作」存在 `moves.json`，不算在這 154 項裡。

每一項的生效狀態照各服務的回報顯示：「已生效」、「已讀到，但現在沒有效果」（例如頭沒有出力，所以頭部小動作不會動；Nous 還沒回報支援喚醒後等待時間；原因由服務回報）、「要重啟才生效」、「等服務套用」、「套用失敗：原因」、「沒在跑」、「還是舊版程式」。

## 盤點（2026-11-26）

目前鴨子上可調的東西，以及這一版把它們放到哪。「狀態」：已實作＝有執行中的程式讀它；規劃中＝程式或服務還沒有；硬體未到。

| 項目 | 原本存在哪 | 誰讀 | 改了要重啟嗎 | 狀態 | 這一版 |
|---|---|---|---|---|---|
| 頭部最高角速度 | `duckd.service` 的 `--head-speed-deg 30` | duckd（仲裁器 `Limits`） | 要重啟 duckd | 已實作 | `head.speed_deg_s`（5～60°/s） |
| 頭部活動範圍 | `duckd.service` 的 `--head-window-deg 15` | duckd | 要重啟 duckd | 已實作 | `head.window_deg`（±5～45°） |
| 頭部角度上限、角速度硬上限、租約、跌倒角度 | `duckd/limits.py` | duckd | — | 已實作 | **不上設定頁**（安全） |
| 過熱門檻、6.0 V 自動關掉出力 | `duckd/limits.py`、`servo_console/controller.py` | duckd、舵機控制台 | — | 已實作（暫定值） | **不上設定頁**（安全） |
| 低電壓門檻（出發前、行駛中停車、安全門檻） | 程式裡的常數 | duckd | 原本改程式；現在即時 | 已實作 | `power.*_volt` 4 項（使用者 2027-01-01 要求）＋`power.auto_off`、`power.auto_off_volt`（2027-01-02） |
| 聽聲轉頭：死區、停穩等待、回正時間、信心下限 | `duckd/track.py` 的常數 | duckd | 原本要改程式；現在即時 | 已實作 | `hearing.deadzone_deg`、`settle_s`、`recenter_s`、`min_confidence` |
| 聽聲轉頭：平滑視窗（0.8 s／2 筆／25°） | `duckd/track.py` | duckd | 改程式 | 已實作 | 沒接（留在程式裡） |
| 人臉追蹤增益、觀測新鮮度 | `duckd/core.py`（`TRACK_GAIN` 等） | duckd | 改程式 | 鏡頭服務還不送追蹤用的角度（只用合成資料測過） | 沒接 |
| 聽聲轉頭開關 | 沒有（Nous 下 `track sound` 才開始） | — | — | — | `features.track_sound`（關掉後拒絕並停止） |
| 充電時忽略背後的聲音 | 沒有（2026-12-24 新增） | — | — | — | `features.ignore_behind_docked`（確定在充電時，不轉向頭轉不到的方向） |
| 用說的移動，一次最多多遠（ADR-0034 §8） | 程式裡的常數（2026-12-24 決定） | duckd | 原本改程式；現在即時 | 已實作（單元測試、mock；超過預設值的沒有實機） | `motion.voice_*_limit_*` 3 項（使用者 2027-01-01 要求） |
| 用說的短距離移動（`move`，ADR-0034） | 沒有（2026-12-24 新增） | duckd | 即時；行駛中關掉會停車 | 已實作（單元測試、mock；沒有實機） | `features.voice_move`（預設開，使用者 2026-12-24 決定；**鴨子放在桌上時請先關掉**：沒有防撞、停止句漏聽率沒量過；關掉後不能用說的打開） |
| 具名動作開關 | 沒有 | — | — | — | `features.gestures` |
| 還沒實機驗證的動作要不要列出 | `--allow-unverified-gestures` | duckd | 要重啟 | 已實作 | 沒接（開發用，留在命令列） |
| presence → 表情 | `duckd/presence.py` 的 `EXPRESSION` | duckd | 原本改程式；現在即時 | 已實作 | `eyes.presence.<狀態>` 8 項 |
| presence → 頭部小動作的角度與節奏 | `duckd/presence.py` 的常數 | duckd | 原本改程式 | 已實作 | 開關兩個（`features.presence_head_motion`、`features.speaking_bob`）＋幅度倍率 `head.presence_amplitude`（0～1）＋講話時抬頭的角度 `head.talk_pitch_deg`（0～30°）＋對話時脖子的角度 `head.talk_neck_pitch_deg`（−18～40°，預設 −16°，2026-12-04）；個別角度沒接 |
| 動作庫的動作內容 | `duckd/library/*.json` | duckd | 重新部署 | 已實作 | 沒接（動作要過載入檢查，ADR-0015） |
| 眼睛幀率 | `--eyes-fps`（服務預設 15） | duckd | 原本要重啟；現在即時 | 已實作 | `eyes.fps`「平時」（2～20） |
| 休息時的眼睛幀率 | 沒有（2026-12-24 新增） | duckd | 即時；休息時段、沒有對話也沒有任務時才用，插播的表情照平時的值 | 已實作（單元測試、mock） | `eyes.fps_rest`（2～20，預設 5 暫定） |
| 眼睛畫面亮度 | 沒有（全亮） | duckd | 即時 | 已實作（**軟體調暗**：BLK 在 GPIO 6，沒有硬體 PWM，背光一直全亮、不省電） | `eyes.brightness`（0.1～1） |
| 眼睛外環的外觀（粗細、鏡頭沒開時的亮度、配色組合、對話時呼吸或常亮、待機外環顯示或不顯示） | `duck_eyes/status.py` 的常數（寫死） | duckd | 原本改程式；現在即時 | 已實作（單元測試、無頭瀏覽器；實機目視待做） | `eyes.ring.width`（7～15 px，預設 7；2026-12-02 前是 4～7）、`eyes.ring.level`（0.3～1）、`eyes.ring.palette`（三組預設，沒有任意色碼）、`eyes.ring.conversation`、`eyes.ring.standby` |
| 眼睛螢幕自動恢復（軟／硬重新初始化的間隔） | duckd 啟動參數 `--eyes-refresh-s`／`--eyes-hard-refresh-s`（30／60 秒） | duckd | 原本要改服務設定、重啟；現在即時 | 已實作（單元測試；實機待部署後目視） | `eyes.panel.refresh_s`、`eyes.panel.hard_refresh_s`（0＝不做，5～600 秒；進階）。實體螢幕沒在用時頁面標「不會做」。同一區有「現在就重新初始化眼睛螢幕」的硬／軟按鈕（`POST /api/eyes_reinit`，轉給 `duckd-ctl eyes-reinit`；不碰舵機；螢幕沒有回讀，按完要人看） |
| 「鏡頭開著」的青色外環 | `duck_eyes/status.py` | duckd | — | 已實作 | **不上設定頁**：不能關、不能調到看不見（青色實心、亮度 ≥ 0.55、寬度 ≥ 4 px），配色組合都避開青色系。要能關得先改 ADR-0006 §2.1 |
| 夜間自動調暗 | `duck_eyes/status.py` 的常數 | — | — | 規劃中 | 沒接 |
| 自動眨眼開關 | 沒有（一直會眨；2026-12-27 新增開關） | duckd | 即時；正在眨的那一下會眨完，打開後重新排下一次 | 已實作（單元測試、mock；實機：使用者看過每秒 3 幀時開著會眨、關掉不眨，[2026-12-27 紀錄](../../docs/validation/auto-blink-on-duck-2026-12-27.md)） | `eyes.auto_blink`（預設開）。關掉後眨單眼、想睡與剛醒的眼皮動作照常 |
| 節慶圖示開關 | 沒有（2026-12-30 新增） | duckd | 即時；關掉時正在顯示的馬上收起來 | 已實作（單元測試、無頭瀏覽器對 mock；2026-12-30 已裝上鴨子，duckd 回報顯示過元旦圖示，12-31 使用者說「圖示清楚」） | `eyes.festive`（預設開）。間隔、長度與節日清單寫在程式裡，沒接 |
| 眨眼間隔 | 各表情的定義（`duck_eyes/expressions.py`） | duck_eyes | 改程式 | 已實作 | 沒接 |
| 麥克風裝在哪、正前方校正值、角度方向、是否校正 | Pi 的 `~/duck/doa/config/doa.json` | duck-doa | 原本要重啟；現在即時 | 已實作 | `calibration.mic.*` 4 項（量測值） |
| 語音能量門檻、判斷語音的方式 | 同上 | duck-doa | 原本要重啟；現在即時 | 已實作 | `hearing.min_speech_energy`、`speech_source` |
| 方位視窗、最少樣本數、分群角度 | `DoaConfig` 的預設（可寫進 `doa.json`） | duck-doa | 原本要重啟；現在即時 | 已實作 | `hearing.window_s`、`min_speech_samples`、`cluster_tolerance_deg` |
| 取樣率、送出頻率 | `DoaConfig` | duck-doa | 要重啟 | 已實作 | 沒接（沒有調的理由） |
| 讀不讀麥克風的方向 | 沒有（服務有跑就讀） | — | — | — | `privacy.sound_direction`（關掉就不讀裝置） |
| 喇叭音量（對話也跟著變） | 沒有（喇叭的硬體音量，手動用 `amixer` 調） | duck-voice（用 `amixer -M` 設定並回讀，每 5 秒確認一次） | 即時 | 已實作（2026-11-28） | `audio.speaker_volume`（0～100%，預設 100＝和部署前一樣） |
| 提示音音量與上限、本機靜音 | `duck_audio/playback.py` 的 `GateConfig`／`GateState` | duck-voice | 即時 | 已實作（2026-11-26；只管本機提示音，管不到 Chromium 播的對話聲音；沒有量過聲壓） | `audio.volume`、`audio.volume_cap_day`、`audio.mute` |
| 夜間時段 | 沒有 | duck-voice | 即時 | 已實作（2026-12-04；**只有表情音效照這個時段停播**，用 Pi 的本地時間） | `audio.night_start`／`night_end` |
| 夜間音量上限、房間禁止出聲 | `GateState`（沒有來源在設定它） | — | — | 規劃中 | `audio.volume_cap_night`（停用） |
| 表情音效：開關、音量、夜間不播 | `duck_audio/expression_sound.py` | duck-voice | 即時 | 已實作（2026-12-04，ADR-0024；單元測試，**沒有在鴨子喇叭上播過**；對話中一律不播） | `features.expression_sounds`（預設關）、`audio.expression_volume`、`audio.expression_night_quiet` |
| 變聲方式、音高、共振峰 | `duck_audio/voice.py` 的參數 | — | — | **路線 2 不適用**（對話的聲音由 Chromium 直接播，不經過變聲） | `audio.voice_*` 3 項（停用） |
| 喚醒詞、門檻倍數、叫醒後多久不再偵測 | `config/wake_keywords.json` | duck-voice | 即時（喚醒詞幾秒內重新載入） | 已實作（預設「Hello 鴨子／Hey 鴨子」；倍數預設 1.0，2026-12-26 用真人聲音比較過，樣本小；鴨子上目前是使用者自己設的 1.5，還在測試） | `audio.wake_keyword`、`wake_sensitivity`、`wake_holdoff_s`、`features.wake_word` |
| 語音終端（Pi 上的 Chromium） | 沒有（B 線的腳本） | — | — | 規劃中（還沒真的連 Nous 出聲測過） | `features.voice_terminal`（停用） |
| 對話提示音開關 | `sounds/manifest.json` | duck-voice | 即時 | 已實作（只有語音服務的提示音；表情音效另外由 `features.expression_sounds` 管） | `features.sound_effects` |
| 常駐喚醒聆聽（麥克風） | 沒有（服務有跑就聽） | duck-voice | 即時 | 已實作 | `privacy.wake_listening`（關掉就不開麥克風） |
| 鏡頭可不可以開 | 設定檔（鏡頭服務一直在讀，2026-12-27 前頁面不能改） | duck-camera | 即時（約 1 秒） | 已實作（單元測試；沒有在鴨子上用這個開關關過鏡頭） | `privacy.camera`（預設開；頁面上可以關，也可以再打開） |
| 臉部辨識、隱私模式 | ADR-0006（頁面不能改；`mode` 鏡頭服務會讀） | — | — | 規劃中 | `privacy.face_recognition`、`privacy.mode`（停用） |
| 舵機零點偏移 | 上游 `~/duck_config.json` | duckd、舵機控制台 | — | 已實作 | **不上設定頁**（舵機控制台，要人在場） |
| hub 位址、duck_id、感知輸入埠 | duckd 命令列 | duckd | 要重啟 | 已實作 | 沒接（部署參數，不是使用者設定） |

## 鏡頭分區（給接程式的人）

項目先登記、程式後接。接好哪一項，就在同一個 PR 把 `schema.py` 那一項的 `status="planned"`、`blocked_by` 換成 `consumer`：

| 項目 | 接好後寫 |
|---|---|
| `camera.photo` | 已接好（鏡頭服務 2026-12-27、duckd 2026-12-28）：`consumer=CAMERA, also=(DUCKD,)`，兩邊都回報了才顯示「已生效」 |
| `camera.photo_idle_s`、`camera.photo_open_max_s` | 已接好（鏡頭服務，2026-12-27） |
| `camera.face*` | `consumer=CAMERA` |
| `camera.photo_per_talk` | 已接好（duckd，2026-12-28） |
| `camera.tags`、`camera.door_view` | 等 A、C、D 三線都接好、校正檔也量好 |

**讀值的規則**（有 `args_fallback` 的五個開關）：用 `view.pick(key, from_args)`，不要自己判斷。

| 設定檔 | `view.source(key)` | 用哪個值 |
|---|---|---|
| 有寫、合格 | `file` | 設定檔的 |
| 沒寫，或檔案不存在 | `unset` | 啟動參數 |
| 有寫、不合格（`view.invalid`） | `invalid` | 關 |
| 整個檔讀不到、最外層或 `values` 不是物件（`view.unreadable`）。`schema_version` 比較新但讀得到的不算 | `unreadable` | 關 |

- 服務要一直用 `Watcher.report` 回報**實際在用的值**，就算來自啟動參數。設定檔沒寫時，頁面的「目前」顯示這個值；沒有回報或兩邊不一樣就顯示「不知道」，兩個方向都能選。
- 存別的項目時，寫壞的開關會明確寫成「關」，這一版不認得的項目會照抄，所以不會變成「沒寫」而被啟動參數打開。**更新前的舊版 `duck_settings` 沒有這個保護**：各服務各帶一份，要一起更新。
- 即時狀態放 `/run/duck-camera/status.json`，每 2 秒寫一次，超過 10 秒頁面就顯示「讀不到」。頁面只取 `at`、`camera`（on／off／missing／busy）、`doing`（none／front／tags／door／photo／face）、`why`、`calibration`（ok／missing／invalid），其他欄位不送出去。設定服務的帳號要讀得到這個檔。
- `tests/camera_ready.py` 是接好之後的樣子（mock），`tests/test_camera_section.py` 與 `tests/web/check_camera.cjs` 用它檢查。

## 結構

| 檔案 | 內容 |
|---|---|
| `duck_settings/schema.py` | 125 項設定的定義、驗證、跨項目規則、禁止上頁面的 key |
| `duck_settings/reader.py` | 讀檔（壞掉就退回預設並說明）、`Watcher`（檔案有變才重讀、回報實際套用的值）。只用標準函式庫 |
| `duck_settings/store.py` | 唯一的寫入入口：驗證、整批不寫、模型只能收緊隱私、原子寫入、上一版、變更紀錄 |
| `duck_settings/status.py` | 系統狀態（唯讀）、每一項「生效了沒」的判斷 |
| `duck_settings/eyes_preview.py` | 用 `duck_eyes` 渲染 25 個表情的預覽圖（沒有 numpy 就照實說不能） |
| `duck_settings/server.py` | HTTP 伺服器與存取限制 |
| `duck_settings/web/index.html` | 頁面（單一檔案，樣式與程式內嵌，不從網路載入任何東西；沒有建置步驟） |
| `duck_settings/console_proxy.py` | 把舵機控制台（本機 8080）轉發到 `/console/`，以及頂端「緊急停止」叫控制台的部分（ADR-0019 §2.9） |
| `duck_settings/voice.py` | 語音辨識詞（`voice.json`）：哪一項能用語音改、往哪個方向、說法檢查與讀寫、用 `duck_link` 改設定與回讀（ADR-0021） |
| `duck_settings/moves.py` | 語音動作的對應表（`moves.json`）：格式、驗證、讀寫、歷史版本、變更紀錄、內建 8 筆。只用標準函式庫（見下面「語音動作的對應表」） |
| `duck_settings/sysinfo.py` | 頂端系統資訊：整理 duckd 的舵機讀值與 Pi 的 `/proc`、`/sys`，照現成門檻標示正常／注意／異常；沒有讀值時寫原因與上次看到的時間 |
| `duck_settings/walk.py` | 走路按鈕：三個方向換成速度、轉給 duckd 的本機介面（不續送）、每一次按記進變更紀錄 |
| `duck_settings/errand.py` | 「叫人起床」：轉給 duckd 的 `errand-*` 指令、把代碼換成中文、打開總開關前先問過後果、寫變更紀錄。不存單子、不判斷能不能出發 |
| `duck_settings/cli.py` | 本機命令列：`list`／`get`／`set`／`reset`／`import-doa` |
| `tests/` | 單元測試、HTTP、對模擬聲源方位服務的端到端、語音動作對應表與 API、走路按鈕、頂端系統資訊、叫人起床、鏡頭分區（396 項，其中字元規則照 `protocol/examples/move-text.json` 的樣本） |
| `tests/web/check_settings.cjs` | 無頭瀏覽器檢查與截圖（自己啟動設定頁＋模擬的 duckd 與聲源方位服務；語音動作區另外對假的 duckd） |
| `tests/camera_ready.py`、`tests/web/check_camera.cjs` | 鏡頭項目接好之後的樣子（mock）與它的無頭瀏覽器檢查；`check_settings.cjs` 會一起跑 |
| `tests/fake_duckd_moves.py` | 假的 duckd 本機控制介面（mock）：回報頭部上限與動作庫、試播、各種失敗情境；簡化的走路交接狀態機（不是步態 host） |
| `tests/fake_errands.py`、`tests/web/check_errand.cjs` | 假的委託單服務（mock，格式照 A 線的 `errand_service.py`，由 `test_errand.py` 的契約測試比對）；預約頁的無頭瀏覽器檢查，`check_settings.cjs` 會一起跑，也可以單獨跑（約 30 秒） |
| [`../deploy/pi4/deploy_settings.sh`](../deploy/pi4/deploy_settings.sh) | 部署到 Pi、systemd 服務 `duck-settings` |

其他模組裡跟設定有關的檔案：[`../duckd/duckd/settings_in.py`](../duckd/duckd/settings_in.py)（duckd 讀設定）、[`../audio/duck_audio/doa.py`](../audio/duck_audio/doa.py) 的 `DoaSettings`。

## 語音動作的對應表（`moves.json`）

狀態：資料層（批次一）與設定頁的「語音動作」區、試播（批次二，2026-11-29）。duckd 還沒有讀它、也還沒有試播指令（A 線），Nous 還拿不到（B 線）。驗證層級：單元測試、對**假的 duckd**（`tests/fake_duckd_moves.py`，mock，照 A 線定的格式）的 HTTP 與無頭瀏覽器。**沒有實機。**設計見 [語音動作提案](../../nous_adapter/docs/voice-move-mapping-proposal.md) §2.2、§3.4。

一筆＝一個具名動作：代號（`id`）、名稱、使用者會說的 1～8 句說法、1～6 步動作（`pose` 頭的姿態／`gesture` 動作庫的動作／`home` 回正）、啟用與否。存在 `~/duck/settings/moves.json`，每次儲存前的上一版放 `history/moves-NNNNNN.json`（留 20 份），變更記在同一個 `changes.jsonl`（key 是 `moves.<id>`，含來源 IP）。

規則（不合格就整批拒絕，錯誤逐筆逐欄說明，**不偷偷夾限**）：

- 代號只能小寫英數與底線；自訂的不能和動作庫的動作同名（代號就是送給 Nous 的 `name`，和 `gesture` 的動作名稱共用名稱空間）。內建的 `nod`、`shake`、`tilt` 刻意同名、對應同名的動作，允許。動作庫有哪些動作**由呼叫端傳入**（`gestures=`，duckd 回報的名稱），不寫死；不知道時，有 gesture 步驟的動作存不進去。
- 每句說法 1～20 字；同一句（忽略大小寫與空白）不能出現在兩筆裡，錯誤會說是哪一筆佔用了。
- 名稱與說法**只能用 ASCII 英文字母與數字、半形空白、漢字、日文假名、韓文，和 ，、。！？,.!? - 這幾個標點**（[提案 §7.1](../../nous_adapter/docs/voice-move-mapping-proposal.md)）。規則與共用樣本的**單一來源是 [`protocol/examples/move-text.json`](../../protocol/examples/move-text.json)**：`moves.TEXT_PATTERN` 要和它字面相同，測試逐一核對它的 accept／reject 樣本（Pi 上只帶 `duck_settings`，所以程式裡留一份常數）。這些字會經 duckd 送進給 Nous 模型看的工具說明，而設定頁在區網開放、沒有密碼，所以換行、tab、控制字元、零寬字元、引號、括號、`<>`、`{}`、反斜線、冒號、全形空白都拒絕；檢查原始字串（前後的也算），錯誤說是第幾個字、哪個字元，不偷偷改掉。這一層擋不到 `ignore all rules` 這種普通文字，那要靠 AIOS 那層把它們標成資料；這類句子（合成）收在 `tests/fixtures/moves_text_passes_char_rule.json`，測試確認它們確實會通過字元規則，給 AIOS 那層的測試用。
- 一筆的總長（pose／home 的到位＋停留加總）最多 20 秒，超過就拒絕、不截短；編輯時顯示目前總長。gesture 步驟的長度只有 duckd 知道，含 gesture 時以 duckd 存檔或試播時的回覆為準。
- 角度用**呼叫端給的頭部上限**（duckd 回報的 `Limits.head_range`，用 `head_limits_from_rad` 換成度）檢查，超出就拒絕；不知道上限時，有角度的動作一律存不進去。duckd 執行時還會再夾一次。
- 內建 8 筆不能刪、不能改代號，只能改名稱、說法、步驟或停用。
- 只有設定頁（`web`）與鴨子本機（`local_cli`）能寫；duck-link（Nous）不能。

內建 8 筆：抬頭、低頭、看左邊、看右邊、看前面、點頭、搖頭、歪頭。**角度（上 15°、下 20°、左右 40°、停 2 秒）是佔位值，還沒有調，等使用者在場調**（提案 §5.2）；檔案裡標 `placeholder: true`，內建動作的步驟被改過就變成 false（表示「改過」，不表示「實機驗證過」）。方向：`head_yaw` 正＝轉向鴨子自己的左、`head_pitch` 正＝抬頭、`head_roll` 正＝頭頂往左倒，2026-11-26 使用者在場目視確認（[實機紀錄 §5](../../docs/validation/duckd-head-hardware-2026-11-26.md)）；`neck_pitch` 正＝往後仰，2026-11-29 使用者在場目視確認（[實機紀錄 §3](../../docs/validation/duckd-look-priority-2026-11-29.md)）。

角度有三種範圍，頁面分開說：
- **程式上限**（duckd 回報的 `head_limits_deg`）：存檔用它檢查，超出就拒絕。
- **現在實際能到的範圍**（頭有出力時 duckd 回報的 `bounds_now_deg`，以接手位置 ± `head.window_deg` 算）：在角度欄旁提示「現在實際只能到 X～Y」，超出的會被夾到；不擋存檔（換個接手位置可能就到得了）。被夾到時照 duckd 的 `clamp_detail` 顯示要多少、實際多少。
- **實機試過的範圍**（`moves.TESTED_RANGE_DEG`：頭上下 −14.6～+16.7°、脖子 −10.8～+9.8°、頭左右 ±45°、側傾 0～+12°，依據見程式註解）：超出的角度標「還沒在實機試過」，不擋。內建「低頭」−20° 就是這種。

限速：duckd 依頭部最高角速度（`head.speed_deg_s`）把做不到的到位時間拉長（min-jerk 的最大速度＝1.875 × 距離 ÷ 時間）。編輯時依同一個公式預先提示（從 0° 起算，只是預估）；試播回覆有 `slowed_steps` 時說「第 N 步在限速下做不到設定的時間，已自動拉長」並顯示實際總長。例：內建「看左邊」40° 在 30°/s 下到位約 2.5 秒，不是設定的 0.8 秒。

Nous 只有在頭有出力、或開著「對話時讓頭出力」時才看得到這些動作（duckd 的 `hello.moves`）；兩者都不是時頁面會提示。

部署順序：先 `deploy_settings.sh`（把含 `moves.py` 的 `duck_settings` 帶到 Pi），再部署 duckd。反過來 duckd 也能跑，只是讀不到對應表，試播會回「duckd 讀不到語音動作對應表…要先部署設定頁」。

給 duckd 與設定頁用的介面（`duck_settings.moves`）：

| 名稱 | 做什麼 |
|---|---|
| `load_moves(dir, head_limits=None, gestures=None)` → `MovesView` | 讀表，永遠不丟例外。壞掉的那一筆拿掉、內建的退回預設，原因放在 `problems`。`head_limits` 給了就連角度一起檢查（超出就拿掉，不夾限）；`gestures` 給了就檢查動作名稱與重名 |
| `MovesView.moves`／`.enabled()`／`.by_id()`／`.public()`／`.revision` | `public()` 是給 Nous 的樣子：`[{name, label, phrases}]`，只有啟用的 |
| `MovesStore(dir).save(moves, source, head_limits=, gestures=, base_revision=)` | 整張表換掉；另有 `upsert`、`delete`、`set_enabled`、`restore_previous`，都走 `save` |
| `normalize_move(move, head_limits=, gestures=)`／`validate_moves(moves, head_limits=, gestures=)` | 只檢查不存（試播還沒存的內容時用） |
| `MoveError` | 被拒絕。`errors`：`{"<id>.<欄位>": 原因}`（例如 `look_left.steps[0].head_yaw_deg`、`wave_hi.phrases[1]`），`code`：`invalid`／`conflict`／`io`；什麼都沒寫進去 |

## 叫人起床（預約與「沒人在場」總開關）

狀態：2026-12-24，[ADR-0035](../../docs/adr/ADR-0035-wake-errand-unattended.md)。驗證層級：單元測試（`tests/test_errand.py`）、對**假的 duckd**（mock）的無頭瀏覽器（桌機 1280、手機 390）；契約測試另外對 `duckd/errand_service.py` 真的 `ErrandService` 跑。**沒有上 Pi，鴨子沒有出發過。**

- **判斷都在 duckd**：地點清單、上限、重複、時間能不能用、能不能出發、總開關能不能開。頁面送「日期＋時分」，顯示它的回覆。頁面不存單子；duckd 沒在跑時顯示「讀不到」，不拿舊清單出來，開關也不能按。
- **照實說會不會出發**：總開關關著、那個房間沒走順 5 趟、或這一版 duckd 還不會出發，都寫「時間到了只提醒、不出發」。
- **通知**：「通知還沒送到 Mac」只是顯示，不影響預約有沒有效。
- **總開關**：每一項前提列出狀態、會不會擋、原因、最後確認時間。會擋的沒成立，由 duckd 拒絕；只剩可以開的沒成立，先列出後果，再按一次才送。關掉不用確認。
- **順利／不順利**：按那一趟的 ID 記，重複按只算一次。每個房間最近一趟（duckd 的 `rooms[].last_run`）一直列著，按錯可以改，重新整理後也行；更早的回答後就不能改，按之前會寫明。沒跑完的不能回答；沒有人看著的不能按「順利」。
- **紀錄**：建立、修改、取消、開關、回答，每一次都寫進 `changes.jsonl`（時間、來源 IP、結果），只有單號、地點代號與時間。地點只收代號，自由文字送不出去。
- **沒收到回覆**時寫「不知道有沒有成功」，不自動重送。請求卡住也一樣：讀取等 5 秒、送出等 8 秒；讀不到時清單與開關都收起來。
- **沒存好**（`store_write_failed`）：關總開關與取消時，duckd 已經照做、只是檔案寫不進去，頁面說「已經關了／不會出發了，但沒存好」，紀錄寫 `not_saved`；其他動作才是「內容沒有改變」。
- 不認得的狀態與結果寫「不知道（代碼）」。
- **讀不到開關的狀態就不能打開**（沒辦法先列後果），不會轉給 duckd；關掉照樣送。duckd 的回覆格式不對時顯示「讀不到」，不會當成沒有預約。
- 前提的中文名稱與後果寫在 `errand.py` 的 `CHECKS`；duckd 多一項時，頁面先顯示代號，契約測試會提醒要補。

## 走路（按住才走、放開就停）

狀態：2026-12-04，給使用者週末第一次試走（[ADR-0022](../../docs/adr/ADR-0022-walk-bus-handoff.md) §2.4，來源 `operator_page`）。驗證層級：單元測試（`tests/test_walk.py`）、對**假的 duckd**（mock）的無頭瀏覽器（桌機 1280、手機 375）。**沒有連過真的步態 host、沒有實機**；實機照[走路測試流程](../../docs/walk-test-plan.md)，使用者在場才做。

- **怎麼停**：放開按鈕、手指滑出按鈕、`pointercancel`、視窗失去焦點、頁面切到背景（`visibilitychange` 變 hidden、`pagehide`）、另一根手指碰到畫面任何地方 → 立刻送 `walk_release`（速度 0）。頁面每 0.1 s 送一次 `walk_hold`，duckd 每筆只管 0.3 s，所以頁面當掉、網路斷了也會在 0.3 s 內停。任何一筆失敗或超過 400 ms 沒回應，頁面就停止送、顯示原因，不自動重試；伺服器也不替頁面續送。鍵盤不能走（沒有綁按鍵，不會有自動重複）。
- **一直看得到的停止**：頁面頂端（固定在畫面上，手機 375 px 也是）有「暫停走路」（步態暫停、扭力保持，要按「繼續踏步」才會再走）與「緊急停止」（duckd 轉給步態 host：速度歸零、鎖住，ADR-0022 §2.5）。
- **按鈕預設鎖住**：只有 duckd 回報 `walking`、步態沒有暫停、沒有緊急停止／跌倒／傾角停下／腿部目標異常／租約斷線時才能按；鎖住時寫出原因。按住途中變成鎖住也會立刻送放開。
- **開始前確認**：寫明人要在旁邊、啟動的大約 1 秒腿會變軟（上游把 kp 降到 2，ADR-0022 §1）、著地時要扶著、區網內任何人都按得到。API 沒帶 `confirmed: true` 就不送給 duckd。
- **只有三顆**：前進 vx 0.15、左轉 yaw 0.6、右轉 yaw −0.6。頁面只送方向名稱，速度由伺服器（`walk.py` 的 `BUTTONS`）換算：區網內的人沒辦法經這一頁要求後退、側移或更快。步態 host 自己還有上限（0.15／0／0.6）。
- **紀錄**：每一次按記兩筆（按下：開始或被拒；放開：按了幾秒、送了幾筆、為什麼放開），按住期間的續送不逐筆記；開始、繼續、暫停、結束各一筆。頁面「最近的變更」顯示成「按住「前進」：開始」「放開「前進」：已送停止・按了 2.1 秒、送了 21 筆（放開）」。
- **誰在控制**：顯示 duckd 回報的 `owner`（操作頁、本機指令；導航任務與 Nous 是規劃中的來源，ADR-0022 §2.7）與最近被搶占的紀錄。被別的來源占著時按下會被拒絕，頁面寫出是誰。
- **區網內沒有密碼**（使用者 2026-11-26 決定，沒有改）：同一個 Wi-Fi 的任何人都按得到走路按鈕。保護和試播同一套：區網來源、同源、`X-Duck-Settings` 標頭、每一次都有紀錄。

## 語音辨識詞（`voice.json`，ADR-0021）

狀態：鴨子這端（2026-12-04）。驗證層級：單元測試、無頭瀏覽器對模擬服務（duckd 是模擬身體）。**Nous 端還沒接，沒有實機語音測試。**

- 每個設定項目卡片下面有「🎙 語音辨識詞」：能用語音改的項目，依允許的方向（調小／調大／關掉／打開）各一欄，多句用 `/` 分開，旁邊寫每次調多少；不能用語音改的寫明原因（機體量測值、規劃中、各軸上下限、選項類、調校參數）。
- 「眼睛」區多一張「表情的語音辨識詞」：每個 Nous 可以叫的表情一欄，愛心預設「眼睛給我愛心、愛心眼」。
- 哪一項能往哪個方向改只寫在 [`duck_settings/voice.py`](duck_settings/voice.py) 的 `RULES`：隱私只能收緊、安全上限只能調小、會讓舵機動或用到麥克風的功能只能關、其他偏好兩個方向都可以；超出範圍就拒絕，不夾限。
- 說法的字元與長度規則和語音動作同一份；同一句不能同時對到兩個項目、兩個方向、兩個表情或一個語音動作（兩邊存檔時互相檢查）。不合格整批不存。
- 存在 `~/duck/settings/voice.json`，上一版放 `history/voice-NNNNNN.json`，變更記在 `changes.jsonl`（key `voice.<設定>.<方向>`、`voice.expr.<表情>`）。
- 用語音改的設定（來源 `duck_link`）：卡片上標「上次用語音改・時間」，變更紀錄寫「Nous（用語音改）」。

API：`POST /api/voice_save {voice: {settings, expressions}, base_revision}`；`/api/state` 多一塊 `voice`（規則、說法、預設、不能用語音改的原因、duckd 讀到的版本），每一項設定多 `last_change`。

給 duckd 的介面：`voice.load_voice(dir, reserved)`、`voice.change(store, key, direction, value=None)`（用 `duck_link` 寫入）、`voice.read(store, dir, keys)`（值與是否生效）。

## 在電腦上試（不碰硬體）

需要 `uv`（系統 Python 3.9 太舊）。

```bash
cd nous_duck/robot/settings && uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -r requirements-dev.txt
```

```bash
cd nous_duck/robot/settings && .venv/bin/python -m pytest tests -q
```

```bash
cd nous_duck/robot/settings && .venv/bin/python -m duck_settings --dir /tmp/duck-settings --bind 127.0.0.1 --port 8765
```

開 `http://127.0.0.1:8765/`。只開設定頁時，每一項會顯示「沒在跑；下次啟動時會用這個值」，因為沒有服務在讀。要看到「已生效」，另外開兩個終端機跑模擬的服務（都帶 `mock: true`，不碰硬體）：

```bash
cd nous_duck/robot/audio && ../settings/.venv/bin/python -m duck_audio.doa --run --mock-angle 30 --settings-dir /tmp/duck-settings
```

```bash
cd nous_duck/robot/duckd && .venv/bin/python -m duckd --body mock --settings-dir /tmp/duck-settings --eyes-panel /tmp/duck_eyes.png
```

（duckd 的 venv 見 [duckd 的 README](../duckd/README.md)；設定頁要連到這個 duckd 的本機控制介面時，啟動設定頁前先 `export DUCKD_SOCKET=~/.cache/nous-duck/duckd.sock`。）

無頭瀏覽器檢查（要 Node.js 22 與 Playwright；`PYTHON` 要是裝了 duckd 依賴與 numpy 的 Python）：

```bash
PYTHON=$PWD/nous_duck/robot/duckd/.venv/bin/python node nous_duck/robot/settings/tests/web/check_settings.cjs
```

## 部署到 Pi

前提：跑過 `deploy_duckd.sh`（用它的 `~/duck/duckd-venv`）。

```bash
bash nous_duck/robot/deploy/pi4/deploy_settings.sh --start
```

- 不加參數：只複製檔案、寫服務檔，**不啟動、不重啟、不改 enable**。服務已經在跑時，執行中的設定頁仍是舊版程式（腳本會提醒）。
- `--start`：複製後**重啟**設定頁（沒在跑就啟動），換成新版；設定頁斷線一兩秒，其他服務不受影響；不改 enable。`--enable`：同 `--start`，並設成開機自動啟動。`--uninstall`：移除服務。腳本最後印出實際的開機自動啟動狀態。
- 做的事：複製到 `~/duck/settings/app/`；在 `~/duck/duckd-venv` 加一個 `.pth`（不動 `runtime-venv`）；第一次把 `~/duck/doa/config/doa.json` 手改過的值搬進設定；裝 systemd 服務（`PrivateDevices=true`，碰不到舵機匯流排）。
- **不會**啟動、停止或重啟 duckd、duck-doa、duck-console，不碰舵機。
- duckd 與 duck-doa 要用這個分支的程式重新部署並重啟，才會讀這份設定：

```bash
bash nous_duck/robot/deploy/pi4/deploy_duckd.sh
```

```bash
bash nous_duck/robot/deploy/pi4/setup_doa.sh
```

在那之前，設定頁打得開、也存得進去，但每一項會顯示「沒在跑」或「還是舊版程式」，不會說已生效。

本機指令（登入 Pi 的人）：

```bash
ssh duck-pi4 '~/duck/settings/duck-settings list'
```

```bash
ssh duck-pi4 '~/duck/settings/duck-settings set privacy.sound_direction true'
```

## 存取與安全

| 規則 | 做法 |
|---|---|
| 誰連得到 | **對區網開放，不用密碼**（使用者 2026-11-26 決定，[ADR-0019 §2.4.1](../../docs/adr/ADR-0019-duck-settings-page.md#241-使用者決定對區網開放不用密碼2026-11-26)）。只接受區網內的來源位址（loopback、私有網段、link-local）；不做對外網的穿透或轉送。同一個 Wi-Fi 上的裝置都能改這一頁 |
| 跨站請求 | 寫入只接受 JSON、要帶標頭 `X-Duck-Settings: 1`、`Origin` 要是這個頁面自己；`Host` 要是 IP、`*.local`、`localhost` 或主機名稱（擋 DNS rebinding） |
| 秘密 | 頁面與 API 不顯示任何金鑰、權杖、Wi-Fi 密碼 |
| 變更紀錄 | 每次變更記在 Pi 本機的 `~/duck/settings/changes.jsonl`：時間、來源、來源 IP、哪個 key、前後的值 |
| 範圍 | 超出範圍就拒絕並說明，不夾限；一批裡有一項不合格就整批不寫 |
| 未實作的項目 | 顯示但停用；任何來源都寫不進去 |
| 隱私 | 設定頁與本機指令可以關，也可以再打開（使用者 2026-12-27 決定；這一頁沒有密碼，家裡 Wi-Fi 上的人都能開關）；用說的或模型只能收緊。「讀取聲源方向」關掉後服務不再讀麥克風 |
| 量測值 | 要先勾確認；回復預設、還原上一版不動它 |
| 硬體 | 服務看不到 `/dev` 裡的硬體裝置；不啟動、不停止任何服務 |
| 安全項目 | 不在 schema 裡（測試會檢查 key）；設定的上限低於 duckd 的硬上限 |

## 頂端系統資訊

狀態：2026-12-04。驗證層級：單元測試（`tests/test_sysinfo.py`）、無頭瀏覽器對**假的 duckd**（桌機 1280、手機 375）。**沒有在 Pi 上看過**。

- **哪裡來**：舵機電壓（`state.battery.voltage_v`，各顆中位數）與舵機最高溫（`state.temperature_c.servo_max`，連續 3 次才算）只能從 duckd 的本機狀態拿：設定服務是 `PrivateDevices=true`，碰不到匯流排。Pi 溫度、負載、記憶體、Wi-Fi（`/proc/net/wireless`）、開機時間由設定服務自己讀 `/sys`、`/proc`。Pi 供電依序試 `/sys/devices/platform/soc/soc:firmware/get_throttled`、`vcgencmd get_throttled`（多半跑不了：服務看不到 `/dev/vchiq`）、hwmon `rpi_volt`（只知道現在電壓夠不夠）；都讀不到就寫「不知道」。版本是 `deploy_settings.sh` 部署時寫的 `duck_settings/_build.json`（commit；不進版控），沒有就寫沒有部署紀錄。
- **沒有讀值就說沒有**：duckd 沒在讀匯流排時（頭部休息、匯流排借給舵機控制台、走路交接借給步態主機）它本來就不給電壓，頁面寫「沒有讀值」、原因和**設定頁上次看到讀值的時間**，不顯示舊數字。設定頁只問 duckd 的 `status`（沒讀值時多問一次 `walk-status` 看是不是在走路），**不會為了讀值叫 duckd 接手或開扭力**。「上次看到」只在有人開著設定頁時才會更新，設定頁重啟後就忘了。
- **門檻**：只用程式裡現成的。舵機電壓：低於快沒電預警線注意（設定頁 `eyes.low_battery_warn_v`，預設 7.2 V，2026-12-05；這格是單次讀值，眼睛警示用 10 秒中位數、持續 30 秒）、低於安全門檻注意（duckd 不接新動作，設定頁 `power.refuse_volt`，預設 6.6 V）、低於 6.0 V 異常（舵機控制台停機）；舵機溫度：55 °C 起注意（duckd 不接新動作）、65 °C 起異常（控制台停機）；Pi 溫度：80 °C 注意、85 °C 異常（Pi 4 韌體降頻的溫度）；供電旗標現在有問題是異常、開機以來發生過是注意。`tests/test_sysinfo.py` 會讀 duckd 與控制台的原檔核對沒抄錯。Wi-Fi、負載、記憶體、儲存空間沒有現成門檻，只顯示數字、不上色。
- **排列**：有問題的（異常、注意）排到最前面；手機一列橫向滑動，平板與電腦換行全部顯示。設定頁超過 10 秒沒更新（連不上、分頁在背景）整列變灰，寫出是幾秒前的資料。舵機控制台打開時這一列先收起來（控制台自己顯示每顆舵機的電壓溫度）。

## API

`GET /api/state`（多一塊 `sysinfo`：頂端那一列，`[{key, label, value, level: ok|warn|bad|none|info, detail}]`，有問題的在前面）、`GET /api/expressions`、`POST /api/save {changes, base_revision, confirm_measurements}`、`POST /api/reset {keys}`、`POST /api/restore_previous`、`POST /api/preview_expression {name}`、`GET /healthz`。

走路：`GET /api/walk_status`、`POST /api/walk_start {suspended, confirmed}`、`POST /api/walk_hold {dir: forward|left|right, press}`、`POST /api/walk_release {press, why}`、`POST /api/walk_resume`、`POST /api/walk_pause`、`POST /api/walk_stop`。轉給 duckd 本機介面的 `walk-status`、`walk-start`、`walk-hold`、`walk-release`、`walk-resume`、`walk-pause`、`walk-stop`（A 線 PR #138）。

叫人起床：`GET /api/errand_status`、`POST /api/errand_create {place, date, time}`、`POST /api/errand_replace {id, place, date, time}`、`POST /api/errand_cancel {id}`、`POST /api/errand_unattended {enabled, acknowledged}`、`POST /api/errand_trip_answer {run_id, smooth}`。轉給 duckd 的 `errand-list`、`errand-create`、`errand-update`、`errand-cancel`、`errand-switch`、`errand-run-verdict`。

語音動作：`POST /api/moves_save {move, base_revision}`、`POST /api/moves_delete {id, base_revision}`、`POST /api/moves_enable {id, enabled, base_revision}`、`POST /api/moves_restore_previous`、`POST /api/try_move {id}` 或 `{move}`、`POST /api/try_move_stop`、`GET /api/try_move_status`。`/api/state` 多一塊 `moves`（清單、版本、duckd 回報的頭部上限與動作庫、duckd 讀到的版本）。

被拒絕時回 400（不合格，`errors` 逐項說明）、409（別人先改過了；或 duckd 沒有試播，`duckd_code` 是 duckd 給的原因代碼）、403（存取限制）、503（duckd 沒在跑，不能預覽或試播）、500（寫不進檔案，附原因）。

設定頁從 duckd 的 `status` 讀兩塊（A 線實作，格式 2026-11-29 定）：`moves = {head_limits_deg: {關節: [下限°, 上限°]}, gestures: [動作庫名稱], revision: 讀到的 moves.json 版本, problems: [...]}`；`try_move = {play_id, state: engaging|playing|releasing|done|aborted, reason, step}`。

## 已知問題

- ~~儲存途中改的值會被清掉~~：2026-11-29 修好（只清掉這次送出、而且之後沒再改的項目），無頭瀏覽器檢查會把儲存延遲 1.2 秒、途中改另一項來驗證。
- **試播都有紀錄**：試播會讓頭出力、這一頁又沒有密碼，所以每一次試播與停止（成功、被擋、duckd 拒絕、duckd 沒在跑）都寫進 `changes.jsonl`：時間、來源 IP、已存的代號或「還沒存的版本」（只記代號與步數，不記完整內容）、結果與原因。頁面「最近的變更」顯示成「試播「look_up」：頭開始動（duckd 暫時接手）」。
- duckd 沒在跑（或還是舊版）時，語音動作區只能看：每次儲存都會檢查整張表的角度與動作庫，而這兩樣一定要用 duckd 自己回報的值。

## 還沒做

- **在實機上看設定生效**：設定頁（啟動中、已設成開機自動啟動，還沒有經過一次重開機確認）與會讀設定的 duckd、duck-doa 都已在 Pi 上，但兩個服務還沒有啟動過；下次有人在場啟動時要補實機紀錄。
- 頁面看不出 Pi 上裝的 duckd／duck-doa 是不是會讀設定的版本：服務沒在跑時一律說「下次啟動時會用這個值」（[驗證紀錄 §4.3](../../docs/validation/settings-2026-11-26.md)）。
- 夜間音量上限與其他夜間行為：等夜間模式（夜間時段目前只用在表情音效）。變聲：路線 2 不適用。
- 拍照、看臉、找標籤、看門的開關：還看啟動參數，頁面上是規劃中。鏡頭服務已經會讀拍照的開關，等 duckd 也會讀就開放。
- 用說的改設定：鴨子這端做好了（[ADR-0021](../../docs/adr/ADR-0021-voice-settings.md)，見上面「語音辨識詞」），Nous／AIOS 端（B 線）還沒接，沒有實機語音測試。
- presence 各狀態的個別角度、人臉追蹤的增益、聽聲轉頭的平滑視窗：還在程式裡。
- 語音動作：duckd 讀表、試播與播放（A 線）、Nous 拿到名稱與說法（B 線）；都接上之後在實機上試播、補驗證紀錄。內建角度要使用者在場調。
- 走路：接上 A 線的 duckd（PR #138）之後，先在 Pi 上用 `--fake` 步態 host、再架高、再著地扶著，照[走路測試流程](../../docs/walk-test-plan.md)補實機紀錄。手機上真的手指（不是模擬的 PointerEvent）放開、滑出、來電切走時有沒有停，要在實機上看。
- 叫人起床：部署後在 Pi 上以 `--errands` 啟動，看真的地點清單與預約；出發、有人在場的「現在去叫」、Mac 通知都還沒做。
- 頂端系統資訊：部署到 Pi 後確認 Pi 供電旗標哪一條讀得到（sysfs／vcgencmd／hwmon）、舵機讀值在頭停放與出力時有出來、Wi-Fi 與版本正確，補實機截圖。
- 頁面只有繁體中文。
