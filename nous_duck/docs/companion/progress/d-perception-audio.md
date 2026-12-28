# D 線進度：感知與音訊

最後更新：2026-12-28（台北）。只更新下面「2026-12-28」「2026-12-26」與「2026-12-25」三節；11-26 到 12-24 的工作沒有逐項補記，看[驗證紀錄索引](../../validation/README.md)與[感知](../../../robot/perception/README.md)、[音訊](../../../robot/audio/README.md)的 README。

## 2026-12-28

**喚醒門檻倍數目前是 1.5，不是 1.0。** 使用者說 1.0 有幾次誤喚醒，自己在設定頁調高，還在測試。這是使用者口述，沒有次數也沒有量測；預設值與程式都沒有改（[紀錄 §7](../../validation/wake-word-live-2026-12-26.md)）。

## 2026-12-26

**叫鴨子打開鏡頭、問它看到什麼**：鴨子端的鏡頭服務可以在對話裡拍一張（`camera_service --photo`，預設關），另有 [ADR-0039](../../adr/ADR-0039-look-and-tell-photo.md) 與[協定提案](../../../protocol/proposals/d-photo.md)。

- 驗證層級：單元測試（合成畫面 mock、假 duckd）。沒有開過真的鏡頭。
- duckd（[#479](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/479)）與 Nous（[AIOS #192](https://github.com/pcpcchen-coder/AIOS/pull/192)）也寫好了，都預設關。
- 另外在 Mac 上把 duckd 與拍照的程式接起來手動跑過一次（同一個行程、假身體、合成畫面；沒有真的插座，也沒有 Nous）：打開、拍兩張、關掉、再開、拍不到回原因都對。這次沒有放進自動測試。
- 之後 B 線把三邊接起來測過：兩端真的行程在 Mac 上對接；鏡頭畫面、身體、青色環與看圖後端都是 mock（[紀錄](../../validation/photo-e2e-mac-2026-12-26.md)）。
- **還不能用**：沒上 Pi，沒開過真的鏡頭，真的雲端只送過一張合成圖，沒試過語音。
- 使用者決定：這種單張照片可以送給對話用的雲端模型看（ADR-0039 §3）。
- 沒量過：鏡頭是彩色還是灰階、真實照片的大小、夜間一盞燈的畫面。

| PR | 內容 | 狀態 | 驗證層級 |
|---|---|---|---|
| [#474](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/474) | 鏡頭服務的「拍一張」、ADR-0039、協定提案 | 已合併 | 單元測試（合成畫面） |
| [#475](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/475) | 協定 schema；鏡頭服務回報「可以拍照」 | 已合併 | 單元測試 |
| [#476](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/476)、[#478](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/478) | 使用者決定單張照片可以送雲端，隱私規則加窄例外 | 已合併 | 文件 |
| [#477](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/477)、[#481](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/481) | 鏡頭服務的部署腳本與服務單元（只安裝，預設全部關著）、上機檢查清單 | 已合併 | 假的 ssh（mock）；沒上 Pi |
| [#482](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/482) | 修正偶發失敗的語音服務測試 | 已合併 | 單元測試 |

## 2026-12-25

**下午第一次用真的鏡頭看充電座標籤，1.25 m 與 0.72 m 兩站都過**（兩張各 30／30）。途中發現程式把鏡頭畫面左右翻錯了，修正後已放上鴨子，用正式程式再看一次，兩站同樣各 30／30（[實機紀錄](../../validation/dock-tag-onsite-2026-12-25.md)）。
其他工作都沒有上鴨子驗證：沒有收音、沒有出聲。新功能都預設關，或還沒有程式會用到。

| PR | 內容 | 狀態 | 驗證層級 |
|---|---|---|---|
| [#424](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/424) | 寫回報檔、查喇叭音量時，不再卡住心跳回覆和停止句 | 已合併 | 單元測試（假喇叭） |
| [#432](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/432) | 任務途中等人講完話、要接著走時，說一句「我繼續走了」（預設關） | 已合併 | 單元測試（假喇叭）、合成語音 |
| [#443](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/443) | 上一項的六項審查後續：開播當下就停止聽喚醒詞、佔位音檔改名也認得、修正文件 | 已合併 | 同上 |
| [#446](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/446) | 座前對位的低頭姿勢也能找標籤；失焦時多用銳化過的畫面找一次；貼好後的靜態確認工具與步驟 | 已合併 | 合成畫面（mock）、單元測試；和 #442、#444 合起來的整段串接是模擬，沒有影像 |
| [#449](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/449)、[#452](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/452)、[#454](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/454) | 標籤靜態確認的步驟與判定、背景執行時停得下來、沒校正也能先看 | 已合併 | 單元測試；#454 的 `--no-calib` 當天在鴨子上用過 |
| [#459](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/459) | 左右方向的修正、認不到時的診斷、鴨子上跑過的腳本、實機紀錄 | 已合併 | 實機：診斷跑過，修正後的預設在兩站都認得到 |
| [#460](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/460) | 腳本收尾：第二個停止信號不打斷、失敗不說成功、頭已放鬆就不再抬起來 | 已合併 | 單元測試；單站腳本在鴨子上跑過，中途收到信號與掃描腳本的部分沒有 |
| [#461](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/461) | 用正式程式再看一次的實機紀錄 | 已合併 | 文件 |

### 還沒完成

| 事項 | 現況 | 等什麼 |
|---|---|---|
| 正式音檔「起床了」「我繼續走了」 | 還沒錄。現在只有標明佔位的合成語音，程式不會拿它當正式音檔，所以鴨子現在不會說這兩句 | 使用者通知要錄 |
| 鏡頭量測（距離、頭重複抬起的變動） | 清晰度 12-25 量過（約 0.5 像素）；其餘還沒做 | 雙目校正之後，使用者在鴨子旁邊 |
| 充電座的兩張 75 mm 標籤 | 已貼好，鏡頭認得到；尺寸與高度還沒有量到的數字 | 使用者用尺量 |
| 座前姿勢 `dock_look` | 不設定左右，頭被東張西望轉偏就停在原處，單站腳本因此中止兩次 | A 線修 duckd，之後用 `dock_look` 再看一次 |
| Pi 上的時間 | 找標籤每張 91～136 ms（12-25 實機），在 280 ms 上限內 | — |
| 雙目校正 | 還沒做。沒有它就沒有距離與角度，也不能談倒退進座 | 使用者拿棋盤格（鴨子上的感知端已含左右修正） |
| 說「我繼續走了」時的停止句 | 沒有回音消除，播的時候會漏聽多少沒量過；喇叭被佔用時的行為只從程式碼推得 | 使用者在場才能出聲 |

---

以下是 2026-11-25 的紀錄，照當時的內容保留。

2026-11-25 23:20（台北）。分支：`claude/duck-d-percept-audio-eae98e`（只有本機提交，沒有推送、沒有開 PR）。

硬體現況（2026-11-25 22:31 在 Pi 上查）：只有 USB 喇叭（`e2b7:0811 Jie Li CD002`，ALSA 卡名 `CD002`，只支援 48 kHz 雙聲道 S16）；**沒有鏡頭、沒有麥克風**。Pi 是 Debian 13、Python 3.13.5、沒有裝 PipeWire。

夜間規則的執行情況：**Mac 與鴨子的喇叭都沒有出聲**；沒有開 Mac 的鏡頭或麥克風；沒有碰舵機匯流排、I2C、GPIO；沒有重開 Pi；沒有動 `~/duck/runtime-venv`；沒有對 Nous（`127.0.0.1:8787`）發請求；AIOS 只有唯讀查閱。

## 總表

| Step | 內容 | 狀態 | 驗證層級 |
|---|---|---|---|
| D1 | 鏡頭抽象與合成影像來源 | 完成；真鏡頭來源**卡硬體**（沒有寫假驅動） | 單元測試（9 項） |
| D2 | 視覺連動頭部：人臉偵測→方位→選人→`look_at`、UDP `face` | 完成到合成資料；實機**卡硬體**（鏡頭） | 單元測試＋模擬閉迴路（28 項）；Pi 4 運算量測（合成畫面） |
| D3 | 視覺連動走路控制器 | 完成；實機**卡硬體＋等你**（鏡頭、實機走路要你在場） | 單元測試＋純運動學模擬（21 項；不是步態模擬） |
| D4 | 雙目估距 | 完成到合成資料；實機**卡硬體**（鏡頭與雙目校正） | 單元測試（10 項）＋合成雙目誤差表 |
| D5 | 喇叭輸出路徑與自製本機音效 | 完成到「送到裝置」；聽感與音量**等你**（試聽） | 單元測試（49 項）；Pi：null 裝置＋喇叭裝置靜音路徑檢查。**沒有試聽** |
| D6 | 變聲 spike | 完成（spike）；選哪個、參數多少**等你**（試聽） | 單元測試（14 項）；Pi 4 運算量測（合成語音）。**沒有試聽、沒有做可懂度檢查** |
| D7 | 喚醒詞 spike | 完成（spike）；喚醒率**卡硬體**（麥克風），喚醒詞**等你**決定 | 單元測試（14 項）；Pi 4 檔案輸入的運算量測。**喚醒率與誤喚醒率沒有量** |

測試指令與結果（2026-11-25，Mac，Python 3.13.16）：

```bash
cd nous_duck/robot/perception && .venv/bin/python -m pytest tests -q        # 67 passed
cd nous_duck/robot/audio && ../perception/.venv/bin/python -m pytest tests -q # 75 passed, 2 skipped（需要 aplay）
python -m pytest nous_duck/robot/tests -q                                    # 15 passed（既有 look_at，沒有改 look_at.py）
```

Pi 4 上：音訊 76 passed, 1 skipped（含 `aplay` 的 2 項）。`bash nous_duck/tools/check_upstream_untouched.sh` 通過。

## D1～D4（感知）

- 位置：[`robot/perception/`](../../../robot/perception/README.md)；驗證紀錄：[`perception-2026-11-25.md`](../../validation/perception-2026-11-25.md)。
- Pi 4 量到的（YuNet，合成畫面，22:42，負載 0.60，46.7→60.3 °C，沒有降頻）：

  | 輸入 | 單執行緒 | 4 執行緒 |
  |---|---:|---:|
  | 320×180 | 27 ms／張（10 Hz 佔一顆核心 28%） | 16 ms／張 |
  | 640×360 | 107 ms／張（做不到 10 Hz） | 67 ms／張（吃 3.8 顆核心） |
  | 1280×720 | 406 ms／張 | 260 ms／張 |

  雙目估距每張臉只多 1～3 ms。行程記憶體 188 MB。
- 合成資料上的結果：頭在 0.4～1.8 秒內轉到離人臉 5° 以內；走近停在 1.0～1.13 m、不衝過頭；人消失 0.5 秒後停下；雙目估距在合成畫面上誤差很小（**不代表實機**，實機誤差預估見驗證紀錄 §5）。
- 開發中修掉的問題：D3 一開始用「現在的頭角＋延遲的方位」換算，頭與身體會來回擺盪；改用拍攝當下的頭角並補償身體轉動，有回歸測試。
- 沒做的：真鏡頭來源（沒有硬體）；AprilTag、深度圖、避障（不在這次範圍）；`sound` 訊息的來源（沒有麥克風）；`look_at.py` 沒有需要改的地方，所以沒有動。
- 給 A 線：UDP 介面照約定實作（`duck_perception/link.py`，含 `decode_target` 可直接用）；`FollowController` 的介面在 README。給 C 線：`FollowController` 不看障礙與禁區，導航要包在外面。

## D5（喇叭與音效）

- 位置：[`robot/audio/`](../../../robot/audio/README.md)；驗證紀錄：[`audio-2026-11-25.md`](../../validation/audio-2026-11-25.md) §2；設計決定：[ADR-0017](../../adr/ADR-0017-audio-playback-path-v1.md)（草案：第一版直接寫 ALSA，不裝 PipeWire）。
- 21 個自製音效（numpy 合成，原始碼與 wav 都進版控，共 392 KB）。上游 runtime 的 wav 沒有使用。
- 播放路徑：`duck_voice`（變聲）與 `duck_raw` 兩個邏輯輸出、播放閘門、本機音量上限、限幅、音量包絡。
- Pi 驗證（22:51）：null 裝置播 21 個音效無錯誤；喇叭裝置在「混音器音量 0＋靜音＋送全零取樣」下寫入成功；檢查後混音器已還原（192、on）。
- 沒做的：預錄的安全提示語音（要先定變聲參數與 Nous 的聲音）；串流播放迴圈；PipeWire 虛擬裝置（ADR-0017 延後）。

## D6（變聲 spike）

- Pi 4（22:57，負載 1.42，A 線的 duckd 測試同時在跑）：`delay_line` 佔一顆核心 1.7%、延遲 20 ms；`phase_vocoder`（可控共振峰）6.4%、延遲 53 ms；每 20 ms 一塊最慢 3 ms。Rubber Band 與 SoX 以系統指令比較（整檔即時倍率 0.01～0.07）。
- 試聽檔 12 個在 `docs/validation/media/voice-2026-11-25-*.wav`（清單見驗證紀錄 §3.3）。
- 沒做的：可懂度（CER）檢查；用 Nous 真正的聲音測；小喇叭的濾波。

## D7（喚醒詞 spike）

- 安裝：`pip install sherpa-onnx==2.0.1`（aarch64 wheel，不用編譯；與 AIOS 同版本線）＋模型 zh-en-3M（下載腳本核對 SHA-256）。
- Pi 4（23:03，負載 0.93，1 執行緒）：即時常駐佔一顆核心 **14.7%**；記憶體約 **98 MB**；模型載入 3.2 秒；關鍵詞說完到引擎回報 0.30～0.71 秒（中位數 0.49 秒；不含麥克風與驅動的緩衝）。2 執行緒沒有變快但 CPU 變 5 倍，所以用 1 個。
- 發現：串流不重置時，前面有別的句子的關鍵詞容易漏（合成語音 17 句只回報 7 句）；加「安靜 0.7 秒重置」後 12～13 句。中文候選在不同合成聲音上差很多（MeloTTS 9 句只回報 1 句）。**這些都不是喚醒率。**
- XVF3800 到貨後的步驟列在驗證紀錄 §4.4。

## 需要你處理

| 事項 | 說明 | 預設（你沒決定之前） |
|---|---|---|
| **試聽音效**（白天） | 21 個音效沒有人聽過。指令在 `robot/audio/README.md`「第一次真的出聲」；也可以直接在 Mac 開 `nous_duck/robot/audio/sounds/*.wav` | 不改 |
| **試聽變聲並選參數** | 在 Mac 開 `nous_duck/docs/validation/media/voice-2026-11-25-*.wav`。建議先聽 `pv_formant112_p5`，再和 `pv_keep_formant_p5`、`delay_line_p5`、`rubberband_formant_p5` 比；告訴我哪個像鴨子又聽得懂、要不要更高或更低 | 起點：相位聲碼器、+5 半音、共振峰 ×1.12（沒有試聽，只依 ADR-0010 的目標挑） |
| **喚醒詞** | 候選：嘿鴨子、小鴨小鴨、鴨子鴨子、Hey Duck、Hello Duck（設定檔可改）。中文在這個模型上可能不好認（AIOS 的 Nous 也因此改用英文），要等麥克風到貨用真人聲音量 | 不定案；設定檔標 `candidates_for_benchmark` |
| **音量上限** | 白天 0.5、夜間 0.15（線性增益），沒有對著喇叭量過；硬體混音器目前 75% | 維持 |
| **夜間安全提示要不要出聲**（ADR-0010 待決 5） | 跌倒、電量低在夜間模式下要不要出聲 | 不出聲（可設定） |
| **ADR-0017** | 第一版不裝 PipeWire、由自己的行程直接寫 ALSA。若很快要在 Pi 上跑 AIOS 的 Chromium 頁面就要改 | 照 ADR-0017 草案 |
| **Pi 上多了系統套件** | `rubberband-cli`、`sox`（apt；變聲比較用，GPL 工具，只在 Pi 上）；不想留可以 `sudo apt remove rubberband-cli sox` | 留著 |
| **KWS 模型的授權** | zh-en-3M 的壓縮檔沒有授權檔（AIOS 已記錄同樣的問題）。目前只在本機下載做 spike，不進版控 | 產品化前要釐清或換模型 |
| 硬體 | AR0144 雙目鏡頭（D1～D4 實機）、XVF3800 麥克風陣列（D7、DOA、`sound` 訊息） | — |

## 給整合線

- 協定提案：[`protocol/proposals/d-audio-reasons-and-sound-names.md`](../../../protocol/proposals/d-audio-reasons-and-sound-names.md)（沒有改 schema）。
- 新 ADR：ADR-0017（草案）—— 需要加進 `docs/adr/README.md` 索引。
- 新驗證紀錄：`perception-2026-11-25.md`、`audio-2026-11-25.md` —— 需要加進 `docs/validation/README.md` 索引。
- `nous_duck/.gitignore` 加了 4 行（D 線的 `models/`、`build/`）。
- `robot/README.md` 的 `perception/`、`audio/` 兩列狀態可以更新（那個檔由整合線改）。
- 能力回報建議：`speaker: degraded`（路徑通、沒有試聽）、`camera`／`microphone`／`tracking_face`／`tracking_sound: unsupported`。
- Python 版本：Pi 實際是 3.13.5；numpy 2.5.x 需要 3.12 以上，所以 D 線的 venv 用 3.13（程式沒有用 3.11 之後才有的語法，但鎖定的 numpy 版本裝不進 3.11）。
