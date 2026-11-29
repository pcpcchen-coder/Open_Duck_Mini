# 驗證紀錄：眼睛沒在顯示就不開鏡頭、鏡頭狀態每秒回報 — 2026-11-29

- 範圍：ADR-0013 §2.3「渲染程式當掉就關鏡頭」的鏡頭這一半。眼睛外環的顯示與設定頁由 F 線做。
- 程式：[`duck_perception/eyes_gate.py`](../../robot/perception/duck_perception/eyes_gate.py)（檢查）、
  [`duck_perception/uvc.py`](../../robot/perception/duck_perception/uvc.py)（檢查與狀態回報放在 `UvcStereoSource` 裡）、
  [`duck_perception/live.py`](../../robot/perception/duck_perception/live.py)（不再自己送狀態）。
- 驗證層級：
  - **實機（Pi 4，使用者在場）**：眼睛正常時開得起來；暫停眼睛的行程後鏡頭自己關掉並說明原因；眼睛恢復後又開得起來。
  - **單元測試（fixture）**：判斷規則、連不到 duckd、真的 UNIX socket、開之前擋下（連裝置都不開）、串流中關掉、`live` 照實回報、原始碼沒有旁路。
  - **沒在實機上看過**：duckd 收到這些狀態訊息（格式用 duckd 自己的解析器在單元測試裡檢查過）、眼睛外環變色（F 線還沒做）。
- 隱私：實機測試只印數字，不存、不顯示任何影像，頭沒動。

## 1. 鏡頭狀態（給 F 線、A 線）

| 項目 | 內容 |
|---|---|
| 送到哪 | UDP `127.0.0.1:8793`（duckd 的感知埠，和 `face`／`sound` 同一個） |
| 格式 | `{"v":1,"kind":"status","source":"face","ok":布林,"mock":false,"detail":"…"}`（duckd `percept.parse_status` 已經認得；`detail` 最多 80 字） |
| 什麼時候送 | 開成功：`ok:true`、`detail:"streaming"`；**串流中每 1 秒重送一次**；關掉：`ok:false`、`"off"`；不准開或被關：`ok:false`、`"blocked: <原因>"`；掉線：`ok:false`、`"lost: <原因>"` |
| 開著的定義 | F 線（PR #85）的 duckd：`ok:true` 且 `mock:false` 才算開著；**3 秒內沒再收到就當沒開**；收到 `ok:false` 立刻熄。這邊每秒送一次，掉兩則還在範圍內 |
| 誰送 | `UvcStereoSource` 自己送，**不管 `live` 有沒有加 `--send`**（`--send` 只管方位）。所有開鏡頭的路徑（`live`、`camera_check` 的 stats／cover／aspect）都經過它 |
| 實機核對 | PR #85 之後 `duckd-ctl status` 的 `eyes.camera_streaming`、`eyes.ring` |

`blocked` 的原因（固定的英文字串，方便 F 線顯示或記錄）：`duckd unreachable`、`duckd status not ok`、`duckd has no eyes`、
`eyes panel is <panel>, not gc9a01`、`eyes hardware error: …`、`eyes renderer process not alive`、`no eyes heartbeat`、`eyes heartbeat stale (<秒> s)`。

## 2. 開鏡頭的條件（眼睛心跳）

開裝置之前、串流中每 1 秒：問 duckd 本機控制介面（`/run/duckd/duckd.sock`，`{"cmd":"status"}`，逾時 0.5 秒），看 `eyes`：

1. `panel` 是 `gc9a01`；
2. 沒有 `hardware_error`，`process.alive` 不是 false；
3. **心跳年齡** `last_sent_age_s` 存在、而且 ≤ **1.0 秒**（F 線 PR #85 定的；正常時 ≤ 0.8 秒）。SPI 卡住時 `panel` 仍是 `gc9a01`，只有年齡看得出來，所以兩個都看；從沒送過幀時沒有這個欄位＝不合格。

不合格：還沒開就**連裝置都不開**；已經開了就立刻關（放開裝置），兩種都送 `blocked`、丟 `CameraBlocked`。duckd 連不到也算不合格。
沒有旁路：沒有參數或旗標可以關掉這道檢查（單元測試掃原始碼）；建構子的 `eyes_gate`／`announce` 只給測試放假的。

**兩種 duckd**：眼睛在 duckd 的子行程裡畫。

- **PR #85 之後**：父行程用「現在」重算 `last_sent_age_s`，回覆裡有 `last_sent_mono`；子行程卡住或死掉，年齡照樣變大。直接用它，門檻 1.0 秒。
- **PR #85 之前**（現在 Pi 上的 duckd，回覆裡沒有 `last_sent_mono`）：`last_sent_age_s` 是子行程回報**那一刻**的值，子行程約每秒回報一次。子行程卡住時這個數字會停在一個小值，所以要再加上 `process.stats_age_s`。

16:2x 在 PR #85 之前的 duckd 上，每 0.25 秒查一次、共 60 次，眼睛正常時：

| | 最小 | 中位數 | 最大 |
|---|---|---|---|
| 心跳年齡（兩個相加） | 0.03 s | 0.57 s | 1.17 s |
| 其中 `stats_age_s` | — | — | 1.03 s |
| 其中 `last_sent_age_s` | — | — | 0.14 s |
| 查一次 duckd 的時間 | — | 2.8 ms | 13.2 ms |

在 PR #85 之前的 duckd 上，相加最大 1.17 秒，用 1.0 秒門檻偶爾會誤關。改成 1.0 秒後在同一台 Pi 上再查 60 次（不開鏡頭）：**4 次判成過期**（1.0～1.1 s）。也就是寧可誤關、不會誤開；PR #85 部署後父行程重算年齡、回報改成每 0.25 秒一次，應該就不會了（**還沒在實機上看過**）。
§3 的實機測試是在門檻 2.0 秒的版本上做的（後來照 F 線的介面改成 1.0 秒，單元測試涵蓋）。眼睛停掉之後最慢約 1.0＋1.0＝2 秒鏡頭會關。

## 3. 實機測試（16:2x，使用者在場）

1. 只跑檢查、不開鏡頭：5 次都合格（心跳年齡 0.25～0.82 s）。
2. 開鏡頭（`live`，沒有 `--send`），約 10 秒後用 `kill -STOP` 暫停眼睛的子行程（duckd 的 `eyes.process.pid`），6 秒後 `kill -CONT`：
   - 鏡頭**自己關掉**，`live` 的結果 `{"ok": false, "error": "眼睛沒在顯示，關掉鏡頭：eyes heartbeat stale (2.4 s)"}`，從開始算 10.5 秒。
   - 暫停到關掉大約 1～2 秒。這是從 `live` 的總結推算的；加時間戳的指令在 Pi 上失敗（沒有 `bc`），**沒有精確量**。
3. 眼睛恢復後：duckd 回報 `gc9a01`、10 fps、子行程同一個 pid、`restarts` 0；再開鏡頭 4 秒正常（`ok: true`），檢查合格（0.55 s）。
4. 沒有碰舵機、沒有重啟任何服務；`throttled=0x0`。

## 4. 已知限制（解決之前鏡頭只在使用者知情的測試時開，不做常駐）

- **面板沒有回讀**：螢幕斷電、排線鬆了，但 duckd 還在送，心跳照樣是新的，這道檢查測不到。2026-11-29 下午兩片螢幕全暗時就是這種情況。
- **硬體直連的鏡頭指示燈還沒裝**。
- duckd 有沒有收到狀態訊息、眼睛外環會不會照著變色，要等 F 線的外環做好才能在實機上看。

## 5. 其他

- CI：新增 `perception` job（`robot/perception/tests`；沒有下載 YuNet 模型，需要模型的 2 項略過）。
- 單元測試：`robot/perception/tests` 96 passed（Mac，有模型）；照 CI 的方式（乾淨的 venv、沒有模型）94 passed、2 skipped。
