# ⑥ 硬體改裝（hardware）

狀態：**規劃中**。原版機身依上游 CAD 與 `print/` 製作，這裡只放**偏離原版**的改裝與我們自己的接線紀錄。

| 子目錄 | 內容 | 狀態 |
|---|---|---|
| `mg995_head_proto/` | 用手上 5 顆 MG995 做的**頭部原型**（只用於原型，正式機身用 STS3215）：支架、控制方式、與 STS3215 的差異 | 規劃中 |
| `expression_mods/` | 表情相關改裝：**眼睛改成兩片 [1.28 吋 GC9A01 圓形螢幕](expression_mods/gc9a01_eyes.md)、由 Pi 4 驅動，用外環顏色提示鏡頭狀態**，眼框要重畫（原版眼孔 Ø25 mm、眼蓋外徑 35 mm 放不下）；另加一顆硬體直連鏡頭電源的指示燈（[ADR-0006 §4.2](../docs/adr/ADR-0006-privacy-settings.md#42-鏡頭狀態提示眼睛螢幕2026-11-17-修訂)）；表情與渲染程式見 [`docs/eye_expressions.md`](../docs/eye_expressions.md)、[`robot/eyes/`](../robot/eyes/README.md)、投影燈、喇叭與功放（上游 BOM 的「Expression package」；方案比較見 [ADR-0010 §8](../docs/adr/ADR-0010-duck-voice.md#8-喇叭與功放)） | 眼睛為**設計 v0**（STL 量測與推算，螢幕未到貨）；其餘規劃中 |
| [`wiring/`](wiring/README.md) | 本機身實際的接線圖與 GPIO 對照、電源路徑、線材規格（**[供電接線 v1 建議接法](wiring/README.md)**：保護板後接總開關，分 Pi（P05C）與舵機（另有舵機開關）兩路；**[v2：Pi 獨立電源](wiring/pi-separate-power-v2.md)**，Pi 自己一顆電池，舵機開關是唯一的開關）；以上游 `docs/open_duck_mini_v2_wiring_diagram.png` 為基礎；**實體隱私開關**（切斷鏡頭與麥克風電源、狀態接 Pi 4 GPIO，[ADR-0006 §4.1](../docs/adr/ADR-0006-privacy-settings.md#41-實體隱私開關2026-11-12-決定加裝)）；**硬體直連的鏡頭電源指示燈**（必做，接在開關之後的鏡頭 5 V，[眼睛設計 §1.3](expression_mods/gc9a01_eyes.md#13-硬體直連的鏡頭電源指示燈必做2026-11-18-使用者決定)） | 供電路徑：v1 建議接法（2026-12-09 使用者決定，還沒施工、沒量測）；v2（2026-12-12 使用者選定，還沒施工、未實機驗證）；其餘規劃中 |
| [`board_cases/`](board_cases/README.md) | 電路板外殼（Raspberry Pi 除外）：盤點現在用到的板子、要不要做外殼、尺寸從哪裡來。建議做舵機板、保護板、充電板、降壓板，IMU 只做壓線夾；頭上的板子與充電座不做 | 舵機板**設計 v0**（2026-12-26）：STL 已產生、幾何測試通過，未列印、未實機。其他四片**盤點中**，等使用者確認與量尺寸 |
| `sensors/` | 重新設計的頭殼（AR0144 雙目鏡頭裝頭上，旁邊加紅外線補光燈，[ADR-0002 §4.1](../docs/adr/ADR-0002-indoor-localization-and-navigation.md#41-沒開燈時的備案紅外線補光2026-11-13-使用者同意以此為主)）；頭頂的麥克風支架（標準版 reSpeaker XVF3800 裝頭上，做進新頭殼）；喇叭位置（[ADR-0005](../docs/adr/ADR-0005-compute-and-sensor-upgrade.md)）；[麥克風陣列選型](sensors/mic_array_selection.md) | 規劃中（型號已決定） |
| `compute/` | Pi 4 單板（取代 Pi Zero 2 W，[ADR-0008](../docs/adr/ADR-0008-single-board-pi4.md)）在**機身**的安裝位置、散熱、5 V 供電（原清單的 3 A UBEC 不夠；2026-12-09 改用 P05C 5 V 5 A，見 [`wiring/`](wiring/README.md)）；原本接在頭裡 Pi Zero 的天線、眼燈、投影燈、喇叭線改穿頸部接到機身 | 規劃中 |
| [`head_shell/`](head_shell/README.md) | 新頭殼（方案 A：原版扁盒加高、面板可拆）：麥克風陣列頂在頭上、鏡頭在上兩眼在下、喇叭在頭後方朝後、實體隱私開關在頭後；不裝天線 | **設計 v0**（2026-11-30）：STL 已產生、幾何測試通過；元件尺寸多為估計。2026-12-04 使用者說已裝上，還沒秤重 |
| [`battery_box/`](battery_box/README.md) | 新電池盒（取代上游 `body_back`）：兩顆 21700 並排直立、**整個電池匣從上面抽出來**換電池；前段讓開平放在背後平台的 Pi 4；下窄上寬；背面直接做充電座觸點（對準已印好的充電座） | **設計 v0**（2026-11-30）：STL 已產生、幾何測試通過；開關與 USB-C 開孔是估計，未列印、未實機 |
| [`belly_bottom/`](belly_bottom/README.md) | 肚子底殼（上游 `body_middle_bottom`）補強：前方接胸板的兩片側板加厚一倍（3 → 6 mm）＋每片 2 條肋、正面封成整片（保留胸板鎖孔）、前段連側板往前延伸 10 mm（以後放第二組電池；胸板跟著往前，`body_middle_top` 還沒改）；後段（接電池盒）螺柱連成補強塊接到底板、孔深 7 → 15 mm、斜底板 3 → 7 mm、側牆加厚加肋（2026-12-06 實機在這裡斷掉） | **設計 v0**（2026-12-02；12-06 加後段）：STL 已產生、幾何測試通過；這一版未列印、未實機 |
| [`neck_ribs/`](neck_ribs/README.md) | 頭變重（新頭殼估計 660 g）後的頸部連接件加肋：脖子兩片側板外側三條直肋（受 `body_middle_top` 開口限制，左 1.0、右 2.5 mm）、`head_pitch_to_yaw` C 形牆背面兩條肋＋轉角補強、`head_yaw_to_roll` 側擺立牆兩側三角補強；上游原件不少、螺絲照用 | **設計 v0**（2026-12-03）：STL 已產生、幾何測試通過；**已列印、已上機**（2026-12-05，使用者回報沒問題） |
| [`dock/`](dock/README.md) | 充電座「屋形靠背扶手椅」：V 形導引座＋彈簧頂針、AprilTag、狀態燈、電子艙；鴨子背後的外掛觸點板（[ADR-0004](../docs/adr/ADR-0004-docking-and-charging.md)） | **已印好、在使用**（使用者自述 2026-12-21），推進去會充電（使用者自述 2026-12-24）；5 V 直通，偵測送電電路沒有做；鴨子自己倒退進座只有模擬。各項依據見[現況](dock/README.md#現況2026-12-27-整理) |
| [`tracks/`](tracks/README.md) | 履帶底盤：可行性評估（換腳 vs 坐車、重心與翻倒角、STS3215 輪模式、電力、成本）；**測試車 CAD：坐車版（不拆腳）與拆腿版**（[`tracks/cad/`](tracks/cad/README.md)：TPU 履帶、STS3215 直驅鏈輪、底盤、肚子支撐座；拆腿版加骨盆架鎖髖 roll 舵盤，鏡頭高度不變；都相容充電座） | **2026-12-11 起拆腿版是移動主線**（[ADR-0026](../docs/adr/ADR-0026-tracks-legless-main-locomotion.md)）；CAD 設計 v0（坐車版 2026-12-07、拆腿版 2026-12-09、2026-12-11 核對修正）：幾何測試通過；拆腿版已經印好裝上（使用者 2026-12-19 自述），**未實機測試**。照著做：[列印包](tracks/printing.md)、[拆腿與組裝](tracks/legless-assembly.md)、[台架測試](tracks/bench-test.md) |
| [`duck_feet/`](duck_feet/README.md) | 鴨掌：套在原本腳掌外面的蹼（往前 38 mm、往外 14 mm，三根腳趾），**蹼比鞋底高 6 mm、只做外觀**（模擬：貼地會讓上游步態倒退、側移變差）；腳尖罩＋側板，用原本 foot_side 的兩個螺絲換 30 mm 長的鎖住 | **設計 v0**（2026-12-10）：PETG 版與 TPU 版 STL 已產生、幾何測試通過、模擬過；**未列印、未實機** |
| [`box_shell/`](box_shell/README.md) | 箱型外殼：套在現有機身外、可以拆掉的罩子（左右側箱、鎖架、前裙板、頭的面罩框，側飾選配），不取代結構件；身體約加 328 g、頭約加 12 g（都是估計） | **設計 v0**（2026-12-26）：STL 已產生、幾何測試通過；未列印、未實機 |
| [`dome_shell/`](dome_shell/README.md) | 圓頂外殼：第二種可替換的罩子（左右側殼、圓肚、頭頂圓頂圈），和箱型外殼共用鎖架與螺絲位置；身體約加 289 g、頭約加 14 g（都是估計） | **設計 v0**（2026-12-27）：使用者選了方案 B；STL 已產生、幾何測試通過（本機執行，CI 還沒接）；未列印、未實機 |
| [`duck_light/`](duck_light/README.md) | 鴨子燈：一片 3 W 白光 LED 模組（KS0010），S 接 Pi 的 GPIO 16，5 V 從降壓板拿；零件清單、接線圖、發熱估算、電阻座（CAD、STL）。**裝在圓頂外殼的圓肚裡**（使用者 2026-12-28 選的），沒裝圓頂外殼就沒有燈；圓肚與燈座在 [`dome_shell/belly_window/`](dome_shell/belly_window/README.md)。**直接接 5 V 連續亮估計會超過 100 °C**，建議串兩顆並聯的 10 Ω 電阻加小散熱片；罩在圓肚裡估算上幾乎沒有餘量，要先在桌上量過溫度才能長時間亮 | 設計 v0：未列印、未實機；燈的尺寸是假設，零件還沒買。車頭平台的燈座沒選用，設計保留 |

**列印提醒（2026-11-13 更新）**：使用者回報原版 51 件已全部印完（[列印進度](../docs/build_log/print_status.md)）。背後充電觸點改用**外掛觸點板**貼在已印好的 `body_back` 上，不用重印（[`dock/`](dock/README.md#21-背後觸點板建議外掛在已印好的原版-body_back-上)）。以下是 2026-11-12 的原始提醒，保留作紀錄：`body_back` 確定要改（背後充電觸點），**不要印原版**；`head`（**確定要重新設計**：AR0144 裝頭上）、`body_middle_bottom`、`battery_pack_lid`（Pi 4 安裝與散熱）可能要改，**先暫緩**，等量完內部空間再決定。`left_cache`、`right_cache`、`body_front`、`head_bot_sheet`、`left_eye`、`right_eye`、`bulb`、`flash_light_module`、`flash_reflector_interface`、`speaker_interface`、`speaker_stand` 可以先印。

## MG995 頭部原型注意事項

- MG995 是 PWM 控制的類比/數位舵機（依實際型號而定），**不是** STS3215 那種匯流排舵機；沒有位置、溫度回讀。原型的控制程式與正式機身不同，不能直接沿用 runtime 的匯流排驅動。
- 尺寸、扭力、安裝孔與 STS3215 不同，需要另外設計支架；不改上游 STL，改裝件放本目錄。
- 原型結果（例如頭部動作是否好看）不能直接當成正式機身的驗證。

## 規則

- 每個改裝要寫：為什麼改、改了什麼、材料與列印參數、影響哪些上游零件、驗證結果。
- CAD 或 STL 改裝檔放在對應子目錄，註明基於上游哪個檔案與 commit。
