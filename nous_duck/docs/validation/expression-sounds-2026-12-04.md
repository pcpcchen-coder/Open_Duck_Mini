# 表情音效驗證紀錄（2026-12-04）

- 設計：[ADR-0024](../adr/ADR-0024-expression-sounds.md)
- 分支：`claude/expression-sounds-fe2271`（從 `v2` deaa54a 開出）
- **驗證層級：單元測試＋離線產生音檔（Mac）＋無頭瀏覽器（模擬服務）。沒有部署到 Pi、沒有在鴨子喇叭上播過、沒有人聽過鴨子上的實際音量。**

## 1. 發現：音效檔早就有了

任務原本以為「repo 裡沒有這些音效的聲音檔」。讀程式後發現 D 線 2026-11-25（D5）已經寫了 `robot/audio/duck_audio/sfx_synth.py`，
21 個 wav 與 `manifest.json` 都在 `robot/audio/sounds/`，測試會核對「檔案和程式一致」。缺的只是**接線**（沒有程式在換表情時去播）。所以這一批沒有重做音色。

## 2. 可重現

在 Mac（Python 3.13、numpy 2.5.3）重新產生一次，和版控中的 22 個檔（21 個 wav＋manifest）逐位元組比對：**全部相同**。

```bash
cd nous_duck/robot/audio
python -m duck_audio.sfx_synth --out /tmp/regen && for f in sounds/*; do cmp -s $f /tmp/regen/$(basename $f) || echo DIFF $f; done
```

本機試聽檔（照鴨子上的大小等級：小 −12 dB、中 −6 dB，間隔 0.6 秒，共約 20 秒）：

```bash
python -m duck_audio.sfx_synth --audition /tmp/duck_sfx.wav && afplay /tmp/duck_sfx.wav
```

`test_audition_file_is_reproducible_and_level_scaled`：產生兩次逐位元組相同、長度＝21 個音效＋21 段間隔、峰值＝「中」等級的 −6 dBFS × −6 dB。CI 的 `robot-audio` job 也會產生一份並上傳成 artifact（`sfx-audition`）。

## 3. 單元測試（Mac，2026-12-04）

| 模組 | 指令 | 結果 |
|---|---|---|
| `robot/audio`（numpy 2.5.3、websockets 17.4） | `python -m pytest tests -q` | 186 passed、4 skipped（沒有 aplay、sherpa-onnx） |
| `robot/duckd`（numpy 1.26.4） | `python -m pytest tests -q` | 407 passed、3 skipped（併入 v2 #148、#149 後） |
| `robot/settings`（numpy 1.26.4） | `python -m pytest tests -q` | 265 passed（併入 v2 #151 後） |
| `robot/eyes`（numpy 2.5.3；沒改，確認沒壞） | `python -m pytest tests -q` | 198 passed |

新增的測試：

- `audio/tests/test_expression_sound.py`：每一個不播的原因（關著、靜音、對話中、夜間、節流、冷卻、試聽連按、正在播、音量 0、不認得）、檢查順序、夜間時段跨午夜與讀不懂時往安靜的方向錯、社交音效的節流（4 秒、60 秒 6 個）、狀態類不受節流但有自己的冷卻、試聽略過哪些檢查（總開關關著、半夜也准，本機靜音擋得住）、試聽之間至少 1 秒且不影響 duckd 的提示；表情音效的音量覆寫與上限；試聽經 duck-voice 服務播時，音量 0.9 夾到提示音上限（預設 0.5、設成 0.2 就是 0.2，連同喇叭上的樣本峰值）、馬上再按回 `preview_gap`；duck-voice 服務：開著時播、播完 0.5 秒內不聽喚醒詞、對話中不播、預設關、試聽經 UDP 回覆結果、duckd 的提示不回覆、`aplay` 打不開時回 `error`（不假裝播了）。
- `duckd/tests/test_expression_sound_cue.py`：Nous 的 `express` 有音效才送提示；說話情緒（`until: speech_end`）、presence 換的表情、沒有音效的表情、被拒絕的 `express` 都不送；沒有 duck-voice 不出錯；`sound` 指令仍然 `unsupported`、hello `sounds: []`；提示只有代號、只送 loopback。
- `settings/tests/test_sound_preview.py`：瀏覽器試聽拿得到真的 wav（24 kHz 單聲道）與等級增益、名稱不合法就拒絕、找不到音效檔照實說；「用鴨子喇叭播」轉達 duck-voice 的回覆、沒有回覆就是 `no_reply`（不是成功）；預設值（總開關關、音量 0.3、夜間不播開）；頁面有兩顆試聽按鈕與照實的說明。

## 4. 無頭瀏覽器（設定頁＋模擬服務）

`node nous_duck/robot/settings/tests/web/check_settings.cjs`（Playwright Chromium；設定頁、模擬 duckd、模擬聲源方位服務；**沒有 duck-voice**）。新增的檢查：

- 有音效的表情（`happy`）有兩顆試聽按鈕、沒有音效的（`sleeping`）沒有，卡片寫「沒有音效」。
- 說明照實寫「表情音效現在關著」、對話中不播。
- `/api/sound?name=quack_happy` 給得出 wav。
- 沒有語音服務時按「用鴨子喇叭播」，頁面說「鴨子沒有播：…duck-voice 沒有回覆」。

結果見 §7。

## 5. 沒驗證的（要實機）

1. 鴨子喇叭上的聽感與音量（manifest 仍是 `listened: false`）；表情音效音量 0.3、等級增益、節流數字都是初值。
2. 對話中 Chromium 是否一直佔著喇叭（ADR-0024 §2.3 第 3 點是推論）。這一版對話中本來就不播，影響的是後續 1（dmix）。
3. 播完 0.5 秒的喚醒詞尾端保護夠不夠（喇叭→麥克風的殘響）。
4. Pi 的時區是不是台灣時間（夜間時段用 Pi 的本地時間）。
5. `duck-doa` 收到音效時不會讓頭轉（duckd 只在對話中用聲音方位）：程式如此，沒有實機看過。

## 6. 部署（還沒做；要使用者在場並同意）

前提：**這個分支要先包含 PR #148**（Pi 上現在跑的是它的 duckd 與設定頁）。PR #148 合併進 `v2` 後，這個分支 rebase 到 `v2` 再部署，否則會把 #148 的設定頁蓋回舊版。

建議分兩步，第一步不碰舵機：

1. 語音服務與設定頁（**不會動到舵機**）：`deploy_voice.sh` 換 `~/duck/voice`，接著 `sudo systemctl restart duck-voice`
   （重啟時喚醒詞停幾秒、麥克風重開；不會出聲）；`deploy_settings.sh --start`（設定頁斷線一兩秒）。
   做完就能在設定頁的表情卡片試聽：「試聽（這台裝置）」在手機播；「用鴨子喇叭播」**鴨子會出聲**（先把「表情音效音量」或「喇叭音量」調小）。
2. duckd（Nous 叫表情時才會送提示）：`deploy_duckd.sh` 並重啟 duckd。**重啟 duckd 會讓頭慢慢放到休息姿勢**，要使用者當場同意。
   沒做這一步時，表情音效只有試聽會響；做了之後，把「表情音效」打開，Nous 在對話外叫表情才會響。

## 7. 結果

無頭瀏覽器（Mac，Playwright 1.63.0 Chromium，2026-12-04）：**208 項 ✓、0 項 ✗**，結束碼 0（併入 v2 #151 後重跑；併入前是 193 項）。新增的 5 項：

- ✓ 表情音效：有音效的表情有兩顆試聽按鈕、沒有音效的沒有
- ✓ 表情音效：說明寫出總開關現在關著、對話中不播
- ✓ 表情音效：「用鴨子喇叭播」旁寫明不看開關、夜間也會播、本機靜音擋得住；狀態類寫明鴨子不會自己叫
- ✓ 表情音效：設定頁給得出 wav 讓瀏覽器試聽
- ✓ 表情音效：沒有語音服務時「用鴨子喇叭播」照實說沒播

這只證明頁面、按鈕與轉達路徑接得起來；瀏覽器試聽的實際聲音、鴨子喇叭上的聲音都沒有人聽過（§5）。
