"""部署腳本產生的 `duck-nav` 單元，寫得到 runner 要寫的地方。

只讀腳本文字，沒有跑 systemd，也沒有上 Pi。
"""

import os
import re
import subprocess
import sys
from pathlib import Path

NAV = Path(__file__).resolve().parents[1]
SCRIPT = NAV.parent / "deploy" / "pi4" / "deploy_nav.sh"
HOME = "/home/duck"


def _unit() -> str:
    m = re.search(r"/etc/systemd/system/\$UNIT\.service >/dev/null\" <<EOF\n(.*?)\nEOF\n", SCRIPT.read_text(encoding="utf-8"), re.S)
    assert m, "deploy_nav.sh 裡找不到單元內容"
    return m.group(1).replace("$PI_HOME", HOME)


def _default_state_dir() -> str:
    """用 Pi 的家目錄問新的行程：DEFAULT_STATE_DIR 在 import 時就決定了。"""
    env = {k: v for k, v in os.environ.items() if k != "DUCK_NAV_STATE"} | {"HOME": HOME, "PYTHONPATH": str(NAV)}
    return subprocess.run([sys.executable, "-c", "from duck_nav.tapgo import DEFAULT_STATE_DIR; print(DEFAULT_STATE_DIR)"],
                          env=env, capture_output=True, text=True, check=True).stdout.strip()


def test_unit_can_write_state_dir_but_not_maps():
    lines = _unit().splitlines()
    rw = [p for line in lines if line.startswith("ReadWritePaths=") for p in line.split("=", 1)[1].split()]
    assert "ProtectHome=read-only" in lines and "ProtectSystem=strict" in lines
    assert rw == ["/run/duckd", _default_state_dir()]  # 只開這兩個：地圖、程式、設定仍然唯讀


def test_deploy_creates_state_dir_before_installing_unit():
    # ReadWritePaths 的目錄不存在時，systemd 不會啟動服務
    s = SCRIPT.read_text(encoding="utf-8")
    assert 0 <= s.find("mkdir -p ~/duck/nav/state") < s.find("ReadWritePaths=")
