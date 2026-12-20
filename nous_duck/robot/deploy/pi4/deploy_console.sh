#!/bin/bash
# 部署舵機控制台到 Pi 4（ADR-0008）：在 Mac 上建置頁面，複製到 Pi，裝成 systemd 服務 duck-console。
#
# 用法（在 repo 的 checkout 裡）：
#   bash nous_duck/robot/deploy/pi4/deploy_console.sh [host]        # 預設 host = duck-pi4
#   bash nous_duck/robot/deploy/pi4/deploy_console.sh --uninstall [host]
#
# 前提：Pi 上已經跑過 setup_runtime.sh（~/duck/runtime-venv 有 pypot、Blinka、adafruit_bno055）。
# Mac 上要有 Node.js 22 與 uv（或已經裝好 numpy、PyYAML 的 Python 3.10+）。
#
# 預設**不需要 token**（家裡區網使用）：同一個網路裡任何人都能操作。要開：CONSOLE_REQUIRE_TOKEN=1 bash deploy_console.sh
#
# 服務開機自動啟動，但**啟動時不碰硬體**：要在頁面上按「進入調校模式」才會打開序列埠、I2C、GPIO。
# 要跑上游的腳本（例如走路）前，先在頁面按「結束調校」，或 sudo systemctl stop duck-console。
#
# 2026-12-03 起整合進鴨子設定頁（ADR-0019 補充）：
# - 使用者只開設定頁 http://duck-pi4.local:8081/ 的「舵機控制台」分區（設定頁轉發到本機的 8080）。
#   從區網打開 8080 會導過去（--redirect-port）；本機照舊拿到頁面。
# - 匯流排交接：控制台「進入調校模式」先經 /run/duckd/duckd.sock 請 duckd 讓出（頭放到休息姿勢、放鬆），
#   「結束調校」放開後還給它。連不上 duckd、或 duckd 是還不會讓出的舊版，控制台就**不連線**。
#   要在 duckd 停掉時用控制台：在 Pi 上手動加 --no-duckd-handoff 啟動（不是服務的預設）。
# - 部署順序：deploy_settings.sh --start → deploy_duckd.sh（含 lend_bus）並啟動 duckd → 這支。
#
# 2026-12-19 拆腿版「邊開車邊對話」：Pi 上 ~/duck/body_profile.json 是 legless 時**預設**加 --tracks-via-duckd，
#   履帶分頁經 duckd 開車，不用進入調校模式、不借匯流排，開車時 duckd 照常處理對話（deploy_duckd.sh 同樣預設加 --tracks）。
#   覆寫：CONSOLE_TRACKS_VIA_DUCKD=0（借匯流排的開法）／=1。雙足不變。並檢查 ~/duck/imu_calibration.json（只提醒、不寫）。
#   注意：J1 與 duckd 持有 BNO055 那批合併前**沒有航向回饋**；使用者 12-19 的決定是移動一律參考 BNO055，那之前不建議用它開車。
#
# 2026-12-11 拆腿版（機體設定 legless，履帶）：兩個頁面都建置、都複製，duck_tracks 也複製到 servo_console 旁邊。
# 控制台啟動時讀 ~/duck/body_profile.json（和 duckd 同一個檔案，servo_console/body_profile.py）：
# {"body": "legless"} 就用 duck_console_tracks.html（3D 有履帶底盤，設計 v0／示意）＋「履帶」分頁；沒有檔案就是雙足。
# 換機體設定：改那個檔案，再 sudo systemctl restart duckd duck-console，不用重新部署。
# 驅動舵機要先用 duck_tracks 設成輪模式（控制台不寫 EEPROM）。左右 ID 與安裝正負號讀 ~/duck/tracks_calibration.json
# （duckd、台架 CLI 同一份）；這支腳本**不寫**那個檔，沒有它履帶分頁就是「方向未校正」、不開車。
# 寫法見 nous_duck/robot/tracks/README.md「這台車的校正檔」。
#
# 2026-12-20 拆腿版「家」分頁：**預設關閉**。要開：CONSOLE_NAV_MAP=<檔名> bash deploy_console.sh
#   <檔名> 是 Pi 上 ~/duck/nav/maps/ 裡的地圖（例如 home.duckmap.json；真實地圖不進 repo，用 scp 自己放）。
#   會加 --nav-map、--nav-python ~/duck/nav-venv/bin/python、--nav-dir ~/duck/nav（先跑過 deploy_nav.sh）。
#   部署前檢查 Pi 上有那個檔案、有 nav-venv；沒有就不部署。地圖路徑只出現在 systemd 單元，不印地圖內容。
set -euo pipefail

UNINSTALL=0
if [ "${1:-}" = "--uninstall" ]; then
  UNINSTALL=1
  shift
fi
HOST="${1:-duck-pi4}"
PORT="${CONSOLE_PORT:-8080}"
SETTINGS_PORT="${SETTINGS_PORT:-8081}"
AUTH_ARG=""
[ "${CONSOLE_REQUIRE_TOKEN:-0}" = 1 ] && AUTH_ARG=" --require-token"
REPO="$(cd "$(dirname "$0")/../../../.." && pwd)"
AV="$REPO/nous_duck/assembly_viewer"
SC="$REPO/nous_duck/robot/servo_console"
UNIT=duck-console

if [ "$UNINSTALL" = 1 ]; then
  ssh "$HOST" "sudo systemctl disable --now $UNIT 2>/dev/null || true; sudo rm -f /etc/systemd/system/$UNIT.service; sudo systemctl daemon-reload"
  echo "已停止並移除 $UNIT 服務（~/duck/console 與 token 保留）"
  exit 0
fi

. "$(dirname "$0")/deploy_args.sh"
LEGLESS="$(pi_is_legless "$HOST")"
TRACKS_ARG="$(console_tracks_arg "$LEGLESS")" || exit 1
NAV_MAP="${CONSOLE_NAV_MAP:-}"
case "$NAV_MAP" in
  */*|.*) echo "CONSOLE_NAV_MAP 只給 ~/duck/nav/maps/ 裡的檔名（收到 $NAV_MAP）" >&2; exit 1 ;;
esac
echo "機體設定：$([ "$LEGLESS" = 1 ] && echo 拆腿版 || echo 雙足)；履帶：$([ -n "$TRACKS_ARG" ] && echo "經 duckd 開車（--tracks-via-duckd）" || echo "借匯流排／沒有履帶")"

echo "== 1/4 產生 3D 模型資料（assembly_viewer pipeline）"
if [ ! -f "$AV/dist/build/scene.json" ] || [ "${REBUILD:-0}" = 1 ]; then
  if command -v uv >/dev/null; then
    (cd "$AV/pipeline" && uv run --quiet --python 3.12 --with-requirements requirements.txt python -m viewer_pipeline)
  else
    (cd "$AV/pipeline" && python3 -m viewer_pipeline)
  fi
else
  echo "   沿用 $AV/dist/build（要重建：REBUILD=1）"
fi
# 拆腿版的頁面：履帶底盤擺到鴨子底下（讀 nous_duck/hardware/tracks/stl 的件；每次都重產，很快）
if command -v uv >/dev/null; then
  (cd "$AV/pipeline" && uv run --quiet --python 3.12 --with-requirements requirements.txt python -m viewer_pipeline.legless_cart)
else
  (cd "$AV/pipeline" && python3 -m viewer_pipeline.legless_cart)
fi

echo "== 2/4 打包頁面（雙足版與拆腿版）"
(cd "$AV/web" && { [ -d node_modules ] || npm ci; } && npm run -s build:console && npm run -s build:console:tracks)

echo "== 3/4 複製到 $HOST:~/duck/console"
PI_HOME="$(ssh "$HOST" 'echo $HOME')"
NAV_ARG=""
if [ -n "$NAV_MAP" ]; then
  ssh "$HOST" "test -f ~/duck/nav/maps/$NAV_MAP && test -x ~/duck/nav-venv/bin/python && test -d ~/duck/nav/duck_nav" || {
    echo "「家」分頁：Pi 上找不到 ~/duck/nav/maps/$NAV_MAP 或 nav-venv／duck_nav（先 scp 地圖、跑 deploy_nav.sh）" >&2; exit 1; }
  NAV_ARG=" --nav-map $PI_HOME/duck/nav/maps/$NAV_MAP --nav-python $PI_HOME/duck/nav-venv/bin/python --nav-dir $PI_HOME/duck/nav"
  echo "「家」分頁：開（地圖 ~/duck/nav/maps/$NAV_MAP）"
else
  echo "「家」分頁：關（沒給 CONSOLE_NAV_MAP）"
fi
ssh "$HOST" 'test -x ~/duck/runtime-venv/bin/python' || { echo "Pi 上沒有 ~/duck/runtime-venv，先跑 setup_runtime.sh"; exit 1; }
ssh "$HOST" 'mkdir -p ~/duck/console && rm -rf ~/duck/console/servo_console ~/duck/console/duck_tracks'
# macOS 的 tar 會帶 xattr（Linux 的 tar 會警告），關掉
TAR_OPTS=()
[ "$(uname)" = Darwin ] && TAR_OPTS=(--no-xattrs --no-mac-metadata)
COPYFILE_DISABLE=1 tar "${TAR_OPTS[@]}" -C "$SC" --exclude '__pycache__' -cf - servo_console | ssh "$HOST" 'tar -C ~/duck/console -xf -'
# servo_console/tracks.py（拆腿版才載入）會在自己旁邊找 duck_tracks（純 Python；pyserial 在 runtime-venv 裡已經有）
COPYFILE_DISABLE=1 tar "${TAR_OPTS[@]}" -C "$REPO/nous_duck/robot/tracks" --exclude '__pycache__' -cf - duck_tracks | ssh "$HOST" 'tar -C ~/duck/console -xf -'
scp -q "$AV/dist/duck_console.html" "$AV/dist/duck_console_tracks.html" "$AV/dist/console_joints.json" "$HOST:duck/console/"

echo "== 4/4 安裝 systemd 服務 $UNIT"
PI_USER="$(ssh "$HOST" 'id -un')"
ssh "$HOST" "sudo tee /etc/systemd/system/$UNIT.service >/dev/null" <<EOF
[Unit]
Description=Nous Duck servo console (local dev tool, nous_duck/robot/servo_console)
After=network-online.target
Wants=network-online.target

[Service]
User=$PI_USER
WorkingDirectory=$PI_HOME/duck/console
ExecStart=$PI_HOME/duck/runtime-venv/bin/python -m servo_console --html duck_console.html --html-legless duck_console_tracks.html --joints console_joints.json --port $PORT --redirect-port $SETTINGS_PORT$AUTH_ARG$TRACKS_ARG$NAV_ARG
Restart=on-failure
RestartSec=3
# 結束時只釋放硬體，不改扭力狀態（避免懸空時摔下來）
KillSignal=SIGTERM
TimeoutStopSec=5

[Install]
WantedBy=multi-user.target
EOF
ssh "$HOST" "sudo systemctl daemon-reload && sudo systemctl enable --quiet $UNIT && sudo systemctl restart $UNIT"

for _ in $(seq 20); do
  if ssh "$HOST" "curl -fsS -m 2 http://127.0.0.1:$PORT/healthz >/dev/null 2>&1"; then break; fi
  sleep 0.5
done
ssh "$HOST" "systemctl is-active --quiet $UNIT" || { ssh "$HOST" "journalctl -u $UNIT -n 30 --no-pager"; exit 1; }

case "$HOST" in *.*) WEB_HOST="$HOST" ;; *) WEB_HOST="$HOST.local" ;; esac
echo
# 履帶校正檔：只檢查、不寫也不覆蓋（這台車的實機校正值，由人在 Pi 上放；見 nous_duck/robot/tracks/README.md）
if ssh "$HOST" 'grep -qs "\"legless\"" ~/duck/body_profile.json'; then
  if ssh "$HOST" 'test -f ~/duck/tracks_calibration.json'; then
    echo "履帶校正檔：~/duck/tracks_calibration.json 已存在（沒有動它）"
  else
    echo "⚠ 方向未校正，履帶不能用：Pi 上沒有 ~/duck/tracks_calibration.json（這支腳本不會自己寫）。"
    echo "  範例（數值要是這台車實測的；寫法見 nous_duck/robot/tracks/README.md「這台車的校正檔」）："
    echo "  cd ~/duck/tracks-bench && ~/duck/duckd-venv/bin/python -m duck_tracks calibration --write --left 40 --right 41 --left-sign … --right-sign … --source \"日期、怎麼量的\""
  fi
fi
[ "$LEGLESS" = 1 ] && check_imu_calibration "$HOST"
if [ -n "$AUTH_ARG" ]; then
  TOKEN="$(ssh "$HOST" 'cat ~/.config/nous-duck/console_token')"
  echo "部署完成。用瀏覽器開（網址含 token，不要貼到公開的地方）："
  echo "  http://$WEB_HOST:$PORT/#t=$TOKEN"
else
  echo "部署完成（不需要 token：同一個網路裡任何人都能操作）。用瀏覽器開設定頁的「舵機控制台」分區："
  echo "  http://$WEB_HOST:$SETTINGS_PORT/#sec-console   （舊網址 http://$WEB_HOST:$PORT/ 會導過來）"
fi
