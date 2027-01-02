# 舵機控制台（servo_console）

狀態：**第一版可用**（2026-11-25）。驗證層級：單元測試（模擬匯流排）、本機瀏覽器（模擬匯流排）、**實機**（Pi 4＋14 顆 STS3215，頭部小幅移動；見[驗證紀錄](../../docs/validation/servo-console-2026-11-25.md)）。還沒有在實機上用網頁長時間操作腿部。

在 Pi 4 上跑的網頁工具：用瀏覽器（電腦或手機，同一個區網）控制 14 顆舵機，畫面中間是**跟著實際舵機角度動的 3D 鴨子**（沿用 [組裝檢視器](../../assembly_viewer/README.md) 的模型）。

這是**本機的開發／調校工具**，不是 duck-link，也不經過 Nous（[ADR-0001](../../docs/adr/ADR-0001-duck-role-in-nous.md)）。安全規則全部在 Pi 上的伺服器執行，不依賴瀏覽器。

## 功能

| 區塊 | 功能 |
|---|---|
| 上方列 | 連線匯流排／釋放硬體、全部出力、全部放鬆、停在這裡、最高速度（15／30／60／90 °/s）、全部 kp（2／8／16／32）、**緊急停止**（也可按 Esc） |
| 舵機清單 | 14 顆依 ID 分組（右腳 10–14、左腳 20–24、頭頸 30–33）：出力開關、目標角度滑桿（範圍來自 `robot.xml`）、目標與實際角度、溫度 |
| 3D | 依舵機回讀（扣掉偏移）擺姿勢；可切換顯示「目標」；沒出力的舵機畫成灰色；點舵機選取；透視外殼、舵機 ID、六個視角 |
| 選取 | 選取舵機的角度、指令、範圍、偏移、溫度、電壓、負載、kp；±1／5／10° 微調；這顆出力／放鬆；這顆的 kp |
| 姿勢 | 內建「零點」「站姿（上游 `init_pos`）」；儲存目前目標成自訂姿勢（存在 Pi 的 `~/duck/console_poses.json`）、套用、刪除 |
| 偏移 | 14 顆的零點偏移 ±0.2／±1° 微調（關節角度不變，舵機轉同樣角度），存入上游 `~/duck_config.json`（先備份）、還原 |
| 電力 | 電池電壓（由 14 顆舵機回報電壓的中位數推估）、每顆電芯電壓、電壓條（停止／警告門檻）；舵機總電流與估計功率；每顆舵機的電壓、電流、功率、溫度、負載、異常旗標；Pi 4 的 `get_throttled`、核心／SDRAM 電壓、ARM 時脈、CPU 溫度；最近 15 分鐘的電池電壓、總電流、溫度趨勢圖（每秒一筆，只在記憶體） |
| 電壓歷史 | 「電力」分頁上半部：24 小時／7 天／30 天／90 天的電池電壓（平均、最低～最高）、充電中的時段、每日最低與最高。每分鐘一筆存在 Pi，沒開網頁也在記，見[電壓歷史記錄](#電壓歷史記錄2026-12-24) | |
| 感測 | BNO055（尤拉角、加速度與合力、角速度、校準狀態）、足底開關（GPIO 22／27）、Pi 4（`get_throttled`、CPU 溫度、負載、記憶體、開機時間） |
| 音效 | 播放上游 runtime 附的 9 個 wav（ALSA 預設輸出） |
| 紀錄 | 連線、扭力、姿勢、偏移、警報、緊急停止的事件 |

## 安全規則（伺服器端）

| 規則 | 做法 |
|---|---|
| 角度上限 | 目標夾在 `robot.xml` 的關節範圍內，再往內縮 2°。**這是模擬模型的範圍，不保證實際機構、線材不會卡** |
| 限速 | 目標不直接寫給舵機：控制迴圈（50 Hz）以最高速度（預設 30°/s）一步步逼近 |
| 開扭力不跳 | 開扭力前先讀目前位置、把目標設成目前位置 |
| 緊急停止 | 全部關扭力並鎖住；沒連線時也會臨時開序列埠關扭力。要按「解除」才能再出力，解除後扭力維持關閉 |
| 溫度 | 任一顆 ≥ 55 °C 警告、≥ 65 °C 自動緊急停止（**暫定值**） |
| 電壓 | 任一顆 < 6.6 V 警告、< 6.0 V 自動緊急停止（2S 每顆 3.3／3.0 V，**暫定值**） |
| 讀取失敗 | 連續 5 次失敗：停止移動並警告；恢復後自動解除。pypot 的通訊例外（封包損壞）也算失敗，並清掉序列埠緩衝區 |
| 舵機異常旗標 | 舵機自己回報的電壓、溫度、電流、過載等旗標：警告（不自動停止） |
| 瀏覽器斷線 | 超過 2 秒沒有任何請求：停止移動、**維持出力**（避免懸空時摔下來） |
| 釋放／服務重啟 | 只釋放序列埠、I2C、GPIO，**不改扭力狀態** |
| 硬體衝突 | 連線前檢查 `/dev/ttyACM0`、`/dev/i2c-1`、`/dev/gpiochip*` 有沒有被其他程式開著（例如上游走路程式），有就拒絕。例外：BNO055 由 duckd 持有時控制台不開 I2C，這時不檢查 `/dev/i2c-1`（duckd 會一直開著它）。拒絕的原因會寫進服務紀錄 |
| 存取 | **預設不需要 token**（使用者在家裡區網使用，2026-11-25 決定）：同一個網路裡任何人只要知道網址，都能讓舵機動、改偏移設定，頁面上方會標「不需 token」。要開：伺服器加 `--require-token`（部署時 `CONSOLE_REQUIRE_TOKEN=1`），API 就要標頭 `X-Duck-Token`；token 在 Pi 的 `~/.config/nous-duck/console_token`（600），網址用 `#t=<token>` 帶進頁面 |

**拆腿版（`body_profile=legless`，2026-12-11）**：`~/duck/body_profile.json` 寫 `{"body": "legless"}`（或 `--body-profile legless`）時，關節表拿掉 ID 12～14、22～24（不 ping、不讀、不寫，也不算「沒有回應的舵機」）；ID 10、11、20、21 **鎖定關扭力**：「全部出力」會略過它們、只對它們按出力會被拒絕；連線時與每次讀狀態時發現它們開著扭力就關掉並讀回，關不掉發停止等級的警報「請直接關舵機電源」。沒有內建的站姿、零位（只有頭頸能動），自訂姿勢存在另一個檔案。偏移存檔只改表上關節的值，拆掉關節的偏移留在 `duck_config.json` 裡，換回雙足時還在。設定檔和 duckd 共用，見 [`servo_console/body_profile.py`](servo_console/body_profile.py)。頁面、3D 與操控見下面「拆腿版的頁面」。驗證層級：單元測試＋模擬匯流排（`tests/test_body_profile.py`），沒有實機。

**髖舵機沒接線或拆掉（`hips`，2026-12-27）**：設定檔加 `"hips": "unwired"`（沒接線）或 `"removed"`（拆掉）時，ID 10、11、20、21 也從關節表拿掉，調校模式只要頭頸 4 顆有回應就能進；它們要是還有回應就拒絕連線。狀態的 `body` 多 `hips`、`unwired_ids`。沒寫 `hips` 就和原本一樣。三種狀態與拔線順序見 [duckd README](../duckd/README.md)「髖舵機沒接線或拆掉」。**頁面上的說明文字還沒跟著改。** 驗證層級：單元測試＋模擬匯流排（`tests/test_hips_unwired.py`）。

kp 寫的是 STS3215 的 P 係數暫存器（位址 21，在 EEPROM 區）。上游 `turn_on` 每次啟動也會寫；控制台只在按下時寫，不會在迴圈裡反覆寫。

## 安裝與使用

部署（在 Mac 的 repo checkout 裡，Pi 已經跑過 [`setup_runtime.sh`](../deploy/pi4/setup_runtime.sh)）：

```bash
bash nous_duck/robot/deploy/pi4/deploy_console.sh
```

腳本會建置頁面、複製到 Pi 的 `~/duck/console/`、安裝並啟動 systemd 服務 `duck-console`（開機自動啟動），最後印出網址 `http://duck-pi4.local:8080/`。

要開 token 檢查：

```bash
CONSOLE_REQUIRE_TOKEN=1 bash nous_duck/robot/deploy/pi4/deploy_console.sh
```

這時腳本印出的網址會帶 `#t=<token>`；之後要再看 token：`ssh duck-pi4 'cat ~/.config/nous-duck/console_token'`。

服務啟動時**不碰硬體**，要在頁面按「連線匯流排」。要跑上游的腳本（`check_motors.py`、走路等）前，先按「釋放硬體」，或：

```bash
ssh duck-pi4 'sudo systemctl stop duck-console'
```

移除服務：`bash nous_duck/robot/deploy/pi4/deploy_console.sh --uninstall`。

## 電壓歷史記錄（2026-12-24）

驗證層級：單元測試、本機瀏覽器（模擬資料）、實機（[2026-12-26 紀錄](../../docs/validation/console-update-2026-12-26.md)：真實歷史、一次 10 分鐘的休息）。

- **什麼時候記**：`duck-console` 服務開著就記，不用開網頁、不用進調校模式。平常用 duckd 的電池電壓（`battery_alert.filtered_v`），調校模式用控制台自己讀的各顆中位數。
- **每 3 分鐘一筆**（2026-12-26 使用者要求；之前一分鐘一筆，舊檔照樣讀得懂）。每筆是那 3 分鐘的平均、最低、最高。充電紀錄仍是一分鐘一筆。
- **頭放鬆時也記**（2026-12-26）：duckd 放鬆後會關掉序列埠，以前整個休息時段（例如 23:15～06:00）都是空白。現在一格還沒有讀值，控制台就在每分鐘的第 25～45 秒自己開序列埠讀一次頭部 ID 30～33 的電壓，讀完馬上關（`rest_voltage.py`）。只讀，不寫暫存器、不開關扭力。
  - 開之前先掃誰開著序列埠，再當場問 duckd；它出力、停放、把匯流排借出、對話中、快到自動抬頭的時間（前後一分鐘），或逾時、回覆壞掉，就不讀。duckd 根本沒在跑（socket 不存在或連線被拒）時，掃描沒人開著就讀。
  - 不在整分附近讀：自動抬頭、休息、預約都在整分觸發。關掉後再掃一次，有別人就丟掉這筆。
  - 開過一次就等下一格，沒讀到那一格就留空。
  - 讀到的值也交給 duckd（本機指令 `rest-voltage`，2027-01-02）：休息時快沒電的通知與自動關機由 duckd 判斷（ADR-0012 補充）。**控制台沒在跑，duckd 休息時就沒有電壓可以判斷**，設定頁會寫出來。`--mock` 不送。
  - 代價：duckd 剛好在讀的那一瞬間要接手，會看到序列埠被占用，30 秒後才再試。
  - 驗證層級：單元測試、實機看過一次 10 分鐘的休息（沒有空白，序列埠每次開 8～14 ms，[2026-12-26 紀錄](../../docs/validation/console-update-2026-12-26.md)）。2026-12-26 整晚（充電中）也沒有空白；和 duckd 撞在一起的情況還沒看過。
- **沒有讀值就不記**：超過 5 秒沒更新的值不算現在的值。關機、舵機沒電、控制台沒在跑的時段圖上是空白，不補線；頁面寫現在讀不到的原因。
- **Pi 的電源**：Pi 4 量不到自己的 5 V 輸入，只記那一格有幾秒欠壓旗標亮著（每秒看一次，和有沒有讀到電壓無關；2026-12-26 以前只計有電壓讀值的秒數）。Pi 改用另一顆電池後，那顆沒有任何電壓紀錄。
- **充電中**：照 duckd 的判斷（ADR-0033）。不知道就記成不知道，不寫成「沒有在充電」。舊版 duckd 沒有這個欄位，全部是不知道。
- **雙足機體**：沒有經 duckd 操控，只有調校模式與沒人用匯流排時的紀錄。
- **存在哪裡**：Pi 的 `~/duck/voltage_history/YYYY-MM-DD.jsonl`（`--voltage-log-dir` 可改），一行 3 分鐘，留 90 天，超過的自動刪。只存在 Pi，不傳給 Nous。重新部署控制台不會動這個資料夾。
- **時間**：用 Pi 的系統時鐘。Pi 4 沒有電池時鐘，剛開機、對時前記下的時間可能不準。
- 寫不進去（磁碟滿、沒有權限）時頁面會寫出原因。**安全判斷不讀這份紀錄**（休息時的讀值是另外直接交給 duckd）。

每行的欄位：`t`（那一格開始的 Unix 秒）、`v`／`lo`／`hi`（平均、最低、最高 V）、`n`（讀值筆數）、`src`（`duckd`、`bus`、`rest`＝頭放鬆時控制台自己讀的、`mixed`）、`chg`（`true`／`false`／`null`＝不知道）、`uv`（Pi 欠壓旗標亮著的秒數）。

## 有沒有在充電、充了多少（2026-12-25）

驗證層級：單元測試、本機瀏覽器（模擬資料）、實機（[2026-12-26 紀錄](../../docs/validation/console-update-2026-12-26.md)：真的插座資料、充電中的顯示與紀錄）。充電開始、結束與一次完整充電的 Wh 還沒對過。

「電力」分頁最上面寫現在有沒有在充、這次充了多久與多少；「電壓歷史記錄」裡多了插座功率圖、每次充電與每天的用電量。

- **資料來源**：duckd `status` 的 `state.battery`（ADR-0033）。Nous 讀充電座那顆智慧插座，約每 10 秒把功率送給鴨子。控制台只讀 duckd，不連中控、不碰插座。Nous 的插座監看沒打開時，頁面寫「不知道有沒有在充電」和原因（要使用者在 Nous 本機自己設定，見 [ADR-0033](../../docs/adr/ADR-0033-dock-plug-charging-and-power-report.md)）。
- **在家**：那顆插座只供電給充電座（使用者 2026-12-25），所以有送電＝在家而且接上了。沒送電時分不出是不在家還是沒接好，頁面兩種都寫。
- **充了多少**有兩個數字，都不換算成百分比：
  - 插座送出的電（Wh，**推算**）：量到的功率（十幾到幾十秒一筆）乘時間，不是電表讀數，頁面也標「推算」。只算 `drawing` 的時候。是牆上那一端，包含變壓器與充電板的損耗，**不等於充進電池的電**。
  - 電池電壓：開始與結束（或現在）前後 10 分鐘內的讀值。那時沒有讀值就寫「沒有讀值」。
- **讀不到插座**的時間不記、不算進 Wh，頁面寫少了多久；不會當成「沒在充」。停不到 10 分鐘又開始送電算同一次（暫定）。
- **存在哪裡**：Pi 的 `~/duck/charge_history/YYYY-MM-DD.jsonl`（`--charge-log-dir` 可改），一行一分鐘，留 90 天。**安全判斷不讀這份紀錄**。

每行的欄位：`t`、`w`／`hi`（平均、最高 W）、`s`（有讀值的秒數）、`on`（在送電的秒數）、`wh`、`v`（當時的電池電壓或 `null`）、`chg`（duckd 的判斷）。

## 互換兩顆舵機的 ID（`tools/servo_swap_id.py`，2026-12-10）

兩顆舵機實體對調之後（例如右膝 ID 13 和頭 pitch ID 31 對調做比較），把 ID 換回對應的位置。**會寫 EEPROM**，每次都要使用者當場同意。

```bash
~/duck/runtime-venv/bin/python ~/duck/duckd/servo_console/tools/servo_swap_id.py 13 31 --duckd-handoff          # 只檢查、印出計畫
~/duck/runtime-venv/bin/python ~/duck/duckd/servo_console/tools/servo_swap_id.py 13 31 --duckd-handoff --write  # 真的寫
```

- 先檢查：兩顆都在、扭力都關、暫時 ID 99 沒人用。任何一顆扭力開著就不做（工具不會替你關）。
- 步驟：A→99→B 的位置、B→A、99→B。每一步都解鎖、寫 ID、上鎖，再 PING 新舊 ID 確認；失敗就停下，並印出目前哪個 ID 在哪裡。
- 回應裡的 0x01 電壓位元（電池高於 8.0 V 上限）不算寫入錯誤。2026-12-10 第一次寫入就是因為這個停下，修正後重跑成功。
- 要改成任意 ID（例如拆腿版的履帶驅動 40、41）：用 [`robot/tracks`](../tracks/README.md) 的 `duck_tracks setid`，不是這支。預設匯流排上只能有一顆；車已經組好時加 `--allow-others`（只改 `--from` 那一顆，其他不碰）。
- 驗證：假匯流排單元測試（`tests/test_servo_swap_id.py`）；實機用過一次（ID 13 ↔ 31）。

## 程式結構

| 檔案 | 內容 |
|---|---|
| `servo_console/joints.py` | 關節表（ID、中文名稱）、上游站姿、讀 `console_joints.json` 的範圍 |
| `servo_console/bus.py` | 真的匯流排（pypot `FeetechSTS3215IO`，讀不到就丟錯，不回傳假值）與模擬匯流排 `MockBus` |
| `servo_console/controller.py` | 控制核心：連線、50 Hz 迴圈、限速、安全規則、偏移、姿勢 |
| `servo_console/system.py` | Pi 狀態、BNO055、足底開關、音效（拆腿版經 duckd 時不開 I2C、沒有足底開關） |
| `servo_console/voltage_log.py` | 電池電壓的長期歷史：每 3 分鐘一筆、存檔、保留 90 天、給頁面的彙整 |
| `servo_console/rest_voltage.py` | 頭放鬆、沒人用匯流排時，開序列埠讀一次電壓就關（只讀） |
| `servo_console/charge_log.py` | 充電座插座功率的長期紀錄、切出每一次充電與 Wh |
| `servo_console/minute_log.py` | 電壓與充電紀錄共用的底層：每格一行的檔案、保留天數、分格與快取 |
| `servo_console/server.py` | HTTP 伺服器（只用標準函式庫）與 API |
| `servo_console/body_profile.py` | 機體設定 `biped`／`legless`（A 線，和 duckd 共用 `~/duck/body_profile.json`） |
| `servo_console/tracks.py`、`tracks_ids.py` | 拆腿版的驅動舵機 40／41 在調校（維修）模式裡的狀態：**只讀、不開車**，進來時扭力開著就照規則關掉 |
| `servo_console/tracks_duckd.py` | 拆腿版「操控」分頁的後端（`--tracks-via-duckd`）：搖桿、轉到角度、頭頸、表情、IMU 讀值都經 duckd，不借匯流排，同時照常對話 |
| `servo_console/fake_duckd.py` | **假的 duckd（mock）**：在電腦上預覽與測試「操控」頁（`--mock --fake-duckd`）；裡面跑真的 `track_core`，航向是模擬陀螺儀 |
| `servo_console/drive_owner.py` | 開車擁有權（operator＞mission、租約、轉向屬於發起者、`preempted`）。規則照 duckd 的 `TrackDrive`（#258）；目前只有假 duckd 用，兩份由比對測試防走偏（提案：A 線之後讓 duckd 也用這份） |
| `servo_console/homebase.py` | 拆腿版「家」分頁的後端：用 nav-venv 的 python 以子行程呼叫 `python -m duck_nav.homebase show／check／set／serve`（C 線），不 import duck_nav、不重寫規則；預設關閉 |
| `tests/fixtures/fake_nav/` | **假的** `duck_nav.homebase`（mock）：照 C 線定稿的介面回 JSON、沒有任何真的規則，給 `test_homebase.py` 測子行程、逾時、錯誤與回讀 |
| `servo_console/track_core.py` | 履帶的共用核心（duckd 也用這份）：匯流排讀寫、出力／關扭力、安全判斷、斜坡（沿用 [`robot/tracks/duck_tracks`](../tracks/README.md)）；匯流排上還有腿部 ID 就不能用。航向回饋（[ADR-0027](../../docs/adr/ADR-0027-tracks-heading-feedback.md) §2.5，2026-12-19）：`set_heading` 接 IMU 航向來源後，車身指令走轉速內迴路、可以「轉到角度」，IMU 讀不到、零偏沒估過、IMU 校正檔壞了就不出力；只測過單元測試與模擬，duckd 接上是 A 線 A2 |
| `tests/` | 單元測試（模擬匯流排；`test_body_profile.py`、`test_legless_tracks.py`、`test_tracks_duckd.py`、`test_operate_duckd.py` 是拆腿版） |
| 頁面原始碼 | [`assembly_viewer/web/src/console/`](../../assembly_viewer/web/src/console/)（沿用檢視器的網格解碼、樣式與打包；`npm run build:console` 產生 `dist/duck_console.html` 與 `dist/console_joints.json`） |

3D 擺姿勢的公式（每個 body 的矩陣 = 平移(p)·旋轉(軸, q)·平移(−p)，由根往下相乘）由 [`tests/pipeline/test_pose_fk.py`](../../assembly_viewer/tests/pipeline/test_pose_fk.py) 和 MuJoCo 比對：20 組隨機角度，位置誤差 < 0.001 mm、方向誤差 < 0.0001°。

依賴：Pi 上沿用 `~/duck/runtime-venv`（pypot、Blinka、adafruit_bno055，版本鎖在 [`runtime-constraints.txt`](../deploy/pi4/runtime-constraints.txt)），伺服器本身只用標準函式庫。測試只需要 pytest。

## 在電腦上試（模擬匯流排，不碰硬體）

需要 Python 3.10 以上與 Node.js 22（先依 [assembly_viewer/pipeline](../../assembly_viewer/pipeline/README.md) 產生 `dist/build/`）。

```bash
cd nous_duck/assembly_viewer/web && npm ci && npm run build:console
```

```bash
cd nous_duck/robot/servo_console && python3 -m servo_console --mock --bind 127.0.0.1 --port 8765 --html ../../assembly_viewer/dist/duck_console.html --joints ../../assembly_viewer/dist/console_joints.json --config /tmp/duck_config.json --poses /tmp/duck_poses.json
```

開 `http://127.0.0.1:8765/`。頁面會標「模擬匯流排」，IMU 也是模擬資料。

## API

`GET /api/state`、`GET /api/history`（電力歷史）；`POST /api/<動作>`（JSON）：`connect`、`release`、`estop`、`reset_estop`、`torque {joints, on}`、`targets {targets_deg}`、`hold`、`speed {deg_s}`、`kp {joints, kp}`、`offset {joint, delta_deg}`、`offsets_save`、`offsets_reload`、`pose_apply {key}`、`pose_save {name}`、`pose_delete {name}`、`sound {name}`。拆腿版另有 `drive {vx, yaw}`、`drive_stop`、`drive_torque {on}`、`drive_speed {mps}`、`motion_speed {key, cm_s}`、`drive_turn {deg, turn_id}`、`drive_stop_mission`、`look {targets_deg}`、`express {name}`（見下面「拆腿版的頁面」）、`homebase {op: show|check|set, at: [x, y] 或 [x, y, yaw]}`（見「拆腿版「家」分頁」，預設關閉）、`navgo {op: check|pose|pose_home|pose_set|start|stop|status, at, confirm}`（見「點地圖出發」，預設關閉）。`joints` 是關節名稱清單或 `"all"`。指令不能執行時回 409 與中文原因。

## 還沒做

- 動作錄製與播放（多個姿勢依時間串起來）。
- IMU 姿態套到 3D 模型（要等 BNO055 裝進機身、確認方向與校準）。
- 天線舵機、眼燈、投影燈（表情套件還沒接）。
- 長時間出力下的溫度、電流量測與門檻校正。

## 拆腿版的頁面：「操控」整隻鴨子（2026-12-11 起；2026-12-19 改成單一路徑）

機體設定 `legless`（上面的段落；`~/duck/body_profile.json` 或 `--body-profile legless`）時，控制台另外：
- 頁面改用 `--html-legless`（`dist/duck_console_tracks.html`，`npm run build:console:tracks`）。雙足時頁面、API、行為和原本一樣。
- 狀態多 `body`、`tracks` 欄位，沒有 `feet`（拆腿版沒有足底開關，也不開 GPIO）。動作多 `drive`、`drive_stop`、`drive_torque`、`drive_speed`、
  `drive_turn {deg, turn_id}`、`drive_stop_mission`、`look {targets_deg}`、`express {name}`、`light {on}`（雙足回 404）。

**2026-12-19 使用者決定**（整合線轉述，原話）：「我要鴨子移動都要參考055(IMU) ，包含控制台．此外，對話的動作也都要可用！脖子的動作跟表情也要正常．不要再切開！」
「我要鴨子整體可以一起控制，不要再分只控頭 或是只控輪子！通通一起控制！」頭頸和對話誰優先：選「最後指令優先」；「加表情按鈕」「要有音效」。

所以拆腿版**平常只有一條路：經 duckd**（`--tracks-via-duckd`，部署預設，見 [部署 README](../deploy/pi4/README.md)）。
匯流排、BNO055、眼睛都在 duckd 手上；「操控」分頁（拆腿版的預設分頁）把操作轉給 duckd 的本機控制介面
（[`tracks_duckd.py`](servo_console/tracks_duckd.py)；介面是 A 線、J 線 2026-12-19 對齊的，duckd 那一側是 A 線：A2a #245、A2b #248，2026-12-19 都已合併），同時照常對話：

| 頁面 | duckd |
|---|---|
| 履帶出力 | 頭沒接手時先 `engage` 再 `release`（頭維持目前位置、停放），然後 `drive-start`。A2a 之後 IMU 讀不到、零偏還沒估過（開機後要靜止 1 s）、IMU 校正檔壞了，duckd 會拒絕並回原因 |
| 搖桿／四個方向鍵（按住，每 0.15 s） | `drive-cmd {vx, vy:0, yaw, duration 0.5}`；A2a 之後 yaw 是**車身真的轉速**（陀螺儀回饋），上限是 duckd 回報的 `yaw_max_body` 照速度檔位按比例縮。按住停在死區＝出力、速度 0 |
| 放開／停 | `drive-cmd` 速度 0（照斜坡停下、扭力保持；停著 10 s duckd 自己關扭力） |
| 轉到角度（±45°、±90°、180°、輸入框） | `drive-turn {deg, turn_id, duration 0.5}`，同一個 turn_id 每 0.15 s 重送當心跳；關分頁、切走、按停、動搖桿就停送，duckd 0.5 s 後停。結果：到了／取消／心跳斷／IMU 讀不到／安全停止／逾時。**轉向或按住搖桿時 3D 暫停重繪**（主執行緒留給心跳），轉完、放開再補畫 |
| 頭頸四條滑桿（範圍用 duckd 回報的 `bounds_deg`） | 拖動時每 0.2 s 送 `look {targets_deg, hold_s 2}`；最後一個指令贏，放手 2 s 交還對話；Nous 的轉頭、動作可以蓋過。醒著時段（ADR-0031，A 線 #301）交還後頭會自己回到對話姿勢、每 20～40 s 東張西望一下，不停在拖到的角度。頭本來沒出力或停放時 duckd 照對話的方式自動接手（回 `auto_engaged`，頁面會寫）；「對話時讓頭出力」關著、緊急停止、跌倒、低電壓或過熱、頭正在放回休息姿勢時 duckd 拒絕，頁面照實顯示 |
| 表情按鈕（只列 duckd `expressions` 裡 `nous_allowed` 的；有音效的標喇叭） | `express {name, duration_s 5, sound: true}`。眼睛和聲音分兩行：`played` true＝開始播了（第一段聲音已寫進播放裝置；沒有麥克風回讀）、false＝沒播＋原因、null＝不知道。原因代碼照 duck-voice 的 `REASON_ZH` 與 duckd 實際回的代碼翻成中文（`tests/test_sound_reasons.py` 核對兩邊一致），對不到的照原文顯示。等回覆時不拿鎖，不卡搖桿與心跳 |
| 鴨子燈的「開燈」「關燈」 | `light {on}`。「現在：開／關」只用 duckd 回讀的腳位狀態（`status.light.on`，每 1 s；按完用回覆裡的回讀更新），不是「按了什麼」；讀不到寫「未確認」。鴨子沒有感測器知道燈真的亮了。duckd 沒加 `--light` 時按鈕停用，寫「這隻鴨子的燈還沒啟用」（2026-12-27 現在就是這樣，燈還沒裝）；`mock` 標「模擬」。緊急停止、調校模式都不影響燈 |
| 履帶放鬆 | `drive-stop` |
| 「導航任務進行中」的「停止導航」（duckd 回報開車的是導航時才出現） | `drive-stop {source: operator}`：車照減速斜坡停下後放鬆。導航下一筆指令會被擋，任務結束 |
| 緊急停止／解除（頂端按鈕、Esc） | `estop`／`clear-estop`（履帶照斜坡停、頭也停） |
| 醒著／休息（ADR-0031，A 線 #301） | 讀 `status.awake`：醒著（時段）、休息時段、休息（Pi 時鐘沒對時，當成休息）、功能關閉（`features.awake_head_up`）。醒著閒置時「頭」那一格寫「醒著閒置：對話姿勢＋東張西望（頭自己在動是正常的）」。醒著時段整天抬頭被擋時（`awake.all_day.veto`，A 線 #313；舊版 duckd 叫 `dock_all_day`，一樣讀得懂）寫「但閒置時頭放下休息」和原因：電池預警／危險、過熱（≥ 55 °C）、頭部保護。抬了多久不影響：「連續出力 2 小時休息 10 分鐘」2026-12-27 拿掉（ADR-0031 §2.5）。電池預警放下後照實寫：頭不會自己再抬，要等下一次頭出力讀到電壓連續 30 秒回到「預警門檻＋0.15 V」以上（ADR-0031 第二版 §2.5），充一下電不會讓頭自己抬起來。門檻是設定頁的 `eyes.low_battery_warn_v`：duckd 的 `battery_alert.warn_v` 有帶就寫實際值，舊版沒帶就寫預設（7.2 V，也就是 7.35 V）。`docked_charging` 目前沒有量測（永遠 null），頁面寫「不知道有沒有在充電」，不寫成沒在充電或充電中。舊版 duckd 沒有 `awake` 就寫「這版 duckd 沒有醒著時段」 |
| 休息時段擋 Nous 動頭（ADR-0031 §2.7，A 線 #315） | 讀 `status.awake.rest_guard`：擋著（休息時段、不是本機喚醒的對話：Nous 不能讓頭出力、不能送 look／手勢／追蹤，頭已出力時也不做對話動作；控制台、`duckd-ctl`、導航看路不受影響）、不擋（醒著時段，或本機喚醒的對話中，對話結束 30 秒後恢復擋）；duckd 啟動後各種指令被擋的次數與最近一次。舊版 duckd 沒有就寫「這版 duckd 沒有這條規則」 |
| 狀態 | `status`（每 1 s：頭的 owner、對話狀態、自動接手、表情來源、醒著時段）、`drive-status`（每 0.25 s：航向、零偏、要求的車身轉速、陀螺儀量到的車身轉速、給輪子的轉速、內迴路飽和、前進讓路、轉向進度）、`imu-status`（每 0.5 s）、`expressions`（連上時與每 30 s） |

**誰在開車**（ADR-0028 §2.3 第 3 點、§5 第 7 項；duckd #258；使用者 2026-12-20 確認「控制台優先、導航讓」，整合線轉述）：
- 控制台送的 `drive-start`／`drive-cmd`／`drive-turn`／`drive-stop` 都明確帶 `source: "operator"`（人）。導航帶 `mission`，優先序較低。
- 狀態列多一行「開車」：人（控制台或 duckd-ctl）／導航任務／沒有人，照 duckd `drive-status` 的 `owner`。舊版 duckd 沒有這個欄位時整行不顯示、不報錯。
- duckd 回報開車的是導航時，操控頁最上面出現「導航任務進行中」橫幅與「停止導航」按鈕。搖桿、方向鍵、轉到角度照常可以用，按下去就直接接手（不跳確認）：duckd 讓導航的指令回 `preempted`，導航結束任務、不搶回來。頁面寫「人接手了：導航已讓出」。
- 導航的轉向被人接手時，轉向結果是 `preempted`，頁面寫「被人接手」與原因。
- 「停止導航」送的是人的停止（一律有效），不是緊急停止；緊急停止照舊在頂端。
- 人按停之後 duckd 把擁有權留在人身上 3 s（`owner.hold: "stop"`，停穩關扭力時重算，duckd #263），這段時間導航不能重新 `drive-start`。頁面把這段顯示成「已停止（人按停）」，不寫成「人在開車」。

**數字怎麼讀**（2026-12-19 整合線回報：預覽上出現 511.2°，兩個轉速放在一起容易誤會）：
- 航向顯示成 ±180°，括號附累積角度（例如「151.2°（累積 511.2°）」）。累積角度是 duckd 從開機起陀螺儀積分的，轉幾圈都看得到。
- 轉速分三個寫：「要求」是夾過上限後 duckd 要追的車身轉速；「陀螺儀量到的車身轉速」是實際轉多快；「給輪子的轉速（含打滑補償）」是內迴路補償打滑後給運動學的轉速。地面打滑時第三個會比車身轉速上限大，是正常的。上限那一行寫的是「這個速度檔位的車身轉速上限」。

**3D 卡頓與自動降畫質**（使用者 2026-12-19：「讓頁面自動把 3D 畫質降一級」，整合線轉述）：
- 心跳留在頁面主執行緒，不搬到 Worker：頁面卡住時心跳斷掉、duckd 照斜坡停下，這正是 deadman 該做的事。搬到 Worker 的話，畫面凍住時車還會繼續走。
- 3D 只在角度、出力狀態或選取真的變了才重繪；按住搖桿或方向鍵、轉向進行中時暫停重繪（畫面左上角寫「開車中／轉向中：3D 暫停更新」）。
- 像素比上限從 2 降到 1.5。這個頁面發起的轉向因為心跳斷掉停下時，自動再降一級（1.5 → 1 → 0.75；螢幕本來就 1 倍時直接降到 0.75），頁面寫明降了多少、為什麼。重新整理頁面會回到原本的畫質；沒有手動調回的開關（使用者沒有要求）。

每個功能能不能用由伺服器判斷（`tracks.features`），頁面 disabled 並寫原因。duckd 是舊版（沒有對應的指令，回 `unknown cmd`；**A2a 部署到 Pi 之前就是這樣**）時：
開車照舊可以，但寫明「這版 duckd 還沒有航向回饋：沒有參考 IMU」；轉到角度、頭頸滑桿、表情清單、IMU 讀值都不能用，各寫原因；手動表情寫「這版 duckd 手動表情不會出聲」。
duckd 連不上：每個功能都寫「連不上 duckd」。

**調校（維修）模式**（「進入調校（維修）模式」，向 duckd 借匯流排）只做維修：偏移、舵機設定、掃描、單顆測試。進入時 duckd 先把頭放下、車停下、讓出匯流排，對話暫停。
這段時間**不能開車、不能從操控頁動頭**（回「先結束調校才能開車」）；履帶只讀（ID、模式、扭力、電壓、溫度，[`tracks.py`](servo_console/tracks.py)），進來時扭力開著就照規則關掉（照斜坡到 0 → 寫速度 0 → 關扭力 → 讀回），「履帶放鬆」、緊急停止照樣可以用。
**控制台借匯流排開車的程式拿掉了**（之前 12-19 架空、落地跑過的那條開迴路）；架空、維修的開迴路只留台架 CLI（`python -m duck_tracks run／sweep／calibrate`，跑的時候 duckd 停掉）。
沒加 `--tracks-via-duckd`（`CONSOLE_TRACKS_VIA_DUCKD=0`）的意思變成：沒有「操控」功能，只能在調校模式讀履帶狀態。

**IMU**：duckd 持有 BNO055（A2a 之後有 `imu-status`）時，控制台**不開 I2C**，「感測」分頁的 IMU 讀值標「由 duckd 提供」；duckd 開始持有時，控制台若已經開著 I2C 會關掉。
duckd 連不上或是舊版（不碰 BNO055）時，控制台在調校模式照舊自己讀（但不能開車）。
duckd 回 `ok:false`（讀值過期，或 duckd 沒加 `--tracks`、沒持有 IMU 的 `code: imu_unavailable`）時，控制台**仍然不開 I2C**，畫面寫 duckd 的 error：偏保守，不會兩邊同時開 BNO055。

**部署相依**（A 線提）：A2a 的 duckd 和這個控制台要一起部署（否則舊控制台進調校模式時會自己開 I2C，和常駐持有 BNO055 的 duckd 同時開）；A2b 的 duckd 和 duck-voice 要一起部署（手動表情的音效回報要兩邊都是新版）。

> **安全**：輪模式的舵機會照最後寫入的速度一直轉。Pi 斷電或 duckd 當掉而舵機電源還在時，**軟體停不了車**；手要放在能切斷舵機電源的實體開關上。
> 安全判斷（航向回饋、斜坡、deadman、過熱、低電壓、堵轉、拔 USB）全部在 duckd 的同一份 `track_core`，見 [duckd README「履帶驅動」](../duckd/README.md#履帶驅動拆腿版---tracks2026-12-11)與 [ADR-0027](../../docs/adr/ADR-0027-tracks-heading-feedback.md)。

驗證層級：
- 經 duckd 操控：**單元測試**（假的 duckd：[`fake_duckd.py`](servo_console/fake_duckd.py)＋`tests/test_operate_duckd.py`、`tests/test_tracks_duckd.py`），以及**本機內建瀏覽器手動預覽**（假 duckd；轉到角度、拖滑桿、按表情、舊版 duckd 的原因顯示、轉向時 3D 暫停、導航任務橫幅與人接手）。**沒有自動化的無頭瀏覽器測試**。
- 鴨子燈（2026-12-27）：單元測試（含和真的 duckd 程式比對回覆欄位）與無頭瀏覽器對假 duckd（mock）。**燈還沒買、還沒裝，沒有上鴨子**。預覽時加 `--fake-light` 才會啟用。
- 誰在開車（2026-12-20）：單元測試＋假 duckd（mock）＋本機預覽。假 duckd 的仲裁和 duckd 的 `TrackDrive` 用同一串指令比對（`tests/test_fake_duckd_matches_duckd.py`）；**沒有上實機，也還沒和真的導航執行器（duck-nav）一起跑過**。
- 實機（整合線轉述）：A 線 2026-12-19 把 v2（含 A2a、A2b、這個頁面）部署到 Pi，陀螺儀比例係數 0.972 寫進校正檔，**左轉 90° 驗收一次通過**（陀螺儀 89.12°，使用者目視剛好 90°）；**右轉、搖桿、頁面動頭頸、表情音效還沒在實機驗**。3D 暫停重繪與自動降畫質只在本機預覽看過，沒有在慢的裝置上驗。
- 假 duckd 是 **mock**：回覆欄位對齊 A2a #245、A2b #248 的實際格式（`imu-status` 放最上層、`look` 的 `auto_engaged`、`status.head` 的 null 與 `auto_engage`、`express` 的 `sound` 欄位、`expressions` 的目前表情），`drive-status` 也有 `odometry`、`last`、`limits`、`ids`、`torque_off`、開車擁有權 `owner`／`preempted_count`／`last_preempted`（給導航執行器的閉迴路測試用，ADR-0028 §5 第 6、7 項；`tests/test_fake_duckd_matches_duckd.py` 直接和真的 duckd 程式比對欄位名稱）。注意 `last.cmd` 和真 duckd 一樣是斜坡、內迴路之後給輪子的值，不是客戶端送的值。裡面跑真的 `track_core`，但航向來源是模擬陀螺儀（輪速 × 0.61＋固定零偏，常數，不是地面模型），頭照 30°/s 走，沒有眼睛、沒有聲音（有音效的表情 `played` 一律 null、原因「mock」），頁面會標「假 duckd：mock」。
- 調校模式只讀：單元測試（`tests/test_legless_tracks.py`）。速度單位與方向 12-19 架空 T3 用台架 CLI 量過（左 40 −1、右 41 +1）。

| | 雙足（`biped`） | 拆腿版（`legless`） |
|---|---|---|
| 頁面 | `duck_console.html` | `duck_console_tracks.html`（沒給 `--html-legless` 就用 `--html`，3D 照舊畫腿） |
| 頭頸 30–33 | 照舊 | 平常在「操控」分頁經 duckd 動；調校模式用左邊的關節滑桿 |
| 髖 yaw／roll 10、11、20、21 | 照舊 | 另成一組，標「被車鎖住、保持關扭力」：出力、改 kp、調偏移都被拒絕 |
| 髖 pitch、膝、踝 12–14、22–24 | 照舊 | 不顯示（不 ping、不算故障） |
| 驅動舵機 40／41 | 沒有 | 「操控」分頁：經 duckd 開車；調校模式只讀 |
| 足底開關 | 有 | 沒有（不開 GPIO） |
| 內建姿勢（站姿、零位） | 有 | 沒有；自訂姿勢存在 `~/duck/console_poses_legless.json`，和雙足的分開 |
| 偏移 | 14 顆 | 只列頭頸（同一個 `duck_config.json`） |
| 3D | 整隻鴨子 | 拿掉 `left/right_roll_to_pitch` 以下，鎖在履帶底盤上（標「設計 v0／示意」），髖畫在 0 位 |

### 在電腦上預覽「操控」頁（假 duckd，mock）

先產生 3D 資料與頁面（第一次要跑 pipeline；之後改了頁面原始碼只要重跑 `build:console:tracks`）：

```bash
cd nous_duck/assembly_viewer/pipeline && python -m viewer_pipeline && python -m viewer_pipeline.legless_cart
```

```bash
cd nous_duck/assembly_viewer/web && npm ci && npm run build:console && npm run build:console:tracks
```

再起控制台與假的 duckd（`--fake-duckd` 只能配 `--mock`，會自動加 `--tracks-via-duckd`、機體設定 legless，在暫存資料夾開一個 UNIX socket）：

```bash
cd nous_duck/robot/servo_console && python3 -m servo_console --mock --fake-duckd --bind 127.0.0.1 --port 8765 --html ../../assembly_viewer/dist/duck_console.html --html-legless ../../assembly_viewer/dist/duck_console_tracks.html --joints ../../assembly_viewer/dist/console_joints.json --config /tmp/duck_config.json --poses /tmp/duck_poses.json
```

開 `http://127.0.0.1:8765/`，預設分頁是「操控」。加 `--fake-mission` 讓假 duckd 模擬「導航在開車」（mock，沒有地圖與路徑規劃：啟動 8 s 後用 `source: mission` 慢慢繞圈 30 s，結束或被人接手後 20 s 再來一次），看「導航任務進行中」橫幅與人接手；測試裡用 `fake-mission {action: start|stop}` 指令。加 `--fake-duckd-old` 看 A2a 之前的 duckd（A2a 部署到 Pi 之前的狀態）時頁面怎麼寫不能用的原因。假 duckd 預設是「醒著時段」（mock，不看時鐘）：頭出力而且閒置時會回到對話姿勢、每 30 s 換一個方向東張西望（真的 duckd 是 20～40 s 隨機、平滑）；對 socket 送 `{"cmd": "fake-awake", "period": "rest"}`、`{"reason": "clock_unsynced"}`、`{"enabled": false}`、`{"present": false}`（拿掉 `awake` 欄位，像 #301 之前的 duckd）看其他狀態；送 `{"cmd": "fake-awake", "veto": "battery_warn"}`（或 `battery_critical`、`temperature`、`head_block:<原因>`，`null` 解除）看整天抬頭被擋、頭放下休息時頁面怎麼寫（mock：不量電壓、溫度）；`{"cmd": "fake-power", "warn_v": 7.0}` 改電池預警門檻。休息時段擋 Nous 動頭：`{"cmd": "fake-awake", "period": "rest", "block": "look"}`（`block` 模擬一個被擋的指令，只計數）、`{"local_conversation": true}`（本機喚醒的對話中，不擋）。
假 duckd 的表情清單從 `robot/eyes/duck_eyes` 產生（要能 import numpy）；匯入不了時表情區照實寫原因，其他功能照常。
需要 Python 3.10 以上；`duck_tracks` 從 repo 的 `robot/tracks/` 自動找到，不用另外安裝。

部署：`deploy_console.sh` 兩個頁面都裝，`duck_tracks` 也一起複製到 `~/duck/console/`。用哪一版看 Pi 上的 `~/duck/body_profile.json`，改了之後重啟 duckd 和 duck-console 就換，不用重新部署。

### 3D 模型的來源

- 履帶底盤：[`hardware/tracks/stl`](../../hardware/tracks/stl/) 的列印件，擺法在 `legless_assembly.json`。這個檔案由 `tracks_cad/viewer_export.py` 產生，CI 核對它和 CAD 程式一致，也核對 STL 套上矩陣後和 CAD 擺到車上的實體重合（每個頂點 < 0.01 mm）。
  - **2026-12-16 修正**：之前的矩陣漏了列印時翻面（`print_flip`）的那一下，**舵機蓋和驅動鏈輪在拆腿版頁面裡上下顛倒、內外對調**（使用者：「預覽頁 怪怪的 你仔細檢查」「兩個上蓋螺絲 怎會在外側 舵機上方？」整合線轉述）。從 12-11／12-12 開始就錯，舊測試只比外框，翻面後外框一樣，所以沒抓到。STL 本身、CAD 的圖和幾何測試都沒受影響。Pi 上已經部署的 `duck_console_tracks.html` 要重新建置、部署才會修好。履帶畫成沒有齒的跑道形，驅動舵機畫成方塊（示意）。
- pipeline 的 [`viewer_pipeline/legless_cart.py`](../../assembly_viewer/pipeline/viewer_pipeline/legless_cart.py)：
  - 用左邊髖 roll 轉軸把車對到鴨子上，再核對右邊轉軸的位置與兩邊的方向（差 0.000 mm）。
  - 輸出 `dist/build/legless_cart.json`／`.bin`。組裝檢視器本身不讀這兩個檔案。

### 還沒確定

- 左右履帶的 ID 與安裝正負號讀這台車的校正檔 `~/duck/tracks_calibration.json`（和台架 CLI、duckd 同一份；`--tracks-calibration` 可指到別的檔）。沒有或讀不懂：顯示「方向未校正」，不出力、不開車。這台車的值（左 40 −1、右 41 +1）和速度單位是 2026-12-19 架空 T3 用台架 CLI 量的，見 [robot/tracks](../tracks/README.md#這台車的校正檔左右-id安裝正負號)。
- 「手動鎖定」（手動動頭時不讓對話蓋過）：使用者沒有選，這一批不做，頁面也沒有放開關。
- 經 duckd 操控整體（開車有 IMU 回饋、頁面能動頭頸、對話中頭照常動、表情正常、四者同時用）：A2a、A2b 已部署，左轉 90° 以外還要 A 線在實機驗收。眼睛螢幕在頭動時異常（A 線診斷中，見共用筆記）會影響「表情正常」這一項。

## 拆腿版「家」分頁：改鴨子的家（充電座位置，2026-12-20）

使用者在 C 線提出（C 線轉述，原話）：「你讓我可以變更鴨子的家位置，一樣放到控制台網頁中」。

- **規則只有一份，在 duck_nav（C 線，[ADR-0028](../../docs/adr/ADR-0028-home-nav-tracks-stage1.md) §2.7）**：
  - 貼齊牆面，推出起點與家附近的目的地（`home_spot`）。
  - 檢查禁區與沒掃到的區域，以及從起點到每個地點規劃得通不通。
  - 寫地圖旁的覆蓋檔 `<名稱>.home.json`，寫完讀回比對。
- 控制台不 import duck_nav，用 nav-venv 的 python 以子行程呼叫 `python -m duck_nav.homebase`：
  - `show`：畫圖用的幾何，加上目前的家。
  - `check`、`set`：參數 `--at=X,Y[,YAW]`。
  - 拖曳時用常駐的 `serve`，一行一筆、只檢查；壞掉或逾時就改用一次性的 `check`。閒置 2 分鐘或地圖檔換了就重開。
  - 頁面照 duck_nav 回的結果顯示，原因是 duck_nav 給的中文。
- 頁面怎麼用：
  - 2D 地圖會畫出牆與家具（柵格）、房間、門、禁區與樓梯、沒掃到的區域、各地點，以及目前存著的家（虛線）。
  - 點一下或拖曳放充電座，拖曳時最多每 0.3 s 檢查一次，只送最新的位置。
  - 朝向是**鴨子停好時面向的方向**：預設「自動（背對最近的牆）」，也可以選四個方向或輸入角度；地圖有焦點時，方向鍵微調 5 cm。
  - 顯示充電座的貼牆點與佔地、起點、家附近的目的地，以及每個地點從起點到不到得了、到不了的原因。
  - 打開分頁時會拿目前的家再 check 一次，才知道每個地點到不到得了（`show` 不含這項）。
- 儲存：
  - 最新一次 check 通過、導航沒在開車，才能按「儲存」。
  - duck_nav 寫完讀回比對一致才回 `written`；頁面再重新讀一次地圖，確認讀到的家和存的一樣。
  - 失敗或逾時照實寫；逾時時寫「有沒有寫入不知道」。
- 不能改的情況：
  - 導航任務在開車（duckd 的 owner 是 mission）時不能存。控制台存檔前當下問 duckd，問不到、duckd 是舊版不回報 owner，都不存。
  - `set` 時 duck_nav 自己也會問 duckd（`--socket` 是控制台用的 duckd socket），`mission_running`／`duckd_unreachable` 照它的原因顯示。
  - 同一時間只做一件地圖操作。
- **預設關閉**：
  - 啟動時要**同時**給 `--nav-map`（地圖檔）與 `--nav-python`（例如 `~/duck/nav-venv/bin/python`）才會開；`--nav-dir` 是 duck_nav 所在的資料夾，例如 `~/duck/nav`。
  - 沒給時頁面寫「沒有設定地圖」，API 不回任何地圖內容。
  - 部署腳本（`deploy_console.sh`）預設不加這些參數，部署新版不會自動把地圖露出來。要開：`CONSOLE_NAV_MAP=<~/duck/nav/maps 裡的檔名> bash deploy_console.sh`（2026-12-20），腳本會先檢查 Pi 上有地圖和 nav-venv。
- **隱私**：
  - 地圖內容只走 `POST /api/homebase {op, at}` 這一個端點，而且只在打開「家」分頁時才要；`/api/state` 只回開關（`homebase.enabled`、`fixture`）。
  - 地圖內容不進建置出來的 HTML、不寫 log。控制台紀錄只寫「已存新的充電座位置」，不寫座標。
  - **不加保護（使用者 2026-12-20 決定，整合線轉述）**：整合線問「家裡地圖顯示在沒有密碼的控制台上，同一個 Wi-Fi 的人都看得到、也改得到充電座位置，可以嗎？」，使用者原話「可以，不用保護」。
    - 意思是：控制台照舊區網開放、沒有 token。連上同一個 Wi-Fi 的人打開「家」分頁，就看得到家裡的格局（牆、房間、門、地點），也改得到鴨子的家的位置。頁面上也寫了這點。
    - 其他照舊：功能預設關閉；地圖內容不進 HTML、不進 repo、不寫 log、不送外部服務；測試、截圖、文件只用合成地圖。
    - 真實地圖放上 Pi、控制台帶地圖路徑啟動，仍要使用者在 A 線同意。
    - 如果之後要加保護，只要擋 `POST /api/homebase` 這一個端點。
- `--mock` 沒給 `--nav-map` 時：
  - 用 repo 的合成地圖（fixture，`robot/navigation/maps/synthetic_home.duckmap.json`）的**暫存複本**，覆蓋檔也寫在暫存資料夾，結束時刪掉；頁面標「合成地圖（fixture）」。
  - `--nav-dir` 預設是 repo 的 `robot/navigation`，python 預設是跑控制台的那個（要能 import numpy）。
- 驗證層級：
  - 單元測試 `tests/test_homebase.py`：
    - 假的 duck_nav（mock）測開關、serve、逾時、錯誤、擋存檔、log。
    - 真的 duck_nav（repo 的 `robot/navigation`）＋合成地圖測 show／check／serve／set：`reachable` 不列地圖 dock 段的舊充電座地點；覆蓋檔壞掉時 show 照樣給地圖並帶 `home_file_unreadable`；set 問不到 duckd 時拒絕（`duckd_unreachable`）。
  - 本機無頭瀏覽器（v2 合併 C 線 #267 之後，真的 duck_nav＋合成地圖＋假 duckd）：
    - 拖曳、檢查、儲存、讀回都看過；導航開車時不能存。
    - 覆蓋檔清空後頁面顯示 duck_nav 的警告；重存時 duck_nav 先備份壞檔再寫。
  - 沒有在 Pi 上跑過，Pi 4 上的耗時還沒量。

## 拆腿版「家」分頁：點地圖出發（2026-12-20，ADR-0030）

使用者（整合線轉述，原話）：「能做到讓我在家地圖上點位置，然後按啟動，鴨子就走到那個位置嗎？」，之後說「開始做」；ADR-0030 §9 的六個題目「都照建議」。

- **規則都在 `duck_nav.tapgo`（C 線，[ADR-0030](../../docs/adr/ADR-0030-tap-to-go-console.md)）**：出發前的檢查與預估、位姿檔、任務鎖、開車、時間上限。控制台不 import duck_nav，用子行程呼叫：
  - `check`：點了目的地就檢查（常駐的 `serve`，壞掉改用一次性的 `check`）。
  - `pose show`／`pose set-home`／`pose set --at=X,Y,YAW`：鴨子現在在哪。
  - `run --at=X,Y[,YAW]`：出發。stdout 一行一筆 `accepted`／`progress`／`event`／`result`。
  - 全部帶 `--state-dir`（位姿檔與任務鎖）和 `--socket`（控制台用的 duckd socket）。
- **端點 `POST /api/navgo {op}`**（只有拆腿版；雙足是 404）：
  - `check`、`pose`、`pose_home`、`pose_set`（要有方向）、`start`、`stop`、`status`。
  - 座標只走這個端點；`/api/state` 只有 `navgo: {enabled, running, phase}`。log 和控制台紀錄不寫座標。
  - 任務進行中不能改位置、不能改鴨子的家；同一時間只有一個任務。
- **`start` 的順序**（ADR-0030 §4.3、§7）：
  1. 三條使用條件（有人看著、路上淨空、門開著）都要是 `true`，頁面每次都要重新勾。
  2. 抬頭：duckd 本機的 `rise {auto: true, hold_s: 60}`（A 線 #289）。沒抬到位就不出發，原因照 `reason` 寫成中文，例如 `auto_engage_off` 是「頭不能自己出力：請到設定頁打開「對話時讓頭出力」」。
  3. 等 6 s，續約一次 `rise`，讀回覆的電壓與 throttled：
     - `filtered_v` 要是 2 s 內的讀數，而且 ≥ duckd 回的 `start_min_v`（設定頁「電壓門檻」可調，預設 7.8 V；舊版 duckd 沒回就用 7.8 V）。頭抬著、出力中量的。
     - throttled 讀不到，或 `t & 0xF` 不是 0（目前欠壓、降頻）就不出發；`0x10000` 以上的歷史位不擋，頁面明顯提醒。
  4. 開 `tapgo run`，任務期間每 20 s 續約抬頭。續約回 `superseded` 就不再續、任務照跑：`owner` 是 `nav_look`（導航程式在看路）是正常的，頁面不當成「頭被接手」；其他來源（操控頁的頭頸、手勢、追蹤）頁面寫出是誰。
- **頭：行進中低頭看路、到了抬頭待命**（使用者 2026-12-21，整合線轉述：「低頭看路移動到那邊後，抬頭進入對話模式」；ADR-0030 §7「頭」的改版、ADR-0029 §2.1、A 線 #295）：
  - 出發前照舊由控制台抬頭量電壓。行進中由**導航程式**送 `head-look`，duckd 把頭低到看路姿勢；**控制台不送看路請求**。
  - 結束（導航程式放開或請求過期）由 duckd 自己抬回對話姿勢待命，不自己開始講話。一般失敗與按停止也抬；低電壓停車、履帶停車、頭部保護、電池預警時不抬（`head.look.last.rise_veto`）。
  - 頁面：行進中依 duckd 的 `head.owner`／`head.look` 寫「頭：低頭看路中」、看路請求被擋的原因（對話中、手勢、操控頁…），或「頭：抬著（導航程式沒有送看路請求）」；停止列在別的分頁也帶這一句。結束後控制台最多等 3 s 讀 `head.look.last`，寫「頭：已抬回對話姿勢待命」或沒抬的原因。
  - 導航程式送看路請求是 C 線另一個 PR；還沒合併時頭整趟抬著（控制台照舊續約），頁面照實寫，不寫死成一定會低頭。
- **停止的順序**：先用操作者身分送 `drive-stop`（人的停止一定有效）→ 關 `run` 的 stdin → 等 2 s 還沒結束就 SIGTERM → 再等 3 s 就 SIGKILL。子行程沒回 `result` 就結束：寫結束碼，再補送一次 `drive-stop`。網頁關掉任務照跑（使用者決定）。
- **頁面**：「家」分頁多一個切換「改鴨子的家」／「點地圖出發」，伺服器有打開才出現。
  - 點一下＝目的地；按住拖出箭頭＝到了以後面向這邊，不拖就不另外轉。
  - 畫路線（不能去時紅色虛線）、大約走到哪裡就估不準（✕）、建議點、鴨子的位置與 2σ 圈、車頭方向。
  - 文字裡的「位置誤差」一律是 σ（和 duck_nav 的 `sigma_xy`、`predicted_sigma_m`、上限 0.30 m 同一種量），只有地圖上的圈半徑是 2σ；出發前的預估和到達後的值可以直接比。
  - 位置不知道時明顯寫出來（照 duck_nav 的那一句，不另加前綴）；「鴨子在家」與「告訴它現在在哪」（在地圖上點並拖出車頭方向；誤差當作 0.10 m／5°）。任務進行中，位置那一行改顯示導航回報的行進中估計。
  - 「放大地圖」：分頁內容蓋在頁面上、從頂列下面開始，地圖變成整個畫面寬（手機直向就是滿寬），緊急停止與停止列照樣看得到；按「縮回地圖」回來。Esc 在控制台只有「緊急停止」一個意思，放大時也一樣，不拿來縮回地圖。放大時緊急停止或警示橫幅出現，放大的畫面會往下讓開，「解除緊急停止」照樣按得到。
  - 地圖上的字最後才放：目的地、鴨子一定畫，疊在一起時換到另一邊，次要的（地點、房間名稱）放不下就不畫。
  - 任務進行中，畫面底部固定一條大的紅色「停止」列，寫階段、已走、還剩、位置誤差、時間上限。拆腿版每個分頁都看得到這條停止列；在別的分頁只寫階段（來自 `/api/state`），細節要回「家」分頁看。只有任務進行中而且「家」分頁開著時，每 0.5 s 問一次狀態。
  - 任務執行緒有兜底：任何沒預料到的例外都會停車（子行程已開時先送操作者的 `drive-stop`）、結束子行程、把任務標成結束，原因寫「控制台內部錯誤（例外類別名）」，不會卡在「進行中」。
  - 結束後寫結果：到了、方向對準多少、被停止、到不了的原因、終點位置沒寫成的警告。到了可以直接點下一個點。
- **行駛中低電壓停車（A 線 #288）**：duckd 回 `last_stop.cause == "low_voltage"` 與 `low_voltage.hold_remaining_s` 時，「操控」頁寫「驅動電壓太低，鴨子自己停車了：約 N 秒後才能再出發」，不寫成被別人接手；保留期內按出力或開車也是這句。
- **預設關閉**：跟「鴨子的家」同一個開關（`--nav-map`＋`--nav-python`）。`--nav-state-dir` 預設是 duck_nav 的 `~/duck/nav/state`；`--mock` 時用暫存資料夾。
- **假 duckd 的觸發（mock，看失敗畫面用）**：對假 duckd 的 socket 送
  - `{"cmd": "fake-head", "auto_engage": false}`：頭不能自己出力。假 duckd 預設是 `true`，真的 duckd 預設關。**要在頭沒出力時才看得到這個失敗**：頭已經出力（例如上一趟剛抬過）就不需要自動接手，啟動照樣成功，和真的 duckd 一致。先等頭停放，或對假 duckd 送 `{"cmd": "release"}`。
  - `{"cmd": "fake-head", "rise_stuck": true}`：頭抬不到。
  - `{"cmd": "fake-power", "pack_v": 7.6}`：電池電壓不足。
  - `{"cmd": "fake-power", "throttled": 4}`：目前降頻；`327680`（0x50000）是歷史位；`null` 是讀不到。
  - `{"cmd": "fake-power", "drive_v": 7.0}`：行駛中驅動電壓連續兩筆 < 7.3 V 就停車，之後 10 s 內不能出發。
  - `{"cmd": "fake-head", "sim_nav_look": true}`（或啟動時加 `--fake-nav-look`）：假 duckd 模擬導航程式送看路請求（mock）。導航在開車時頭低到看路姿勢（−38°，照 duckd 預設），結束後抬回對話姿勢；搭配上一條的低電壓停車，看「頭沒有抬回」的畫面。不開就是導航程式還沒送看路請求時的行為。
- 驗證層級：
  - 單元測試 `tests/test_navgo.py`：
    - 假的 `duck_nav.tapgo`（mock）＋假 duckd：開關、雙足 404、state 沒有座標、三條使用條件、抬頭與電壓與 throttled 的每一種擋法、歷史位只提醒、續約被接手、停止順序、還沒出發就取消、子行程沒回結果、任務中擋改位置與改家。
    - 假 duckd 的行駛中低電壓停車與保留期。
    - 真的 `duck_nav.tapgo`（repo 的 `robot/navigation`）＋合成地圖＋假 duckd 的 unix socket：pose、check、set-home；`run` 端到端（控制台抬頭、電壓檢查 → 開到點、寫位姿；第二趟中途按停止）。duck_nav 要 numpy：沒有 numpy 時這兩項略過（CI 的控制台工作就是這樣，和 `test_homebase.py` 一樣）。
    - 頭（A 線 #295）：導航在看路時續約拿到 `superseded`（`owner: nav_look`）就安靜地停、控制台不送 `head-look`；結束後讀 `look.last`：一般結束抬回、低電壓停車保持期不抬；沒有看路請求時是 `none`；舊版 duckd 沒有 `head.look` 就不記。
    - `tests/test_fake_duckd_matches_duckd.py`：假 duckd 的 `head-look` 回覆、`head.look`、`look.last`、`rise` 的 `superseded`／`owner` 和真的 duckd（`duckd/tests/conftest.py` 的 MockBody）欄位一樣；要 jsonschema，沒裝就略過。
    - 任務執行緒的兜底：出發前或讀導航輸出時丟出沒預料到的例外，任務都會結束（讀取中那種先送操作者的 `drive-stop`、再結束子行程），之後能再出發。
  - 本機無頭瀏覽器（C 線 #287 的 `tapgo run`＋合成地圖＋假 duckd，mock）：點目的地與拖方向、出發到達並對準方向、到不了、停止、任務中重新整理頁面、在地圖上指定位置；四種出發前失敗、歷史降頻提醒、行駛中低電壓停車都看過。
  - 頭（`--fake-nav-look`，假 duckd 模擬導航程式的看路請求，mock）：行進中「頭：低頭看路中」（頭 −38°）→ 到了「頭：已抬回對話姿勢待命」（頭 0°）；行駛中低電壓停車「頭：沒有抬回對話姿勢（行駛中低電壓停車…）」；關掉模擬時「頭：抬著（導航程式沒有送看路請求…）」、結束後「這趟導航程式沒有送看路請求」；在「操控」分頁的停止列也看得到頭的狀態，按停止後頭抬回。
  - 沒有在 Pi 上跑過；真的 duckd 的 `rise`（#289）、低電壓停車（#288）、看路請求（#295）只對過格式，沒有實機。

## 三種移動速度（2026-12-27）

使用者要求在控制頁面上分開設定搖桿、語音、導航的速度。「操控」頁的「移動速度」有三個選單，單位公分／秒，選了就存進鴨子設定的 `motion.*`（[`motion_settings.py`](servo_console/motion_settings.py)），和設定頁「移動」區是同一個值。

- **搖桿**：3～11，每 1 公分一格，預設 6。馬上生效，轉向上限照比例跟著變。以前控制台重啟就回到 6，現在會記住。設定頁改了，這裡約 1 秒內跟上。
- **用說的**：3～11，duckd 讀，下一次移動才生效。
- **導航**：4～10，導航程式每趟出發前讀，套用到所有導航任務。它不是常駐服務，所以設定頁寫「下一趟出發時會讀」，不會寫「已生效」。
- 比 6 快的速度，用說的移動與導航都沒有實機試過。
- 範圍寫死在 `tracks.py`，設定檔裡的值用之前會再夾一次。傾斜、低電壓、前方有東西時的停車都不受影響。
- 鴨子設定讀不到或是舊版：搖桿照樣能改，但不會存，頁面會說明。
- `--mock` 沒給 `--settings-dir` 時用暫存資料夾，不碰真的設定。
- 驗證層級：單元測試，加上無頭瀏覽器對模擬的控制台與設定頁。沒有在 Pi 上跑過，也沒有用新的速度在實機開過。

## 鴨子設定頁的腿部上下限（2026-12-01）

啟動時讀鴨子設定（`--settings-dir`，預設 `~/duck/settings`）「舵機」區的腿部上下限（`legs.limit.*`），和原本的範圍（robot.xml 往內縮 2°）取交集，**只能收緊**。範圍不包含站姿、或最小 ≥ 最大的那一軸不採用，原因回報給設定頁。讀不到設定就照原本的範圍。實際在用的值寫到 `~/duck/settings/applied/duck-console.json`，設定頁據此顯示「已生效」。改了要重啟 `duck-console`。頭部的範圍不受設定頁影響（設定頁的頭部上下限只給 duckd）。見 ADR-0019 補充（2026-12-01）。

## 和 duckd 交接匯流排、整合進設定頁（2026-12-03）

見 [ADR-0019 §2.9](../../docs/adr/ADR-0019-duck-settings-page.md)。

- 使用者開鴨子設定頁 `http://duck-pi4.local:8081/` 的「舵機控制台」分區（設定頁轉發到本機 8080）。從區網打開 8080 會導過去（`--redirect-port`），本機照舊拿到頁面。
- 「連線」改叫**進入調校模式**：先經 `/run/duckd/duckd.sock` 送 `lend_bus`，duckd 把頭放到休息姿勢、放鬆並放開匯流排，回報後控制台才連線。「釋放」改叫**結束調校**：放開（不改扭力）後送 `reclaim_bus`。歸還後頭可能會自己抬回對話姿勢（借出前是自動接手、現在是醒著時段；約 4 秒，duckd 決定），所以調校中「結束調校」旁邊會一直顯示「手請離開頭部」的提醒（兩個頁面都有，沒有多一個確認步驟）。程式在 [`servo_console/handoff.py`](servo_console/handoff.py)。
- **調校模式的兩把鎖**：取鎖順序固定是「控制台（`controller.lock`）→ 履帶（`DuckdTrackDrive.lock`）」。2026-12-24 實機第一次成功進入調校模式後，控制台整個不回應：頁面讀狀態的順序相反，和控制迴圈互相卡死。已改成同一個順序（單元測試＋假 duckd；2026-12-24 使用者在實機確認取得控制成功，出力、動關節與急停沒有在修正版上試過）。
- 連不上 duckd、duckd 是舊版、或讓不出來：**不連線**，原因照實寫在頁面上方。要在 duckd 停掉時用控制台，在 Pi 上手動加 `--no-duckd-handoff` 啟動（不是服務的預設）。
- `--mock` 沒給 `--duckd-socket` 時不交接（開發用）。
- 驗證層級：單元測試（假的 duckd）、端到端與無頭瀏覽器（模擬匯流排＋模擬身體的 duckd）。**還沒有實機。**
