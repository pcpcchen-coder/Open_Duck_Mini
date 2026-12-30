#!/bin/bash
# 部署 duckd（鴨子端常駐程式，nous_duck/robot/duckd）到 Pi 4，裝成 systemd 服務 duckd。
#
# 用法（在 repo 的 checkout 裡）：
#   bash nous_duck/robot/deploy/pi4/deploy_duckd.sh [host]              # 預設 host = duck-pi4
#   bash nous_duck/robot/deploy/pi4/deploy_duckd.sh --test [host]       # 部署後在 Pi 上跑測試（含上游步態腳本的載入測試）
#   bash nous_duck/robot/deploy/pi4/deploy_duckd.sh --uninstall [host]
#
# 前提：Pi 上已經跑過 setup_runtime.sh（~/duck/runtime-venv、~/duck/Open_Duck_Mini_Runtime、~/duck/uv-tool）。
#
# 做的事：
#   1. 複製 duckd、它重用的 servo_console、duck_eyes、duck_tracks 套件、duck-link schema 到 ~/duck/duckd/
#      （和舵機控制台的 ~/duck/console/ 分開，不動那邊）。
#   2. 建獨立的 venv ~/duck/duckd-venv，依 duckd/requirements.txt 裝 websockets、jsonschema。
#      **不動 ~/duck/runtime-venv**：pypot、numpy、onnxruntime 等用一個 .pth 把 runtime-venv 的 site-packages
#      接在後面唯讀沿用（版本就是 runtime-constraints.txt 鎖的那些）。
#   3. 安裝 systemd 服務 duckd：**不 enable、不啟動**。啟動後也**不碰硬體**，要在 Pi 上明確下
#      `~/duck/duckd/duckd-ctl engage` 才會開匯流排、讓頭部出力。
#
# 與舵機控制台（duck-console）互斥：兩個服務可以同時跑，但舵機匯流排同一時間只給一個。
# duckd 接手前會檢查 /dev/ttyACM0 有沒有被別的程式開著，有就拒絕（不搶）；控制台那邊也有同樣的檢查。
#
# 2026-12-19 拆腿版預設：Pi 上 ~/duck/body_profile.json 是 legless 時自動加 --tracks（duckd 驅動履帶），
# 並檢查 ~/duck/imu_calibration.json（只提醒、不寫）。雙足不變。要覆寫：DUCKD_EXTRA_ARGS="…"（設成空字串＝不加）。
# 注意：J1 與 duckd 持有 BNO055 那批合併前，duckd 開車沒有航向回饋（使用者 12-19：移動一律參考 BNO055）。
set -euo pipefail

MODE=deploy
case "${1:-}" in
  --uninstall) MODE=uninstall; shift ;;
  --test) MODE=test; shift ;;
esac
HOST="${1:-duck-pi4}"
REPO="$(cd "$(dirname "$0")/../../../.." && pwd)"
ROBOT="$REPO/nous_duck/robot"
UNIT=duckd

if [ "$MODE" = uninstall ]; then
  ssh "$HOST" "sudo systemctl disable --now $UNIT 2>/dev/null || true; sudo rm -f /etc/systemd/system/$UNIT.service; sudo systemctl daemon-reload"
  echo "已停止並移除 $UNIT 服務（~/duck/duckd 與 ~/duck/duckd-venv 保留；要刪請自己刪）"
  exit 0
fi

. "$(dirname "$0")/deploy_args.sh"
LEGLESS="$(pi_is_legless "$HOST")"
EXTRA="$(duckd_extra_args "$LEGLESS")"
echo "機體設定：$([ "$LEGLESS" = 1 ] && echo 拆腿版 || echo 雙足)；duckd 額外參數：${EXTRA:-（無）}$([ -n "${DUCKD_EXTRA_ARGS+set}" ] && echo "（DUCKD_EXTRA_ARGS 指定）")"

echo "== 1/3 複製到 $HOST:~/duck/duckd"
ssh "$HOST" 'test -x ~/duck/runtime-venv/bin/python && test -x ~/duck/uv-tool/bin/uv' || { echo "Pi 上沒有 ~/duck/runtime-venv 或 ~/duck/uv-tool，先跑 setup_runtime.sh"; exit 1; }
if ssh "$HOST" "systemctl is-active --quiet $UNIT"; then
  echo "duckd 服務正在跑：先停掉（頭會先慢慢放到休息姿勢再放鬆，ADR-0014 §G）"
  ssh "$HOST" "sudo systemctl stop $UNIT"
fi
ssh "$HOST" 'mkdir -p ~/duck/duckd && rm -rf ~/duck/duckd/duckd ~/duck/duckd/tests ~/duck/duckd/tools ~/duck/duckd/servo_console ~/duck/duckd/duck_eyes ~/duck/duckd/duck_tracks ~/duck/duckd/duck_projector'
TAR_OPTS=()
[ "$(uname)" = Darwin ] && TAR_OPTS=(--no-xattrs --no-mac-metadata)
copy() { COPYFILE_DISABLE=1 tar "${TAR_OPTS[@]}" -C "$1" --exclude '__pycache__' --exclude '.pytest_cache' -cf - "${@:2}" | ssh "$HOST" 'tar -C ~/duck/duckd -xf -'; }
copy "$ROBOT/duckd" duckd tests tools requirements.txt requirements-dev.txt
copy "$ROBOT/servo_console" servo_console
copy "$ROBOT/eyes" duck_eyes
copy "$ROBOT/tracks" duck_tracks  # 履帶驅動的運動學、斜坡、安全、里程（拆腿版 duckd --tracks 重用）
copy "$ROBOT/projector" duck_projector  # 地面投影；--projector 才用，另外要裝 Pillow（還沒加，ADR-0040）
scp -q "$REPO/nous_duck/protocol/schemas/duck-link.v0.schema.json" "$HOST:duck/duckd/"
ssh "$HOST" 'cat > ~/duck/duckd/duckd-ctl && chmod +x ~/duck/duckd/duckd-ctl' <<'CTL'
#!/bin/bash
# duckd 本機控制：status／engage／release／estop／clear-estop（見 python -m duckd.ctl --help）
exec "$HOME/duck/duckd-venv/bin/python" -m duckd.ctl "$@"
CTL

echo "== 2/3 venv ~/duck/duckd-venv（不動 runtime-venv）"
ssh "$HOST" 'bash -s' <<'REMOTE'
set -euo pipefail
UV="$HOME/duck/uv-tool/bin/uv"
RT_PY="$HOME/duck/runtime-venv/bin/python"
VENV="$HOME/duck/duckd-venv"
before="$("$UV" pip freeze --python "$RT_PY" | sha256sum)"
[ -x "$VENV/bin/python" ] || "$UV" venv --quiet --python "$("$RT_PY" -c 'import sys; print(sys._base_executable)')" "$VENV"
"$UV" pip install --quiet --python "$VENV/bin/python" -r "$HOME/duck/duckd/requirements.txt" pytest==9.2.0
# 眼睛實體螢幕（GC9A01，SPI0）要 spidev；只裝在 duckd-venv（Linux 才編得過，所以不放 requirements.txt）。
# gpiod 沿用 runtime-venv 的 2.6.0。
"$UV" pip install --quiet --python "$VENV/bin/python" spidev==3.6
SITE="$("$VENV/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
RT_SITE="$("$RT_PY" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
# 一行一個：duckd 的部署目錄；再把 runtime-venv 的 site-packages（含它的 editable 安裝）接在後面
printf '%s\nimport site; site.addsitedir(%s)\n' "$HOME/duck/duckd" "'$RT_SITE'" > "$SITE/nous_duck_duckd.pth"
after="$("$UV" pip freeze --python "$RT_PY" | sha256sum)"
[ "$before" = "$after" ] || { echo "runtime-venv 的套件變了，不應該發生"; exit 1; }
"$VENV/bin/python" - <<'PY'
import duckd, websockets, jsonschema, numpy, pypot, servo_console, duck_eyes, duck_tracks, mini_bdx_runtime, spidev, gpiod
print(f"   duckd {duckd.__version__}；websockets {websockets.__version__}、jsonschema {jsonschema.__version__}（duckd-venv）；"
      f"numpy {numpy.__version__}、pypot（runtime-venv，唯讀沿用）")
PY
REMOTE

echo "== 3/3 systemd 服務 $UNIT（這個腳本不 enable、不啟動；原本的開機啟動設定不改）"
PI_USER="$(ssh "$HOST" 'id -un')"
PI_HOME="$(ssh "$HOST" 'echo $HOME')"
ssh "$HOST" "sudo tee /etc/systemd/system/$UNIT.service >/dev/null" <<EOF2
[Unit]
Description=Nous Duck duckd (duck-link client, head only; nous_duck/robot/duckd)
After=network-online.target
Wants=network-online.target

[Service]
User=$PI_USER
WorkingDirectory=$PI_HOME/duck/duckd
RuntimeDirectory=duckd
RuntimeDirectoryMode=0700
# 啟動時不碰硬體：要在 Pi 上執行 ~/duck/duckd/duckd-ctl engage 才會開匯流排。
# 頭部角速度與活動範圍從鴨子設定讀（ADR-0019；預設 30°/s、±15°，是 2026-11-25 無人看顧時的規定）。
# 設定讀不到（還沒跑 deploy_settings.sh、檔案壞掉）時 duckd 自己退回 30°/s、±15°（duckd/settings_in.py）。
# 眼睛：送到兩片 GC9A01（要先在 config.txt 開 dtparam=spi=on）；打不開就只寫虛擬面板 /run/duckd/eyes.png，
# capabilities.eyes 會回報原因。15 fps：桌上實測 20 MHz 約 16 fps 是上限，留一點給控制迴圈。
ExecStart=$PI_HOME/duck/duckd-venv/bin/python -m duckd --body head --settings-dir $PI_HOME/duck/settings --ctl-socket /run/duckd/duckd.sock --eyes-hw --eyes-fps 15 --eyes-panel /run/duckd/eyes.png $EXTRA \$DUCKD_TEST_ARGS
# 結束後（含當掉、被強制砍掉）把鴨子燈的腳位拉低；沒有 --light gpio 時什麼都不碰。
# 用 drop-in 的 DUCKD_TEST_ARGS 臨時加 --light gpio 時也要關，所以兩邊的參數都帶
ExecStopPost=-$PI_HOME/duck/duckd-venv/bin/python -m duckd.light off $EXTRA \$DUCKD_TEST_ARGS
Restart=on-failure
RestartSec=3
# DUCKD_TEST_ARGS：測試腳本（duckd/tools/head_check.sh）用 drop-in 臨時加參數；平常是空的
# 結束時（含 Pi 關機）：頭慢慢放到休息姿勢、關頭部扭力、放開匯流排（ADR-0014 §G；不留著扭力沒人看管）
KillSignal=SIGTERM
TimeoutStopSec=25

[Install]
WantedBy=multi-user.target
EOF2
ssh "$HOST" "sudo systemctl daemon-reload"

if [ "$MODE" = test ]; then
  echo "== 在 Pi 上跑測試（不碰硬體；上游步態腳本用假的硬體介面載入）"
  ssh "$HOST" 'cd ~/duck/duckd && DUCK_RUNTIME_DIR=~/duck/Open_Duck_Mini_Runtime DUCK_ONNX=~/duck/BEST_WALK_ONNX_2.onnx ~/duck/duckd-venv/bin/python -m pytest tests -q -s -p no:cacheprovider'
fi

[ "$LEGLESS" = 1 ] && check_imu_calibration "$HOST"

ENABLED="$(ssh "$HOST" "systemctl is-enabled $UNIT 2>/dev/null || true")"
ACTIVE="$(ssh "$HOST" "systemctl is-active $UNIT 2>/dev/null || true")"
cat <<MSG

部署完成。服務現在：開機啟動 ${ENABLED:-unknown}、執行狀態 ${ACTIVE:-unknown}（這個腳本不改這兩項；部署時會先停掉 duckd）。
  啟動：        ssh duck-pi4 'sudo systemctl start duckd'
  接手頭部：    ssh duck-pi4 '~/duck/duckd/duckd-ctl engage'     # 先確認舵機控制台沒有連線匯流排
  看狀態：      ssh duck-pi4 '~/duck/duckd/duckd-ctl status'
  放鬆頭部：    ssh duck-pi4 '~/duck/duckd/duckd-ctl rest'       # 慢慢放到休息姿勢、關扭力、放開匯流排
  停止：        ssh duck-pi4 'sudo systemctl stop duckd'          # 停止前也會先放到休息姿勢、關扭力
  通道（Mac）： ssh -N -R 127.0.0.1:8791:127.0.0.1:8791 duck-pi4
MSG
