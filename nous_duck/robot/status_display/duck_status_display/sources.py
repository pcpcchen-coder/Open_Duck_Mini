"""資料來源（唯讀）：duckd 的本機狀態，與 Pi 系統的 /sys、/proc、vcgencmd。

規則（ADR-0025 §2.5）：
- **不開舵機匯流排、不叫 duckd 接手、不碰 GPIO**。這裡只連 duckd 的 UNIX socket 問 `status` 與 `walk-status`。
- 讀不到就回 None／`known: False`，不沿用上一次的值。

Pi 讀值的做法和 E 線設定頁的 `duck_settings/sysinfo.py`（未合併）相同；那邊合併後改成匯入它（ADR-0025 §4）。
"""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import socket
import struct
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

SYSTEM_SOCKET = Path("/run/duckd/duckd.sock")

#: `get_throttled` 的位元（Raspberry Pi 韌體）：0–3 是「現在」，16–19 是「開機以來發生過」
UNDERVOLT_BIT = 0
THROTTLE_BITS = (1, 2, 3)  # 頻率被限制、正在降頻、溫度到軟上限

#: 會讀 IMU（BNO055）的程式：看到它們在跑就當作「走路中」，螢幕停止寫匯流排（ADR-0025 §2.3）
IMU_USERS = ("gait_host", "v2_rl_walk", "calibrate_imu", "imu_calibrate", "imu_tilt_check", "bno055_i2c_probe")


@dataclass
class Snapshot:
    """某一刻讀到的全部資料。None＝讀不到。"""

    wall: float  # time.time()
    duckd: dict | None = None  # duckd `status` 的回覆（ok 的）；None＝連不上
    walk: dict | None = None  # duckd `walk-status` 的回覆（含 ok: False 的）；None＝連不上
    imu_users: list[str] = field(default_factory=list)
    cpu_temp_c: float | None = None
    throttled: dict = field(default_factory=lambda: {"known": False})
    wifi: dict | None = None  # {"iface", "level_dbm"}
    ip: str | None = None
    duckd_down_s: float = 0.0  # 連續連不上 duckd 多久


# ================================================================ duckd
def socket_candidates(explicit: Path | None = None) -> list[Path]:
    if explicit is not None:
        return [explicit]
    env = os.environ.get("DUCKD_SOCKET")
    out = [Path(env)] if env else []
    out.append(SYSTEM_SOCKET)
    out.append(Path(os.environ.get("XDG_RUNTIME_DIR") or str(Path.home() / ".cache" / "nous-duck")) / "duckd.sock")
    return out


def duckd_request(request: dict, sockets: list[Path], timeout: float = 0.5) -> dict | None:
    """問 duckd 的本機控制介面。連不上、逾時、回覆不是 JSON 物件都回 None。"""
    for path in sockets:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(timeout)
                s.connect(str(path))
                s.sendall((json.dumps(request) + "\n").encode("utf-8"))
                line = s.makefile("r", encoding="utf-8").readline()
            reply = json.loads(line)
            return reply if isinstance(reply, dict) else None
        except (OSError, ValueError):
            continue
    return None


# ================================================================ Pi
def _read(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except (OSError, UnicodeDecodeError):
        return None


def cpu_temp(root: Path = Path("/")) -> float | None:
    raw = _read(root / "sys/class/thermal/thermal_zone0/temp")
    try:
        return round(int(raw) / 1000.0, 1) if raw is not None else None
    except ValueError:
        return None


def _vcgencmd() -> str | None:
    if not shutil.which("vcgencmd"):
        return None
    try:
        r = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=1)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def throttled(root: Path = Path("/"), runner: Callable[[], str | None] | None = _vcgencmd) -> dict:
    """Pi 供電／降頻旗標。依序試 sysfs 的 get_throttled、`vcgencmd get_throttled`、hwmon rpi_volt（只知道現在電壓夠不夠）。"""
    raw = _read(root / "sys/devices/platform/soc/soc:firmware/get_throttled")
    if raw is None and runner is not None:
        raw = runner()
        if raw and "=" in raw:
            raw = raw.split("=", 1)[1]
    if raw:
        try:
            v = int(raw, 16)
        except ValueError:
            v = None
        if v is not None:
            return {"known": True, "value": v,
                    "undervolt_now": bool(v >> UNDERVOLT_BIT & 1), "undervolt_ever": bool(v >> (UNDERVOLT_BIT + 16) & 1),
                    "throttle_now": any(v >> b & 1 for b in THROTTLE_BITS),
                    "throttle_ever": any(v >> (b + 16) & 1 for b in THROTTLE_BITS)}
    try:
        dirs = sorted((root / "sys/class/hwmon").iterdir())
    except OSError:
        dirs = []
    for d in dirs:
        if _read(d / "name") == "rpi_volt":
            alarm = _read(d / "in0_lcrit_alarm")
            if alarm in ("0", "1"):
                # 只知道「現在」電壓夠不夠；降頻、開機以來都不知道
                return {"known": True, "value": None, "undervolt_now": alarm == "1", "undervolt_ever": None,
                        "throttle_now": None, "throttle_ever": None}
    return {"known": False}


def wifi(root: Path = Path("/")) -> dict | None:
    """/proc/net/wireless：第一個無線網卡的訊號（dBm）。沒有無線網卡回 None。"""
    text = _read(root / "proc/net/wireless")
    if not text:
        return None
    for line in text.splitlines()[2:]:
        if ":" not in line:
            continue
        iface, rest = line.split(":", 1)
        parts = rest.split()
        try:
            level = float(parts[2].rstrip("."))
        except (IndexError, ValueError):
            continue
        return {"iface": iface.strip(), "level_dbm": int(level)}
    return None


SIOCGIFADDR = 0x8915


def ipv4(iface: str) -> str | None:
    """網卡的 IPv4 位址（ioctl，不送任何封包）。沒有位址或不是 Linux 回 None。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            packed = fcntl.ioctl(s.fileno(), SIOCGIFADDR, struct.pack("256s", iface.encode()[:15]))
        return socket.inet_ntoa(packed[20:24])
    except OSError:
        return None


def imu_users(root: Path = Path("/"), self_pid: int | None = None) -> list[str]:
    """正在跑、會讀 IMU 的程式（掃 /proc/*/cmdline）。回傳符合的名稱（不含參數，不記錄其他程式）。"""
    me = os.getpid() if self_pid is None else self_pid
    found: list[str] = []
    try:
        entries = list((root / "proc").iterdir())
    except OSError:
        return found
    for d in entries:
        if not d.name.isdigit() or int(d.name) == me:
            continue
        try:
            cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        for name in IMU_USERS:
            if name in cmd and name not in found:
                found.append(name)
    return sorted(found)


# ================================================================ 整合
class Sources:
    """每秒呼叫 `poll()`：walk-status 與程序掃描每次都做；duckd status、Pi 讀值每 `slow_s` 秒一次。"""

    def __init__(self, sockets: list[Path], root: Path = Path("/"), slow_s: float = 2.0,
                 clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 request: Callable[[dict, list[Path]], dict | None] = duckd_request,
                 runner: Callable[[], str | None] | None = _vcgencmd, ip_of: Callable[[str], str | None] = ipv4):
        self.sockets, self.root, self.slow_s = sockets, root, slow_s
        self.clock, self.wall, self.request, self.runner, self.ip_of = clock, wall, request, runner, ip_of
        self._slow_at = -1e9
        self._down_since: float | None = None
        self.snap = Snapshot(wall=wall())

    def poll(self) -> Snapshot:
        now = self.clock()
        s = self.snap
        s.wall = self.wall()
        s.walk = self.request({"cmd": "walk-status"}, self.sockets)
        s.imu_users = imu_users(self.root)
        if now - self._slow_at >= self.slow_s:
            self._slow_at = now
            reply = self.request({"cmd": "status"}, self.sockets)
            s.duckd = reply if reply and reply.get("ok") else None
            s.cpu_temp_c = cpu_temp(self.root)
            s.throttled = throttled(self.root, self.runner)
            s.wifi = wifi(self.root)
            iface = (s.wifi or {}).get("iface")
            s.ip = self.ip_of(iface) if iface else (self.ip_of("eth0") or None)
        if s.duckd is None and s.walk is None:
            self._down_since = now if self._down_since is None else self._down_since
            s.duckd_down_s = now - self._down_since
        else:
            self._down_since = None
            s.duckd_down_s = 0.0
        return s
