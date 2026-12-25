# C 線進度：模擬與導航

分支：`claude/duck-c-sim-nav-2e1cfa`。目錄：`nous_duck/sim/`、`nous_duck/robot/navigation/`。
這條線**完全在 Mac 上以模擬完成**，沒有碰 Pi 與實體鴨子。下面所有數字都是**模擬值**。

| Step | 內容 | 狀態 | 驗證層級 |
|---|---|---|---|
| C1 | MuJoCo 全身走路模擬 | 完成 | 模擬（＋單元測試） |
| C2 | 走、停、轉的量測 | 完成 | 模擬 |
| C3 | 地圖格式與合成的家 | 完成 | 單元測試＋模擬 |
| C4 | 定位：AprilTag＋里程融合 | 完成（標籤觀測是幾何合成的 mock） | 單元測試＋模擬 |
| C5 | 路徑規劃與 `go_to` 任務 | 完成 | 單元測試＋模擬 |
| C6 | 回充 `return_home` | 完成（充電訊號是 mock；V 形導引沒模擬） | 單元測試＋模擬；實機卡硬體 |
| C7 | 禁區、門、迷路的保護 | 完成 | 單元測試＋模擬 |

## 2026-12-25：叫人起床與回充電座

全部是單元測試、假 duckd、合成畫面與平面模擬，**沒有上 Pi，沒有實機**；相關功能預設都關著。

| 已合併 | 內容 |
|---|---|
| [pcpcchen-coder/Open_Duck_Mini#427](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/427) | 回充電座的出發前檢查算進路上的標籤 |
| [pcpcchen-coder/Open_Duck_Mini#428](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/428) | 走到一半有人講話就停著等，最多 5 分鐘 |
| [pcpcchen-coder/Open_Duck_Mini#431](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/431) | 進了房間、被擋在目標點前面時就地叫（`room_reached`） |
| [pcpcchen-coder/Open_Duck_Mini#435](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/435) | 分不清在哪一間時不回報 `room_reached` |
| [pcpcchen-coder/Open_Duck_Mini#437](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/437) | 出發前檢查算進轉身誤差與抬頭時間 |
| [pcpcchen-coder/Open_Duck_Mini#438](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/438) | 對話停了 3 秒才接著走 |
| [pcpcchen-coder/Open_Duck_Mini#440](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/440) | 「我繼續走了」的 10 秒改算整段停車時間 |
| [pcpcchen-coder/Open_Duck_Mini#441](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/441) | 房間重疊時不在別間的門口叫人；少一張標籤的推算算進白停的誤差 |

**還沒完成**

- [pcpcchen-coder/Open_Duck_Mini#442](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/442)：座前看低標籤的姿勢（`dock_look`）與小標籤的誤差。審查中。
- [pcpcchen-coder/Open_Duck_Mini#426](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/426)：高 900 mm 的標籤立板。使用者說太大，停用，PR 停放。
- **充電座標籤**：使用者已把兩張 75 mm 貼在上椅背（[列印檔與貼法](../../../hardware/dock/tags/README.md)、[方案比較](../../validation/dock-low-tag-options-2026-12-25.md)）。實際尺寸還沒回報，鏡頭認不認得到還沒測。
- 導航、duckd、感知三邊都更新到鴨子上之前，不要在實機打開座前對位（`--errand-dock-align`）。
- 三邊都合併後，整段串接測試要有一條改用矮標籤。
- **房間重疊**：地圖只存房間的外接長方形，重疊時有的房間給不出 `room_reached` 或 `at_door`，半路被擋就不會叫人。要解決得讓地圖存房間的真正形狀。
- [pcpcchen-coder/Open_Duck_Mini#441](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/441) 審查後要補的：釘住「少一張照樣停下來」的測試、同方向少 3 張以上的算法、驗證紀錄「怎麼算」的舊敘述。

## 怎麼執行

```bash
cd nous_duck/sim
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/python -m pytest tests -q              # 預設測試組
.venv/bin/python -m pytest tests -q --runslow    # 連長時間的模擬測試一起跑
.venv/bin/python -m walk_sim --vx 0.15 --duration 10 --png --out walk_sim_out
.venv/bin/python -m walk_sim.measure --out ../docs/validation/data/walk-measure-2026-11-25.json
```

## C1 全身走路模擬（完成，模擬）

- `sim/walk_sim/model.py`：用 `mujoco.MjSpec` 讀上游 `robot.xml`（不改原檔），在記憶體裡補上浮動機身、IMU、
  舵機參數、鞋底碰撞、地板。參數來源寫在檔頭（Open_Duck_Playground `b9be205`，只取數值）。
- `sim/walk_sim/sim.py`：`WalkSim`，50 Hz，跑上游 `BEST_WALK_ONNX_2.onnx`。101 維觀測的組法對照
  runtime `376de65` 的 `v2_rl_walk_mujoco.py` 與 Playground 的 `mujoco_infer.py`，表格在檔頭。
- `python -m walk_sim`：無頭執行，輸出軌跡 CSV、截圖或短 GIF。
- 對照檢查：同一個控制迴圈換成 Playground 自己的場景 XML（唯讀、不進 repo），行為一致
  （站立、前進速度、起步門檻都相同量級），所以下面的現象來自策略本身，不是模型組錯。

結果：站得住（5 秒位移 < 3 cm）、指令 0.15 m/s 走直線實際約 0.115 m/s、8 秒不跌倒。

## C2 量測（完成，模擬）

完整數字在 `docs/validation/data/walk-measure-2026-11-25.json`，整理在驗證紀錄。重點：

1. **策略有起步門檻**：從站立開始，前進要指令 ≥ 0.10 m/s、後退要 ≤ −0.12 m/s、原地轉要 |yaw| ≥ 0.6 rad/s
   （+0.3 會起步、−0.3 不會），純側移只有 +0.2 m/s 會起步。低於門檻時鴨子留在原地、兩腳著地。
   前後速度達門檻時，同時加任何轉向都會起步（36 種組合 × 9 個相位全部起步）。
2. **實際速度比指令慢**：前進約 0.72～0.79 倍、後退約 0.35 倍、轉向約 0.6～0.9 倍。
3. **速度指令為 0 時不踏步**（模擬）：兩腳一直著地。ADR-0009 §2.5 假設的「原地踏步」在模擬裡沒有出現。
4. 起步到 90% 速度約 1.5 s／0.18 m；指令歸零後 0.5～0.7 s 內兩腳著地，滑行 2～4 cm。
5. 原地轉 90°：yaw 1.0 約 2.1 s、位移 5～10 cm；180° 約 4 s。
6. **頭部指令會影響步態**（runtime 的接法）：走路時 head_yaw ≥ 0.8 rad 或 head_pitch 大角度會讓步態停下來；
   neck_pitch ≥ 0.9 rad、head_yaw ≤ −1.0 rad 在模擬裡會跌倒。導航因此規定「走路時頭回正，停下才轉頭」。
7. ADR-0009 的加速度限制下穩定；40 個種子 × 60 秒隨機指令 × 6 種條件（含機身加 0.2／0.4 kg、摩擦 0.3），跌倒 0 次。
8. 里程：指令積分走約 4 m 後終點誤差 0.19～0.53 m、航向差 5～16°；步數估計在摩擦或舵機增益改變時誤差 0.6～0.9 m。

## C3～C7（完成，單元測試＋模擬；2026-11-25 深夜）

- 程式：`robot/navigation/duck_nav/`（導航核心，不依賴 MuJoCo）、`sim/nav_sim/`（接上 MuJoCo）。
- 測試：`robot/navigation/tests` 65 項通過、1 項 slow 跳過（Python 3.12 與 3.11 都跑過）；`sim/tests` 29 項通過、2 項 slow 跳過。
- 端到端：`cd nous_duck/sim && .venv/bin/python -m nav_sim.demo --trips 60 --seed 200`
  → 60 趟（充電座 → 房間 → `return_home`）60 趟成功、跌倒 0、離禁區最近 0.76 m、定位誤差最大 0.19 m。
  回充第一次就進捕捉範圍（±34 mm、±5°）50／60，其餘重試後成功；第一次進導引座的橫向偏差平均 +16.5 mm、標準差 16.8 mm、最大 45.4 mm。
  結果檔 `docs/validation/data/sim-nav-roundtrips-2026-11-25.json`，軌跡圖 `docs/validation/media/sim-nav-trips-2026-11-25.png`。
- 相機算圖＋OpenCV tag36h11 偵測器（`python -m nav_sim.tagcheck`）：9 個位置 13 次偵測，位置誤差平均 0.7 cm、最大 2.4 cm；mock 觀測比真的偵測器保守。
- 回充的橫向校正量 −29 mm（`duck_nav/data/dock_trim.sim.json`）是用種子 0～19 在模擬裡量的；實機要重量。
- 已知限制：倒退進座是盲退（鏡頭看不到充電座），靠陀螺儀航向與步態反應表；運動學 mock 加 8% 模型誤差時含重試成功率約 75%。

## 文件與收尾（2026-11-26 完成）

- 驗證紀錄：[`docs/validation/sim-nav-2026-11-25.md`](../../validation/sim-nav-2026-11-25.md)（全部是模擬；§9 列模擬與實機的差距）。
- README：[`sim/README.md`](../../../sim/README.md)、[`robot/navigation/README.md`](../../../robot/navigation/README.md)（含導航核心對外的 `SensorFrame`／`NavOutput` 介面與給 duckd 的接法）。
- [ADR-0016](../../adr/ADR-0016-navigation-core-and-sim-findings.md)（草案）：導航核心的作法，以及模擬對 ADR-0009／0004／0002／0011 的回饋。
- 協定提案：[`protocol/proposals/c-nav-mission-events.md`](../../../protocol/proposals/c-nav-mission-events.md)（`mission_failed` 原因代碼、事件資料欄位、`picked_up`）。沒有動 schema。
- `--runslow` 重跑（2026-11-26）：`sim/tests` 31 通過（54 秒）、`robot/navigation/tests` 66 通過（21 秒）。

## 要整合線更新的共用檔（我沒有動）

- `docs/adr/README.md`：加 ADR-0016。
- `docs/validation/README.md`：加 `sim-nav-2026-11-25.md`。
- `robot/README.md`：`navigation/` 那一列的狀態改成「導航核心可用（單元測試＋模擬），未實機」。
- `docs/companion/steps.md`：C1～C7 的狀態與驗證層級（見本檔最上面的表）。

## 沒做的

- 沒有背隙關節的模型（Playground 訓練時可選）；用 Playground 的背隙場景對照過，起步門檻現象相同。
- 沒有對照實機（實機還不能走）。
- 沒有做視覺慣性里程、太暗就不走、落差偵測、建圖工具、`find_person`／`follow_me`／`wait_here`。
- 沒有跟 A 線的 duckd 實際接起來（介面在 `robot/navigation/README.md`）。
- 充電座的 V 形導引與電氣行為沒有模擬。

## 需要你處理

- 實機能走之後，要重量一次 C2 的表（特別是起步門檻、速度比例、速度為 0 時是否踏步、頭部角度的安全範圍）。
  模擬裡頭部大角度會跌倒這件事，**在實機驗證前不要讓頭部在走路時轉到大角度**。
- ADR-0009 §2.5 的室內上限 vx 0.10 剛好是模擬裡前進的起步門檻、後退完全走不動：要不要調整，等實機量過再決定（ADR-0016 §3.1）。
- 回充盲退的精度：模擬裡 60 趟有 10 趟第一次沒對準（重試後成功）。要不要加硬體輔助（加寬 V 形座、充電座對面加一張標籤、朝後的感測器）由你決定（ADR-0016 §3.3）。
- 回充的橫向校正量要在實機上量（`duck_nav/data/dock_trim.sim.json` 的說明）。
- 家裡貼標籤時，走道盡頭的牆要貼一張：只貼側牆時沿著走道走會讀不到（ADR-0016 §3.4）。
- 審核 ADR-0016 與協定提案。
