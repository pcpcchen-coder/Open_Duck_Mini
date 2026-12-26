#!/bin/bash
# 部署家中導航 duck-nav 到 Pi 4（ADR-0028 §2.1、§2.6、§3、§5 第 5 項；A 線 2026-12-19）。
#
# 用法（在 repo 的 checkout 裡）：
#   bash nous_duck/robot/deploy/pi4/deploy_nav.sh [host]               # 預設 host = duck-pi4
#   bash nous_duck/robot/deploy/pi4/deploy_nav.sh --uninstall [host]   # 拿掉服務單元與程式；地圖目錄保留
#
# 做的事：
#   1. 複製 nous_duck/robot/navigation/duck_nav 到 ~/duck/nav/duck_nav（只換這個子目錄）。
#   2. 地圖目錄 ~/duck/nav/maps：沒有就建，權限一律設 0700。**部署不會清掉、也不會寫入這個目錄**
#      狀態目錄 ~/duck/nav/state（ADR-0030 §11：位姿檔 pose.json 0600、任務鎖 mission.lock）：同樣沒有就建、0700，
#      部署不清、不寫、不讀內容（位姿是真實地圖座標，只在 Pi 本機）。tapgo 自己也會建（0700），這裡先建好、權限一致
#      （真實地圖不進 repo，由使用者或 A 線用 scp 手動放，ADR-0028 §2.6）。
#   3. ~/duck/nav-venv（獨立的 venv，不動 runtime-venv、duckd-venv）：照 navigation/requirements.txt 裝 numpy（鎖版本）。
#   4. ~/duck/nav/duck-nav：手動執行的包裝（第一階段用 SSH 手動跑，ADR-0028 §6 第 7 項）。
#   5. systemd 單元 duck-nav（After=duckd.service）：**只安裝，不 enable、不啟動**。參數放 ~/duck/nav/duck-nav.env 的 NAV_ARGS
#      （這個腳本不寫那個檔）。
#
# 不做的事：不啟動導航、不開車、不碰舵機匯流排／I2C／GPIO、不動 duckd 與其他服務、不寫地圖。
# 導航是 duckd 本機控制介面的客戶端（/run/duckd/duckd.sock），開車前 duckd 要在跑（拆腿版 --tracks）。
#
# 手動執行（第一階段；鴨子擺在起點記號上、使用者在場）：
#   ssh duck-pi4 '~/duck/nav/duck-nav --map ~/duck/nav/maps/home.duckmap.json --start start go room_03'
#   （中途 Ctrl-C：執行器送 drive-stop；執行器被殺掉時 duckd 最多 0.3 s 後照斜坡停車）
#
# 驗證層級：這支腳本只在 Mac 上做過語法檢查（bash -n），**沒有在 Pi 上跑過**。實際部署要使用者同意。
set -euo pipefail

MODE=deploy
if [ "${1:-}" = "--uninstall" ]; then MODE=uninstall; shift; fi
HOST="${1:-duck-pi4}"
REPO="$(cd "$(dirname "$0")/../../../.." && pwd)"
NAV="$REPO/nous_duck/robot/navigation"
UNIT=duck-nav

if [ "$MODE" = uninstall ]; then
  ssh "$HOST" "sudo systemctl disable --now $UNIT 2>/dev/null || true; sudo rm -f /etc/systemd/system/$UNIT.service; sudo systemctl daemon-reload; rm -rf ~/duck/nav/duck_nav ~/duck/nav/duck-nav"
  echo "已移除 $UNIT 服務單元與程式（~/duck/nav/maps、~/duck/nav/state、~/duck/nav/duck-nav.env、~/duck/nav-venv 保留）"
  exit 0
fi

[ -d "$NAV/duck_nav" ] || { echo "找不到 $NAV/duck_nav"; exit 1; }

echo "== 1/4 複製 duck_nav 到 $HOST:~/duck/nav（地圖目錄不動）"
# 只刪程式子目錄；maps/、state/ 與 duck-nav.env 不在刪除範圍
ssh "$HOST" 'mkdir -p ~/duck/nav && rm -rf ~/duck/nav/duck_nav'
TAR_OPTS=()
[ "$(uname)" = Darwin ] && TAR_OPTS=(--no-xattrs --no-mac-metadata)
COPYFILE_DISABLE=1 tar "${TAR_OPTS[@]}" -C "$NAV" --exclude '__pycache__' --exclude '.pytest_cache' -cf - duck_nav requirements.txt \
  | ssh "$HOST" 'tar -C ~/duck/nav -xf -'

echo "== 2/4 地圖目錄 ~/duck/nav/maps（0700；部署不清、不寫）"
ssh "$HOST" 'mkdir -p ~/duck/nav/maps && chmod 700 ~/duck/nav/maps && stat -c "   %A %n" ~/duck/nav/maps && echo "   裡面有 $(find ~/duck/nav/maps -maxdepth 1 -name "*.duckmap.json" | wc -l) 個 .duckmap.json"'
echo "   狀態目錄 ~/duck/nav/state（0700；部署不清、不寫）"
ssh "$HOST" 'mkdir -p ~/duck/nav/state && chmod 700 ~/duck/nav/state && stat -c "   %A %U %n" ~/duck/nav/state'

echo "== 3/4 venv ~/duck/nav-venv（不動 runtime-venv、duckd-venv）"
ssh "$HOST" 'bash -s' <<'REMOTE'
set -euo pipefail
UV="$HOME/duck/uv-tool/bin/uv"
RT_PY="$HOME/duck/runtime-venv/bin/python"
VENV="$HOME/duck/nav-venv"
[ -x "$UV" ] || { echo "Pi 上沒有 $UV（先跑 setup_runtime.sh）"; exit 1; }
[ -x "$VENV/bin/python" ] || "$UV" venv --quiet --python "$("$RT_PY" -c 'import sys; print(sys._base_executable)')" "$VENV"
"$UV" pip install --quiet --python "$VENV/bin/python" -r "$HOME/duck/nav/requirements.txt"
SITE="$("$VENV/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
printf '%s\n' "$HOME/duck/nav" > "$SITE/nous_duck_nav.pth"
"$VENV/bin/python" - <<'PY'
import numpy, duck_nav.runner  # noqa: F401
print(f"   duck_nav（{duck_nav.runner.__file__}）；numpy {numpy.__version__}（nav-venv）")
PY
cat > "$HOME/duck/nav/duck-nav" <<'WRAP'
#!/bin/bash
# 家中導航（第一階段手動執行）：python -m duck_nav.runner（見 --help）
exec "$HOME/duck/nav-venv/bin/python" -m duck_nav.runner "$@"
WRAP
chmod +x "$HOME/duck/nav/duck-nav"
REMOTE

echo "== 4/4 systemd 單元 $UNIT（只安裝：不 enable、不啟動）"
PI_USER="$(ssh "$HOST" 'id -un')"
PI_HOME="$(ssh "$HOST" 'echo $HOME')"
ssh "$HOST" "sudo tee /etc/systemd/system/$UNIT.service >/dev/null" <<EOF
[Unit]
Description=Nous Duck home navigation stage 1 (duckd local-control client; nous_duck/robot/navigation)
After=duckd.service
Requires=duckd.service

[Service]
Type=exec
User=$PI_USER
WorkingDirectory=$PI_HOME/duck/nav
# 參數（地圖、起點、目的地）放 ~/duck/nav/duck-nav.env，例如：
#   NAV_ARGS=--map $PI_HOME/duck/nav/maps/home.duckmap.json --start start go room_03
# 第一階段用 SSH 手動跑 ~/duck/nav/duck-nav，不用這個單元（ADR-0028 §6 第 7 項）。
EnvironmentFile=-$PI_HOME/duck/nav/duck-nav.env
ExecStart=$PI_HOME/duck/nav-venv/bin/python -m duck_nav.runner \$NAV_ARGS
# 一次一個任務，結束就退出；不自動重來（重來要人把鴨子擺回起點）
Restart=no
# 停止：SIGINT（執行器照 Ctrl-C 處理，送 drive-stop）；被殺掉時 duckd 的 0.3 s 指令期限會停車
KillSignal=SIGINT
TimeoutStopSec=5
ProtectSystem=strict
# state/：任務鎖與位姿檔（tapgo.DEFAULT_STATE_DIR）；沒有寫入權就拿不到鎖、任務不會開始。上面第 2 步會先建好這個目錄
ReadWritePaths=/run/duckd $PI_HOME/duck/nav/state
ProtectHome=read-only

[Install]
WantedBy=multi-user.target
EOF
ssh "$HOST" "sudo systemctl daemon-reload"
ENABLED="$(ssh "$HOST" "systemctl is-enabled $UNIT 2>/dev/null || true")"
echo
echo "部署完成。$UNIT：開機啟動 ${ENABLED:-disabled}（這個腳本不 enable）、沒有啟動。"
echo "  地圖：用 scp 放到 $HOST:~/duck/nav/maps/（0700；真實地圖不進 repo）"
echo "  手動跑：ssh $HOST '~/duck/nav/duck-nav --map ~/duck/nav/maps/<檔名>.duckmap.json --start start go <地點代號>'"
echo "  先確認：duckd 在跑（拆腿版 --tracks）、~/duck/imu_calibration.json 在、鴨子擺在起點記號上、使用者在場。"
