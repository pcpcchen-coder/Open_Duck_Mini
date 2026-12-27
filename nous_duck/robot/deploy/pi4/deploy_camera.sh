#!/bin/bash
# 安裝鴨子端鏡頭服務到 Pi 4：nous_duck/robot/perception/duck_perception/camera_service.py → systemd 服務 duck-camera。
#
# 用法（在 repo 的 checkout 裡）：
#   bash nous_duck/robot/deploy/pi4/deploy_camera.sh [host]               # 預設 host = duck-pi4
#   bash nous_duck/robot/deploy/pi4/deploy_camera.sh --uninstall [host]   # 拿掉服務單元與程式；參數檔、模型與鎖檔目錄保留
#   bash nous_duck/robot/deploy/pi4/deploy_camera.sh --boot-on [host]     # 只把已經裝好的服務設成開機自動啟動
#   bash nous_duck/robot/deploy/pi4/deploy_camera.sh --boot-off [host]    # 取消開機自動啟動
#
# --boot-on／--boot-off **只改開機設定**：不複製檔案、不啟動、不停止、不重啟，正在跑的服務照跑。要使用者當場同意才跑。
# 設成自動啟動之後，Pi 開機時服務照 duck-camera.env 的參數起來（例如 --photo）；**鏡頭還是不會自己開**，要有人在對話裡開口。
#
# 做的事：
#   1. 複製 duck_perception 與 duck_settings（用它看隱私與鏡頭設定、回報實際在用的值）到 ~/duck/camera/。
#      和手動量測工具的 ~/duck/d-line/ 分開；兩邊共用鎖檔目錄 ~/duck/run，所以工具照樣可以向服務借鏡頭。
#   2. 檢查 ~/duck/perception-venv 裝好了、版本對（先跑過 setup_perception.sh；這裡不下載、不安裝）。
#   3. 建鎖檔目錄 ~/duck/run 與設定的回報目錄 ~/duck/settings/applied（沒有才建；沒有的話服務單元會起不來）。
#   4. systemd 單元 duck-camera：**只安裝，不 enable、不啟動**。已經在跑的服務不會重啟，要自己重啟才用新版。
#
# 服務單元預設不帶 --photo、--face、--tags、--door-view。沒有雙目校正檔也能啟動（只是不跑前方障礙）。
# 各服務各帶一份 duck_settings：設定頁與 duckd 也要更新到同一版。舊版沒有「寫壞的開關存成關」的保護。
# 設定頁有寫 camera.photo 時以設定為準，沒寫才看 --photo。
# 要加參數就寫 ~/duck/camera/duck-camera.env 的 CAMERA_ARGS（這個腳本不寫那個檔）；打開任何一個都要使用者當場同意。
#
# 不做的事：不開鏡頭、不啟動服務、不碰舵機匯流排／I2C／GPIO、不動 duckd、其他服務與 ~/duck/d-line。
#
# 驗證層級：安裝在 2026-12-26 上過 Pi；--boot-on／--boot-off 與 --uninstall 只在 Mac 上用假的 ssh 跑過
# （perception/tests/test_deploy_camera.py）。實際部署與啟動要使用者當場同意。
set -euo pipefail

MODE=deploy
case "${1:-}" in
  --uninstall) MODE=uninstall; shift ;;
  --boot-on) MODE=enable; shift ;;
  --boot-off) MODE=disable; shift ;;
  -*) echo "不認得的選項：$1（可以用 --boot-on、--boot-off、--uninstall）" >&2; exit 2 ;;
esac
HOST="${1:-duck-pi4}"
REPO="$(cd "$(dirname "$0")/../../../.." && pwd)"
ROBOT="$REPO/nous_duck/robot"
UNIT=duck-camera

if [ "$MODE" = uninstall ]; then
  ssh "$HOST" "sudo systemctl disable --now $UNIT 2>/dev/null || true; sudo rm -f /etc/systemd/system/$UNIT.service; sudo systemctl daemon-reload; rm -rf ~/duck/camera/perception/duck_perception ~/duck/camera/perception/requirements.txt ~/duck/camera/settings"
  echo "已移除 $UNIT 服務單元與程式（~/duck/camera/duck-camera.env、~/duck/camera/perception/models、~/duck/run、~/duck/perception-venv 保留）"
  exit 0
fi

if [ "$MODE" = enable ] || [ "$MODE" = disable ]; then
  ssh "$HOST" "sudo test -f /etc/systemd/system/$UNIT.service" || { echo "$HOST 上沒有 $UNIT 服務單元：先不帶選項跑一次這個腳本安裝"; exit 1; }
  ssh "$HOST" "sudo systemctl $MODE --quiet $UNIT"
  GOT="$(ssh "$HOST" "systemctl is-enabled $UNIT 2>/dev/null || true")"  # 讀回來才算數
  if [ "$GOT" != "${MODE}d" ]; then echo "沒有設成功：$UNIT 現在是 ${GOT:-讀不到}"; exit 1; fi
  if [ "$MODE" = enable ]; then echo "$UNIT 會在 Pi 開機時自動啟動。"; else echo "$UNIT 不會在 Pi 開機時自動啟動。"; fi
  echo "  現在 $(ssh "$HOST" "systemctl is-active $UNIT 2>/dev/null || true")（這次沒有啟動、停止或重啟）"
  ARGS="$(ssh "$HOST" 'grep -s "^CAMERA_ARGS=" ~/duck/camera/duck-camera.env || true')"
  echo "  額外參數：${ARGS:-沒有（拍照、看臉、找標籤都關著）}"
  exit 0
fi

echo "== 1/4 複製到 $HOST:~/duck/camera"
ssh "$HOST" 'mkdir -p ~/duck/camera/perception ~/duck/camera/settings'
R=(rsync -a --delete --exclude __pycache__)
"${R[@]}" "$ROBOT/perception/duck_perception/" "$HOST:duck/camera/perception/duck_perception/"
"${R[@]}" --exclude web "$ROBOT/settings/duck_settings/" "$HOST:duck/camera/settings/duck_settings/"
rsync -a "$ROBOT/perception/requirements.txt" "$HOST:duck/camera/perception/"

echo "== 2/4 檢查 ~/duck/perception-venv（不安裝）"
ssh "$HOST" 'set -e
  PY=~/duck/perception-venv/bin/python
  test -x $PY || { echo "沒有 ~/duck/perception-venv：先跑 setup_perception.sh"; exit 1; }
  cd ~/duck/camera/perception && $PY - <<PYEOF
import re
from importlib.metadata import PackageNotFoundError, version
bad = []
for name, want in re.findall(r"^([\w-]+)==(\S+)", open("requirements.txt", encoding="utf-8").read(), re.M):
    try:
        have = version(name)
    except PackageNotFoundError:
        have = "沒裝"
    print("  ", name, have)
    if have != want:
        bad.append(f"{name} 要 {want}，現在是 {have}")
if bad:
    raise SystemExit("perception-venv 版本不對：" + "；".join(bad))
import cv2, duck_perception.uvc  # noqa: F401
from duck_perception.camera_service import read_privacy
p = read_privacy()
print("   隱私設定：", "讀得到" if not p.problem else f"讀不到（{p.problem}），服務不會開鏡頭")
PYEOF'

echo "== 3/4 鎖檔目錄 ~/duck/run、設定回報目錄 ~/duck/settings/applied"
ssh "$HOST" 'mkdir -p ~/duck/run ~/duck/settings/applied && test -w ~/duck/run && test -w ~/duck/settings/applied && echo "   可以寫"'

echo "== 4/4 systemd 單元 ${UNIT}（只安裝：不 enable、不啟動）"
PI_USER="$(ssh "$HOST" 'id -un')"
PI_HOME="$(ssh "$HOST" 'echo $HOME')"
ssh "$HOST" "sudo tee /etc/systemd/system/$UNIT.service >/dev/null" <<EOF
[Unit]
Description=Nous Duck camera service (nous_duck/robot/perception/duck_perception/camera_service.py)
# 只排順序、不綁 duckd：duckd 不在時這個服務自己不開鏡頭，duckd 重啟也不用跟著重啟
After=duckd.service

[Service]
Type=exec
User=$PI_USER
SupplementaryGroups=video
WorkingDirectory=$PI_HOME/duck/camera/perception
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=DUCK_CAMERA_LOCK_DIR=$PI_HOME/duck/run
# 額外參數（例如 CAMERA_ARGS=--photo）放這個檔；預設沒有這個檔＝全部關著
EnvironmentFile=-$PI_HOME/duck/camera/duck-camera.env
ExecStart=$PI_HOME/duck/perception-venv/bin/python -m duck_perception.camera_service --calib $PI_HOME/duck/d-line/front_stereo_calib.json --settings-dir $PI_HOME/duck/settings \$CAMERA_ARGS
Restart=on-failure
RestartSec=5
Nice=5
# SIGTERM：程式自己關鏡頭再結束
TimeoutStopSec=5
# ---- 紅線再擋一層（ADR-0003 §6）：影像寫不進磁碟、送不出這片板子 ----
ProtectSystem=strict
# 只有這兩個目錄可寫：空的鎖檔，以及 applied/duck-camera.json（實際在用的設定；先寫暫存檔再改名，所以放行整個目錄）。
# 即時狀態寫 RuntimeDirectory（/run/duck-camera/status.json，在記憶體裡，服務停了就消失）。都沒有影像。
# /run/duckd 不列：連 duckd 的插座不需要寫入權限，列了反而會在 duckd 重啟後指到舊的目錄
ReadWritePaths=$PI_HOME/duck/run $PI_HOME/duck/settings/applied
RuntimeDirectory=duck-camera
RuntimeDirectoryMode=0700
PrivateTmp=yes
NoNewPrivileges=yes
IPAddressDeny=any
IPAddressAllow=localhost
# 當掉時不留記憶體傾印（裡面可能有畫面）
LimitCORE=0

[Install]
WantedBy=multi-user.target
EOF
ssh "$HOST" "sudo systemctl daemon-reload"
ENABLED="$(ssh "$HOST" "systemctl is-enabled $UNIT 2>/dev/null || true")"
ACTIVE="$(ssh "$HOST" "systemctl is-active $UNIT 2>/dev/null || true")"
ARGS="$(ssh "$HOST" 'grep -s "^CAMERA_ARGS=" ~/duck/camera/duck-camera.env || true')"

cat <<MSG

安裝完成。${UNIT}：開機啟動 ${ENABLED:-disabled}、現在 ${ACTIVE:-inactive}（這個腳本不 enable、不啟動、不重啟）。
  額外參數：${ARGS:-沒有（拍照、看臉、找標籤都關著）}
  啟動並看 log（要使用者當場同意）： ssh $HOST 'sudo systemctl start $UNIT && journalctl -u $UNIT -f'
  停止：                             ssh $HOST 'sudo systemctl stop $UNIT'
  開機自動啟動（要使用者當場同意）： 這個腳本加 --boot-on；取消用 --boot-off
MSG
if [ "$ACTIVE" = active ]; then echo "  ⚠ 服務正在跑舊版程式；要用新版得自己重啟（會關一次鏡頭）。"; fi
