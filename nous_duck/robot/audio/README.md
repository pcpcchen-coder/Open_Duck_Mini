# robot/audio：喇叭、本機音效、變聲、喚醒詞

狀態（2026-11-29；喚醒詞部分 2026-12-28 更新）：**喚醒服務 `duck-voice` 在 Pi 上開機常駐**（XVF3800 收音 → 本機喚醒詞 → 提示音＋送出 `wake_word`，duckd 轉成 duck-link 事件）；**聲源方向 `duck-doa` 也開機常駐**，給 duckd 轉向說話的人。喚醒詞「Hello 鴨子／Hey 鴨子」11-27 用使用者本人的聲音測過一次（門檻 1.0），12-26 改用補台灣口音寫法＋16 條搜尋路徑（預設倍數 1.0）並裝上鴨子。**鴨子上的門檻倍數目前是 1.5**：使用者說 1.0 有幾次誤喚醒，自己調高，還在測試（12-28 使用者口述，沒有量測，見[現場實測 §7](../../docs/validation/wake-word-live-2026-12-26.md)）。麥克風開機後沒有聲音時會自己重開晶片（11-29；開機時自動救回的完整流程還沒在實機上看過）。語音對話走路線 2（Pi 上的 Chromium，B 線）：對話的聲音不經過這個模組。
Pi 上的現況與怎麼照 repo 重建：[`pi4-audio-state-2026-11-29.md`](../../docs/validation/pi4-audio-state-2026-11-29.md)。
驗證層級：單元測試（216 項；Mac 上有 sherpa-onnx 時 214 過、2 項略過；2026-12-21 加導航任務的停止句）＋ Pi 4 實機：麥克風底噪與喇叭回授量測、和無螢幕 Chromium 共用麥克風、環境誤喚醒計數、喚醒服務的無聲端到端、使用者本人說喚醒詞（11-27）、麥克風卡住時重開晶片（11-29）。合成語音的喚醒數字**不是喚醒率**。
紀錄：[`voice-duck-side-2026-11-26.md`](../../docs/validation/voice-duck-side-2026-11-26.md)（喚醒服務、麥克風、Chromium 共用）、[`audio-2026-11-25.md`](../../docs/validation/audio-2026-11-25.md)（音效、變聲、喚醒引擎的運算量測）；設計：[ADR-0003](../../docs/adr/ADR-0003-mobile-terminal-wake-and-find.md)、[ADR-0010](../../docs/adr/ADR-0010-duck-voice.md)、[ADR-0017](../../docs/adr/ADR-0017-audio-playback-path-v1.md)。

## 職責

鴨子上的聲音進出：

- **出聲**：Nous 的語音（變聲後）與本機音效，都經過同一個閘門與音量上限。說什麼由 Nous 決定；鴨子不生成語言。
- **喚醒詞**：本機偵測（XVF3800 麥克風陣列，`duck-voice`）。
- **聲源方向**：XVF3800 回報的方位（`duck-doa`，只讀方位、不讀聲音）。
- 聲音只在記憶體裡串流：未喚醒的音訊不寫檔、不進 log、不外傳。

## 結構

| 路徑 | 內容 | Step |
|---|---|---|
| `duck_audio/sfx_synth.py` | 用 numpy 合成 21 個音效（規格：[`eye_expressions.md`](../../docs/eye_expressions.md) §5.3）；`--audition` 產生本機試聽檔 | D5 |
| `duck_audio/expression_sound.py` | 表情音效的播放規則（總開關、靜音、對話中、夜間、節流、冷卻；[ADR-0024](../../docs/adr/ADR-0024-expression-sounds.md)） | 2026-12-04 |
| `sounds/*.wav`、`sounds/manifest.json` | 產生的音效（**自製、原創合成**；24 kHz 單聲道，共 392 KB）。不要手改，改程式後重新產生；測試會核對與程式一致 | D5 |
| `duck_audio/mixer.py` | 喇叭的硬體音量（ALSA 混音器，`amixer -M`，照聽感換算的百分比）：設定、回讀、找控制項（優先 `PCM`）。`duck-voice` 用它套用設定頁的「喇叭音量」；`python -m duck_audio.mixer [百分比]` 手動查／設 | 2026-11-28 |
| `duck_audio/playback.py` | `DuckAudioOut`：`play_voice`（`duck_voice`，變聲）、`play_raw`／`play_sfx`（`duck_raw`）；`PlaybackGate`；`AplaySink`／`NullSink`／`WavSink` | D5 |
| `duck_audio/play.py` | 播放檢查用的命令列工具 | D5 |
| `duck_audio/voice.py` | 變聲候選：`DelayLineShifter`、`PhaseVocoderShifter`（可設共振峰） | D6 |
| `duck_audio/kws.py` | 喚醒詞：`WakeConfig`（關鍵詞由設定檔決定）、`WakeEngine`（sherpa-onnx KWS、自我觸發防護、安靜重置） | D7 |
| `duck_audio/stop_phrase.py` | 導航任務中的停止句（[ADR-0032 §4.1.2](../../docs/adr/ADR-0032-voice-go-to-attended.md)）：任務心跳、`mission_ack`（`listening`／`reason`／`degraded`）、`stop_phrase` 的規則 | 2026-12-21 |
| `config/stop_phrases.json` | 停止句清單（一律「鴨子」開頭；同一個 KWS 模型，**未校準**） | 2026-12-21 |
| `duck_audio/call_out.py`、`config/call_answers.json`、`config/call_out.json` | 叫人起床（[ADR-0035 §5～§7](../../docs/adr/ADR-0035-wake-errand-unattended.md)）：播本機句、聽回答的規則；回答的關鍵詞；音檔位置與兩級音量。**預設關、正式音檔還沒有** | 2026-12-25 |
| `config/wake_keywords.candidates.json` | 喚醒詞**候選**（量測用；使用者還沒決定） | D7 |
| `config/wake_trial.json`、`tools/wake_compare.py` | 現場比較幾種喚醒設定（同一段聲音同時給每一種聽，另記人聲段數與音量；不存音訊）。2026-12-26 在 Pi 上用過（[現場實測](../../docs/validation/wake-word-live-2026-12-26.md)），duck-voice 不讀這個設定檔。[原因調查與流程](../../docs/validation/wake-word-diagnosis-2026-12-26.md) | D7 |
| `fixtures/` | **合成語音 fixture**（MeloTTS，MIT；不是真人錄音）：變聲用的一句、喚醒詞用的 14 句、停止句 6 句與對照 2 句、叫人起床的佔位句 1 句、回答 6 句與對照 4 句、「我繼續走了」佔位句 1 句與對照 3 句 | D6、D7、2026-12-21 |
| `tools/fetch_models.py` | 下載 KWS／TTS 模型並核對 SHA-256（不進版控） | D6、D7 |
| `tools/make_speech_fixture.py` | 用 MeloTTS 產生 `fixtures/` | D6、D7 |
| `tools/make_say_fixture.sh` | 用 macOS `say -o` 產生更多合成語音到 `build/say_kws/`（**不進版控**） | D7 |
| `tools/bench_voice.py`、`tools/bench_kws.py` | Pi 上的量測 | D6、D7 |

## 怎麼跑

```bash
cd nous_duck/robot/audio
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements-dev.txt     # numpy、pytest
.venv/bin/python -m pytest tests -q                                   # Mac：263 passed, 2 skipped（2026-12-25；沒有 aplay；有 sherpa-onnx 與模型）
.venv/bin/python -m duck_audio.sfx_synth --out sounds                 # 重新產生音效
.venv/bin/python -m duck_audio.sfx_synth --audition /tmp/duck_sfx.wav  # 本機試聽：21 個串成一檔（照鴨子上的大小等級），印出每個的開始秒數
afplay /tmp/duck_sfx.wav                                               # Mac
```

喚醒詞與合成語音（選用）：

```bash
uv pip install --python .venv/bin/python -r requirements-kws.txt      # sherpa-onnx 2.0.1
.venv/bin/python tools/fetch_models.py kws-zh-en                      # 需要網路
.venv/bin/python tools/bench_kws.py --set melo
```

Pi 4（不動 `~/duck/runtime-venv`；D 線的檔案在 `~/duck/d-line/`）：

```bash
rsync -a --delete --exclude models --exclude build --exclude __pycache__ --exclude .pytest_cache --exclude .venv nous_duck/robot/audio/ duck-pi4:duck/d-line/audio/
ssh duck-pi4 bash -s -- --kws --system < nous_duck/robot/deploy/pi4/setup_audio.sh
ssh duck-pi4 'cd ~/duck/d-line/audio && ~/duck/audio-venv/bin/python -m duck_audio.play --device null --sfx all'
ssh duck-pi4 'cd ~/duck/d-line/audio && ~/duck/audio-venv/bin/python tools/bench_voice.py'
```

**第一次真的出聲**（白天、有人在場）：

```bash
ssh duck-pi4 'cd ~/duck/voice && ~/duck/audio-venv/bin/python -m duck_audio.play --device speaker --sfx listen_on --volume 0.3'
```

`--volume` 是要求的音量（0～1），會被夾到本機上限（白天 0.5）。先從 0.1 開始。喇叭的硬體音量由設定頁的「喇叭音量」決定（2026-11-29 是 60%），`duck-voice` 會套用。

## 喚醒服務 duck-voice（路線 2）

使用者 2026-11-26 的決定：語音對話由鴨子 Pi 上的 Chromium 開 Nous 頁面來做（路線 2）；喚醒詞先用「**Hello 鴨子**」與「**Hey 鴨子**」。所以這個服務只做一件事：

```text
XVF3800（共用裝置 duck_mic，ch0）─► 喚醒引擎（本機；音訊不離開這個行程）
        └─ 聽到喚醒詞 ─► 播本機提示音 listen_on（喇叭：自動找）
                      └► UDP 127.0.0.1:8793  {"v":1,"kind":"wake_word","keyword_id":"HELLO_YAZI","doa_deg":null,"t_ms":…,"mock":false}
                               └─ duckd 轉成 duck-link 的 wake_word 事件（A 線 11-27 接好）─► Nous ─► Pi 上的 Nous 頁面開始對話
Chromium 語音終端（B 線）同時讀 duck_mic、直接播到喇叭；對話期間這個服務不偵測喚醒詞
```

| 檔案 | 內容 |
|---|---|
| `duck_audio/voice_service.py` | 常駐服務。`--mode wake`（預設）＝上面這條；`--mode native`＝實驗的原生上下行通道（未採用，見下） |
| `duck_audio/chores.py` | 背景雜事：寫設定回報檔、查喇叭音量在另一條執行緒做，不擋心跳回覆與停止句 |
| `duck_audio/mission_say.py`、`config/mission_say.json` | 任務途中的短句「我繼續走了」的規則、音檔位置與音量（預設關，正式音檔還沒有） |
| `duck_audio/capture.py` | `arecord` 收音（只經管線進記憶體）；3 秒湊不滿一框就丟 `CaptureStalled`，不會無限期卡住 |
| `duck_audio/mic_health.py`、`duck_audio/xvf3800.py` | 麥克風卡住時的自動恢復：規則（純邏輯）與 XVF3800 的 USB 控制介面（`REBOOT`、版本；標準函式庫 usbfs，不需要 sudo） |
| `alsa/duck-audio.conf` | ALSA dsnoop 的共用麥克風 `duck_mic`：喚醒服務與 Chromium 同時讀 |
| `config/wake_keywords.json` | 喚醒詞清單與組合（`YAZI_EN`＝Hello 鴨子＋Hey 鴨子）；用哪一組由設定頁決定。2026-12-26 起含台灣口音寫法、16 條搜尋路徑 |
| `tools/measure_mic.py`、`tools/acoustic_wake_test.py` | 實機量測（底噪、回授、合成語音經喇叭、環境誤觸發） |
| [`../deploy/pi4/deploy_voice.sh`](../deploy/pi4/deploy_voice.sh) | 部署到 Pi、裝 systemd 服務 `duck-voice`（腳本不 enable、不啟動；Pi 上 11-27 起手動 enable，開機常駐） |

規則：

- **音訊不離開這個行程**：喚醒前後的音訊都只經過喚醒引擎，不寫檔、不進 log、不上網。送出去的只有「哪一句、什麼時候」。
- **`privacy.wake_listening` 或 `features.wake_word` 關掉時不開麥克風。**
- 叫醒一次後先不偵測：有人把對話狀態送到 `127.0.0.1:8794`（`{"v":1,"kind":"presence","state":"speaking"}`）時，非 `idle` 就不偵測；沒人送就固定 8 秒（`audio.wake_holdoff_s`）。
- systemd 單元另外限制：整個檔案系統唯讀（只有 `~/duck/settings/applied` 可寫）、網路只允許 loopback。
- 手動觸發（測事件有沒有送出）：`sudo systemctl kill -s USR1 duck-voice`。
- **表情音效**（[ADR-0024](../../docs/adr/ADR-0024-expression-sounds.md)，2026-12-04）：同一個埠 `127.0.0.1:8794` 也收 duckd 的提示
  `{"v":1,"kind":"expression_sound","sound":"quack_happy","expression":"happy","cause":"nous_express"}` 與設定頁的試聽
  `{"v":1,"kind":"sound_preview","sound":…}`（試聽播完會回 `{"kind":"sound_result","status":"played"|"refused"|"error",…}` 給送來的程式）。
  依序檢查：總開關 `features.expression_sounds`（**預設關**；試聽不看）、`audio.mute`、對話中（presence 非 idle）、夜間時段
  `audio.night_start`～`night_end` 且 `audio.expression_night_quiet`（試聽不看）、節流（間隔 4 秒、60 秒最多 6 個；試聽不看）、
  同一音效的冷卻時間（試聽不看）、喇叭正在播。音量是 `audio.expression_volume`（夾到 `audio.volume_cap_day`）乘上音效自己的等級。
  播的時候與播完 0.5 秒內不偵測喚醒詞（`listen_on` 也一樣）。**沒有在鴨子喇叭上播過**；對話中 Chromium 是否一直佔著喇叭也沒看過。
  - **提示帶 `id` 時回報結果**（2026-12-19，A 線 A2b，給控制台操控頁的手動表情，cause `local_express`）：回
    `{"v":1,"kind":"expression_sound_result","id":…,"played":true|false,"reason":…}` 給送來的程式（只回 loopback）。
    `played: true` 是第一段聲音寫進播放裝置的那一刻（不等播完），**只代表音檔交出去開始播了，不代表喇叭真的有聲音**；
    被擋下或播放失敗回 `false` 帶原因。播不播的規則沒有改。沒帶 `id` 不回（Nous 的表情、舊版 duckd）。
    驗證層級：單元測試（假的播放裝置），沒有在鴨子上跑過。
- **麥克風卡住會自己處理、照實回報**：XVF3800（韌體 2.0.6）開機後偶爾起在異常模式（收音封包間隔 125 µs，正常 500 µs；開得起來但沒有資料）。
  服務開收音前看到 125 µs、或收音 3 秒沒有資料，就送晶片自己的 `REBOOT`（只有麥克風從 USB 掉線約 2 秒，舵機驅動板與喇叭不受影響），
  最多連續 3 次；救不回來就在設定頁頂端顯示紅色的「麥克風沒有聲音」，喚醒詞相關設定不寫「已生效」，之後每 10 分鐘再試一次。
  手動查：`~/duck/audio-venv/bin/python -m duck_audio.xvf3800`（在 `~/duck/voice` 下；唯讀）；加 `--reboot` 會讓麥克風掉線再回來。
  見 [`mic-stuck-2026-11-29.md`](../../docs/validation/mic-stuck-2026-11-29.md)（**服務自己在開機後救回來的完整流程還沒在實機上看過**）。
- 設定都在「鴨子設定」：`audio.wake_keyword`、`audio.wake_sensitivity`、`audio.wake_holdoff_s`、`audio.volume`／`volume_cap_day`／`mute`（**只管本機提示音與表情音效**，管不到 Chromium 播的對話聲音）、`features.wake_word`、`features.sound_effects`、`privacy.wake_listening`；表情音效的 `features.expression_sounds`、`audio.expression_volume`、`audio.expression_night_quiet`、`audio.night_start`／`night_end`。變聲的三項標成「路線 2 不適用」。

在 Pi 上試：

```bash
bash nous_duck/robot/deploy/pi4/deploy_voice.sh
ssh duck-pi4 'sudo systemctl start duck-voice && journalctl -u duck-voice -f'
```

對鴨子說「Hello 鴨子」或「Hey 鴨子」：應該聽到往上的「嘟嘟」，log 出現「喚醒詞 HELLO_YAZI（第 n 次）」。

Chromium 語音終端要共用麥克風：啟動時設 `ALSA_CONFIG_PATH=/usr/share/alsa/alsa.conf:$HOME/duck/voice/alsa/duck-audio.conf`，加 `--alsa-input-device=duck_mic --alsa-output-device=<喇叭>`；喇叭名稱用 `python -m duck_audio.speaker` 查。

還沒做、要別的線配合的：

- **duckd（A 線）**：2026-11-27 已接上（分支 `claude/duckd-wake-relay`）——收到 `kind:"wake_word"` 發 duck-link 的 `wake_word` 事件、用最新的聲音方位補 `doa_deg`、把 presence 轉送到 `127.0.0.1:8794`。Pi 上不出力的實測通過（手動觸發）；頭部出力時的反應、頭在動時舵機聲會不會誤觸發喚醒詞**還沒測**（可能需要這個服務加「頭在動時不偵測」）。見 [`duckd-wake-relay-2026-11-27.md`](../../docs/validation/duckd-wake-relay-2026-11-27.md)。
- **Chromium 語音終端的啟動與服務化、真的連 Nous 出聲**（B 線＋使用者在場）。
- **回音消除的參考訊號**：Chromium 直接播到喇叭時，XVF3800 拿不到參考；第一版靠 Chromium 的 `echoCancellation`。

### 導航任務中的停止句（ADR-0032 §4.1，2026-12-21）

導航任務期間（duckd 的任務心跳有效時）多偵測「鴨子，停」等停止句，聽到就告訴 duckd，由 duckd 用操作者身分停車。介面是 [ADR-0032 §4.1.2](../../docs/adr/ADR-0032-voice-go-to-attended.md)（A 線提案、D 線補 `degraded`、C 線決定），規則在 `duck_audio/stop_phrase.py`。

```text
duckd ─ UDP 127.0.0.1:8794 ─► {"v":1,"kind":"mission","id":"…","active":true,"origin":"voice","ttl_s":1.0}（每 0.5 s）
duck-voice ─ UDP 127.0.0.1:8793 ─► {"v":1,"kind":"mission_ack","id":"…","listening":true,"reason":null,"degraded":null}（每收到一次回一次）
                                └► {"v":1,"kind":"stop_phrase","keyword_id":"STOP_YAZI_TING","t_ms":…,"mission_id":"…"}（聽到時）
```

- **開關和喚醒詞分開**：只在心跳有效期間偵測（`active:false` 或超過 ttl 就停），平常不聽（ADR-0007 §6.2 的情境限定）。任務期間對話中、播音效時**也照聽**。
- **同一個模型、另一組關鍵詞**（`config/stop_phrases.json`：鴨子，停／停下來／在這等／你在這等我）。不用下載新東西。門檻沿用喚醒詞的預設值，**未校準**。
- `listening`：停止句引擎最近 0.5 s 內真的吃到麥克風的聲音才算 `true`；否則照實帶原因（`disabled`、`model_not_loaded`、`no_mic`、`starting`、`error`）。設定關掉收音（`features.wake_word`、`privacy.wake_listening`）時麥克風不開，任務也不會偷開，回 `disabled`。
- **磁碟或 `amixer` 變慢時心跳照回**（2026-12-25）：寫設定回報檔（`fsync`）與每 5 秒查喇叭音量，以前在事件迴圈上做，卡多久就多久不回心跳、停止句也送不出去；現在交給背景執行緒。**代價**：同一條執行緒依序做，`amixer` 卡住時（每個指令最久 3 秒），設定頁上的麥克風警示會跟著晚幾秒；心跳裡的 `no_mic` 不受影響。只在電腦上用卡住的假磁碟與假 `amixer` 測過，Pi 的 SD 卡實際多慢**沒量**。
- `degraded: "self_playback"`：鴨子正在出聲（Nous 說話中、提示音、表情音效、剛播完的餘音）時標出「可能聽不清楚」。**ADR-0032 §4.1.1 的硬卡點沒有解決**：複誦句經 Chromium 直接播到 USB 喇叭，XVF3800 拿不到回音消除的參考，這幾秒很可能聽不到人喊停。使用者決定先接受（做法 c）：等複誦說完再叫停，複誦後保證至少 3 s 安靜才出發。
- 隱私：停止句引擎和喚醒引擎一樣，音訊只在記憶體裡經過；送出去的只有代號、時間、任務 id 與狀態，**沒有音訊、沒有辨識文字**，不寫檔、不進 trace。
- 驗證層級：單元測試（假 duckd 走真的 UDP、假麥克風、假引擎；有模型時真的引擎吃合成語音）。合成語音的數字**不是辨識率**（[紀錄](../../docs/validation/stop-phrase-synthetic-2026-12-21.md)）。
- **待實機量測**：
  - 多一份 KWS 的 CPU：Pi 4 上喚醒詞引擎約佔一顆核心 15%（[2026-11-25](../../docs/validation/audio-2026-11-25.md)），停止句是同一個模型，估計任務期間再多約 15%，**沒量**。
  - 行駛中的漏聽率（門檻：人在 1 m 內平常音量說 20 次，漏聽 ≤ 1 次）、說完到 `drive-stop` ≤ 1.0 s、複誦期間的漏聽率（另外記）、誤觸次數、低頭看路時的收音。都要使用者在場、A 線執行。

### 任務途中的短句「我繼續走了」（2026-12-25，預設關）

走到一半有人跟鴨子講話，等超過 10 秒才接著走時說一句（使用者採用的建議）。什麼時候說由 duckd 決定；這裡只管播，規則在 `duck_audio/mission_say.py`。服務要加 `--mission-say`；部署腳本沒有帶。**正式音檔還沒有**，現在開了也只會回 `clip_missing`、不出聲。

```text
duckd ─ UDP 8794 ─► {"v":1,"kind":"mission_say","id":"<任務心跳的 id>","n":1,"say":"resume"}（只送一次）
duck-voice ─ UDP 8793 ─► {"v":1,"kind":"mission_say_result","id":"…","n":1,"status":"done"|"failed","reason":null|代碼}（一次一則）
```

- **不能擋住走路**：duckd 只記錄結果，不等它。
- **不補說**：對話中、鴨子正在出別的聲音就不說，也不排隊。超過「音檔長度＋1 秒」就停掉（`playback_timeout`）。
- **馬上停**：任務結束、聽到停止句、開始對話。聽到停止句時先送給 duckd，再停自己的聲音。
- **播的時候停止句照聽**，`mission_ack` 照回 `listening: true`、`degraded: self_playback`。但這一兩秒裡有人喊停可能聽漏，漏多少**沒量**。
- 同一個 (`id`,`n`) 不重播，再收到只回上一次的結果。格式不對、不認得的 `say` 不回。
- `reason`：`disabled`、`not_active`、`conversation`、`busy`、`clip_missing`、`clip_bad`、`clip_mock`、`speaker_not_found`、`stopped`、`playback_error`、`playback_timeout`，或音量閘門的原因（例如 `hard_mute`）。`done` 不代表有人聽到。
- **音檔**：放 `sounds/mission_resume.wav`，和「起床了」一起錄。合成佔位檔一律不播：看檔名（`synthetic`、`fixture`），`sounds/` 裡的另外比對內容（`config/mock_clips.json`），改了檔名也認得。
- 驗證層級：單元測試（假喇叭、假麥克風）。合成語音直接餵引擎，沒有誤觸發停止句、喚醒詞或叫人的回答（MeloTTS 3 種速度、macOS `say` 7 個語音）；**沒有經過喇叭和麥克風**，正式音檔錄好後要再測。紀錄與要上機量的項目見 [`mission-say-synthetic-2026-12-25.md`](../../docs/validation/mission-say-synthetic-2026-12-25.md)。

### 叫人起床：播本機句、聽回答（ADR-0035，2026-12-25，預設關）

duckd 決定叫幾次、隔多久、什麼時候暫停、結果怎麼記；這裡只管「播一次」和「有沒有在聽、聽到回答」。duckd 那一半在 [`duckd/README.md`](../duckd/README.md) 的「叫人與聽回答」。

**現況（2026-12-25）：兩邊的程式都有了，但鴨子還不會去叫人。**

- **兩個開關都預設關**，部署腳本都沒有帶：這裡的 `--call-out`、duckd 的 `--errand-call`（要一起給的旗標見 duckd README）。
- **兩個都開也不會出發**：正式音檔還沒有，`call_ready` 一定回沒準備好（`clip_missing`）。合成佔位檔 duckd 也當成沒準備好。
- **只播不含名字的「起床了」**。由 Nous 說名字還沒接。
- **兩邊串接只在電腦上測過**：duckd 的契約測試跑真的 `duck-voice` 程式與 UDP，但麥克風、喇叭、關鍵詞引擎是假的。
- **沒有實機量測**：真人回答的漏聽率與誤認次數、喇叭音量夠不夠（尤其在門口叫）、喇叭被 Chromium 佔用時會怎樣、Pi 的運算量。

```text
duckd ─ UDP 8794 ─► {"v":1,"kind":"call","id":"…","active":true,"n":1,"where":"inside"|"at_door","ttl_s":1.0}（每 0.5 s）
                    {"v":1,"kind":"call_say","id":"…","n":1,"where":"inside"}
                    {"v":1,"kind":"call_ready","req":"…"}
duck-voice ─ UDP 8793 ─► {"v":1,"kind":"call_ack","id":"…","n":1,"listening":true,"reason":null,"answer":null}
                         {"v":1,"kind":"call_say_result","id":"…","n":1,"status":"started"|"done"|"failed","reason":null}
                         {"v":1,"kind":"call_ready_result","req":"…","ready":false,"reason":"clip_missing","clip_mock":false}
```

- **只在叫人心跳有效時聽**「起來了」「知道了」，其他時間回答引擎不吃任何聲音。鴨子自己出聲、剛播完 0.5 秒內、對話中也不聽。這幾秒說的回答會漏掉。
- `answer` 是 `{"keyword_id","n","t_ms"}`：聽到就馬上多送一則 `call_ack`，之後每一則都帶著，直到這張單結束。
- **`listening:false` 不能當成沒有人回答**。`reason`：`disabled`、`model_not_loaded`、`no_mic`、`starting`、`error`、`self_playback`、`conversation`。
- `call_say` 的失敗原因：`disabled`、`not_active`、`conversation`、`busy`、`stopped`、`clip_missing`、`clip_bad`、`speaker_not_found`、`playback_error`、`playback_timeout`，或音量閘門的原因（例如 `hard_mute`）。`started` 只代表第一段聲音交給了 `aplay`，**喇叭打不開時也會先回 `started`**，算不算播出來要看 `done`；`done` 也不代表有人聽到。
- 8 秒還沒播完就強制停掉，回 `playback_timeout`，不能很久以後才突然出聲。喇叭被別的程式佔用時，照 ALSA 原始碼 `aplay` 會**馬上報錯**（`Device or resource busy`），所以通常是 `playback_error`；沒有上機確認過。
- 心跳停了、`active:false`、換一張單或對話開始，正在播的馬上停。
- **對話中**的判斷和喚醒詞一樣，包含 Nous 的 `working`；duckd 叫人時以這裡回的 `conversation` 為準。
- **音檔**：正式的要用 Nous 的聲音產生，放 `sounds/call_qichuangle.wav`，**現在還沒有**，所以 `call_ready` 會回 `clip_missing`。合成佔位檔只給測試：`--call-clip fixtures/call_qichuangle_synthetic_fixture.wav`（回覆帶 `clip_mock:true`）。
- **音量**：房間內 0.35、門口 0.5（`config/call_out.json`），夾在 `audio.volume_cap_day` 以內。夜間上限沒有套用（ADR-0035 §6 的預設就是叫人時用白天上限）。上限預設是 0.5，門口已經沒有再大聲的空間。
- 隱私：音訊只在記憶體裡比對，不寫檔、不進 log、不外傳；送出去的只有代號、時間與狀態。
- 驗證層級：單元測試＋合成語音，**不是辨識率**（[紀錄](../../docs/validation/call-out-synthetic-2026-12-25.md)，含會誤認的句子）。

### 實驗：原生上下行通道（未採用）

路線 2 定案前寫的：`--mode native` 會在喚醒後把語音送到 Nous 端的 `/duck-voice`，把回話變聲後播出（`session.py`、`playback.StreamPlayer`／`RefSink`、`mock_nous.py`，介面 [duck-voice v0](../../protocol/proposals/d-duck-voice-media-channel.md)）。對模擬的 Nous 在 Pi 上跑通過，測試也還在跑，但**Nous 端沒有採用、不是鴨子現有的能力**；systemd 服務不用這個模式。留著的理由：之後若要讓對話的聲音經過變聲或鴨子的音量閘門，這是現成的起點。

## 喇叭在哪（自動找）

喇叭的 ALSA 名稱由 [`duck_audio/speaker.py`](duck_audio/speaker.py) 找，換喇叭不用改程式：環境變數 `DUCK_SPEAKER_DEVICE` 優先；否則找卡名以 `CD002` 開頭的 USB 音效卡；沒有的話用唯一一張不是麥克風（`Array`）的 USB 音效卡；分不出來就照實報錯，不亂挑。查目前的結果：

```bash
ssh duck-pi4 'cd ~/duck/voice && ~/duck/audio-venv/bin/python -m duck_audio.speaker'
```

2026-11-27 使用者換了喇叭：舊的 `e2b7:0811`（卡名 `CD002`）→ 新的 `e2b8:0811`「CD002-AUDIO」（卡名 `CD002AUDIO`），兩顆都只支援 48 kHz 雙聲道。新喇叭的硬體音量（`amixer -c CD002AUDIO`，0～147）設在 110（75%，約 −8 dB）：使用者在這個音量、軟體增益 0.5 下聽到了合成語音。

## 播放路徑（D5）

```text
Nous 的語音 ─► play_voice ─► 閘門 ─► 變聲 ─┐
本機音效   ─► play_raw／play_sfx ─► 閘門 ──┴─► 增益（≤ 本機上限）─► 限幅 ─► 48 kHz 雙聲道 S16 ─► aplay ─► plughw:CARD=CD002
                                                                      └─► 音量包絡（10 Hz）─► 說話時的動作
```

- 第一版不用 PipeWire（Pi 上沒有裝），`duck_voice`／`duck_raw` 是這個行程的兩個邏輯輸出（ADR-0017）。
- 閘門（`PlaybackGate`）：

  | 狀態 | `voice` | `sfx` | `safety` |
  |---|---|---|---|
  | 一般 | 播（≤ 白天上限 0.5） | 播 | 播（用上限音量） |
  | 夜間 | 播（≤ 夜間上限 0.15） | 不播（`night_mode`） | **預設不播**（待決；可設定） |
  | 房間禁止出聲 | 不播（`privacy_policy`） | 不播 | 播 |
  | 實體隱私開關關閉 | 不播（`privacy_switch_off`） | 不播 | 不播 |
  | 本機強制靜音 | 不播（`hard_mute`） | 不播 | 不播 |

- 音量只能收緊：`request_volume()` 超過上限就夾到上限。上限是線性增益，**沒有對著喇叭量過**。
- 被擋下回 `status:"refused"` 與原因，不開裝置、不假裝播了。`status:"played"` 只代表送到 sink，**不代表有人聽到**。
- `play_voice` 沒有設定變聲器時拒絕（`voice_changer_missing`），不會用原聲冒充鴨子的聲音。
- 現在一次處理一整段；即時語音需要的串流播放迴圈還沒寫。
- 預錄的安全提示（「我跌倒了…」等，ADR-0010 §6）**還沒做**：要先定變聲參數，並用 Nous 的聲音產生。

## 變聲（D6）與喚醒詞（D7）

量測數字、試聽檔清單、發現的問題都在[驗證紀錄](../../docs/validation/audio-2026-11-25.md) §3、§4。摘要（Pi 4）：

| 項目 | 數字 |
|---|---|
| 變聲 `delay_line` | 佔一顆核心 1.7%，演算法延遲 20 ms |
| 變聲 `phase_vocoder`（可控共振峰） | 佔一顆核心 6.4%，演算法延遲 53 ms |
| 喚醒詞（sherpa-onnx 2.0.1，zh-en-3M，1 執行緒） | 即時常駐佔一顆核心 14.7%；記憶體約 98 MB；載入 3.2 秒；關鍵詞說完到回報 0.3～0.7 秒（中位數 0.49 秒，不含麥克風與驅動緩衝） |

## 聲源方向（DOA，T4）

狀態（2026-11-26 傍晚）：**實機讀得到**（Pi 4＋頭頂的 XVF3800，`2886:001a`、`bcdDevice` 2.06）。正前方校正、角度方向、聽聲轉頭在一個房間裡由使用者目視確認過；有電視聲時的表現與能量門檻 2e5 **還沒確認**。紀錄：[`docs/validation/duckd-head-hardware-2026-11-26.md`](../../docs/validation/duckd-head-hardware-2026-11-26.md)。

實機量到、和原本假設不同的三件事：

- `DOA_VALUE` 的角度與語音旗標在聲音停後會停留 2–3 秒，不適合拿來追蹤。現在預設用語音能量（`speech_source: energy`）：自動選擇波束的能量大於 `min_speech_energy` 才算有語音。
- 頭一轉動，舵機聲就被判成語音，而且比人聲還大。能量門檻擋不掉，靠 duckd 在頭停穩 1.0 秒內丟掉方位。
- 麥克風平放在頭頂、USB 接頭朝後時，原始角度是順時針為正：`counterclockwise` 要設 `false`。

| 路徑 | 內容 |
|---|---|
| `duck_audio/doa.py` | XVF3800 經 USB 控制介面讀角度與語音旗標、環狀分群、正前方校準、只在有語音時把方位送給 duckd（UDP `127.0.0.1:8793`）；每秒送一次存活訊息 |
| `config/doa.json` | `mount`（`head`／`body`／`desk`）、`front_angle_deg`、`counterclockwise`、`speech_source`、`min_speech_energy`、`calibrated`。**校正值不進 repo**：`front_angle_deg` 是每次安裝的量測值，只留在 Pi 的 `~/duck/doa/config/doa.json`（部署不會覆蓋）。**服務帶 `--settings-dir` 時改從[鴨子設定](../settings/README.md)讀**（ADR-0019）：門檻、視窗、安裝位置、校正值都在設定頁改，約 1 秒內生效、不用重啟；設定裡的「讀取聲源方向」關掉時服務不開也不讀麥克風。這時 `doa.json` 只在設定讀不到時當備援，校正值存在 Pi 的 `~/duck/settings/calibration.json` |
| `requirements-doa.txt` | pyusb 1.3.1（Pi 上沿用 runtime-venv 的） |
| [`../deploy/pi4/setup_doa.sh`](../deploy/pi4/setup_doa.sh) | 複製到 `~/duck/doa/`、udev 規則（VID 2886 給 plugdev）、服務 `duck-doa`（腳本不 enable、不啟動；Pi 上 11-29 起手動 enable，開機常駐） |

讀法沿用使用者的 [FamilyRecorder](https://github.com/pcpcchen-coder/FamilyRecorder)（`src/family_recorder/direction.py`，commit `ff76063`）。該 repo 的 `LICENSE` 是 **MIT**（ADR-0003 寫 Apache-2.0，和 repo 裡的檔案不一致，以檔案為準）；這裡是讀過之後重寫，沒有整段複製。

- 只用 USB 控制端點：不 claim 介面、不 detach `snd-usb-audio`，**不占用收音與播放**（那是 B 線「鴨子當終端」要用的）。
- 只送方位，不讀也不存任何聲音。
- 找裝置只看 VID `2886`；PID 不是 `001a`（FamilyRecorder 驗證過的標準版）時照樣嘗試，`--probe` 會標成未驗證。

麥克風接上後（在 Mac 上下指令）：

```bash
ssh duck-pi4 'lsusb | grep -i 2886'
```

```bash
ssh duck-pi4 'cd ~/duck/doa && ~/duck/duckd-venv/bin/python -m duck_audio.doa --probe'
```

校準正前方（指令開始後 5 秒內，站在鴨子正前方約 1 m 說話）：

```bash
ssh duck-pi4 'cd ~/duck/doa && ~/duck/duckd-venv/bin/python -m duck_audio.doa --calibrate 5 --write-config --settings-dir ~/duck/settings --config ~/duck/doa/config/doa.json'
```

看即時讀值（在不同方向說話，確認左邊是正的；不對就把 `counterclockwise` 反過來。`duck-doa` 在跑時兩個程式會互相要求重試，讀值變慢）：

```bash
ssh duck-pi4 'cd ~/duck/doa && ~/duck/duckd-venv/bin/python -m duck_audio.doa --watch 20 --config ~/duck/doa/config/doa.json'
```

```bash
ssh duck-pi4 'sudo systemctl start duck-doa'
```

測試：`cd nous_duck/robot/audio && ../duckd/.venv/bin/python -m pytest tests/test_doa.py -q`（需要 duckd 的 venv 或任何有 pytest 的 Python 3.10+；不需要 pyusb）。

## 等硬體／等你

| 等什麼 | 要做 |
|---|---|
| 使用者試聽（白天） | 21 個音效的聽感與音量；變聲候選與參數（`docs/validation/media/voice-2026-11-25-*.wav`）；音量上限 |
| 使用者決定 | 喚醒詞；夜間安全提示要不要出聲；ADR-0017（不裝 PipeWire） |
| 實測 | 補寫法＋16 條路徑裝進 duck-voice 後的真人喚醒率（目前倍數 1.5，預設 1.0）與長時間誤喚醒率；有電視聲時的聲源方向；走路噪音；開機時麥克風自動救回的完整流程；左邊轉錯邊的原因（要先有[方位診斷紀錄](../../docs/proposals/d-doa-diagnostic-log.md)，提案） |
| 語音通道（B 線、AIOS） | 串流播放迴圈；用 Nous 真正的聲音重選變聲參數；可懂度（CER）檢查 |

## 第三方

| 項目 | 授權 | 怎麼用 |
|---|---|---|
| numpy 2.5.3 | BSD-3-Clause | PyPI |
| sherpa-onnx 2.0.1 | Apache-2.0 | PyPI（選用）；與 AIOS 同版本線 |
| KWS 模型 zh-en-3M（2025-12-20） | **壓縮檔裡沒有授權檔與訓練資料說明**（AIOS 已記錄） | `fetch_models.py` 下載到 `models/`，不進版控、不散布；只做本機 spike |
| KWS 模型 wenetspeech-3.3M | 模型卡 Apache-2.0；訓練資料授權有疑義 | 同上（已下載，這次沒有用來量測） |
| MeloTTS zh_en（`vits-melo-tts-zh_en`） | MIT | 只在開發機合成 fixture；模型不進版控，合成出的 wav 進版控並標示合成 |
| macOS `say` | 系統語音 | 只在本機產生量測用的檔案，**不進版控** |
| Rubber Band 3.3.0（`rubberband-cli`） | GPL-2.0-or-later | Pi 上的系統套件，只當外部指令做比較；不放進 repo、不連結。它輸出的 3 個試聽檔在 `docs/validation/media/` |
| SoX 14.4.2 | GPL-2.0-or-later／LGPL | 同上 |
| 上游 runtime 的 wav | **沒有授權** | 沒有複製、沒有使用 |
