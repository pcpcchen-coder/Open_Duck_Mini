"""資料來源：假的 /sys、/proc（fixture）、假的 duckd socket。只讀，讀不到就說讀不到。"""
import json
import os
import socket
import threading
from pathlib import Path

import pytest

from duck_status_display import sources
from duck_status_display.sources import Sources, imu_users, throttled, wifi

from conftest import FakeClock


def _root(tmp_path: Path, temp="52345", thr="0x50005", wireless=True) -> Path:
    (tmp_path / "sys/class/thermal/thermal_zone0").mkdir(parents=True)
    (tmp_path / "sys/class/thermal/thermal_zone0/temp").write_text(temp)
    if thr is not None:
        (tmp_path / "sys/devices/platform/soc/soc:firmware").mkdir(parents=True)
        (tmp_path / "sys/devices/platform/soc/soc:firmware/get_throttled").write_text(thr)
    (tmp_path / "proc").mkdir()
    if wireless:
        (tmp_path / "proc/net").mkdir()
        (tmp_path / "proc/net/wireless").write_text(
            "Inter-| sta-|   Quality        |   Discarded packets\n"
            " face | tus | link level noise |  nwid  crypt   frag\n"
            " wlan0: 0000   51.  -59.  -256        0      0      0\n")
    return tmp_path


def test_pi_readings(tmp_path):
    r = _root(tmp_path)
    assert sources.cpu_temp(r) == 52.3
    t = throttled(r, runner=None)
    assert t["known"] and t["undervolt_now"] and t["undervolt_ever"] and t["throttle_now"]
    assert wifi(r) == {"iface": "wlan0", "level_dbm": -59}


def test_throttled_fallbacks(tmp_path):
    r = _root(tmp_path, thr=None, wireless=False)
    assert throttled(r, runner=lambda: "throttled=0x0") == {"known": True, "value": 0, "undervolt_now": False,
                                                          "undervolt_ever": False, "throttle_now": False, "throttle_ever": False}
    assert throttled(r, runner=lambda: None) == {"known": False}
    hw = r / "sys/class/hwmon/hwmon0"
    hw.mkdir(parents=True)
    (hw / "name").write_text("rpi_volt\n")
    (hw / "in0_lcrit_alarm").write_text("1\n")
    t = throttled(r, runner=lambda: None)
    assert t["known"] and t["undervolt_now"] and t["throttle_now"] is None
    assert wifi(r) is None


def test_missing_files_are_unknown_not_zero(tmp_path):
    assert sources.cpu_temp(tmp_path) is None
    assert throttled(tmp_path, runner=None) == {"known": False}
    assert wifi(tmp_path) is None
    assert imu_users(tmp_path) == []


def test_imu_users_from_proc(tmp_path):
    for pid, cmd in ((101, b"python\0-m\0duckd.gait_host_main\0--fake"), (102, b"bash\0"), (103, b"python\0tools/imu_tilt_check.py")):
        (tmp_path / "proc" / str(pid)).mkdir(parents=True)
        (tmp_path / "proc" / str(pid) / "cmdline").write_bytes(cmd)
    assert imu_users(tmp_path, self_pid=1) == ["gait_host", "imu_tilt_check"]


@pytest.fixture
def fake_duckd(tmp_path):
    """假的 duckd 本機控制介面（mock）：照 cmd 回固定內容，記下收到的請求。"""
    path = Path(f"/tmp/sdt-{os.getpid()}.sock")
    if path.exists():
        path.unlink()
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(path))
    srv.listen()
    got = []
    replies = {"status": {"ok": True, "connected": True, "state": {"presence": "idle"}},
               "walk-status": {"ok": True, "state": "idle"}}

    def run():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                req = json.loads(conn.makefile("r").readline())
                got.append(req)
                conn.sendall((json.dumps(replies.get(req["cmd"], {"ok": False})) + "\n").encode())

    threading.Thread(target=run, daemon=True).start()
    yield path, got, replies
    srv.close()
    path.unlink()


def test_sources_poll_cadence_and_only_status_requests(tmp_path, fake_duckd):
    path, got, _ = fake_duckd
    c = FakeClock()
    s = Sources([path], root=_root(tmp_path), clock=c, wall=lambda: 0.0, runner=None, ip_of=lambda i: "192.0.2.9")
    for _ in range(4):
        snap = s.poll()
        c.t += 1.0
    cmds = [r["cmd"] for r in got]
    assert cmds.count("walk-status") == 4 and cmds.count("status") == 2
    assert set(cmds) == {"status", "walk-status"}  # 只問狀態，不送任何會動的指令
    assert snap.duckd["connected"] and snap.walk["state"] == "idle" and snap.ip == "192.0.2.9"
    assert snap.cpu_temp_c == 52.3 and snap.duckd_down_s == 0.0


def test_duckd_down_is_none_and_counts_time(tmp_path):
    c = FakeClock()
    s = Sources([tmp_path / "nope.sock"], root=_root(tmp_path), clock=c, wall=lambda: 0.0, runner=None, ip_of=lambda i: None)
    s.poll()
    c.t += 31
    snap = s.poll()
    assert snap.duckd is None and snap.walk is None and snap.duckd_down_s == pytest.approx(31)
