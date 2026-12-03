# 舵機控制台整合進設定頁：部署到 Pi（2026-12-03）

- 對應：PR #130（ADR-0019 §2.9）、PR #124（頭部狀態顯示，這次一起部署）
- 使用者同意：2026-12-03 在 E 線回「現在部署」
- 部署的版本：v2 `9b3f6f2`
- **驗證層級：部署與唯讀檢查是實機（Pi 4）；匯流排交接（進入／結束調校模式）還沒有在實機做過**——會讓頭動、會碰匯流排，要使用者在場另外同意。腿沒有動。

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

## 4. 發現的問題

- 控制台上方的「模擬匯流排」標籤在實機上也顯示（伺服器回報 `mock: false`）：`.chip` 的 `display` 蓋過了 `hidden`。舊的 8080 頁面一樣有這個問題，不是這次才有。修正在後續 PR（`.chip[hidden] { display: none; }`），還沒部署。

## 5. 還沒做

- 實機交接：進入調校模式（duckd 把頭放到休息姿勢、回讀扭力關、讓出匯流排）→ 控制台連線 → 結束調校（還給 duckd）。要使用者在場同意。
- 實機上按頂端緊急停止。
- 控制台異常結束時 duckd 自己收回（只在模擬驗證過）。
