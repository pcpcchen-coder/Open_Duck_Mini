# 說話時眼睛跟著那句話的情緒換表情（2026-12-04）

- 範圍：[ADR-0023](../adr/ADR-0023-speech-emotion-eyes.md)。本 repo（協定、duckd、眼睛 policy）與 AIOS 分支 `claude/duck-speech-emotion`（頁面判斷情緒、核心轉送）。
- 驗證層級：**單元測試＋離線渲染**（鴨子端）、**單元測試＋對 TypeScript mock 鴨子的整合測試**（AIOS 端）。
- **未經實機驗證**：Pi（`duck-pi4`）關機中，沒有部署、沒有開機、沒有動舵機；沒有用真的 Nous 對話、沒有真的語音模型。下面的圖是程式算出來的畫面，**不是螢幕照片**。

## 1. 離線渲染

`robot/duckd/tools/speech_emotion_preview.py` 用 duckd 的 `EyesOutput`（和實機同一份渲染程式），照 duckd 收到 duck-link 訊息時的呼叫順序餵一段**示意的回話**（fixture，不是真的 Nous 回話），時間用模擬時鐘：

| 秒 | duck-link | 字幕（示意） |
|---|---|---|
| 0.0 | `presence listening` | （使用者說話中） |
| 1.0 | `presence thinking` | （Nous 在想） |
| 2.0 | `presence speaking`、`express sorry until=speech_end duration_s=2.4` | 對不起，我剛剛聽錯了。 |
| 4.6 | `express happy until=speech_end duration_s=2.8` | 不過好消息是，明天會放晴！ |
| 7.6 | `express surprised until=speech_end duration_s=2.2` | 哇，你竟然已經做完了？ |
| 9.8 | （沒有情緒，不送） | 我幫你記下來。 |
| 11.4 | `presence listening` | （說完） |

關鍵畫面讀回的表情（工具印出）：

| 秒 | presence | 眼睛 |
|---|---|---|
| 0.6 | listening | listening |
| 1.6 | thinking | thinking |
| 3.2 | speaking | **sorry** |
| 5.8 | speaking | **happy** |
| 8.6 | speaking | **surprised** |
| 10.6 | speaking | speaking（上一句的時限到了、這句沒有情緒） |
| 12.2 | listening | listening（說完回到對話狀態的表情） |

![關鍵畫面](media/speech-emotion-keyframes-2026-12-04.png)

動畫：[speech-emotion-2026-12-04.gif](media/speech-emotion-2026-12-04.gif)（10 fps、縮小一半）。

重現：

```bash
cd nous_duck/robot/duckd
uv run --no-project --python 3.11 --with-requirements requirements-dev.txt --with pillow==13.0.0 \
  python tools/speech_emotion_preview.py --out /tmp/speech-emotion
```

## 2. 單元測試（本 repo）

| 測試 | 內容 | 結果 |
|---|---|---|
| `protocol/tests/test_schema.py` | `express.until` 只收 `speech_end`、`hello.speech_emotions` 是 name 的陣列、不升版號、不放進 `capabilities` | 116 passed |
| `robot/eyes/tests/test_policy.py` | `SPEECH_EMOTIONS` 是 Nous 叫得出來的社交表情、不是動作型、不閉眼、不含對話狀態表情 | 198 passed（整個眼睛模組） |
| `robot/duckd/tests/test_speech_emotion.py` | 想的時候送的情緒撐過「開始說話」、說完回到 `listening`；每句取代上一句、時限到回到說話表情；沒說就離開會清掉；斷線清掉；不是說話情緒的表情回 `unsupported`；30 秒封頂；「眼睛給我愛心」5 秒不再被開口蓋掉；渲染出的畫面每步不同 | 391 passed、3 skipped（整個 duckd） |

## 3. AIOS 端（分支 `claude/duck-speech-emotion`）

| 測試 | 內容 |
|---|---|
| `tests/duck-speech-emotion.test.ts` | 關鍵詞規則（中文、英文、「不開心」不算開心、英文要整個字）、切句（3.5 不斷）、念多久的估計、追蹤器的時間點（假時鐘：逐字稿先到、晚到、整段型片段、打斷取消）、核心只對宣告了 `speech_emotions` 的鴨子送 `until`、presence bridge 只轉送鴨子終端進行中那通 |
| `tests/duck-terminal.test.ts` | `/api/realtime/phase` 帶 `emotion`＋`duration_s`：只在 `speaking`、只收說話情緒、0～30 秒、不和 `rms` 一起、只轉送鴨子終端的頁面 |
| `tests/duck-link-schema.test.ts` | 從本 repo 複製的 schema 與範例 |

結果寫在 AIOS 的 PR 說明。

## 4. 實機要怎麼驗（待做，要兩邊都部署）

1. 部署本 repo 的 duckd（`deploy_duckd.sh`）並重啟 duckd；`duckd-ctl status` 看 hello 有沒有 `speech_emotions`（或看 AIOS 的 `app.duck.status`）。
2. AIOS 合併並更新 Nous（`NOUS_DUCK=on`），Pi 上的 Chromium 終端重新載入頁面。
3. 對鴨子說「Hey 鴨子」，問會讓 Nous 道歉、報好消息、驚訝的話（例如「你剛剛是不是聽錯了？」「明天天氣好嗎？」「我今天把報告寫完了」）。
4. 看：說到那句時眼睛有沒有換、換的時間點早晚、說完有沒有回到「聽」的表情。`duckd-ctl status` 的 `speech_emotions_received` 會增加；`journalctl -u duckd` 有「說話情緒：…」。
5. 也試「眼睛給我愛心」：Nous 回「好」的時候愛心應該還在（5 秒）。
6. 記下：判斷錯的句子、時間點明顯不準的情況（給調詞表與 `DUCK_EMOTION_CJK_PER_S` 用）。

已知限制：情緒判斷是關鍵詞規則，會漏判（沒列到的說法）與誤判；時間點是估計（中文每秒 4.5 字），TTS 語速不同時會早一點或晚一點換。
