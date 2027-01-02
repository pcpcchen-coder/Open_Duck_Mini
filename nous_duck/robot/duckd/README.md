# duckd：鴨子端常駐程式

狀態：**第一版**（2026-11-25），2026-11-29 更新。頭部、聽聲轉頭、喚醒轉送、對話時讓頭出力、蹲低／起立都在實機上跑過（各節寫了層級）；**走路沒有**，前提見[走路前提清單](../../docs/walk-prerequisites.md)。Pi 現在的服務與設定見 [Pi 現況快照](../deploy/pi4/pi-state-2026-11-29.md)。驗證層級逐項寫在[進度檔](../../docs/companion/progress/a-body.md)與[驗證紀錄](../../docs/validation/duckd-2026-11-25.md)；沒有寫「實機」的就是還沒在真的鴨子上驗證過。

## 職責

在 Pi 4 上常駐，依 [duck-link v0](../../protocol/README.md) 連到 Nous 端（WebSocket client，連自己的 loopback，經 SSH 通道到 Mac），把 Nous 的意圖變成安全的身體動作：

- 收 `command`，每個回恰好一個 `ack`；每秒送 `state`；有事就送 `event`。
- 所有會動的指令都經過**安全仲裁器**（夾限、限速、期限、租約、緊急停止）。
- duck-link 能動的只有**頭頸 4 顆舵機**（ID 30–33）。走路、天線、喇叭、導航都回報 `unsupported`。腿只有本機開發用的蹲低／起立（`--legs`，見最後一節）。
- 眼睛：加 `--eyes-hw` 時送到兩片 GC9A01 實體螢幕（SPI0），`capabilities.eyes` 回報 `degraded`（面板沒有回讀，只確認資料送出）；打不開或送失敗就退回只寫 PNG（虛擬面板），回報 `mock` 並附原因。2026-11-28 在 Pi 上接過（桌上、頭沒接手），對話中約 11 fps（加速後）、idle 15 fps，見 [驗證紀錄](../../docs/validation/eyes-duckd-2026-11-28.md)。

duckd 不做語音、視覺、決策（那是 Nous 的事，[ADR-0001](../../docs/adr/ADR-0001-duck-role-in-nous.md)）。設計決定見 [ADR-0014](../../docs/adr/ADR-0014-duckd-head-direct-and-single-process.md)。

## 結構

| 檔案 | 內容 | 對應的 Step |
|---|---|---|
| `duckd/protocol.py` | 載入 `duck-link.v0.schema.json`，驗證收發的每一則訊息 | A1 |
| `duckd/core.py` | 核心（不做 I/O）：`hello`、心跳回聲、`ack`（重複 `request_id` 回原本的）、`state`、`event`、各 action 的處理、本機入口（接手／釋放／緊急停止） | A1 |
| `duckd/link.py` | WebSocket client（斷線自動重連）＋ 50 Hz 控制迴圈（獨立執行緒） | A1 |
| `duckd/body.py` | 身體後端介面與 `MockBody`（`mock: true`） | A1 |
| `duckd/limits.py` | 安全上限與時間常數（**初始值、待實機修訂**） | A2 |
| `duckd/arbiter.py` | 安全仲裁器：純邏輯、可測 | A2 |
| `duckd/head_real.py` | 頭部實機後端：重用舵機控制台的 `Controller`、`FeetechBus`，外加只放行 ID 30–33 的白名單 | A3 |
| `duckd/gestures.py`、`duckd/library/*.json` | 動作庫：定義檔、載入時檢查、播放（`nod`、`shake`、`tilt`、`look_around`） | A4 |
| `duckd/presence.py` | `presence` → 眼睛表情＋頭部目標 | A5 |
| `duckd/eyes_proc.py` | `--eyes-hw` 時眼睛在子行程渲染與傳送（不和控制迴圈搶 GIL）；子行程死掉會標示並重啟 | A6 |
| `duckd/eyes_out.py` | `duck_eyes` 渲染＋實體螢幕（`duck_eyes.gc9a01`）＋虛擬面板（PNG） | A6 |
| `duckd/percept.py` | 感知的本機輸入（UDP `127.0.0.1:8793`）：人臉／聲音方位、來源存活訊息、喚醒服務送來的 `wake_word` | T5 |
| `duckd/voice_out.py` | 把目前的 presence 與表情音效的提示用 UDP 送給語音服務（`127.0.0.1:8794`） | 喚醒、表情音效 |
| `duckd/voice_photo.py` | 對話裡拍一張（ADR-0039，`camera.photo`／`--photo`，預設關）：把請求交給鏡頭服務、把照片轉給 Nous；自己不開鏡頭 | — |
| `duckd/light.py` | 鴨子燈：一支 GPIO 開和關（`--light gpio`，預設關），見[鴨子燈](#鴨子燈--light預設關) | 燈 |
| `duckd/projector.py` | 地面投影：一條專用執行緒包住 `duck_projector`（`--projector`，預設關），見[地面投影](#地面投影--projector預設關) | 地面投影 |
| `duckd/track.py` | 聽聲辨位轉頭的目標決定：死區、平滑、舵機自噪音迴避、逾時回正 | T5 |
| [`tools/head_check.sh`](tools/head_check.sh) | 實機頭部檢查：前置檢查 → 接手 → 端到端與租約量測 → 釋放 | T1 |
| `duckd/gait_host.py`、`duckd/gait_fakes.py` | 步態 host：以 importlib 載入上游步態腳本、把手把換成仲裁器；假硬體介面（mock） | A7 |
| `duckd/localctl.py`、`duckd/ctl.py` | 本機控制（UNIX socket）：`status`、`engage`、`release`、`estop`、`clear-estop`；`--legs` 時再加 `engage-legs`、`posture crouch|stand`、`posture-stop` | A8 |
| `duckd/imu_mount.py`、[`tools/imu_tilt_check.py`](tools/imu_tilt_check.py)、[`tools/imu_calibrate_mounted.py`](tools/imu_calibrate_mounted.py) | 這隻鴨子的 BNO055 裝轉了 90°：在上游 `Imu` 建構時改寫軸向對應（不改上游）；步態 host 預設套用。傾斜測試與用修正後軸向校正的工具（[紀錄](../../docs/validation/bno055-i2c-2026-11-28.md) §6、§7） | IMU |
| `duckd/posture.py`、`duckd/postures/postures.json` | 原地蹲低／起立（ADR-0020 草案）：站姿 ↔ 蹲姿一條路徑、時間軸每拍最多前進 0.03 秒、收手停在原地、跟隨誤差自動停住。姿勢檔由 `sim/posture_sim/poses.py` 產生 | 姿勢 |
| `duckd/settings_in.py` | 讀「[鴨子設定](../settings/README.md)」（ADR-0019）：啟動時讀頭部角速度與活動範圍，之後每秒看一次有沒有變，即時套用功能開關、聽聲轉頭的時間與死區、對話小動作幅度、presence 的表情對應；回報實際在用的值 | 設定 |
| `duckd/errands.py`、`duckd/errand_gate.py`、`duckd/errand_service.py` | 委託單（ADR-0035）：存檔與狀態機、「沒人在場」總開關與前提檢查、到點判斷與本機介面。`--errands` 才有 | 委託單 |
| `duckd/errand_launch.py` | 委託單的出發流程：準備、去程、叫人、回程或留在原地。`--errand-launch` 才有，沒有叫人的程式就不出發 | 委託單 |
| `duckd/errand_call.py` | 叫人與聽回答的 duckd 端：叫幾次、隔多久、對話中暫停、結果；播與聽在聲音服務 `duck-voice`。`--errand-call` 才有，**正式音檔還沒有，不會出發** | 委託單 |
| `duckd/errand_link.py` | 委託單接 duck-link：五個 `errand_*` 指令、兩個事件、存檔 ↔ 協定的轉換與拒絕原因 | 委託單 |
| `duckd/mock_hub.py` | **假的** hub（mock）：測試與開發用，不是 Nous，也不是 B 線的 hub | 測試 |
| [`../deploy/pi4/deploy_duckd.sh`](../deploy/pi4/deploy_duckd.sh) | 部署到 Pi、systemd 服務 `duckd` | A8 |

原本規劃的空目錄和這裡的對應（那幾個目錄保留 `.gitkeep`）：

| 原規劃 | 現在在哪 |
|---|---|
| `robot/nous_link/` | `duckd/protocol.py`、`duckd/core.py`、`duckd/link.py` |
| `robot/safety/` | `duckd/arbiter.py` |
| `robot/config/` | `duckd/limits.py`（上限）；偏移仍讀上游的 `~/duck_config.json` |
| `robot/behaviors/library/`（ADR-0015） | `duckd/library/` |

## 在 Mac 上用模擬身體跑（不碰硬體）

需要 `uv`（系統 Python 3.9 太舊）。

```bash
cd nous_duck/robot/duckd && uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -r requirements-dev.txt
```

測試（Mac：107 項通過、3 項略過；略過的是要在 Pi 上對真上游腳本跑的載入測試）：

```bash
cd nous_duck/robot/duckd && .venv/bin/python -m pytest tests -q
```

手動玩：一個終端機開假 hub，另一個開 duckd。

```bash
cd nous_duck/robot/duckd && .venv/bin/python -m duckd.mock_hub --e2e
```

```bash
cd nous_duck/robot/duckd && .venv/bin/python -m duckd --body mock --engage --allow-unverified-gestures --eyes-panel /tmp/duck_eyes.png
```

`--e2e` 會依序下 `look`、`gesture nod`、`presence`，印出一份 JSON 量測；`/tmp/duck_eyes.png` 是虛擬面板（兩眼並排）。輸出裡 `mock: true` 代表身體是模擬的。

## 部署到 Pi

```bash
bash nous_duck/robot/deploy/pi4/deploy_duckd.sh
```

做的事：複製到 `~/duck/duckd/`；建獨立的 `~/duck/duckd-venv`（只裝 `requirements.txt` 的 websockets、jsonschema）；**不動 `~/duck/runtime-venv`**，pypot、numpy、onnxruntime 用一個 `.pth` 把 runtime-venv 的 site-packages 接在後面唯讀沿用；安裝 systemd 服務 `duckd`，**不 enable、不啟動**（Pi 上的 `duckd` 之後已手動 enable，開機會自己起來，見 [Pi 現況快照](../deploy/pi4/pi-state-2026-11-29.md)）。加 `--test` 會在 Pi 上跑全部測試（含上游步態腳本的載入測試）；`--uninstall` 移除服務。

使用（都在 Mac 上下指令）：

```bash
ssh -N -R 127.0.0.1:8791:127.0.0.1:8791 duck-pi4
```

```bash
ssh duck-pi4 'sudo systemctl start duckd'
```

```bash
ssh duck-pi4 '~/duck/duckd/duckd-ctl engage'
```

```bash
ssh duck-pi4 '~/duck/duckd/duckd-ctl status'
```

```bash
ssh duck-pi4 'sudo systemctl stop duckd'
```

- 服務啟動時**不碰硬體**。`engage` 才會開匯流排、讀頭部 4 顆的位置、把沒出力的開扭力（先寫目前位置，不跳）。
- 舵機匯流排開始連續讀取失敗時，log 記一筆 WARNING：失敗前最後的電壓與約 10 秒內最低電壓、Pi 供電旗標（throttled）、履帶狀態、錯誤原因；接手中恢復讀取時再記一筆。只記錄，不改保護（單元測試，沒有上實機）。
- `engage` 前會檢查 `/dev/ttyACM0` 有沒有被別的程式開著（舵機控制台、上游腳本）。有就拒絕並說是誰；**不會搶**。要先在控制台頁面按「釋放硬體」。
- `release`（或對話結束後的自動放開、試播結束）：頭以限速回到接手時的位置，然後**停放**：扭力保持、匯流排不放，duckd 繼續讀電壓與溫度；10 分鐘沒對話、低電壓、過熱就慢慢放到休息姿勢再關扭力。`duckd-ctl rest`、`systemctl stop duckd`、Pi 關機都會先放到休息姿勢再關扭力。緊急停止一律立刻放鬆。詳見 ADR-0014 補充 §G；休息姿勢（`--rest-pose`）還要在實機找。
- `lend_bus {holder, pid}`／`reclaim_bus`（本機控制介面，給舵機控制台的「進入／結束調校模式」用，ADR-0019 §2.9，2026-12-03）：借出時頭放到休息姿勢、關扭力、放開匯流排；借出期間 engage、對話時自動接手、試播都不接手（`auto_engage` 顯示 blocked 與原因，不算失敗）。收回時借出前頭有出力才重新接手。借出前是自動接手（不是停放、不是手動 `engage`）的，醒著時段、沒有電池／過熱等保護擋著時，歸還後會抬回對話姿勢；停放或手動接手的只在原地出力（2026-12-24 實機上看到歸還後頭停在低處，用單元測試重現後修正；修正版還沒有上實機）。借出要等頭在時限內到休息姿勢、扭力回讀確認關掉才算成功，否則不借出、照舊持有。借出期間舵機過熱、低電壓、讀不到三項判斷暫停（拿不到回讀），寫在 `bus_lent.paused_checks`。借走的行程不在了，duckd 自己收回但不重新出力，`bus_lend_last` 寫明。`status` 多 `bus_lent`、`bus_lend_last`。腿的扭力不改。驗證：`tests/test_bus_lend.py`（MockBody）。
- 頭部角速度與活動範圍從[鴨子設定](../settings/README.md)讀（服務帶 `--settings-dir ~/duck/settings`；預設 30°/s、±15°，是 2026-11-25 無人看顧時的規定）。在設定頁改（`http://duck-pi4.local:8081/`，可調 5～60°/s、±5～45°；Pi 上現在是 ±45°），改完要重啟 duckd。設定讀不到（還沒跑 `deploy_settings.sh`、檔案壞掉）時 duckd 自己退回 30°/s、±15°。命令列的 `--head-speed-deg`、`--head-window-deg` 有給時以命令列為準。
- 其他可以在設定頁即時改的：聽聲轉頭、具名動作、對話時的頭部小動作、說話點頭的開關；停穩等待、回正時間、死區、信心下限；對話小動作幅度；各 presence 狀態的表情。功能被關掉時，對應的指令回 `unsupported`（`detail` 是 `… disabled in duck settings`）。
- 本機控制多一個 `express`（設定頁的「在鴨子上預覽」用）：顯示指定表情最多 10 秒。只在眼睛渲染有開時可用。
- **控制台操控頁（A 線 A2b，2026-12-19）**：
  - `express` 加 `sound: true`（操控頁的表情按鈕帶，設定頁預覽不帶）：表情有音效就提示 `duck-voice`（cause `local_express`），等最多 0.3 s 拿回覆，回在 `sound: {requested, sound, cue_sent, played, reason, waited_ms}`。`played` 是 true（`duck-voice` 已開始播，不代表喇叭真的有聲音）／false（沒播，帶原因；`no_sound`＝這個表情沒有音效、`voice_relay_off`＝duckd 沒開轉送）／null（`no_reply`，不知道）。等待只在本機控制介面那條執行緒（每個連線一條），不拿 `core.lock`、不卡控制迴圈；播不播的規則照 ADR-0024，沒有放寬。
  - `expressions`：每個表情 `{id, name_zh, sound, nous_allowed}`（`nous_allowed` 是 false 的是反映真實狀態的本機專用表情，頁面不列），加上目前的表情與來源。
  - `status.eyes` 多了 `expression_source`（`alert`／`local`／`nous`／`speech`／`presence`）與 `expression_until_s`。本機和 Nous 的表情寫同一個欄位，最後一個指令贏；本機警示永遠最優先。
  - `look`：頭沒出力或停放中時，照「對話時讓頭出力」的方式自動接手（`auto_engage.reason` 是 `local look`，閒置照常放開、停放，叫醒照常抬頭）；回覆多 `auto_engaged`。「對話時讓頭出力」關著、緊急停止、跌倒、低電壓或過熱擋著時不接手，回錯誤。停留中（控制台在操控頭）不算閒置。Nous 的 `look`／`gesture` 照舊可以蓋過手動（最後一個指令贏）。
  - `status.head`：`{owner, actual_deg, goal_deg, hold_until_s, bounds_deg, max_speed_deg_s, auto_engage}`，`owner` 是 `conversation`／`local`／`gesture`／`rest`／`parked`／`relaxed`／`estop`。
  - 驗證層級：單元測試（MockBody、虛擬眼睛、假 duck-voice 端點，mock），**沒有上過實機**。

## 安全規則

數值都在 [`duckd/limits.py`](duckd/limits.py)，**全部是初始值、待實機修訂**（ADR-0009 §2.5）。

| 規則 | 做法 |
|---|---|
| 不碰腿 | 頭部後端的 `Controller` 只拿到 4 個頭部關節；匯流排外面再包 `HeadOnlyBus`，任何讀寫帶到 ID 30–33 以外就丟例外、不送出。`tests/test_head_real.py` 用模擬匯流排跑完整流程，確認腿的扭力、目標、kp 都沒被寫過 |
| 頭部範圍 | ADR-0009 §2.5 的範圍與「上游 `robot.xml` 內縮 2°」取交集：neck_pitch −0.314～1.1、head_pitch −0.75～0.3、head_yaw ±0.785（±45°，2026-11-29 從 ±0.5 放大，見 ADR-0014 補充 §E）、head_roll ±0.489 rad。超出就夾限，`ack` 回 `applied` 與 `clamped: true` |
| 視窗（可選） | `--head-window-deg N`：每軸只能在接手時的位置 ±N° 內 |
| 限速 | 仲裁器輸出的設定值每圈最多走 `上限 × dt`（預設 30°/s）；底下舵機控制台的 `Controller` 再限一次 |
| 期限 | `look`：`ttl_ms` 到期就停在目前位置。`walk`：`duration_s`（上限 3 s）、`ttl_ms`、租約，任一到期就停。動作（gesture）由鴨子自己計時，長度上限 10 s |
| 租約 | 1.5 s 沒收到 `heartbeat`（或 socket 關了）：停下、送 `link_lost`；恢復後只送 `link_restored`，**不自動繼續** |
| `stop` | 永遠接受（沒有租約、鎖定中也接受） |
| 緊急停止 | 鎖住，拒絕所有動作。來源：本機 `duckd-ctl estop`、`SIGUSR1`、後端自動（過熱、低電壓）。**duck-link 沒有解除的指令**，只能在 Pi 上 `duckd-ctl clear-estop`；解除後要 `release` 再 `engage` 才會再出力 |
| 過熱、低電壓、讀取失敗 | 頭部舵機 ≥ 55 °C、電壓低於安全門檻（預設 6.6 V，設定頁 `power.refuse_volt` 可調 6.4～7.2）、匯流排連續讀取失敗：停下並拒絕新動作（`overheat`／`low_battery`／`hardware_fault`）。≥ 65 °C 或 < 6.0 V 由舵機控制台的核心自動緊急停止（只關頭部扭力） |
| 動作庫 | 定義檔超出範圍、插值後超過角速度上限、沒有回到中立：**整個動作拒絕載入**，不偷偷夾限（ADR-0015 §2.4）。只有實機驗證過、硬體設定相符的動作才列給 Nous |
| 協定以外的操作 | 接手／釋放硬體、扭力、解除緊急停止都只有本機入口；`tests/test_core.py` 檢查指令處理的程式裡沒有這些呼叫 |

### 停止服務時不再接手（2026-12-24）

收到停止訊號（含部署、重啟、Pi 關機）後，頭放到休息姿勢、關扭力，而且從那一刻起自動與本機指令都不能再接手。以前醒著時段的自動抬頭會在放鬆約 0.3 秒後又接手，程式接著結束，**頭的扭力開著卻沒有人看電壓與溫度**（實機紀錄 2026-12-24 兩次）。控制迴圈停止後會再檢查一次，還在出力就直接關。只有單元測試，修正還沒上實機。

## duck-link 各 action 的現況

| action | 現況 |
|---|---|
| `status`、`stop`、`resume` | 支援 |
| `look` | 支援（頭部接手後） |
| `gesture` | 支援 `nod`、`shake`、`tilt`、`look_around`；一次一個，進行中再來一個會被拒絕 |
| `presence` | 支援：眼睛表情＋頭部小動作；`speech_level` 有持續更新才會點動 |
| `express` | 支援（實體螢幕或虛擬面板；確認的是渲染端的表情，不是螢幕回讀）；代表鴨子實際狀態的表情（例如沒電）Nous 叫不出來。`until: "speech_end"`＝這段話的情緒（hello 的 `speech_emotions`）：進入 `speaking` 不清掉、說完就回到對話狀態的表情；有 `duration_s` 的表情在對話狀態之間切換時照自己的時限，離開對話才清（[ADR-0023](../../docs/adr/ADR-0023-speech-emotion-eyes.md)）。離線渲染：`tools/speech_emotion_preview.py` |
| `settings_change`、`settings_get` | 支援（要帶 `--settings-dir`；見下面「用說的改設定與叫表情」，只有單元測試） |
| `track` | 有感知來源在餵 UDP 8793 時支援（只動頭；`body: true` 會被改成 false 並回報）；沒有來源回 `unsupported`。`sound` 見下面「聽聲辨位轉頭」 |
| `walk` | `unsupported`：步態 host 還沒接進主程式、實機走路要有人在場（足底開關已接上，按壓與站姿讀值正確，走路踩地沒測；見[走路前提清單](../../docs/walk-prerequisites.md)） |
| `antennas`、`sound` | `unsupported`：沒有天線舵機；聲音還沒接進 duckd（D 線） |
| `go_to`、`return_home` | 啟動時給 `--voice-go-to`（加上 `--nav-map`、`--nav-python`）才打開（用說的出發，[ADR-0032](../../docs/adr/ADR-0032-voice-go-to-attended.md)，見下面「用說的出發」）；沒給回 `unsupported`（`data.code: navigation_off`） |
| `mission_status`、`cancel_mission` | 語音任務進行中或結束過才有內容；否則 `no_mission` |
| `move` | 用說的短距離移動，有 `--tracks` 與 duck-voice 通道才支援（往前、右轉與喊停實機試過，見下面「用說的短距離移動」） |
| `photo` | 設定頁「對話裡拍一張」打開才支援，**預設關**（設定檔沒寫時照 `--photo`）；2026-12-26 實機用說的拍過三張，看圖還不穩定（見下面「對話裡拍一張」） |
| `light` | `--light` 才支援，**預設關**；只有單元測試，零件還沒到（見下面「鴨子燈」） |
| `show`、`show_off` | `--projector` 加上設定頁的總開關才支援，**兩個都預設關**；只有單元測試，沒有接過投影機（見下面「地面投影」） |
| `places` | 地圖上的地點 ID：`data.places` 是 `[{"id": …}]`，**只有 ID**，沒有座標、叫法或地圖路徑（合成地圖多帶 `mock: true`）。來源是背景跑的 `tapgo places`，結果快取到地圖檔變了為止。沒打開：`unsupported`、`cause: places_off`。讀不到：`internal`，`cause` 是 `map_unreadable`、`places_timeout` 或 `places_failed`，**不回空清單**。啟動時給 `--nav-places`（加上 `--nav-map`、`--nav-python`）才打開，**不會**打開 `go_to`。只有單元測試（合成地圖） |
| `dock_power` | 支援：充電座插座的報告，任何模式都收，只拿來回報（只有單元測試，見下面「充電座插座」） |
| `where`、`find_person`、`follow_me`、`wait_here` | `unsupported`（規劃中） |

## 用說的出發（`go_to`、`return_home`，ADR-0032）

驗證層級：**單元測試**（假 tapgo、假履帶、假 duck-voice，MockBody；另有一個測試開真的子行程，一個測試對照 D 線的 `duck_audio.stop_phrase`）。**沒上 Pi、沒有實機、沒接過 Nous。** 程式在 `duckd/voice_mission.py`。

- **兩個開關各自獨立**，都要和 `--nav-map`、`--nav-python` 一起給（少了就拒絕啟動）；只給地圖不會打開任何一個：
  - `--nav-places`：`places` 回報地點 ID。車不會動。只開這個時，`capabilities.navigation` 是 `degraded`、原因寫 `place list only`（Nous 端看這一項決定要不要送 `places`），`go_to`、`return_home` 照舊回 `unsupported`（`navigation_off`）。
  - `--voice-go-to`：打開 `go_to`、`return_home`，**鴨子會自己開車**。
- 其他啟動參數：`--nav-dir`、`--nav-state-dir`、`--nav-odom-cal`、`--nav-front-camera`（同控制台）；`--dock-installed`（預設關：`return_home` 直接拒絕，`dock_not_installed`；實機回充驗過才加）。
- 收到指令：
  1. 在場檢查（§3.2）：本機喚醒詞開始的對話還沒結束、這段裡 Nous 送過 presence、心跳租約正常。**不限對話多久**：「本機喚醒後 10 分鐘」的上限 2026-12-28 依使用者決定拿掉（ADR-0032 §1.4）。短距離移動（`move`）與「現在去叫」用同一個檢查，也一起沒有這個上限；
  2. 身體檢查：頭出力、`filtered_v` ≥ 導航的出發門檻（預設 7.8 V，設定頁 `power.nav_start_volt`）而且讀值新、throttled 目前位是 0；
  3. 背景跑 `tapgo check --place`／`--return-home`，**ack 等檢查完才送**（主迴圈不等）。
- **TTL 與 ack 的時間**：`ttl_ms` 在 duckd **收到指令開始處理時**判斷一次（和其他指令一樣），不是等 `tapgo check` 跑完才判斷；過了 TTL 的指令回 `expired`，不會跑檢查。檢查通常 1～3 s（沒在 Pi 上量過），最久等到 `CHECK_TIMEOUT_S` 20 s，逾時回 `internal`（`detail: check_timeout`）。所以 Nous 等 `go_to`／`return_home` 的 ack 要等得比 `ttl_ms`（5 s）久，最長約 20 s。
- 拒絕時 ack 的 `reason` 用 duck-link `$defs/reason` 的值，ADR-0032 新增 `not_present`、`no_path`、`forbidden`、`too_far_distance`、`too_far_uncertain`、`dock_not_installed`、`no_dock`、`already_there` 等（protocol PR #317，B／C／A 三方定的對應表在 [protocol README](../../protocol/README.md)）；tapgo 或 duckd 的精確代碼放 `detail`。
- 受理：ack `accepted`＋`mission_id`，發 `mission_progress {phase: announcing}`，開始送任務心跳給 duck-voice（UDP 8794 `kind: mission`，每 0.5 s）。等複誦播完：只認受理**之後才開始**的一段 `speaking`（受理當下正在講的閒話不算）；10 s 內沒播完就**不出發**，以 `mission_failed`（`reason: announce_timeout`）結束、放開心跳，頭留在對話姿勢。播完再等 3 s，開 `tapgo run --origin voice --mission-id …`（不加 `--no-fail-express`：Nous 還不會主動說任務結果，失敗時保留鴨子本機的頭暈表情與音效）。導航的 `event` 行轉成 duck-link 事件（不轉座標、路徑）；`result` 沒有對應的結束事件就補一個。
- 停止：
  - 停止句（UDP 8793 `stop_phrase`）：用操作者身分 `drive-stop`、放開看路並抬回對話姿勢；`mission_id` 對不上也照停（記 `stale`）；導航 3.5 s 內沒結束就關 stdin 取消。
  - `run` 開了以後約 1 s 沒收到這個任務的 `listening: true`：停車，原因 `voice_not_listening`（`degraded: self_playback` 不停）。
  - 開 `run` 後 5 s 內導航沒接手心跳：取消（`mission_not_started`）。
  - Nous 的 `cancel_mission`／`stop`：停車、關 stdin，2 s 沒結束送 SIGTERM。出發前對話結束：取消（`conversation_ended`）。
- **Nous 斷線（租約過期、Wi-Fi 斷）時**：受理時要租約正常；已經在跑的語音任務**不因斷線停下**，照走到結束。理由：用說的出發靠的是鴨子本機的停止句與 duck-voice 的「在聽」回報，不靠 Nous（ADR-0032 §4.1）；停車規則（停止句、沒在聽約 1 s 停車、低電壓、緊急停止、控制台）全在本機，斷線不影響。斷線期間的任務事件先存著，重連後補送。還沒開 `tapgo run` 的複誦那段照同樣的規則：Nous 斷了通常播不了複誦，10 s 後以 `announce_timeout` 不出發。ADR-0032 沒有寫斷線要停；之後若決定要停，再改。有測試固定這個行為。
- 本機指令 `mission`（導航送）：`{"cmd":"mission","id","origin","phase","ttl_s"≤1}`、`release:true`。`drive-status` 多 `mission_listen {id, listening, reason, degraded, age_s}` 與 `voice_stop {mission_id, keyword_id, t_ms, at, stale, cause}`，`last_stop` 帶 `cause` 與 `mission_id`；`status` 多 `voice_mission`。
- C 線那一端（#316）：`tapgo check/run` 的 `--place`、`--return-home`、`--origin`、`--mission-id`，送 `mission` 心跳，出發前讀 `drive-status.mission_listen`，看到 `voice_stop` 以 `cancelled` 結束。

## 對話裡拍一張（`photo`，ADR-0039）

驗證層級：單元測試（假的鏡頭服務、隨機位元組當照片、MockBody、模擬匯流排），加上和 Nous 那一端（[AIOS #192](https://github.com/pcpcchen-coder/AIOS/pull/192)）的對接：**兩端真的行程在 Mac 上對接；鏡頭畫面、身體、青色環與看圖後端都是 mock**（[2026-12-26 紀錄](../../docs/validation/photo-e2e-mac-2026-12-26.md)）。2026-12-26 晚上已在 Pi 上打開 `--photo`，鏡頭服務也連得上（[紀錄](../../docs/validation/photo-on-duck-2026-12-26.md)）；當晚用說的試了第一輪：拍照三次成功，看圖一次成功、兩次等雲端逾時，**還不穩定，重拍排在 12-27**。程式在 `duckd/voice_photo.py`；協定見 [`protocol/README.md`](../../protocol/README.md) 的「對話裡拍一張」，鴨子內部介面見[提案 §6](../../protocol/proposals/d-photo.md)。

- **開關是設定頁的 `camera.photo`，預設關**，約 1 秒內生效，不用重啟（2026-12-28；**這一段只有單元測試，還沒裝到鴨子上**）。關著時不宣告 `hello.photo`，指令回 `unsupported`（`cause: photo_off`），鏡頭服務送 `photo-ready` 也回 `photo_off`。打開後照片會交給 Nous，鏡頭服務那邊也要開。**duckd 自己不開鏡頭。**

  | 設定檔的 `camera.photo` | 用哪個 |
  |---|---|
  | 有寫、合格 | 設定檔的 |
  | 沒寫，或檔案不存在 | 啟動參數 `--photo` |
  | 寫壞了，或整個檔不能用 | 關 |
  | `duck_settings` 是舊版（沒有 `pick`，或不認得這一項） | 啟動參數 `--photo` |
  | 有給 `--settings-dir`，但 `duck_settings` 匯入不了 | 關 |

  實際在用的值一直寫進 `applied/duckd.json`，來自啟動參數的也寫。打開了但鏡頭服務不在或不准，設定頁會說現在拍不了，`capabilities.camera` 是 `unsupported`。
- **拍到一半被關掉**：回一則 `cancelled`，已經交來但還沒送出的照片丟掉。鏡頭服務也讀同一個開關，它先看到時回的是 `privacy`；兩種都可能，每個請求還是只回一則。
- **什麼時候收**：鴨子喚醒詞開始、Nous 已接手、還在進行的對話；結束後 30 秒的尾巴不算。導航、委託單、用說的移動、控制台開車時不收（`cause` 是 `mission` 或 `moving`）；履帶停著但還沒關扭力時照收。是不是使用者開口要求的，由 Nous 判斷。
- **上限**：一段對話最多 `camera.photo_per_talk` 張（預設 20、1～100，只算拍到的），即時生效；對話中途調低，已經拍的照算。**20 是 A 線訂的，不是使用者的決定。**「對話超過 10 分鐘不收」也是 A 線訂的，2026-12-28 拿掉了。
- **頭**：等頭停穩才把請求放進 `status` 的 `photo`，最多等 3 秒，超過就照拍（可能會糊）。到有結果之前頭不跟著對話動，`look`、`gesture`、`track` 回 `not_allowed`、`photo_pending`；進行中的抬頭與動作照做完。
- **結果**：每個受理的 `open`、`photo` 回一則 `photo`，最多 12 秒。鏡頭服務超過 5 秒沒報到就馬上回 `no_camera`。拍到一半開始移動是 `moving`；喊停、「關掉」、對話結束是 `cancelled`。斷線就丟掉，不補送。
- **照片不留下**：不寫檔、不進 log、不進 `status`。訊息驗證失敗只列欄位名稱與規則；本機插座收到壞掉的 JSON 只回錯誤種類；`--log-level DEBUG` 也不會印連線的內容。當機報告與記憶體置換檔不在保證範圍。
- 每次結果在 log 記一行：成功或原因、從受理到有結果的秒數；有照片時加寬高、位元組數、平均亮度與色差，以及頭是不是停穩才拍、拍照期間最多動了幾度（舵機讀回）。**只有數字。**
- **關鏡頭**：使用者說關掉、喊停、對話結束或斷線時，下一圈就把請求從 `status` 拿掉，log 記原因；鏡頭服務讀到就關，不等 30 秒沒人問的時限。單元測試用 D 線真的 `PhotoTaker` 接假的鏡頭來源；實機還沒看過「對話結束」這一種。
- **頭沒有完全保證停著**：正常情況會等停穩、之後不跟著對話動；但等滿 3 秒還沒停穩就照拍，而且拍的那一刻從本機（控制台、`duckd-ctl look`）下的轉頭不會被擋。
- `duckd-ctl status` 的 `capabilities.camera` 就是送給 Nous 的那個值（狀態與原因）。其他能力不列。
- `photo-ready` 與 `photo-result` 不等控制迴圈的主鎖，接手頭部時鏡頭服務不會卡住。
- 鏡頭為了拍照開著時，`capabilities.tracking_face` 是 `unsupported`（那時沒有在找臉）。

## 用說的短距離移動（`move`，ADR-0034）與相對轉頭

驗證層級：單元測試（mock），加上 2026-12-25 實機 6 趟（duckd `096e19cd`，出發門檻還是 7.8 V 的版本）：往前 10～20 公分、右轉 90° 走完，「往前 30 公分」中途喊「鴨子，停」停下，見[驗證紀錄](../../docs/validation/voice-move-first-2026-12-25.md)。**後退、左轉、7.2 V 的門檻沒有實機試過。** 程式在 `duckd/voice_move.py`；協定見 [`protocol/README.md`](../../protocol/README.md) 的「用說的短距離移動與相對轉頭」。上限與規則是使用者 2026-12-24 的決定（整合線轉述）。

- **什麼時候支援**：duckd 用 `--tracks` 啟動，而且有和 duck-voice 的通道。支援時 `hello.move_limits` 是 `{forward_m: 0.5, backward_m: 0.2, turn_deg: 180, speed_mps: 0.06}`（預設值；四個都是現在設定的值，改了約 1～2 秒內重送 hello）；不支援就不帶，指令回 `unsupported`（`cause`：關著是 `move_disabled`，沒有履帶或通道是 `move_not_available`）。而且設定 `features.voice_move` 開著（預設開）。
- **開關 `features.voice_move` 預設開**（使用者 2026-12-24 決定）。**鴨子放在桌上時請先關掉**：沒有防撞、不會避開桌邊，行駛噪音下停止句的漏聽率也沒量過，聽錯一句就可能開下桌。在地上、旁邊有人時才用。改了立刻生效並重送 hello；行駛中關掉就停車（`walk_done` 是 `stopped`、`operator`）。開關在設定頁的「功能開關」；關掉之後不能用說的打開。
- **上限**：超過一律拒絕（`out_of_range`），不夾限。只有速度會夾。
  - 可以在設定頁調（使用者 2027-01-01 要求，[ADR-0034 §8](../../docs/adr/ADR-0034-voice-control-head-and-tracks.md)）：`motion.voice_forward_limit_cm`（預設 50，10～180）、`motion.voice_backward_limit_cm`（預設 20，10～100）、`motion.voice_turn_limit_deg`（預設 180，45～360）。範圍是自訂的。
  - 約 1 秒內生效，不用重啟；下一個請求開始用，正在走的那一次不變。讀不到設定就用預設。受理檢查和 `hello.move_limits` 用同一份值。用說的與模型不能改。
  - 調大的代價：沒有避障、後退看不到後面、鴨子不知道自己在不在充電座上、距離只照鏈輪算。超過預設上限的距離與角度**只有單元測試，沒有實機**。
- **直行速度可以設**（使用者 2026-12-27 要求）：設定 `motion.voice_speed_cm_s`，整數公分／秒，預設 6，duckd 夾在 3～11；讀不到就用 6。只管前進、後退，下一次移動生效，正在走的不變。Nous 可以指定更慢，指定更快會夾到設定值（ack `clamped: true`）。原地轉不受影響，維持最多 0.5 rad/s。越快，喊停後走得越遠：推算 0.06 約 6 公分、0.11 約 12 公分（計算值，假設開口到停車指令 1 秒，沒量過）；電量低時也比較容易走沒幾步就因低電壓停車（`failed`、`low_voltage`，`data.cause` 寫哪一種）。0.06 以外的速度**只有單元測試，沒有在語音移動上實機試過**。算法與所有速度上限見[盤點](../../docs/validation/track-speed-limits-2026-12-27.md)。
- **開始前的檢查**：在場（和用說的出發同一套）、急停、跌倒、`filtered_v` ≥ 7.2 V（使用者 2026-12-25 決定的預設值，設定頁 `power.voice_start_volt` 可調；用說的出發與委託單是另一項，預設 7.8 V。行駛中的停車門檻預設 7.3 V，所以接近 7.2 V 時可能受理了、走沒幾步就停）、throttled 是 0、沒有導航任務（`busy_mission`，語音或控制台開的都算）、控制台沒有在開車（`controller_active`）。不複誦。
- **先確定停止句在聽才動**：送任務心跳給 duck-voice，收到 `listening: true` 才開履帶；1 s 內沒收到就拒絕（`voice_not_listening`）。ack 等這一步與開履帶都成功才送，所以 `accepted` 就是已經開始動；履帶開不起來是拒絕（`hardware_fault`、`cause: not_started`，`detail` 是細原因，例如 `imu_unavailable`）。
- **怎麼動**：直行用陀螺儀維持出發時的方向，距離是鏈輪里程（打滑、跳齒量不到）；原地轉用 `drive-turn` 同一套（BNO055）。左右是鴨子自己的左右，`turn_deg` 正＝左。
- **停**：停止句、Nous 的 `stop`、控制台（搖桿或停止鈕，一定蓋過）、停止句約 1 s 沒在聽、低電壓停車、急停、跌倒、IMU 讀不到。新的 `move` 會先停下舊的再開始；被拒絕的新 `move` 不影響正在跑的。這時新 `move` 的 ack 要等舊的停穩（最多 2 s）再等停止句（最多 1 s），可能比一般的 1 s 久；超過指令的 `ttl_ms` 就回 `expired`、不動。行駛中受理了 `go_to` 或控制台開始導航，`move` 就停。
- **結果**：停穩後送一次 `walk_done`（`data.kind: "move"`、`result`、`requested`、`actual {distance_m, turn_deg}`、`duration_s`，原因在 `event.reason`）。與 Nous 斷線時照走完，重連後補送。
- **限制**：**沒有防撞**，不看前方鏡頭，前面有東西會撞上，後退看不到。行駛中的電壓監看見「履帶驅動」的低電壓停車與 Pi 欠壓停車；`walk_done` 的 `data.cause` 是 `drive_servo` 或 `pi_under_voltage`。停止句在行駛噪音下的漏聽率還沒量。
- `duckd-ctl status` 的 `voice_move` 看得到上限、進行中的與上一次結果；`state.move` 是現在能不能開始移動與第一個擋住的原因（2026-12-28，和送給 Nous 的一樣；只供說明，受理與否仍在收到指令時判斷。欄位見[協定](../../protocol/README.md#用說的短距離移動與相對轉頭2026-12-24不升版號)）。
- **相對轉頭**：`look` 帶 `relative: true` 時，各軸是相對「目前頭部目標」的位移；ack 的 `applied` 一律是絕對目標，一樣受上下限與視窗限制。`hello.look_relative: true`。
- **`ack.cause`**：`look`／`gesture`／`track` 被拒絕時多帶細原因：`head_not_engaged`、`head_engaging`（對話中正要自動接手，稍後再送）、`head_releasing`、`rest_period`。`move` 的 `cause` 是檢查沒過的那一項（例如 `throttled`、`voltage_unknown`）。

## 委託單：「去叫人起床」的預約（`--errands`，ADR-0035）

**現在不會讓鴨子動。** 出發流程與叫人的程式寫好了但預設關，正式的「起床了」音檔也還沒有；會擋的前提沒有任何實機紀錄，所以總開關打不開，時間到了只把單子記成「只提醒」。部署腳本沒有帶 `--errands`。只有單元測試（假時鐘、假 tapgo），沒有上 Pi。

- **啟動**：`--errands` 要和 `--nav-places` 一起給；資料夾 `--errands-dir`（預設 `~/duck/errands`，不在部署會覆蓋的資料夾裡）。
- **單子只有 duckd 一份**（`state.json`，權限 600）：單號、種類、地點 ID、時間、來源、狀態、結果代碼。沒有姓名，沒有自由輸入的欄位。
- **狀態**：`active` → `preparing` → `running` → `ended`。`result` 是 `completed`、`failed`、`missed`、`voided`、`cancelled`、`reminded`。
- **只用一次**：出發前先把「用過了」寫進檔案，寫不進去就不出發。duckd 重開時還沒跑完的單子一律結束，不重跑。
- **上限**：還沒結束的（含執行中）50 張、30 天內、同地點同一分鐘算重複；時間窗 10 分鐘，過了不補跑。
- 排程在自己的執行緒，不在 50 Hz 控制迴圈裡，因為寫檔要等 SD 卡。

本機指令（同一個 UNIX socket，給設定頁用；失敗回 `{"ok": false, "code": …}`）：

| `cmd` | 參數 | 回覆 |
|---|---|---|
| `errand-list` | — | `errands`、`places`、`switch`、`prerequisites`、`rooms`、`unanswered_runs`、`clock_synced`、`store_problem`、`departure_available`、`returns_to_dock`、`limits` |
| `errand-create` | `place`、`date`（`YYYY-MM-DD`）、`time`（`HH:MM`，鴨子的本地時間） | `errand`、`warnings`（`may_miss`：和別張太近） |
| `errand-update` | `id`＋同上 | 新的 `errand`、`replaced_id`（舊單作廢，單號會變） |
| `errand-cancel` | `id` | `errand`；已出發的多 `stopping: true` |
| `errand-switch` | `enabled` | `switch`；關掉但沒存好時回 `store_write_failed`（現在已經關了），再關一次會重試寫檔；打不開時 `code: prerequisites_not_met` 加 `failed` |
| `errand-run-verdict` | `run_id`、`smooth` | `place`、`smooth_runs` |

- `rooms[].last_run`：那個房間最近一趟，`{id, ended_at_ms, completed, attended, verdict, can_smooth}`，沒有就是 null。`verdict` 是 null（還沒回答）、`smooth`、`not_smooth`；已回答的只有這一趟還能改，`can_smooth` 為 false 時不收「順利」。
- 預約檔案讀不到時（`store_unreadable`），除了 `errand-list`，每個指令都拒絕。`errand-list` 照回，但單子是空的，**要先看 `store_problem`，不能當成沒有預約**。

**和 Nous 之間（duck-link）**：有 `--errands` 時 `hello` 帶 `errands: {max: 50}`，收 `errand_list`、`errand_create`、`errand_cancel`、`errand_notice`、`errand_unattended_off`。欄位與拒絕原因照[協定說明](../../protocol/README.md)的對照表。

- 沒有「出發」和「打開總開關」的指令，收到一律拒絕。
- `errand_create` 要通過在場檢查（和 `go_to` 同一個），來源記 `voice`。其他四個不用在場，任何模式都收。
- 指令在委託單自己的執行緒處理，ack 之後才送。等太久過期的不做；取消與關總開關例外，晚了也照做。
- 單子或總開關一變，不管是誰改的，都送事件給 `hello` 帶了 `errands` 的 Nous。斷線時不補送，Nous 重連後用 `errand_list` 補齊。同一個指令造成的事件可能比它的 ack 早到。
- 驗證層級：單元測試，對手是假的 Nous。沒有和真的 Nous 端對接過，沒有上 Pi。

**總開關的前提**：`tilt_stop`、`under_voltage_stop`、`stop_phrase`、`box_stop` 會擋。它們看 `verifications.json`，紀錄裡有測試版次與相關參數的指紋，和現在的不同就失效；**改了停車邏輯要把 `errand_gate.BLOCKING` 的版次加一**。停止句與紙箱停車的參數在別的程式，duckd 還拿不到，先當成不知道（不成立）。寫紀錄的工具還沒做。

**5 趟**：每個房間各自算，綁地圖檔（含充電座位置）的指紋。失敗、被叫停、傾角停車自動歸零。`rooms` 裡沒走完的房間，預約只提醒。

還沒做：正式的「起床了」音檔、叫人時說名字、「現在去叫」的對外入口（所以 5 趟現在累計不起來）、失敗時眼睛的黃色環、任務失敗卻沒通知到人時自動關總開關、寫驗證紀錄的工具。

### 出發流程（`--errand-launch`，預設關）

整段串接測試 `tests/test_errand_e2e.py`（8 條，2026-12-25 實測本機約 45 秒、CI 約 1 分 51 秒）：預約到點 → 真的 `tapgo` 子行程 → 真的 `VoiceService` 叫人 → 回程，用測試的時鐘快轉。匯流排、車身、標籤辨識、麥克風、喇叭都是假的，音檔是合成檔，總開關的紀錄也是測試補的；哪些是真的、哪些是假的列在 `tests/errand_world.py` 開頭。

只有單元測試（假 tapgo、假的叫人程式、假履帶），沒有上 Pi、沒有實機。旗標都預設關：

| 旗標 | 作用 | 要一起給 |
|---|---|---|
| `--errand-launch` | 建立出發流程 | `--errands`、`--nav-front-camera` |
| `--errand-call` | 接上叫人的程式；`duck-voice` 也要加 `--call-out` | `--errand-launch`；`--voice-port` 不能是 0、不能有 `--no-percept` |
| `--errand-return-home` | 叫完試著自己回充電座；沒給就留在原地 | `--errand-launch`、`--dock-installed` |
| `--errand-find-tags`、`--errand-door-look` | `tapgo check`、`run` 加 `--find-tags`（check 不帶的話，遠處回座只算里程，會被當成太遠擋下）；去程的 `run` 加 `--door-look`。**部署時注意**：開了 `--errand-find-tags`，原本被擋下的遠處回座，路上有標籤就會真的出發。找標籤還沒有實機驗證，**驗證前不要開** | `--errand-launch` |
| `--errand-dock-align` | 回程的 `tapgo check`、`run` 加 `--dock-align`，座前看標籤對準。姿勢看不到標籤時不回座，見下面的「看不看得到」。旋轉中心還沒量，**先不要在實機打開** | `--errand-return-home` |

1. **準備**：抬頭，查身體、路線（`tapgo check --errand`）、停止句有沒有在聽。頭到位後等 3 秒，不出聲。60 秒內沒備妥就結束，不出發。有人在開車、有別的任務、有人在跟鴨子說話時，先在時間窗內等。
2. **去程**：先把「用過了」寫進檔案，再開 `tapgo run --place … --errand`。結果行的 `errand.call` 是 `none` 就停在原地、記成失敗。結果行缺欄位或自相矛盾也算失敗。
3. **叫人**：見下一節。
4. **回程**：開關沒開，或出發前檢查沒過，都留在原地。照現在的誤差上限，多數回程會被擋下，**留在原地是主要情況**。
5. **收尾**：休息時段把頭放回休息姿勢，醒著時段照原本的規則。

- **停下**：停止句、Nous 的 `stop`／`cancel_mission`、取消單子、關總開關、傾斜、欠壓、緊急停止、停止句沒在聽、導航沒回應，都會停車、收掉 tapgo（關 stdin → SIGTERM → SIGKILL），不重試、不回去。傾斜或讀不到傾角時，單子作廢、總開關關掉。
- **喊停優先**：喊停之後才收到「走到了」或「接上了」，這一趟照樣算被叫停：不叫人、不回程。
- **控制台優先**：車停著的時候（準備、叫人、回程前）控制台開車、借走匯流排或開自己的導航，就停止叫人、結束這一趟，記 `operator_took_over`。這時不送停車，因為車已經是控制台的。已經叫到人、正要回程時被接手，算完成、留在原地。
- **看不看得到**：`tapgo check` 過了之後，再查停車看的姿勢（照頭部範圍夾過）。路上和座前分開查：
  - **路上找標籤、看門口**：脖子＋頭合計要 20° 以上（感知端自己的門檻是 15°）。不夠時照走，`outcome.look_pose` 記 `too_low`，因為平常只是輔助。例外：回程只算里程過不了、靠標籤才過的（`tag_check.ok` 是 true），不出發，`return_reason` 是 `look_pose_too_low`。
  - **座前對位**（只有回程）：看不到就不出發，留在原地。姿勢是 `dock_look`（矮標籤，本來就低）時**不看 20°**，只查有沒有被頭部範圍夾掉超過 3°（`DOCK_POSE_OFF_DEG`，暫定），夾掉太多或名稱不認得是 `dock_pose_unavailable`。
  - 看哪個姿勢由 `tapgo check` 說：路上是 `look_pose`，沒有這一欄（舊的導航）就算使用者設定的對話姿勢；座前是 `dock_look_pose`，沒有這一欄就和路上用同一個姿勢、同一個 20° 標準，不夠是 `look_pose_too_low`。
  - 這裡只查角度到不到得了，**不代表鏡頭真的看得到標籤**，那要實機量。
- **時間上限**：tapgo 自己會在 `accepted` 行的 `time_limit_s` 停下；再過 30 秒還沒有結果，duckd 停車並記 `nav_timeout`。
  - `progress` 行有 `paused_s`（這一趟到目前為止，導航沒算進自己時限的累計等待：回充確認，以及路上等人講完話）時，時限跟著延長。沒有這一欄就不延長。
  - 最多延長 **900 秒**（`RUN_PAUSE_MAX_S`，暫定、未量測）。導航的理論最長是 780 秒：回充確認 480 秒（插座走雲端讀值時每次最久 160 秒，最多 3 次），加上一趟累計最多等對話 300 秒。
  - 不是數字、變小、或增加得比時間還快的那一筆不採用，沿用上一個值；每一趟只記一次警告。
- **走到一半有人跟鴨子講話**（使用者 2026-12-25 採用的建議）：導航停在原地等，一趟累計最多 5 分鐘，不算進任務時限。等超過 10 秒、要接著走時說一句「我繼續走了」。等滿 5 分鐘就停在原地，單子失敗，記 `conversation_timeout`。等多久、什麼時候接著走都由導航決定；導航這一半由 C 線另開 PR，合併前照舊不等。
  - **說這一句**：導航把 `progress` 行的 `resumes`（累計次數）加一，duckd 就請 `duck-voice` 播一次（`mission_say`）。只送一次，**不等它播完，也不看有沒有播成**：沒有音檔、喇叭被佔用、又開始對話，或 `duck-voice` 沒開這個功能（`--mission-say`，D 線另開 PR），就是不說、照走。結果只寫 log，`done` 不代表有人聽到。正式音檔還沒錄，所以現在不會說。
  - **一張單子最多說 5 次**（`RESUME_SAYS_MAX`，暫定、沒有實測依據），去程和回程合起來算。超過就不說、照走，log 記一次。有沒有等超過 10 秒由導航判斷，duckd 不另外驗。
  - 播的那一兩秒沒有回音消除，**喊停可能聽漏，漏多少沒量過**；其他停車保護不受影響。
  - **等的時候履帶扭力一直開著**：導航持續送 0 速度指令，鴨子才不會被推動。單次最久是等對話的 5 分鐘。導航自己不停的話，duckd 最晚在「`time_limit_s`＋30 秒＋採計的等待（最多 900 秒）」停車、關扭力。**5 分鐘的發熱與耗電還沒有實機量過。**
  - **保護照舊在看**，和行駛中一樣：驅動舵機連續兩筆低於 7.3 V、Pi 欠壓、舵機過熱、傾斜、停止句沒在聽，都會停車、關扭力，單子結束。
  - **控制台接手**：行駛中（包括等對話時）由導航讓開，單子失敗，記 `operator_preempted`；借走匯流排時導航可能只看得到車被停下，記 `stopped_externally`。準備、叫人、回程前這些車停著的階段由 duckd 自己看，記 `operator_took_over`。
  - 導航當掉、不再送指令：10 秒後關扭力；5 秒沒有任務心跳就結束單子（`nav_silent`）。
- **低電壓的原因**：行駛中頭部的低電壓保護（安全門檻，預設 6.6 V）先發生時，單子也記 `low_voltage`，不會記成被人接手。
- **出發流程自己出錯**：停車、收掉 tapgo、停止叫人，記 `internal_error`。例外不會傳進控制迴圈，同一圈的行駛控制與緊急停止照常。
- **紀錄**：先寫這一趟的紀錄、再結束單子。寫不進去就兩個一起留著，每一圈再試；存好之前不出發下一張，`returns_to_dock` 是 false。
- **和 Nous 斷線不會停**：出發後照走（使用者 2026-12-24 的決定）。
- **一次一趟**：從準備到結束都佔著任務，這段時間 `go_to`、`return_home`、`move` 回 busy。這幾個指令的在場檢查沒有改。
- **`outcome`**：結束的單子多這一段，只有代碼與 ID。`go`（去程的 `errand.code`）、`door`、`near`、`call`（`inside`／`at_door`）、`calls`（播完幾次，0～3）、`answer`、`returned`（`docked`／`stayed`／`dock_unconfirmed`／`return_failed`）、`return_reason`。沒做到的那一步就沒有欄位。
- **完成與失敗**：有叫到人就是 `completed`，沒人回答、被擋下沒回座也算；沒走到、聲音播不出來、中途被叫停或安全停車是 `failed`（或 `cancelled`、`voided`）。
- **`errand-list` 的 `returns_to_dock`**：`--errand-return-home` 開著，而且這條路線最近一次要回座的那一趟真的 `docked`，才是 true。
- **`near`**：回程沒動就被擋下時，回程的 `near` 是空的，單子留著去程的，所以「我留在哪裡」看 `outcome.near`。
- **`departure_available`**：有出發流程、也有叫人的程式才是 true，所以沒給 `--errand-call` 一定是 false。它不看音檔在不在。
- **「現在去叫」**（`ErrandService.start_now`）：和 `go_to` 同一個在場檢查；複誦要在 10 秒內講完，再等 3 秒才走；這一趟記成有人在場。**還沒有對外的入口**，要先在協定加指令。

**已經在那個房間**（使用者 2026-12-25：「直接叫」）：出發前檢查回 `already_here`（離那個房間的目標點 0.12 m 以內）時不開 tapgo、不走路，照到點後的做法在原地叫，`outcome.go` 記 `already_here`。

- 其他出發前檢查照舊：總開關、時間窗、音檔、停止句、頭抬好等 3 秒、電壓與傾角。「用過了」照樣先寫進檔案才叫。
- 位置誤差到上限，或檢查的輸出沒帶誤差時**不叫**，單子失敗，記 `too_far_uncertain`：不知道在哪裡就不出聲。
- 這一趟沒有走路，**不算進連續 5 趟**，也不歸零；按「順利」會回 `run_did_not_drive`。叫人失敗的話照舊歸零。
- 每一趟的紀錄會帶去程的導航速度（`speed_mps`，導航的 `accepted` 行回報的；舊的導航沒有就不記）。**純紀錄**：換了速度不用重走 5 趟。
- 人在同一個房間、但離目標點超過 0.12 m 時，照樣走過去再叫。

**進了房間、被擋在目標點之前**（使用者 2026-12-25：「叫。」）：導航回 `errand.code: "room_reached"`、`call: "inside"` 就停在那裡叫，`outcome.go` 記 `room_reached`，和走到的 `arrived` 分得開。在不在房間裡由導航判定；導航端還沒做這個代碼之前，照舊回 `not_reached`、不叫。

**因為安全原因結束的行程一律不叫**：傾斜、低電壓、Pi 欠壓、緊急停止、翻倒、驅動不一致，或是被人停下、被控制台接手。導航的結果就算寫要叫（包括走到了、進了房間、在門口）也不叫、不回去，單子記那個原因。結果剛到時 duckd 會自己再看一次，導航還不知道的也算。

### 叫人與聽回答（`--errand-call`，預設關）

`errand_call.LocalCaller`。duckd 決定**在哪裡叫、叫幾次、隔多久、結果是什麼**；播一次和聽回答由 `duck-voice --call-out` 做，兩邊的訊息見[聲音說明](../audio/README.md)的「叫人起床」。**這一批只播本機那句不含名字的「起床了」**。

驗證層級：單元測試，加上跑**真的 `duck-voice` 程式**的契約測試（真的 UDP；麥克風、喇叭、關鍵詞引擎是假的，音檔是合成的）。沒有上 Pi、沒有真的出聲、沒有真人回答過。

- **次數與間隔**：最多 3 次，每次播完聽 30 秒再叫下一次；聽到「起來了」「知道了」就停。門關著時用門口那一級音量。
- **能不能叫**：每 5 秒問 `duck-voice` 一次，答案最多用 15 秒。到點時與開車前一刻各看一次，沒準備好就**不出發、不抬頭**，單子的原因是 `call_` 加它的代碼（例如 `call_clip_missing`）。合成的佔位檔算沒準備好（`call_clip_mock`），`duck-voice` 沒回覆是 `call_voice_silent`。duckd 剛啟動、還沒問到時先等。
- **播放期限**：送出到開始播最多 10 秒，這段沒回覆就每秒重送（同一次不會重播）；開始播到播完最多 10 秒。還沒出聲就失敗，隔 2 秒再試；已經出聲才失敗的不重播。
- **有人喊喚醒詞開始對話**：暫停叫人，正在播的會停。「對話中」以 `duck-voice` 的回報為準。心跳照送，停止句照樣有效。對話結束後靜 5 秒，從停下的地方接著做：這次還沒播完就重叫一次，已經播完就把剩下的時間聽完。對話裡說「起來了」不算回答。一趟總共暫停超過 5 分鐘就不再叫（`call_interrupted`）。

| `result` | 意思 | 單子 |
|---|---|---|
| `answered` | 至少播完一次之後聽到回答。只代表有人回答，不代表叫醒了 | 完成 |
| `no_answer` | 叫完、最後一次也聽完了，沒有人回答。叫了幾次看 `outcome.calls` | 完成 |
| `not_listening` | 有播，但總共超過 10 秒沒在聽，**不能說沒有人回答** | 失敗 `call_not_listening`，留在原地 |
| `not_played` | 一次都沒播完 | 失敗 `call_not_played`，留在原地 |
| `interrupted` | 對話太久，沒有叫完 | 失敗 `call_interrupted`，留在原地 |

`calls` 只算播完的次數；播完代表聲音交給播放裝置，不代表有人聽到。一次都還沒播完就收到的「回答」不算（喇叭卡住時，`duck-voice` 也會先回「開始播了」）。

**要跟人說結果的一方（Nous、通知）**：叫了幾次一律用 `outcome.calls`，不能寫死「叫了 3 次」。例如只播完一次、另外兩次沒播成，結果是 `no_answer`、`calls` 是 1，要說「叫了 1 次，沒有人回答」。duckd 自己不組這種句子，只給代碼和次數。

#### 介面（`errand_launch.Caller`）

方法都在控制迴圈裡呼叫，**不能等待**。`request` 裡的 `where` 是 `inside` 或 `at_door`。

| 方法 | 內容 |
|---|---|
| `ready()` | `None`＝可以叫；`busy`＝還不知道，在時間窗內再問；其他代碼＝不出發 |
| `start(request)` | `{"errand_id", "place", "where", "times", "interval_s"}` |
| `poll(nous_connected)` | `{"phase": "calling" 或 "ended", "calls", "result", "paused_s"}`；`result` 只在 `ended` 時看 |
| `stop(cause)` | 馬上停止出聲與聽回答；可能重複呼叫 |
| `step(now)` | 每一圈都叫，沒有單子時也叫 |

- **沒有姓名**：duckd 只給地點 ID。名字只在 Nous 那邊；要說名字，由 Nous 即時出聲。**這一半還沒接**：現在 Nous 沒有只播不收的路徑，照現有通話開會開麥克風。
- `nous_connected` 是 false 時，只能播本機那句不含名字的，次數與間隔不變。現在不管有沒有連線都只播這句。
- 鴨子自己出聲時不算回答。回答在本機比對，聲音不送出去、不存檔。
- 叫人的時候任務心跳還在送（`phase: calling`），停止句照樣在聽，由 duckd 處理。
- 回了不認得的內容或出錯，當成 `not_played`。超過 3 次的最長時間（每次 50 秒，另加 30 秒；對話暫停不算，最多扣 5 分鐘）還沒結束，duckd 會呼叫 `stop`，記成 `call_timeout`。

## 充電座插座：有沒有在充電（`dock_power`，ADR-0033）

`duckd/dock_plug.py`。Nous 讀充電座那顆智慧插座的功率，約每 10 s 用 `dock_power` 告訴鴨子；鴨子只拿來**回報**，任何安全判斷都不讀（有靜態檢查）。

- 任何模式都收（緊急停止、頭停放、休息時段、任務中），不碰控制權與租約。
- `state.battery.charging` 是 true／false／null，null 是不知道，原因在 `charging_why`。`duckd-ctl status` 的 `awake.docked_charging` 跟著它。
- 動過之後只認停下之後才讀到的「有在供電」：看 duckd 最後一次送出的非零履帶速度，不分搖桿、語音或導航；匯流排借給控制台調校時整段當成在動。任務中一律不說在充電。
- 用手把鴨子拿走時履帶沒動，duckd 不會知道，要等插座的新讀值。
- 事件 `charging_started`／`charging_stopped` 只由 duckd 送；變成不知道時不送。duckd 記得上一次送的是哪個：中間經過「不知道」再變成沒在充，照樣送停止；再變回充電中，不重送開始。重啟後當成沒送過。導航送的這兩個事件不再轉給 Nous。
- `drive-status.dock_power`：給導航回充確認用的原始報告，加上算好的年齡與 `usable`／`usable_why`。
- `state.pi_power`：Pi 的欠壓、降頻旗標（沿用 `pi_power.py` 的快取），**沒有電壓數值**。`--pi-supply` 由人設定電源從哪來（`shared_servo_battery`／`separate_unmetered`，預設 `unknown`），不是量到的。
- 還沒有：離座 1 m 以外判成矛盾的規則寫好了，但 duckd 沒有離座距離的來源，現在不會生效；充電中的眼睛表情。
- 時間門檻（30 s 沒收到、停下後 5 s 餘裕）都是暫定、未量測。驗證層級：單元測試（假報告，mock，`tests/test_dock_plug.py`）。**沒有接過真的 Nous 或插座，沒有上 Pi。**

## 聽聲辨位轉頭（`track sound`）

驗證層級：單元測試＋ Mac↔Pi 真實通道（mock）；**實機**：2026-11-26 桌上用真的頭與頭頂的 XVF3800 跑過（[紀錄](../../docs/validation/duckd-head-hardware-2026-11-26.md)），2026-11-29 對話中轉向說話的人（不經 `track`，見「對話時讓頭出力」）左右 30 次 27 次轉對邊（[紀錄](../../docs/validation/duckd-voice-follow-2026-11-29.md)）。角度準不準沒有量。

資料怎麼走：XVF3800 → [`duck_audio.doa`](../audio/README.md#聲源方向doat4)（服務 `duck-doa`）→ UDP `127.0.0.1:8793` 的 `sound` 訊息 → duckd → 頭部 yaw。

| 規則 | 數值（初始值，[`duckd/track.py`](duckd/track.py)） |
|---|---|
| 只在偵測到語音時才有方位 | DOA 服務只在 `speech_detected` 為真時送 |
| 平滑 | 0.8 s 內至少 2 筆、彼此不超過 25° 才採用，取環狀平均 |
| 死區 | 新方位和目前目標差不到 8° 不動 |
| 舵機自噪音 | 頭在動、或停下不到 1.0 s 時收到的方位全部丟掉（2026-11-26 實機：頭一動，舵機聲就被 XVF3800 判成語音，能量比人聲還大；原本的 0.5 s 會來回擺） |
| 超出頭部範圍 | 轉到極限（±0.785 rad＝±45°，再受設定頁的 `head.window_deg` 限制），`tracking_acquired` 事件的 `data.at_limit` 是 `true`。坐著不轉身：`body: true` 會被改成 false |
| 回正 | 8 s 沒有聽到聲音，頭回正（送 `tracking_lost`，`reason: quiet`）；追蹤本身不結束 |
| 來源不見 | 5 s 沒有收到 DOA 服務的存活訊息（麥克風拔掉、服務停了）：結束追蹤，`capabilities.tracking_sound` 變 `unsupported` |

**麥克風裝在哪**（在[設定頁](../settings/README.md)的「機體量測值」改，約 1 秒內生效；還沒裝設定頁時才改 Pi 的 `~/duck/doa/config/doa.json` 並重啟 `duck-doa`）：

| `mount` | 意思 | 換算 |
|---|---|---|
| `head` | 裝在頭上、跟著頭轉（[ADR-0005 §2.3.1](../../docs/adr/ADR-0005-compute-and-sensor-upgrade.md) 的規劃） | 方位相對頭部；duckd 加上當下的頭部 yaw 換成相對身體（[ADR-0003 §4.1](../../docs/adr/ADR-0003-mobile-terminal-wake-and-find.md) 的簡化式 φ ≈ α＋ψ；頭的俯仰、側擺沒有修正） |
| `body` | 裝在身體上 | 方位就是相對身體 |
| `desk`（預設） | 放在桌上、不在鴨子身上 | 當成相對身體。只有麥克風緊靠鴨子、說話的人比較遠時才近似正確 |

`front_angle_deg` 是「麥克風回報的哪個角度對應鴨子正前方」，用 `--calibrate` 量（步驟在 [`robot/audio` 的 README](../audio/README.md#聲源方向doat4)）。沒校準時 `calibrated: false`，服務的存活訊息會帶 `front angle not calibrated`。`counterclockwise` 是角度增加的方向（站到鴨子左邊說話，方位應該是正的）。Pi 上的 `false` 在 2026-11-29 實機確認過：人在左邊方位是 +46°～+72°、在右邊是 −11°～−168°。

## 喚醒詞：轉給 Nous、把對話狀態送回喚醒服務

喚醒詞由 [`duck-voice`](../audio/README.md)（D 線）在本機偵測；duckd 只負責轉手，不碰音訊。

```text
duck-voice ──UDP 8793 {"v":1,"kind":"wake_word","keyword_id":…,"doa_deg":null,"t_ms":…,"mock":…}──► duckd ──事件 wake_word──► Nous
duck-voice ◄──UDP 8794 {"v":1,"kind":"presence","state":…}── duckd ◄──指令 presence── Nous
duck-voice ◄──UDP 8794 {"v":1,"kind":"expression_sound","sound":…,"expression":…,"cause":"nous_express"}── duckd ◄──指令 express（不是 until: speech_end）── Nous
```

- 表情音效（[ADR-0024](../../docs/adr/ADR-0024-expression-sounds.md)）：Nous 的 `express` 被接受、表情有音效、而且不是說話情緒時，duckd 送一個提示；播不播（總開關預設關、本機靜音、對話中、夜間、節流）由 `duck-voice` 決定。presence 換的表情、設定頁「在鴨子上預覽」都不送。

- 每一則喚醒送一個 `wake_word` 事件，`data` 是 `keyword_id`、`doa_deg`（往鴨子的左邊為正；不知道是 `null`）、`doa_frame`、`doa_source`、`mock`。方位用 2 秒內最新的聲音方位補（`duck-doa` 沒在跑就是 `null`）。
- 連不上 Nous（沒連線或租約過期）時**丟掉、不補送**；`duckd-ctl status` 的 `wake` 有計數。
- 本機反應：目前是 `idle`／`sleeping`／`error` 時先把 presence 設成 `wake`（抬頭；有方位而且「聽聲轉頭」開著就轉向聲源）。Nous 的 presence 一來就由它接手；8 秒沒人接手自己回 `idle`。對話期間頭維持朝向聲源。
- presence 每次改變就送給喚醒服務，另外每 5 秒重送；喚醒服務在不是 `idle` 時不偵測喚醒詞。`--voice-port 0` 可以關掉。
- 不需要頭部接手就能轉送事件（頭沒接手時只是不動）。

驗證層級：單元測試、對假 hub 的端到端、Pi 上不出力的實測（手動觸發）；**實機**：2026-11-27 使用者說「Hey 鴨子」開始對話（對真的 Nous，[紀錄](../../docs/validation/duck-first-voice-call-2026-11-27.md)），2026-11-29 喚醒後頭部自動接手並轉向聲源（[紀錄](../../docs/validation/duckd-voice-follow-2026-11-29.md)）。頭在動時舵機聲會不會誤觸發喚醒詞**沒量**（對話中喚醒服務本來就不偵測）。見[驗證紀錄](../../docs/validation/duckd-wake-relay-2026-11-27.md)。

在 Pi 上手動檢查（不會讓舵機出力；`duck-voice` 要先停著，因為假 hub 要占 8794）：

```bash
ssh duck-pi4 'cd ~/duck/duckd && ~/duck/duckd-venv/bin/python -m duckd.mock_hub --port 8795 --wake'   # 另一邊用 --url ws://127.0.0.1:8795/duck-link 啟動 duckd
```

## 眼睛外環：鏡頭開著 → 青色（ADR-0006 §4.2.2）

- duckd 用感知（[`duck_perception.live --send`](../perception/README.md)）每秒送到 UDP 8793 的來源狀態判斷鏡頭是否在串流：
  `{"v":1,"kind":"status","source":"face","ok":true,"mock":false,…}`。`ok: true` 而且 `mock: false` 才算鏡頭開著；
  **超過 3 秒（`CAMERA_STATUS_FRESH_S`）沒再收到就當作沒開**，感知結束時送的 `ok: false` 會讓外環立刻變回去。
- 鏡頭開著時外環一定是青色實心（需要幫忙時青黃交替），表情、對話狀態、眨眼都蓋不到；鏡頭開著時休息不顯示閉眼睡著。
- 設定頁的畫面亮度（`eyes.brightness`，最低 0.1）會調暗表情與外環，但**青色環不低於 0.55**（`duck_eyes.status.CAMERA_MIN_LEVEL`，夜間也一樣）。
- 設定頁可以挑外環的外觀（`eyes.ring.*`：粗細 7～15 px（超過 10 px 會蓋住表情外緣，外環在最上層）、鏡頭沒開時的亮度、三組配色、對話時呼吸或常亮、待機外環顯示或不顯示），duckd 即時套用、`eyes.ring_style` 回報在用的值。這些都**改不到「鏡頭開著」**：仍是青色實心、亮度 ≥ 0.55、寬度 ≥ 7 px；配色組合都避開青色系（測試逐組檢查）。
- 設定頁的「自動眨眼」（`eyes.auto_blink`，預設開）即時套用，`duckd-ctl status` 的 `eyes.auto_blink` 是渲染端目前的值。關掉後正在眨的那一下會眨完，眨單眼、想睡與剛醒的眼皮動作照常；設定檔沒有這個 key 時一直會眨。驗證層級：單元測試（含真的子行程、mock 身體）；實機由使用者看過每秒 3 幀時的開與關（[2026-12-27 紀錄](../../docs/validation/auto-blink-on-duck-2026-12-27.md)），休息時每秒 2 幀沒看過。
- 節慶圖示（`eyes.festive`，預設開，即時套用）：節日前兩天到當天、醒著待機時，每隔 1～3 分鐘（隨機）顯示約 5 秒。時機在 `festive_eyes.py`，待機條件在 `core._festive_idle`，節日表在 [`duck_eyes/festive.py`](../eyes/README.md)。對話、任務、警示、電池預警、指定的表情一來就讓開，充電中照樣顯示；Pi 沒對時或休息時段不顯示。`duckd-ctl status` 的 `festive` 是今天的節日與現在有沒有在顯示，`eyes.festive_icon` 是渲染端正在畫的圖示。送給 Nous 的 `expression` 仍是底下的表情，協定沒有改。驗證層級：單元測試＋預覽圖；2026-12-30 已裝上鴨子，狀態回報顯示過元旦圖示，12-31 使用者說「圖示清楚」；開始對話時會不會馬上讓開還沒在鴨子上看過（[紀錄](../../docs/validation/festive-eyes-2026-12-30.md)）。
- `duckd-ctl status` 的 `eyes.camera_streaming`（duckd 判斷的鏡頭狀態）與 `eyes.ring`（最近一幀實際畫的外環，例如 `camera_on`、`conversation`、`standby`）可以拿來核對。
- 限制：鏡頭有沒有開，duckd 只知道感知**說的**（#84 起感知不加 `--send` 也每秒送狀態）。
- 驗證層級：單元測試；**實機** 2026-11-29（使用者目視鏡頭開著外環變青色、關掉後回來；設定頁外環選項都對），見[驗證紀錄](../../docs/validation/eyes-ring-2026-11-29.md)。

## 眼睛的渲染心跳（給鏡頭服務用，ADR-0013 §2.3）

`duckd-ctl status` 的 `eyes` 裡：

| 欄位 | 意思 |
|---|---|
| `panel` | `gc9a01`＝實體螢幕開著，而且眼睛子行程 3 秒內有回報；其他情況（子行程死掉或卡住、螢幕打不開、SPI 送失敗後放棄螢幕）都是 `virtual_png` |
| `last_sent_age_s` | 最後一次把一幀**送進實體螢幕的 SPI** 到現在幾秒。由 duckd 在查詢當下重算（兩個行程共用 `CLOCK_MONOTONIC`），所以子行程死掉、卡住、SPI 卡住或送失敗時，這個數字會一直變大。從來沒送過就沒有這個欄位 |
| `last_sent_mono` | 同一個時間點的原始值（`time.monotonic()`），除錯用 |
| `process` | 子行程的 pid、是否活著、重啟次數、最近一次回報距今幾秒 |

- 判斷心跳正常：`panel == "gc9a01"` **而且** `last_sent_age_s` 存在且 ≤ 1.0。兩個都要看：SPI 卡住時子行程還在回報、`panel` 仍是 `gc9a01`，只有年齡看得出來。`duckd-ctl status` 本身失敗（duckd 沒在跑）也要當作心跳失敗。
- 子行程每 0.25 秒回報一次；每一幀都會送（畫面沒變也送，只是送的像素少），幀率最低 2 fps，所以正常時年齡在 0.5～0.8 秒以內。
- 單元測試（真的子行程＋假螢幕）：正常時一直 ≤ 0.6 秒；子行程被 kill 後 1.5 秒內判斷為失敗；SPI 送失敗 → `virtual_png`；SPI 卡住 → `panel` 仍是 `gc9a01` 但年齡超過 1 秒。
- **測不到的情況**：GC9A01 沒有回讀，心跳只代表「資料送進 SPI 了」。螢幕斷電、排線鬆脫、背光壞掉時 duckd 照樣在送，心跳正常。2026-11-29 下午兩片螢幕全暗（判斷是供電線），duckd 完全不知道，就是這種情況。這種情況只能靠硬體直連的鏡頭電源指示燈（ADR-0006 §4.2.2，還沒裝）與人眼。

## 眼睛螢幕定期重新初始化、`duckd-ctl eyes-reinit`

2026-11-29 晚上：兩片眼睛背光亮著、畫面全黑，duckd 一切正常（一直在送、心跳 0.15 秒）。重開眼睛子行程（拉 RES＋初始化）後恢復，判斷是螢幕控制器被重置（3.3 V 或 RES 線瞬斷、接觸不良）回到睡眠、顯示關閉的狀態；之後只收到局部更新，不會自己回來。面板沒有回讀，duckd 看不出來，所以：

- **定期軟重新初始化**：每 `--eyes-refresh-s` 秒（預設 30；0＝不做；範圍 5～600）重送兩片的初始化暫存器＋SLPOUT＋DISPON，下一幀整幀重送。不拉 RES、不關背光：正常的控制器收到一樣的值，畫面不變。最壞情況黑屏 30 秒就自己回來。
- **定期硬重新初始化**：每 `--eyes-hard-refresh-s` 秒（預設 60；0＝不做）改做硬的（拉 RES），那一次取代軟的。兩眼會黑一下（約 0.3 秒）。原因：2026-11-29 晚上第二次，一眼黑了超過 1 分鐘，軟的做了好幾次都沒救回來，手動硬的一次就回來；使用者選「每 1 分鐘硬的一次」，所以最壞情況黑 1 分鐘。
- **設定頁**：「眼睛」區的進階項目 `eyes.panel.refresh_s`（軟）、`eyes.panel.hard_refresh_s`（硬）可以即時改（0＝不做，5～600 秒），會蓋過上面兩個啟動參數。實體螢幕沒在用時，頁面標「已讀到，但現在不會動」。
- **手動**：`~/duck/duckd/duckd-ctl eyes-reinit`（預設**硬**：拉 RES，背光關到下一幀送完，會黑一下）；`--soft` 只重送暫存器。回覆 `status: confirmed` 只代表指令與整幀畫面送進了 SPI，畫面有沒有回來要人看；3 秒內沒做完回 `unknown`。不碰舵機、不重啟 duckd。
- 都在送畫面的那條執行緒做（和送幀同一條，SPI 不會被兩邊同時用）；失敗和送幀失敗一樣：放棄實體螢幕、退回虛擬面板。
- `duckd-ctl status` 的 `eyes`：`refresh_s`、`hard_refresh_s`、`panel_reinits`（`auto`＝軟、`auto_hard`＝硬、`manual` 次數）、`last_reinit_age_s`、`reinit_ms_max`（最近 20 次裡最久的一次，不含之後那一幀整幀重送）。
- 驗證層級：單元測試（假 SPI／GPIO 檢查送出的指令與腳位、真的子行程＋假螢幕）；實機見[驗證紀錄](../../docs/validation/eyes-panel-reinit-2026-11-29.md)。
- 還是測不到：3.3 V 一直斷著、排線一直鬆著。重新初始化只救「控制器被重置後又有電」的情況。

## 地面投影（`--projector`，預設關）

用接在 Pi HDMI 的投影機把字卡、圖片或測試圖投在地上（[ADR-0040](../../docs/adr/ADR-0040-floor-projector.md)，畫面由 [`robot/projector`](../projector/README.md) 畫）。驗證層級是**單元測試**（假的畫面與 HDMI）；沒有上 Pi，沒有接過投影機。設定頁可以選用紅外線開關投影機（預設不用），也沒有接過發射器。

| 參數 | 意思 |
|---|---|
| `--projector fb` | 打開這個功能，輸出到 Pi 的畫面記憶體；`mock` 是模擬輸出，`off`（預設）是沒有這個功能 |

打開之後，設定頁「投影」的總開關還是預設關，兩個都開才會投。

```
~/duck/duckd/duckd-ctl projector-test    # 投測試圖
~/duck/duckd/duckd-ctl projector-off     # 關掉
~/duck/duckd/duckd-ctl projector-ir-power  # 只送一次遙控器的電源鍵（要先選「紅外線遙控」）
~/duck/duckd/duckd-ctl projector-status  # 只看狀態；duckd-ctl status 的 projector 也有
```

- **`projector-test` 的 `ok` 只代表開始做**，有沒有顯示看狀態的 `phase` 與 `last_error`。光有沒有照到地上，鴨子讀不到。
- 所有操作都在一條專用執行緒做，畫圖在子行程。控制迴圈與 `core.lock` 只讀它留下的快照，所以關畫面等幾秒也不會卡住。`ack` 由這條執行緒晚一點送。
- 設定頁改了就即時套用；測試圖投著時存檔，畫面會跟著變。
- 紅外線是單向的：送出成功不代表投影機收到，`power` 一律是 `unknown`。
- **電池電壓偏低會自動關投影**，恢復之前不接新的（和眼睛的快沒電預警同一條線，預設 7.2 V；讀不到舵機電壓時不會觸發，ADR-0040 §8.1）。
- 停止、緊急停止、移動、Nous 斷線都不動投影，安全判斷不讀投影的狀態。
- duckd 結束時一邊關投影一邊放頭；用紅外線時最多多等 10 秒把關機鍵送完。當掉時子行程會自己把畫面變黑，但投影機的電源沒有人關。
- log 不記標題、內文與圖片。
- 上鴨子前要做：duckd 的環境裝 Pillow（部署腳本還沒加，沒裝時狀態會寫「沒有裝畫圖套件」）、確認中文字型與 `/dev/fb0` 的權限、量控制迴圈的時間有沒有受影響（**送紅外線時也要量**，ADR-0040 §5.3）。

## 鴨子燈（`--light`，預設關）

一片白光 LED 模組，鴨子自己開關。現在做到腳位輸出、本機指令，以及 [duck-link 的 `light` 指令與狀態](../../protocol/README.md#鴨子燈2026-12-27不升版號)。零件還沒到，驗證層級是**單元測試（假的 GPIO）**，沒有上 Pi、沒有實機。接線與零件由 `hardware/duck_light/` 負責（規劃中）。

| 參數 | 意思 |
|---|---|
| `--light gpio` | 打開這個功能；`mock` 是模擬輸出，`off`（預設）是沒有這盞燈 |
| `--light-pin 16` | GPIO 編號（BCM），預設 16（實體腳 36）。0～3、5～11、26 已經給別的零件用，選到就不開 |

```
~/duck/duckd/duckd-ctl light-on      # 開
~/duck/duckd/duckd-ctl light-off     # 關
~/duck/duckd/duckd-ctl light-status  # 只看狀態；duckd-ctl status 的 light 也有
```

- **`ok` 和 `on` 只代表 GPIO 腳位的電位回讀正確**。鴨子沒有感測器知道燈真的亮了：線鬆了、模組壞了、5 V 沒來，回讀一樣是「開」。
- 回讀和要求的不同、寫不進去、腳位打不開，都回 `ok: false` 加 `cause`，下次開關會再試。
- duckd 啟動與結束時都是關；開始結束就先關燈，再慢慢放頭。當掉或被強制砍掉時，由服務的 `ExecStopPost` 關。整片 Pi 當機時程式管不到，要靠接線的下拉與重新開機。
- 沒有時段限制，也沒有「最多亮多久」。停止、緊急停止、低電壓、Nous 斷線都不動燈；燈打不開時其他功能照常，安全判斷不讀燈的狀態。
- **還沒量過溫度，不要長時間點亮**：這片小板沒有散熱片，連續亮可能過熱。優先用硬體解決（散熱片、降功率、換低瓦數的燈），解決不了才加限時，連冷卻時間一起算。第一次點亮要量溫度，使用者在場並同意。
- 為什麼選 16：鎖定版上游 runtime（`376de654`）、我們的服務與文件都沒有用到。25 是上游的投影燈腳，只有上游步態開了 `projector` 才會動它；17 預留給機身緊急停止鈕（ADR-0009）。
- 還沒做：Nous 端的工具，所以**現在用說的還不能開關它**；控制台按鈕。

## 還沒做

- **實機走路**：`gait_host.py` 只做到「不改上游、載入鎖定 commit 的腳本、把手把換成仲裁器」的載入測試（假硬體）。主程式還沒有把 `walk` 接過去，duckd 與步態 host 之間的本機通道（ADR-0009 §2.3 的 UNIX datagram）也還沒做。頭部直控與步態 host 不能同時用匯流排，切換流程還沒設計。
- 眼睛：已移到自己的行程，但對話中控制迴圈仍約 10 次 overrun／分鐘（判斷是 CPU 被瀏覽器與眼睛分走，子行程已設 nice 5，效果沒量）。
- 鏡頭服務那一半的「眼睛當掉就關鏡頭」（D 線，用上面的心跳）。
- 天線、音效 cue、動作定義檔的 `vel`／`antennas`／`cues` 軌。（表情的音效另外處理：Nous 叫的表情有音效時，duckd 送 `expression_sound` 提示給 `duck-voice`，見 [ADR-0024](../../docs/adr/ADR-0024-expression-sounds.md)；duck-link 的 `sound` 指令仍然 `unsupported`。）
- 頭部角速度、角加速度上限的模擬量測（ADR-0015 §2.3 要求；目前直接用 30°/s 的保守值）。
- 跌倒偵測、手把接管的規則寫在仲裁器裡並有單元測試，但主程式沒有 IMU 與手把輸入可餵。BNO055 已改用 i2c-gpio、修正軸向並校正（2026-11-28，[紀錄](../../docs/validation/bno055-i2c-2026-11-28.md)），只是 duckd 還沒讀它。
- `state.link.rtt_ms` 一直是 `null`：往返時間由 Nous 端用心跳回聲量，鴨子端量不到。
- 協定上的缺口寫在 [`protocol/proposals/a-duckd-gaps.md`](../../protocol/proposals/a-duckd-gaps.md)。
- 原地蹲低／起立：duck-link 還沒開放（協定提案 [`a-posture-command`](../../protocol/proposals/a-posture-command.md)）。見下一節。

## 對話時讓頭出力（`features.head_auto_engage`，預設關）

設計：[ADR-0014 補充](../../docs/adr/ADR-0014-duckd-head-direct-and-single-process.md#補充2026-11-28對話時讓頭出力聽聲轉頭只在對話中)；驗證：[11-28 紀錄](../../docs/validation/duckd-head-auto-engage-2026-11-28.md)（單元測試＋mock）、[11-29 實機紀錄](../../docs/validation/duckd-voice-follow-2026-11-29.md)（使用者在場，腿不動；自動接手 2 次、自動放開 2 次、失敗 0）。Pi 上現在是打開的。

- 鴨子設定頁「對話時讓頭出力」開著時：presence 進入 `wake`／`listening`／`thinking`／`speaking`（包括鴨子本機聽到喚醒詞）就接手頭部 4 顆；對話結束 120 秒後放開，回到接手時的位置與扭力狀態。關著時跟以前一樣不會自己接手（測試證明匯流排一次都不開）。
- 接手失敗（舵機控制台占著匯流排、緊急停止、跌倒、低電壓、過熱）時 30 秒後再試，原因在 `duckd-ctl status` 的 `auto_engage`。
- 本機 `duckd-ctl engage` 的不會被自動放開。
- 聽聲轉頭只在對話中轉，對話外頭停住（`tracking_paused`）。
- 對話中轉向說話的人（ADR-0014 補充 §E；2026-11-29）：不用 Nous 送 `track`，鴨子「在聽」時跟著 `duck-doa` 的方向轉頭，想事情／說話時維持面向，對話結束回正。狀態看 `duckd-ctl status` 的 `voice_follow`。**在家充電時忽略背後的聲音**（使用者 2026-12-24；設定頁「充電時忽略背後的聲音」，預設開）：確定在充電（`awake.docked_charging` 是 true，看智慧插座）時，方位超出頭左右上下限（預設 ±45°）的聲音不跟，被叫醒時也不轉過去；代價是人站在背後說話時頭不會轉。沒在充或不知道時照舊。`voice_follow.ignored_behind` 有計數。Nous 還沒送插座狀態時這項不會有作用（`settings_inactive` 會寫）。驗證層級：單元測試（mock）。每次轉頭 log 會多一行「轉頭依據」（也在 `voice_follow.last_basis`）：收到的方位 `heard_deg` 與座標 `frame`、當時頭的角度、採用幾筆與最低信心、頭停下多久 `head_still_s`、進入「在聽」多久、距離上一次收到大於 0 的說話音量多久。這是查「聽聲轉頭左右來回」（2026-12-24 實機）用的紀錄，不改判斷。duckd 不知道喇叭是不是真的在播，duck-doa 也沒有送語音能量，所以沒有這兩項。實機試過 ±15°、±30°、±45°：±45° 時右邊 22 次全對、左邊 8 次對 5 次；線材在 45° 會不會被拉到沒有檢查。
- **頭部的優先順序**（ADR-0014 補充 §F；2026-11-29）：安全與 `stop` 永遠最先；其次是 Nous 的 `look`（停留到 ttl 與「到位＋`head.look_hold_s`」較晚者，預設 10 秒；2026-12-24 前固定 3 秒）與動作（播完為止）；最後才是對話小動作、轉向說話的人、說話點頭。停留期間 presence 照樣更新眼睛，只是不搶頭；停留結束交還。`duckd-ctl status` 的 `head_hold` 看得到。**用說的叫它轉頭**（使用者 2026-12-24，整合線轉述：「停 10 秒，期間不跟著說話的人轉」「可以，最多到左右 45°」）：對話中（presence 在 wake／listening／thinking／speaking）的 `look` 不受接手視窗（`head.window_deg`，預設 ±15°）限制，只受各軸上下限（頭左右預設 ±45°）；對話外的 `look`、閒置與對話的頭部小動作照舊受視窗限制。停留中不轉向說話的人；新的 `look`／`gesture` 直接蓋掉（最後指令優先）。ack 照舊帶 `applied`（實際目標）與 `clamped`；`applied` 多一個 `hold_s`（到位之後頭停在那裡幾秒才交還，ttl 比較長時會比設定值長）。驗證層級：單元測試（MockBody、合成聲音方位，mock），沒有實機；超過 ±15° 時要看眼睛螢幕的線（12 月實機轉頭時螢幕花過，原因沒有確認）。duckd 的 log 會記 `look` 的角度與動作名稱（不記對話）。本機可以用 `duckd-ctl look --head-pitch 10 --hold 3` 直接試角度（要先接手；回覆帶實際可動範圍 `bounds_deg`）。方向（2026-11-29 實機）：`head_pitch` 正＝抬頭、`neck_pitch` 正＝往後仰。放開時頭往前垂下的問題（[紀錄 §4](../../docs/validation/duckd-look-priority-2026-11-29.md)）已改成放開時保持扭力（ADR-0014 補充 §G）。
- `duckd-ctl status` 多了 `commands_by_action`、`presence_log`、`speech_level_seen`、`settings_inactive`；設定頁用 `settings_inactive` 顯示「已讀到，但現在不會動」。

## 用說的改設定與叫表情（ADR-0021）

規則與說法表是 E 線的 [`duck_settings.voice`](../settings/duck_settings/voice.py)；這裡是 [`duckd/voice_in.py`](duckd/voice_in.py)。驗證層級：**單元測試（mock）**（`tests/test_voice_settings.py`），沒有實機語音測試。

- 讀 `~/duck/settings/voice.json`（要帶 `--settings-dir`），每秒看一次說法表與 `moves.json` 有沒有變；變了就重送 `hello`。
- `hello.voice_settings`：能用語音改的項目、允許的方向與說法（不帶目前的值）。`hello.voice_expressions`：有說法、眼睛叫得出來的表情。
- `settings_change {key, direction, value?}`：照方向規則算出新值，用來源 `duck_link` 寫進設定（記進 `changes.jsonl`）。被擋回 `not_allowed`／`privacy`／`out_of_range`／`unknown_name`／`unsupported`；不夾限。ack 的 `accepted` 只表示寫進去了，`data.effective` 是當下的狀態。
- `settings_get {keys?}`：值、`effective`（照各服務回報，和設定頁同一套判斷）、`last_change`。Nous 改完後等 `check_after_s`（2 秒）再讀。
- `duck_settings` 沒有 `voice`（設定頁是舊版）或沒帶 `--settings-dir`：hello 不帶這兩個欄位，兩個指令回 `unsupported`。`duckd-ctl status` 的 `voice_phrases` 看讀到的版本與問題。

## 語音動作（具名動作，`moves.json`）

設計：[提案](../../nous_adapter/docs/voice-move-mapping-proposal.md) §3.3；對應表的格式、驗證與讀寫是 [`duck_settings.moves`](../settings/duck_settings/moves.py)（E 線）。驗證層級：**單元測試（mock）**，實機沒有試。

- 讀 `~/duck/settings/moves.json`（要帶 `--settings-dir`），帶 duckd 的頭部上限與動作庫名稱檢查；每秒看一次檔案有沒有變。
  不合格的那一筆不用，原因列在 `duckd-ctl status` 的 `moves.problems`；`duck_settings` 沒有 `moves`（設定頁還是舊版）時照常運作，只是沒有具名動作。
- `hello.moves`（頂層，不在 capabilities 裡）：啟用中、可以播的具名動作，只有名稱、標籤、說法（不帶角度）；同一批名稱也列在 `gestures`。
  頭有出力、或開著「對話時讓頭出力」時才列。清單變了（對應表改了、頭接手或放開）就**重送 hello**（協定沒有 `moves_changed`）。
- `gesture` 的 `name` 是具名動作時依 `steps` 播：
  - 起點是當下的頭部位置；`pose` 沒給的軸不動。
  - 角度照「程式上限 ∩ 接手位置 ± 視窗」再夾一次，`ack.clamped`。
  - 到位時間在 30°/s 限速下做不到時拉長。
  - `gesture` 步驟播動作庫的動作，頭不在 0 時先回正。
  - 總長上限 20 秒，超過就拒絕；ttl 只管多久內要開始。
  - 停用的內建 nod／shake／tilt 退回同名的動作庫動作。
  - 動作庫動作沒有實機驗證過的具名動作不列出。
- 每一個開始的 `gesture`（動作庫或具名）最後都送 `gesture_done`：播完 `completed: true`；中止 `completed: false` 帶 `reason`（`stop`、`interrupted`、`estop`、`link_lost`）。`ack.applied.duration_s` 是預估總長。
- 本機試播（設定頁）：

```bash
~/duck/duckd/duckd-ctl status   # moves：head_limits_deg、gestures、revision、problems、bounds_now_deg（頭有出力時）；try_move：play_id、state、reason、step
```

  socket 請求 `{"cmd":"try_move","id":"look_up"}` 或 `{"cmd":"try_move","move":{…}}`，立刻回 `{"ok":true,"play_id",…,"clamp_detail",…}`；失敗回 `code`：`not_found`／`invalid`（`errors`）／`disabled`／`busy`／`blocked`／`engage_failed`／`unavailable`（沒有對應表）。`{"cmd":"try_move_stop"}` 停在目前位置。
  頭沒出力時短暫接手，播完或中止後放開（回到接手位置，扭力保持）。不需要 Nous 的租約。試播不送 `gesture_done` 給 Nous。

## 拆腿版（履帶）機體設定（`body_profile=legless`，2026-12-11）

拆腿版的硬體見 [`hardware/tracks/README.md`](../../hardware/tracks/README.md) §14：每邊拆掉髖 pitch、膝、踝（ID 12～14、22～24），留下的髖 yaw、髖 roll（ID 10、11、20、21）鎖在骨盆架上，必須關扭力。duckd、舵機控制台、步態 host 讀**同一份**設定（[`servo_console/body_profile.py`](../servo_console/servo_console/body_profile.py)）：

- 設定方式：在 Pi 上寫 `~/duck/body_profile.json`，內容 `{"body": "legless"}`，再重啟 duckd 與 duck-console（重啟前頭會放到休息姿勢）。**沒有這個檔案就是雙足**（現在的行為）。改回雙足：刪掉檔案或寫 `{"body": "biped"}`。命令列 `--body-profile legless|biped` 會蓋過檔案（開發用）。檔案壞掉或值不認得：程式拒絕啟動，不猜。
- duckd：只碰頭頸 4 顆；ID 10、11、20、21 只能讀、只能關扭力（白名單包裝 `HeadOnlyBus` 擋掉寫目標與開扭力），接手頭時檢查一次，開著就關掉並讀回，結果在 `duckd-ctl status` 的 `body_profile.hips_locked`；讀不到（例如沒接）只回報，不擋頭。ID 12～14、22～24 從頭到尾不碰。
- `--legs`（`DUCKD_TEST_ARGS`）在拆腿版不生效，`status` 的 `body_profile.legs_flag_ignored` 會是 `true`。
- `walk-start`、`engage-legs`、`posture` 一律拒絕並回報「拆腿版…」的原因；給 Nous 的能力 `walk` 是 `unsupported`（`legless body profile: biped gait removed; track drive not integrated yet`）。履帶驅動後端另外做。
- 步態 host（`gait_host_main.py`）自己也讀設定檔：拆腿版或檔案壞掉就不啟動。
- 頭部功能（對話、表情、轉頭、休息姿勢）照舊。
- 驗證層級：**單元測試＋模擬匯流排**（`tests/test_body_profile.py`、`servo_console/tests/test_body_profile.py`），沒有在拆腿的實機上跑過。

### 髖舵機沒接線或拆掉（`hips`，2026-12-27）

使用者 2026-12-27 決定：髖舵機 10、11、20、21「先只拔線」，之後有空再換成假髖塊。同一個 `~/duck/body_profile.json` 多一個可以不寫的欄位：

| `hips` | 意思 | duckd 的行為 |
|---|---|---|
| `"wired"`（**預設**，沒寫就是這個） | 接在匯流排上 | 和上面一樣：接手時與每 2 秒讀一次，開著扭力就關掉 |
| `"unwired"` | 留在身上當骨架，沒有接線 | 不讀、不寫；`hips_locked` 是 null，不再顯示讀取錯誤 |
| `"removed"` | 已拆掉，換上假髖塊 | 同 `unwired`，只有文字不同 |

例：`{"body": "legless", "hips": "unwired"}`。`"body"` 要維持 `"legless"`，部署腳本靠它決定開不開履帶。值不認得，或雙足配上 `unwired`／`removed`：拒絕啟動。

- **設成沒接線，但這四個 ID 又有回應**：和腿部 ID 一樣當成設定與實機不符。duckd 不接手、`drive-start` 拒絕、控制台不進調校模式，訊息列出 ID 與處理方式。這時四個 ID 只准 ping，連關扭力都不送。
- **更新和拔線可以分開做**：新程式配舊設定、線還接著，行為和現在一樣。設定檔只在啟動時讀，所以拔線當天才改：寫好 `hips` → 正常關機 → 關舵機電源 → 拔線改接 → 開舵機電源與 Pi。開機時設定與接線已經一致，頭不會無法接手。
- 拔了線卻忘了改設定：頭和履帶照常，狀態會一直顯示讀不到髖，控制台進不了調校模式。
- 改了設定卻沒拔線：下次啟動時頭不接手；把 `hips` 改回 `wired` 再重啟就恢復。
- 退回舊版程式：舊版不認得 `hips`，會當成 `wired`，結果同「忘了改設定」。
- 電壓、溫度：duckd 只看頭部 4 顆，不受影響。控制台從 8 顆變 4 顆，電壓仍取中位數，溫度仍取最高的一顆。
- `duck_config.json` 裡這四顆的偏移不會動。
- 命令列 `--body-profile legless` 不讀設定檔，一律當成 `wired`。
- 驗證層級：**單元測試＋模擬匯流排**（`tests/test_hips_unwired.py`、`servo_console/tests/test_hips_unwired.py`）。沒有在實機上拔線試過。

## 履帶驅動（拆腿版 `--tracks`，2026-12-11）

設計與限制寫在 [`duckd/tracks.py`](duckd/tracks.py) 開頭，摘要如下。驗證層級：**單元測試＋模擬匯流排**（`tests/test_tracks.py`；模擬匯流排的輪模式是假的動態），**沒有在實機上跑過**，速度單位、方向、左右安裝正負號都還沒核對。

- 啟用：拆腿版機體設定加 `--tracks`（2026-12-19 起 `deploy_duckd.sh` 讀到拆腿版就預設加；`DUCKD_EXTRA_ARGS` 可覆寫，或 `DUCKD_TEST_ARGS`），只能和 `--body head` 一起用；雙足時加 `--tracks` 會拒絕啟動。
- **duckd 自己驅動履帶的兩顆舵機（ID 照校正檔，預設 40、41），不走 ADR-0022 的匯流排交接**：匯流排一直在 duckd 的 HeadBody 手上，履帶透過 `HeadBody.drive_io()` 用同一個匯流排物件和同一把鎖。白名單包裝只讓 40、41 做輪模式讀寫（`read_mode`、`read_drive_fast`、`write_speeds`）、讀狀態、開關扭力，不能寫目標位置；頭不能收速度。
- 匯流排讀寫、出力／關扭力、安全判斷、斜坡、寫速度都在 [`servo_console/track_core.py`](../servo_console/servo_console/track_core.py)，控制台的拆腿版用同一份（2026-12-12 合成一份）；duckd 這邊只管狀態、每筆 3 s 的指令、停著 10 s 關扭力、里程。核心重用 [`robot/tracks`](../tracks/README.md) 的 duck_tracks（直接相依，不複製）：差速、速度上限、加速 0.5 m/s²、減速 1.0 m/s²、0.5 s 指令期限、溫度／電壓／狀態位元／堵轉／讀取失敗的停車條件（溫度、電壓要最近 3 筆有 2 筆過門檻，每 0.25 s 讀一次，最久 0.5 s；單筆離群寫進 log；2026-12-19 起）、里程。寫速度失敗、關扭力也沒確認（例如 USB 被拔掉）時，`fault` 和 log（ERROR）會寫「匯流排可能已斷……請立刻切斷舵機電源」，`torque_off.confirmed` 是 false（單元測試）。部署腳本會把 `duck_tracks` 一起複製到 Pi。
- 拆腿版發現匯流排上還有腿部 ID（12～14、22～24）就拒絕：接手頭部（`engage`）和 `drive-start` 都會 ping 這 6 顆，有回應就回「設定與實機不符」（ADR-0026 §2.5；腿裝回去了就把機體設定改回 biped）。白名單只讓這 6 顆被 ping，其他讀寫一律擋。
- 本機指令：`duckd-ctl drive-start`（ID 40、41 要回應、已經是輪模式，duckd **不會自己改模式**；電壓、溫度正常；先寫速度 0 再開扭力並讀回）→ `drive-cmd --vx … --yaw … --duration …`（`vy` 不支援，不是 0 就回 `unsupported`；每筆最多 3 s）→ `drive-stop` → `drive-status`（狀態、停車原因、里程）。`status` 也有 `tracks` 欄位。
- 停車一律照減速斜坡降到 0，停穩後關扭力（輪模式關扭力＝滑行）。安全條件觸發就鎖住，要再 `drive-start`。緊急停止同樣走斜坡；斜坡途中再一次就直接關扭力。停著超過 10 s 沒有指令就關扭力。duckd 要放開匯流排（rest、借給控制台、停止服務）前，先寫速度 0、關扭力。
- 給 Nous 的 `walk` 是 `unsupported`（拆腿版沒有步態，`cause: legless`）；用說的短距離移動走 `move`（見「用說的短距離移動」）。
- 邊開車邊對話（2026-12-19）：舵機控制台加 `--tracks-via-duckd` 時，「履帶」分頁經這裡的 `drive-*` 開車，不借匯流排，頭照常處理對話（見 [servo_console README](../servo_console/README.md#邊開車邊對話經-duckd-開車--tracks-via-duckd2026-12-19)）。履帶在出力（`ready`／`stopping`）時，對話結束的自動放開與停放閒置的放下頭都先等履帶回到 `off`（`Duckd.tracks_active`）；低電壓、過熱、緊急停止照舊立刻放。`drive-status` 多了 `wheels`（每顆電流、電壓、溫度…，和控制台同一份欄位）與 `drive`（指令、斜坡後輸出、停止、急停）。驗證層級：單元測試，**沒有實機**。
- 左右 ID 與安裝正負號讀這台車的校正檔 `~/duck/tracks_calibration.json`（`--tracks-calibration` 可指到別的檔；台架 CLI、控制台同一份，見 [robot/tracks](../tracks/README.md#這台車的校正檔左右-id安裝正負號)）。沒有或讀不懂：`drive-start` 回「方向未校正」，不開扭力；`drive-status` 的 `calibration` 欄位寫目前的值與來源。
- **航向回饋（ADR-0027，A2，2026-12-19）**：`--tracks` 時 duckd **常駐持有 BNO055**（[`duckd/imu.py`](duckd/imu.py)），借出舵機匯流排時也不放開；控制台不開 I2C。
  - 一條讀取執行緒（`duck_tracks.heading.BackgroundGyro`，每 0.02 s）讀 gyro（z 軸給航向），每 2 次順便輪流讀 euler、accel、校正狀態、溫度（各約 5 Hz）。
  - 比例係數讀 `~/duck/imu_calibration.json`（`--imu-calibration` 可指到別的檔），只在讀取那一層套一次。沒有檔＝未校正（1.0）；壞檔＝履帶拒絕開車。
  - **移動一律參考 BNO055**：IMU 打不開、讀不到超過 0.3 s、開機後零點偏差還沒估過（要靜止 1 s）、校正檔壞了 → `drive-start` 拒絕，`reason` 是 `imu_unavailable`／`imu_bias_not_ready`／`imu_calibration_invalid`；開車中讀不到就照斜坡停並鎖住。
  - **晶片重置後自動重新初始化**（2026-12-24；實機上接頭不穩，BNO055 停在有回應但沒有值的狀態）：連續 3 次、跨 0.5 s 以上讀到操作模式不是 NDOF 才算重置（I2C 沒回應只算斷線），由讀取執行緒重跑一次開機的初始化。之後連續 5 s 有效、零點偏差靜止重估好才能再開車；正在走的任務照舊失敗，**不會自動續走**，舊的轉向起點作廢（`drive-status` 的 `heading.epoch` 加 1，`yaw_deg` 的數字不歸零）。比例係數照用。10 分鐘內前 3 次立刻做；再重置就和上一次隔滿 30 s 才做，一直重複、不放棄，**不用重啟 duckd**（2026-12-28 起；原本 3 次後就停止重試）。冷卻中沒有航向與傾角，履帶照樣不能開；晶片自己回來也要先連續 5 s 有效、零點偏差重估。30 s 是自訂的，不是量測值。每次新的重置都記 WARNING（含操作模式與系統狀態暫存器），一直救不回來時每 20 次才記一次。`imu-status` 的 `reinit` 與 `status` 的 `imu.reinit` 有 `state`（`normal`／`settling`／`cooldown`／`not_open`；`normal` 只表示沒有在處理重置，有沒有讀值看 `ok`）、`retry_in_s`（冷卻還有幾秒）、`resets_today`（今天重置幾次，duckd 重啟會歸零；恢復之前再重置算同一次）、`resets`、`count`（重新初始化幾次）、上一次多久前。它不會修好接頭。驗證層級：單元測試＋假 BNO055（mock）；**重置後暫存器的實際值未在實機確認**，判斷條件與秒數都是初始值。
  - **啟動時連不到也自動重試**（2026-12-31；當天重新啟動 duckd 時 BNO055 開不起來，`OSError` errno 5，之後一直 `tilt_unknown`，那時的程式要重啟 duckd 才會再試）：由讀取執行緒重開，控制迴圈（頭、眼睛、連線逾時）不等它。次數與間隔和上一條**共用同一套**：前 3 次隔 0.5 s，之後每次隔滿 30 s，一直重複、不放棄；失敗的開啟、重試與重新初始化算在同一個「10 分鐘 3 次」裡。連上之前沒有航向也沒有傾角，`state.move` 維持 `tilt_unknown`、履帶不出力；連上後同樣要連續 5 s 有效、零點偏差靜止估好才能開，不用重啟 duckd。`imu-status` 的 `open` 與 `status` 的 `imu.open`：`opened`（開成功過沒有；現在有沒有讀值看 `ok`）、`retries`（重試幾次，不含啟動那一次）、`failed`、`last_error`（上次失敗的代碼，例如 `OSError:5`，連上後留著）、`retry_in_s`（下次重試還有幾秒）。log 只記代碼和數字，一直連不上時每 20 次才記一次 WARNING。它只負責重試，不保證連得上。驗證層級：單元測試＋假 BNO055（mock）；12-31 17:59 已更新到鴨子上，那次第一次就連上，**重試本身還沒在實機上發生過**。
  - `drive-cmd` 的 `yaw` 是**車身真的轉速**（內迴路用陀螺儀追，上限 `yaw_max_body`）。
  - `drive-turn --deg N`：轉到角度（相對開始時的航向，正值左轉，|deg| ≤ 720），本機指令 `{deg, turn_id, duration:0.5, max_yaw?}`；同一個 `turn_id` 重送是心跳，0.5 s 沒心跳照斜坡停；`drive-cmd`、`drive-stop` 會取消。`duckd-ctl drive-turn` 自己每 0.15 s 送心跳到轉完，Ctrl-C 送 `drive-stop`。
  - `drive-status` 多了 `heading`、`applied`（ADR-0027 §2.4 D）、`turn`、`yaw_max_body`、`rate_saturated`、`vx_yielded`、`vx_requested`；里程轉角改用陀螺儀（`yaw_source: gyro`）。
  - 2026-12-19 為導航加（ADR-0028 §5 第 2、4 項）：`heading.t` 是 `yaw_deg` 對應的讀值時間（`time.monotonic()`，陀螺儀實際取樣時間）；`measured {moving, left_mps, right_mps, still_steps, t, age_s}` 是驅動舵機速度回讀的「有在動」，和指令端 `drive.stopped` 分開，讀值超過 0.3 s 或讀不到時 `moving` 是 null。驗證層級：單元測試（MockBus，mock），速度回讀在實機上的雜訊還沒量。
  - `yaw_requested`（和 `vx_requested` 並排）：最後一筆指令原本要的車身轉速（讓路、內迴路之前），還沒有指令過是 null。**注意 `last.cmd` 是這一圈給運動學的輸出**（vx 讓路後、轉速是補過打滑的運動學轉速），不是收到的指令；要比對自己送的值用 `vx_requested`／`yaw_requested`（2026-12-19 導航執行器曾誤用 `last.cmd`）。
  - 2026-12-19 開車擁有權（ADR-0028 §2.3 第 3 點；「人優先、導航讓」使用者 2026-12-20 已確認）：`drive-start`／`drive-cmd`／`drive-turn`／`drive-stop` 可帶 `source`（`operator`＝控制台、`duckd-ctl`；`mission`＝導航；沒帶＝`operator`）。人在開車時導航的指令回 `reason: preempted`、沒有效果；人接手時導航的轉向以 `preempted` 結束；`drive-status` 多 `owner`、`preempted_count`、`last_preempted`；已經 ready 時 `drive-start` 回 `already: true`。驗證層級：單元測試（mock）；假 duckd 的仲裁已做（J 線 #264）；導航已送 `source: "mission"`（C 線 #262）；控制台已顯示 `owner`（J 線 #264）。
  - 2026-12-20 里程讀值時間（C 線提案，導航要拿鏈輪里程做交叉檢查）：`drive-status.odometry` 多 `t`（最後一次讀到鏈輪位置、更新里程的時間；duckd 的單調時鐘，和 `heading.t` 同一個，只拿來算差）與 `age_s`（距今秒數）。讀位置失敗那圈里程不更新，`t` 停在上一次、`age_s` 變大；從沒更新過兩個都是 `null`。`distance_m`、`left_m`、`right_m` 是 duckd 啟動以來的累計值，`drive-start` 不歸零，要用增量。假 duckd 同步。驗證層級：單元測試（mock），**沒有實機**。
  - 2026-12-20 本機抬到對話姿勢 `duckd-ctl rise`（使用者：「之後做移動測試時，都要把頭抬起來！現在都低頭，不好看！」）：頭先 `engage`，再 `rise`，脖子、頭同步慢慢抬（15°/s）到對話姿勢（設定頁 `head.talk_neck_pitch_deg`／`head.talk_pitch_deg`，照一般頭部範圍夾，head_pitch 上限 17.2°），和叫醒時同一條路，所以不受「接手位置 ± 視窗」限制（一般 `look` 從休息姿勢接手只抬得到脖子 −18°、頭 −10°，12-20 實機）。左右、側傾不動。抬完停在那裡（status `head.owner` = `local`，沒有期限），閒置的 presence 小動作不接手。**對話一開始停留就結束、交給 presence**，說話點頭、聽的姿勢照常（對話姿勢和 rise 是同一個，交接不會跳）；對話結束後頭回閒置姿勢（head_pitch 0），要再抬回去就再下一次 `rise`。手勢會取代停留，播完交給 presence。`rest`／`release`／`stop`／急停時結束。**注意**：手動 `engage` 加 `rise` 沒有時間上限，也不會自動放開（既有行為：手動接手不算自動接手），所以用它的測試腳本不管正常結束、電壓守門停車還是 SSH 斷線，都要保證最後下 `rest`（trap／finally）。頭沒出力、停放、急停、跌倒時拒絕，不自己接手頭部。抬不到照叫醒的規則放回休息姿勢、關扭力。`duckd-ctl rise` 等抬完（最多 12 秒）才回，回覆帶 `rise_last`。驗證層級：單元測試（MockBody），**沒有實機**。
  - 2026-12-20 `rise` 的兩個參數（ADR-0030：從控制台頁面啟動任務前，由控制台抬頭）：
    - `auto`（`duckd-ctl rise --auto`）：頭沒出力或停放中，照「對話時讓頭出力」的自動接手方式接手（和操控頁 look 同一條路；開關關著回 `auto_engage_off`）。自動接手的頭在停留結束、閒置後照既有規則放開、停放、回休息姿勢，控制台當掉也不會一直出力。手動（沒有 `auto`）照舊要先 `engage`。
    - `hold_s`（`--rise-hold`，0～60 s）：停留期限，到期交給 presence。同一個指令再送一次＝續約：已經是 rise 的停留就只延長、不動（`renewed`）。有 `hold_s` 時，別人正在控制頭（look 停留、手勢、追蹤）不動、回 `superseded`（呼叫端停止續約，不搶回來）。
    - 對話中不動，回 `conversation`；對話結束後再送一次會重新抬頭。
    - 回覆固定欄位：`{ok, reached, reason, rising, already, hold_until_s, goal_deg, actual_deg, filtered_v, filtered_v_age_s, throttled}`。`reached` 沒動時是 null；`reason` 見 `core.local_rise` 說明；`throttled` 是 `vcgencmd get_throttled` 的整數（讀不到 null）；`filtered_v` 是 10 s 中位數，抬完要等約 6 s、`filtered_v_age_s` < 2 才反映頭的負載。
    - 驗證層級：單元測試（MockBody），**沒有實機**。
  - 2026-12-25 **抬頭被斷線打斷就再抬**（使用者：「抬頭被中斷就自動再抬一次」；只有單元測試，沒上 Pi）：抬到對話姿勢途中，duckd 判定和 Nous 斷線（1.5 秒沒收到心跳，包括控制迴圈自己卡住）會停下頭，以前之後就一直低著。現在隔 **10 秒**再抬，最多再抬 **3 次**（`RISE_AGAIN_GAP_S`、`RISE_AGAIN_MAX`，暫定，沒有量測）。
    - 只在醒著時段、頭是 duckd 自動接手的、而且脖子或頭還比對話姿勢低 6° 以上時抬。連不連得上 Nous 都會抬，和自動接手一樣。
    - 先等：休息時段、Pi 欠壓、電池預警與過熱等保護、履帶低電壓停車期、履帶在動、追蹤、動作或停留中。最多再等 **60 秒**（`RISE_AGAIN_WAIT_S`，暫定），過了就不抬，不會很久以後突然抬頭。這時頭停在低處、仍有出力，等下次對話、任務或重新接手才會再抬；不自動放鬆，因為放鬆頭部會連帶停下履帶。履帶故障（`tracks.fault`）**不擋再抬，不分新舊**，和平常的自動抬頭一致；履帶還在動或停車收尾時會等，低電壓停車後等 10 秒。
    - 直接取消：放鬆、停放、停止服務、匯流排借出、手動接手的頭、導航開始看路（之後抬不抬由看路的結束決定），或停止、緊急停止、跌倒。先停止再斷線也算停止。
    - 被打斷後頭沒跟上指令（例如舵機卡住，差 6° 以上）：累積 3 秒就放回休息姿勢、關扭力，不等 10 秒。讀回對得上的時間只抵掉兩成（`RISE_OFF_DECAY`），所以在 6° 上下跳時也會放開（一半時間對不上約 7.5 秒）；對不上的時間不到約六分之一就不算卡住。別的來源在動頭就重新算，控制迴圈卡住的時間不算。**3 秒、6° 與兩成都是暫定值，實機讀回落後多少沒有量過。**再抬時抬不到，照原本的時限一樣放回。兩種都是 120 秒內不自動接手。
    - 相關的既有行為：看路以 `rise:false` 結束、或因安全原因不抬時，**醒著時段頭仍會在約 2 秒內回對話姿勢**，因為 presence 閒置的位置就是對話姿勢（ADR-0031 整天抬頭）；休息時段才會留在低處（模擬觀察，這次沒有改）。
    - `status` 的 `rise_last.reason` 是 `link_lost`（以前記 `superseded`），`rise_again` 是再抬了幾次、在等什麼、還有幾秒；次數用完是 `gave_up`，等太久是 `expired`；頭卡住時 `rise_last.reason` 是 `stuck`。
  - 2026-12-21 醒著時段（[ADR-0031](../../docs/adr/ADR-0031-awake-head-up.md)，草案；單元測試，沒上 Pi）：
    - 醒著時段（設定 `head.awake_start`／`head.awake_end`，預設 06:00～23:00；**Pi 沒對時就當休息時段**）presence 閒置時，頭的目標是對話姿勢＋東張西望（`head.glance_pitch_deg` ±5°、`head.glance_yaw_deg` ±10°，每 20～40 s 換方向），不是平視。開關 `features.awake_head_up`（預設開）。
    - 醒著時段自己接手抬頭、閒置不放，在不在充電座上都一樣（2026-12-21 第二版，使用者「抬到電壓偏低才放下」）；電池預警（預警解除要再讀到電壓）、過熱 55 °C（45 °C 才再抬）放到休息姿勢。抬了多久不影響：自訂的「連續出力 2 小時休 10 分鐘」2026-12-27 拿掉（[ADR-0031](../../docs/adr/ADR-0031-awake-head-up.md) §2.5），`break_remaining_s` 一律是 null。`docked_charging` 只回報（沒有充電量測，一律 null）。status 的 `awake.all_day`（第一版叫 `dock_all_day`）。
    - 休息時段的本機強制（§2.11）：休息時段（含 Pi 沒對時）只有本機喚醒詞開始的對話才讓 Nous 動頭；Nous 主動開口時不接手、不做對話動作，`look`／`gesture`／`track` 回 `head is not engaged (rest period: not a local wake)`；本機喚醒的對話離開對話狀態 30 s 後恢復。控制台與 `duckd-ctl` 不受影響。`awake.rest_guard` 看得到被擋的次數與最後一次。
    - status 多了 `awake`。
    - 2026-12-31 修正（使用者：「東張西望 好像沒作用」；單元測試；12-31 16:07 已更新到鴨子上，程式讀到沒有對話時頭會左右轉，還沒有人親眼確認）：以前要等 presence 改變才會開始東張西望，開機後沒有對話、電池預警放鬆後再抬、匯流排歸還、斷線重連、追蹤結束後都會一直不動。現在醒著閒置、頭是自己接手的、沒有別人在用時就自己開始，先看正前方 20～40 秒。喊停後到下一次對話（或重新接手）前、斷線期間、手動接手的頭照舊不動。
    - `awake.glance.state`：`on`＝在東張西望（含先看正前方的時間），其他值是沒在動的原因，例如 `rising`、`hold`、`nav_look`、`conversation`、`rest_period`、`stopped`、`link_lost`、`manual`、`not_engaged`。`next_in_s` 是幾秒後換方向；`reach_deg` 是左右實際轉得到的範圍，接手時頭偏一邊會比設定的小。
  - 2026-12-21 看路請求 `head-look`（ADR-0029 §2.1 的 PR 5；使用者：移動時「低頭看路」，到點後「抬頭進入對話模式」）：
    - `{"cmd":"head-look","source":"mission","ttl_s":1.0}`（`duckd-ctl head-look`）：導航想前進時每 0.5 s 送一次，`ttl_s` 上限 1 s，不再送就過期（deadman）。**不帶角度**：看路姿勢只在 duckd 定（脖子、左右、側傾 0，`head_pitch` 預設 −38°，啟動參數 `--nav-look-head-pitch-deg`，夾在 −45～0）。
    - 頭同步慢慢（15°/s）低到看路姿勢，和 rise 同一條路，不受接手視窗限制；到了一直送這個姿勢。
    - 優先序：放開／休息 → 抬頭或低頭的移動 → 手勢 → 追蹤 → 本機 look 停留 →（對話中：抬回對話姿勢）→ **看路** → presence。對話時頭抬回對話姿勢、對話動作照常；對話結束、請求還在就再低頭。
    - **不會讓頭出力、不解除停放或急停**：頭放鬆、停放、休息、急停時請求照收，`head.look.blocked` 照實回報（relaxed／parked／rest／estop），導航照 ADR-0029 直接失敗。
    - 請求有效時：不算閒置（不會自動放開頭）；不開始追臉（已在追臉就結束）；`rise` 回 `superseded`；rise 的停留被取代。
    - 結束：`{"release":true}` 或過期 → 頭抬回對話姿勢並停留 60 s（`RISE_HOLD_MAX_S`），之後交給 presence、照既有規則放開。`{"release":true,"rise":false}`（安全條件失敗時）不抬、交給 presence。**duckd 自己也擋**（過期時 runner 帶不了 rise:false）：行駛低電壓停車保持期、履帶安全停車的 fault（IMU、堵轉…）、頭部的電壓或溫度保護、電池預警或危險時不抬，`look.last.rise_veto` 寫原因。`rise` 回 `superseded` 時帶 `owner`（`nav_look`／`gesture`／`tracking`／`local`）。
    - **任務中停車抬頭看**（找標籤、看門口；2026-12-25，整合線的決定，使用者還沒表示意見）：`{"release":true,"pose":"look_up"}`（`duckd-ctl head-look --release --look-up`）抬到**固定角度**，名目脖子 5°、頭 17°，照頭部範圍夾，**這兩個數字沒有實機量測**。不看使用者設定的對話姿勢，也不改它：對話姿勢調低時看不到牆上的標籤。
      - **座前對位用另一個姿勢** `"pose":"dock_look"`（`--dock-look`；整合線 2026-12-25）：名目脖子 0°、頭 −10°，**沒有實機量測**。充電座改貼矮標籤（中心離地約 0.34 m），用 `look_up` 太仰。**要三邊都更新才用得到**：導航會送 `dock_look`（PR 442）、感知端接受低頭看標籤（PR 446；舊版要合計 15° 以上）、duckd 認得這個名稱。舊的導航在座前仍送 `look_up`；只更新導航、沒更新 duckd 時，頭會去對話姿勢，看不到標籤。所以先更新 duckd，或三邊一起更新。停留、60 秒上限、不抬的規則都和 `look_up` 相同；兩個姿勢可以直接互換，60 秒合起來算。
      - **這兩個姿勢也把左右和側傾轉回 0°**（2026-12-25 補）：原本只給脖子和頭的上下，頭會停在東張西望或轉向說話的人時的角度。同一天實機檢查充電座標籤時，左右留在 2.2° 和 3.4°，超過檢查工具的 2° 條件，兩次都中止。修正只有單元測試（模擬身體），**還沒上鴨子**。
      - 沒帶 `pose` 或名稱不認得，照舊抬到對話姿勢（到點、回充確認都是這樣）。
      - `look.last` 多 `pose`（實際用的：`look_up`／`dock_look`／`talk`，沒抬是 null）、`goal_deg`（夾過後的**命令值**，不是量到的）、`blocked`；抬完再多 `reached`、`reached_why`、`actual_deg`。`reached` 是每一軸的讀回值離命令值都在 ±6° 以內，`actual_deg` 是當時的**讀回值**。
      - 重送時真的再抬一次、或擋下的原因變了，才改寫 `look.last`，`why` 是 `again`。`blocked` 是沒有抬的原因：`estop`、`fallen`、`rest`、`parked`、`relaxed`、`conversation`、`gesture`、`tracking`、`local`、`time_limit`、`refused`，或安全原因（這時 `rise_veto` 也有同一個值）。
      - 導航看的時候每 0.5 秒重送同一則：已經在抬或到位就只延長停留；**5 秒沒再收到**（導航當掉）就回對話姿勢；一直重送也**最多抬 60 秒**（`LOOK_UP_MAX_S`，暫定；導航看一次最多 8 秒）。導航低頭、任務結束，或停送超過 5 秒後重新計時。
      - 有人開始對話就回對話姿勢；對話結束後收到下一則再抬，不用先低頭。手勢、追蹤、本機 look 用著頭時不搶；頭放鬆、停放、急停時不理它。任務結束（不帶 `pose` 的 release），也回對話姿勢。安全原因照上一條擋。
      - 驗證層級：單元測試（MockBody），沒有實機。
    - status `head` 加 `actual_t`（讀回時間，`time.monotonic()`）、owner 新值 `nav_look`、`look{requested, active, source, target_deg, at_pose, tol_deg, blocked, expires_in_s, last}`；`at_pose` 容差 ±5°（暫定，重力下垂待實機量）。
    - 驗證層級：單元測試（MockBody，`tests/test_nav_look.py` 11 項），**沒有實機**；看路姿勢的線束與眼睛螢幕要使用者同意後做靜態檢查。
  - 2026-12-20 人停車後的保留期（ADR-0028 §2.3 第 3 點）：
    - 人的 `drive-stop` 之後，擁有權留在人身上 3 s（`STOP_HOLD_S`；停穩關扭力時重算），`owner.hold` 是 `"stop"`。
    - 這段時間導航的 `drive-start`／`drive-cmd`／`drive-turn` 回 `preempted`、車維持 off；導航收尾的 `drive-stop` 照樣成功。
    - `drive-start` 也看 `source` 與擁有權。
    - `drive-status` 加 `last_stop {source, why, t}`（緊急停止的 source 是 null）。
    - 驗證層級：單元測試（mock），沒有上機。
  - `imu-status`：`{ok, age_s, euler_deg, accel, gyro, calibration, temperature_c, scale, scale_source, bias_ready, …}`（控制台畫面用）。
  - 驗證層級：單元測試＋模擬匯流排＋假陀螺儀、假 BNO055（mock），**沒有上過實機**。實機讀法（z 軸、單位、正負號）只有台架工具與 A 線實驗腳本驗過。
  - 還沒做：給導航的 gyro_z（ADR-0027 §2.4 E）要等 duck-link schema 升版那一批，duckd 現在沒有送 SensorFrame。
- **電壓門檻可以在設定頁調**（使用者 2027-01-01 要求，[ADR-0019 補充](../../docs/adr/ADR-0019-duck-settings-page.md)；程式在 `duckd/volt_limits.py`）：

  | 設定 | 用途 | 預設 | 範圍（自訂） |
  |---|---|---|---|
  | `power.voice_start_volt` | 用說的短距離移動，出發前 | 7.2 V | 6.8～8.0 |
  | `power.nav_start_volt` | 用說的出發、委託單、控制台點地圖，出發前 | 7.8 V | 6.8～8.0 |
  | `power.drive_stop_volt` | 行駛中停車 | 7.3 V | 6.8～7.8 |
  | `power.refuse_volt` | 安全門檻：不接新動作、頭放下 | 6.6 V | 6.4～7.2 |

  - 存檔後約 1 秒內生效，不用重啟。讀不到設定檔就回到預設值。用說的不能改。
  - 控制台點地圖用 duckd 在 `rise` 回覆的 `start_min_v`；舊版控制台仍用 7.8 V。
  - 比安全門檻低的項目不會起作用，設定頁會標出來。
  - 不能調：< 6.0 V 自動緊急停止、履帶舵機自己的 6.6 V、Pi 欠壓、過熱、傾斜。
  - 驗證層級：單元測試（mock，`tests/test_volt_limits.py`）。**沒有實機。**
- **休息時的低電壓通知與自動關機**（使用者 2027-01-02；[ADR-0012 補充](../../docs/adr/ADR-0012-low-battery-return-interaction.md)；`duckd/auto_off.py`、`battery_watch.py`）：
  - 頭放鬆時電壓由舵機控制台每 3 分鐘讀一次，用本機指令 `rest-voltage {v}` 交過來。連續兩筆低於預警線（或安全門檻）就照原本的快沒電流程：眼睛插播、送 `battery_low`。休息時段不出聲。
  - 連續兩筆低於 `power.auto_off_volt`（預設 6.2 V）→ 送帶 `action: power_off` 的 `battery_low` → 60 秒後 `sudo -n systemctl poweroff`。
  - 插座確定在取電就不新觸發通知、也不關機；不知道就只看電壓。
  - 取消：頭又出力、匯流排借出、插座開始取電、開關關掉、電壓回升。對話中最多再等 5 分鐘。
  - **預設不會關機**：啟動參數要加 `--auto-off systemctl`，而且系統要准許（[部署步驟](../deploy/pi4/README.md#電量過低時自動關機2027-01-02)）。沒有的話只通知，設定頁照實寫。
  - 狀態：`duckd-ctl status` 的 `auto_off`、`battery_alert.rest_v`／`rest_age_s`。
  - 驗證層級：單元測試（mock，`tests/test_auto_off.py`）。**沒有在 Pi 上關過機。**
- **行駛中低電壓停車**（2026-12-20，使用者同意做進 duckd，取代台架腳本 guard.sh 的電壓部分）：
  - 讀值：兩顆驅動舵機（校正檔的左右 ID，預設 40、41）自己回報的電壓，和安全監看同一筆，每 0.25 s 一次；只在扭力開著（`ready`）時算。
  - 同一次讀值任一顆 < 門檻算一筆低；**連續兩筆**低就照減速斜坡停車（約 0.25～0.5 s）。中間有一筆不低就歸零（單筆雜訊不停，12-20 nav5 就是單筆 6.9 V）。
  - 門檻預設 7.3 V，設定頁 `power.drive_stop_volt` 可改、馬上生效；設定檔沒寫時照啟動參數 `--drive-low-voltage-stop-v`。都夾在 6.8～7.8 V。
  - **不看來源、不看擁有權**：搖桿、`duckd-ctl`、導航任務都一樣停；擁有權清掉。停車後 **10 s** 內任何來源的 `drive-start`／`drive-cmd`／`drive-turn`（新的）都回 `{ok:false, reason:"low_voltage", retry_after_s, low_voltage}`，過了照常可以再出發（電壓還撐不住就會再停一次）。
  - 分得出原因：`drive-status.last_stop` 是 `{source:null, cause:"low_voltage", why, t}`；`fault` 有一條 `low_voltage：…`；正在跑的 `drive-turn` 結果是 `low_voltage`（不是 safety）；`drive-status.low_voltage` 是 `{stop_v, confirm, hold_s, consecutive, hold_remaining_s, last_trip{t, threshold_v, consecutive, readings[{id, voltage}], why}}`。
  - 這是電池撐不住大電流的早期停車，不鎖住；duck_tracks 安全監看的電壓門檻（6.6 V，舵機保護，鎖住）、duckd 的安全門檻照舊。duck_tracks 那個 6.6 V 不能調，安全門檻改了也不會跟著變。Pi 的 throttled 不在這裡（台架腳本照舊「非 0x0 就停」）。
  - 驗證層級：單元測試（SpyBus 模擬匯流排＋假陀螺儀，mock，`tests/test_tracks_low_voltage.py`）。假 duckd 只有欄位形狀、不會觸發。**沒有實機**。
- **任務行駛中 Pi 欠壓停車**（2026-12-24，整合線的決定，使用者還沒表示意見）：`duckd/pi_power.py`。
  - 背景執行緒每秒跑一次 `vcgencmd get_throttled` 放進快取，控制迴圈與出發前的檢查只看快取，不會等。超過 5 s 沒更新就是「不知道」。
  - 導航或用說的移動（來源 `mission`）行駛中，旗標的 0x1（現在欠壓）出現一次就照斜坡停車，走和低電壓停車同一套欄位（`cause: "low_voltage"`、`fault`），`low_voltage.last_trip.kind` 是 `pi_under_voltage`（驅動舵機的是 `drive_servo`）。10 s 內任務不能再出發。
  - **人自己開車（`operator`）不停、也不擋**。降頻、過熱旗標（0x2、0x4、0x8）行駛中不停，只有出發前會拒絕。
  - 行駛中讀不到旗標不停車：那是讀取失敗，不是欠壓，驅動舵機的低電壓停車照常在看。出發前讀不到就不出發。**沒停不代表沒欠壓**：這時記一筆 log，`drive-status.low_voltage.pi` 是 `{throttled, monitored, unmonitored_s}`（`unmonitored_s` 是 duckd 啟動以來、履帶扭力開著卻讀不到旗標的累計秒數，只增不減，duckd 重啟歸零；要看某一趟就取前後的差），`walk_done` 與語音任務的 `mission_done`／`mission_failed` 帶 `data.pi_unmonitored_s`（那一趟沒監看幾秒，沒有就不帶）。從控制台點地圖開的導航，結果是導航自己寫的，**目前不帶**，之後由導航取上面的前後差。快取過期前的 5 s 不算進去。
  - 限制：每秒才讀一次，很短的欠壓看不到；突然斷電來不及停。**不取代共用電源期間實機測試的人工監控**（throttled 與舵機電壓照舊要記）。`duckd-ctl status` 的 `pi_power` 有 `label`（例如「Pi 供電：不知道」）、旗標與 `age_s`（多久前讀到的）。
  - 驗證層級：單元測試（假旗標、模擬匯流排，`tests/test_pi_power.py`）。**沒有實機**。
- **傾角停車**（2026-12-24；使用者 2026-12-12 同意要做，ADR-0026 §2.5 第 5 點）：
  - 量：BNO055 融合後的重力向量（`gravity`，已扣掉加減速），算機身 z 軸和鉛直線的夾角，不分前後左右。向量長度不在 8～11.5 m/s² 就當讀不到（晶片重置後輸出全是 0，這裡擋得下來）。和航向同一條執行緒讀，照 gyro 46 Hz 算約 11 Hz；畫面用的值因此從每項約 6 Hz 降到約 3 Hz（算的，沒在實機量）。
  - 停：扭力開著時傾角 ≥ 門檻、每一筆新讀值都是、前後滿 0.2 s，就照減速斜坡停車、關履帶扭力。頭不動。**不看來源**：導航、用說的移動、搖桿都停，因為翻倒和誰在開無關。
  - 門檻預設 **15°，沒有在實機校準**（靜態翻倒角估計最壞約 27.6°）。啟動參數 `--tracks-tilt-stop-deg` 可改，夾在 8～20°；不放設定頁（安全門檻）。
  - 解除：自動。停車滿 10 s，而且傾角連續 2 s 低於門檻減 5°（預設 10°）。解除前所有來源的 `drive-start`／`drive-cmd`／新的 `drive-turn` 都回 `reason: "tilt"`，搖桿也一樣：要先把車扶正，不能在歪著時硬開。沒停過車、但出發當下就超過門檻也拒絕。
  - 解除後不會自己繼續走：原本的任務已經結束，要重新下指令。
  - 讀不到傾角：任務（`mission`）不出發，回 `tilt_unknown`；行駛中連續讀不到約 1 s 就停車（來源等 0.5 s＋再等 0.5 s）。人自己開（`operator`）不停也不擋，累計在 `drive-status.tilt.unmonitored_s`。陀螺儀整個讀不到時，照舊由航向保護停車（`imu_lost`），不分來源。
  - 欄位：`last_stop.cause`、`drive-turn` 的結果是 `tilt` 或 `tilt_unknown`；`fault` 有一條同名開頭的；`drive-status.tilt` 是 `{deg, monitored, stop_deg, clear_deg, latched, last_trip{t, kind, tilt_deg, threshold_deg, why}, unmonitored_s}`；`imu-status.tilt_deg`。用說的移動：`walk_done` 是 `failed`、`reason` 是 `tilt` 或 `tilt_unknown`；出發前拒絕的 ack 是 `fallen`（傾斜）或 `hardware_fault`（讀不到），精確代碼在 `cause`（`move`）或 `detail`（`go_to`）。
  - 限制：只能停車，**擋不住已經在翻的車**；關扭力後輪子可以滑，停在斜面上可能會溜。平放時實際讀到幾度、過門檻會不會誤停、來不來得及，都沒量過。
  - 驗證層級：單元測試（假重力、模擬匯流排，`tests/test_tracks_tilt.py`）。**沒有實機。**
- **控制端消失時輪子不會停**：輪模式（模式 1）的舵機照最後寫進去的速度一直轉，直到收到新指令或斷電。三種情況：
  1. **Pi 斷電或當機、舵機電源還在**（12-11 的斷電就是這樣，腿還硬著）：duckd、systemd 都不在了，軟體完全救不到。**最需要處理。**
  2. duckd 行程異常結束：systemd 還在，理論上能補救（見下面 (a)），目前沒做。
  3. duckd 卡住（行程還在、控制迴圈不動）：同上，目前沒做。
  所以：**Pi 5 V 供電問題（K 線，P05C 供電時欠壓重開）沒解決之前，履帶不要落地跑**，只在台架（履帶離地）測；要有**能切舵機電源的實體開關**，人在旁邊、手放在開關上。軟體面的緩解評估（2026-12-11，**沒有實機驗證**）：
  - (a) systemd `ExecStopPost=`：服務停止或異常結束後 systemd 會執行它（包括被 signal 殺掉、非 0 結束），可以另開序列埠對 40、41 寫速度 0、關扭力。**可行但只救得到情況 2**；情況 3 要再加 `WatchdogSec=`＋duckd 定期 `sd_notify("WATCHDOG=1")`，逾時由 systemd 殺掉再走 ExecStopPost。救不到情況 1。還沒做。
  - (b) 舵機端自己停：查 Feetech 公開資料，**沒查到 STS3215 有通訊逾時（看門狗）保護**；EEPROM 的「保護時間」是堵轉過載保護（約 80% 扭力持續約 2 s），不是通訊逾時。替代方案是**模式 3（步進模式）**：目標位置寫成「從目前位置再走多少步」，走完就自己停；控制端每 50 ms 補一段約 0.1～0.2 s 份量的步數，控制端消失時最多再滑一小段就停。**這能救情況 1～3**，但沒有在實機試過：補指令時會不會頓挫、加減速暫存器怎麼配合、讀回位置的意義（模式 3 讀回的是與目標的差）都要台架驗證，duck_tracks 和 duckd 目前都只支援模式 1。建議 J 線台架時一併評估。

## 走路時的匯流排交接（ADR-0022，草案）

設計：[ADR-0022](../../docs/adr/ADR-0022-walk-bus-handoff.md)；流程：[走路測試流程](../../docs/walk-test-plan.md)。驗證層級：**單元測試（假程序、假通道、MockBody）**，沒有連過真的舵機。

- `duckd-ctl walk-start [--suspended]`：要 `--legs`、頭與腿都已接手、站姿（架高時帶 `--suspended`）、沒有緊急停止或跌倒、Pi 沒有欠壓或降頻（`vcgencmd get_throttled`）。頭先回正，再放開匯流排（扭力保持），啟動步態 host（`duckd/gait_host_main.py`，runtime-venv），以暫停狀態開始。
- `walk-resume`／`walk-cmd --vx … --duration …`／`walk-pause`：轉給步態 host。夾限、加速度限制、ttl、跌倒、緊急停止都在步態 host 的仲裁器。
- `walk-stop`：步態 host 停穩、結束主迴圈（上游不關扭力）→ duckd 收回匯流排並重新接手頭與腿（先寫目前位置，不跳），站著不動。
- 步態 host 當掉、0.5 s 沒回報（先 SIGTERM，1 s 後 SIGKILL）、啟動逾時：同樣收回並重新接手；最後一次回報是跌倒就標記 `fallen`。
- **收回時確認跌倒（步態 host 回報 `fallen`，45° 持續 0.2 s）就不重新接手腿，改關掉 10 顆腿的扭力並回讀確認**（2026-12-11：倒地後收回又讓腿出力，躺著時腿一直撐）；頭照舊接手。結果寫在 `walk-status` 的 `result.legs_relaxed` 與 `reasons`，關不掉照實寫。卡住、不知道倒沒倒（`fallen: null`）時照舊接手腿，因為可能還站著。驗證：`tests/test_walk_session.py`、`tests/test_posture.py`（MockBody／模擬匯流排，未實機驗證）。
- 注意：`duckd-ctl release` 只放鬆頭，**腿的扭力不關**（站著時關掉會倒）；`posture.legs_engaged: false` 只代表 duckd 不再送腿部目標。收回失敗（序列埠沒空出來、接手失敗）會停在 `failed`，並照實說扭力可能還開著。
- 跌倒偵測：[`duckd/fall.py`](duckd/fall.py)（哪些判斷依賴陀螺儀正負號寫在檔案開頭）。
- 指令來源（ADR-0022 §2.4、§2.7；使用者 2026-12-04 決定用操作頁按鈕）：操作頁按住時每 0.1 s 送本機的 `{"cmd":"walk-hold","vx","vy","yaw"}`（每筆只管 0.3 s），放開送 `{"cmd":"walk-release"}`。來源優先順序：手動（`operator_page`、`local_cli`）> 任務 `mission`（規劃中）> Nous 的 `walk`（規劃中）；停止一律接受，本機安全永遠最優先。
- 步態 host 的速度上限：前進 ±0.15、側移 0、轉向 ±0.6（C 線 2026-12-04 模擬）；相對站好時的傾角 > 15° 持續 0.2 s 自己停下；腿部目標偏離站姿 > 0.3 rad 緊急停止；足底開關 50 Hz 去彈跳計數（`gait.touchdowns`、`gait.both_off_max_s`）。

## 原地蹲低／起立（`--legs`，開發用）

設計：[ADR-0020 草案](../../docs/adr/ADR-0020-crouch-and-stand.md)；驗證：[模擬](../../docs/validation/posture-crouch-sim-2026-11-28.md)、[duckd 姿勢功能](../../docs/validation/duckd-posture-2026-11-28.md)（單元測試＋MuJoCo；**實機**：架高 2 次、著地扶著 1 次、著地不扶 2 次，都是 6 秒版，使用者在場）。

- 預設**不管腿**。要用 `--legs` 啟動 duckd，部署的 systemd 服務沒有加這個旗標。`--legs` 時頭部後端的白名單加上腿部 10 顆，`engage` 仍然只接手頭部、不碰腿的扭力。
- `duckd-ctl engage-legs`：沒出力的腿先寫目前位置再開扭力（不跳），之後才接受姿勢指令。
- `duckd-ctl posture crouch`／`posture stand [--duration 3～10]`：只走「站姿 ↔ 蹲姿」這一條路徑；腿不在路徑上（每個關節差 > 6°）就拒絕，請先用舵機控制台擺回站姿。
- `duckd-ctl posture-stop`、緊急停止、釋放、低電壓或過熱（身體後端的 block）、有腿沒出力、跟隨誤差 > 20° 持續 0.5 秒：**停在目前位置**，之後只接受 `stand`，回站姿至少 6 秒。不放鬆：模擬裡放鬆會往前倒。
- 緊急停止（含過熱 65°C、低電壓 6.0 V 的自動停止）在 `--legs` 時會讓 **14 顆都放鬆**（舵機控制台的規則）。
- `release`：腿的扭力**不關**（站著時關掉會倒），只是 duckd 不再送目標。要放鬆腿請用舵機控制台、人扶著。
- 頭不跟著補償：蹲低時臉會朝下約 28°。模擬算出 `head_pitch` 要 +0.5 rad 才朝前，但 duckd 的頭部範圍上限是 0.3 rad（ADR-0009 §2.5）；要不要放寬另外決定。
- 沒有 IMU 跌倒判斷：BNO055 讀值錯位元的問題已用 i2c-gpio 解決並校正，但 duckd 還沒讀 IMU。
- 每次實機讓腿出力都要使用者當下同意、人在旁邊、先架高或扶著。

```bash
# 開發機：模擬身體（mock）
.venv/bin/python -m duckd --body mock --legs --engage &
.venv/bin/python -m duckd.ctl engage-legs
.venv/bin/python -m duckd.ctl posture crouch
.venv/bin/python -m duckd.ctl status      # posture.state：moving → crouched
```
