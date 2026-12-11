# 架構決策紀錄（ADR）

重要的架構決定都寫成 ADR，編號遞增，不重用。狀態：草案（Proposed）→ 採用（Accepted）→ 被取代（Superseded by ADR-xxxx）。

| 編號 | 標題 | 狀態 | 日期 |
|---|---|---|---|
| [ADR-0001](ADR-0001-duck-role-in-nous.md) | 鴨子在 Nous 中的角色＝身體 adapter 加終端（§7 依 R-001 修訂） | 草案 | 2026-11-12 |
| [ADR-0002](ADR-0002-indoor-localization-and-navigation.md) | 室內定位與導航（AprilTag＋視覺慣性里程計，不用步數；沒開燈時紅外線補光） | 草案 | 2026-11-12 |
| [ADR-0003](ADR-0003-mobile-terminal-wake-and-find.md) | 行動終端、喚醒詞與找人（喚醒詞預設「Hey 鴨子」、可以改） | 部分採用 | 2026-11-12 |
| [ADR-0004](ADR-0004-docking-and-charging.md) | 充電座與自動回充（背後觸點） | 部分採用 | 2026-11-12 |
| [ADR-0005](ADR-0005-compute-and-sensor-upgrade.md) | 運算與感測硬體升級（AR0144 裝頭上、標準版 XVF3800 麥克風裝頭上、1.28 吋眼睛螢幕；雙板部分被 ADR-0008 取代） | 部分採用 | 2026-11-12 |
| [ADR-0006](ADR-0006-privacy-settings.md) | 可開關的隱私設定（預設值已同意；鏡頭提示改用眼睛螢幕，2026-11-17） | 部分採用 | 2026-11-12 |
| [ADR-0007](ADR-0007-follow-me-and-wait-here.md) | 跟著我來與在這等我（跟隨任務、本機停止句、原地等待） | 草案 | 2026-11-19 |
| [ADR-0008](ADR-0008-single-board-pi4.md) | 單板 Pi 4，取代 Pi Zero 2 W（Pi 4 裝機身、Python 3.11 跑上游 runtime、5 V 電源要重選；試用期，達不到門檻拆回雙板） | 採用（試用期） | 2026-11-22 |
| [ADR-0009](ADR-0009-duck-link-transport-and-command-bridge.md) | duck-link 傳輸（SSH 通道＋WebSocket）與鴨子端指令橋接（緊急停止、暫停時讀電壓） | 部分採用（§2.7 室內上限的步態 host 部分由 ADR-0022 §2.4 補充，2026-12-04） | 2026-11-13 |
| [ADR-0010](ADR-0010-duck-voice.md) | 鴨子的語音（Nous 的聲音加變聲、本機音效、回音消除、喇叭） | 部分採用 | 2026-11-15（2026-11-26 依 ADR-0008 與標準版 XVF3800 修訂） |
| [ADR-0011](ADR-0011-duck-memory.md) | 鴨子的記憶系統（沿用 Nous 記憶層，不另做 Hermes 式記憶；鴨子只補身體、空間、任務記憶；可以在鴨子旁邊說「記住」） | 採用 | 2026-11-26 |
| [ADR-0012](ADR-0012-low-battery-return-interaction.md) | 低電量時的回家互動與「直接回家」的條件（L0～L4 電量等級；L1、L2 由 Nous 商量，L3 起鴨子本機直接回家） | 部分採用 | 2026-11-26（同日決定夜間、斷線、只用電壓） |
| [ADR-0013](ADR-0013-camera-always-on-and-home-monitoring.md) | 鏡頭常開與家庭監控（C：只回報文字事件）、夜間紅外線、渲染程式故障保護 | 部分採用 | 2026-11-18 |
| [ADR-0014](ADR-0014-duckd-head-direct-and-single-process.md) | duckd 第一版：頭部直控、單一程序、本機控制介面 | 草案 | 2026-11-25 |
| [ADR-0015](ADR-0015-gesture-library.md) | 動作庫：先用現有步態策略編排具名動作，動態動作另開訓練批次（原 PR #13） | 草案 | 2026-11-15 |
| [ADR-0016](ADR-0016-navigation-core-and-sim-findings.md) | 導航核心的作法，以及模擬對既有 ADR 的回饋（起步門檻、速度為 0 不踏步、走路時頭回正） | 草案 | 2026-11-25 |
| [ADR-0017](ADR-0017-audio-playback-path-v1.md) | 音訊播放路徑第一版：直接寫 ALSA，暫不裝 PipeWire | 草案 | 2026-11-25 |
| [ADR-0018](ADR-0018-docked-interaction.md) | 在充電座上的動作：充電時照樣對話與互動（腿保持站姿、坐在座上頸部不能後仰、天線只往前擺、眼睛照眼睛設計、觸點監控、邊充邊用）；開發時編為 ADR-0009，因 v2 已有而改號 | 草案 | 2026-11-26 |
| [ADR-0019](ADR-0019-duck-settings-page.md) | 鴨子設定網頁與設定的單一來源（schema、偏好與量測值分開、服務即時讀取、這一頁只能收緊隱私、安全項目不上頁面）。ADR-0018 由 PR #37 使用 | 草案 | 2026-11-26 |
| [ADR-0020](ADR-0020-crouch-and-stand.md) | 原地蹲低（第一版「坐下」）與起立：開迴路關鍵影格放在 duckd、腿另外接手、收手停在原地不放鬆、控制迴圈晚了時間軸跟著停（依據只有模擬） | 草案 | 2026-11-28 |
| [ADR-0021](ADR-0021-voice-settings.md) | 用說的改設定與叫表情：每項設定與表情旁的語音辨識詞、方向規則（隱私只能收緊、上限只能調小、會動或用麥克風的只能關、量測值不能改）、`settings_change`／`settings_get` 與回讀（取代提案 e-settings-over-duck-link） | 草案 | 2026-12-04 |
| [ADR-0022](ADR-0022-walk-bus-handoff.md) | 走路時 duckd 與步態 host 交接舵機匯流排：同一時間一個程式握匯流排、頭回正後放開（扭力保持）、雙向 0.5 s 租約、結束／當掉／卡住／跌倒時收回並重新接手、指令來源可換（按鈕或手把未定） | 草案（單元測試，實機未驗） | 2026-12-04 |
| [ADR-0023](ADR-0023-speech-emotion-eyes.md) | 說話時眼睛跟著那句話的情緒換表情：AIOS 頁面依逐字稿逐句判斷（關鍵詞規則）、照估計的時間點送 `express until: speech_end`；鴨子說完回到對話狀態的表情；有時限的表情不再被開口蓋掉 | 草案（單元測試＋離線渲染，實機未驗） | 2026-12-04 |
| [ADR-0024](ADR-0024-expression-sounds.md) | 表情音效：換到有音效的表情時由 `duck-voice` 播短音效（沿用 D5 合成的 21 個音效）；只有 Nous 刻意叫的表情才提示、說話情緒與 presence 換的不播、對話中一律不播；總開關預設關、音量、夜間時段不播；設定頁可在瀏覽器或鴨子喇叭試聽；協定這一版不改 | 草案（單元測試＋離線音檔，實機未驗） | 2026-12-04 |
| [ADR-0026](ADR-0026-tracks-legless-main-locomotion.md) | 移動以履帶底盤為主（拆腿版），雙足降為副線：拆掉髖 pitch 以下、骨盆架鎖髖 roll 舵盤、拆下來的 2 顆腿部舵機改 ID 40／41 當驅動；髖 10、11、20、21 關扭力；duckd 機體設定 `legless` 與履帶驅動後端（A 線 #190、#193），`vy` 一律拒絕；給 Nous 的 `walk` 台架驗證後由使用者決定開放；輪模式在控制端消失時會一直轉，所以 Pi 5 V 解決前不落地、要有實體切電開關；換回雙足的步驟。ADR-0025 由還沒合併的 PR #152 使用 | 草案（使用者 2026-12-11 決定方向；未列印、未實機） | 2026-12-11 |

編號說明：本序列只屬於本 repo 的 `nous_duck/docs/adr/`，與 AIOS repo 的 `docs/adr/`（ADR-0001 本機家人辨識等）是不同的序列。

## 範本

```markdown
# ADR-NNNN：標題

- 狀態：草案（Proposed）
- 日期：YYYY-MM-DD
- 相關：

## 1. 背景
## 2. 決定
## 3. 理由
## 4. 後果
## 5. 待決
```
