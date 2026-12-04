# 走路測試流程：第一次實機試走（2026-12-05、12-06 週末）

- 寫的人：A 線，2026-12-04。**這份是計畫，一步都還沒做。**
- 對應：[走路前提清單](walk-prerequisites.md)、[ADR-0022 交接](adr/ADR-0022-walk-bus-handoff.md)、ADR-0009 §2.5～§2.7（仲裁器、緊急停止、電壓）、ADR-0016（走路時頭要回正）、ADR-0020（腿出力的規則）。
- 每一步都要**使用者在場、在 A 線的對話裡當下同意**才做。一步沒過就停，不跳下一步。
- 做完每一步，結果寫進 `docs/validation/walk-first-2026-12-0X.md`（數字、照片檔名但照片不進 repo、使用者原話）。

## 0. 開始之前

| 項目 | 怎麼做 | 通過條件 |
|---|---|---|
| **先裝新頭殼** | 使用者裝好 I 線的新頭殼再試走：頭殼會改變質量與重心，先試走再換頭殼等於要重來 | 裝好、線束整理好 |
| 秤重 | 秤整隻鴨子（含電池、新頭殼） | 數字記下，給 C 線重跑模擬 |
| 電池 | 充飽；`duckd-ctl status` 讀電壓 | ≥ 7.8 V（8.1 V 以上會觸發部分舵機的電壓旗標，見第 3 項） |
| Pi 供電 | `vcgencmd get_throttled` | **`0x0`**。不是 `0x0` 就不開始（11-28 出現過 `0x50005`）；`walk-start` 也會檢查「現在」的位元 |
| 服務 | `systemctl is-active duckd duck-console` | duckd active；舵機控制台沒有連著匯流排 |
| 場地 | 平地、周圍 1 m 內沒有東西；架高用的箱子或支架 | — |
| 誰按停 | 見 §1 | 使用者知道怎麼停 |

C 線的模擬結果（**等 C 線提供；這裡留位置**）：
- 起步門檻：前進 vx ≥ **（C 線填）** m/s、原地轉 yaw ≥ **（C 線填）** rad/s（11-25 模擬是 0.10 m/s、0.6 rad/s）。
- 質量變化（新頭殼、秤到的重量）對步態的影響：**（C 線填）**。
- 建議的第一次指令大小與時間：**（C 線填）**。

## 1. 誰按停、怎麼停

指令來源還沒決定：操作頁「按住才走、放開就停」的按鈕，或手把，整合線在問使用者（ADR-0022 §2.4）。這個週末在決定之前用 **`duckd-ctl` 本機指令**（A 線在對話裡下），**每一筆最多 3 秒**，不續就停。

停的方法，由輕到重：

1. **使用者說「停」**：A 線立刻下 `duckd-ctl walk-pause`。速度歸零、兩腳著地後暫停，扭力保持。
2. **A 線自己看到停止條件**（每一步寫在下面）：同上。
3. **沒反應或狀況不明**：`duckd-ctl estop`，緊急停止會轉給步態 host：速度立即歸零、暫停、**扭力保持**、鎖住（ADR-0009 §2.5）。
4. **使用者的手**：使用者一直站在鴨子旁邊，手在鴨子兩側但不碰，要倒時直接抱住。這是最快的停法，比下指令快。
5. **最後手段：關舵機電源**。鴨子會整個軟掉，要先用手抱住鴨子再關。

機身緊急停止按鈕（ADR-0009 §2.5）還沒裝。

## 2. 不碰舵機的檢查（走路前提 1～3）

### 2.1 陀螺儀方向（第 1 項，約 1 分鐘）

```bash
ssh duck-pi4 'cd ~/duck/Open_Duck_Mini_Runtime/scripts && ~/duck/runtime-venv/bin/python ~/duck/duckd/tools/gyro_direction_check.py'
```

使用者照提示拿著鴨子做四個動作：靜止、往前低頭、往左倒、原地往左轉。

- **通過**：四項都 ✓（軸向、正負號、單位都對，加速度計交叉檢查也對）。
- **沒過**：**不能走**，因為上游步態策略的觀測值有陀螺儀，方向錯了策略會亂。照結果改 `duckd/imu_mount.py` 再測。`duckd/fall.py` 的「快倒了」預警在這項通過前只回報，不拿來做決定。

### 2.2 站姿和上游模型對照（第 2 項）

1. 使用者扶著鴨子；用舵機控制台擺到「站姿」（或在設定頁借出匯流排給控制台）。
2. 控制台按「釋放硬體」（扭力保持），然後：

```bash
ssh duck-pi4 '~/duck/runtime-venv/bin/python ~/duck/duckd/tools/stance_vs_model.py'
```

3. 拍兩張照片（正面、側面），看腳掌是否平貼、左右是否對稱。照片不進 repo，只記檔名與觀察。

- **通過**：每一軸和模型差 ≤ 2°，左右不對稱 ≤ 3°，腳掌目視平貼。
- **沒過**：調零點（舵機控制台的偏移功能，要人在場），再量一次。

### 2.3 舵機電壓上限（第 3 項，唯讀）

匯流排要空著（duckd `duckd-ctl rest`，控制台釋放）：

```bash
ssh duck-pi4 '~/duck/runtime-venv/bin/python ~/duck/duckd/tools/servo_voltage_limits.py'
```

- 看「位址核對」：要是「一致」，讀到的上限才可信。
- 最高輸入電壓 < 8.4 V 的舵機：剛充飽時會亮電壓旗標。**這個週末不改 EEPROM**（改設定是另一個決定，要使用者同意、另外寫紀錄）。旗標本身不會讓舵機停止，但要知道它的來源。

## 2.4 交接演練（假硬體，不碰舵機）

步態 host 整支程式在開發機上沒跑過（沒有上游 runtime 的執行環境），所以先在 Pi 上用假硬體跑一次交接。duckd 照樣放開匯流排、啟動步態 host；步態 host 用假的舵機、IMU、足底開關（`gait_fakes`），**舵機不會動**，但 duckd 放開匯流排時腿與頭的扭力保持：鴨子要站好或架高、人在旁邊。

```bash
ssh duck-pi4 '~/duck/duckd/duckd-ctl walk-start --suspended --fake'
ssh duck-pi4 '~/duck/duckd/duckd-ctl walk-status'   # walking、gait.imu true
ssh duck-pi4 '~/duck/duckd/duckd-ctl walk-resume && ~/duck/duckd/duckd-ctl walk-cmd --vx 0.05 --duration 1'
ssh duck-pi4 '~/duck/duckd/duckd-ctl walk-stop && sleep 3 && ~/duck/duckd/duckd-ctl walk-status'   # idle、result.ok
```

- **通過**：`walking` 出現、`walk-stop` 後 `result.ok`、duckd 重新接手（`status` 的 `engaged`）。也試一次「步態 host 當掉」：`walking` 時 `kill -9` 它的 PID，duckd 要自己收回。
- **沒過**：A 線看 `journalctl -u duckd` 與步態 host 的輸出修程式，不進 §3。

## 3. 架高試跑（第 5 項）

**目的**：在腳不著地的情況下，確認交接、步態 host 的主迴圈、關節輸出、足底開關的反應。

準備：鴨子架高，身體放在箱子或支架上，**兩腳懸空**，腳能自由擺動、不會踢到支架。

```bash
ssh duck-pi4 'sudo systemctl set-environment DUCKD_TEST_ARGS=--legs && sudo systemctl restart duckd'   # 這次開機用 --legs（試完要 unset-environment）
ssh duck-pi4 '~/duck/duckd/duckd-ctl engage && ~/duck/duckd/duckd-ctl engage-legs'
ssh duck-pi4 '~/duck/duckd/duckd-ctl walk-start --suspended'
```

`walk-start` 之後：頭先回正，duckd 放開匯流排，步態 host 啟動。上游 `RLWalk` 啟動時，**14 顆 kp 會降到 2 約 1 秒**，再移到預備姿勢（ADR-0022 §1）。架高時腳會往下垂一點再回來，屬於正常。

接著：

1. `walk-status`：`state` 變成 `walking`，`gait.paused` 是 true，`gait.imu` 是 true。
2. `walk-resume`：原地踏步（腳在空中擺）約 10 秒。
3. `walk-cmd --vx 0.05 --duration 2`，再 `--vx 0.10 --duration 2`。
4. `walk-pause` → `walk-stop`：duckd 收回匯流排並重新接手，`walk-status` 的 `result.ok` 是 true。

| 看什麼 | 通過條件 | 停止條件（馬上 `walk-pause`；沒反應就 `estop`） |
|---|---|---|
| 交接 | `walking` 在 25 秒內出現；`walk-stop` 後 `result.ok`，duckd 重新接手 | 交接卡住、`failed` |
| 關節 | 兩腳對稱地擺動，沒有撞到支架或彼此，沒有異音 | 撞到、卡住、異音、抖動 |
| 足底開關 | 懸空時兩腳都是「沒踩下」（`gait.feet` 兩個 false） | — |
| 主迴圈 | `gait.polls` 一直在增加；上游印的「Policy control budget exceeded」很少 | 一直超時 |
| 頭 | 全程在 0 附近（ADR-0016） | 頭亂動 |
| 電壓、溫度、Pi | 暫停時讀電壓 ≥ 6.6 V；舵機 < 50°C；`get_throttled` 還是 `0x0` | < 6.6 V、≥ 55°C、throttled 不是 0 |

**失敗時怎麼收**：`walk-stop`，或步態 host 當掉時由 duckd 自己收回（ADR-0022 §2.5）。收回後鴨子在支架上、腿出力，用舵機控制台放鬆腿（要先扶好）。

## 4. 著地、扶著，原地踏步（第 6 項前半）

**前提**：§3 全部通過，使用者同意。

準備：鴨子用舵機控制台或 duckd 站好，放在平地上。使用者**雙手圍在鴨子兩側**，不碰但隨時可以抱住。

1. `walk-start`（**不加** `--suspended`；duckd 會檢查是不是站姿）。**啟動的 1 秒 kp 2 期間，使用者用手輕輕扶住鴨子的身體**，因為腿會變軟。等 `walk-status` 顯示 `walking` 再放開一點。
2. `walk-resume`：原地踏步 10 秒（不送 `walk-cmd`）。
3. `walk-pause` → `walk-stop`。

| 看什麼 | 通過條件 | 停止條件 |
|---|---|---|
| 平衡 | 原地踏步 10 秒，`gait.tilt_deg` < 15°，沒有 `falling` | 傾角 > 20°、`falling` 出現、使用者覺得要倒 |
| 足底開關 | 兩腳輪流踩下、離地（`gait.feet` 交替） | 一腳一直沒踩下（線又斷了？） |
| 滑動 | 沒有明顯原地打轉或滑走 | 滑超過 10 cm |
| 電壓、溫度 | 同 §3 | 同 §3 |

**失敗時怎麼收**：使用者抱住；`walk-pause`。倒了的話，`gait.fallen` 為 true，收回後 duckd 標記 `fallen`；扶正後在本機 `duckd-ctl reset-fallen`。

## 5. 慢走（第 6 項後半）

**前提**：§4 通過，使用者同意。跌倒偵測（第 7 項）的程式已經接上（`duckd/fall.py`，步態 host 每圈判斷），但**實機沒有跌倒過**，門檻是初始值。所以這一步使用者的手仍然要在旁邊。

1. 同 §4 的第 1、2 步（站好、原地踏步幾秒）。
2. `walk-cmd --vx <C 線建議的值> --duration 2`，總共走約 1 m，每一筆之間看一次 `walk-status`。
3. 停：`walk-pause` → `walk-stop`。

| 看什麼 | 通過條件 | 停止條件 |
|---|---|---|
| 前進 | 2 秒內往前移動 ≥ 10 cm，方向大致直 | 原地不動（指令低於起步門檻）、偏向一邊超過 30° |
| 平衡 | 同 §4 | 同 §4 |
| 指令 | 每一筆到期就停（ttl） | 到期還在走 |

**失敗時怎麼收**：同 §4。

## 6. 結束之後

- `walk-stop`，確認 duckd 收回、重新接手（`walk-status.result.ok`）。
- 鴨子站著時腿是出力的，要有人看著（ADR-0014 §G 的停放監看只管頭）。不用了就扶著鴨子，用舵機控制台放鬆腿，或蹲低後放鬆。
- 換回平常的 duckd 啟動方式（沒有 `--legs`）：`sudo systemctl unset-environment DUCKD_TEST_ARGS && sudo systemctl restart duckd`（重啟時頭會先放到休息姿勢再放鬆；腿不受影響，要先處理好腿）。
- **頭的 kp 會停在上游的 8**（ADR-0022 §1 第 5 項）：頭比平常軟，重新上電後恢復。
- 寫驗證紀錄，告訴整合線與 C 線結果（數字給 C 線比對模擬）。

## 7. 還沒準備好、這個週末不做的

- 操作頁按鈕、手把：指令來源未決定（ADR-0022 §2.4）。
- duck-link 的 `walk`（Nous 叫鴨子走）：`capabilities.walk` 仍是 `unsupported`。
- duckd 重啟後接回還在跑的步態 host：規劃中。
- 放手自己走：要等跌倒偵測在實機看過、指令來源決定之後。
