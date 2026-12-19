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
| 硬體衝突 | 連線前檢查 `/dev/ttyACM0`、`/dev/i2c-1`、`/dev/gpiochip*` 有沒有被其他程式開著（例如上游走路程式），有就拒絕 |
| 存取 | **預設不需要 token**（使用者在家裡區網使用，2026-11-25 決定）：同一個網路裡任何人只要知道網址，都能讓舵機動、改偏移設定，頁面上方會標「不需 token」。要開：伺服器加 `--require-token`（部署時 `CONSOLE_REQUIRE_TOKEN=1`），API 就要標頭 `X-Duck-Token`；token 在 Pi 的 `~/.config/nous-duck/console_token`（600），網址用 `#t=<token>` 帶進頁面 |

**拆腿版（`body_profile=legless`，2026-12-11）**：`~/duck/body_profile.json` 寫 `{"body": "legless"}`（或 `--body-profile legless`）時，關節表拿掉 ID 12～14、22～24（不 ping、不讀、不寫，也不算「沒有回應的舵機」）；ID 10、11、20、21 **鎖定關扭力**：「全部出力」會略過它們、只對它們按出力會被拒絕；連線時與每次讀狀態時發現它們開著扭力就關掉並讀回，關不掉發停止等級的警報「請直接關舵機電源」。沒有內建的站姿、零位（只有頭頸能動），自訂姿勢存在另一個檔案。偏移存檔只改表上關節的值，拆掉關節的偏移留在 `duck_config.json` 裡，換回雙足時還在。設定檔和 duckd 共用，見 [`servo_console/body_profile.py`](servo_console/body_profile.py)。頁面、3D 與履帶控制見下面「拆腿版的頁面與履帶」。驗證層級：單元測試＋模擬匯流排（`tests/test_body_profile.py`），沒有實機。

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
| `servo_console/system.py` | Pi 狀態、BNO055、足底開關、音效 |
| `servo_console/server.py` | HTTP 伺服器（只用標準函式庫）與 API |
| `servo_console/body_profile.py` | 機體設定 `biped`／`legless`（A 線，和 duckd 共用 `~/duck/body_profile.json`） |
| `servo_console/tracks.py`、`tracks_ids.py` | 拆腿版的驅動舵機 40／41：控制台這邊的借還匯流排、按住才走、速度檔位、狀態欄位 |
| `servo_console/tracks_duckd.py` | 拆腿版「經 duckd 開車」（`--tracks-via-duckd`）：履帶分頁的按鍵轉成 duckd 的 `drive-*`，不借匯流排，開車時照常對話 |
| `servo_console/track_core.py` | 履帶的共用核心（duckd 也用這份）：匯流排讀寫、出力／關扭力、安全判斷、斜坡（沿用 [`robot/tracks/duck_tracks`](../tracks/README.md)）；匯流排上還有腿部 ID 就不能用。航向回饋（[ADR-0027](../../docs/adr/ADR-0027-tracks-heading-feedback.md) §2.5，2026-12-19）：`set_heading` 接 IMU 航向來源後，車身指令走轉速內迴路、可以「轉到角度」，IMU 讀不到、零偏沒估過、IMU 校正檔壞了就不出力；只測過單元測試與模擬，duckd 還沒接上（A 線） |
| `tests/` | 單元測試（模擬匯流排；`test_body_profile.py`、`test_legless_tracks.py` 是拆腿版） |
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

`GET /api/state`、`GET /api/history`（電力歷史）；`POST /api/<動作>`（JSON）：`connect`、`release`、`estop`、`reset_estop`、`torque {joints, on}`、`targets {targets_deg}`、`hold`、`speed {deg_s}`、`kp {joints, kp}`、`offset {joint, delta_deg}`、`offsets_save`、`offsets_reload`、`pose_apply {key}`、`pose_save {name}`、`pose_delete {name}`、`sound {name}`。`joints` 是關節名稱清單或 `"all"`。指令不能執行時回 409 與中文原因。

## 還沒做

- 動作錄製與播放（多個姿勢依時間串起來）。
- IMU 姿態套到 3D 模型（要等 BNO055 裝進機身、確認方向與校準）。
- 天線舵機、眼燈、投影燈（表情套件還沒接）。
- 長時間出力下的溫度、電流量測與門檻校正。

## 拆腿版的頁面與履帶（2026-12-11）

機體設定 `legless`（上面的段落；`~/duck/body_profile.json` 或 `--body-profile legless`）時，控制台另外：
- 頁面改用 `--html-legless`（`dist/duck_console_tracks.html`，`npm run build:console:tracks`）。雙足時頁面、API、行為和原本一樣。
- 狀態多 `body`、`tracks` 欄位，多 `drive`、`drive_stop`、`drive_torque`、`drive_speed` 四個動作（雙足回 404）。

狀態：**設計 v0；實機只有架空**。履帶底盤已經印好、裝到鴨子上（使用者 2026-12-19 自述，沒有照片核對）。驅動舵機 2026-12-19 由 A 線從右踝 14、左踝 24 改成 41（右）、40（左）、輪模式，T3 核對了方向（[台架測試](../../hardware/tracks/bench-test.md) T1～T3）。12-19 傍晚這個分頁在實機上架空試開過（A 線回報、整合線轉述）：0.03 m/s 起前進、後退、左轉、右轉使用者目視全對，電流 ≤ 85 mA，deadman 有觸發並正常停車，沒有警告、沒有急停，Pi throttled 全 0x0。**沒有落地**（T7 沒做），里程是架空時的輪速積分。11、21 鎖在履帶車上；Pi 和舵機還共用電源，只做架空。驗證層級：單元測試（模擬匯流排）、本機無頭瀏覽器（模擬匯流排）、實機架空（12-19）。寫速度失敗、關扭力也失敗（例如 USB 被拔掉）時，log 會寫「匯流排可能已斷……請立刻切斷舵機電源」，不會寫成已關扭力；這段只有單元測試。

| | 雙足（`biped`） | 拆腿版（`legless`） |
|---|---|---|
| 頁面 | `duck_console.html` | `duck_console_tracks.html`（沒給 `--html-legless` 就用 `--html`，履帶分頁照樣有，3D 照舊畫腿） |
| 頭頸 30–33 | 照舊 | 照舊 |
| 髖 yaw／roll 10、11、20、21 | 照舊 | 另成一組，標「被車鎖住、保持關扭力」：出力、改 kp、調偏移都被拒絕（出力的擋法是 A 線的） |
| 髖 pitch、膝、踝 12–14、22–24 | 照舊 | 不顯示（A 線：不 ping、不算故障） |
| 驅動舵機 40／41 | 沒有 | 「履帶」分頁：輪模式速度控制、回讀速度／負載／電流／溫度／電壓 |
| 內建姿勢（站姿、零位） | 有 | 沒有；自訂姿勢存在 `~/duck/console_poses_legless.json`，和雙足的分開 |
| 偏移 | 14 顆 | 只列頭頸（同一個 `duck_config.json`） |
| 3D | 整隻鴨子 | 拿掉 `left/right_roll_to_pitch` 以下，鎖在履帶底盤上（標「設計 v0／示意」），髖畫在 0 位 |

### 邊開車邊對話：經 duckd 開車（`--tracks-via-duckd`，2026-12-19）

借匯流排的開法（下一節）開車時 duckd 沒有匯流排，叫醒鴨子頭也不會抬、不會轉向說話的人。加 `--tracks-via-duckd`
（拆腿版部署時 `deploy_console.sh` 預設會加、`deploy_duckd.sh` 預設加 `--tracks`，見 [部署 README](../deploy/pi4/README.md)）後，
「履帶」分頁改由 [`tracks_duckd.py`](servo_console/tracks_duckd.py) 把按鍵轉成 duckd 本機控制介面的指令，**不用進入調校模式**：

| 頁面 | duckd |
|---|---|
| 履帶出力 | 頭沒接手時先 `engage` 再 `release`（頭維持目前位置、扭力保持、停放；叫醒時照常抬頭對話），然後 `drive-start` |
| 按住方向鍵（每 0.15 s） | `drive-cmd`，每筆只管 0.5 s（＝deadman）；速度先在控制台夾住 |
| 放開／停 | `drive-cmd` 速度 0（照斜坡停下、扭力保持；停著 10 s duckd 自己關扭力） |
| 履帶放鬆 | `drive-stop` |
| 緊急停止／解除 | `estop`／`clear-estop`（頭也一起停） |

安全判斷全部在 duckd（同一份 `track_core`）。duckd 這邊配合：履帶在出力時，對話結束的自動放開、停放閒置的放下頭都先等履帶停穩關扭力；
低電壓、過熱、緊急停止照舊立刻停。duckd 連不上、是舊版、匯流排借給調校模式中：分頁照實寫原因，不能開。
驗證層級：**單元測試**（假的 duckd，`tests/test_tracks_duckd.py`；duckd 側 `duckd/tests/test_tracks.py`）。**沒有在實機上跑過**。
這是手動按住開車，沒有用 BNO055 修正方向或角度；要走到指定角度用台架工具的閉迴路腳本（duckd 端的 IMU 回饋是 J 線 ADR-0027 的工作）。

### 履帶控制（全部在伺服器，`tracks.py`）

> **安全**：輪模式的舵機會照最後寫入的速度一直轉。控制台程式被強制結束、Pi 斷電或當機，而舵機電源還在時，**軟體停不了車**：放開就停、緊急停止都救不到這種情況。
> 所以 Pi 的 5 V 供電問題解決前**履帶不落地**，台架一律把車架空，手要放在能切斷舵機電源的實體開關上。
> 詳見 [duckd README「履帶驅動」](../duckd/README.md#履帶驅動拆腿版---tracks2026-12-11)與 ADR-0026 §2.9（J 線 #196，合併後才有）。
>
> **同一時間只有一個地方能讓車動**：控制台只有在借到匯流排（調校模式）時才能驅動履帶，這段時間 duckd 不持有匯流排、不驅動履帶；結束調校後還給 duckd，duckd 不會自己開動。

和 duckd 的履帶驅動（`duckd/tracks.py`，A 線）用同一套：
- 匯流排：控制台自己的 FeetechBus（pypot）上 A 線加的 `read_mode`、`read_drive_fast`、`write_speeds`，拿控制台的鎖，和頭頸的讀寫不交錯。不另外送封包。
- 斜坡與安全：`duck_tracks.drive.DifferentialDrive`、`duck_tracks.safety.SafetyMonitor`。

規則：
- 速度：前進後退（m/s）＋原地轉（rad/s）。上限讓使用者在 0.03／0.06／0.09／0.11 m/s 裡選（最高檔低於 `duck_tracks` 的 3400 steps/s）；原地轉上限＝速度上限÷（輪距/2）。
- 加速 0.5 m/s²、減速 1 m/s²、指令期限 0.5 s、安全門檻：都是 `duck_tracks` 的預設值（`DriveConfig()`、`safety.Limits()`），和 duckd 同一份，控制台不另寫數字；只有使用者選的速度上限會比預設低。每 0.05 s 讀一次位置、速度、電流，每 0.25 s 讀一次溫度、電壓、狀態、扭力（和 duckd 相同；2026-12-19 從 0.5 s 改快，匯流排多出的時間沒在實機量過）。
- **放開就停**：頁面按住方向鍵時每 0.15 秒送一次 `drive`；伺服器 0.5 秒沒收到，就照減速斜坡停下（瀏覽器斷線、關分頁也一樣）。放開按鈕、視窗失焦時，頁面會送 `drive_stop`。
- **緊急停止**（頂端按鈕、Esc，或頭頸過熱／低電壓自動觸發）：履帶照減速斜坡停下，停下後寫速度 0、關扭力；解除前不能再走。
- 安全門檻（`duck_tracks.safety`）：驅動舵機 60 °C 警告、65 °C 停；電壓低於 6.6 V 停（溫度、電壓要每 0.25 s 一次的讀值最近 3 筆有 2 筆過門檻才停，最久 0.5 s；單筆只警告並把離群事件寫進 log，2026-12-19 起）；電流超過 1.5 A 持續 1 秒（堵轉）停；連續 3 次讀不到停。寫速度失敗就直接關扭力。
- 出力：先檢查電壓溫度，再寫速度 0、開扭力，最後讀回確認。
- 連線時只讀模式和扭力，**不改模式、不寫 EEPROM**；不是輪模式就不讓用，頭頸照常可用（輪模式用 `python -m duck_tracks setup` 設定）。萬一連線時驅動舵機開著扭力，先寫速度 0 再關掉。
- 匯流排交接照 A 線的約定：duckd 借出前，履帶已經照斜坡停下、寫速度 0、關扭力；控制台「結束調校」前也一樣，先照斜坡停下、寫速度 0、關扭力、讀回，再還給 duckd。duckd 收回後不會自動開動。

### 試用與部署

```bash
cd nous_duck/assembly_viewer/pipeline && python -m viewer_pipeline && python -m viewer_pipeline.legless_cart
```

```bash
cd nous_duck/assembly_viewer/web && npm run build:console:tracks
```

```bash
cd nous_duck/robot/servo_console && python3 -m servo_console --mock --body-profile legless --bind 127.0.0.1 --port 8765 --html ../../assembly_viewer/dist/duck_console.html --html-legless ../../assembly_viewer/dist/duck_console_tracks.html --joints ../../assembly_viewer/dist/console_joints.json --config /tmp/duck_config.json --no-duckd-handoff
```

部署：`deploy_console.sh` 兩個頁面都裝，`duck_tracks` 也一起複製到 `~/duck/console/`。用哪一版看 Pi 上的 `~/duck/body_profile.json`，改了之後重啟 duckd 和 duck-console 就換，不用重新部署。

### 3D 模型的來源

- 履帶底盤：[`hardware/tracks/stl`](../../hardware/tracks/stl/) 的列印件，擺法在 `legless_assembly.json`。這個檔案由 `tracks_cad/viewer_export.py` 產生，CI 核對它和 CAD 程式一致，也核對 STL 套上矩陣後和 CAD 擺到車上的實體重合（每個頂點 < 0.01 mm）。
  - **2026-12-16 修正**：之前的矩陣漏了列印時翻面（`print_flip`）的那一下，**舵機蓋和驅動鏈輪在拆腿版頁面裡上下顛倒、內外對調**（使用者：「預覽頁 怪怪的 你仔細檢查」「兩個上蓋螺絲 怎會在外側 舵機上方？」整合線轉述）。從 12-11／12-12 開始就錯，舊測試只比外框，翻面後外框一樣，所以沒抓到。STL 本身、CAD 的圖和幾何測試都沒受影響。Pi 上已經部署的 `duck_console_tracks.html` 要重新建置、部署才會修好。履帶畫成沒有齒的跑道形，驅動舵機畫成方塊（示意）。
- pipeline 的 [`viewer_pipeline/legless_cart.py`](../../assembly_viewer/pipeline/viewer_pipeline/legless_cart.py)：
  - 用左邊髖 roll 轉軸把車對到鴨子上，再核對右邊轉軸的位置與兩邊的方向（差 0.000 mm）。
  - 輸出 `dist/build/legless_cart.json`／`.bin`。組裝檢視器本身不讀這兩個檔案。

### 還沒確定

- 控制台和 duckd 各有一個 `TrackDrive`（斜坡、門檻用同一套 duck_tracks）。A 線會在 #193 與這個 PR 合併後，把 duckd 的那份搬到 `servo_console/tracks.py` 共用，控制台改用它。

- 左右履帶的 ID 與安裝正負號讀這台車的校正檔 `~/duck/tracks_calibration.json`（和台架 CLI、duckd 同一份；`--tracks-calibration` 可指到別的檔）。沒有或讀不懂：履帶分頁顯示「方向未校正」，不出力、不開車。這台車的值（左 40 −1、右 41 +1）和速度單位是 2026-12-19 架空 T3 用台架 CLI 量的，見 [robot/tracks](../tracks/README.md#這台車的校正檔左右-id安裝正負號)。
- pypot 的輪模式方法（A 線）沒有在實機上跑過。

## 鴨子設定頁的腿部上下限（2026-12-01）

啟動時讀鴨子設定（`--settings-dir`，預設 `~/duck/settings`）「舵機」區的腿部上下限（`legs.limit.*`），和原本的範圍（robot.xml 往內縮 2°）取交集，**只能收緊**。範圍不包含站姿、或最小 ≥ 最大的那一軸不採用，原因回報給設定頁。讀不到設定就照原本的範圍。實際在用的值寫到 `~/duck/settings/applied/duck-console.json`，設定頁據此顯示「已生效」。改了要重啟 `duck-console`。頭部的範圍不受設定頁影響（設定頁的頭部上下限只給 duckd）。見 ADR-0019 補充（2026-12-01）。

## 和 duckd 交接匯流排、整合進設定頁（2026-12-03）

見 [ADR-0019 §2.9](../../docs/adr/ADR-0019-duck-settings-page.md)。

- 使用者開鴨子設定頁 `http://duck-pi4.local:8081/` 的「舵機控制台」分區（設定頁轉發到本機 8080）。從區網打開 8080 會導過去（`--redirect-port`），本機照舊拿到頁面。
- 「連線」改叫**進入調校模式**：先經 `/run/duckd/duckd.sock` 送 `lend_bus`，duckd 把頭放到休息姿勢、放鬆並放開匯流排，回報後控制台才連線。「釋放」改叫**結束調校**：放開（不改扭力）後送 `reclaim_bus`。程式在 [`servo_console/handoff.py`](servo_console/handoff.py)。
- 連不上 duckd、duckd 是舊版、或讓不出來：**不連線**，原因照實寫在頁面上方。要在 duckd 停掉時用控制台，在 Pi 上手動加 `--no-duckd-handoff` 啟動（不是服務的預設）。
- `--mock` 沒給 `--duckd-socket` 時不交接（開發用）。
- 驗證層級：單元測試（假的 duckd）、端到端與無頭瀏覽器（模擬匯流排＋模擬身體的 duckd）。**還沒有實機。**
