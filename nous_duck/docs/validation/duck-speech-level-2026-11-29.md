# 驗證紀錄：Nous 說話時鴨子跟著音量點頭（`speech_level`）— 2026-11-29

- 驗證層級：
  - **實機、真人在場（使用者一人）**：Pi 4＋鴨子頭部（duckd 自動接手）＋ Pi 上的 Chromium 語音終端，Mac 上的 Nous 開發實例（8791）。
  - AIOS 端另有 fixture 測試，以及對 duckd 模擬身體的本機端到端，見 AIOS 的驗證紀錄 `docs/validation/duck-speech-level-2026-11-29.md`（pcpcchen-coder/AIOS#159）。
- 結果：**使用者回報 Nous 說話時鴨子的頭有跟著點。** 只試了一通對話，不是穩定度的數字。
- 隱私：送到鴨子的只有「Nous 回話有多大聲」一個數字（量的是模型回話的遠端串流，不是麥克風）；沒有錄音、沒有存檔。這份紀錄不放對話內容。

## 背景

- 使用者 2026-11-29 同意改 AIOS（原話「要！Ｂ線做吧！」）。
- 設計見 [`nous_adapter/docs/speech-level-proposal.md`](../../nous_adapter/docs/speech-level-proposal.md)（已標「已實作」）。
- 實作：pcpcchen-coder/AIOS#159（DUCK-3），整合線合併（merge commit `c15c0e8`）。

## 過程

| 時間 | 事情 | 結果 |
|---|---|---|
| 約 15:00 | B 線先告知使用者，再把 `~/AIOS-duck-link` 快轉到 `c15c0e8`（`package-lock.json` 沒變，沒有重裝），用 `launchctl kickstart -k` 重啟 LaunchAgent `com.nousduck.nous-dev` | Nous log「Nous 原型已啟動」、即時語音可用（ChatGPT 方案）、「鴨子已連線：duckd 0.1.0」。平常用的 Nous（8787）同一個行程，沒有被動到 |
| 同時 | 使用者把 Pi 開機 | `uptime` 1 分鐘時 duckd、`duck-voice`、`duck-terminal` 都是 active。`duck-terminal` 一開始印「localhost:8791 沒有人在聽」，等通道連上後自己開啟頁面；Nous log「終端機已連線：duck」 |
| 對話前 | 讀 `duckd-ctl status` | `speech_level_seen` 0；設定頁的「讀到了但現在不會動」是「頭部現在沒有出力：開著『對話時讓頭出力』，對話開始時才會接手」（4 項） |
| 對話 | 使用者說「Hey 鴨子」開始一通對話 | 使用者回報：Nous 說話時頭有跟著點 |
| 對話後 | 讀 `duckd-ctl status` | `speech_level_seen` 42；`commands_by_action` 只有 `presence` 52；`wake` 收到 1、轉送 1；`auto_engage` 是 `engaged`（接手 1 次、失敗 0）；設定頁的「讀到了但現在不會動」是空的 |

## 數字（只有一個時間點）

- duckd 的 `presence_log`（只留最後 10 筆）裡帶音量的 7 筆：`speech_level` 0.25、0.15、0.25、0.05、0.2、0.1、0。
- 對話後：Pi 可用記憶體 1245 MB、66.2 °C、load average 2.55（開機 9 分鐘）。

## 觀察與建議（沒有改）

- 看到的 `speech_level` 大多在 0.05～0.25，**點頭幅度沒有用滿**。AIOS 把 RMS 除以 0.2 當滿格；實機的 Nous 回話 RMS 大約只有 0.01～0.05。滿格值改小（例如 0.06）才會用到整個範圍。這個值在 AIOS（`server/duck/presence.ts` 的 `fullScaleRms`），要改就是 B 線再開一個 AIOS PR；也可以由 duckd 自己放大（A 線）。**還沒決定，沒有改。**
- 和「轉向說話的人」：使用者這次沒有反映衝突（duckd 只在 `listening` 時轉向，說話時維持面向，ADR-0014 補充 §E）。沒有特別測。

## 沒有驗證的

- **滿格值 0.2 沒有校準**（見上）。
- AIOS 頁面那一段是第一次在真的瀏覽器（Pi 上的 Chromium）裡跑；只確認了「有送到」，沒有量送出的頻率與經 SSH 通道的延遲。
- 「Hello 鴨子」、長時間對話、多通連續對話。
- 點頭的幅度與節奏好不好看，只有使用者一句「有跟著點」。
