# ADR-0022：走路時 duckd 與步態 host 交接舵機匯流排

- 狀態：**草案**（2026-12-04，A 線）。程式只驗證到**假硬體**（單元測試）；實機要等使用者週末在場（[走路測試流程](../walk-test-plan.md)）。
- 相關：[ADR-0009](ADR-0009-duck-link-transport-and-command-bridge.md) §2.3～§2.7（步態 host、仲裁器、緊急停止、電壓）、[ADR-0014](ADR-0014-duckd-head-direct-and-single-process.md) §G（保持扭力時要有人監看）、[ADR-0016](ADR-0016-navigation-core-and-sim-findings.md) §3.1（走路時頭要回正）、[ADR-0019 補充 2026-12-03](ADR-0019-duck-settings-page.md)（匯流排借給舵機控制台）、[ADR-0020](ADR-0020-crouch-and-stand.md)（腿出力的規則）。

## 1. 背景

- duckd 是常駐程式，平常握著舵機匯流排（頭；`--legs` 時也管腿）。
- 走路用上游的 `RLWalk`（鎖定 commit `376de65`），由步態 host（`duckd/gait_host.py`）在**另一個程序**裡載入，不改上游的檔案（ADR-0009 §2.4）。上游自己開匯流排、自己讀 IMU 與足底開關。
- 同一條匯流排同一時間只能有一個程式開（`/dev/ttyACM0`）。目前沒有交接流程。

唯讀查閱上游 `376de65` 的事實（`scripts/v2_rl_walk_mujoco.py`、`mini_bdx_runtime/rustypot_position_hwi.py`）：

1. `RLWalk.__init__` 會呼叫 `start()`：設定 kp（腿 `pid[0]`，預設 30；頭 8）、`hwi.turn_on()`。`turn_on()` 先把 14 顆的 kp 降到 **2**、等 1 秒、送 `init_pos`（腿＝站姿，**頭四軸＝0**）、再等 1 秒、最後把 kp 調回去。**所以步態 host 啟動時，大約 1 秒內 14 顆都非常軟**：著地時鴨子可能塌下去，頭會被拉回 0。
2. `start()` 在建立 IMU 之前，那段時間主迴圈還沒開始，我們的指令來源不會被呼叫。
3. 主迴圈 `run()` 是 `while True`，只接 `KeyboardInterrupt`；結束時停掉足底開關的執行緒，**不會關扭力**（沒有呼叫 `turn_off()`）。
4. 暫停時主迴圈每 0.1 秒還是會呼叫一次 `get_last_command()`，但不送舵機目標。
5. 上游會改 kp，結束後 kp 停在走路的值（腿 30、頭 8）。duckd 不寫 kp，所以走路之後頭比較軟，要等舵機控制台或重新上電才恢復。

## 2. 決定

### 2.1 誰握匯流排

同一時間只有一個程式握匯流排，由 duckd 的 `bus_lent` 記錄（和借給舵機控制台同一個欄位，ADR-0019 補充 2026-12-03）。借出期間 duckd 拒絕任何接手（`engage`、`engage-legs`、試播、自動接手）。

```text
duckd 握著（站姿，腿與頭出力）
  │  walk-start（本機；條件見 §2.2）
  ▼
準備：頭以限速回正（0°）→ 放開匯流排，扭力保持 → 啟動步態 host 程序
  │
  ▼
步態 host 握著（上游 RLWalk；以暫停狀態開始）
  │  正常結束：walk-stop → 速度歸零 → 兩腳著地 0.3 s → 暫停 → 結束主迴圈 → 關序列埠（扭力保持）
  │  異常：程序當掉／被殺／心跳斷 0.5 s
  ▼
收回：duckd 等序列埠空出來 → 重新接手頭與腿（先寫目前位置，不跳）→ 停在原地、繼續監看
```

### 2.2 開始走路的條件（`duckd-ctl walk-start`，只有本機入口）

- duckd 用 `--legs` 啟動，頭與腿都由 duckd 接手；姿勢是站姿（`posture.state == standing`），或者帶 `--suspended` 表示鴨子已經**架高**（腳不著地，姿勢不檢查）。
- 沒有緊急停止、沒有跌倒、沒有低電壓或過熱的 block。
- Pi 的 `vcgencmd get_throttled` 是 `0x0`（目前沒有欠壓或降頻）。讀不到就不開始，照實回報。
- 匯流排沒有借給別人。
- 使用者當下同意、人在旁邊（流程文件與 ADR-0020 的規則；程式只能檢查上面幾項）。

準備階段頭先以 duckd 的限速回正，再放開匯流排。因為上游 `turn_on()` 會用 kp 2 把頭拉回 0，先回正可以讓那一下沒有位移。

### 2.3 步態 host 和 duckd 之間的通道

- UNIX datagram socket，duckd 這一端在 `/run/duckd/gait-duckd.sock`，步態 host 那一端在 `/run/duckd/gait-host.sock`。每則是一個 JSON 物件，最大 2 KB（`duckd/gait_link.py`）。
- duckd → 步態 host，每 0.1 秒一次：`{"kind": "lease", "seq": n}`；另外有 `walk`（`vx`、`vy`、`yaw`、`ttl_ms`）、`stop`、`resume`、`estop`（附原因）、`finish`（結束走路）。
- 步態 host → duckd，每 0.1 秒一次：`{"kind": "status", "seq": n, "paused", "velocity", "fallen", "estop", "tilt_deg", "gyro_dps", "feet", "polls", "overruns"}`；結束前送 `{"kind": "bye", "reason": …}`。
- 雙方都有**租約**：0.5 秒沒收到對方的訊息就當作對方不在（見 §2.5）。

### 2.4 誰決定「要走」：指令來源（還沒決定）

第一次走路要用什麼下指令**還沒決定**（整合線 2026-12-04 已經問使用者）。候選：

| 來源 | 做法 | 狀態 |
|---|---|---|
| 操作頁「按住才走、放開就停」的按鈕 | 頁面按住時每 0.1 秒送一次 `walk`（ttl 0.3 s），放開或頁面斷線，ttl 到期就停 | **規劃中**，沒有 UI |
| 手把 | 在步態 host 程序裡讀（上游 `XBoxController`，ADR-0009 §2.4 第 3 項、§2.5 的緊急停止組合鍵） | **規劃中** |
| `duckd-ctl walk-cmd`（本機指令，給架高試跑用） | 一次一筆 `walk`，ttl 最多 3 s | 有實作（假硬體測過） |

程式裡指令來源是可以換的：duckd 只負責把「走路意圖」轉成通道上的 `walk`／`stop`，不管意圖從哪裡來（`duckd/walk_session.py` 的 `forward_walk()`）。手把是例外：它在步態 host 程序裡讀，因為要和主迴圈同一個執行緒，緊急停止才快。不論哪一個來源，**速度夾限、加速度限制、ttl、跌倒、緊急停止都在步態 host 的仲裁器裡**，來源沒辦法繞過。

### 2.5 結束與故障

| 情況 | 步態 host | duckd | 結果 |
|---|---|---|---|
| 正常結束（`walk-stop`） | 速度歸零 → 兩腳著地 0.3 s（逾時 2 s）→ 暫停 → 結束主迴圈 → 關序列埠，扭力保持 → 送 `bye` → 程序結束 | 等程序結束、序列埠空出來 → 重新接手頭與腿（先寫目前位置）→ 站著不動，繼續監看 | 站著 |
| 步態 host 當掉（程序不在了） | — | 等序列埠空出來 → 同上重新接手；最後一次回報是跌倒的話，標記 `fallen` | 站著，或標記跌倒 |
| 步態 host 卡住（程序還在，0.5 s 沒有 `status`） | — | SIGTERM → 1 s 後還在就 SIGKILL → 同上收回 | 同上 |
| duckd 不在了（0.5 s 沒有 `lease`） | 速度歸零 → 暫停（扭力保持，站著），**繼續跑主迴圈並監看**（暫停時讀電壓，ADR-0009 §2.6）；duckd 回來重新送 `lease` 後才接受新的 `walk` | 重啟後看到 `/run/duckd/gait.pid` 的程序還在，把匯流排記為借給步態 host，重新連上通道（**規劃中**，見 §4） | 暫停，站著 |
| 緊急停止 | 照 ADR-0009 §2.5：速度立即歸零、暫停、**扭力保持**、鎖住 | 轉送本機的 `estop`；收回後 duckd 的緊急停止規則照舊 | 凍結姿勢 |
| 跌倒（§2.6） | 照 ADR-0009 §2.7：速度歸零、暫停、拒絕移動；回報 `fallen` | 收回後標記 `fallen`，要本機 `reset-fallen` | 暫停 |
| 低電壓（暫停時讀到 < 6.0 V） | 拒絕 `resume` 與 `walk` | 收回後由 duckd 的停放監看（ADR-0014 §G）接手 | 站著 |

收回後 duckd 不會自己讓鴨子蹲下或放鬆腿：站著時關掉腿的扭力會倒（ADR-0020）。放鬆腿要人扶著，用舵機控制台做。

### 2.6 走路時的頭

ADR-0016 §3.1 的模擬結果：走路時頭偏太多會讓步態停下或跌倒。第一次實機走路**頭固定在 0**：仲裁器在步態 host 裡把頭部目標夾在 0（`walk_head_range` 全部是 0）；之後要開放時再照 ADR-0016 的保守值（head_yaw ±0.3 rad，其他 0）。

## 3. 理由

- **為什麼不讓 duckd 直接跑 RLWalk**：ADR-0009 §2.3 的考量還在：步態要 50 Hz，duckd 有眼睛、WebSocket、語音轉送，會搶 GIL。步態 host 另開程序，當掉也不會帶走 duckd。
- **為什麼收回後要重新接手、不是放著**：步態 host 結束時扭力是開著的，鴨子站著。照 ADR-0014 §G，扭力開著就要有人監看。
- **為什麼收回時不讓鴨子蹲下**：異常結束時不知道鴨子的狀態（可能被人扶著、可能半倒）。原地停住最不意外，下一步讓人決定。

## 4. 後果與還沒做的

- 有實作、單元測試（假程序、假通道、MockBody）：`duckd/gait_link.py`（訊息格式與通道）、`duckd/walk_session.py`（duckd 端的交接狀態機，含本機緊急停止轉送）、`duckd/gait_host_main.py` 的 `GaitBridge`（步態 host 端：通道、租約、結束）、`duckd-ctl walk-start／walk-resume／walk-cmd／walk-pause／walk-stop／walk-status`。
- **整支步態 host 程式（`gait_host_main.main()`，載入上游、跑主迴圈）還沒有端到端跑過**：開發機沒有上游 runtime 的執行環境。週末在 Pi 上先用 `--fake`（假的舵機、IMU、足底開關）跑一次交接，再架高。
- **規劃中**：duckd 重啟後接回還在跑的步態 host（目前 duckd 重啟時若看到 pidfile 的程序還在，只拒絕接手並在 status 說明，不會重新連上通道）；操作頁按鈕與手把兩種指令來源；duck-link 的 `walk` 接到步態 host（`capabilities.walk` 仍是 `unsupported`）。
- 步態 host 用的是上游的序列埠介面（rustypot），讀不到 duckd 那邊的偏移以外的設定（例如設定頁「舵機」區的腿部上下限）：**走路時腿的上下限是上游策略自己的，設定頁的值不適用**。
- kp 在走路之後停在上游的值（§1 第 5 項）。
- 實機驗證照[走路測試流程](../walk-test-plan.md)：先架高、再著地扶著、最後慢走。
