"""部署腳本：語法正確；服務檔的隔離設定在；不改 /boot、不重開機、不跑 i2cdetect、不碰舵機。"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "pi4" / "deploy_status_display.sh"
TEXT = SCRIPT.read_text(encoding="utf-8")
CODE = "\n".join(line for line in TEXT.splitlines() if not line.lstrip().startswith("#") and "echo" not in line)


@pytest.mark.skipif(shutil.which("bash") is None, reason="沒有 bash")
def test_bash_syntax():
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


def test_unit_is_isolated_and_low_priority():
    for line in ("DevicePolicy=closed", "DeviceAllow=/dev/i2c-$BUS rw", "ProtectSystem=strict", "NoNewPrivileges=true",
                 "ReadWritePaths=$PI_HOME/duck/settings/applied", "Nice=10", "CPUQuota=15%", "--off", "Restart=always"):
        assert line in TEXT, line
    assert "ttyACM" not in CODE and "gpiomem" not in CODE and "spidev" not in CODE


def test_never_touches_boot_or_reboots_or_probes_the_bus():
    for bad in (r"/boot", r"\breboot\b", r"i2cdetect", r"raspi-config", r"dtoverlay", r"systemctl (start|restart) (duckd|duck-)"):
        assert not re.search(bad, CODE), bad
    # 只有 --start／--enable 才會啟動自己的服務；預設只寫檔
    assert 'MODE=install' in TEXT and 'if [ "$MODE" = install ]' in TEXT


def test_requirements_are_pinned():
    req = (Path(__file__).resolve().parents[1] / "requirements.txt").read_text()
    pkgs = [l for l in req.splitlines() if l and not l.startswith("#")]
    assert pkgs and all(re.fullmatch(r"[A-Za-z0-9_.\-]+==[\d.]+", p) for p in pkgs), pkgs
