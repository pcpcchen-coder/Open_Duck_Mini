# 舵機控制台拆腿版的頁面與履帶：驗證紀錄（2026-12-11）

**驗證層級：單元測試（模擬匯流排）＋本機無頭瀏覽器（模擬匯流排，SwiftShader 算圖）。沒有實機**：Pi 關機中，履帶底盤沒印，驅動舵機 40／41 沒接。

說明在 [`robot/servo_console/README.md`](../../robot/servo_console/README.md) 的「拆腿版的頁面與履帶」。以 A 線的機體設定（PR #190，已合併）與履帶匯流排方法（PR #193）為基礎（兩者都已合併進 v2）。3D 用 J 線 #195 修正後的 CAD 重新產生。

## 單元測試

| 範圍 | 結果 |
|---|---|
| `robot/servo_console/tests`（只裝 pytest 的乾淨 Python 3.11 環境，同 CI） | 77 passed（其中 `test_legless_tracks.py` 是新的） |
| `robot/duckd/tests`（duckd 重用控制台的 Controller、FeetechBus） | 471 passed、3 skipped |
| `robot/settings/tests` | 268 passed |
| `robot/tracks/tests` | 83 passed（沒改 `duck_tracks`） |
| `hardware/tracks/cad/tests`（含新的 `test_viewer_export.py`：擺放矩陣套到 repo 的 STL 上，外框和 `placed()` 差 < 0.01 mm） | 81 passed |
| `assembly_viewer/tests/pipeline`（含新的 `test_legless_cart.py`） | 69 passed |

`test_legless_tracks.py` 核對的事：雙足的狀態和動作沒有多出 `body`、`tracks`（`drive` 回 404）；拆腿版的狀態有 `body`、沒有內建姿勢；鎖住的髖改 kp、調偏移被拒絕；履帶要出力才能走；前進照加速斜坡、不超過上限；原地轉；放開後照 ≤ 1 m/s² 減速停下；緊急停止照斜坡停下再寫速度 0、關扭力；過熱、堵轉自動停；「結束調校」時停下並關扭力；不是輪模式就不讓用，而且不改模式、不寫速度；少一顆驅動舵機不影響頭頸；頭頸緊急停止時履帶也停；連線時驅動舵機還開著扭力就先寫 0 再關。

## 無頭瀏覽器（模擬匯流排）

三個控制台同時用 `--mock --connect` 開，用 Playwright（Chromium 141）截圖：

1. `origin/v2`（6cefc35）原本的控制台
2. 這個分支的雙足版（`--body` 預設）
3. 這個分支的拆腿版（`--body-profile legless`＋`--html-legless duck_console_tracks.html`）

**原版不變**：1 和 2 逐一切換 7 個分頁，比對所有看得見的元素（標籤、class、位置、去掉數字的文字）：只多一個沒有 class、沒有文字的外框（「足底開關」外面包一層，給拆腿版隱藏用），其他 1632 個元素位置與文字完全相同。截圖逐像素比會有差異，都在舵機數值與 3D 姿勢（模擬匯流排的角度有隨機雜訊）。

![雙足版（這個分支），和原本一樣](media/console-tracks-2026-12-11-biped-unchanged.png)

**拆腿版**：清單只有髖（鎖住）與頭頸 8 顆；3D 拿掉小腿、鎖在履帶底盤上，標「履帶底盤：設計 v0／示意」；按「履帶出力」後按住「前進」1.5 秒，狀態是左右 0.060 m/s（速度上限 0.06），放開 1.2 秒後停止（`stopped: true`）。頁面沒有 JavaScript 錯誤。

![按住前進](media/console-tracks-2026-12-11-driving.png)

![點選鎖住的髖關節](media/console-tracks-2026-12-11-hip-locked.png)

![3D 左側視](media/console-tracks-2026-12-11-3d-left.png)

## 組裝檢視器本體

沒有改組裝檢視器的程式與 `scene.json`：`npm run build && npm run check` 通過、`npm run check:release` 一致（不用重產 `release/duck_viewer.html`）、`tests/web/check_viewer.cjs` 通過。

## 沒有驗證的

- 實機：A 線的 pypot 輪模式方法（`read_mode`、`read_drive_fast`、`write_speeds`）、輪模式速度單位與方向、左右安裝正負號、堵轉電流門檻。
- 實際的車（底盤沒印）。3D 的車是 CAD 設計 v0，履帶沒有齒、驅動舵機是方塊。
- 部署腳本（兩個頁面都裝、照 `~/duck/body_profile.json` 選）只檢查過語法（`bash -n`），沒有實際部署。
