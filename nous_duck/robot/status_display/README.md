# 狀態小螢幕（duck-status-display）

鴨子身上那片 1.3 吋 128×64 I2C OLED 的輪播服務（[ADR-0025](../../docs/adr/ADR-0025-status-display.md)）。硬體選型、接線、外殼見 [`hardware/status_display/`](../../hardware/status_display/README.md)。

- 目前狀態：**程式完成、單元測試與離線畫面圖通過；螢幕還沒買，沒有接過實體螢幕、沒有部署到 Pi**。
- 驗證紀錄：[`docs/validation/status-display-2026-12-04.md`](../../docs/validation/status-display-2026-12-04.md)

## 畫面

![各種狀況下的畫面（fixture 假資料）](images/pages.png)

（`python -m duck_status_display --sheet images/pages.png` 產生；**畫面裡的數字都是 fixture 假資料**，IP 用文件專用的 192.0.2.x。實際螢幕是白字黑底，128×64，這張圖放大 2 倍。）

| 頁 | 內容 |
|---|---|
| 1 電源 | 舵機電壓（duckd 讀的 14 顆中位數＋等級）；沒有讀值時寫原因；Pi 供電（`get_throttled` 的電壓位元） |
| 2 溫度 | Pi CPU、最熱的舵機、Pi 是否降頻 |
| 3 連線 | Wi-Fi 訊號（dBm）、IP（可關）、Nous 有沒有連上 |
| 4 狀態 | 對話狀態名稱、頭（出力中／停放／放下中／休息／沒出力）、走路（ADR-0022 的交接狀態） |
| 插播 | 「注意」（提醒）或「危險」：duckd 的故障、舵機電壓 < 6.6／6.0 V、舵機 ≥ 55／65 °C、Pi ≥ 80／85 °C、Pi 現在電壓不足或降頻。停在這一頁直到解除 |
| 走路中 | 預設**熄屏**（只送一筆「關顯示」）；設定可以改成交接開始時送一張「走路中」畫面 |

一頁 4 行（標題＋3 行），16 px 點陣字（GNU Unifont 子集，SIL OFL 1.1，[`font/`](duck_status_display/font/)）。字表在 [`texts.py`](duck_status_display/texts.py)：螢幕上只會出現這些字串和數字、IP；不顯示對話文字、人名、鏡頭或麥克風的內容。

## 規則（摘要，完整的在 ADR-0025）

- **只讀**：資料只從 duckd 的本機狀態（`status`、`walk-status`）與 Pi 的 `/sys`、`/proc`、`vcgencmd` 讀。不開舵機匯流排、不叫 duckd 接手、不為了顯示讓舵機出力。
- **沒有讀值就寫「沒有讀值」**加原因（頭沒出力、借給控制台、走路交接中、duckd 連不上…），不顯示舊數字。
- **I2C**：每筆最多 32 個資料位元組（約 2.8 ms），每筆之間至少空 2 ms；最多每 2 秒一張、畫面沒變不送；**走路與交接期間一筆都不送**（偵測：duckd `walk-status`、匯流排借給步態 host、`/proc` 裡有步態 host 或 IMU 工具）。
- **螢幕沒接**：退避 5 → 10 → 20 → 40 → 60 秒才再探測一次（只送位址），log 只在狀態改變時寫一行；設定頁「系統狀態」看得到原因。
- **防烙印**：每 60 秒左右位移 1 px（−2～+2）、輪播、亮度預設 40 %、夜間（23:00～07:00）熄屏、閒置 15 分鐘熄屏；異常夜間也會亮（最暗）。

## 設定（設定頁「狀態螢幕」區）

`status_display.enabled`、`brightness`（5～100 %）、`dwell_s`（3～30 秒）、`night_mode`（熄屏／最暗／照常）、`night_start`、`night_end`、`idle_off_min`（0～240，0＝不熄）、`show_ip`、`while_moving`（熄屏／送一張「走路中」）。都是即時生效（每秒檢查設定檔）。

匯流排、位址、晶片、畫面轉向是安裝參數，寫在服務的命令列：`--bus`、`--address`、`--driver sh1106|ssd1306`、`--rotate 0|180`。

## 程式結構

| 檔案 | 做什麼 | 碰硬體？ |
|---|---|---|
| `sources.py` | 讀 duckd 本機狀態、Pi 溫度／供電／Wi-Fi／IP、掃 `/proc` 找會讀 IMU 的程式 | 不碰（只連 duckd 的 socket） |
| `model.py` | 讀值 → 每一頁的字、插播；門檻 | 不碰 |
| `scheduler.py` | 這一刻要熄屏還是畫哪一頁、多亮 | 不碰 |
| `render.py`、`glyphs.py` | 畫成 128×64 單色圖（Pillow） | 不碰 |
| `output.py` | luma.oled＋我們自己開的 `smbus2.SMBus`（`PacedBus` 限制每筆長度與間隔）；沒接時退避 | **只有這裡** |
| `settings_in.py` | 讀鴨子設定、回報給設定頁 | 不碰 |
| `offline.py`、`fixtures.py` | 離線畫面圖、測試用的假資料（fixture） | 不碰 |

## 執行

```bash
cd nous_duck/robot/status_display
pip install -r requirements-dev.txt
python -m pytest tests -v                                  # 單元測試（假匯流排＋真的 luma.oled）
python -m duck_status_display --sheet images/pages.png     # 重新產生 README 的畫面圖（改了畫面要跑，測試會比對）
python -m duck_status_display --render-dir /tmp/pages      # 一頁一個 PNG
```

Pi 上（**要使用者同意**；部署腳本不啟動、不 enable、不改 config.txt）：

```bash
bash nous_duck/robot/deploy/pi4/deploy_status_display.sh --bus 3
```

裝好後先看測試畫面（畫外框 10 秒；四邊都看得到＝晶片選對，左或右少一條、整個偏 2 px＝換 `--driver`）：

```bash
ssh duck-pi4 '~/duck/status-display-venv/bin/python -m duck_status_display --bus 3 --test-pattern'
```

## 還沒做

- 實機：接上螢幕、測試畫面、走路時熄屏與交接時的 I2C 實測（邏輯分析儀或 IMU 讀取時間）、實際看字的大小與亮度。
- 和 E 線設定頁「系統資訊」（`duck_settings/sysinfo.py`，未合併）共用同一份 Pi 讀值與門檻：那邊合併後改成匯入它（ADR-0025 §4）。
- 字表改了要用 `tools/make_glyphs.py` 重新產生字型子集（需要下載 Unifont 的 `.hex`；網址與 SHA-256 在腳本開頭）。
