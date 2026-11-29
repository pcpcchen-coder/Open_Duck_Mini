# 鴨子 Nous 選單列 App（Mac）— 2026-11-28

- 分支：`claude/duck-h-mac-menubar`（從 `v2` 開出），H 線
- 模組：[`tools/mac_duck_menubar/`](../../tools/mac_duck_menubar/README.md)
- 環境：使用者的 Mac（Apple Silicon，macOS 27.2.1，Xcode 的 Swift 6.4.2，用 `-swift-version 5` 編譯）；8791 的 Nous 由 LaunchAgent 跑 AIOS main `607db1d`；**Pi 關機**（通道 log 是「Could not resolve hostname duck-pi4.local」）
- 驗證層級：**自我測試（fixture）＋本機建置＋對執行中的 8791 讀狀態＋App 自己存下的視窗畫面**。選單列本身沒有截圖（見 §4）；Pi 開機、鴨子連上的情況沒有看過。

## 1. 原本的 Nous 在 Mac 上的設定介面（唯讀查的）

- `/Applications/Nous.app`：Electron（`com.pcpcchen.nous`，0.1.0），原始碼在 AIOS 的 `prototype/ambient-shell/desktop/`。核心（`server.mjs`）在 App 的主程序裡用 `startNous()` 啟動，預設 8787、被占用就換埠；設定以選單列為主（`settings-menu.mjs`，資料來自核心的 `GET /api/settings`），視窗裡只剩「帳號與登入」。
- 結論：核心和 App 綁在一起，沒有「連到外部核心」的設定，所以**不能拿它來管 8791**；改它又違反「不動 Nous.app」。另外做一個只當入口的小 App。

## 2. 8791 已經有的東西

- 瀏覽器版頁面（`http://localhost:8791/`）有完整的設定畫面；正常頁面上沒有設定按鈕，要打字「設定」或按對話面板裡的設定鈕（`id="conversation-settings"`）。
- `GET /api/settings`：`provider`、`providers[]`、`chatgpt.signed_in`、`realtime.available`／`billing_line`／`active`…（**也含帳號 email**，App 不顯示它）。
- `GET /api/integrations/status`：`services[]` 裡 `service: "duck"` 的 `health`（`available`／`unknown`／`unavailable`）、`reason`、`mock`。
- Pi 的設定頁只收區網來源、檢查 `Origin` 與 `Host`（`*.local`、IP 都可），所以 Mac 上的 WebView 直接開就能用，**Pi 不用改**。`GET /healthz` 回 `ok`。

## 3. 測試與結果

### 3.1 自我測試

```bash
bash nous_duck/tools/mac_duck_menubar/build.sh --test
```

結果：`全部通過：44 項`。內容：`launchctl print` 解析（running＋pid、載入沒跑、沒載入、深層 `state` 不算）；Nous／引擎／ChatGPT／即時語音／鴨子／通道／Pi 各行的判斷；**不顯示帳號 email**；鴨子 `mock: true` 要標出來而且不算綠燈；ssh 在跑但鴨子沒連上不說「連著」；`tunnel.log` 的 `\r\n` 結尾；Pi 位址只收主機名稱或 IP；離線頁的跳脫與 CSP。fixture 是手寫的（形狀照 AIOS `607db1d`），不是實際資料。

開發中抓到並修掉的：ssh 的錯誤訊息是 `\r\n` 結尾，Swift 把 `\r\n` 當成一個字元，`split("\n")` 切不開，選單會印出整段 log（加了測試）。

### 3.2 對執行中的 8791 讀狀態

```bash
bash nous_duck/tools/mac_duck_menubar/build.sh && "nous_duck/tools/mac_duck_menubar/build/Nous Duck.app/Contents/MacOS/NousDuck" --status
```

輸出（2026-11-28，Pi 關機）：

```
● Nous（8791）在跑　— LaunchAgent com.nousduck.nous-dev，pid 56695
● AI 引擎：ChatGPT
● ChatGPT：已登入
● 即時語音：可用　— ChatGPT 方案（Codex 額度）· gpt-live-1-codex
○ 鴨子：沒有連線　— 連線斷了（Pi 關機、通道斷了，或 duckd 沒在跑）
○ 通道（SSH 到鴨子）：沒連上，會自動重試　— ssh: Could not resolve hostname duck-pi4.local: nodename nor servname provided, or not known
○ 鴨子設定頁：連不到（duck-pi4.local）　— Pi 可能關機或不在同一個 Wi-Fi
```

和 `launchctl print`、`curl /api/settings`、`curl /api/integrations/status`、`tunnel.log` 對過，一致。App 大小 228 KB，ad-hoc 簽章（`Identifier=com.nousduck.menubar`）。

### 3.3 視窗畫面（App 自己存的 PNG）

```bash
"…/NousDuck" --open nous --snapshot nous.png
```

```bash
"…/NousDuck" --open duck --snapshot duck-offline.png
```

- **Nous 設定**：第一版在頁面載完時按一次設定鈕，結果**沒有打開**（頁面還沒向核心拿到設定）。改成每 0.4 秒按一次直到看到設定畫面（最多 8 秒）後，畫面是「設定／AI 引擎」，列出 Claude（不可用）、ChatGPT（使用中）、模擬。截圖裡有帳號 email，所以**沒有放進 repo**。
- **Pi 離線**：視窗顯示「連不到鴨子的設定頁」、位址、`The request timed out.`、常見原因四條與「重試」；標題列副標「連不到」。

## 4. 沒有驗證的

- **選單列本身**（圖示、選單排版、macOS 14.4 以上的灰色說明）：這個 Mac 的螢幕操作工具找不到沒安裝的 App，沒辦法截選單列；安裝後由使用者親手看。
- **Pi 開機時**：「鴨子設定…」實際打開 Pi 的頁面、在裡面存設定、區網權限的系統提示、鴨子連上時圖示變實心。要等 Pi 開機。
- **登入的彈出視窗**：Nous 的 ChatGPT 方案登入是先開空白視窗再換網址；App 用一個看不見的 WebView 接住後交給系統瀏覽器。這條路沒有實際按過（按了會開始真的登入流程）。
- **「重新啟動 Nous…」**：沒有按（會中斷 8791）；`launchctl kickstart -k` 的用法和 `mac_launch_agents.sh` 的 label 對過。
- `install.sh --uninstall`：寫好了，沒有在這台 Mac 執行過（裝好就是要用）。
- 只在 Apple Silicon、macOS 27.2.1 上建置過。

## 5. 安裝與使用者親手試

2026-11-28，使用者在 H 線說「可以安裝」後執行 `bash nous_duck/tools/mac_duck_menubar/install.sh`：自我測試 44 項通過、建置、裝到 `~/Applications/Nous Duck.app`、`com.nousduck.menubar.plist` 通過 `plutil -lint` 並載入。`install.sh --status`：App 在、LaunchAgent 已載入、選單列圖示在跑，App 看到的狀態和 §3.2 相同（Pi 仍關機）。8791 的 Nous 沒有被重啟（pid 56695 不變）。

使用者親手試（2026-11-28，Pi 仍關機）：使用者回報「正常」。範圍是選單列圖示與狀態、「Nous 設定…」視窗；「鴨子設定…」在 Pi 關機時是灰的，**實際打開 Pi 的設定頁、區網權限提示、圖示變實心還沒試**（等 Pi 開機）。

## 6. 補驗：Pi 開機、鴨子連上時（2026-11-29）

整合線請 H 線盤點時補做，用不打擾使用者的方式（不點選單、不在頁面上存任何設定、不重啟 8791 與通道）：

1. **安裝的版本和 repo 一致**：從 `origin/v2`（`d35ed0b`）用 `git archive` 取出 `tools/mac_duck_menubar/` 另外建置一次，和 `~/Applications/Nous Duck.app` 裡的執行檔與 `Info.plist` 用 `cmp` 比對：**位元組完全相同**。合併後沒有再改過 App。
2. **狀態**（`install.sh --status`）：七行全部是綠燈——Nous（8791）在跑（pid 56695，和 11-28 相同，沒被重啟）、AI 引擎 ChatGPT、ChatGPT 已登入、即時語音可用、**鴨子：已連線**（不是 mock）、**通道：連著**、**鴨子設定頁：連得到（duck-pi4.local）**。照程式的判斷，鴨子已連線時圖示是實心（`bird.fill`）；選單列本身沒有截圖。
3. **「鴨子設定…」視窗**：用安裝好的 App 執行 `--open duck --snapshot <png>`（另開一個行程，存完畫面就結束）。視窗載入 Pi 的設定頁：標題「鴨子設定　已連上 duck-pi4・v0.1.0」、八個分頁（功能開關、語音與聲音、聽聲轉頭門檻、頭部動作、眼睛、隱私、機體量測值、系統狀態），「功能開關」各項顯示目前值、預設值、生效狀態（例如「已生效」）。視窗副標是空的（沒有走到離線頁）。`curl http://duck-pi4.local:8081/healthz` 回 200，0.04 秒。截圖只存在本機暫存區，沒有放進 repo。

仍然沒有驗證的：

- 在這個視窗裡**存設定**（會改到鴨子的設定，沒有做）。設定頁的寫入要求 `Origin` 是頁面自己；WebView 開的是頁面本身，照理會通過，但沒有實際存過。
- macOS 的「允許尋找區域網路上的裝置」提示：這次直接載入成功，看不出是使用者之前已經允許、還是這台 Mac 沒有問。
- 選單列圖示變實心：只有程式判斷，沒有人眼確認。

