#!/bin/bash
# 部署「狀態小螢幕」（nous_duck/robot/status_display，ADR-0025）到 Pi 4，裝成 systemd 服務 duck-status-display。
#
# 用法（在 repo 的 checkout 裡）：
#   bash nous_duck/robot/deploy/pi4/deploy_status_display.sh [--bus N] [--driver sh1106|ssd1306] [--rotate 0|180] [host]
#        只複製檔案、建 venv、寫服務檔；**不啟動、不重啟、不改 enable**。預設 host = duck-pi4、--bus 3、--driver sh1106
#   ... --start [host]    複製後重啟（沒在跑就啟動）；不改 enable
#   ... --enable [host]   複製後重啟，並設成開機自動啟動
#   bash nous_duck/robot/deploy/pi4/deploy_status_display.sh --uninstall [host]
#
# --bus：螢幕接在哪一條 I2C（ADR-0025 §2.2）。
#   3＝接法 I（建議）：另開一條軟體 I2C，SDA GPIO 20（腳位 38）、SCL GPIO 16（腳位 36）。要先在 /boot/firmware/config.txt 加
#       dtoverlay=i2c-gpio,bus=3,i2c_gpio_sda=20,i2c_gpio_scl=16,i2c_gpio_delay_us=2
#     並重開機。**這支腳本不改 config.txt、不重開機**：要使用者同意後自己做（或請開發 agent 在使用者同意後做）。
#   1＝接法 S：和 BNO055 共用 /dev/i2c-1（不用改 config.txt；走路時螢幕不寫匯流排，但螢幕線鬆或卡住會連 IMU 一起拖垮）。
#
# 前提：先跑過 setup_runtime.sh（~/duck/uv-tool、~/duck/runtime-venv）與 deploy_settings.sh（~/duck/settings/app，讀設定用）。
#
# 做的事：
#   1. 複製 duck_status_display 到 ~/duck/status-display/app/。
#   2. 建獨立的 venv ~/duck/status-display-venv（和 duckd-venv 同一個 Python 3.11），裝 requirements.txt（鎖版本）。
#      用 .pth 接上 ~/duck/settings/app（duck_settings.reader，只用標準函式庫）。**不動 runtime-venv、duckd-venv**。
#   3. systemd 服務 duck-status-display：只開得到 /dev/i2c-N 與 /dev/vchiq，檔案系統唯讀（只能寫 ~/duck/settings/applied/），
#      低優先權（Nice=10、CPUQuota=15%）。服務停止（含當掉）後 ExecStopPost 只送一筆「關顯示」，螢幕不會留著舊畫面。
#
# 不做的事：不改 /boot、不啟用 overlay、不重開機、不碰舵機匯流排與 GPIO、不啟動或重啟其他服務、
# 不跑 i2cdetect（會對匯流排發探測；同一條上有 IMU，要先問使用者）。
set -euo pipefail

MODE=install
BUS=3
DRIVER=sh1106
ROTATE=0
ADDRESS=0x3C
while [ $# -gt 0 ]; do
  case "$1" in
    --uninstall) MODE=uninstall; shift ;;
    --start) MODE=start; shift ;;
    --enable) MODE=enable; shift ;;
    --bus) BUS="$2"; shift 2 ;;
    --driver) DRIVER="$2"; shift 2 ;;
    --rotate) ROTATE="$2"; shift 2 ;;
    --address) ADDRESS="$2"; shift 2 ;;
    -h|--help) sed -n '2,29p' "$0"; exit 0 ;;
    --*) echo "不認得的參數：$1" >&2; exit 2 ;;
    *) break ;;
  esac
done
case "$BUS" in ''|*[!0-9]*) echo "--bus 要是數字" >&2; exit 2 ;; esac
case "$DRIVER" in sh1106|ssd1306) ;; *) echo "--driver 要是 sh1106 或 ssd1306" >&2; exit 2 ;; esac
case "$ROTATE" in 0|180) ;; *) echo "--rotate 要是 0 或 180" >&2; exit 2 ;; esac
case "$ADDRESS" in 0x3C|0x3c|0x3D|0x3d) ;; *) echo "--address 要是 0x3C 或 0x3D" >&2; exit 2 ;; esac
HOST="${1:-duck-pi4}"
REPO="$(cd "$(dirname "$0")/../../../.." && pwd)"
SRC="$REPO/nous_duck/robot/status_display"
UNIT=duck-status-display

if [ "$MODE" = uninstall ]; then
  ssh "$HOST" "sudo systemctl disable --now $UNIT 2>/dev/null || true; sudo rm -f /etc/systemd/system/$UNIT.service; sudo systemctl daemon-reload"
  echo "已停止並移除 $UNIT 服務（~/duck/status-display 與 ~/duck/status-display-venv 保留；要刪請自己刪）"
  exit 0
fi

ssh "$HOST" 'test -x ~/duck/runtime-venv/bin/python && test -x ~/duck/uv-tool/bin/uv' || { echo "Pi 上沒有 ~/duck/runtime-venv 或 ~/duck/uv-tool，先跑 setup_runtime.sh"; exit 1; }
ssh "$HOST" 'test -d ~/duck/settings/app/duck_settings' || echo "注意：Pi 上沒有 ~/duck/settings/app（設定頁），服務會用內建預設值；要從設定頁調整請先跑 deploy_settings.sh"

echo "== 1/3 複製到 $HOST:~/duck/status-display/app"
ssh "$HOST" 'mkdir -p ~/duck/status-display/app && rm -rf ~/duck/status-display/app/duck_status_display'
TAR_OPTS=()
[ "$(uname)" = Darwin ] && TAR_OPTS=(--no-xattrs --no-mac-metadata)
COPYFILE_DISABLE=1 tar "${TAR_OPTS[@]}" -C "$SRC" --exclude '__pycache__' -cf - duck_status_display requirements.txt | ssh "$HOST" 'tar -C ~/duck/status-display/app -xf -'

echo "== 2/3 venv ~/duck/status-display-venv（不動 runtime-venv、duckd-venv）"
ssh "$HOST" 'bash -s' <<'REMOTE'
set -euo pipefail
UV="$HOME/duck/uv-tool/bin/uv"
RT_PY="$HOME/duck/runtime-venv/bin/python"
VENV="$HOME/duck/status-display-venv"
[ -x "$VENV/bin/python" ] || "$UV" venv --quiet --python "$("$RT_PY" -c 'import sys; print(sys._base_executable)')" "$VENV"
"$UV" pip install --quiet --python "$VENV/bin/python" -r "$HOME/duck/status-display/app/requirements.txt"
SITE="$("$VENV/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
printf '%s\n%s\n' "$HOME/duck/status-display/app" "$HOME/duck/settings/app" > "$SITE/nous_duck_status_display.pth"
"$VENV/bin/python" - <<'PY'
import duck_status_display, luma.oled, PIL, smbus2
from duck_status_display import glyphs
try:
    import duck_settings.schema as s
    sd = "讀得到設定頁的「狀態螢幕」區" if "status_display.enabled" in s.BY_KEY else "設定頁是舊版（沒有「狀態螢幕」區），用內建預設值"
except ImportError:
    sd = "找不到 duck_settings，用內建預設值"
print(f"   duck_status_display {duck_status_display.__version__}；luma.oled {luma.oled.__version__}、Pillow {PIL.__version__}、"
      f"smbus2 {smbus2.__version__}；字型 {len(glyphs.table())} 字；{sd}")
PY
id -nG | tr ' ' '\n' | grep -qx i2c || echo "   注意：$(id -un) 不在 i2c 群組，服務開不了 /dev/i2c-*（sudo usermod -aG i2c $(id -un) 後重新登入）"
REMOTE

echo "== 3/3 systemd 服務 $UNIT（I2C $BUS、$ADDRESS、$DRIVER、轉 ${ROTATE}°）"
PI_USER="$(ssh "$HOST" 'id -un')"
PI_HOME="$(ssh "$HOST" 'echo $HOME')"
ARGS="--bus $BUS --address $ADDRESS --driver $DRIVER --rotate $ROTATE --settings-dir $PI_HOME/duck/settings"
ssh "$HOST" "mkdir -p $PI_HOME/duck/settings/applied"
ssh "$HOST" "sudo tee /etc/systemd/system/$UNIT.service >/dev/null" <<EOF2
[Unit]
Description=Nous Duck status display (nous_duck/robot/status_display, ADR-0025)
After=duckd.service

[Service]
User=$PI_USER
SupplementaryGroups=i2c video
WorkingDirectory=$PI_HOME/duck/status-display
ExecStart=$PI_HOME/duck/status-display-venv/bin/python -m duck_status_display $ARGS
# 停止或當掉之後只送一筆「關顯示」：螢幕不會留著舊畫面（ADR-0025 §2.5）。螢幕沒接就安靜略過
ExecStopPost=$PI_HOME/duck/status-display-venv/bin/python -m duck_status_display $ARGS --off
Restart=always
RestartSec=5
# 只碰得到螢幕的 I2C 與 vcgencmd（讀 Pi 供電旗標）；舵機匯流排（/dev/ttyACM0）、GPIO、SPI 對它不存在
DevicePolicy=closed
DeviceAllow=/dev/i2c-$BUS rw
DeviceAllow=/dev/vchiq rw
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=$PI_HOME/duck/settings/applied
PrivateTmp=true
# 低優先權：螢幕不是安全功能，不能和步態、duckd 搶 CPU（i2c-gpio 傳輸時在核心裡忙等）
Nice=10
CPUQuota=15%

[Install]
WantedBy=multi-user.target
EOF2
ssh "$HOST" "sudo systemctl daemon-reload"

DEV_OK="$(ssh "$HOST" "test -e /dev/i2c-$BUS && echo yes || echo no")"
if [ "$MODE" = install ]; then
  ACTIVE="$(ssh "$HOST" "systemctl is-active $UNIT 2>/dev/null || true")"
  ENABLED="$(ssh "$HOST" "systemctl is-enabled $UNIT 2>/dev/null || true")"
  echo
  echo "檔案已複製，服務檔已寫好。這次沒有啟動、重啟或改 enable：現在 $UNIT 是 $ACTIVE、$ENABLED。"
  [ "$DEV_OK" = yes ] || echo "  注意：Pi 上沒有 /dev/i2c-$BUS。接法 I 要先在 config.txt 加 i2c-gpio 那一行並重開機（見本檔開頭）。"
  echo "  先看測試畫面（畫外框 10 秒，晶片選對時四邊都看得到）："
  echo "    ssh $HOST '~/duck/status-display-venv/bin/python -m duck_status_display $ARGS --test-pattern'"
  echo "  啟動：        ssh $HOST 'sudo systemctl start $UNIT'"
  echo "  開機自動啟動：ssh $HOST 'sudo systemctl enable --now $UNIT'"
  exit 0
fi

if [ "$MODE" = enable ]; then
  ssh "$HOST" "sudo systemctl enable --quiet $UNIT && sudo systemctl restart $UNIT"
else
  ssh "$HOST" "sudo systemctl restart $UNIT"
fi
sleep 3
ssh "$HOST" "systemctl is-active --quiet $UNIT" || { ssh "$HOST" "journalctl -u $UNIT -n 30 --no-pager"; exit 1; }
ssh "$HOST" "journalctl -u $UNIT -n 5 --no-pager -o cat"
echo
echo "$UNIT 已啟動。螢幕沒接或沒回應時服務照常跑，每 5～60 秒安靜地再試一次；設定頁的「系統狀態」會顯示原因。"
