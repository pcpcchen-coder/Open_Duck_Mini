# 舵機控制台整合進設定頁：部署到 Pi（2026-12-03）

- 對應：PR #130（ADR-0019 §2.9）、PR #124（頭部狀態顯示，這次一起部署）
- 使用者同意：2026-12-03 在 E 線回「現在部署」
- 部署的版本：v2 `9b3f6f2`
- **驗證層級：部署、唯讀檢查、匯流排交接（進入／結束調校模式）都是實機（Pi 4）**。交接時使用者在場並在 E 線同意（「我在場，現在試」）。腿沒有動；頂端緊急停止與控制台異常結束還沒在實機試。

## 1. 部署前（唯讀）

六個服務都是 active、enabled：duckd、duck-settings、duck-console、duck-voice、duck-terminal、duck-doa。duckd `engaged: false`、`hold_watch: relaxed`（頭部扭力已關），控制台沒連匯流排。

## 2. 部署（照 deploy/pi4/README 的順序）

| 步驟 | 指令 | 結果 |
|---|---|---|
| 設定頁 | `deploy_settings.sh --start` | 重啟，active、enabled；91 項設定、79 項可設定（含其他線新加的） |
| duckd | `deploy_duckd.sh`，再 `sudo systemctl start duckd` | active；`connected: true`、`engaged: false`、`bus_lent: null`、`moves.problems`／`settings.problems` 都是空的 |
| 控制台 | `deploy_console.sh` | 重啟，active；ExecStart 帶 `--redirect-port 8081`；部署前確認控制台沒連匯流排 |

Pi 上的檔案和 v2 逐檔比對（shasum）相同：設定頁 `server.py`、`status.py`、`console_proxy.py`、`web/index.html`、`moves.py`；duckd `core.py`、`localctl.py`、`head_real.py`、`body.py`；控制台 `handoff.py`、`server.py`、`__main__.py`。部署後六個服務都是 active。

## 3. 唯讀檢查（從 Mac 經區網）

- 區網打開 `http://duck-pi4.local:8080/` → `302` 到 `http://duck-pi4.local:8081/#sec-console`。
- 設定頁有頂端「緊急停止」與「舵機控制台」分區；`/console/` 轉發回 200（3.8 MB 的控制台頁面）。
- `/console/api/state`：`connected: false`、`handoff.enabled: true`、`required: true`、「還沒交接過」。
- `/api/state`：duckd 連得到、頭部狀態「沒出力（duckd 啟動後還沒接手過頭部）」、`bus_lent: null`。
- 無頭瀏覽器打開 Pi 的頁面（沒有按任何會動的按鈕）：頂端「頭：沒出力」、控制台「平常模式：匯流排由 duckd 持有」、按鈕「進入調校模式（請 duckd 讓出匯流排）」、分區寫「匯流排現在由 duckd 持有」、頂端緊急停止看得到。

**沒有按「緊急停止」**（會讓 duckd 鎖定，要在本機解除），也**沒有按「進入調校模式」**。

## 3.1 實機交接（21:25，使用者在場）

用和網頁同一條路（設定頁 `/console/api/connect`、`/release`，帶 Origin、JSON、X-Duck-Token 標頭）。

| 時間 | 動作 | 回讀 |
|---|---|---|
| 21:24:51 | 唯讀 | duckd `engaged: false`、`hold: off`；控制台沒連線、沒有緊急停止 |
| 21:25:05 | `duckd-ctl engage`（在目前位置出力，不跳） | 頭 脖子 −68.0°、頭 −43.0°、左右 +8.7°、側傾 −5.0° |
| 21:25:16 | 第一次 `connect`：curl 的 `-H "X-Duck-Token: "` 會把空值標頭拿掉 | 設定頁擋下「只接受控制台頁面自己送出的請求」，**什麼都沒動**（防護有作用） |
| 21:25:26 | 進入調校模式（`connect`） | 約 2 秒回「duckd 已讓出匯流排（頭已放到休息姿勢並放鬆）」。duckd `engaged: false`、`hold: relaxed`（原因 lend bus to 舵機控制台）、`bus_lent` 借給舵機控制台（含暫停的三項判斷）、對話時自動接手 `blocked`。控制台 `connected: true`、14 顆扭力都關、電池 8.1 V、最高 30 °C |
| 21:25:3x | 控制台回讀頭 | 脖子 −69.8°、頭 −33.1°、左右 +6.1°、側傾 −1.1°（休息姿勢 −66.2／−33／0／0；頭上下吻合，脖子與左右是放鬆後讀到的） |
| 21:25:3x | 借出中試 `duckd-ctl engage` | 被拒「匯流排借給舵機控制台（調校模式）中；結束調校（控制台按「釋放」）後才接手」 |
| 21:25:3x | 設定頁 `/api/state` | 頭部「休息」、`bus_lent.holder` 舵機控制台 |
| 21:25:48 | 結束調校（`release`） | 「已還給 duckd，頭重新出力」。duckd `engaged: true`、`hold: active`、`bus_lent: null`、`bus_lend_last` 「舵機控制台結束調校，已還給 duckd」；頭停在原位（脖子 −68.3°、頭 −33.2°） |
| 21:25:55 | `duckd-ctl rest`（不讓頭一直出力） | `relaxed`、`engaged: false` |

`changes.jsonl` 記下 `console_connect`、`console_release`，來源 IP 192.168.1.2（Mac）。

觀察：放鬆後左右讀到 +6.1°（休息姿勢是 0°），交接前接手時是 +8.7°；可能是到位判斷的容許誤差（0.03 rad ≈ 1.7°）之外的部分在關扭力後彈回，或線材拉住。沒有影響交接，之後在場時可以再看。

## 4. 發現的問題

- 控制台上方的「模擬匯流排」標籤在實機上也顯示（伺服器回報 `mock: false`）：`.chip` 的 `display` 蓋過了 `hidden`。舊的 8080 頁面一樣有這個問題，不是這次才有。修正在後續 PR（`.chip[hidden] { display: none; }`），還沒部署。

## 5. 還沒做

- 實機上按頂端緊急停止。
- 控制台異常結束時 duckd 自己收回（只在模擬驗證過）。

## 6. 版面修正：控制台嵌進設定頁後太窄（2026-12-03 晚）

使用者：「舵機控制台的網頁在嵌入原本設定網頁後太窄了！！導致很多排版都不正常！請修正他！」

原因：控制台被放在設定頁 880 px 寬的欄位裡，掉進控制台自己 ≤1180 px 的窄版排版（[修正前](img/console-layout-2026-12-03/before-embedded-1280.png)）。

改成**整頁切換**：點分區列的「舵機控制台」，設定內容收起來，控制台用滿整個視窗寬、高度跟著視窗；設定頁頂端（緊急停止、頭部狀態、分區列）保留，旁邊有「← 回到設定」與「在新分頁開啟」。手機寬度上把說明文字收起來，讓控制台多一點高度。

無頭瀏覽器（模擬匯流排）在每個寬度把「嵌在設定頁裡」和「直接開控制台（同樣的內容寬度）」比：3D 檢視、舵機清單、電力圖的寬度相差 4 px 以內，iframe 裡沒有水平捲動，設定頁頂端緊急停止看得到。

| 視窗寬 | 嵌在設定頁 | 直接開（同內容寬） |
|---|---|---|
| 1440 | ![](img/console-layout-2026-12-03/console-embedded-1440.png) | ![](img/console-layout-2026-12-03/console-alone-1422.png) |
| 1280 | ![](img/console-layout-2026-12-03/console-embedded-1280.png) | ![](img/console-layout-2026-12-03/console-alone-1262.png) |
| 390（手機） | ![](img/console-layout-2026-12-03/console-embedded-390.png) | ![](img/console-layout-2026-12-03/console-alone-372.png) |

截圖是模擬匯流排（標籤寫「模擬匯流排」），不是實機畫面。

