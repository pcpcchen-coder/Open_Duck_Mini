# 驗證紀錄：設定頁的走路控制（按住才走、放開就停）（2026-12-04）

- 對應：[ADR-0022](../adr/ADR-0022-walk-bus-handoff.md) §2.4（來源 `operator_page`）、§2.7（優先順序）；設定頁 [README「走路」](../../robot/settings/README.md#走路按住才走放開就停)
- 驗證層級：**單元測試、無頭瀏覽器對假的 duckd（mock）**。假 duckd（`robot/settings/tests/fake_duckd_moves.py`）的走路交接是簡化的狀態機，**不是步態 host**。**沒有連過真的步態 host、沒有實機、沒有真的手指**：放開、滑出、多點觸控、切到背景都是用模擬的 `PointerEvent`／`blur`／`visibilitychange` 測的。
- 真的 duckd（A 線 PR #138）只核對了 `walk-status` 的格式（見 §3）；`walk-start` 要啟動上游 runtime 的步態 host，開發機沒有，沒跑。

## 1. 測試

| 範圍 | 檔案 | 結果 |
|---|---|---|
| 伺服器：三個方向換成速度、拒絕其他方向與自訂速度、開始要確認、不續送、逾時不等、放開一定送、紀錄一次按兩筆、緊急停止送到走路中的 duckd、跨站請求擋下 | `robot/settings/tests/test_walk.py` | 25 項通過 |
| 設定頁全部 | `robot/settings/tests/` | 224 項通過 |
| 無頭瀏覽器（桌機 1280、手機 375／390） | `robot/settings/tests/web/check_settings.cjs` | 189 項通過（走路 38 項） |

無頭瀏覽器裡走路的檢查（全部對假 duckd）：

- 沒在走時三顆按鈕鎖住並寫出原因；交接完成後步態是暫停的，還是鎖住，要按「繼續踏步」才解鎖。
- 開始前的確認框寫明：人要在旁邊、啟動的約 1 秒腿會變軟（kp 降到 2）、著地時要扶著。
- 按住時每 0.1 s 續送（450 ms 內至少 3 筆）；`pointerup`、`pointercancel`、`pointerleave`、視窗 `blur`、`visibilitychange` 變 hidden、另一根手指碰到別處，**每一種**都會送 `walk_release`，之後 500 ms 內沒有再送 `walk_hold`。
- 一筆超過 400 ms 沒回應（假 duckd 故意睡 1 秒）：只送過那一筆、停止送、送了放開、顯示原因。被別的來源（`local_cli`）占著：只送一筆、顯示誰在控制。
- 鍵盤（Enter、按住空白鍵）不會送 `walk_hold`。
- 頂端「暫停走路」→ 步態暫停、按鈕鎖住；頂端「緊急停止」→ 假 duckd 標記緊急停止，按鈕鎖住並寫出原因；「結束走路」→ 回到 idle。
- 變更紀錄寫成「按住「前進」：開始」「放開「前進」：已送停止・按了 0.46 秒、送了 5 筆（放開）」。
- 手機 375：沒有水平捲動、按鈕 ≥ 80 px 高；捲到頁面最下面時「暫停走路」「緊急停止」還在畫面裡；點頂端的暫停有效；提示訊息不攔下手指。

## 2. 截圖

桌機：交接完成、步態暫停中（按鈕鎖住）

![](img/walk-controls-2026-12-04/walk-desktop-paused.png)

桌機：按住「前進」（假 duckd 回報的速度 0.15、控制者是操作頁）

![](img/walk-controls-2026-12-04/walk-desktop-holding.png)

手機 375：頂端的暫停與緊急停止、三顆按鈕

![](img/walk-controls-2026-12-04/walk-phone-top.png)

手機 375：捲到最下面（變更紀錄），暫停與緊急停止還在

![](img/walk-controls-2026-12-04/walk-phone-bottom.png)

## 3. 和真的 duckd 的介面（A 線 PR #138，合併後）

- 讀程式核對：`walk-status` 回 `walk_session.WalkSession.status()` 的欄位（`state`、`reason`、`since`、`suspended`、`fake`、`owner`、`preempted`、`pid`、`gait`、`bye`、`result`、`events`），`gait` 是步態 host 最後一則 `status`（`gait_host_main.GaitBridge.status`）。設定頁取用的欄位都在裡面（`walk.py` 的 `GAIT_KEYS`）。`walk-hold` 被搶占時回 `{ok: false, error, owner}`，頁面顯示 `owner`。頁面送的 `walk-hold`、`walk-release` 不帶 `source`，duckd 預設為 `operator_page`。
- 實際跑：開發機上用真的 duckd（`--body mock --legs`）＋真的設定頁。duckd 在模擬身體時**不建立**走路交接（`__main__.py` 只在非 mock 時建 `WalkSession`），所以只驗證到「不能走」這條路：`walk_status` 回 `supported: false` 與 duckd 的原話「這個 duckd 沒有走路交接（要用 --legs 啟動；ADR-0022）」，`walk_hold`／`walk_start`／`walk_pause` 都照實拒絕，`walk_release` 回 `released: false`。可以走的那一條路只對假 duckd 測過。

## 4. 還沒驗證

- 真的步態 host（上游 `RLWalk`）在 Pi 上收到 `walk-hold`、放開後 0.3 s 內停：照[走路測試流程](../walk-test-plan.md)，先 `--fake`、再架高、再著地扶著，使用者在場才做。
- 手機上真的手指：放開、滑出按鈕、兩指、來電或切 App、螢幕關掉時有沒有停。
- Wi-Fi 不穩時的延遲：頁面每 0.1 s 一筆、400 ms 逾時；家裡 Wi-Fi 的實際來回時間還沒量。
