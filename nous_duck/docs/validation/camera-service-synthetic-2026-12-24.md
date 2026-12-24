# 鏡頭服務與「看到臉」的狀態：合成畫面＋假 duckd（2026-12-24）

驗證層級：**單元測試（合成畫面 mock、假 duckd、假 UDP、假眼睛心跳）**。沒有開過鏡頭、沒有上 Pi、沒有真人。這裡**沒有**偵測率、誤報率、溫度或 CPU 的數字。

設計：[ADR-0036](../adr/README.md) 階段 1b（草案，還在審）、[ADR-0013](../adr/ADR-0013-camera-always-on-and-home-monitoring.md)、[ADR-0006](../adr/ADR-0006-privacy-settings.md)。
程式：[`camera_service.py`](../../robot/perception/duck_perception/camera_service.py)、[`face_state.py`](../../robot/perception/duck_perception/face_state.py)、[`camera_lock.py`](../../robot/perception/duck_perception/camera_lock.py)。測試：`tests/test_camera_service.py`、`tests/test_face_state.py`、`tests/test_uvc_camera.py`。

## 1. 驗證了什麼

| 項目 | 結果 |
|---|---|
| 同一時間只開一個 | 開前方障礙的鏡頭時看臉的一定已經關掉，反過來也是（每次開啟都檢查） |
| 導航任務優先 | 任務一開始就讓出鏡頭，臉的狀態變成不知道（`mission`）；結束 5 秒後收回，之前的結果不沿用、重新確認 |
| 隱私設定 | 鏡頭關、完全隱私：任務中也關鏡頭。設定檔不在、壞掉、值不合格：當成不准，不退回預設值 |
| 訪客、夜間、休息時段、讀不到 duckd | 鏡頭關，狀態是不知道加原因；恢復後自動重開 |
| 眼睛沒在顯示、USB 掉線、沒有模型 | 狀態是 `eyes_down`、`no_camera`、`no_model`；沒有模型時連鏡頭都不開 |
| 眼睛心跳 | 串流中每 0.25 秒查一次（ADR-0013 §2.3；原本 1 秒），「開著」仍每秒送一次 |
| 方位 | 用另外寫的合成投影核對：頭俯仰 −38°、−10°、+20° 時換算回身體方位的誤差 < 10⁻⁶ 度。頭轉向左 23°、臉在畫面正中時回報左邊 |
| 防抖 | 1 秒內 2 次不算、3 次才算；每張位置都不同的不算；偵測有間斷時不會變成「沒看到」；頭在轉的時間不計 |
| 借用鏡頭 | 工具提出借用後服務讓出；借用的程式被硬砍，服務收得回來（真的開子行程測） |
| 鏡頭狀態 `camera` | 剛開始看、前方障礙在用都是 `on`；隱私、休息、眼睛沒顯示、沒有模型是 `off`；沒接或開不起來是 `missing`；借用中是 `busy` |
| 沒加 `--face` | 不開看臉的鏡頭、不送任何臉的狀態；原本前方障礙的測試照樣通過 |
| 說法 | 程式裡會送出或印出的字串不含「有人」「沒人」「在家」一類的說法；計數不記看到臉的時間 |

臉是程式畫的示意圖，偵測用的是合成真值，**不能當成對真人的表現**。

## 2. 沒驗證的

- 真的鏡頭：任務開始時先關再開要多久、會不會開不起來、OpenCV 讀不到畫面時會卡多久。
- 真人偵測率（1 m、2 m、側臉、暗處）、誤報率、電視與照片。防抖的數字都是建議起點。
- 長時間溫度與負載，以及和導航、duck-voice 同時跑。
- duckd 端：格式 A 線已同意，接收端還沒做，現在的 duckd 會丟掉。
- 方位的角度：內參是名目值、未校準；頭側傾沒有修正；鏡頭裝在頭上的角度偏差沒量。
- 設定頁還不能改 `privacy.camera`、`privacy.mode`；這裡只驗證設定檔裡有值時會照做。

## 3. 重跑

```bash
cd nous_duck/robot/perception
.venv/bin/python -m pytest tests -q
```
