# ③ 機上程式（robot）

狀態：**大部分規劃中**。已有 [`servo_console/`](servo_console/README.md)（舵機控制台）與 [`behaviors/look_at.py`](behaviors/look_at.py)（V3「說話時看著對方」的控制器，2026-11-16，單元測試＋模擬，未實機）。目標平台：**Raspberry Pi 4 單板**（2026-11-22 決定，見 [ADR-0008](../docs/adr/ADR-0008-single-board-pi4.md)；取代 [ADR-0005](../docs/adr/ADR-0005-compute-and-sensor-upgrade.md) 的 Pi Zero 2 W＋Pi 4 雙板）。上游 runtime 已能裝在 Pi 4（[`deploy/pi4/setup_runtime.sh`](deploy/pi4/setup_runtime.sh)，[驗證](../docs/validation/pi4-runtime-2026-11-22.md)），還沒接周邊跑步態。語言：Python。

## 職責

在鴨子上執行，負責步態、動作與安全；透過 duck-link 接收 Nous 的意圖、回報狀態與事件。即時控制迴圈留在本機。

## 子目錄

| 路徑 | 職責 | 狀態 |
|---|---|---|
| `nous_link/` | duck-link 端點：收發訊息、依 `../protocol/schemas` 驗證、心跳、ack | 規劃中 |
| `behaviors/` | 把意圖轉成上游 runtime 的 7 維指令向量；預錄動作（點頭、搖頭）、天線、表情；坐在充電座上的 `docked` 狀態（腿保持站姿、頭頸平滑軌跡，[ADR-0018](../docs/adr/ADR-0018-docked-interaction.md)） | 規劃中 |
| `behaviors/look_at.py` | 說話時看著對方：人臉位置（只有位置，不含影像與身分）＋說話者方向 → 頭部 4 維指令與轉身角速度。**在感知服務執行**（需要影像結果；ADR-0008 單板下仍和步態＋安全服務分開），輸出送步態＋安全服務，由 safety 再夾限 | 控制器完成；單元測試＋[模擬](../docs/validation/look-at-sim-2026-11-16.md)，未實機；人臉偵測器與兩個服務之間的介面未做 |
| `safety/` | **最後一道關卡**：速度與角度上限、指令 TTL（deadman）、跌倒、過熱、低電壓、斷線處理、緊急停止；坐在充電座上的頭頸範圍夾限與觸點監控（ADR-0018） | 規劃中 |
| [`eyes/`](eyes/README.md) | （感知板）眼睛渲染：25 個表情、狀態環（實際鏡頭狀態）、過場與眨眼；表情與音效設計見 [`docs/eye_expressions.md`](../docs/eye_expressions.md) | **可用（單元測試＋預覽圖）**；SPI 驅動未寫、未實機 |
| [`projector/`](projector/README.md) | 把畫面投影在地面上：大字卡片、單張圖片、測試圖、方向與梯形修正、HDMI 與電源的介面（[ADR-0040](../docs/adr/ADR-0040-floor-projector.md)） | **單元測試＋預覽圖**；還沒接進 duckd、沒有上 Pi、電源開關未寫 |
| `config/` | 鴨子設定（對應上游 `example_config.json` 的 `expression_features`、`joints_offsets`）、safety 上限 | 規劃中 |
| `deploy/` | 安裝與部署：pip 從 git 安裝上游 runtime 並鎖 commit、systemd 服務；[`deploy/pi4/`](deploy/pi4/README.md) Pi 4 的 SD 卡燒錄、首次開機、開機後檢查、上游 runtime 安裝 | 規劃中；`pi4/` 燒錄與 runtime 安裝實機通過（[開機](../docs/validation/pi4-firstboot-2026-11-22.md)、[runtime](../docs/validation/pi4-runtime-2026-11-22.md)）；systemd 服務未做 |
| `navigation/` | （感知板）定位融合（VIO＋AprilTag，**不用步數**）、拓撲與柵格路徑規劃、避障、回充對位（[ADR-0002](../docs/adr/ADR-0002-indoor-localization-and-navigation.md)、[ADR-0004](../docs/adr/ADR-0004-docking-and-charging.md)）；跟隨任務與原地等待（[ADR-0007](../docs/adr/ADR-0007-follow-me-and-wait-here.md)） | 規劃中 |
| `perception/` | （感知板）雙目擷取、深度、AprilTag 偵測、人臉偵測與特徵（[ADR-0003](../docs/adr/ADR-0003-mobile-terminal-wake-and-find.md)） | 規劃中 |
| `audio/` | （感知板）喚醒詞（sherpa-onnx KWS）、聲源方向、語音串流、喇叭（ADR-0003）；變聲輸出 `duck_voice`、本機音效 `duck_raw`、播放閘門與音量上限（[ADR-0010](../docs/adr/ADR-0010-duck-voice.md)） | 規劃中 |
| [`servo_console/`](servo_console/README.md) | **舵機控制台**：Pi 4 上的網頁工具，控制 14 顆舵機、即時 3D 姿勢、姿勢與偏移、感測器、緊急停止（本機開發工具，不經過 Nous） | 第一版可用（[驗證](../docs/validation/servo-console-2026-11-25.md)：單元測試、模擬、實機只動頭部） |
| [`tracks/`](tracks/README.md) | **履帶控制程式** `duck_tracks`（2026-12-07）：STS3215 輪模式（ID 40／41）、差速運動學、減速度斜坡、deadman、溫度／電壓／電流保護、里程、台架 CLI 與模擬匯流排；給[履帶測試車](../hardware/tracks/cad/README.md)用。不經過 duckd、不碰腿的舵機 | 單元測試＋模擬匯流排（83 項）；**沒有上實機**，速度單位與方向待 `calibrate` 核對 |
| `tests/` | 單元測試（safety 規則、意圖轉換、schema 驗證）；不需要硬體的部分可在雲端跑 | `test_look_at.py`（15 項）；其他規劃中 |
| [`settings/`](settings/README.md) | **鴨子設定**（2026-11-26）：設定的單一來源（schema、預設值、範圍）、設定網頁（手機可用，埠 8081）、給 duckd 與 duck-doa 讀設定的介面（[ADR-0019](../docs/adr/ADR-0019-duck-settings-page.md)）。本機工具，不經過 Nous；碰不到舵機 | 單元測試、對模擬服務端到端、無頭瀏覽器；設定頁在 Pi 上經區網驗證（[驗證](../docs/validation/settings-2026-11-26.md)）；duckd／duck-doa 已用新版部署但沒有啟動過，沒有設定在實機上生效過 |
| [`duckd/`](duckd/README.md) | **鴨子端常駐程式**（2026-11-25）：`nous_link`、`behaviors`、`safety` 的第一版實作都在這裡（duck-link client、安全仲裁、頭部後端、動作庫、presence、眼睛輸出、步態 host 載入） | 單元測試、通道端到端（模擬身體）；實機頭部未測（[驗證](../docs/validation/duckd-2026-11-25.md)） |

2026-11-25 起，`navigation/`（[README](navigation/README.md)）、`perception/`（[README](perception/README.md)）、`audio/`（[README](audio/README.md)）已有第一版程式，層級是模擬或合成資料；上表這三列的「規劃中」描述以各自的 README 為準。

全部在同一片 Pi 4 執行（ADR-0008）。`nous_link/`、`behaviors/`、`safety/` 和上游步態是一組服務，`navigation/`、`perception/`、`audio/` 是另一組；safety 要與感知工作隔離（CPU 核心、優先權、記憶體上限，ADR-0008 §2.4）。

## 輸入輸出

- 輸入：duck-link command（來自 Nous）、本機手把、IMU、足底開關、舵機回讀（電壓、溫度、位置）。
- 輸出：給上游 runtime 的指令；duck-link 的 ack、state、event。

## 依賴

- [apirrone/Open_Duck_Mini_Runtime](https://github.com/apirrone/Open_Duck_Mini_Runtime)（`v2`），以 `pip install git+https://github.com/apirrone/Open_Duck_Mini_Runtime@<commit>` 安裝並**鎖定 commit**，暫時不 fork。2026-11-12 查閱時 `v2` 的最新 commit 是 `376de65`，尚未決定要鎖哪一個。
- 上游 runtime 的指令來源是 `XBoxController.get_last_command()`（7 維：lin_vel_x、lin_vel_y、ang_vel、neck_pitch、head_pitch、head_yaw、head_roll）。規劃以相同介面的指令來源包裝接入，不改 runtime；做不到時先寫 ADR。

## 安全原則

- safety 判斷全部在本機，不依賴 Nous 或網路。
- Nous 不能關閉 safety、不能寫入舵機 ID／offset、不能關扭力或關機（見 ADR-0001 §4）。
- 斷線或 TTL 逾時：停止步態、站好，不自動恢復斷線前的動作。
- 任何上限與門檻數值都要有模擬或實機依據，寫進 `../docs/validation/`。

## 測試

```bash
pip install -r nous_duck/robot/requirements-dev.txt
python -m pytest nous_duck/robot/tests -v
```

## 驗證

只在雲端通過單元測試的能力，不能宣稱實機可用；實機驗證紀錄放 `../docs/validation/`。
