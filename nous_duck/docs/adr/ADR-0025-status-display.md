# ADR-0025：身上的狀態小螢幕（1.3 吋 I2C OLED）與 I2C 共用

- 狀態：**草案**（2026-12-04，狀態螢幕線）。螢幕**還沒買**；程式只驗證到單元測試與離線渲染的畫面圖（[驗證紀錄](../validation/status-display-2026-12-04.md)），**沒有接過實體螢幕、沒有在 Pi 上跑過**。
- 相關：[ADR-0008](ADR-0008-single-board-pi4.md) §2.3（腳位）、§2.4（單板隔離）；[ADR-0009](ADR-0009-duck-link-transport-and-command-bridge.md) §2.5（電壓）、GPIO 17 保留給緊急停止鈕；[ADR-0019](ADR-0019-duck-settings-page.md)（設定頁）；[ADR-0022](ADR-0022-walk-bus-handoff.md)（走路交接，步態 host 讀 IMU）；[ADR-0006](ADR-0006-privacy-settings.md)（隱私）；[BNO055 改用 i2c-gpio 的紀錄](../validation/bno055-i2c-2026-11-28.md)。
- 硬體文件：[`hardware/status_display/`](../../hardware/status_display/README.md)；程式：[`robot/status_display/`](../../robot/status_display/README.md)。

## 1. 背景

使用者 2026-12-04：「幫我找找有沒有小螢幕可以呈現系統狀態的？我想要輪播這些重要資訊，掛在鴨子身上」。整合線比較後建議 1.3 吋 I2C 單色 OLED，使用者選定「1.3 吋 OLED」。「這些重要資訊」接的是前一個需求：「顯示多一些系統資訊 例如 舵機電壓 ＰＩ溫度 這類的」（E 線正在把同一批資訊放到設定頁最上方）。

已知的限制（讀 repo 確認）：

| 項目 | 現況 | 出處 |
|---|---|---|
| SPI0 | 兩片 GC9A01 眼睛用滿（CE0、CE1；DC GPIO 5、RES GPIO 26、BLK GPIO 6） | `hardware/expression_mods/gc9a01_eyes.md` |
| `/dev/i2c-1`（GPIO 2／3，實體腳位 3／5） | 只接 BNO055（0x28）。**2026-11-28 起已經不是硬體 I2C**：改成 `dtoverlay=i2c-gpio,bus=1,i2c_gpio_sda=2,i2c_gpio_scl=3,i2c_gpio_delay_us=2`（軟體一位元一位元送），因為 BNO055 的 clock stretching 讓 Pi 硬體 I2C 讀錯 | `docs/validation/bno055-i2c-2026-11-28.md` |
| 誰讀 IMU | 只有走路時的步態 host（上游 `raw_imu.Imu` 開一條執行緒以 50 Hz 不停讀）。duckd 平常不讀 IMU（`capabilities.imu`＝unsupported）；校正與傾斜測試的工具（`tools/imu_calibrate_mounted.py`、`imu_tilt_check.py`）也會讀 | ADR-0022 §1、`duckd/core.py` |
| 已佔用的其他腳 | 23／24（原版眼燈，已不接）、25（投影燈）、12／13（天線 PWM）、22／27（足底開關）、18／19／21（上游 MAX98357A I2S）、**17（保留給緊急停止鈕，ADR-0009）** | ADR-0008 §2.3、ADR-0009 |
| 空著的腳 | 4（腳位 7）、16（腳位 36）、20（腳位 38）；14／15 是 UART、0／1 是 HAT EEPROM，不用 | 同上推得 |

i2c-gpio 的實測速度（同一份紀錄 §2）：讀 1 個位元組 0.36～0.38 ms、讀 8 個位元組 0.91～0.95 ms。用這兩點估「每一位元約 8.9 µs、每筆固定約 0.05 ms」（約 112 kbit/s），後面的時間都由此推算，算式在 `robot/status_display/tests/test_bus_budget.py`。

## 2. 決定

### 2.1 買什麼

**1.3 吋、128×64、I2C、4 pin、白色單色 OLED 模組**，驅動晶片 **SH1106**（1.3 吋最常見）或 SSD1306，兩種程式都支援。細節與採購注意見[硬體文件](../../hardware/status_display/README.md) §1。重點：

- 只買 **4 pin（VCC、GND、SCL、SDA）的 I2C 版**，不要 7 pin 的 SPI 版。**有些模組的 VCC 和 GND 順序是反的**（GND 在第一腳），接線前看清楚板子上的印字。
- 位址 0x3C（背面電阻可改 0x3D）。板子上要有 SDA、SCL 的上拉電阻（4.7 k～10 k）；§2.2 的分開接法要靠它。
- 3.3 V 供電（Pi 的 3.3 V 腳）。邏輯準位才會是 3.3 V，不會把 5 V 灌回 Pi 的 GPIO。

### 2.2 接哪一條 I2C：建議分開（使用者決定）

| | 接法 S：和 IMU 共用 `/dev/i2c-1` | 接法 I：另開一條軟體 I2C（**建議**） |
|---|---|---|
| 接線 | 和 BNO055 並在腳位 3／5（要分線） | SDA＝GPIO 20（腳位 38）、SCL＝GPIO 16（腳位 36）、GND 腳位 34、3.3 V 腳位 17 |
| `/boot/firmware/config.txt` | 不用改 | 加一行 `dtoverlay=i2c-gpio,bus=3,i2c_gpio_sda=20,i2c_gpio_scl=16,i2c_gpio_delay_us=2` → `/dev/i2c-3`；**要重開機**（使用者同意後才做） |
| 螢幕故障拖垮 IMU | **會**：螢幕線鬆、接觸不良或模組卡住把 SDA 拉低時，整條匯流排都不能用，走路時步態 host 讀不到 IMU（策略的觀測與跌倒判斷都靠它）。i2c-gpio 沒有自動解卡 | 不會：兩條線、兩組腳，互不影響 |
| 和 IMU 搶匯流排 | 會：同一時間只能一筆。螢幕每筆最多 32 個位元組（約 2.8 ms），IMU 那一筆最多晚約 2.8 ms | 不會 |
| 走路時的螢幕 | 一定要停（§2.3） | 先照樣停（保守），實機量過步態迴圈時序再決定要不要放寬 |
| 上拉 | Pi 板上 GPIO 2／3 有 1.8 k，模組的上拉並聯（約 1.3 k～1.5 k，3.3 V 下約 2.5 mA，可以） | 只有模組上的上拉（沒有要另加 `gpio=16,20=pu`，內部約 50 k） |
| CPU | i2c-gpio 傳輸時在核心裡忙等。兩種接法都一樣：每張畫面約 92 ms（§2.3），最多每 2 秒一張，約占一顆核心 4.6 %；畫面沒變就不送 | 同左 |

**建議接法 I**。理由：走路安全優先於螢幕；接法 S 的主要風險不是頻寬（§2.3 的規則已經讓兩者幾乎不碰面），而是**實體故障**（線鬆、模組卡住）會讓 IMU 一起掛掉，而這種故障程式擋不住。接法 I 的代價只是 config.txt 一行、重開一次、多兩條線。

程式兩種都支援（`--bus 1` 或 `--bus 3`）。**這個週末第一次試走時，不論哪一種，螢幕都先不要接上**：等試走結束、使用者同意改 config.txt 並重開機之後再接。

不選的做法：

- 硬體 I2C 的其他組（i2c3～i2c6）：預設腳位都和眼睛（GPIO 5～11）、天線（12／13）、足底（22）撞到；i2c0（GPIO 0／1）是 HAT EEPROM 的腳。
- SPI 版 OLED：SPI0 已用滿；SPI1 要 GPIO 16～21 中的 4～5 支，會撞到 I2S 的 18／19／21。

### 2.3 匯流排使用規則（兩種接法都適用）

| 規則 | 數字 | 為什麼 |
|---|---|---|
| 每筆傳輸最多 32 個資料位元組 | 一筆約 2.8 ms | luma.core 預設（自己管理匯流排時）一筆最多 4096 位元組，SSD1306 一整張畫面會變成 1 KB 的一筆、約 82 ms，IMU 要等這麼久。改成自己開 `smbus2.SMBus` 交給 luma（非自己管理模式）時 luma 每筆最多 32 位元組（`luma/core/interface/serial.py` 2.5.1）；我們的包裝再強制檢查一次 |
| 每筆之間至少空 2 ms | — | 讓同一條匯流排上別的程式有空檔 |
| 一張畫面 | SH1106：8 頁 ×（1 筆指令＋4 筆資料）約 92 ms；SSD1306（1 筆指令＋32 筆資料）約 89 ms | 同上算式 |
| 最多每 2 秒送一張，而且**畫面沒變就不送** | 平均每秒最多約 46 ms | 使用者的需求是「輪播」，不是即時儀表 |
| **走路時**（duckd `walk-status` 不是 idle／failed，或有步態 host、IMU 校正工具的程序在跑）：預設**熄屏**，只送一筆 2 位元組的「關顯示」指令，之後一筆都不送，直到走路結束 | — | 寧可保守（整合線、使用者的要求）。設定可以改成「只在交接狀態改變時送一張『走路中』畫面」；不提供「照常更新」，實機量過再說 |
| 螢幕沒回應（位址 NACK、逾時）：不重試同一張，退避 5 → 10 → 20 → 40 → 60 秒再試一次初始化；log 只在狀態改變時寫一行 | — | 螢幕沒接時不能一直敲匯流排、也不能一直報錯 |
| 不讀螢幕、不做匯流排解卡（不手動打 SCL 時脈） | — | 任何解卡動作都可能打斷同一條線上 IMU 的傳輸 |

偵測走路靠兩件事：每秒問一次 duckd 的 `walk-status`，再每秒掃一次 `/proc/*/cmdline` 找 `gait_host`、`v2_rl_walk`、IMU 校正與測試工具（不經 duckd 手動跑上游走路程式時也停）。正常流程裡，duckd 的「準備」階段（頭以限速回正）與步態 host 載入上游、`turn_on()` 的那幾秒都在 IMU 開始讀之前，所以螢幕最晚在一秒內停下，不會跟 IMU 重疊；就算重疊，也只是正在送的那張畫面（每筆 ≤ 2.8 ms）。

### 2.4 畫面

- 字型：**GNU Unifont 17.0.05** 的 16 px 點陣字（SIL OFL 1.1），只取畫面用得到的字（223 字，含 95 個 ASCII）存成文字檔進 repo，Pi 上不用裝中文字型。
- 字的大小：1.3 吋 128×64 的顯示區約 29.4 × 14.7 mm，一個像素約 0.23 mm；16 px 的字高約 3.7 mm，在一臂距離（約 60 cm）約 21 角分（`test_bus_budget.py` 算）。一行最多 8 個中文字或 16 個英數字；**一頁 4 行**：標題＋3 行內容。
- 輪播 4 頁（每頁停留預設 8 秒）：

| 頁 | 內容 |
|---|---|
| 電源 | 舵機電壓（duckd 讀的 14 顆中位數）、Pi 供電（`get_throttled`：正常／現在電壓不足／開機後發生過）、沒有讀值時的原因 |
| 溫度 | Pi CPU 溫度、最熱的舵機、Pi 是否降頻 |
| 連線 | Wi-Fi 訊號（dBm）、IP（可關，§2.6）、Nous 有沒有連上 |
| 狀態 | 對話狀態（待機、聆聽中…，只顯示狀態名稱）、頭（出力中／停放／休息…）、走路、故障數 |

- **插播**：有下列任一項時，畫面換成「注意」頁並停在那裡，直到狀況解除（解除後回到輪播）：

| 狀況 | 門檻 | 門檻出處 |
|---|---|---|
| duckd 回報的故障（舵機通訊失敗、過熱、低電壓、緊急停止中、跌倒） | duckd 的 `faults`／`mode` | `duckd/core.py` |
| 舵機電壓低 | < 6.6 V 提醒、< 6.0 V 危險 | `duckd/limits.py` VOLT_REFUSE_V、`servo_console/controller.py` VOLT_STOP_V |
| 舵機溫度高 | ≥ 55 °C 提醒、≥ 65 °C 危險 | `duckd/limits.py` TEMP_REFUSE_C、`servo_console/controller.py` TEMP_STOP_C |
| Pi 溫度 | ≥ 80 °C 提醒、≥ 85 °C 危險 | Pi 4 韌體降頻點 |
| Pi 供電 | `get_throttled` 的「現在」位元（電壓不足、降頻） | Raspberry Pi 韌體 |

  這套門檻和 E 線設定頁「系統資訊」用的相同（E 線的 `duck_settings/sysinfo.py`，未合併）；兩邊各自有測試去讀原始檔核對，等 E 線合併後改成直接匯入同一份（§4）。

### 2.5 誠實

- 資料**只**從 duckd 的本機狀態（`/run/duckd/duckd.sock` 的 `status`、`walk-status`）與 Pi 系統（`/sys`、`/proc`、`vcgencmd`）讀。**不開舵機匯流排、不叫 duckd 接手、不為了顯示讓舵機出力**。
- duckd 沒有接手匯流排時（頭放鬆、借給控制台、走路中）讀不到舵機電壓與溫度：畫面寫「沒有讀值」加上簡短原因，**不顯示舊數字**。duckd 連不上時寫「duckd 連不上」。
- 每一個值每 2 秒重新讀一次；讀不到就是讀不到，不沿用上一次的。

### 2.6 隱私

- 不顯示對話文字、人名、地點名稱、鏡頭或麥克風的任何內容。對話只顯示狀態名稱（和眼睛表情透露的程度相同）。
- 畫面上所有的字都來自程式裡固定的字表與數字、IP；字表外的字畫不出來，測試會檢查每個可能出現的字串。
- IP 位址會顯示在螢幕上，設定可以關（`status_display.show_ip`）。

### 2.7 烙印

OLED 長時間顯示同一個畫面會烙印：

- 每 60 秒整個畫面左右位移 1 px，在 −2～+2 px 之間來回（畫面左右各留 4 px 邊，所以不會切到字）。上下沒有空間（4 行 × 16 px＝64 px），不位移。
- 輪播本身讓每個位置的內容一直在換；亮度預設 40 %。
- 夜間（預設 23:00～07:00）熄屏；閒置（預設 15 分鐘沒有對話、沒有插播、沒有連線或走路狀態改變）熄屏。
- 插播一定會亮（夜間用最暗）：低電壓、過熱半夜也要看得到。這一點使用者可以改（§5）。

### 2.8 設定（設定頁新的「狀態螢幕」區）

| key | 預設 | 範圍 |
|---|---|---|
| `status_display.enabled` | 開 | 開／關（關＝熄屏、不送任何畫面） |
| `status_display.brightness` | 40 % | 5～100 % |
| `status_display.dwell_s` | 8 秒 | 3～30 秒 |
| `status_display.night_mode` | 熄屏 | 熄屏／最暗／照常 |
| `status_display.night_start`、`night_end` | 23:00、07:00 | HH:MM |
| `status_display.idle_off_min` | 15 分鐘 | 0～240（0＝不熄） |
| `status_display.show_ip` | 開 | 開／關 |
| `status_display.while_moving` | 熄屏 | 熄屏／送一張「走路中」 |

接哪條匯流排、位址、晶片、畫面要不要轉 180°，是安裝時決定的硬體參數，寫在 systemd 服務的命令列（`--bus`、`--address`、`--driver`、`--rotate`），不放設定頁。

### 2.9 程式

- 獨立的 systemd 服務 **`duck-status-display`**，自己的 venv（`~/duck/status-display-venv`，和 duckd 同一個 Python 3.11）與鎖版本的 `requirements.txt`（luma.oled、luma.core、Pillow、smbus2、cbor2）。
- 讀設定用 `duck_settings.reader`（設定頁的模組，只用標準函式庫）；設定讀不到就用內建預設（和 schema 相同，測試核對）。
- **渲染和硬體輸出分開**：`render.py` 把一頁變成 128×64 的單色圖（Pillow），不碰硬體；`output.py` 才開 I2C。單元測試與離線產生的畫面圖都只用前者。
- 服務：`User`＝Pi 使用者（才連得到 duckd 的 socket），`DevicePolicy=closed` 只開 `/dev/i2c-N` 與 `/dev/vchiq`，`ProtectSystem=strict`、只能寫 `~/duck/settings/applied/`；`Nice=10`、`CPUQuota=15%`。部署腳本**不啟動、不 enable**，要使用者同意。
- 螢幕沒接：服務照常跑，每 5～60 秒安靜地試一次；設定頁的「系統狀態」會看到「狀態螢幕沒有回應」。

### 2.10 外殼

依 Bambu Lab X1C 設計（`hardware/status_display/`）。**掛在哪裡由使用者決定**（§5）；尺寸在買到實物、量過之前都是「依常見模組尺寸的估計」。

## 3. 理由

- 1.3 吋 OLED：使用者選的。單色、自發光、128×64，一臂距離看得到 3～4 行字；I2C 只要 4 條線，不需要再找 SPI。
- 用 luma.oled：兩種晶片的初始化與畫面送法都有人維護，不自己寫驅動；只把匯流排換成我們自己開的 `smbus2.SMBus`（luma 就改用 32 位元組一筆），外面再包一層檢查每筆長度與間隔。
- 走路時熄屏：螢幕不是安全功能；任何會讓 IMU 晚讀的東西，在第一次試走前都先拿掉。

## 4. 後果

- 多一個服務、一個 venv。不 enable 的話開機不會跑。
- E 線的 `sysinfo.py` 合併後，這個服務改成匯入它（同一份 Pi 讀值與門檻），刪掉自己的那一份；在那之前兩份由各自的測試核對同樣的原始檔。
- 設定頁的 `status.SERVICES` 加 `duck-status-display`，「已生效」才看得到。
- 驗證層級：**單元測試＋離線渲染**。實機要等螢幕到貨：接線、`i2cdetect`（會對匯流排發探測，要先問）、測試畫面、走路時熄屏的實測。

## 5. 待決（使用者）

1. **掛在哪裡**：背上、側面或胸前（各自的線長與影響見硬體文件 §4）。
2. **接法 S 或 I**（§2.2）。建議 I；要改 config.txt、重開機，試走之後再做。
3. 插播在夜間要不要亮（預設亮，最暗）。
4. IP 預設要不要顯示（預設顯示）。
