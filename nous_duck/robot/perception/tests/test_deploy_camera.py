"""部署腳本 deploy_camera.sh：用假的 ssh／sudo／systemctl 在暫存目錄跑一次（mock）。沒有連 Pi，也沒有驗證 systemd 真的接受這個單元。"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT.parent / "deploy" / "pi4" / "deploy_camera.sh"

pytestmark = pytest.mark.skipif(shutil.which("rsync") is None, reason="沒有 rsync")


class FakePi:
    """`ssh` 變成在暫存的家目錄裡跑同一段命令；`sudo` 把 /etc/systemd/system 換到暫存目錄；`systemctl` 只記下來。"""

    def __init__(self, tmp: Path):
        self.home, self.etc, self.bin, self.calls = tmp / "home", tmp / "etc", tmp / "bin", tmp / "calls.txt"
        for d in (self.home / "duck" / "perception-venv" / "bin", self.etc, self.bin):
            d.mkdir(parents=True)
        self.calls.write_text("")
        self._tool("ssh", f'shift\nHOME="{self.home}" exec bash -c "$1"\n')
        self._tool("rsync", f'a=()\nfor x in "$@"; do case "$x" in fake-pi:*) x="{self.home}/${{x#fake-pi:}}";; esac; a+=("$x"); done\nexec {shutil.which("rsync")} "${{a[@]}}"\n')
        self._tool("sudo", f'a=()\nfor x in "$@"; do a+=("${{x/#\\/etc\\/systemd\\/system/{self.etc}}}"); done\nexec "${{a[@]}}"\n')
        self._tool("systemctl", f'echo "$*" >> "{self.calls}"\ncase "$1" in is-enabled) cat "{tmp}/enabled" 2>/dev/null || {{ echo disabled; exit 1; }};; enable|disable) [ -n "${{FAKE_STUCK:-}}" ] || echo "$1d" > "{tmp}/enabled";; is-active) echo "${{FAKE_ACTIVE:-inactive}}"; exit 3;; esac\n')
        self.venv_python = self.home / "duck" / "perception-venv" / "bin" / "python"
        self._write(self.venv_python, f'exec "{sys.executable}" "$@"\n')

    def _tool(self, name, body):
        self._write(self.bin / name, body)

    @staticmethod
    def _write(path, body):
        path.write_text("#!/bin/bash\n" + body)
        path.chmod(0o755)

    def run(self, *args, **env):
        return subprocess.run(["bash", str(SCRIPT), *args, "fake-pi"], capture_output=True, text=True, timeout=120,
                              env={**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", **env})

    @property
    def unit(self) -> str:
        return (self.etc / "duck-camera.service").read_text(encoding="utf-8")


@pytest.fixture
def pi(tmp_path):
    return FakePi(tmp_path)


def test_installs_without_enabling_or_starting(pi):
    out = pi.run()
    assert out.returncode == 0, out.stderr + out.stdout
    verbs = {line.split()[0] for line in pi.calls.read_text().splitlines()}
    assert verbs == {"daemon-reload", "is-enabled", "is-active"}
    assert (pi.home / "duck/camera/perception/duck_perception/camera_service.py").is_file()
    assert (pi.home / "duck/camera/settings/duck_settings/reader.py").is_file()
    assert (pi.home / "duck/run").is_dir() and (pi.home / "duck/settings/applied").is_dir() and not (pi.home / "duck/camera/duck-camera.env").exists()
    assert "沒有（拍照、看臉、找標籤都關著）" in out.stdout


def test_unit_is_closed_by_default(pi):
    assert pi.run().returncode == 0
    lines = [l for l in pi.unit.splitlines() if l and not l.startswith("#")]
    [start] = [l for l in lines if l.startswith("ExecStart=")]
    assert not any(flag in start for flag in ("--photo", "--face", "--tags", "--door-view")) and start.endswith(" $CAMERA_ARGS")
    home = pi.home
    assert [l for l in lines if l.startswith("ReadWritePaths=")] == [f"ReadWritePaths={home}/duck/run {home}/duck/settings/applied"]
    assert "RuntimeDirectory=duck-camera" in lines and "RuntimeDirectoryMode=0700" in lines
    for want in (f"Environment=DUCK_CAMERA_LOCK_DIR={home}/duck/run", f"EnvironmentFile=-{home}/duck/camera/duck-camera.env", "ProtectSystem=strict",
                 "IPAddressDeny=any", "IPAddressAllow=localhost", "SupplementaryGroups=video", "LimitCORE=0"):
        assert want in lines
    assert not any(l.startswith(("Requires=", "BindsTo=", "PartOf=")) for l in lines)


def test_installed_copy_starts_without_calibration_and_stops_cleanly(pi, tmp_path):
    """照單元的 ExecStart 跑裝好的那一份：沒有校正檔、沒有 duckd、沒有設定檔也起得來，SIGTERM 正常結束，除了鎖檔目錄什麼都沒寫。"""
    assert pi.run().returncode == 0
    [start] = [l for l in pi.unit.splitlines() if l.startswith("ExecStart=")]
    argv = start.removeprefix("ExecStart=").removesuffix(" $CAMERA_ARGS").split()
    before = sorted(p for p in pi.home.rglob("*"))
    err = tmp_path / "err.txt"
    with err.open("w") as f:
        p = subprocess.Popen([*argv, "--port", "9"], cwd=pi.home / "duck/camera/perception", stderr=f,
                             env={**os.environ, "HOME": str(pi.home), "DUCK_CAMERA_LOCK_DIR": str(pi.home / "duck/run"), "PYTHONDONTWRITEBYTECODE": "1"})
        try:
            deadline = time.monotonic() + 30
            while '"service"' not in err.read_text(encoding="utf-8") and time.monotonic() < deadline:
                assert p.poll() is None, err.read_text(encoding="utf-8")
                time.sleep(0.05)
            time.sleep(0.5)
            assert p.poll() is None
            p.send_signal(signal.SIGTERM)
            assert p.wait(10) == 0
        finally:
            p.kill()
    head = json.loads(err.read_text(encoding="utf-8").splitlines()[0])
    assert head["calib_error"] and head["photo"] is head["face"] is head["tags"] is head["door_view"] is False
    after = sorted(p for p in pi.home.rglob("*") if (pi.home / "duck/run") not in p.parents)
    report = pi.home / "duck/settings/applied/duck-camera.json"  # 只多這一個檔，暫存檔不留
    assert after == sorted([p for p in before if (pi.home / "duck/run") not in p.parents] + [report])


def test_redeploy_keeps_args_and_warns_when_running(pi):
    assert pi.run().returncode == 0
    env = pi.home / "duck/camera/duck-camera.env"
    env.write_text("CAMERA_ARGS=--photo\n")
    out = pi.run(FAKE_ACTIVE="active")
    assert out.returncode == 0 and env.read_text() == "CAMERA_ARGS=--photo\n"
    assert "額外參數：CAMERA_ARGS=--photo" in out.stdout and "正在跑舊版程式" in out.stdout
    assert "restart" not in pi.calls.read_text()


def test_stops_before_writing_the_unit_when_the_venv_is_missing(pi):
    pi.venv_python.unlink()
    out = pi.run()
    assert out.returncode != 0 and "setup_perception.sh" in out.stdout and not (pi.etc / "duck-camera.service").exists()


def test_update_and_uninstall_keep_the_face_model(pi):
    assert pi.run().returncode == 0
    model = pi.home / "duck/camera/perception/models/fixture.onnx"
    model.parent.mkdir()
    model.write_text("fixture")
    assert pi.run().returncode == 0 and model.exists()
    assert pi.run("--uninstall").returncode == 0 and model.exists()


def test_uninstall_removes_unit_and_code_only(pi):
    assert pi.run().returncode == 0
    (pi.home / "duck/camera/duck-camera.env").write_text("CAMERA_ARGS=\n")
    assert pi.run("--uninstall").returncode == 0
    assert not (pi.etc / "duck-camera.service").exists() and not (pi.home / "duck/camera/perception/duck_perception").exists() and not (pi.home / "duck/camera/settings").exists()
    assert (pi.home / "duck/camera/duck-camera.env").exists() and (pi.home / "duck/run").is_dir() and pi.venv_python.exists()


@pytest.mark.parametrize("option, verb, says", [("--boot-on", "enable", "會在 Pi 開機時自動啟動"), ("--boot-off", "disable", "不會在 Pi 開機時自動啟動")])
def test_boot_options_change_only_the_boot_setting(pi, option, verb, says):
    assert pi.run().returncode == 0
    (pi.home / "duck/camera/duck-camera.env").write_text("CAMERA_ARGS=--photo\n")
    pi.calls.write_text("")
    before = {p: p.stat().st_mtime_ns for p in pi.home.rglob("*")}
    out = pi.run(option, FAKE_ACTIVE="active")
    assert out.returncode == 0, out.stdout + out.stderr
    assert [c.split()[0] for c in pi.calls.read_text().splitlines()] == [verb, "is-enabled", "is-active"]
    assert "--now" not in pi.calls.read_text()  # 不順便啟動或停止
    assert says in out.stdout and "CAMERA_ARGS=--photo" in out.stdout and "現在 active" in out.stdout
    assert before == {p: p.stat().st_mtime_ns for p in pi.home.rglob("*")}


def test_boot_on_needs_an_installed_unit_and_a_confirmed_result(pi):
    out = pi.run("--boot-on")
    assert out.returncode != 0 and "先不帶選項跑一次" in out.stdout and pi.calls.read_text() == ""
    assert pi.run().returncode == 0
    out = pi.run("--boot-on", FAKE_STUCK="1")
    assert out.returncode != 0 and "沒有設成功" in out.stdout


def test_updating_keeps_the_boot_setting(pi):
    assert pi.run().returncode == 0 and pi.run("--boot-on").returncode == 0
    out = pi.run()
    assert out.returncode == 0 and "開機啟動 enabled" in out.stdout


def test_unknown_option_is_not_taken_as_a_host(pi):
    out = pi.run("--enable")
    assert out.returncode == 2 and pi.calls.read_text() == ""
