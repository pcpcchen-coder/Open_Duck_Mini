# robot/perception：鏡頭、人臉方位、視覺連動、雙目估距

狀態（2026-11-29 晚上）：**鏡頭換成 Waveshare AR0144 Stereo USB Camera (A)**（USB `26e0:ccb1`「CCB Camera」，[頭殼 §3.2](../../hardware/head_shell/README.md#32-鏡頭)），重新量過：YUYV 1280×360（每眼 640×360、完整視角）19.9 fps；正立（當時判定的「整張鏡像」12-25 已更正，見下面）；人臉先縮到 320×180 再偵測，每秒 5 次、41 ms、一顆核心的 25%（[`camera-ar0144-2026-11-29.md`](../../docs/validation/camera-ar0144-2026-11-29.md)）。縮小後的偵測率**沒有量清楚**。
之前那台「微控」（`1bcf:2d4f`）換給 Nous；它的量測（[`camera-uvc-2026-11-29.md`](../../docs/validation/camera-uvc-2026-11-29.md)）只適用於它，`find_camera` 也不再認它。
**眼睛沒在顯示就不開鏡頭**（問 duckd 眼睛的心跳，串流中每 0.25 秒再查；不合格就不開或立刻關），鏡頭狀態每秒送給 duckd（[`camera-eyes-gate-2026-11-29.md`](../../docs/validation/camera-eyes-gate-2026-11-29.md)）。
**還沒有**：雙目校正與估距。頭跟著臉轉使用者決定先不做（11-29），鏡頭之後主要用在定位導航。鏡頭開著時眼睛外環變青色由 duckd 畫，2026-11-29 實機看過（[`eyes-ring-2026-11-29.md`](../../docs/validation/eyes-ring-2026-11-29.md)）。面板沒有回讀，所以鏡頭目前只在使用者知情的測試時開，還沒有部署常駐服務。
**前方障礙偵測程式庫**（ADR-0029 PR 1，2026-12-20）：雙目視差→高出地面的點→機身座標障礙點與 `reason`，只在合成雙目 fixture（mock）上驗證（[`front-obstacles-synthetic-2026-12-20.md`](../../docs/validation/front-obstacles-synthetic-2026-12-20.md)）；校正流程（PR 2）只在合成棋盤格（mock）上驗證（[`front-calib-synthetic-2026-12-20.md`](../../docs/validation/front-calib-synthetic-2026-12-20.md)）；開鏡頭的互動校正程式（2026-12-21）只在合成棋盤格＋假 duckd 上測過（[`front-calib-run-synthetic-2026-12-21.md`](../../docs/validation/front-calib-run-synthetic-2026-12-21.md)）；送出服務（PR 3）只有單元測試；**還沒用真的鏡頭校正過、沒上 Pi**。
**鏡頭服務**（ADR-0036 階段 1b，2026-12-24）：唯一會開鏡頭的常駐程式，分給前方障礙與「看到臉」的狀態；後者**預設關**。只在合成畫面（mock）與假 duckd 上測過，沒有部署（[`camera-service-synthetic-2026-12-24.md`](../../docs/validation/camera-service-synthetic-2026-12-24.md)）。
**對話裡拍一張**（[ADR-0039](../../docs/adr/ADR-0039-look-and-tell-photo.md)，2026-12-26，`camera_service --photo`，**預設關**）：使用者叫鴨子看東西時拍左眼一張，在記憶體裡壓成 JPEG 交給同一片 Pi 上的 duckd。使用者 2026-12-26 決定：這一張可以送給對話用的雲端模型看。鏡頭服務、[duckd](../duckd/README.md#對話裡拍一張photoadr-0039)、Nous（[AIOS #192](https://github.com/pcpcchen-coder/AIOS/pull/192)）三邊都寫好了、都預設關，驗證層級：**兩端真的行程在 Mac 上對接；鏡頭畫面、身體、青色環與看圖後端都是 mock**（[2026-12-26 紀錄](../../docs/validation/photo-e2e-mac-2026-12-26.md)）；沒上 Pi，沒開過真的鏡頭，真的雲端只送過一張合成圖，沒試過語音，**所以現在還不能用**。
驗證層級：單元測試（668 項）＋合成資料模擬＋**Pi 4 實機（使用者在場，只看數字；人臉與鏡頭部分）**。內參是名目值、**未校準**。
紀錄：[`camera-ar0144-2026-11-29.md`](../../docs/validation/camera-ar0144-2026-11-29.md)（現在的鏡頭）、[`camera-uvc-2026-11-29.md`](../../docs/validation/camera-uvc-2026-11-29.md)（換掉的鏡頭）、[`perception-2026-11-25.md`](../../docs/validation/perception-2026-11-25.md)（合成資料）。

## 職責

在鴨子的 Pi 4 上，把鏡頭畫面變成「人在哪個方向、多遠」，餵給頭部與走路的控制器。

- 只輸出**方位、距離、信心**；不輸出影像、不算臉部特徵、不做身分辨識（找誰是誰由 Nous 做，ADR-0003）。
- 影像只在記憶體裡處理，**不寫檔、不進 log、不外傳**（`tests/test_camera_synthetic.py` 會檢查原始碼沒有寫影像檔的呼叫）。唯一會交出去的是對話裡拍的單張照片（`--photo`，預設關，[ADR-0039 §3](../../docs/adr/ADR-0039-look-and-tell-photo.md#3-照片可以去哪裡)）。
- 感知結果只送到本機 loopback。

## 結構

| 檔案 | 內容 | Step |
|---|---|---|
| `duck_perception/camera.py` | `CameraModel`（內參）、`StereoRig`（外參）、`Frame`、`FrameSource` 介面；AR0144 名目值（未校準） | D1 |
| `duck_perception/synthetic.py` | **mock**：`SyntheticStereoSource`（程式畫的示意臉＋已知真值的校正後雙目畫面）、`TruthDetector`（真值加雜訊當偵測） | D1 |
| `duck_perception/face_detect.py` | YuNet（OpenCV `FaceDetectorYN`）包裝；缺模型時丟 `ModelMissing`，不造假 | D2 |
| `duck_perception/target.py` | 像素→方位、選人（最大／最近中心／最接近聲源）、黏著、平滑、遺失處理 | D2 |
| `duck_perception/link.py` | 與 A 線約定的 UDP 介面（`127.0.0.1:8793`）：編碼、檢查、傳送 | D2 |
| `duck_perception/pipeline.py` | 每張影像：偵測→方位（＋雙目距離）→選人→送 `face` | D2 |
| `duck_perception/closed_loop.py` | **模擬**：合成畫面→偵測→[`behaviors/look_at.py`](../behaviors/look_at.py)→一階延遲的頭 | D2 |
| `duck_perception/follow.py` | 視覺連動走路控制器：轉身面向、走近到指定距離 | D3 |
| `duck_perception/follow_sim.py` | **純運動學模擬**（差速模型，不是步態模擬） | D3 |
| `duck_perception/stereo_depth.py` | 臉部區塊的雙目視差→距離；量不到回 `None` 與原因 | D4 |
| `duck_perception/front_calib.py` | 前方障礙偵測的雙目校正參數：JSON 格式、檢查、讀寫、鏡頭姿勢（含低頭角度修正）、校正重映射 | ADR-0029 |
| `duck_perception/front_obstacles.py` | 前方障礙偵測：StereoBM 視差→機身座標→高出地面 4 cm 的點→分格分團；走廊裡沒視差的成片「洞」也當成可能有東西→最多 64 點（標 `point_src`）、停車走廊的 `coverage`、給繞路用的 `seen`（偵測半寬 0.40 m）、`reason`；送給 duck-nav 的 JSON 與格式檢查 | ADR-0029 |
| `duck_perception/front_service.py` | 前方障礙送出服務：導航的看路請求有效時才開鏡頭、讀 duckd 的頭角度、送 `front_obstacles` 到 UDP `127.0.0.1:8796`（單元測試，沒接真的鏡頭跑） | ADR-0029 |
| `duck_perception/tag_detect.py` | 牆上標籤（tag36h11，OpenCV 內建）→ 機身座標的位置與方向（只在合成畫面測過） | ADR-0037 |
| `duck_perception/tag_look.py` | 導航「找標籤」的請求、期限與送出的觀測；預設關 | ADR-0037 |
| `duck_perception/dock_tag_check.py` | 充電座標籤貼好後的靜態確認：車不動，只印距離、角度、模糊程度（使用者在場同意才跑；沒跑過） | ADR-0037 |
| `tools/dock_tag_study.py` | 充電座 75 mm 標籤的失焦、晃動數字表（合成畫面） | ADR-0037 |
| `duck_perception/door_view.py` | 停在門口抬頭看：門口的東西是不是**確定不是**關著的門；預設關（只在合成畫面測過） | ADR-0035 |
| `duck_perception/synthetic_tag.py` | **mock**：牆上標籤的合成畫面 | ADR-0037 |
| `duck_perception/face_measure.py` | 看臉功能的限時量測（只印數字；使用者同意才跑） | ADR-0036 1b |
| `duck_perception/camera_settings.py` | 鏡頭服務讀設定頁的值、回報實際在用的值、寫即時狀態（只有單元測試） | ADR-0019 |
| `duck_perception/camera_service.py` | 鏡頭服務：唯一會開鏡頭的常駐程式；隱私設定、借用、導航任務、休息時段的優先順序；前方障礙與看臉同一時間只跑一種 | ADR-0036 1b |
| `duck_perception/face_state.py` | 「最近有沒有看到臉、在鴨子的哪一邊」：方位換算成身體座標、防抖、給 duckd 的 `face_state` 訊息與格式檢查（純邏輯） | ADR-0036 1b |
| `duck_perception/camera_lock.py` | 一支鏡頭同時只給一個程式用；手動工具可以向常駐服務借，程式結束或當掉時自動歸還 | ADR-0036 1b |
| `duck_perception/synthetic_floor.py` | **mock**：低頭看地板的合成雙目畫面（光線投射；地板、箱子、細柱、薄板、白牆、全黑）與名目校正參數 | ADR-0029 |
| `duck_perception/front_calibrate.py` | 雙目校正流程：在記憶體找角點、`stereoCalibrate`（剔除誤差大的姿勢）、地上棋盤格→鏡頭離地高度與俯角、自己入鏡區域、覆蓋與提示；只存參數 | ADR-0029 |
| `duck_perception/front_calib_run.py` | 開鏡頭的互動雙目校正（終端機）：請 duckd 低頭（`head-look`）並確認到位、遮左鏡頭檢查、收棋盤格姿勢（停好、夠不一樣才收、嗶一聲、提示往哪擺）、地面、自己入鏡區域；檢查合格才只寫參數 JSON | ADR-0029 |
| `duck_perception/synthetic_board.py` | **mock**：已知內參與兩眼位置的合成棋盤格雙目畫面 | ADR-0029 |
| `tools/fetch_models.py` | 下載 YuNet 並核對 SHA-256 | D2 |
| `tools/bench_detector.py` | 量偵測與整條處理的時間、CPU、記憶體（合成畫面） | D2 |
| `tools/stereo_error_table.py` | 合成雙目估距誤差表 | D4 |
| `tools/front_calib_board.py` | 產生印的棋盤格（SVG，A4，9×6 內角點、25 mm） | ADR-0029 |
| `tools/front_calib_table.py` | 合成棋盤格的校正數字表 | ADR-0029 |
| `tools/front_obstacle_table.py` | 合成雙目 fixture 的前方障礙偵測數字表（距離誤差、素色障礙、`seen` 寬度、誤報、低頭角度誤差、處理時間） | ADR-0029 |
| `tools/front_obstacle_samples.py` | 產生和導航共用的 `front_obstacles` 樣本（mock）：`tests/fixtures/front_obstacles_samples.json` | ADR-0029 |

## 怎麼跑

```bash
cd nous_duck/robot/perception
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/python tools/fetch_models.py     # 沒有它會略過 2 項 YuNet 測試
.venv/bin/python -m pytest tests -q         # 668 passed（沒有 YuNet 模型時 2 項略過）
.venv/bin/python tools/stereo_error_table.py
.venv/bin/python tools/front_obstacle_table.py
```

Pi 4（不動 `~/duck/runtime-venv`；D 線的檔案都在 `~/duck/d-line/`）：

```bash
rsync -a --delete --exclude .venv --exclude models --exclude __pycache__ --exclude .pytest_cache nous_duck/robot/perception/ duck-pi4:duck/d-line/perception/
rsync -a --delete --exclude __pycache__ nous_duck/robot/behaviors/ duck-pi4:duck/d-line/behaviors/
rsync -a --delete --exclude __pycache__ nous_duck/robot/settings/ duck-pi4:duck/d-line/settings/   # 沒有它讀不到隱私設定，不會開鏡頭
ssh duck-pi4 bash -s < nous_duck/robot/deploy/pi4/setup_perception.sh
ssh duck-pi4 'cd ~/duck/d-line/perception && ~/duck/perception-venv/bin/python tools/bench_detector.py --threads 1'
```

Python：numpy 2.5.x 需要 3.12 以上；Pi 4（Debian 13）是 3.13.5，Mac 開發用 uv 的 3.13。程式本身沒有用 3.11 之後才有的語法。

## 介面

### 影像來源（D1）

`FrameSource.read() -> Frame | None`。`Frame`：`seq`、`t_capture`（秒，單調時鐘）、`left`／`right`（BGR uint8；單眼時 `right=None`）、`mock`。鏡頭壞掉要丟例外，不能回傳舊畫面。

### 真的鏡頭（AR0144，2026-11-29）

`duck_perception.uvc.UvcStereoSource`：只認 USB `26e0:ccb1`；預設 YUYV 1280×360（每眼 640×360），開完回讀確認模式；**不翻**，原始畫面左半就是鴨子的左眼（2026-12-25 實機確認，[更正 11-29 的結論](../../docs/validation/dock-tag-onsite-2026-12-25.md)）、每眼是原生 1280×720 整張縮小（`fit="squash"`，名目 fx＝fy＝502、水平 65°，未校準）。OpenCV 的緩衝設 2（設 1 只拿到一半幀率）。連續讀不到或節點消失丟 `CameraLost`。
`live` 偵測前把左眼縮到 `--detect-width`（預設 320）寬，結果換回 640×360 的座標。

使用者在場時才跑（只印數字，不存影像）：

```bash
ssh duck-pi4 'cd ~/duck/d-line/perception && ~/duck/perception-venv/bin/python -m duck_perception.camera_check stats'
```

```bash
ssh duck-pi4 'cd ~/duck/d-line/perception && ~/duck/perception-venv/bin/python -m duck_perception.live --seconds 30'
```

`camera_check cover`（請人遮鴨子的一邊鏡頭，用清晰度判斷）、`camera_check aspect`（整張縮小、裁中間或只取中間）；`live --send` 會把方位與來源狀態送給 duckd（這一批沒在實機上用過）。

### 給 duckd 的 UDP（D2；A 線約定）

`127.0.0.1:8793`，一個 datagram 一則 JSON：

```json
{"v":1,"kind":"face","bearing_yaw_rad":0.12,"bearing_pitch_rad":-0.05,"distance_m":1.48,"confidence":0.91,"t_ms":123456,"mock":true}
```

- `face` 的方位相對**鏡頭光軸**，左為正、上為正；`distance_m` 是到鏡頭的直線距離，量不到是 `null`（**不用臉寬猜**，除非明確開 `allow_mono_distance`）。
- 沒有目標時**不送**；接收端看 `t_ms` 判斷過期（D3 預設 0.5 秒）。
- `t_ms` 是拍攝時間（來源的單調時鐘，毫秒）。接收端若要換算延遲，雙方要用同一個時鐘（實機來源會用 `time.monotonic()`）。
- 合成來源一律 `mock:true`。

### 前方障礙偵測（ADR-0029，程式庫與送出服務）

```python
from duck_perception.front_calib import load_calib
from duck_perception.front_obstacles import FrontObstacleDetector, HeadReading, front_obstacles_message
calib, err = load_calib(path)                     # 只有參數 JSON；失敗時 calib=None → reason no_calibration
det = FrontObstacleDetector(calib)
r = det.detect(left, right, HeadReading(pitch_deg, yaw_deg, at_pose, owner, blocked), t_capture, now)
msg = front_obstacles_message(r, seq, t_capture, mock)   # ADR-0029 §8.2 的 JSON
```

- `left`／`right` 要是**沒有鏡像**的左右眼：鏡頭的原始畫面沒有鏡像（2026-12-25 實機確認），`uvc.UvcStereoSource` 預設不翻，`Frame.left` 就是鴨子的左眼。校正與偵測一律用**同一個取幀設定**，左右眼再由校正結果 T.x 的正負號確認（放反就報錯），不靠假設。
- 算地面一定用 duckd **讀回**的頭角度：合成畫面上俯角差 2° 就開始誤報或漏報（驗證紀錄 §2.3）。
- 送出時用緊湊 JSON（`json.dumps(msg, separators=(",", ":"))`），最壞情況 < 2.5 KB。
- `points` 涵蓋偵測範圍（半寬 0.40 m），停車只看走廊（0.16 m）；`seen`、`point_src` 是給繞路用的可選欄位（ADR-0029 §8.2）。
- 門檻都是起點值、未校準；合成畫面的誤差不代表真的鏡頭。

送出服務（ADR-0029 PR 3，§8.9；2026-12-24 起由鏡頭服務執行，`python -m duck_perception.front_service` 照舊可用、會轉過去）：

```bash
.venv/bin/python -m duck_perception.camera_service --calib ~/duck/d-line/front_stereo_calib.json
```

- 只在導航的看路請求有效時開鏡頭（duckd status `head.look.requested`），請求過期 5 s 後關；沒有校正檔不開鏡頭。
  導航（C 線 #298）從任務開始到結束每 0.5 s 都送看路請求（停下、原地轉、倒退也送，有沒有帶 `--front-camera` 都送），所以：
  任務中鏡頭不會因為倒退或原地轉而關；服務常駐、又有校正檔時，**沒帶 `--front-camera` 的任務也會開鏡頭**（導航不讀）。
  這符合「只在導航任務期間開」。
  隱私設定不准鏡頭（或讀不到設定檔）時，任務中也不開，送 `privacy`；眼睛沒在顯示是 `eyes_down`、青色環沒畫出來是 `ring_not_shown`。
  導航對原因不分種類，一律當看不清楚：停下，10 秒後任務失敗，原因寫在 `sensor_reason`。
- 讀回裡沒有 `head_yaw` 或 `head_roll` 時當成頭不在位（`head_pose`），不當成 0。
- 頭的角度用讀回的 `neck_pitch + head_pitch`；頭被借走、不在位、讀回太舊都回 `head_pose`。
- 送緊湊 JSON 到 UDP `127.0.0.1:8796`（只准 loopback）。
- 和導航共用的樣本：`tests/fixtures/front_obstacles_samples.json`（mock，`tools/front_obstacle_samples.py` 產生）。
- 驗證層級：**單元測試（假 duckd、合成畫面 mock、假 UDP）**；沒接真的鏡頭跑、沒上 Pi、沒部署成常駐服務（要使用者同意、A 線部署）。

### 鏡頭服務與「看到臉」（ADR-0036 階段 1b，2026-12-24）

`camera_service` 是唯一會開鏡頭的常駐程式。`--face` **預設關**：使用者同意、實機量測之前不要開。

由上往下，第一個成立的算數：

| 情況 | 鏡頭 | `face_state` |
|---|---|---|
| `privacy.camera` 關、完全隱私、讀不到隱私設定 | 關（導航任務中也關） | null，`privacy` |
| 手動工具（`live`、`camera_check`、`front_calib_run`）借用中 | 工具在用 | null，`busy` |
| 導航任務中，結束後再等 5 秒 | 給前方障礙（有校正檔才開） | null，`mission` |
| 讀不到 duckd 的狀態 | 關 | null，`no_status` |
| 休息時段（使用者 2026-12-24 決定） | 關 | null，`resting` |
| 其他 | 給人臉偵測 | 看到／沒看到／剛開始看 |

- 使用者 2026-12-24 決定**不做訪客模式**（「訪客模式不做！」）。設定檔裡是訪客或夜間時和一般一樣；完全隱私照 ADR-0006 §2.3 的定義關鏡頭（設定頁現在選不到）。
- 休息時段先關（使用者 2026-12-24：「建議：現在先關。」），因為現在那段時間開著沒有用途；**不是改掉 [ADR-0013](../../docs/adr/ADR-0013-camera-always-on-and-home-monitoring.md) 的鏡頭常開**，家庭監控做出來時照 ADR-0013 打開。
- 眼睛沒在顯示時不准開、已開就關（`eyes_down`），恢復後自動重開。
- **青色環沒在畫就關**（`ring_not_shown`）：開了 3 秒內 duckd 的 `eyes.ring` 要變成 `camera_on`（或 `camera_on+help`），之後不是青色超過 1 秒就關；duckd 沒有回報這個欄位（舊版）就不開。隔 30 秒才再試，因為每試一次鏡頭會開著約 3 秒而沒有提示。看臉在確認環是青色之後才開始偵測。套用到**所有**開鏡頭的程式（整合線 2026-12-24 裁定，不是使用者的決定）；代價是環畫不出來時導航會停下並失敗。3 秒與 1 秒是起點，還沒在實機上量。
- **看臉功能不裝硬體指示燈**（使用者 2026-12-24：「建議：不裝指示燈，不等開關。 用眼睛螢幕呈現圖是，你設計．」；「圖是」整合線讀成「圖示」，沿用青色環是整合線的設計）。範圍只限看臉功能（1b）（「做看臉功能先」，整合線的讀法）。**限制**：螢幕斷電或排線鬆脫時，duckd 仍以為環畫好了，鏡頭可能開著而沒有任何看得見的提示，軟體查不出來。

**部署前提**（少一項，導航任務中鏡頭也會一直關著、障礙偵測回報 `privacy`）

1. 執行環境匯入得到 `duck_settings`：`robot/settings` 和 `robot/perception` 放在同一層，或另外裝好。
2. `~/duck/settings/settings.json` 存在，而且跑服務的帳號讀得到；放在別的位置就加 `--settings-dir`。

讀不到時，服務在原因改變時往 stderr 印一次「讀不到隱私設定，不開鏡頭：…」。

**設定頁的鏡頭設定**（[`camera_settings.py`](duck_perception/camera_settings.py)；**只有單元測試，沒有上 Pi**）

| 設定 | 作用 | 多久生效 |
|---|---|---|
| `privacy.camera` | 鏡頭總開關 | 約 1 秒 |
| `camera.photo` | 對話裡拍一張；關掉時開著的鏡頭馬上關 | 約 1 秒（duckd 那一邊也要開） |
| `camera.photo_idle_s`、`camera.photo_open_max_s` | 拍完多久關、最多連續開多久 | 約 1 秒 |

- `camera.photo`：設定檔有寫就用設定；沒寫才看啟動參數 `--photo`，所以更新後不會無聲打開或關掉。有寫但不合格，或整個檔壞掉，都當成關。
- `camera.photo` 鏡頭服務與 duckd 都會讀（2026-12-28），設定頁已開放；兩邊各自約 1 秒看一次檔案，誰先看到都可能。看臉、找標籤、門口只看啟動參數，也是規劃中。
- `~/duck/settings/applied/duck-camera.json`：實際在用的值，設定頁靠它判斷「已生效」，有變才寫。
- `/run/duck-camera/status.json`：即時狀態，在記憶體裡，每 2 秒與有變時寫；`at`（UNIX 秒）太舊就是讀不到。服務停了檔案就消失。

```json
{"v":1,"camera":"off","doing":"none","why":"現在沒有事要用鏡頭","calibration":"missing","args_in_use":["photo"],"at":1766840000.0}
```

  `camera` 是 `on`／`off`／`missing`／`busy`；`doing` 是 `none`／`front`／`tags`／`door`／`photo`／`face`；`calibration` 是 `ok`／`missing`／`invalid`（模擬用的校正檔也算 `invalid`）；
  `why` 是關著的原因（給人看的中文，開著時是 null；不要拿來判斷）；`args_in_use` 是靠啟動參數打開的功能。兩個檔都沒有影像，也沒有看到臉的時間或次數。

**限時量測**（每次都要使用者同意開鏡頭；只印數字、不存影像）

- `python -m duck_perception.camera_check ring`：故意不告訴 duckd 鏡頭開了，確認鏡頭約 3 秒會自己關。這幾秒**沒有**眼睛提示。
- `python -m duck_perception.face_measure watch --seconds 1800`：跑和服務一樣的看臉，印偵測次數、變成看到臉的次數與左右、溫度、CPU。80 °C 或 `get_throttled` 不是 0 就自己停。
- `python -m duck_perception.face_measure compare --seconds 60`：同一張畫面同時用 320 與 640 寬偵測。


送到 duckd 的 UDP `127.0.0.1:8793`，每秒一次、有變就立刻送（格式 A 線 2026-12-24 同意；**duckd 還沒做接收端，現在會丟掉**）：

```json
{"v":1,"kind":"face_state","seen":true,"bearing":"left","distance":null,"age_ms":180,"why":null,"camera":"on","t_ms":123456,"mock":true}
```

- **`seen` 只說鏡頭有沒有看到臉**。`false` 時人可能背對、太遠、太暗或在畫面外，**不能解讀成周圍沒有人**；`true` 也可能是電視或照片裡的臉，而且不知道是誰。`null` 是不知道，原因在 `why`（清單在 `face_state.WHY`，開放字串）。
- `bearing` 以鴨子身體為準，和 `app.duck.look` 相同；頭的角度讀不到時是 null，不猜。內參未校準，只分左、中、右；頭側傾沒有修正。
- `camera` 是鏡頭現在的狀態：`on`（開著，包括前方障礙在用）、`off`（有鏡頭但關著）、`missing`（沒接、開不起來）、`busy`（手動工具借用中）。duckd 用它照實回報 `capabilities.camera`；不要從 `why` 推。
- 接收端忽略不認得的多餘欄位，不要整則丟掉。
- 防抖（建議起點，**沒有用真人量過**）：1 秒內 3 次看到、位置差 10° 內才算看到；頭沒在轉、連續看 10 秒都沒看到才算沒看到；3 秒沒有可用的偵測就變 null。
- 合成來源一律 `mock:true`；接收端不能把 `mock:true` 的結果放進 duck-link `state`。
- 不記什麼時候看到臉，log 只有次數與錯誤。
- 人臉與前方障礙各自開關鏡頭，不會同時開，所以任務開始時會先關再開；多花多少時間**沒量**。
- 鎖檔在 `~/duck/run`（`DUCK_CAMERA_LOCK_DIR` 可改），是空檔；服務和工具要用同一個帳號。

### 停車抬頭找標籤（ADR-0037，2026-12-24，預設關）

`camera_service --tags`。**只有單元測試與合成畫面**：沒有拍過真的標籤、沒有上 Pi。導航端用 `tapgo run --find-tags` 送（預設關，2026-12-25），只用假訊息測過。

| 方向 | 內容 | 位置（只走 loopback） |
|---|---|---|
| 導航 → 鏡頭服務 | `tag_look`：任務編號、第幾次看（`req`）、要找的標籤編號與黑框邊長；每 0.5 s 一包，1 秒沒收到就結束 | UDP `127.0.0.1:8797` |
| 鏡頭服務 → 導航 | `tag_observations`：標籤編號、機身座標的 `x`、`y`、`yaw`（標籤面朝的方向）、`sigma_xy`、`sigma_yaw`、`mock` | UDP `127.0.0.1:8798` |

共用樣本：[`tests/fixtures/tag_observations_samples.json`](tests/fixtures/tag_observations_samples.json)（mock）。

- **鏡頭什麼時候開著**：看路放開後，鏡頭原本 5 秒就關，抬頭（約 4 秒）加收觀測會來不及。找標籤的請求有效時，前方障礙的那個鏡頭繼續開著，不關掉重開，青色環也不會熄。
- **只在導航任務期間**：請求裡的任務編號要和 duckd 的任務心跳相同才算數，光送請求開不了鏡頭。
- **時間上限**（只算鏡頭因為請求而開著的時間）：同一個 `req` 10 秒、同一次停車 30 秒、同一個任務 120 秒。換 `req` 或插別的任務編號都不會重新計時；鏈輪里程離開原地 20 cm 以上才算新的一次停車。到了就不再回覆，鏡頭只剩看路時開。
- 壞掉的請求（非數字、NaN、無限大、超大整數等）整包丟掉，不影響前方障礙。
- 隱私設定、眼睛心跳、青色環、借用鎖都和前方障礙一樣先檢查；環確認是青色之前不看畫面。
- **隱私**：抬頭時鏡頭會拍到人。影像只在記憶體裡，不寫檔、不外傳；只送請求裡列的標籤編號與位置，不找臉。
- **座標與單位**：機身座標 `base`，`x` 往前、`y` 往左，公尺；`yaw` 是標籤面朝的方向，弧度，逆時針為正。原點是「鴨子軀幹位置」（ADR-0029 §8），和導航位姿同一點。
- **欄位對應**：這裡的 `tags[].id` 是導航端的 `tag_id`；`mock` 與 `t_capture` 在整包層級，不在每張標籤裡，導航端要自己帶進每筆觀測。
- **Pi 上未確認**：Pi 的 OpenCV 有沒有 `cv2.aruco` 還沒看過；沒有的話 `--tags` 不能用。
- 頭還沒抬到位（俯仰和低於 15°，假設值）、還在動、側傾、讀回太舊時不看（`head_moving`、`head_pose`）。頭抬著時前方障礙照樣送 `head_pose`，不會說前面看得清楚。
- **看充電座上椅背的標籤**（2026-12-25，還沒有程式會送）：請求另帶 `"pose": "dock_look"`，改成讀回俯仰在 −19°～−1° 才看（名目脖子 0°、頭 −10°），漏看時多用銳化過的畫面找一次。不帶 `pose` 時照舊是 15° 門檻。依據與限制見[合成畫面紀錄](../../docs/validation/dock-tag-75mm-synthetic-2026-12-25.md)，貼好後怎麼確認見[靜態確認步驟](../../docs/validation/dock-tag-static-check.md)（還沒做過）。
- **頭抬多高由 duckd 決定**（2026-12-25；路上找標籤、看門口）：導航放開看路時帶 `pose: "look_up"`，duckd 抬到固定角度，脖子 5°＋頭 17°＝合計 22°（`duckd/core.py` 的 `LOOK_UP_POSE_DEG`，照頭部範圍夾）。**這是名目值，沒有實機量測**。它不跟使用者設定的對話姿勢走。座前對位的標籤貼得低時改用 `dock_look`，名目脖子 0°、頭 −10°，一樣沒有量測；導航那一半（#442）合併後才會送。
- **兩個門檻**：這裡的 15° 看的是**讀回值**，每張畫面都查；duckd 出發前查的 20° 看的是**命令值**，只查一次（見 [duckd README](../duckd/README.md) 的「看不看得到」）。中間的 5° 留給沒抬到位與讀回誤差，夠不夠沒量過。座前用 `dock_look` 時兩個都不適用：這裡改查讀回 −19°～−1°，duckd 改查角度有沒有被頭部範圍夾掉超過 3°。
- **頭會中途離開抬頭看的姿勢**，回到使用者設定的對話姿勢：
  - 有人開始對話。對話結束後導航還在重送，duckd 會再抬起來。
  - duckd 的 60 秒上限（`LOOK_UP_MAX_S`，暫定）到了，`look.last.blocked` 是 `time_limit`。60 秒從第一則抬頭請求算起，**對話中也在計時**，所以對話拖過 60 秒就不會再抬起來。導航低頭、任務結束，或停送超過 5 秒後重新計時。
- **這時感知端只看讀回的角度**，不看 duckd 的 `blocked`：對話姿勢合計低於 15°（例如 duckd 的預設值 −16°）會一直回 `head_pose`；夠高的話（例如脖子 5°、頭 20°，夾過約 22°）停穩後照樣看、照樣回結果。頭在動時回 `head_moving`。對話期間照算這裡的時間上限（上面的 10／30／120 秒），通常比 duckd 的 60 秒先到，到了就不再回覆。
- `valid: true` 而 `tags` 是空的＝頭抬到位、看了、沒認出標籤；偵測程式出錯時什麼都不送，不會說成沒有標籤。

### 停在門口抬頭看（給 ADR-0035 的導航用，2026-12-24，預設關）

`camera_service --door-view`。**只有單元測試與合成畫面**：沒有看過真的門、沒有上 Pi。導航端用 `tapgo run --errand --door-look` 送（預設關，2026-12-25），只用假訊息測過；導航怎麼用它寫在 ADR-0035 §6.1（待 PR #396 合併）。

導航只有地面的 2D 點，「門關著」和「門口放了一樣寬的箱子」看起來一樣。這裡看門口那片東西的上方：

| 送出的欄位 | 意思 |
|---|---|
| `open_above_m` | 從這個高度往上都看得到門口後面至少 1 m 的東西。低於約 0.8 m → **不是關著的門** |
| `top_m` | 門口那片平面看得到的最高點；碰到畫面上緣時，實際可能更高 |
| `dist_m`、`width_m`、`flat` | 那片平面的距離、看得到的寬度、平不平 |
| `valid: false`＋`low_texture` | 比對不到，不猜 |
| `valid: false`＋`distance_mismatch` | 門口那個距離沒有東西，別的距離卻有一片：門的位置可能估錯，或後面不到 1 m 就有東西 |
| `valid: false`＋`too_far` | 門中心離機身超過 1 m：不看，也不開鏡頭 |

- 請求是 `door_look`（UDP `127.0.0.1:8797`），帶門中心的 `x`、`y`、門面朝向 `yaw`、門寬；回覆 `door_view` 送到 `127.0.0.1:8798`。期限、任務心跳、隱私與眼睛的檢查都和找標籤相同，`req` 共用同一串。
- 共用樣本：[`tests/fixtures/door_view_samples.json`](tests/fixtures/door_view_samples.json)（mock）。
- **任何不確定都是「不知道」**：這項結果只會讓「門關著」改判成「通的」，所以寧可不說。
- **門的位置不能差太多**：關著的門比請求的遠 0.6 m 以內（加上左右眼偏 3 像素），合成畫面都不會說成通的；**差 0.8 m 以上仍可能說錯**。導航位置沒把握時不要用。
- **只能拿來否定「門關著」**。素色門板比對不到，所以多半是 `valid: false`，不代表是門，也不代表不是。
- **分不出來**：素色門板和 1 m 以上的素色高箱子（站 0.6 m 時）。半開的門不會說成看得到後面。
- **可能看錯**：鏡面、玻璃門會看到「後面」有東西；門板上重複的直條紋可能比對錯。都沒有測過。

### 視覺連動走路（D3）

```python
from duck_perception.follow import FollowController, FollowMode, FollowObservation
ctrl = FollowController(mode=FollowMode.FACE)      # FACE＝只原地轉身（ADR-0007 F1）；APPROACH＝走近到 1.0 m
ctrl.activate()
cmd = ctrl.step(t, FollowObservation(t_capture, bearing_yaw, bearing_pitch, distance_m, confidence), head_yaw, head_pitch)
# cmd.vx（m/s）、cmd.yaw_rate（rad/s，左為正）、cmd.head_yaw_target、cmd.head_pitch_target、cmd.state、cmd.reason
```

- 每個控制週期呼叫一次（50 Hz）；`obs` 給最近一次的觀測（可以重複給同一筆，控制器看時間戳）；`head_yaw` 是頭部目前相對身體的角度。
- 遺失／過期／信心低 → 立刻 0；距離未知或超過 3 m → 不前進；預設不後退；沒面向人之前不前進。
- 輸出是**請求**：A 線的 safety 仍要夾限。這個控制器不看障礙、落差、禁區，**不能單獨拿來讓鴨子走路**；C 線導航要在外面包一層。
- `yaw_rate` 正值＝往左轉；上游 runtime 的 `ang_vel` 正負號還沒實機確認（`look_at.py` 也有同樣的註記）。

## 前方障礙偵測的雙目校正（給使用者看的步驟）

狀態：程式只在合成棋盤格（mock）＋假 duckd 上測過，**還沒用真的鏡頭跑過**。約 10～15 分鐘。

**誰做什麼**：程式由**使用者自己的終端機**跑（筆電或手機放在鴨子旁邊，看得到螢幕、聽得到響聲）。A 線只負責事前讓頭出力，事後檢查參數檔。A 線用的是非互動的 ssh，按不了 Enter，提示也到不了蹲在鴨子前面的人，所以不由 A 線執行。

**事前準備**

1. 產生棋盤格圖檔（一行）：

   ```bash
   .venv/bin/python tools/front_calib_board.py -o front_calib_board.svg
   ```

   圖檔不要放進 repo。用 A4 橫式、**印 100%**（不要勾「符合頁面」），印完用尺量一格，要是 25.0 mm。
2. 貼在平的硬板上（珍珠板或厚紙板），不能翹；霧面紙，不要反光。
3. 地上清出鴨子前方 1 公尺、左右各半公尺的空間，光線要夠（開燈）。
4. 終端機的響鈴要開著（收到一個姿勢響一聲，一段做完響兩聲）。
5. **重新校正時**（已經有校正檔）：不用先停鏡頭服務，校正程式會向它借鏡頭、用完歸還；5 秒內借不到就照實報錯中止、不寫檔。校正完要重新啟動鏡頭服務才會讀到新的檔。

**開始**（在你自己的終端機打這一行；`--auto 8` 表示每段之間不用按 Enter，倒數 8 秒自動開始，最後 3 秒每秒響一聲；想自己按 Enter 就拿掉 `--auto 8`）：

```bash
ssh -t duck-pi4 'cd ~/duck/d-line/perception && ~/duck/perception-venv/bin/python -m duck_perception.front_calib_run --auto 8'
```

**過程**（程式在終端機一步一步提示）

1. 程式請鴨子低頭到看路姿勢。頭沒出力（停放、放鬆、休息、急停）時程式會停下，請 A 線先讓頭出力再重跑；程式不會自己叫醒頭。
2. 鏡頭打開，眼睛外環亮青色。
3. **遮左鏡頭檢查**：照提示先不擋，按 Enter；再站到鴨子**背後**、和牠看同一個方向，用手或紙整個遮住你**左手邊**那顆鏡頭，按 Enter。這一步確認左右眼沒接反，沒過就不會往下做。
4. **擺姿勢**：蹲在鴨子前面，拿著板子在 30 公分到 1 公尺之間移動。每個姿勢停 1 秒，聽到「嗶」就換下一個。每收到一個，螢幕只多一行短提示，例如「#5 下一個：你的右手邊、高一點或遠一點」（左右都用**你自己**的左右講）；看不到螢幕時，就自己輪流擺到左右上下各處、斜 20～30°、近的遠的。共 20～30 個，夠了會響兩聲。
5. 程式算雙目參數，印出重投影誤差與基線（應該接近 52 mm）；不合格會說原因並停下。
6. **地面**：按 Enter 後把板子平放在鴨子前方地上 30～60 公分，手拿開；嗶一聲後換個地方（移 10 公分以上），共 3 個位置。
7. **自己入鏡的區域**：把板子拿走、車前清空、人離開鏡頭前，按 Enter，程式看 10 秒。
8. 完成：參數存在 Pi 的 `~/duck/d-line/front_stereo_calib.json`（只有數字）。頭回到對話姿勢、鏡頭關掉。

**隱私**：整個過程不存任何影像，畫面不顯示、不進紀錄、不外傳；終端機只印數字與提示。任何一步失敗或中途按 Ctrl-C，**什麼都不寫**，重跑就好。

**終端機斷線**（ssh 掉了、關掉視窗）：程式收到斷線訊號就當成中止——關鏡頭、放開頭（抬回對話姿勢）、不寫檔。就算程式被硬砍來不及收尾，看路請求 1 秒後在 duckd 自己過期、頭一樣抬回去；參數檔只在最後一步一次寫好，不會留下半個檔。

鴨子的喇叭出聲提示（例如唸「往右」）**沒做**，要另外問過使用者。

## 等硬體

| 等什麼 | 到貨後要做 |
|---|---|
| 雙目鏡頭（11-29 接上；來源已寫） | 雙目校正（V1）取代名目內參（要使用者拿棋盤格，見驗證紀錄 §6）；用真人量偵測距離與角度誤差；幀率只有標示的一半的原因；估距誤差 |
| 停車抬頭找標籤（`--tags`） | [上實機前要量的清單](../../docs/validation/tag-detect-synthetic-2026-12-24.md#上實機前要量的)；座前對位另外要量[頭重複抬起的變動](../../docs/validation/tag-near-synthetic-2026-12-24.md#上實機要量的)；每次都要使用者同意 |
| 家庭監控等 1b 以外的常駐用途之前 | 面板回讀或其他確認螢幕真的亮著的方法、硬體鏡頭指示燈（1b 不裝） |
| 鏡頭裝上頭 | 光軸相對頭部關節的偏移；舵機回讀當 `gaze_at_capture`；頭轉動時的模糊 |
| 麥克風陣列（XVF3800） | `sound` 訊息（DOA）；`SelectPolicy.SOUND` 實測 |
| 實機走路（足底開關、IMU 校準、使用者在場） | D3 的增益、上限與正負號；走路時頭晃對偵測的影響 |

## 第三方

| 項目 | 授權 | 取得方式 |
|---|---|---|
| YuNet `face_detection_yunet_2023mar.onnx`（OpenCV Zoo） | MIT | `tools/fetch_models.py`（釘 Hugging Face revision＋SHA-256，與 AIOS 相同）；不進版控 |
| opencv-python-headless 5.1.0.95 | Apache-2.0 | PyPI |
| numpy 2.5.3 | BSD-3-Clause | PyPI |

測試影像全部是程式畫的示意臉（`synthetic.draw_face`），沒有任何真人影像。
