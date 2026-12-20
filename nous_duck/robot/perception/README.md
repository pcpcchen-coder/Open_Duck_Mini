# robot/perception：鏡頭、人臉方位、視覺連動、雙目估距

狀態（2026-11-29 晚上）：**鏡頭換成 Waveshare AR0144 Stereo USB Camera (A)**（USB `26e0:ccb1`「CCB Camera」，[頭殼 §3.2](../../hardware/head_shell/README.md#32-鏡頭)），重新量過：YUYV 1280×360（每眼 640×360、完整視角）19.9 fps；整張鏡像、正立；人臉先縮到 320×180 再偵測，每秒 5 次、41 ms、一顆核心的 25%（[`camera-ar0144-2026-11-29.md`](../../docs/validation/camera-ar0144-2026-11-29.md)）。縮小後的偵測率**沒有量清楚**。
之前那台「微控」（`1bcf:2d4f`）換給 Nous；它的量測（[`camera-uvc-2026-11-29.md`](../../docs/validation/camera-uvc-2026-11-29.md)）只適用於它，`find_camera` 也不再認它。
**眼睛沒在顯示就不開鏡頭**（問 duckd 眼睛的心跳，串流中每秒再查；不合格就不開或立刻關），鏡頭狀態每秒送給 duckd（[`camera-eyes-gate-2026-11-29.md`](../../docs/validation/camera-eyes-gate-2026-11-29.md)）。
**還沒有**：眼睛外環的顯示（F 線）、雙目校正與估距。頭跟著臉轉使用者決定先不做（11-29），鏡頭之後主要用在定位導航。面板沒有回讀、硬體指示燈沒裝，所以鏡頭只在使用者知情的測試時開，不是常駐服務。
**前方障礙偵測程式庫**（ADR-0029 PR 1，2026-12-20）：雙目視差→高出地面的點→機身座標障礙點與 `reason`，只在合成雙目 fixture（mock）上驗證（[`front-obstacles-synthetic-2026-12-20.md`](../../docs/validation/front-obstacles-synthetic-2026-12-20.md)）；校正流程（PR 2）只在合成棋盤格（mock）上驗證（[`front-calib-synthetic-2026-12-20.md`](../../docs/validation/front-calib-synthetic-2026-12-20.md)）；**還沒有開鏡頭的互動校正程式、送出服務，沒開鏡頭、沒上 Pi**。
驗證層級：單元測試（249 項）＋合成資料模擬＋**Pi 4 實機（使用者在場，只看數字；人臉與鏡頭部分）**。內參是名目值、**未校準**。
紀錄：[`camera-ar0144-2026-11-29.md`](../../docs/validation/camera-ar0144-2026-11-29.md)（現在的鏡頭）、[`camera-uvc-2026-11-29.md`](../../docs/validation/camera-uvc-2026-11-29.md)（換掉的鏡頭）、[`perception-2026-11-25.md`](../../docs/validation/perception-2026-11-25.md)（合成資料）。

## 職責

在鴨子的 Pi 4 上，把鏡頭畫面變成「人在哪個方向、多遠」，餵給頭部與走路的控制器。

- 只輸出**方位、距離、信心**；不輸出影像、不算臉部特徵、不做身分辨識（找誰是誰由 Nous 做，ADR-0003）。
- 影像只在記憶體裡處理，**不寫檔、不進 log、不外傳**（`tests/test_camera_synthetic.py` 會檢查原始碼沒有寫影像檔的呼叫）。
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
| `duck_perception/synthetic_floor.py` | **mock**：低頭看地板的合成雙目畫面（光線投射；地板、箱子、細柱、薄板、白牆、全黑）與名目校正參數 | ADR-0029 |
| `duck_perception/front_calibrate.py` | 雙目校正流程：在記憶體找角點、`stereoCalibrate`（剔除誤差大的姿勢）、地上棋盤格→鏡頭離地高度與俯角、自己入鏡區域、覆蓋與提示；只存參數 | ADR-0029 |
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
.venv/bin/python -m pytest tests -q         # 249 passed（沒有 YuNet 模型時 2 項略過）
.venv/bin/python tools/stereo_error_table.py
.venv/bin/python tools/front_obstacle_table.py
```

Pi 4（不動 `~/duck/runtime-venv`；D 線的檔案都在 `~/duck/d-line/`）：

```bash
rsync -a --delete --exclude .venv --exclude models --exclude __pycache__ --exclude .pytest_cache nous_duck/robot/perception/ duck-pi4:duck/d-line/perception/
rsync -a --delete --exclude __pycache__ nous_duck/robot/behaviors/ duck-pi4:duck/d-line/behaviors/
ssh duck-pi4 bash -s < nous_duck/robot/deploy/pi4/setup_perception.sh
ssh duck-pi4 'cd ~/duck/d-line/perception && ~/duck/perception-venv/bin/python tools/bench_detector.py --threads 1'
```

Python：numpy 2.5.x 需要 3.12 以上；Pi 4（Debian 13）是 3.13.5，Mac 開發用 uv 的 3.13。程式本身沒有用 3.11 之後才有的語法。

## 介面

### 影像來源（D1）

`FrameSource.read() -> Frame | None`。`Frame`：`seq`、`t_capture`（秒，單調時鐘）、`left`／`right`（BGR uint8；單眼時 `right=None`）、`mock`。鏡頭壞掉要丟例外，不能回傳舊畫面。

### 真的鏡頭（AR0144，2026-11-29）

`duck_perception.uvc.UvcStereoSource`：只認 USB `26e0:ccb1`；預設 YUYV 1280×360（每眼 640×360），開完回讀確認模式；**整張翻回鏡像**（這支鏡頭送出的影像是鏡像的）、每眼是原生 1280×720 整張縮小（`fit="squash"`，名目 fx＝fy＝502、水平 65°，未校準）。OpenCV 的緩衝設 2（設 1 只拿到一半幀率）。連續讀不到或節點消失丟 `CameraLost`。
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

- `left`／`right` 要是**沒有鏡像**的左右眼：鏡頭的原始畫面是整張左右鏡像的（2026-11-29 實機量到）；`uvc.UvcStereoSource` 預設 `mirror=True` 已整張翻回，`Frame.left` 就是鴨子的左眼。校正與偵測一律用**同一個取幀設定**，左右眼再由校正結果 T.x 的正負號確認（放反就報錯），不靠假設。
- 算地面一定用 duckd **讀回**的頭角度：合成畫面上俯角差 2° 就開始誤報或漏報（驗證紀錄 §2.3）。
- 送出時用緊湊 JSON（`json.dumps(msg, separators=(",", ":"))`），最壞情況 < 2.5 KB。
- `points` 涵蓋偵測範圍（半寬 0.40 m），停車只看走廊（0.16 m）；`seen`、`point_src` 是給繞路用的可選欄位（ADR-0029 §8.2）。
- 門檻都是起點值、未校準；合成畫面的誤差不代表真的鏡頭。

送出服務（ADR-0029 PR 3，§8.9）：

```bash
.venv/bin/python -m duck_perception.front_service --calib ~/duck/d-line/front_stereo_calib.json
```

- 只在導航的看路請求有效時開鏡頭（duckd status `head.look.requested`），請求過期 5 s 後關；沒有校正檔不開鏡頭。
- 頭的角度用讀回的 `neck_pitch + head_pitch`；頭被借走、不在位、讀回太舊都回 `head_pose`。
- 送緊湊 JSON 到 UDP `127.0.0.1:8796`（只准 loopback）。
- 和導航共用的樣本：`tests/fixtures/front_obstacles_samples.json`（mock，`tools/front_obstacle_samples.py` 產生）。
- 驗證層級：**單元測試（假 duckd、合成畫面 mock、假 UDP）**；沒接真的鏡頭跑、沒上 Pi、沒部署成常駐服務（要使用者同意、A 線部署）。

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

## 等硬體

| 等什麼 | 到貨後要做 |
|---|---|
| 雙目鏡頭（11-29 接上；來源已寫） | 雙目校正（V1）取代名目內參（要使用者拿棋盤格，見驗證紀錄 §6）；用真人量偵測距離與角度誤差；幀率只有標示的一半的原因；估距誤差 |
| 眼睛外環（F 線） | 照 `source: face` 的狀態顯示鏡頭開著；實機確認變色 |
| 常駐之前 | 面板回讀或其他確認螢幕真的亮著的方法、硬體鏡頭指示燈 |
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
