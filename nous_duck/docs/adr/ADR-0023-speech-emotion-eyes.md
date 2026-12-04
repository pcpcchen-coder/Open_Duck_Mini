# ADR-0023：說話時眼睛跟著那句話的情緒換表情

- 狀態：草案（Proposed）。驗證層級：單元測試＋離線渲染（鴨子端）、單元測試＋對 mock 鴨子的整合測試（AIOS 端）；**未經實機驗證**（Pi 關機中）
- 日期：2026-12-04
- 相關：[ADR-0010](ADR-0010-duck-voice.md)（鴨子語音）、[ADR-0021](ADR-0021-voice-settings.md)（語音叫表情，`hello.voice_expressions`）、
  [眼睛表情設計](../eye_expressions.md)、[語音路徑](../../nous_adapter/docs/voice-path.md) §8（路線 2：Pi 上的 Chromium 開 Nous 頁面）、
  [speech_level 提案](../../nous_adapter/docs/speech-level-proposal.md)（同樣「頁面量、核心轉送」的做法）

## 1. 背景

使用者 2026-12-04：「鴨子講話的時候，會對應眼睛的圖案變化，做好！」

讀程式後確認的現況（2026-12-04，`v2` 39148e8；AIOS `main` 284d0ff）：

1. 眼睛表情由 `presence` 決定（說話時是 `speaking`：虹膜跟著音量亮）。`express` 指令可以蓋過它。
2. **duckd 在 presence 每次改變時就清掉 `express`**（`core.py` `_set_presence`）。模型在「想」的階段叫的表情，聲音一開始播（presence 變成 `speaking`）就被清掉。ADR-0021 的「眼睛給我愛心」5 秒，實際上在模型開口說「好」的那一刻就沒了。
3. 模型只會在使用者要求時叫 `app.duck.express`（工具說明只列使用者的說法）；**沒有任何東西把「Nous 正在說的那句話的情緒」送到鴨子**。
4. AIOS 頁面（Pi 上的 Chromium，路線 2）拿得到 Nous 回話的逐字稿片段（OpenAI 路徑的 `response.output_audio_transcript.delta`、Gemini 路徑的助理逐字稿），以及真的開始／結束播放的時間點（`output_audio_buffer.started`／`stopped` → 通話階段 `speaking`）。頁面已經用同一條路（`/api/realtime/phase`）回報階段與說話音量。

## 2. 決定

### 2.1 分工

- **Nous（AIOS 頁面）判斷情緒**：依 Nous 回話的逐字稿逐句判斷，照估計的時間點把「情緒名稱＋這句念多久」交給核心；核心轉成 duck-link `express`。
- **鴨子顯示**：收到「這段話的情緒」就換表情，說完回到對話狀態的表情。安全與誠實規則（哪些表情能叫）在鴨子。
- 兩邊只透過 duck-link 的版本化 schema 溝通（§2.2）。

### 2.2 協定（不升版號，和 `moves`、`voice_expressions` 同一套做法）

- **`hello.speech_emotions`**（鴨子才有、可省略）：說話時可以依那句話的情緒換的表情。duckd 送 `duck_eyes.policy.SPEECH_EMOTIONS`：`happy`、`joy`、`love`、`sad`、`sorry`、`surprised`、`curious`、`confused`、`proud`、`greeting`、`grumpy`。
  不含 `neutral`（沒有情緒就留在「說話」表情，虹膜跟著音量亮）、`thinking`（那是對話狀態）、`sleepy`（說話時半閉眼不對）、`wink`（動作型，0.7 秒就結束）。
- **`express` 的 `until: "speech_end"`**（可省略）：這個表情是 Nous 正在說的那句話的情緒。
- 舊的 duckd 會拒收帶 `until` 的 `express`（params 不收多的欄位），所以 **Nous 只對 hello 帶 `speech_emotions`、而且列了那個表情的鴨子送**。舊的 Nous 不會送 `until`，新的 duckd 照舊運作。

### 2.3 鴨子什麼時候清掉 `express` 指定的表情（duckd `EyesOutput.presence_changed`）

| express 的種類 | presence 改變時 |
|---|---|
| 這段話的情緒（`until: speech_end`） | 還沒開始說：經過 `thinking`／`working` 留著；進入 `speaking` 留著；**說完（離開 `speaking`）就清掉**；沒說就去了別的狀態（`listening`、`idle`、`error`…）也清掉。另有時限：`duration_s`（Nous 估計這句念多久），沒給或超過 30 秒用 30 秒 |
| 有時限的（`duration_s`，例如「眼睛給我愛心」5 秒） | 在 `listening`／`thinking`／`speaking`／`working` 之間切換時照自己的時限；離開對話（`idle`、`error`、`sleeping`）或重新喚醒（`wake`）才清。**這是行為修正**：以前一切換就清，模型開口說「好」時愛心就沒了 |
| 沒有時限的 | 照舊：presence 一變就清 |

斷線（`link_lost`）時兩種都清。下一句的情緒直接取代上一句；一句的時限到了、下一句沒有情緒，就回到「說話」表情。

### 2.4 Nous 端：怎麼判斷、怎麼對時（AIOS `shared/duck-speech-emotion.ts`、`src/duck-speech-emotion.ts`）

- **判斷是關鍵詞規則，不是模型**。台灣用語與英文的詞表（例如「對不起」「不好意思」→ `sorry`；「哇」「竟然」→ `surprised`；「太好了」「恭喜」→ `happy`），先比長的詞、比到的部分遮掉（「不開心」不會再算成「開心」）。判斷不出來就不送，寧可漏、不亂猜。
- **對時**：逐字稿通常比聲音先到。開始播放（通話階段進入 `speaking`）那一刻是第 0 秒，第 k 句在「前面各句估計念多久的總和」時送出（提早 0.2 秒，給網路與眼睛 0.22 秒的過場），`duration_s` 是到這句估計念完的時間（至少 1.2 秒）。念字速度用**未校準的估計**：中文每秒 4.5 字、英文每秒 2.7 字、每個標點 0.25 秒。逐字稿比聲音晚到時，已經念過的句子不送，正在念的那句馬上送剩下的時間。
- 頁面只送情緒名稱與秒數，**不送文字**。核心只轉送鴨子終端、而且是進行中的那通的回報。
- 全部在 AIOS 的 `NOUS_DUCK` 旗標（預設關）後面：旗標關掉時沒有鴨子終端頁面、沒有這條路由。

## 3. 理由

考慮過的做法：

| 做法 | 優點 | 缺點 | 結論 |
|---|---|---|---|
| A. 讓模型每次回話先呼叫 `app.duck.express` | 情緒由模型決定，最懂語意 | 即時語音模型呼叫工具後要等結果才開口，每句有情緒的回話多一次往返（變慢）；模型不一定每次都叫；一段回話只能有一個表情；多花 token | 不當主路線（工具照舊留著給使用者明講的「眼睛給我愛心」） |
| B. 頁面依逐字稿逐句判斷（本 ADR） | 不增加延遲、不花 token、每句可以不同；只用真實事件（逐字稿、播放開始） | 關鍵詞有漏判；時間點是估計 | **採用** |
| C. 鴨子端自己判斷 | 不用改 AIOS | 鴨子拿不到文字（聲音由 Pi 上的 Chromium 播），而且違反「Nous 判斷、鴨子顯示」的分工 | 不採用 |

另外考慮過「只在一段回話開頭送一個情緒」：做起來簡單，但使用者要的是「講話的時候跟著變」，一段回話裡道歉之後報好消息是常見的。

## 4. 後果

- 鴨子端：`duck_eyes.policy.SPEECH_EMOTIONS`、duckd `_do_express` 收 `until`（不是說話情緒的表情回 `unsupported`）、`EyesOutput.presence_changed`、hello 多 `speech_emotions`、`duckd-ctl status` 多 `speech_emotions_received`。
- AIOS 端：頁面多一個追蹤器、`/api/realtime/phase` 可以帶 `emotion`＋`duration_s`、核心 `sendDuckSpeechEmotion`（hello 沒宣告就不送）。
- 時間點是估計：TTS 的語速、停頓和估計不同時，表情會早一點或晚一點換。實機上看到明顯不準，再用量到的數字調 `DUCK_EMOTION_CJK_PER_S`。
- 要兩邊都部署才會動：只更新鴨子時沒人送 `until`（行為只多了 §2.3 的「有時限的表情不會被開口蓋掉」）；只更新 AIOS 時舊的鴨子沒有 `speech_emotions`，核心不送。

## 5. 驗證

- 鴨子端：`robot/duckd/tests/test_speech_emotion.py`、`robot/eyes/tests/test_policy.py`、`protocol/tests/test_schema.py`（單元測試）；離線渲染 [`validation/speech-emotion-eyes-2026-12-04.md`](../validation/speech-emotion-eyes-2026-12-04.md)。
- AIOS 端：`tests/duck-speech-emotion.test.ts`、`tests/duck-terminal.test.ts`（單元測試＋對 TypeScript mock 鴨子）。
- 實機（待做）：步驟見驗證紀錄 §4。

## 6. 待決

- 關鍵詞表要不要讓使用者在設定頁調（現在寫在 AIOS 程式裡）。
- 要不要在鴨子設定頁加「說話時眼睛跟著情緒變」的開關（現在只能用 AIOS 的 `NOUS_DUCK` 整個關掉）。
- 情緒表情要不要也跟著說話音量亮（現在只有「說話」表情的虹膜會跟著音量亮）。
- 實機量到的語速。
