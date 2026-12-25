# 「我繼續走了」會不會誤觸發：合成語音（2026-12-25）

**不是辨識率，也沒有經過喇叭和麥克風。** 合成語音直接餵進引擎，只看鴨子自己說的這一句會不會被當成停止句、喚醒詞或叫人的回答。

環境：開發用的 Mac（arm64、macOS 27.3.1）、Python 3.13.16、sherpa-onnx 2.0.1、模型 `sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20`，門檻用各設定檔現在的值。**Pi 上沒跑過。**

| 聲音 | 停止句 | 喚醒詞 | 叫人的回答 |
|---|---|---|---|
| MeloTTS，一個聲音、三種速度（進版控的 `fixtures/kws/negsay_*`） | 0／3 | 0／3 | 0／3 |
| macOS `say`，7 個中文語音（Meijia、Tingting、Sinji、台灣中文的 Flo、Eddy、Sandy、Reed） | 0／7 | 0／7 | 0／7 |

- MeloTTS 那一列有測試：`tests/test_mission_say.py::test_real_engine_is_not_triggered_by_the_ducks_own_sentence`。需要本機的模型，**CI 沒有模型，會略過**。
- macOS `say` 那一列是手動跑一次，音檔不進版控，沒有測試。每句前面補 0.5 秒、後面補 1 秒靜音，每個語音各用一個新的引擎。

## 要上機量

- 正式音檔錄好後重跑上表，再從喇叭播出來測一次。
- 播這句的時候有人喊停，漏聽多少。
- 從收到要求到真的出聲要多久。播放上限是音檔長度＋1 秒（`SLACK_S`，沒量過）；Pi 上開喇叭太慢的話，句尾會被切掉，回報會是 `playback_timeout`。
