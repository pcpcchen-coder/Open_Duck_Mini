> [繁體中文](speech-level-proposal.md) | [English](speech-level-proposal.en.md)

# 提案：把 Nous 說話的音量送到鴨子（`speech_level`）

狀態：**已實作**（2026-11-29）。使用者同意後由 pcpcchen-coder/AIOS#159（DUCK-3）實作並合併，同一天實機確認 Nous 說話時鴨子的頭會跟著點（[驗證紀錄](../../docs/validation/duck-speech-level-2026-11-29.md)）。下面是實作前寫的提案；和實作的差別：欄位名稱是 `rms`（不是 `level`）；量測掛在頁面播放遠端串流的地方，兩條即時語音路徑都有；滿格值 0.2 仍沒有校準（實機看到的 `speech_level` 大多在 0.05～0.25，點頭幅度沒有用滿）。

## 1. 為什麼要做

鴨子「說話時跟著音量點頭」需要 duck-link `presence` 的 `speech_level`（0～1，schema 已經有這個欄位，協定不用改）。duckd 從開機到現在一次都沒收到（2026-11-29 讀 `duckd-ctl status`：`speech_level_seen` 是 0），設定頁也照實顯示「沒收到說話音量」（ADR-0014 補充 §C）。

A 線在 ADR-0014 補充 §D 建議：由 AIOS 在 `speaking` 時帶 `speech_level`，因為那是真的播出的聲音；另一個選項（D 線從麥克風估計鴨子自己的聲音）要新的感知訊息，協定要先提案。這份提案照 A 線的建議走。

`aios-integration-plan.md` §6 原本建議「在鴨子上算」，那是以「聲音經鴨子的音訊層播出」為前提。路線 2 的聲音由 Pi 上的 Chromium 直接播到 ALSA，不經過鴨子的音訊層，所以改成在頁面量。

## 2. 現在已經有的（AIOS main `607db1d`，唯讀查過）

| 東西 | 在哪 | 說明 |
|---|---|---|
| 頁面量 Nous 回話的音量 | `src/live-voice.ts` 的 `browserWatchLevel` | 對遠端（模型）的音訊串流做 AnalyserNode RMS，每 50 ms 一個數字；現在只用來判斷「回覆中」（門檻 `SPEAKING_RMS = 0.02`） |
| 核心把音量轉成 `speech_level` | `server/duck/presence.ts` 的 `{ kind: "speech_level"; rms }` | 只在 `speaking` 時收；`rms / 0.2` 夾在 0～1、取到 0.05；至少間隔 200 ms、至少變化 0.1 才送 |
| 送到鴨子 | `server/duck/exec.ts` 的 `sendDuckPresence(link, state, speechLevel)` | 已經會帶 `speech_level` |
| 頁面回報語音狀態的路由 | `POST /api/realtime/phase`（DUCK-2） | 只有鴨子終端的頁面、只有通話的擁有者能送 |

**缺的只有一段：頁面量到的音量沒有送到核心。**

## 3. 建議的做法

1. **頁面**（只在鴨子終端的頁面，`settings.duck.terminal`）：通話在 `speaking` 時，把 `browserWatchLevel` 已經在量的 RMS 每 100 ms 取一次（約 10 Hz），和上一次送的差超過一個小門檻才送。`speaking` 結束就停。不新增任何量測，也不碰麥克風。
2. **傳送**：擴充現有的 `POST /api/realtime/phase`，`speaking` 時可以多帶 `level`（數字，0～1 之外就拒絕）；或另開 `POST /api/realtime/level`。建議前者，驗證與權限（session ticket、通話擁有者、只收鴨子終端）都沿用。
3. **核心**：收到後丟一個 `{ kind: "speech_level", rms }` 給既有的 presence driver。節流照 driver 現在的規則；若要接近 10 Hz，把 `levelIntervalMs` 從 200 調成 100。
4. **旗標**：跟著 `NOUS_DUCK`（預設關）；關著時路由不收 `level`，行為不變。
5. **滿格值**：`fullScaleRms = 0.2` 沒有校準過。第一版沿用，之後用實機量一段真的回話的 RMS 分佈再調。

## 4. 隱私

- 送的只有「Nous 自己的聲音有多大」一個數字，量的是模型回話的串流，**不是麥克風**。
- 不存檔、不進 trace；核心不逐筆記 log（只在計數裡加總）。
- 鴨子端只拿來決定點頭的幅度。

## 5. 量

- 頁面 → 核心：說話時約 10 次／秒的小 POST，經 SSH 通道（Pi → Mac）。
- 核心 → 鴨子：最多 5～10 則 `presence`／秒（driver 節流）。duckd 本來就會收 `presence`。

## 6. 測試（實作時）

- AIOS fixture 測試：只在 `speaking` 收、別的頁面或非擁有者 403、旗標關時不收、超出 0～1 拒絕、driver 的節流與四捨五入。
- 實機：說一段話，看 `duckd-ctl status` 的 `speech_level_seen` 增加、頭跟著音量點頭；量一次 Pi 與 Mac 的負載。

## 7. 沒有決定的

- 擴充 `/api/realtime/phase` 還是另開路由（建議前者）。
- 只做 ChatGPT 方案路徑，還是 API key 路徑也做（兩條都有遠端串流；第一版建議兩條都接同一個量測）。
- 滿格值要不要做成設定。
