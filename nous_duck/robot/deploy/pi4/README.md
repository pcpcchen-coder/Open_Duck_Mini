# Pi 4：SD 卡燒錄、首次開機與 runtime 安裝

狀態：**實機通過（第一版腳本＋`--clean`）**。設定檔已在雲端容器用映像內附的 cloud-init 與 netplan 檢查過（見 [靜態檢查紀錄](../../../docs/validation/pi4-sd-image-2026-11-22.md)）。2026-11-22 用第一版腳本在 Mac 上燒卡，Pi 4 開機連上 Wi-Fi，`check_pi4.sh --clean` 後重開機，27 項全部通過（見 [實機紀錄](../../../docs/validation/pi4-firstboot-2026-11-22.md)）。修正後的腳本（首次開機就清掉全部快取明文）還沒有燒過實機。

**Pi 現在的樣子**（哪些服務開機啟動、`config.txt` 手動加了什麼、只存在 Pi 上的校正檔、照 repo 重建的順序）：見 [Pi 現況快照 2026-11-29](pi-state-2026-11-29.md)。

## 做什麼

[`flash_sd_macos.sh`](flash_sd_macos.sh) 在 macOS 上：

1. 問家裡 Wi-Fi 名稱／密碼與 Pi 的登入密碼（只在執行時輸入，不進 repo）。
2. 建立專用 SSH 金鑰 `~/.ssh/nous_duck_pi4`，並在 `~/.ssh/config` 加入 `Host duck-pi4`。
3. 下載鎖定版本的 Raspberry Pi OS Lite 64-bit（Trixie，2026-10-06），檢查 SHA-256。
4. 列出外接磁碟，讓你選 SD 卡（拒絕內建磁碟與不像 SD 卡的容量，要輸入 `YES` 才寫）。
5. 寫入映像，再把 cloud-init 設定（`user-data`、`network-config`、`meta-data`）寫進開機分割區。

首次開機時 Pi 會：

| 項目 | 設定 |
|---|---|
| 主機名稱 | `duck-pi4`（區網用 `duck-pi4.local`） |
| 使用者 | `duck`，SSH 只收金鑰；sudo 免密碼（方便遠端開發） |
| 網路 | Wi-Fi（NetworkManager，國碼 TW）；有線 `eth0` DHCP 當備援 |
| 時區 | Asia/Taipei |
| 套件 | git、python3-venv、python3-pip、python3-dev、tmux、htop、i2c-tools |
| 清理 | 裝完後清掉開機分割區上的明文密碼，以及 cloud-init 快取裡的三份副本（`user-data.txt`、`cloud-config.txt`、`network-config.json`），並停用 cloud-init。Wi-Fi 密碼只留在 `/etc/netplan/`（600 root，連線需要） |

紀錄寫在 Pi 上的 `/var/log/nous-duck-firstboot.log`。

## 怎麼用

在 Mac 的「終端機」：

```bash
curl -fsSLO https://raw.githubusercontent.com/pcpcchen-coder/Open_Duck_Mini/v2/nous_duck/robot/deploy/pi4/flash_sd_macos.sh
```

```bash
bash flash_sd_macos.sh
```

寫入時會要 Mac 的登入密碼（`sudo dd`）。寫完 macOS 可能跳出「無法讀取此磁碟」，那是 Linux 分割區，按「忽略」即可。

SD 卡插進 Pi 4、接 5V 3A 電源，等 3–5 分鐘（會自動擴充分割區並重開一次），然後：

```bash
ssh duck-pi4
```

## 開機後檢查

連得上之後，在 Mac 上跑 [`check_pi4.sh`](check_pi4.sh)。它會 SSH 進 Pi 檢查約 30 項，產生一份 Markdown 報告：

```bash
curl -fsSLO https://raw.githubusercontent.com/pcpcchen-coder/Open_Duck_Mini/v2/nous_duck/robot/deploy/pi4/check_pi4.sh
```

```bash
bash check_pi4.sh
```

| 類別 | 檢查 |
|---|---|
| 系統 | 主機名稱、板子型號與記憶體、OS（trixie／aarch64）、根分割區有沒有自動擴充 |
| 電源 | `vcgencmd get_throttled`（電壓不足、降頻）、CPU 溫度 |
| 首次開機 | cloud-init 有沒有錯、`/var/log/nous-duck-firstboot.log` 有沒有跑完、cloud-init 是否已停用 |
| 明文 | 開機分割區、`/var/lib/cloud`、`/run/cloud-init` 還有沒有密碼（只列檔名、不印內容）；`/etc/netplan` 權限 |
| 網路 | Wi-Fi 是否連線、訊號、國碼、IPv4、mDNS、DNS 與 HTTPS、NTP、時區 |
| 帳號 | SSH 只收金鑰、sudo 免密碼、使用者群組（gpio、i2c、spi…） |
| 開發 | 套件是否裝齊、能不能建立 Python venv、有沒有失敗的 systemd 服務 |

報告存到 `~/Downloads/nous-duck-pi4/check-<時間>.md`，macOS 上會順便複製到剪貼簿，可以直接貼給 Claude 整理成驗證紀錄。報告**不含** Wi-Fi 名稱、IP、MAC 位址或密碼。

用 2026-11-22 早期版本燒錄的卡（cloud-init 快取裡還留著 `cloud-config.txt` 等副本），報告會在「cloud-init 快取明文」顯示失敗。用下面的指令清掉後重新檢查：

```bash
bash check_pi4.sh --clean
```

## 安裝上游 runtime（單板，ADR-0008）

Pi 4 取代 Pi Zero 2 W 之後（[ADR-0008](../../../docs/adr/ADR-0008-single-board-pi4.md)），上游 [Open_Duck_Mini_Runtime](https://github.com/apirrone/Open_Duck_Mini_Runtime) 也裝在 Pi 4。在 repo 的 checkout 裡執行（要用到根目錄的 `BEST_WALK_ONNX_2.onnx`）：

```bash
bash nous_duck/robot/deploy/pi4/setup_runtime.sh
```

[`setup_runtime.sh`](setup_runtime.sh) 透過 SSH 在 Pi 的 `~/duck/` 安裝：

| 項目 | 內容 |
|---|---|
| `Open_Duck_Mini_Runtime/` | 上游 runtime，鎖 commit `376de65`，不 fork、不改 |
| `runtime-venv/` | uv 裝的 **Python 3.11.18**（Trixie 的系統 Python 3.13 裝不了上游鎖的版本），套件版本全部鎖在 [`runtime-constraints.txt`](runtime-constraints.txt)，另加 `gpiod`（Blinka 在 Pi 4 需要） |
| `BEST_WALK_ONNX_2.onnx` | 步態策略，從 repo 根目錄複製並檢查 SHA-256 |
| I2C | 打開（BNO055 用），第一次打開要重開機 |
| `~/duck_config.json` | 不存在時從上游 `example_config.json` 複製，已存在就不覆蓋 |

最後會跑煙霧測試（模組匯入、Blinka 板子、步態策略推論速度、I2C 上有沒有 BNO055、有沒有 `/dev/ttyACM0`）。不會讓舵機動。只跑測試：

```bash
bash nous_duck/robot/deploy/pi4/setup_runtime.sh --check
```

用 runtime（在 Pi 上）：

```bash
source ~/duck/runtime-venv/bin/activate && cd ~/duck/Open_Duck_Mini_Runtime/scripts
```

第一次接上舵機、打開舵機電源後，先用 [`servo_scan_readonly.py`](servo_scan_readonly.py) 確認 14 顆的 ID、電壓、溫度（只讀不寫，舵機不會動）：

```bash
scp nous_duck/robot/deploy/pi4/servo_scan_readonly.py duck-pi4:duck/
```

```bash
ssh duck-pi4 '~/duck/runtime-venv/bin/python ~/duck/servo_scan_readonly.py'
```

髖舵機拔線後的拆腿版加 `--expect 30,31,32,33,40,41`：剛好這 6 顆有回應才算符合（結束碼 0）。掃描前要先停掉 duckd，頭會放下。

零點偏移可以用中文版 [`find_offsets_zh.py`](find_offsets_zh.py)（流程照上游 `find_soft_offsets.py`，提示改中文、顯示舵機 ID、可直接寫入 `~/duck_config.json` 並先備份；`--ids 23 24` 只校正指定的舵機）：

```bash
scp nous_duck/robot/deploy/pi4/find_offsets_zh.py duck-pi4:duck/
```

```bash
ssh -t duck-pi4 'cd ~/duck/Open_Duck_Mini_Runtime/scripts && ~/duck/runtime-venv/bin/python ~/duck/find_offsets_zh.py'
```

之後照上游 README 的順序：`python ../mini_bdx_runtime/mini_bdx_runtime/raw_imu.py`（IMU）→ `python check_motors.py`（舵機）→ `python find_soft_offsets.py`（零點偏移）→ `python v2_rl_walk_mujoco.py --onnx_model_path ~/duck/BEST_WALK_ONNX_2.onnx`（走路）。注意：不要在 `~/duck/Open_Duck_Mini_Runtime` 根目錄直接跑 Python，同名資料夾會蓋過已安裝的套件。

驗證紀錄：[pi4-runtime-2026-11-22.md](../../../docs/validation/pi4-runtime-2026-11-22.md)（實機）。

## 鴨子的語音終端（路線 2，開機常駐）

[`deploy_terminal_service.sh`](deploy_terminal_service.sh) 把語音終端（Pi 上的 Chromium 開 Nous 頁面 `?terminal=duck`）裝成 systemd 服務 `duck-terminal`，**enable 並立刻啟動**（使用者 2026-11-27 決定開機常駐）。先用 `setup_terminal.sh` 裝好 Chromium、用 `deploy_voice.sh` 裝好共用麥克風設定。服務用共用麥克風 `duck_mic`、自動找喇叭、自動允許麥克風權限，不開除錯埠；Mac 上的 Nous 或通道沒開時每 30 秒重試。第一次要在這個 Chromium 設定檔上按即時語音的同意，步驟見 [`voice-test.md` §7.2](../../../nous_adapter/docs/voice-test.md)。

```bash
bash nous_duck/robot/deploy/pi4/deploy_terminal_service.sh
```

Mac 那一半（Nous 開發實例與通道）用 [`tools/mac_launch_agents.sh`](../../../tools/mac_launch_agents.sh) 常駐，兩半都在跑時鴨子才叫得醒。

### 從零重建路線 2（Mac＋Pi）

照這個順序，每一步都是 repo 裡的腳本；金鑰、登入、同意都由使用者自己做。

1. **Pi**：`setup_runtime.sh`、`deploy_duckd.sh`（A 線）→ `deploy_voice.sh`（D 線，喚醒服務與共用麥克風設定 `duck-audio.conf`）→ `setup_terminal.sh`（Chromium、Xvfb、中文字型）→ `deploy_terminal_service.sh`（`duck-terminal` 服務）。`duckd`、`duck-voice` 的 enable 方式見各自的 README。
2. **Mac：AIOS 的 clone**（不要用平常在跑的 `~/AIOS`）：

   ```bash
   git clone https://github.com/pcpcchen-coder/AIOS.git ~/AIOS-duck-link
   ```

   ```bash
   cd ~/AIOS-duck-link/prototype/ambient-shell && npm ci
   ```

   2026-11-29 用的是 `main` 的 `607db1d`（含 #157、#158）。不寫 `.env`：需要的環境變數都在 LaunchAgent 裡。
3. **Mac：常駐**：`bash nous_duck/tools/mac_launch_agents.sh`（Nous 開發實例 8791＋到 Pi 的通道；設定目錄 `~/.config/nous-duck-dev`）。
4. **登入**（使用者）：開 `http://localhost:8791/` → 設定 → 即時語音 →「用 ChatGPT 方案登入」。聊天登入和即時語音登入是分開的。
5. **同意**（使用者，每個 Chromium 設定檔一次）：照 [`voice-test.md` §7.2](../../../nous_adapter/docs/voice-test.md) 第 3 步，暫時開除錯埠，在鴨子的頁面按即時語音的同意；做完拿掉除錯埠。
6. 鴨子設定頁打開「對話時讓頭出力」，頭才會在對話時動。

狀態：`--status`；移除：`--uninstall`。驗證紀錄：[duck-first-voice-call-2026-11-27.md](../../../docs/validation/duck-first-voice-call-2026-11-27.md)。

## 聲音（duck-voice、duck-doa，開機常駐）

`setup_audio.sh --kws`、`deploy_voice.sh` 裝喚醒服務 `duck-voice`，`setup_doa.sh` 裝聲源方向 `duck-doa`。**這幾個腳本都不 enable、不啟動**；Pi 上兩個服務現在是開機常駐（使用者 11-27、11-29 決定），重建時要自己 enable：

```bash
ssh duck-pi4 'sudo systemctl enable --now duck-voice duck-doa'
```

`~/.asoundrc`（預設輸出指到喇叭）是手動的；喇叭音量由設定頁決定；聲源方向的正前方校準值只在 Pi 的 `~/duck/settings/calibration.json`。完整步驟與現在的值：[pi4-audio-state-2026-11-29.md §2](../../../docs/validation/pi4-audio-state-2026-11-29.md)。

## 舵機控制台（網頁）

[`deploy_settings.sh`](deploy_settings.sh) 把[鴨子設定頁](../../settings/README.md)（[ADR-0019](../../../docs/adr/ADR-0019-duck-settings-page.md)）裝成 systemd 服務 `duck-settings`（埠 8081）。不加參數只複製檔案、**不啟動也不重啟**（服務已在跑時，執行中的仍是舊版程式）；`--start` 複製後重啟（沒在跑就啟動），不改 enable；`--enable` 再加上開機自動啟動。服務看不到硬體裝置（`PrivateDevices=true`），不會啟動或停止其他服務。2026-11-26 在 Pi 上跑過 `--start`（[紀錄 §4](../../../docs/validation/settings-2026-11-26.md)）；`--enable` 與 `--uninstall` 還沒跑過。duckd 與 duck-doa 要重新部署並重啟後才會讀這份設定：

```bash
bash nous_duck/robot/deploy/pi4/deploy_settings.sh --start
```

**和 duckd 一起部署時，先部署設定頁，再重啟 duckd。** duckd 透過 `.pth` 讀 `duck_settings` 的 schema（範圍、預設值），而且**只在啟動時讀一次**。如果先啟動 duckd 才部署設定頁，duckd 會用舊 schema 檢查新的值：新範圍允許的值會被判成超出範圍、退回預設，`duckd-ctl status` 的 `settings.problems` 會寫出來。2026-12-02 部署 #122／#126 時就是這樣：外環存了 15 px，duckd 還在用 4～7 的舊範圍，退回 7；再重啟一次 duckd 才生效（[眼睛驗證紀錄 §9](../../../docs/validation/eyes-panel-reinit-2026-11-29.md)）。順序：

```bash
bash nous_duck/robot/deploy/pi4/deploy_duckd.sh          # 會停掉 duckd（頭在出力時會放鬆：先扶著頭）
bash nous_duck/robot/deploy/pi4/deploy_settings.sh --start
ssh duck-pi4 'sudo systemctl start duckd'                # 最後才啟動 duckd，讀到新的 schema
```

**第一次裝上「duckd 讀拍照設定」的版本時**（2026-12-28 寫好，還沒做過；每一步都要使用者當場同意，頭會放下再抬起來）：

1. 記下現在實際的拍照開關（duckd 與鏡頭服務的啟動參數有沒有 `--photo`）。
2. 照上面的順序先更新設定頁，再更新並重啟 duckd；鏡頭服務同一次更新到同一版。只更新一邊的話，沒更新的那一邊還是照啟動參數。
3. 在設定頁把「對話裡拍一張」存成第 1 步記下的值，再讀回 `~/duck/settings/settings.json`，並看 `applied/duckd.json` 與 `applied/duck-camera.json` 的 `camera.photo` 都是同一個值。這一步之後 `--photo` 就不再有作用。

### 家中導航 duck-nav（2026-12-19，A 線；ADR-0028 §5 第 5 項）

[`deploy_nav.sh`](deploy_nav.sh) 把 [`navigation/duck_nav`](../../navigation/README.md) 複製到 `~/duck/nav/`，建獨立的 `~/duck/nav-venv`（numpy 鎖版本），放手動執行用的 `~/duck/nav/duck-nav`，並安裝 systemd 單元 `duck-nav`（`After=duckd.service`，**不 enable、不啟動**；第一階段用 SSH 手動跑）。

- 狀態目錄 `~/duck/nav/state`（ADR-0030：位姿檔 `pose.json`、任務鎖 `mission.lock`）同樣 0700、部署不清、不寫；控制台與導航都用 `duck` 帳號，寫得進去。
- 地圖目錄 `~/duck/nav/maps` 權限 0700，**部署不清、不寫**；真實地圖用 scp 手動放（不進 repo，[ADR-0028 §2.6](../../../docs/adr/ADR-0028-home-nav-tracks-stage1.md)）。
- 不啟動導航、不開車、不碰匯流排。導航是 duckd 本機控制介面的客戶端，開車前 duckd 要在跑（拆腿版 `--tracks`）。
- 驗證層級：只在 Mac 上做過 `bash -n`，**沒有在 Pi 上跑過**。

```bash
bash nous_duck/robot/deploy/pi4/deploy_nav.sh                 # 安裝或更新（不啟動）
bash nous_duck/robot/deploy/pi4/deploy_nav.sh --uninstall     # 拿掉單元與程式；地圖保留
```

### 鏡頭服務 duck-camera（2026-12-26，D 線）

[`deploy_camera.sh`](deploy_camera.sh) 把[鏡頭服務](../../perception/README.md)複製到 `~/duck/camera/`，並安裝 systemd 單元 `duck-camera`（**不 enable、不啟動、不重啟**）。先跑過 `setup_perception.sh`，這支腳本不安裝套件。

- **預設全部關著**：不帶 `--photo`、`--face`、`--tags`、`--door-view`。要打開就在 `~/duck/camera/duck-camera.env` 寫 `CAMERA_ARGS=--photo`（腳本不寫、不刪那個檔）。打開任何一個、啟動服務，都要使用者當場同意。
- **拍照以設定頁為準**：設定檔有寫 `camera.photo` 就用它，沒寫才看 `--photo`。服務可以寫 `~/duck/settings/applied/`（回報實際在用的值）與 `/run/duck-camera/`（即時狀態），都沒有影像。這一段只有單元測試，還沒裝到 Pi。
- **`duck_settings` 要一起更新**：設定頁、duckd、語音、鏡頭等服務各帶一份。舊版存別的項目時，不會把寫壞的開關存成「關」，可能讓它變成「沒寫」而被啟動參數打開。所以裝這一版鏡頭服務時，設定頁和 duckd 也要更新到同一版。
- **開機自動啟動**：預設不會。`--boot-on` 打開、`--boot-off` 取消，只改開機設定，不複製檔案，也不啟動、停止或重啟服務；要使用者當場同意才跑。打開後鏡頭仍不會自己開，要有人在對話裡開口。這兩個選項只在 Mac 上用假的 ssh 測過，**還沒套用到 Pi**。
  - 為什麼原本沒開：是 A 線審查部署腳本（[#477](https://github.com/pcpcchen-coder/Open_Duck_Mini/pull/477)）時要求的，**不是使用者的決定**。#477 沒有寫理由；當時這個服務還沒上過 Pi，權限與網路限制都沒驗過。這些在 2026-12-26 都驗過了，沒有查到其他不能打開的理由。
- 沒有雙目校正檔也能啟動，只是不跑前方障礙。
- 服務只能寫鎖檔目錄 `~/duck/run`，網路只允許本機，所以畫面寫不進其他地方、也送不出這片板子。**照片送到 Nous 走的是 duckd，不是這個服務。**
- 手動工具照樣放 `~/duck/d-line/`，用同一個鎖檔目錄向服務借鏡頭。
- `--face` 另外要 YuNet 模型放在 `~/duck/camera/perception/models/`；這支腳本不下載，更新與移除時也不會刪它。
- 驗證層級：在 Mac 上用假的 ssh 跑過（`robot/perception/tests/test_deploy_camera.py`）；2026-12-26 在 Pi 上安裝並啟動過（[紀錄](../../../docs/validation/photo-on-duck-2026-12-26.md)），當晚服務自己開鏡頭拍了三張。

第一次在 Pi 上啟動時要確認（2026-12-26 A 線都做過；啟動與開鏡頭都要使用者當場同意）：

- [x] 不帶任何旗標啟動，服務一直在跑，log 沒有權限錯誤，鏡頭沒有開。
- [x] **網路限制真的生效**：`IPAddressDeny`／`IPAddressAllow` 要核心支援，不支援時 systemd 只在 log 留警告、照樣啟動。除了看 log，要用同樣兩個設定實際連一次：連本機要成功，連區網的另一台要失敗。
- [x] 連得到 duckd 的插座；重啟 duckd 之後，不重啟鏡頭服務也還連得到。
- [x] 讀得到隱私設定（`~/duck/settings` 是唯讀）。
- [x] 開鏡頭時（另外同意），`video` 群組權限足夠，`~/duck/run` 的鎖檔寫得進去，手動工具借得到鏡頭。（手動工具開過一次；服務自己在步驟 8 開過兩次，都有關回去。）

```bash
bash nous_duck/robot/deploy/pi4/deploy_camera.sh
```

```bash
bash nous_duck/robot/deploy/pi4/deploy_camera.sh --boot-on
```

```bash
bash nous_duck/robot/deploy/pi4/deploy_camera.sh --uninstall
```

### 舵機控制台 duck-console

[`deploy_console.sh`](deploy_console.sh) 把 [舵機控制台](../../servo_console/README.md) 裝成 Pi 上的 systemd 服務 `duck-console`（開機自動啟動、啟動時不碰硬體）。預設不需要 token（區網內任何人都能操作）；要開 token 檢查用 `CONSOLE_REQUIRE_TOKEN=1`。

**2026-12-03 起控制台整合進設定頁**（[ADR-0019 §2.9](../../../docs/adr/ADR-0019-duck-settings-page.md)）：只開 `http://duck-pi4.local:8081/` 的「舵機控制台」分區，舊網址 8080 從區網打開會導過去。匯流排由程式交接：控制台「進入調校模式」先請 duckd 讓出（頭放到休息姿勢、放鬆），「結束調校」放開後還給 duckd；duckd 沒在跑或是舊版就不連線。所以**三個一起部署時照這個順序**（後面的依賴前面的）：

```bash
bash nous_duck/robot/deploy/pi4/deploy_settings.sh --start   # 設定頁（含 /console/ 轉發與頂端的緊急停止）
bash nous_duck/robot/deploy/pi4/deploy_duckd.sh              # duckd（含 lend_bus／reclaim_bus）；會停掉 duckd：頭在出力時先扶著
ssh duck-pi4 'sudo systemctl start duckd'
bash nous_duck/robot/deploy/pi4/deploy_console.sh            # 控制台（交接、舊網址導向）；會重啟 duck-console
CONSOLE_NAV_MAP=home.duckmap.json bash nous_duck/robot/deploy/pi4/deploy_console.sh  # 拆腿版：同時打開「家」分頁（地圖要先 scp 到 ~/duck/nav/maps/；預設關）
```

**拆腿版（履帶）的預設（2026-12-19）**：兩支腳本部署前先讀 Pi 上的 `~/duck/body_profile.json`（共用函式 [`deploy_args.sh`](deploy_args.sh)）。

| | 雙足（或沒有檔案） | 拆腿版（`{"body": "legless"}`） | 覆寫 |
|---|---|---|---|
| `deploy_duckd.sh` | 和以前一樣，不加參數 | 加 `--tracks`（duckd 驅動履帶） | `DUCKD_EXTRA_ARGS="…"`（空字串＝不加） |
| `deploy_console.sh` | 和以前一樣，不加參數 | 加 `--tracks-via-duckd`（履帶分頁經 duckd 開車，不借匯流排，開車時照常對話） | `CONSOLE_TRACKS_VIA_DUCKD=0`／`=1` |
| IMU 校正檔 | 不檢查 | 檢查 `~/duck/imu_calibration.json`：沒有就提醒（陀螺儀比例係數用 1.0），**不寫檔** | — |

**duckd 讀導航地圖的兩個開關**（預設都不加，部署腳本不會自己打開；讓 duckd 讀真實地圖要使用者同意）：

| 參數 | 打開什麼 | 車會不會動 |
|---|---|---|
| `--nav-places` | 回報地圖上的地點 ID（給 Nous 端填房間叫法） | 不會 |
| `--voice-go-to` | 用說的出發：`go_to`、`return_home` | **會自己開車** |

兩個都要和 `--nav-map`、`--nav-python` 一起給，並先跑過 `deploy_nav.sh`。`DUCKD_EXTRA_ARGS` 會**取代**預設參數，拆腿版要自己把 `--tracks` 寫回去。只開清單的寫法（沒在 Pi 上跑過）：

```bash
DUCKD_EXTRA_ARGS="--tracks --nav-places --nav-map ~/duck/nav/maps/home.duckmap.json --nav-python ~/duck/nav-venv/bin/python --nav-dir ~/duck/nav" bash nous_duck/robot/deploy/pi4/deploy_duckd.sh
```

> **還沒有航向回饋**：經 duckd 開車要等 J1（track_core 接 BNO055 航向回饋）與 duckd 持有 BNO055 那批合併後才有。
> 使用者 12-19 的決定是「移動一律參考 BNO055」，所以在那之前**不建議用它開車**；這裡只是先把預設路徑切到經 duckd。

測試（不連 Pi）：`bash nous_duck/robot/deploy/pi4/test_deploy_args.sh`（雙足不變、拆腿版預設、覆寫、不合法的值）。

跑上游腳本前，在頁面按「結束調校」或 `ssh duck-pi4 'sudo systemctl stop duck-console'`，並停掉 duckd（`sudo systemctl stop duckd`）。移除：`--uninstall`。驗證紀錄：[servo-console-2026-11-25.md](../../../docs/validation/servo-console-2026-11-25.md)。

## 常見問題

- **換電池前先關機**：Pi 和舵機共用電池時，先 `ssh duck-pi4 'sync; sudo systemctl poweroff'`，等 Pi 的綠燈不再閃才拔電池。2026-12-20 直接斷電換電池，`/etc/netplan/` 的網路設定檔被寫成 0 byte，開機後連不上 Wi-Fi，要接螢幕用 `nmcli` 重新連線（使用者自己輸入密碼）。

- **`ssh duck-pi4` 找不到主機**：先 `ping duck-pi4.local`；不行就到路由器的 DHCP 清單找 `duck-pi4` 的 IP，用 `ssh duck@<IP> -i ~/.ssh/nous_duck_pi4`。
- **Wi-Fi 沒連上**：接網路線（`eth0` 會自動 DHCP）登入後用 `nmcli` 檢查；SSID 大小寫要完全一致。只支援 WPA2-PSK（WPA2/WPA3 混合模式可以；純 WPA3 的路由器要另外設定）。
- **想重來**：重新執行腳本即可；每次會產生新的 cloud-init `instance-id`。重燒後 Pi 的主機金鑰會變，`ssh` 會警告 `REMOTE HOST IDENTIFICATION HAS CHANGED`，先執行 `ssh-keygen -R duck-pi4.local`。

## 可調整的環境變數

`PI_HOSTNAME`（預設 `duck-pi4`）、`PI_USER`（`duck`）、`WIFI_COUNTRY`（`TW`）、`TIMEZONE`（`Asia/Taipei`），例如 `PI_HOSTNAME=duck-pi4b bash flash_sd_macos.sh`。

## 電量過低時自動關機（2027-01-02）

程式部署後預設**只通知、不關機**。要真的關機，還要做下面三步，**每一步都要使用者當場同意**。都還沒在 Pi 上做過。

1. **看權限（只讀）**。燒卡腳本建立的帳號本來就是 sudo 免密碼（`check_pi4.sh` 有檢查），所以很可能不用再加設定。列出來的內容要有 `NOPASSWD: ALL` 或下一步那一行：

   ```bash
   ssh duck-pi4 'sudo -n -l'
   ```

2. **沒有權限才做**：加一條只准關機的 sudoers 設定（`duck` 換成跑 duckd 的帳號）。先寫到暫存檔，語法檢查通過才放進去：

   ```bash
   ssh duck-pi4 'echo "duck ALL=(root) NOPASSWD: /usr/bin/systemctl poweroff" > /tmp/duck-off && sudo visudo -cf /tmp/duck-off && sudo install -m 0440 -o root -g root /tmp/duck-off /etc/sudoers.d/duck-auto-off'
   ```

   移除：`sudo rm /etc/sudoers.d/duck-auto-off`。

3. **打開**：在 duckd 的啟動參數加 `--auto-off systemctl`，重啟 duckd。`DUCKD_EXTRA_ARGS` 會**取代**原本的參數，要把現在用的全部寫回去再加這一個。設定頁「電壓門檻」的「電量過低時自動關機」顯示「已生效」才算打開。

- **關機後不會自己開機**：要手動重新上電。Pi 關機後 5 V 還在，放回充電座也不會讓它開機。例外（推論，沒試過）：電池放到保護板切斷、充電後又恢復供電時，Pi 會因為重新來電而開機。
- **關機後還是會耗電**：Pi 的待機、降壓板和舵機都還接著電池，只是少很多，沒有量過。它不能取代電池保護板。
- 舵機控制台要在跑：休息時的電壓是它讀的。
- 真的關機一次的測試：沒有做過。
