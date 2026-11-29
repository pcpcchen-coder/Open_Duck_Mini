# Pi 上聲音相關的現況盤點 — 2026-11-29 14:00

- 目的：把 Pi 上手動改過、repo 沒記到的聲音相關設定寫下來，讓 repo 能重建現在的 Pi；補上只存在對話裡的實測觀察。
- 驗證層級：**實機唯讀查詢**（`ssh duck-pi4`，14:02～14:10）。這一批沒有改 Pi 上任何檔案或服務、沒有出聲、沒有讓 USB 裝置掉線。
- 不含錄音、聲音檔或私人資料；只有設定值、服務狀態與計數。

## 1. 現在的 Pi（14:02，這次開機 10:38 起）

### 1.1 服務

| 服務 | 開機啟動 | 狀態 | 這次啟動 | 誰 enable 的、repo 有沒有記 |
|---|---|---|---|---|
| `duck-voice` | enabled | active | 10:52（PR #71 部署後重啟） | 部署腳本**不 enable**；常駐是使用者 11-27 晚上「幫我直接常駐喚醒詞」之後手動 `systemctl enable`，**repo 原本沒記**（這份補上） |
| `duck-doa` | enabled | active | 11:31 | A 線 11-29 手動 enable，記在 [`duckd-voice-follow-2026-11-29.md`](duckd-voice-follow-2026-11-29.md) |
| `duck-settings` | enabled | active | 12:05（從 v2 重新部署，已含 PR #71 的紅色警告） | [ADR-0019 §5.3](../adr/ADR-0019-duck-settings-page.md) |
| `duckd`、`duck-console`、`duck-terminal` | enabled | active | — | A、B 線的紀錄 |

兩個聲音服務的單元檔和 repo 的部署腳本產生的一樣，沒有 drop-in：

- `duck-voice`：`deploy_voice.sh` 產生（`ALSA_CONFIG_PATH`、`DUCK_MIC_DEVICE=duck_mic`、`--mode wake --settings-dir … --models-dir …`、沙箱 `ProtectSystem=strict`、只能寫 `~/duck/settings/applied`、只能連 localhost）。
- `duck-doa`：`setup_doa.sh` 產生（`--run --settings-dir ~/duck/settings --config ~/duck/doa/config/doa.json`）。

設定頁的 `/api/state` 有 `alerts` 欄位，現在是空的；`applied/duck-voice.json` 沒有 `inactive`、沒有 `alerts`。
所以 **PR #71 的紅色警告已經部署**（A 線 12:05 從 v2 重新部署設定頁時一起帶上），不用再重新部署。

### 1.2 ALSA 與喇叭

| 項目 | 現在的值 | 在哪、誰管 |
|---|---|---|
| `~/.asoundrc` | 預設輸出 `plug` → `hw:CD002AUDIO,0`；`ctl.!default` → `CD002AUDIO`（11-27 換喇叭後改的，舊檔 `~/.asoundrc.bak-cd002-20261127`） | **手動**；部署腳本都不碰它。內容見 §2 步驟 2 |
| 共用麥克風 `duck_mic` | dsnoop，16 kHz／2 聲道／S16_LE、period 320、buffer 3200 | `~/duck/voice/alsa/duck-audio.conf`，和 repo 的 [`robot/audio/alsa/duck-audio.conf`](../../robot/audio/alsa/duck-audio.conf) 相同；`deploy_voice.sh` 放的 |
| 喇叭硬體音量（CD002-AUDIO `PCM`） | `amixer -M` 60%（原始值 105／147，−8.78 dB），on | **設定頁的「喇叭音量」**（`audio.speaker_volume` = 60）；`duck-voice` 啟動與設定變更時套用並回讀（[`speaker-volume-2026-11-28.md`](speaker-volume-2026-11-28.md)）。重建時不用手動設 |
| 麥克風卡（Array）的混音器 | 播放 `PCM` 40／60（−20 dB），收音 `Headset` 60／60（0 dB） | 晶片預設值，沒人改過；REBOOT 之後也一樣 |
| `/var/lib/alsa/asound.state` | 11-28 23:00 | 系統關機時自動存（alsa-utils），不是我們的設定來源 |

`robot/audio/README.md` 裡「硬體混音器目前是 75%」是 11-25 的舊值，已改。

### 1.3 聲源方向的正前方校準

| 值 | 現在 | 存在哪 |
|---|---|---|
| `front_angle_deg` | 176.9° | **`~/duck/settings/calibration.json`**（`calibration.mic.*`，設定頁「校準」那一區，服務從這裡讀） |
| `counterclockwise` | false | 同上 |
| `mount` | head | 同上 |
| `calibrated` | true | 同上 |
| 備援 | 同一組值 | `~/duck/doa/config/doa.json`（11-26 19:00；只有設定讀不到時才用）＋備份 `doa.json.bak-20261126-pre-settings` |

校準值是這一次安裝的量測值，**不進 repo 的預設**。麥克風重新裝、轉了方向或換頭殼就要重做（§2 步驟 6）。
`duck-doa` 的 log 寫的也是這組值：`mount=head，front=176.9°，calibrated=True`。

聽聲相關的門檻在 `~/duck/settings/settings.json`：`hearing.min_speech_energy` 2e5、`hearing.min_speech_samples` 4、`hearing.window_s` 0.5、`hearing.cluster_tolerance_deg` 25、`hearing.speech_source` energy。

### 1.4 其他

- 喚醒詞模型：`~/duck/voice/models/sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20`（`fetch_models.py` 下載，不進 repo）。
- 喚醒設定：`YAZI_EN`（Hello 鴨子＋Hey 鴨子）、門檻倍數 0.7、喚醒後 8 秒不偵測、`privacy.wake_listening` 開著。
- Pi 上**沒有鏡頭**：`rpicam-hello --list-cameras` 回「No cameras available!」（`/dev/video10～12` 是 Pi 的硬體編解碼器，不是鏡頭）。
- journal 只查得到這一次開機。之前幾次開機的 log 看不到，所以 11-27、11-28 的喚醒與麥克風情況不能回頭查。

## 2. 照 repo 重建現在的 Pi（聲音部分）

前提：`setup_runtime.sh`、`deploy_duckd.sh`、`deploy_settings.sh` 已照 [`robot/deploy/pi4/README.md`](../../robot/deploy/pi4/README.md) 做完。

1. 音訊環境與喚醒詞：

   ```bash
   bash nous_duck/robot/deploy/pi4/setup_audio.sh --kws
   ```

   ```bash
   bash nous_duck/robot/deploy/pi4/deploy_voice.sh
   ```

2. `~/.asoundrc`（手動；卡名用 `cat /proc/asound/cards` 查，換喇叭就要改）：

   ```text
   pcm.!default {
       type plug
       slave.pcm "hw:CD002AUDIO,0"
   }
   ctl.!default {
       type hw
       card CD002AUDIO
   }
   ```

3. 聲源方向：

   ```bash
   bash nous_duck/robot/deploy/pi4/setup_doa.sh
   ```

4. 兩個服務都設成開機啟動（**部署腳本不會 enable**）：

   ```bash
   ssh duck-pi4 'sudo systemctl enable --now duck-voice duck-doa'
   ```

5. 喇叭音量不用手動設：在設定頁設「喇叭音量」（現在是 60），`duck-voice` 會套用。
6. 正前方校準（白天、有人在場；指令開始後 5 秒內站在鴨子正前方約 1 m 說話），值寫進 `~/duck/settings/calibration.json`：

   ```bash
   ssh duck-pi4 'cd ~/duck/doa && ~/duck/duckd-venv/bin/python -m duck_audio.doa --calibrate 5 --write-config --settings-dir ~/duck/settings --config ~/duck/doa/config/doa.json'
   ```

   之後用 `--watch 20` 確認左邊是正的；不對就在設定頁把「角度往鴨子左邊增加」反過來（步驟見 [`robot/audio/README.md`](../../robot/audio/README.md)「聲源方向」）。
7. 確認：

   ```bash
   ssh duck-pi4 'journalctl -u duck-voice -b | grep 麥克風; journalctl -u duck-doa -b | grep "DOA 開始"'
   ```

   應該看到「麥克風正常」與 `front=…°，calibrated=True`。

## 3. 只存在對話裡的觀察

### 3.1 喚醒門檻 0.7 之後

- 使用者 11-27 決定「放寬到 0.7 不再測」（[`wake-word-human-2026-11-27.md`](wake-word-human-2026-11-27.md)），之後**沒有**照那份紀錄的方法再量喚醒率或誤觸發。
- 這一次開機 10:52～14:02（約 3 小時 10 分）`duck-voice` 偵測到 11 次喚醒，**全部是 `HEY_YAZI`、0 次 `HELLO_YAZI`**（11:21～13:48，多半是 A 線的轉頭試用時段）。
  沒有錄音也沒有人逐次記「是不是真的有人叫」，所以**不知道其中有沒有誤觸發**，也不知道漏了幾次；不能當成喚醒率。
- 使用者對 0.7 的體感：這條線的對話裡沒有使用者的原話可以補。

### 3.2 麥克風 REBOOT 之後（[`mic-stuck-2026-11-29.md`](mic-stuck-2026-11-29.md)）

- 10:40 之後送晶片 REBOOT 救回來之後，到 14:02 麥克風一直正常：journal 只有 10:52 的「麥克風剛開，確認有資料中」→「麥克風正常」，沒有卡住、恢復或警告；中間有 11 次喚醒，表示一直有收到聲音。
- `duck-doa` 是 11:31 才啟動的，**早上 REBOOT 時它沒在跑**。看程式碼（`doa.py` 的 `run_forever`），它連續 40 次讀取失敗（20 Hz 約 2 秒）會重開裝置、找不到就每秒等，所以 REBOOT 之後應該在 2～5 秒內自己接回來；**這一點沒在實機上看過**。
- REBOOT 之後 Chromium 語音終端有沒有自己接回麥克風：沒看（B 線）。

### 3.3 左邊轉錯邊 3 次

A 線的紀錄（[`duckd-voice-follow-2026-11-29.md`](duckd-voice-follow-2026-11-29.md)）：±45° 左邊 8 次 5 次對，錯的 3 次方位都在右前 16°～55°。
原因可能是喇叭、反射或旁邊的聲音，但 `duck-doa` 不記錄每一筆方位，事後查不了。要查得先能記，提案見
[`docs/proposals/d-doa-diagnostic-log.md`](../proposals/d-doa-diagnostic-log.md)（只記方位角與能量，不含聲音；還沒實作）。

## 4. 這一批改的 repo 檔案

- 這份紀錄、`docs/validation/README.md` 索引（順便補上漏掉的 `mic-stuck-2026-11-29.md`）。
- `robot/audio/README.md`：狀態、喚醒服務、混音器、待辦表改成現況。
- `robot/perception/README.md`：註明 11-29 確認 Pi 上仍沒有鏡頭。
- `robot/deploy/pi4/README.md`：加「聲音（duck-voice、duck-doa）」一節，指到 §2。
- `docs/proposals/d-doa-diagnostic-log.md`：方位診斷紀錄的提案。

沒有改程式、沒有改部署腳本、沒有改 Pi。
