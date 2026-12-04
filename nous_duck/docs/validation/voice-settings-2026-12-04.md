# 驗證紀錄：用說的改設定與叫表情（鴨子這端）（2026-12-04）

- 對應：[ADR-0021](../adr/ADR-0021-voice-settings.md)
- 驗證層級：**單元測試、無頭瀏覽器對模擬服務**（duckd 用模擬身體、聲源方位服務用模擬麥克風）。**沒有實機，沒有真的語音辨識**：Nous／AIOS 端（B 線）還沒做。
- 「Nous 用語音改了一項」在無頭瀏覽器裡是用 duckd 收到 `settings_change` 時呼叫的同一個函式（`duck_settings.voice.change`，來源 `duck_link`）模擬的，不是經 duck-link 送來的。經 duck-link 的那一段由 duckd 的單元測試涵蓋。

## 1. 測試

| 範圍 | 檔案 | 結果 |
|---|---|---|
| 協定 schema（新欄位、新指令、字元規則、舊的一端相容） | `protocol/tests/test_schema.py` | 110 項通過 |
| 方向規則、說法檢查、讀寫、`duck_link` 改設定、設定頁 API | `robot/settings/tests/test_voice.py`（設定頁全部 199 項） | 通過 |
| duckd：hello、重送 hello、`settings_change`、`settings_get`、`express` | `robot/duckd/tests/test_voice_settings.py`（duckd 全部 327 項通過、3 項略過） | 通過 |
| 無頭瀏覽器（桌機 1280、手機 390） | `robot/settings/tests/web/check_settings.cjs` | 149 項通過 |

方向規則由測試核對（`test_voice.py`）：隱私只有 `off`、安全上限只有 `down`、會動或用麥克風的功能只有 `off`、量測值／規劃中／各軸上下限／選項類沒有規則；內建說法彼此、和語音動作的內建說法都不重複。

## 2. 截圖

桌機：喇叭音量（調小／調大，每次 10%，標出「上次用語音改」）

![](img/voice-settings-2026-12-04/voice-desktop-speaker-volume.png)

桌機：聽聲轉頭（語音只能關）

![](img/voice-settings-2026-12-04/voice-desktop-track-sound.png)

桌機：表情的語音辨識詞

![](img/voice-settings-2026-12-04/voice-desktop-expressions.png)

手機（390 px，沒有水平捲動）

![](img/voice-settings-2026-12-04/voice-phone-speaker-volume.png)
![](img/voice-settings-2026-12-04/voice-phone-track-sound.png)
![](img/voice-settings-2026-12-04/voice-phone-expressions.png)

## 3. 還沒驗證

- B 線接上之後，在實機上用說的改喇叭音量、叫愛心眼，看 Nous 回讀的 `confirmed`／`unconfirmed` 對不對。
- 喇叭音量的 `effective` 要靠 duck-voice 在 Pi 上回報；這次的模擬環境沒有 duck-voice，所以都是「沒在跑」。
