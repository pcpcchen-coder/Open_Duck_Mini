# 驗證紀錄：對話中叫鴨子做動作，為什麼不會動 — 2026-11-29

- 驗證層級：**實機、真人在場（使用者一人）**。Pi 4＋鴨子頭部（duckd 自動接手）＋ Pi 上的 Chromium 語音終端，Mac 上的 Nous 開發實例（8791，AIOS main `c15c0e8`）。只試了一通對話。
- 目的：整合線要先查清楚「模型為什麼不下動作指令」，再設計語音命令和動作的對應（設計見 [`nous_adapter/docs/voice-move-mapping-proposal.md`](../../nous_adapter/docs/voice-move-mapping-proposal.md)）。
- 隱私：這份紀錄只放三句測試指令，不放其他對話內容。

## 對話前（只讀程式與 log，鴨子沒動）

| 查什麼 | 結果 |
|---|---|
| 工具有沒有給模型 | 有。ChatGPT 方案這條路徑：語音模型（`gpt-live-1-codex`）把一句話「交辦」給文字模型（`gpt-6.1-terra`），文字模型的工具表裡有鴨子第一階段的 6 個工具（`status`、`stop`、`look`、`gesture`、`express`、`track`）。`GET /api/integrations/status`：duck `available`、`model_tools` 6 |
| 給語音模型的說明 | **完全沒有提到鴨子**（`server/realtime.ts` 的說明只有通用的整合層規則） |
| 過去的 log | 49 次交辦裡沒有一次是叫鴨子動；工具呼叫只有 `web_search` 和 `end_conversation` |
| duckd 對話前 | `commands_by_action` 只有 `presence` 1；頭沒有出力（`auto_engage` waiting） |

## 對話

使用者說「Hey 鴨子」，然後依序說「鴨子抬頭」「鴨子看左邊」「鴨子點點頭」。

| 句子 | Nous 的 log | duckd | 使用者看到的 |
|---|---|---|---|
| 鴨子抬頭 | 收到交辦 → 文字模型呼叫 `app__duck__look` → 整合層 `unconfirmed`（1588 ms） | `commands_by_action` 多了 `look` 1；頭已自動接手（接手 1、失敗 0） | 頭**回到正面，但沒有抬起來**；Nous 說它把命令送出去了 |
| 鴨子看左邊 | **沒有交辦**，沒有工具呼叫 | 沒有新的指令；「轉向說話的人」有記錄（方位 −101°、143°、−58°，頭到 ±35° 的極限） | 頭有轉過來，但使用者剛好在左邊，分不出是語音指令還是聽聲轉頭。依 log，是**聽聲轉頭** |
| 鴨子點點頭 | 沒有交辦 | 沒有 `gesture` | **Nous 不再回應**，之後說話都沒理 |

對話後 duckd：`commands_by_action` 是 `presence` 61、`look` 1；`presence_log` 最後是 `speaking` → `listening` → 約 61 秒後 `idle`（第一句回完之後，Nous 沒有再進 `thinking`／`speaking`）。

## 結論：是哪一種

整合線列的四種情況，這次三句各自不同：

1. **「抬頭」＝送到了，頭沒做對。** 工具有給、模型有選、Dispatcher 沒擋、duckd 收下了，但 Nous 讀回時頭沒有比送出前更靠近目標，所以是 `unconfirmed`。可能的原因（從程式推的，**沒有證實**）：
   - duckd 收到 `look` 會先關掉對話小動作，但 presence 狀態一變（例如 Nous 開始說話）就再打開（`core.py`「look 會把它關掉；presence 狀態改變才再打開」），對話小動作可能把 `look` 蓋掉，頭回到正面。
   - 抬頭的範圍很小：`head_pitch` 上限 0.3 rad（約 17°，`limits.py`）；工具說明也寫著「正＝抬頭」還沒在實機確認方向。
   - 模型送的角度沒有記錄（AIOS 的 log 不記參數），無法確認它送了什麼。
2. **「看左邊」「點點頭」＝根本沒到工具。** 語音模型沒有交辦這兩句。
3. **Nous 在第一次工具呼叫後就不回應了。** 原因不明。以前的對話裡，`web_search` 之後還能繼續說，所以不能直接說「工具呼叫會讓對話卡住」。要再重現一次才能查。

## 要修的（之後各自開批次）

| 誰 | 修什麼 |
|---|---|
| B 線（AIOS） | 給語音模型的說明加上「你有鴨子身體；使用者叫鴨子做動作時交辦」；整合層的 log 記鴨子指令的參數（只記角度與動作名稱）；重現並查清楚第一次工具呼叫後就不回應的問題 |
| A 線（duckd） | `look` 不要被 presence 狀態改變蓋掉（停留到 `look` 的時間結束）；在實機確認 `head_pitch` 的正負方向 |

## 沒有驗證的

- 只有一通對話、三句指令，不是穩定度的數字。
- `look` 送出的實際角度不知道。
- 「不再回應」的原因沒有查到。
