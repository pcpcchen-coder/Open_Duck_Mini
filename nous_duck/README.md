> [繁體中文](README.md) | [English](README.en.md)

# Nous Duck

這裡是一隻原版 100% 尺寸的 [Open Duck Mini v2](../README.md)，加上語音對話、會變表情的眼睛和履帶底盤，並接上 [Nous（AIOS）](https://github.com/pcpcchen-coder/AIOS)：**Nous 是大腦，鴨子是身體。**

這個 repo 是 [apirrone/Open_Duck_Mini](https://github.com/apirrone/Open_Duck_Mini) 的 fork。我們自己的開發全部放在 `nous_duck/`，上游檔案一律不改（規則見根目錄 [`CLAUDE.md`](../CLAUDE.md)）。只想做原版鴨子的話，看[上游的 README](../README.md) 就夠了。

<img src="hardware/tracks/images/legless_with_duck.png" alt="鴨子的上半身坐在拆腿版履帶底盤上（CAD 算圖）" width="560">

*拆腿版履帶底盤的 CAD 算圖，不是照片。半透明的是上游原版的上半身。*

## 比原版多做了什麼

**驗證層級的意思**

| 層級 | 意思 |
|---|---|
| 實機 | 在真的鴨子（或它的 Pi 4）上跑過，有紀錄可查。次數大多很少，不代表穩定 |
| 模擬 | 只在 MuJoCo 或我們自己的模擬裡跑過 |
| 單元測試 | 只有程式測試，有些加上無頭瀏覽器檢查畫面 |
| 設計 | 有圖或 CAD，還沒做出來 |

### 移動

| 項目 | 現況 | 驗證層級 |
|---|---|---|
| **履帶底盤（拆腿版）** | 拆掉兩條腿，上半身坐在兩條 TPU 履帶上，沿用兩顆腿部 STS3215 當驅動。2026-12-11 起是移動的主線。原地轉時履帶會打滑，所以航向用 BNO055 的陀螺儀回饋。最高約 0.12 m/s，**沒有防撞**。[說明](hardware/tracks/README.md)、[ADR-0026](docs/adr/ADR-0026-tracks-legless-main-locomotion.md)、[ADR-0027](docs/adr/ADR-0027-tracks-heading-feedback.md) | **實機**：左右各原地轉兩圈，目視回到原位（實驗腳本，各一次）；用機上主程式左轉 90° 一次；直線 3 m 三趟。傾斜與低電壓自動停車只有單元測試 |
| 用說的短距離移動 | 例如「往前 10 公分」，途中喊「鴨子，停」會停。[ADR-0034](docs/adr/ADR-0034-voice-control-head-and-tracks.md) | **實機**：前進 5 趟、右轉 1 趟（[紀錄](docs/validation/voice-move-first-2026-12-25.md)）。後退、左轉還沒試 |
| 家中導航 | 用事先建好的地圖規劃路線。[說明](robot/navigation/README.md)、[ADR-0028](docs/adr/ADR-0028-home-nav-tracks-stage1.md) | **實機只有直線**：合成地圖、木地板、目標 3 m 三趟，實走約 2.9 m（[紀錄](docs/validation/nav-firstrun-line-2026-12-20.md)）。轉彎、地毯、真實房間只有模擬 |
| 點地圖出發 | 在控制台的地圖上點一個位置就出發。[ADR-0030](docs/adr/ADR-0030-tap-to-go-console.md) | 單元測試、無頭瀏覽器 |
| 前方障礙偵測 | 用雙目鏡頭看前面有沒有東西。[ADR-0029](docs/adr/ADR-0029-front-obstacle-stop.md) | 單元測試（合成影像）。真鏡頭還沒做雙目校正 |
| 雙足走路 | 副線，目前停下。原地蹲低、起立可以；往前走和右轉會倒，原因還沒找到。[蹲低與起立](docs/validation/duckd-posture-2026-11-28.md)、[最後一次試走](docs/validation/walk-turnR-2026-12-09-11.md) | **實機，走路沒有成功** |

### 對話、眼睛與頭部

| 項目 | 現況 | 驗證層級 |
|---|---|---|
| **圓形螢幕眼睛** | 兩片 1.28 吋 GC9A01 螢幕、25 個程式畫的表情。會跟著對話狀態改變、自己眨眼；鏡頭開著時外環變青色。[說明](robot/eyes/README.md)、[硬體](hardware/expression_mods/gc9a01_eyes.md) | **實機**：使用者目視（[顯示](docs/validation/eyes-render-speed-2026-11-27.md)、[外環](docs/validation/eyes-ring-2026-11-29.md)、[眨眼](docs/validation/auto-blink-on-duck-2026-12-27.md)）。依說話情緒換眼睛、表情音效只有單元測試 |
| **語音對話與喚醒詞** | 說「Hey 鴨子」開始對話，聲音從鴨子的喇叭出來。喚醒詞在 Pi 上辨識；對話要靠 Mac 上的 Nous 和雲端語音模型。[說明](robot/audio/README.md) | **實機**：[第一次對話](docs/validation/duck-first-voice-call-2026-11-27.md)。喚醒詞 40 次叫醒 24 次，開著電視時明顯變差（[紀錄](docs/validation/wake-word-live-2026-12-26.md)，只有一個人測） |
| 聽聲轉頭 | 對話時頭轉向說話的人，方位來自麥克風陣列 | **實機**：±45° 時右邊 22 次全對、左邊 8 次對 5 次（[紀錄](docs/validation/duckd-voice-follow-2026-11-29.md)） |
| 看臉 | 在 Pi 上偵測人臉方位。[說明](robot/perception/README.md) | 偵測方位：**實機**，但偵測率沒量清楚（[紀錄](docs/validation/camera-ar0144-2026-11-29.md)）。頭跟著臉轉：模擬（[紀錄](docs/validation/look-at-sim-2026-11-16.md)），11-29 決定先不做。回報有沒有看到臉：單元測試（[紀錄](docs/validation/camera-service-synthetic-2026-12-24.md)），功能關著，等鏡頭實機量測後才開 |
| 單張照片問答 | 對話中開口要求時拍一張，交給雲端模型看。[ADR-0039](docs/adr/ADR-0039-look-and-tell-photo.md) | **實機，還不穩定**：3 張都拍成功也送到，看圖只成功 1 次，另外 2 次逾時（[紀錄](docs/validation/photo-on-duck-2026-12-26.md)） |

### 充電、操作與 Nous 端

| 項目 | 現況 | 驗證層級 |
|---|---|---|
| **充電座** | 椅子造型，鴨子背後的觸點充電，已經印好在用。目前是 5 V 直通，設計裡的偵測送電電路還沒做。[說明](hardware/dock/README.md) | **實機**：問鴨子有沒有在充電，答得出來（看充電座插座的耗電判斷，[紀錄](docs/validation/voice-look-and-dock-plug-2026-12-25.md)）；鏡頭認得到座上的標籤（[紀錄](docs/validation/dock-tag-onsite-2026-12-25.md)） |
| 自動回充 | 自己倒車進充電座。[ADR-0004](docs/adr/ADR-0004-docking-and-charging.md)、[ADR-0037](docs/adr/ADR-0037-tag-localization-stop-and-look-up.md) | 模擬：40 趟來回有 32 趟接上（[紀錄](docs/validation/dock-paper-tags-sim-2026-12-25.md)）。**真的鴨子還沒有自己進座過** |
| **設定頁與控制台** | 用手機或電腦的瀏覽器調設定、看電壓與溫度、動頭和履帶。[設定頁](robot/settings/README.md)、[控制台](robot/servo_console/README.md) | **實機**：連線、頭部小幅動作、電壓與充電紀錄（[11-25](docs/validation/servo-console-2026-11-25.md)、[12-26](docs/validation/console-update-2026-12-26.md)）；「履帶」分頁 12-19 架空試開過（[紀錄](hardware/tracks/bench-test.md)）。12-26 更新後的版本，搖桿、表情和「家」分頁沒有實機操作紀錄 |
| **3D 組裝檢視器** | 單一 HTML，離線可開：138 個零件、14 顆舵機 ID、15 步組裝順序。[說明](assembly_viewer/README.md) | 單元測試、無頭瀏覽器（[紀錄](docs/validation/viewer-web-2026-11-15.md)）。還沒有人照著步驟實際組過 |
| Nous 端的工具 | 19 個 `app.duck.*` 工具，經 [duck-link 協定](protocol/README.md)和鴨子溝通。[說明](nous_adapter/README.md) | 整合測試（對模擬的鴨子）；**實機**用過的有對話、轉頭、換表情、短距離移動、問充電、拍照 |
| 記憶 | 對鴨子說「記住…」，再說「確認記住」。用 Nous 的記憶程式，資料另存一份在 Mac 上，鴨子上不存。[ADR-0011](docs/adr/ADR-0011-duck-memory.md) | 程式在 AIOS；**實機** 2027-01-01：使用者說「記住了」，共 2 筆（[紀錄](docs/validation/duck-memory-live-2027-01-01.md)） |

### 硬體設計

| 項目 | 現況 | 驗證層級 |
|---|---|---|
| [新頭殼](hardware/head_shell/README.md)、[頸部加肋](hardware/neck_ribs/README.md) | 頭殼裝得下兩片眼睛螢幕、雙目鏡頭、麥克風陣列和喇叭 | **實機**：已列印、裝上（[紀錄](docs/validation/newhead-check-2026-12-04.md)） |
| [箱型外殼](hardware/box_shell/README.md)、[圓頂外殼](hardware/dome_shell/README.md) | 套在外面的可替換罩子，共用同一組鎖點 | 設計，未列印 |
| [舵機板外殼](hardware/board_cases/README.md)、[鴨子燈固定座](hardware/duck_light/README.md)、[鴨掌](hardware/duck_feet/README.md) | 電路板盒、車頭小燈的固定座、套在原版腳掌上的蹼 | 設計，未列印 |

## 圖

| 25 個眼睛表情（程式畫的） | 組裝檢視器 |
|---|---|
| <img src="docs/validation/media/eyes-expressions-2026-11-18.png" alt="25 個眼睛表情的預覽圖" width="400"> | <img src="docs/validation/media/viewer-web-2026-11-15-step4-ui.png" alt="3D 組裝檢視器的畫面" width="400"> |

| 控制台的履帶操控頁（接**模擬**的舵機） | 充電座（CAD 算圖） |
|---|---|
| <img src="docs/validation/media/console-tracks-2026-12-11-driving.png" alt="控制台的履帶操控頁，模擬資料" width="400"> | <img src="hardware/dock/images/dock_docked_front.png" alt="鴨子停在充電座的算圖" width="400"> |

| 箱型外殼（設計，未列印） | 圓頂外殼（設計，未列印） |
|---|---|
| <img src="hardware/box_shell/images/three_views.png" alt="箱型外殼三視圖" width="400"> | <img src="hardware/dome_shell/images/three_views.png" alt="圓頂外殼三視圖" width="400"> |

- 控制台那張是 2026-12-11 截的，畫面裡「還沒印、沒有實機」的字是當時的狀態。
- 充電座那張是最早的設計，畫的是有腿的鴨子和一張標籤。現在鴨子坐在履帶上，標籤是兩張 75 mm。

## 可以直接拿去用的東西

介面和說明文件大多**只有繁體中文**。下面寫明每一項需要什麼、綁了哪些我們自己的設定。

| 東西 | 需要什麼 | 限制 |
|---|---|---|
| **3D 組裝檢視器**<br>[`duck_viewer.html`](assembly_viewer/release/duck_viewer.html)（約 4.3 MB） | 只要瀏覽器：Chrome 80、Firefox 113、Safari 16.4 以後。在檔案頁按「Download raw file」，存下來再開 | 照上游 v2 的 CAD 做的，原版鴨子就能用。介面只有中文。CAD 裡沒有線材、螺絲和足底開關 |
| **舵機控制台**<br>[`robot/servo_console/`](robot/servo_console/README.md) | Raspberry Pi 4、STS3215、USB 舵機板、BNO055。沒有硬體也能在電腦上[用模擬資料試](robot/servo_console/README.md#在電腦上試模擬匯流排不碰硬體) | 介面只有中文；部署腳本綁我們的主機名稱與資料夾。**預設不用密碼**，同一個網路的人都能讓舵機動。沒在 Pi Zero 2 W 上試過 |
| **履帶底盤列印檔**<br>[`hardware/tracks/stl/`](hardware/tracks/stl/)、[列印說明](hardware/tracks/printing.md) | 256 mm 的印表機、PLA 約 810 g 與 TPU 95A 約 140 g（估計）、兩顆拆下來的腿部 STS3215 改成輪模式 | 要拆掉兩條腿，不能同時走路。要裝能直接切斷舵機電源的實體開關：**控制端斷線時，輪子會照最後的速度一直轉**（[台架測試](hardware/tracks/bench-test.md)）。`saddle.stl` 是舊的坐車版，不用印 |
| **充電座**<br>[`hardware/dock/stl/`](hardware/dock/stl/)、[標籤 PDF](hardware/dock/tags/dock_tags_A_v1_A4.pdf) | PLA 或 PETG 約 520 g（必印件，估計）、彈簧頂針、黃銅片、5 V 電源；鴨子背後要加觸點板 | 只試過 5 V 直通。文件裡的偵測送電電路和 [15 V 快充](docs/adr/ADR-0038-pd-15v-fast-charging.md)都還是設計，不要直接換成 15 V |
| **圓形螢幕眼睛**<br>[`robot/eyes/`](robot/eyes/README.md)、[接線與選型](hardware/expression_mods/gc9a01_eyes.md) | 兩片 1.28 吋 GC9A01（SPI）、Raspberry Pi、Python 與 numpy。眼睛程式可以單獨跑，不需要 Nous | 原版頭殼的眼孔太小（25 mm，螢幕可視區 32.4 mm），要印[新頭殼](hardware/head_shell/README.md)。只在 Pi 4 上試過 |
| **原版組裝指引（中文）**<br>[`Open_Duck_Mini_v2_Assembly_Guide_zh-TW.md`](docs/build_log/Open_Duck_Mini_v2_Assembly_Guide_zh-TW.md) | 原版 v2 的零件 | 照上游文件整理的，實際步驟以上游為準 |

## 目前狀態（2026-12-27）

| 項目 | 狀態 |
|---|---|
| 機體 | 原版 51 件列印件已印完（[進度](docs/build_log/print_status.md)）。現在是拆腿版：上半身、新頭殼加履帶底盤 |
| 運算 | 一片 Raspberry Pi 4 跑全部機上程式，取代原版的 Pi Zero 2 W（[ADR-0008](docs/adr/ADR-0008-single-board-pi4.md)）；Nous 在另一台 Mac 上 |
| 在鴨子上用過 | 語音對話、眼睛、聽聲轉頭、用說的短距離移動、充電狀態查詢 |
| 在鴨子上，但還沒實際開過 | 點地圖出發、12-26 更新後的導航 |
| 寫好但預設關閉 | 自動回充的標籤對位、鴨子燈的開關、叫人起床（[ADR-0035](docs/adr/ADR-0035-wake-errand-unattended.md)） |
| 正在觀察 | 讓模型自己決定看哪裡、說什麼、做什麼（[ADR-0036](docs/adr/ADR-0036-duck-autonomy.md)）。目前只記錄它想做什麼，不會真的動作 |
| 已知問題 | 沒有防撞；BNO055 的接頭不穩，等換排線；正式的落地測試（[T7](hardware/tracks/bench-test.md)）還沒做；Pi 獨立供電的施工狀況未確認 |

之後的階段看[路線圖](docs/roadmap.md)；想看每天做了什麼，看[開發日誌](docs/devlog/README.md)（一個互動網頁，下載後用瀏覽器開）。

## 分工

- **Nous（Mac mini）**：語音、視覺、記憶、決策。
- **鴨子（單板 Pi 4）**：動作、安全、定位導航、收音與播放、喚醒詞、人臉偵測。跌倒、過熱、低電壓、斷線這類安全判斷只在鴨子本機做，不依賴 Nous 或網路。
- 兩邊只透過 [`protocol/`](protocol/README.md) 的版本化 JSON Schema 溝通。

詳見[架構](docs/architecture.md)與 [ADR-0001](docs/adr/ADR-0001-duck-role-in-nous.md)。

## 目錄

| 路徑 | 內容 |
|---|---|
| [`assembly_viewer/`](assembly_viewer/README.md) | ① 離線單一 HTML 的 3D 組裝檢視器 |
| [`protocol/`](protocol/README.md) | ② duck-link 協定（JSON Schema）：鴨子與 Nous 之間唯一的介面 |
| [`robot/`](robot/README.md) | ③ 機上程式（Python）：[`duckd/`](robot/duckd/README.md) 主程式、[`tracks/`](robot/tracks/README.md) 履帶、[`navigation/`](robot/navigation/README.md) 導航、[`perception/`](robot/perception/README.md) 視覺、[`audio/`](robot/audio/README.md) 聲音、[`eyes/`](robot/eyes/README.md) 眼睛、[`settings/`](robot/settings/README.md) 設定頁、[`servo_console/`](robot/servo_console/README.md) 控制台、[`deploy/pi4/`](robot/deploy/pi4/README.md) 燒卡與部署 |
| [`nous_adapter/`](nous_adapter/README.md) | ④ Nous 端的 `app.duck.*` 工具與終端（TypeScript） |
| [`sim/`](sim/README.md) | ⑤ MuJoCo 模擬：全身走路、家中導航、看向說話的人 |
| [`hardware/`](hardware/README.md) | ⑥ 硬體改裝：履帶、充電座、頭殼、外殼、眼睛、感測器、接線 |
| [`tools/`](tools/README.md) | 開發工具 |
| [`docs/adr/`](docs/adr/README.md) | 架構決策紀錄，到 ADR-0039 |
| [`docs/tech_background.md`](docs/tech_background.md) | 背景技術：做這隻鴨子要懂的十個領域、用在哪裡、驗證到哪裡 |
| [`docs/validation/`](docs/validation/README.md) | 實機與測試紀錄，119 份 |
| [`docs/requirements/`](docs/requirements/README.md) | 需求：行動夥伴、跟著我來、低電量回家 |
| [`docs/companion/`](docs/companion/README.md) | 夥伴功能的設計與進度 |
| [`docs/devlog/`](docs/devlog/README.md) | 開發日誌與照順序重建的 16 步 |
| [`docs/build_log/`](docs/build_log/README.md) | 列印、採購、組裝、舵機設定的紀錄 |
| [`docs/handoff/`](docs/handoff/README.md) | 專案開始時的交接資料與上游 BOM |

## 主要硬體

- **舵機**：Feetech STS3215-C001（7.4 V、1:345）× 14。原版 ID：右腿 10–14、左腿 20–24、頸部與頭部 30–33。拆腿版留下頭頸 4 顆與髖部 4 顆（髖部鎖住、不出力），另外兩顆腳踝舵機改成履帶驅動（左 40、右 41）。
- **運算與控制**：Raspberry Pi 4、Waveshare 匯流排舵機板、BNO055 IMU。
- **頭部**：兩片 1.28 吋 GC9A01 圓形螢幕、Waveshare AR0144 雙目鏡頭、reSpeaker XVF3800 四麥克風陣列、USB 喇叭。不裝原版的天線。
- **電源**：2S 21700 電池、背後觸點充電座。

原版零件見[上游 BOM](docs/handoff/upstream_bom.csv)。

## 依賴

機上 runtime 使用 [apirrone/Open_Duck_Mini_Runtime](https://github.com/apirrone/Open_Duck_Mini_Runtime)（`v2`），以 pip 從 git 安裝並鎖定 commit，暫時不 fork。

## 授權現況

根目錄的 [`LICENSE`](../LICENSE) 是上游的 Apache-2.0。`nous_duck/` 目前沒有另外的授權聲明。用到的第三方模型與套件列在各模組的 README，例如[聲音](robot/audio/README.md#第三方)與[視覺](robot/perception/README.md#第三方)。

## 同步上游

```bash
git remote add upstream https://github.com/apirrone/Open_Duck_Mini.git   # 第一次
git fetch upstream
git merge upstream/v2
bash nous_duck/tools/check_upstream_untouched.sh upstream/v2
```
