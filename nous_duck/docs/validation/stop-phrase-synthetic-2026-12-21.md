# 導航任務中的停止句：單元測試與合成語音（2026-12-21）

驗證層級：**單元測試（假 duckd 走真的 UDP、假麥克風、假 KWS 引擎）＋真的 KWS 引擎吃合成語音**。沒有麥克風、沒有上 Pi、沒有真人聲音。這裡的數字**都不是辨識率**，不能拿來說停止句「聽得到」。

設計：[ADR-0032 §4.1、§4.1.1、§4.1.2](../adr/ADR-0032-voice-go-to-attended.md)。程式：[`duck_audio/stop_phrase.py`](../../robot/audio/duck_audio/stop_phrase.py)、`voice_service.py`；清單：[`config/stop_phrases.json`](../../robot/audio/config/stop_phrases.json)；測試：[`tests/test_stop_phrase.py`](../../robot/audio/tests/test_stop_phrase.py)（24 項）。

## 1. 規則（單元測試）

| 情況 | 結果 |
|---|---|
| 沒有任務心跳 | 停止句引擎沒吃任何聲音、不回 ack |
| 心跳 `active:true` | 開始偵測，每收到一次回一次 `mission_ack`，`id` 照填；最近 0.5 s 內引擎有吃到聲音才回 `listening:true` |
| 對話中（presence `speaking`） | 喚醒詞不聽，停止句照聽，`listening:true`＋`degraded:"self_playback"` |
| 偵測到停止句 | 送 `stop_phrase`，欄位只有 `v, kind, keyword_id, t_ms, mission_id`；同一句 1 s 內不重送 |
| 心跳停了 | ttl（上限 1 s）過了就不聽；`active:false` 立刻不聽（只結束同一個 `id`） |
| 設定關掉收音 | 麥克風不開，回 `listening:false`、`reason:"disabled"` |
| 停止句清單壞了 | 喚醒詞照跑，任務中回 `reason:"model_not_loaded"` |
| 麥克風沒有聲音 | 前 2 s 回 `starting`，之後 `no_mic` |
| 格式不對的心跳（id 空的或太長、ttl 不是正數、`active` 不是布林） | 不理、不回 ack（duckd 會因為沒有 ack 而停車） |
| 任務開始前吃到的聲音 | 不算這次任務在聽 |
| 原始碼 | `stop_phrase.py` 沒有寫檔、沒有開檔、不碰網路；`voice_service.py` 照舊沒有寫音訊的呼叫 |

## 2. 真的引擎、合成語音（**不是辨識率**）

### 2.1 MeloTTS（進版控的 fixture）

`tools/make_speech_fixture.py --only stop` 產生「鴨子，停」「鴨子，停下來」各 3 種速度，和 2 句對照（「鴨子很聽話」「停車場在前面」）。結果：停止句 0／6 被抓到；對照句和原本 5 句不含關鍵詞的句子 0 次誤觸。MeloTTS 的合成聲音連喚醒詞也幾乎認不出（2026-11-25：1／9；同一天重跑「嘿鴨子」「小鴨小鴨」也是 0／6），所以測試只斷言「不誤觸」，**不斷言抓得到**。

### 2.2 macOS `say`（只在開發機產生，不進版控）

7 個中文系統語音（Meijia、Tingting、Sinji、Flo、Eddy、Sandy、Reed），每個語音念 4 句停止句和 5 句對照，一個串流接著吃（像服務裡那樣，句子之間 1.2 s 靜音）：

| 句子 | 抓到 |
|---|---|
| 鴨子，停 | 3／7 |
| 鴨子，停下來 | 4／7（回報成 `STOP_YAZI_TING`，前半句就觸發；都是停車，沒差） |
| 鴨子，在這等 | 2／7 |
| 鴨子，你在這等我 | 2／7 |
| 對照：鴨子很聽話、停車場在前面、嘿鴨子、我要去客廳、鴨子在池塘裡游泳 | 0／35 誤觸 |

抓到的那幾次，從句子結束到回報的串流時間是 −0.64～+0.21 s（負的是句子還沒念完就觸發）。這是**串流時間**，不含 Pi 上的處理時間、UDP 與 duckd；Mac 上處理一秒聲音約 7 ms。

讀法：和 2026-11-25 喚醒詞的合成語音結果同一個量級（`say` 12／17），合成聲音認中文短句認得不好。**真人在鴨子上能不能達到門檻（20 次漏聽 ≤ 1 次）完全沒量**，門檻也沒有調。

## 3. 沒做的（待實機量測）

- 行駛中的漏聽率與說完到 `drive-stop` 的時間（ADR-0032 §4.1 第 2 點；只量複誦說完到抵達）；複誦期間的漏聽率另外記。要使用者在場、A 線執行。
- 多一份 KWS 的 CPU：喚醒詞引擎在 Pi 4 上約一顆核心 15%（[2026-11-25](audio-2026-11-25.md)），停止句估計再多約 15%，**沒量**。
- 誤觸次數（電視、對話中的「鴨子聽話」這類近音）。誤觸的後果是停車，方向安全，但要記。
- **§4.1.1 的硬卡點沒有解決**：複誦句經 Chromium 直接播到 USB 喇叭，XVF3800 拿不到回音消除的參考。這裡只用 `degraded:"self_playback"` 照實標出來。
- 門檻：沿用喚醒詞的預設值（`keywords_threshold` 0.15、`keywords_score` 1.5），要用使用者本人的聲音調。
