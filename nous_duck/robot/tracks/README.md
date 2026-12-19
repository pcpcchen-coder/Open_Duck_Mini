# 履帶台架工具（duck_tracks）

狀態：**單元測試＋模擬匯流排**。**沒有實機**：舵機還沒到貨（2026-12-07），這裡沒有任何一行在真的 STS3215 上跑過。

用途：[履帶底盤評估](../../hardware/tracks/README.md)第一階段的台架測試。兩組 TPU 履帶，各由一顆 Feetech STS3215-C001（7.4 V、1:345）改成輪模式，直接帶驅動鏈輪。車上放配重（或讓鴨子坐上去），**用筆電透過 USB 舵機驅動板控制**。

- 不在鴨子的 Pi 上跑、不經過 duckd、沒有 duck-link，也不經過 Nous。
- 不改上游檔案，不 import `nous_duck/tools/`：需要的 STS 協定從 [`tools/servo_bench.py`](../../tools/servo_bench.py) 複製到 `duck_tracks/sts.py`，註解寫了出處。

## 安裝

Python 3.10 以上。

```bash
cd nous_duck/robot/tracks
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt     # 只要跑工具的話 requirements.txt 就夠
python -m duck_tracks --help
```

不接硬體試用：每個子指令都可以加 `--sim`（模擬匯流排，畫面第一行會印「模擬匯流排（mock），不是實機」）。不同次執行要共用同一組模擬舵機，加 `--sim-state 檔名.json`：

```bash
python -m duck_tracks setup --sim --sim-state /tmp/sim.json --yes
python -m duck_tracks run   --sim --sim-state /tmp/sim.json --vx 0.1 --seconds 3
python -m duck_tracks run   --sim --sim-state /tmp/sim.json --vx 0.1 --seconds 5 --sim-fault stall:41@1   # 看堵轉保護
```

## 檔案

| 檔案 | 內容 |
|---|---|
| `duck_tracks/sts.py` | 最小的 Feetech STS 協定：封包、校驗碼、PING／READ／WRITE、SYNC_WRITE（0x83）、序列埠挑選 |
| `duck_tracks/wheel.py` | 位址、速度 sign-magnitude 編碼、rpm↔steps/s、回讀解碼（位置、速度、負載、電壓、溫度、狀態、電流）、進出輪模式、位置展開 |
| `duck_tracks/drive.py` | 差速運動學、左右安裝正負號、速度上限、加減速斜坡、緊急停止、指令期限（deadman） |
| `duck_tracks/odom.py` | 位置增量 → 履帶距離 → 平面位姿；有陀螺儀用陀螺儀算轉角 |
| `duck_tracks/safety.py` | 停車條件（溫度、電壓、狀態位元、堵轉電流、匯流排失敗） |
| `duck_tracks/rig.py` | 台架迴圈：讀回 → 安全 → 斜坡 → 寫速度 → 里程 → 紀錄；Ctrl-C 與停車流程 |
| `duck_tracks/sim.py` | 模擬串列埠（mock）：兩顆以上 STS3215 的記憶表與輪模式動態、故障注入 |
| `duck_tracks/__main__.py` | CLI |
| `tests/` | pytest，不需要硬體 |

## 參數（都是常數或 CLI 選項，可以改）

| 參數 | 預設 | 來源 |
|---|---|---|
| 驅動鏈輪等效半徑 | 22.92 mm（18 齒 × 節距 8 mm ÷ 2π；轉一圈履帶走 144 mm） | `hardware/tracks/cad`（節線＝履帶中性面），`drive.py` |
| 兩條履帶中心距 B | 234.4 mm（履帶中心 y ±117.2；2026-12-12 縮窄前 274.4） | `hardware/tracks/cad/stl/parts.json` 的 `track_gauge_B_mm`，`drive.py` |
| 左／右舵機 ID | 40／41（拆腿版是沿用右踝 14、左踝 24 用 `setid` 改成 41、40，使用者 2026-12-19；避開鴨子關節用的 10–33；`--left`／`--right` 給 10–33 會被拒絕，除非加 `--allow-duck-ids`。鴨子坐車時履帶和腿可能接在同一條匯流排，把腿的舵機改成輪模式會讓腿整圈轉。[拆腿版](../../hardware/tracks/cad/README.md#拆腿版)可以拿拆下來的腿部舵機（原本 ID 12～14、22～24）用 `setid` 改成 40／41；髖 yaw、髖 roll（10、11、20、21）還在匯流排上） | `--left`、`--right`；沒給就讀[這台車的校正檔](#這台車的校正檔左右-id安裝正負號) |
| 左／右安裝正負號 | **這台車：−1／+1**（2026-12-19 實機 T3 使用者目視：給正速度時左 40 往後、右 41 往前，左右沒有裝反；T4 用這組值 `run --vx`、`--yaw` 方向都對），寫在校正檔。沒有校正檔時的預設 +1／−1 是鏡像安裝的猜測，這台車兩邊都相反 | `--left-sign`、`--right-sign` ＞ 校正檔 ＞ 預設值（會警告「方向未校正」） |
| 速度上限 | 3400 steps/s ≈ 49.8 rpm ≈ 0.120 m/s | `--max-steps`；STS3215 7.4 V 空載約 52 rpm（評估 §5） |
| 加速度 | 0.5 m/s² | `--accel` |
| 減速度 | 1.0 m/s²（停止、緊急停止、deadman 都用） | `--decel`；評估推算 3.9–4.9 m/s² 可能往前翻 |
| 指令期限 | 0.5 s（`drive` 用 `--hold`，預設 3 s） | `--deadman` |
| 控制週期 | 20 Hz | `--rate` |

## 子指令

所有會讓舵機轉的指令（`run`、`drive`、`sweep`、`heat`、`calibrate`）開始前都會印出「要做的事」、速度上限、斜坡、停車條件，以及：**Ctrl-C 會照減速斜坡停下並關扭力**；斜坡途中再按一次 Ctrl-C 就直接關扭力（輪模式關扭力＝履帶滑行，不會急煞）。結束時一律關扭力，並回報「停下」「扭力關」是否有讀回確認。開始前會檢查兩顆都在輪模式，不是就拒絕（不會自己改模式）。

這幾個指令都可以加 `--log 路徑`：每個控制週期一筆，副檔名 `.csv` 寫 CSV，其他寫 JSONL。欄位包含指令、斜坡後速度、每顆的位置（原始與展開）、回讀速度、負載、電流、電壓、溫度、狀態位元、里程、警告、停車原因。

| 指令 | 做什麼 |
|---|---|
| `ports` | 列出序列埠，標出可能是舵機板的（CH343 等） |
| `scan [--ids 40,41]` | 掃描匯流排（預設 0–253），只讀，印出型號、模式、扭力開／關（讀不到就印「扭力讀取失敗」，不當成關）、位置、電壓、溫度、狀態 |
| `setid --from 1 --to 40` | 改 ID。預設**匯流排上一次只接一顆**；會先掃描確認只有一顆、核對 `--from`；目標在 10–33 要加 `--force`。流程：解鎖 → 寫 ID → ping 新 ID → 上鎖 → 讀回 → 確認舊 ID 已經 ping 不到。任何一顆扭力開著、`--from` 電壓 < 6.0 V 就拒絕。全程不開扭力、不寫目標位置或速度 |
| `setid --from 14 --to 41 --allow-others` | 不拔線改 ID（2026-12-19 使用者選的做法）：匯流排上可以有其他舵機。`--from` 必填；`--from` 要有回應、`--to` 不能有回應；`--from` 是拆腿版留在身上的 10、11、20、21、30–33 一律拒絕（沒有旗標可以略過）。寫入前列出掃到的所有 ID、寫明「只會改 ID X → Y，其他不碰」，要輸入 `yes`。寫入只對 `--from`（解鎖、寫 ID）和新 ID（上鎖）定址，不廣播、不寫其他 ID；寫完確認舊 ID 不見了、其他 ID 都還在。順序同 `servo_console/tools/servo_swap_id.py` 的 `change_id`；任何一步失敗就停，印出失敗在哪一步和新舊 ID 現在有沒有回應 |
| `setup --left 40 --right 41 [--save-eeprom 檔案]` | 改成輪模式。先印出兩顆目前的模式、電壓、加速度暫存器，以及**設定快照**（角度上下限、位置偏移、最大扭力、扭力限制、回應等級、電壓上下限、P/D/I、速度環、保護設定等，原始值）；看起來像當關節時留下的設定會印 ⚠，工具不自己改；模式暫存器不是 0 或 1 拒絕；`--save-eeprom` 把快照存成 JSON；電壓 < 6.0 V 拒絕；**要輸入 `yes`** 才寫 EEPROM（`--yes` 略過，測試用）。每顆：速度 0 → 扭力關 → 解鎖 → 寫模式 1 → 上鎖 → 讀回模式、鎖、扭力；不符就報錯，不假裝成功。印出原本的模式，請記下 |
| `restore` | 改回位置模式（0），同樣流程與讀回；另外把目標位置設成目前位置，之後別的程式開扭力時不會突然跳。要輸入 `yes` |
| `run --vx 0.1 --yaw 0 --seconds 3` | 定速跑一段時間（vx m/s 往前為正；yaw rad/s 逆時針為正），然後照斜坡停下、關扭力，印出里程 |
| `drive` | 鍵盤遙控，**每行按 Enter 送出**：`w`／`s` 加減速（每次 `--step-vx` 0.03 m/s）、`a`／`d` 左轉／右轉（每次 `--step-yaw` 0.3 rad/s）、空白或直接 Enter 停、`q` 結束。一次按鍵的指令維持 `--hold` 秒，沒有新按鍵就自動減速停下 |
| `sweep --steps 500,1000,…,3400 --hold 3 [--spin] [--reverse]` | 速度階梯（steps/s），每階後半段平均回讀速度、電流、負載與最高溫度，印成表 |
| `heat --minutes 10 --steps 2000 [--spin]` | 定速跑並每 `--every` 秒印溫度與電流。**直行會一直往前走，一定要架空或用 `--spin`**。≥ 65 °C 自動停 |
| `calibration [--write --left-sign -1 --right-sign 1 --source …]` | 看或寫[這台車的校正檔](#這台車的校正檔左右-id安裝正負號)。只碰檔案，不碰匯流排。`--write` 要給兩個正負號和來源（左右 ID 沒給就沿用檔案裡的，再沒有是 40／41），先印出要寫的內容、要輸入 `yes`，寫完讀回核對 |
| `calibrate --steps 1000 --seconds 5 [--side left\|right\|both]` | 直接對舵機下固定 steps/s（左右都用 +1，不套安裝正負號），加速完再等 0.5 s，然後用位置回讀算實際 steps/s 與 rpm，印「下指令 vs 實際」、比值、速度暫存器平均、位置往哪邊走。**履帶要架空** |

共用選項：`--calibration`（校正檔路徑，預設 `~/duck/tracks_calibration.json`）、`--port`（省略時自動找）、`--baud`（預設 1M）、`--timeout`、`--sim`、`--sim-state`、`--sim-ids`、`--sim-fault KIND[:ID][@秒]`（`noreply`／`stall`／`overheat`）、`--sync-write`（用 SYNC_WRITE 一次寫兩顆；沒有回應、沒有確認，**沒在實機測過**）。

## 這台車的校正檔（左右 ID、安裝正負號）

台架 CLI、控制台的履帶分頁、duckd `--tracks` 讀**同一份**：`~/duck/tracks_calibration.json`（`duck_tracks/calibration.py`），放在 `body_profile.json` 旁邊。

```json
{"left_id": 40, "right_id": 41, "left_sign": -1, "right_sign": 1, "source": "2026-12-19 實機 T3（單邊方向）＋T4（vx、yaw），使用者目視"}
```

- 上面就是這台車的值（2026-12-19 實機，A 線記錄、使用者目視）：
  - T3：40 在鴨子自己的左邊、給正速度往後轉；41 在右邊、往前轉；左右沒有裝反。
  - T4（架空，`--left-sign -1 --right-sign 1`）：`run --vx 0.05` 3 s 兩條都往前；`run --yaw 0.3` 3 s 左後右前＝原地左轉（逆時針為正，符合定義）。CLI 印的里程 +0.145 m、轉角 +50.6°（預期約 52°）是**架空時的輪速積分**，不是落地量測。
- **repo 和部署腳本都不會把它寫到 Pi**，也不會覆蓋已有的檔（`deploy_console.sh` 只在缺檔時提示）。要在 Pi 上執行（台架工具在 `~/duck/tracks-bench/`）：

  ```bash
  python -m duck_tracks calibration --write --left 40 --right 41 --left-sign -1 --right-sign 1 --source "2026-12-19 實機 T3（單邊方向）＋T4（vx、yaw），使用者目視"
  ```

- `left_id`／`right_id` 是鴨子**自己的**左、右。左右裝反時改 ID（例如 left 41、right 40），不要改正負號：改正負號只會讓直走對，原地轉向會顛倒。
- 五個欄位都必填，不認得的欄位也拒絕；正負號只能 ±1；ID 不能相同、不能是鴨子關節用的 10–33。
- **沒有這個檔、或讀不懂**：方向未校正。
  - 控制台：履帶分頁顯示原因，「履帶出力」和方向鍵都不能按；伺服器也拒絕出力（不只是頁面擋）。頭頸照常。
  - duckd：`drive-start` 回「方向未校正：…」，不開扭力、不寫速度。
  - 台架 CLI：照樣能用（它就是拿來校正的），用預設 +1／−1，開跑前印「⚠ 方向未校正」。校正檔**讀不懂**時，會讓舵機動的指令一律拒絕（不猜），`scan`、`setid` 照常。
- 改了校正檔：控制台、duckd 要重新啟動才會讀新的值（`sudo systemctl restart duckd duck-console`）。
- 驗證層級：讀檔、拒絕、套用正負號是單元測試＋模擬匯流排；校正值本身是實機觀察（T3）。

## 台架第一步（舵機到貨後）

拆腿版（2026-12-11 起的主線，[ADR-0026](../../docs/adr/ADR-0026-tracks-legless-main-locomotion.md)）用拆下來的腿部舵機。完整的步驟、控制端的三種接法與通過條件見 [台架測試](../../hardware/tracks/bench-test.md)；下面是工具本身的流程。

1. 改 ID：
   - 新舵機：**一次只接一顆**，`scan` 看它是幾號（出廠是 1）。`setid --from 1 --to 40`，貼標籤；換另一顆 `setid --from 1 --to 41`。
   - 拆腿版（使用者 2026-12-19：驅動沿用右踝 14、左踝 24，已經裝在車上）：不用拔線，`setid --from 14 --to 41 --allow-others`、`setid --from 24 --to 40 --allow-others`。先停掉 duckd 和舵機控制台。詳見[拆腿與組裝](../../hardware/tracks/legless-assembly.md) §6。
   - 拆下來的關節舵機要記下原本的 ID（之後要改回去）。
2. 兩顆都接上，`scan --ids 40,41` 確認都在、電壓正常。
3. `setup --left 40 --right 41 --save-eeprom 檔案`，看清楚印出的原本模式和設定快照的 ⚠，輸入 `yes`。拆下來的關節舵機帶著當關節時的設定，⚠ 各項的意思見[台架測試](../../hardware/tracks/bench-test.md) T2。
4. **履帶架空**（車身墊高，履帶不碰地），先 `calibrate --steps 500 --seconds 5`，再 `calibrate --steps 1000`、`--steps -1000`：
   - 「比值」約 1.00：速度單位是 steps/s，和假設一樣。約 −1.00：單位對，但正速度時位置在減少，把 `wheel.py` 的 `POS_DIR_PER_SPEED_SIGN` 改成 −1。其他值：單位不同，改 `SPEED_UNIT_STEPS_PER_S`。
   - 眼睛看：正速度時兩條履帶各往前還是往後？往前的那邊正負號是 +1，往後的是 −1。也確認動的是鴨子**自己的**左邊還是右邊（只轉一邊時看）：左右裝反就改 ID，不改正負號。寫進校正檔：`calibration --write --left-sign … --right-sign … --source "日期、怎麼看的"`。
   - 也可以用手機計時數圈數，和印出的 rpm 互相核對。
5. 還是架空：`run --vx 0.05 --seconds 3`，確認兩條履帶都往前；`run --yaw 0.3 --seconds 3`，確認左履帶往後、右履帶往前（逆時針）。
6. 架空跑 `sweep`，看空載的速度—電流曲線；再放到地上、加配重，用 `--spin` 量原地轉的電流與負載（評估推算原地轉每側約 0.24 N·m、約 0.47 A）。
7. 地上直行與 `heat --spin` 量溫升（通過條件草案：溫度 < 60 °C）。
8. 用完要裝回鴨子：`restore`，再用 [`servo_bench.py`](../../tools/servo_bench.py) 把 ID 改回關節編號並對零位。

每一步都加 `--log` 留紀錄，量到的數字寫進 `nous_duck/docs/validation/`，並回頭修訂下面的門檻。

## 安全規則

| 規則 | 做法 |
|---|---|
| 減速斜坡 | 任何停止（`run` 結束、`drive` 停、Ctrl-C、安全條件、deadman）都照減速度（預設 1.0 m/s²）降到 0，不直接寫 0。評估推算急停減速度超過約 4 m/s² 會往前翻 |
| 加速斜坡 | 預設 0.5 m/s²；兩條履帶各自限制 |
| 速度上限 | 任一邊超過上限時兩邊等比例縮小（保持轉彎半徑） |
| 指令期限 | 0.5 s 沒有新指令就照斜坡停下（`drive` 用 `--hold`） |
| 溫度 | 任一顆 ≥ 60 °C 警告、≥ 65 °C 停 |
| 電壓 | 任一顆 < 6.6 V 停（目前一讀到就停，沒有濾掉瞬間壓降） |
| 狀態位元 | 舵機回報過熱、過載、電流任一位元就停；電壓、角度位元只警告 |
| 堵轉 | 電流 > 1.5 A 持續 1 s 就停 |
| 匯流排 | 連續 3 個週期讀取（或寫入）失敗就停；每次讀寫本身已重試 2 次 |
| 停車之後 | 鎖住，這次指令不再接受新的速度；停下後關扭力並讀回確認。不回應的那顆沒辦法確認時會明講「請直接切斷舵機電源」 |

門檻都是**初始值，待台架修訂**（常數在 `safety.py`、`drive.py`）。這些只是軟體保護：台架測試時手邊要能直接切斷舵機電源。關扭力之後履帶可以自由轉動，斜坡上車會滑走，第一階段請在平地。

## 沒有核對的地方

- **輪模式的速度單位**：steps/s（4096 steps＝一圈）。**2026-12-19 實機 T3 通過**（A 線，架空）：±500 單邊、±1000 兩邊 8 s，`calibrate` 的比值 1.00～1.01；位置回讀 ±2.11／±2.10 圈，使用者目視約半條履帶，沒有用秒表精算 rpm。
- **方向位元**：速度的 bit 15 是方向（sign-magnitude）。T3 的比值是正的，表示正速度時位置增加（`POS_DIR_PER_SPEED_SIGN` = +1 不用改）。這台車左右履帶往前／往後見上面的校正檔。電流的方向位元沒有另外核對。
- **位置回讀**：假設輪模式下在 0–4095 繞回；兩次讀取之間要小於半圈（3400 steps/s 時每 0.6 s 內要讀一次；20 Hz 足夠），超過半圈的增量會被標成不可靠。
- **改模式流程**：扭力關 → 解鎖 → 寫模式 → 上鎖 → 讀回，是保守做法。C001 是否一定要解鎖才能改位址 33、EEPROM 寫入次數上限，都沒查原廠文件。
- **舵機自己的加速度（位址 41）**：沒有寫，會疊加在軟體斜坡上；`setup` 會印出目前值。
- **設定快照的位址**（`wheel.py` 的 `SNAPSHOT_REGS`）：照記憶中的 Feetech STS 記憶體表。只有 P、D、I、模式、加速度、85 和 servo_bench 對得上，角度上下限、位置偏移、最大扭力、扭力限制等**沒有在實機核對**。輪模式會不會忽略角度上下限也沒查證：`calibrate` 時看位置能不能整圈繞回。
- **`setid --allow-others`**：只在單元測試＋模擬匯流排跑過，**實機還沒做**。同樣的定址改 ID 做法（解鎖 → 寫 ID → 用新 ID 上鎖 → ping 新舊 ID）2026-12-10 用 `servo_console/tools/servo_swap_id.py` 在實機做過一次（13 ↔ 31，全部舵機都接著），但那是另一支工具，不能算 `setid` 已實機驗證。模擬匯流排沒有模擬兩顆同 ID 撞在一起的回應，那個情況靠「`--to` 已在線就拒絕」和「寫完舊 ID 還有回應就報錯」擋。
- **一次讀 56–70（15 bytes）**：和 Feetech SDK 的回讀做法相同（記憶中），沒在實機試過；servo_bench 在實機上只做過 1–2 bytes 的讀取。
- **SYNC_WRITE**：沒在實機上跑過，預設不用。
- **電流單位** 6.5 mA 沒有用電表校正；狀態位元的意義取自 servo_console 的整理，STS3215 官方表沒找到。
- **模擬器**和 `wheel.py` 用同一套單位與方向假設，所以模擬通過**不能**證明單位或方向正確。模擬的動態（時間常數、電流、溫升）是挑來讓測試跑得起來的數字，不代表真實舵機。
- **里程**量的是鏈輪轉了多少，履帶打滑、跳齒都不算；轉角在沒有陀螺儀時由左右差估計，滑移轉向會打滑，**不準**。筆電台架沒有 IMU，所以 CLI 印的轉角都是不準的那種。

## 尚未做的事

- 沒有接進 duckd：鴨子身上的差速驅動後端、`walk` 指令從 `unsupported` 變成可用，是評估的第二階段。
- 沒有 duck-link：不能從 Nous 控制，也不回報給 Nous。
- 沒有 IMU（陀螺儀）輸入的 CLI；`Odometry` 已經支援 yaw rate 輸入，等接上 IMU 再用。
- 沒有傾角保護（快翻倒時停車），要等有 IMU。

## 測試

```bash
# 在 repo 根目錄
python -m pytest nous_duck/robot/tracks/tests -q
```

CI：`.github/workflows/nous-duck-ci.yml` 的 `robot-tracks` job 跑同一組測試（Python 3.13）。

涵蓋：封包與速度編碼、進出輪模式的寫入順序與讀回（含讀回不符、不回應）、左右正負號、校正檔（讀檔、各種壞檔、命令列＞校正檔＞預設值、`calibration --write`）、斜坡（含停止與緊急停止都不超過減速度）、deadman、里程、各安全條件、Ctrl-C 流程、CLI 用 `--sim` 跑 `setup` → `run` → `restore`、`setid`（含 `--allow-others`：10 顆在線改 14 → 41、24 → 40，其他 ID 的記憶表完全沒變、寫入紀錄只有對 `--from` 和新 ID 的三筆；`--to` 已在線、`--from` 不在線、沒給 `--from`、扭力開著、低電壓、留在身上的關節、寫完其他 ID 不見都拒絕或報錯）、`setup` 的設定快照與警告、`calibrate`、`sweep`、`heat` 與故障注入。
