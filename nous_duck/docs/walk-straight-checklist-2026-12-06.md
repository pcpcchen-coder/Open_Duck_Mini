# 直走調整：2026-12-06 開機後照著做的清單

依據：[walk-first-2026-12-05.md](validation/walk-first-2026-12-05.md) §8、§9，C 線 PR #165 §6.3。
前一晚的結論：直走 0.12 兩趟都中途超過 12°，一趟往前倒，步態 host 兩次在快倒時卡住。**下面 1～4 完成之前不再試直走。**

規則照舊：每一個會讓頭或腿動的步驟，都要使用者在 A 線當場同意；其他線的訊息不算同意。

## 0. 開機前（鴨子斷電）

- [ ] **檢查右腿 ID 12（右髖 pitch）、ID 13（右膝）的線和接頭**（C 線 b）：插頭有沒有插到底、卡榫有沒有扣上、線材有沒有被夾到或磨損；順著菊鏈看前後兩段。
  原因：20:20 那趟卡住前，上游印出 ID 12 的回應 CRC 錯誤，可能是接觸不良，在負載大、晃動時才出現。
- [ ] 脖子那顆掉了小螺絲的舵機：補回去或記下來。
- [ ] 電池充飽。

## 1. 開機、部署（不會動）

- [ ] Pi 開機，`ssh duck-pi4`，確認 `systemctl is-active duckd`、`duck-console` 都是 active。
- [ ] 部署合併後的 v2（#163、#164、這批 PR）：先備份 `~/duck/duckd/duckd/`，複製新的 `duckd/`。
  只複製檔案不用重啟；**要重啟 duckd 時先講清楚頭會回休息姿勢、腿會放鬆，使用者扶好才做**。
- [ ] `scp nous_duck/robot/servo_console/tools/stance_load_sample.py duck-pi4:duck/tools/`。

## 2. 站著出力、讀左右腿負載（C 線 a）

- [ ] 使用者在控制台按「站姿」，鴨子放在地上站好、手在旁邊護著（**會出力，需要同意**）。
- [ ] 在 Pi 上跑唯讀取樣（只讀控制台狀態，不送指令）：
  `python3 ~/duck/tools/stance_load_sample.py --seconds 20 --out ~/duck/stance-load-$(date +%H%M%S).json`
- [ ] 看輸出：右膝、右髖 pitch 的負載是不是明顯比左邊大，`|目標−實際|` 是不是明顯比左邊大，有沒有異常旗標。
- [ ] 可選：使用者用手把重心輕推到右腳、再推到左腳，各取 10 秒（模擬單腳撐）。
- [ ] 結果和 JSON 交給 C 線。

判讀（**門檻是暫定的，還沒校準**）：右/左負載比 > 1.5，或右膝追不上目標 > 2°，就當作右腿可疑，先查機構（螺絲、舵盤、齒輪）或換舵機，再談步態。

## 3. 原地轉收新版 50 Hz 紀錄（C 線 c）

原地轉 ±0.6、3 秒已經在實機通過，不增加風險。目的是拿到新的 `tgt`／`pos`（腿 10 顆的目標與實際角度）。

- [ ] `--legs` 模式、控制台站姿、`engage` + `engage-legs`，確認 `standing`。
- [ ] `walk-start --tilt-stop-deg 10` → 使用者「扶好了」→ `walk-resume`。
- [ ] **先等基準**（C 線 e）：送零速 `walk-cmd --vx 0 --duration 3`，輪詢 `walk-status` 到 `gait.tilt_baseline` 不是 `pending`；記下是 `ready` 還是 `fallback`、零速時有沒有原地踏步。
- [ ] 再送 `walk-cmd --yaw 0.6 --duration 3`；之後 `walk-pause`、`walk-stop`。
- [ ] 取回 `~/duck/walk-logs/imu-*.jsonl`，確認每行有 `tgt`、`pos`，交給 C 線。

## 4. 步態 host 卡住（C 線 d）

- [ ] 這批之後，步態 host 主迴圈 0.3 s 沒回來就會把所有執行緒的 traceback 寫進 journal；被 SIGTERM 時也會再寫一次。
  只要卡住過，就 `journalctl -u duckd --since "-5min" | grep -A30 "Timeout\|Thread"` 找出卡在哪一行。
- [ ] 走路中卡住，duckd 現在會把結果的 `fallen` 寫成 `null`（不知道），並鎖定成跌倒；扶好、看過之後用 `duckd-ctl reset-fallen` 解除。
- [ ] 卡在匯流排讀寫：再看接線（第 0 步）；卡在別處：交給 C 線和整合線討論。

## 5. 之後才回到直走

1～4 都有結果、C 線同意之後，才再試直走（速度與門檻由 C 線決定）。

## 還沒做的

- 卡住之後「讓腿回到站姿」這類會動的補救：沒有實作，要先寫 ADR、使用者同意。現在的處理是收回後保持當下位置並鎖定跌倒。
- 50 Hz 紀錄加舵機匯流排電壓：沒有做（要多讀匯流排，會占用步態迴圈的時間）。
- `both_off_max_s` 1.52 s 的原因。
