# 對話時讓頭出力的第一次實機試用、對話中轉向說話的人（2026-11-29 上午）

- 分支：`claude/duck-voice-follow`（從 v2 `2e886b1` 開出）
- 設計：[ADR-0014 補充 §E](../adr/ADR-0014-duckd-head-direct-and-single-process.md#e-對話中轉向說話的人2026-11-29)
- 前一份：[對話時讓頭出力（11-28）](duckd-head-auto-engage-2026-11-28.md)；部署與回讀見 PR #70
- **驗證層級**：「對話時讓頭出力」與「轉向說話的人」（±15°、±30°）＝實機（使用者在場，腿不動）；±45°＝實機（右邊 22 次全對、左邊 8 次 5 次對）。

## 1. 對話時讓頭出力：實機第一次（11:21～11:30）

| 時間 | 發生什麼 | 怎麼知道 |
|---|---|---|
| 11:21 | 第一次試：喚醒詞聽到 1 次、presence `wake→thinking→listening→speaking→listening→idle`，**頭沒動** | `auto_engage.state: off`；設定紀錄 `changes.jsonl` 那時只存了喇叭音量，開關沒存到 |
| 11:22:53 | 使用者重新整理設定頁、打開並儲存 | `changes.jsonl`：`features.head_auto_engage false→true`（第 18 版）；`applied/duckd.json` 回讀 true；`auto_engage: waiting` |
| 11:23:52 | 喚醒 → **自動接手**（`presence=wake`） | log「對話時讓頭出力：已接手頭部」；engages 1、failures 0 |
| 11:23～11:28 | 對話約 4 分鐘，`listening`／`speaking`／`thinking` 輪流；在聽時 `head_roll` 0.122 rad（歪頭） | `duckd-ctl status` 每 2 秒 |
| 11:28:06 | 對話結束（idle） | |
| 11:30 前後 | 約 2 分鐘後自動放開 | releases 1、`engaged: false` |

使用者回報：「現在對話頭會動（有不錯的互動性），但是不會把頭轉向說話的人」。

當時的讀值：電壓 7.75～7.8 V（舵機匯流排）、舵機最高 30°C、CPU 66.7～67.7°C、`throttled=0x0`、`faults: []`。`tick_ms_max` 1422 ms（一次，推測是接手時開匯流排、讀 4 顆、開扭力那一圈；沒有另外量）。

## 2. 為什麼不轉向說話的人

- duckd 只在 Nous 送 `track {target: sound}` 時聽聲轉頭；`commands_by_action` 只有 `presence`（28 次），Nous 沒送過 `track`。
- `duck-doa` 沒在跑（inactive／disabled），沒有方向資料。

## 3. 改了什麼

- duckd：對話中自己轉向說話的人（ADR-0014 補充 §E），`duckd-ctl status` 多了 `voice_follow`。
- Pi：11:31 啟動 `duck-doa`（只經 USB 控制端點讀方向，不碰舵機、不讀聲音）；使用者要求後 `systemctl enable duck-doa`（開機啟動）。用的是 Pi 上既有的校正：`mount: head`、`front_angle_deg: 176.9`、`counterclockwise: false`（11-26 量的）。

## 4. 單元測試（`robot/duckd/tests/test_voice_follow.py` 9 項，全部 mock）

```bash
cd nous_duck/robot/duckd && .venv/bin/python -m pytest tests -q   # 214 通過、3 跳過，約 75 秒
```

| 測試 | 檢查 |
|---|---|
| `test_turns_to_the_voice_while_listening_without_a_track_command` | 沒有 `track`、在聽、聲音在 20° → 頭轉到 20°，歪頭還在 |
| `test_holds_direction_while_duck_thinks_or_speaks` | 說話時聲音在 −40°（喇叭）→ 頭維持 20° |
| `test_follows_a_new_speaker_on_the_next_listening_turn` | 下一輪在聽、聲音在 −25° → 轉過去 |
| `test_quiet_does_not_recenter_during_conversation` | 對話中安靜 12 秒 → 不回正 |
| `test_conversation_end_recenters_and_ignores_voices` | idle → 回正，聲音（例如電視）不理 |
| `test_switched_off_in_settings_does_not_turn` ×2 | 「聽聲轉頭」或「對話時的頭部小動作」關掉 → 不轉 |
| `test_no_source_no_turn` | `duck-doa` 停止回報 → 不轉 |
| `test_head_mounted_mic_converges_without_overshoot` | 麥克風在頭上（方位相對頭部）→ 收斂到人的方向、之後不抖 |

## 5. 部署（11:33，不出力）

部署前 `engaged: false`（頭已經自動放開）。`deploy_duckd.sh` → `systemctl start duckd` → 回讀：`connected: true`、`engaged: false`、`auto_engage: waiting`、`voice_follow.active: false`、`/dev/ttyACM0` 沒人占著。

## 6. 實機試轉向說話的人（使用者在場，站在鴨子右邊；腿不動）

| 時間 | 頭部範圍 | 在聽時轉了幾次 | 結果 |
|---|---|---|---|
| 11:48～11:50 | ±15°（`head.window_deg` 預設） | 4 次：−60°、−62°、**+41°**、−69° | 3 次往右（對）、1 次往左（錯），都轉到極限 −15°／+15°。使用者：「有看到往右轉」 |
| 11:54～11:57 | ±30°（設定改 30、重啟 duckd；左右受 ±0.5 rad 限制，實際 ±28.6°） | 9 次：右前 −20°～−64° 3 次、右後 −123°～−168° 5 次、**+42°** 1 次 | 8 次往右（對）、1 次往左（錯）；說話開始後約 1～2 秒轉到位；說話時維持面向；對話結束回正 |

- 11:55:46 第二次喚醒時，頭在喚醒當下就轉向右邊（喚醒時用 `duck-doa` 的方向轉頭，`face_yaw`）。這是第一次在實機上看到這個功能。
- 電壓 7.6～7.7 V、舵機最高 32°C、`faults: []`。
- 方位很多落在右後方（−120° 以上），可能是使用者站得偏後，或是牆面反射；沒有查。
- 偶爾轉錯邊（13 次裡 2 次），原因沒查到：`duck-doa` 不記錄每筆方位。使用者說「有轉對邊就好，這只是有趣的互動」，所以沒有改採用門檻。

之後使用者要求把角度放大到 45°（ADR-0014 補充 §E）：`HEAD_YAW_MAX` ±45°、設定頁上限 45°；12:05 部署 duckd 與設定頁，`head.window_deg` 設 45 → 回讀 `applied/duckd.json` 45、設定頁 45（上限 45）「已生效」、`engaged: false`、port 沒人占著。duckd 測試 215 通過、3 跳過；設定頁 40 通過。

| 時間 | 頭部範圍 | 在聽時轉了幾次 | 結果 |
|---|---|---|---|
| 12:55～13:01 | ±45°（`head.window_deg` 45） | 22 次（使用者在右邊）：方位 −11°～−144°，**全部往右** | 22 次都轉對邊；15 次轉到極限 −45°、7 次停在說話的人的方向（−11°～−38°）。12:55:27 喚醒接手，13:03:17 對話結束 120 秒後自動放開 |

- 來源：duckd journal「轉向說話的人：方位 …，頭 …」逐筆紀錄；這段時間 journal 沒有 WARN／ERROR。
- 放開後回讀：`engaged: false`、`auto_engage` engages 1／releases 1／failures 0、CPU 62.3°C、`throttled=0x0`。放開後匯流排沒開，**這段的電壓與舵機溫度沒有讀到**（試用時沒開監看）。
- 線材：沒有回報拉緊或卡住，但**沒有人專門檢查**。

左邊（13:46～13:49，使用者站在鴨子左邊，`duckd-ctl status` 每 2 秒監看）：

| 時間 | 方位 | 頭 | 對不對 |
|---|---|---|---|
| 13:47:00 | +46° | +45°（極限） | 對（喚醒後約 3.5 秒） |
| 13:47:18 | −16° | −16° | **錯邊** |
| 13:47:29 | +48° | +45°（極限） | 對 |
| 13:47:40 | +72° | +45°（極限） | 對 |
| 13:48:12 | +26° | +26° | 對 |
| 13:48:14 | −48° | −45°（極限） | **錯邊** |
| 13:48:26 | +24° | +24° | 對 |
| 13:48:31 | −55° | −45°（極限） | **錯邊** |

- 8 次裡 5 次往左（對）、3 次往右（錯）；錯邊的方位都在右前 16°～55°，可能是喇叭、反射或旁邊的聲音，沒查（`duck-doa` 不記錄每筆方位）。使用者：「有往左轉」。13:51:06 對話結束 120 秒後自動放開（engages 2／releases 2／failures 0）。頭從 14° 轉到 44° 約 2 秒（30°/s 上限）。
- 13:47:11 presence 中途變 `idle`，頭回正，4 秒後又進 `thinking` 轉回 38°（presence 是 Nous 送的，原因沒查）。
- 電壓 7.25～7.3 V（比上午 7.6～7.7 V 低，電池在放電）、舵機最高 32°C、`faults: []`。

到目前為止（±45°）左右合計 30 次轉頭、27 次轉對邊（右邊 22／22、左邊 5／8）。

> 更正：PR #72 合併時這段只記到 13:47:40 的前 4 次（寫成「4 次 3 次對」「26 次 25 次」）；背景監看跑完後補上 13:48 的 4 次。

## 7. 沒有驗證的

- **±45° 長時間**：轉到 −45° 時頭部線材會不會被拉到（沒有檢查機構）；右邊那段的電壓與舵機溫度沒有紀錄。
- **轉得準不準**：只知道左右邊大多對，沒有量角度誤差。
- `duck-doa` 能量門檻 2e5 在有電視時的表現（11-26 起就沒驗）。
- 喚醒那一刻用 `duck-doa` 的方向轉頭（`face_yaw`）：程式早就有，但之前沒有 `duck-doa`，這次也還沒在實機看到。
- 接手那一圈的 1.4 秒卡頓是不是真的來自接手。
