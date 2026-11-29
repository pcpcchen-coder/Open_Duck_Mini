# 對話時讓頭出力的第一次實機試用、對話中轉向說話的人（2026-11-29 上午）

- 分支：`claude/duck-voice-follow`（從 v2 `2e886b1` 開出）
- 設計：[ADR-0014 補充 §E](../adr/ADR-0014-duckd-head-direct-and-single-process.md#e-對話中轉向說話的人2026-11-29)
- 前一份：[對話時讓頭出力（11-28）](duckd-head-auto-engage-2026-11-28.md)；部署與回讀見 PR #70
- **驗證層級**：「對話時讓頭出力」＝實機（使用者在場、自己在設定頁打開，腿不動）；「轉向說話的人」＝單元測試（mock）＋部署到 Pi 後的不出力回讀，**實機還沒試到**（部署後 4 分鐘內沒有對話）。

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

## 6. 沒有驗證的

- **實機轉向說話的人**：轉得準不準、多久開始轉、有沒有被喇叭或舵機聲帶走。
- `duck-doa` 能量門檻 2e5 在有電視時的表現（11-26 起就沒驗）。
- 喚醒那一刻用 `duck-doa` 的方向轉頭（`face_yaw`）：程式早就有，但之前沒有 `duck-doa`，這次也還沒在實機看到。
- 接手那一圈的 1.4 秒卡頓是不是真的來自接手。
