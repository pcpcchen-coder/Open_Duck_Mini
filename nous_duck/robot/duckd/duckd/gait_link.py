"""duckd ↔ 步態 host 的本機通道（ADR-0022 §2.3）：UNIX datagram，每則一個 JSON 物件。

- duckd → 步態 host：`lease`（每 0.1 s）、`walk`、`stop`、`resume`、`estop`、`finish`。
- 步態 host → duckd：`status`（每 0.1 s）、`bye`。
- 雙方 0.5 s 沒收到對方的訊息就當作對方不在（`LEASE_S`）。

格式不對的訊息丟掉並計數，不丟例外（通道的另一端可能是別的版本，不能讓步態迴圈因此停下來）。
"""
from __future__ import annotations

import json
import math
import os
import socket
from pathlib import Path

LEASE_S = 0.5
PERIOD_S = 0.1
MAX_BYTES = 2048
DUCKD_SOCK = "gait-duckd.sock"
HOST_SOCK = "gait-host.sock"
PIDFILE = "gait.pid"

TO_HOST = ("lease", "walk", "stop", "resume", "estop", "finish")
TO_DUCKD = ("status", "bye")
WALK_TTL_MAX_MS = 3000


class LinkError(ValueError):
    pass


def _num(v, name: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise LinkError(f"{name} 要是有限的數字")
    return float(v)


def validate(msg: object, allowed: tuple[str, ...]) -> dict:
    """檢查一則訊息；不合格丟 LinkError。回傳整理過的訊息。"""
    if not isinstance(msg, dict):
        raise LinkError("訊息要是 JSON 物件")
    kind = msg.get("kind")
    if kind not in allowed:
        raise LinkError(f"不認得的 kind {kind!r}")
    out = dict(msg)
    if kind == "walk":
        for k in ("vx", "vy", "yaw"):
            out[k] = _num(msg.get(k, 0.0), k)
        ttl = msg.get("ttl_ms")
        if isinstance(ttl, bool) or not isinstance(ttl, int) or not 50 <= ttl <= WALK_TTL_MAX_MS:
            raise LinkError(f"ttl_ms 要是 50～{WALK_TTL_MAX_MS} 的整數")
    elif kind in ("estop", "bye", "finish"):
        out["reason"] = str(msg.get("reason", ""))[:120]
    if "seq" in msg and (isinstance(msg["seq"], bool) or not isinstance(msg["seq"], int)):
        raise LinkError("seq 要是整數")
    return out


def encode(msg: dict) -> bytes:
    data = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(data) > MAX_BYTES:
        raise LinkError(f"訊息太大（{len(data)} bytes）")
    return data


class Endpoint:
    """一端：綁自己的路徑，送到對方的路徑。非阻塞收；對方不在時送出失敗只計數。"""

    def __init__(self, own: Path, peer: Path, allowed_in: tuple[str, ...]):
        self.own, self.peer, self.allowed_in = Path(own), Path(peer), allowed_in
        if self.own.exists():
            self.own.unlink()
        self.own.parent.mkdir(parents=True, exist_ok=True)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        old = os.umask(0o177)
        try:
            self.sock.bind(str(self.own))
        finally:
            os.umask(old)
        self.sock.setblocking(False)
        self.sent = self.send_failed = self.received = self.invalid = 0
        self._seq = 0

    def send(self, msg: dict) -> bool:
        self._seq += 1
        msg = {**msg, "seq": self._seq}
        try:
            self.sock.sendto(encode(msg), str(self.peer))
        except OSError:
            self.send_failed += 1
            return False
        self.sent += 1
        return True

    def recv_all(self) -> list[dict]:
        out = []
        while True:
            try:
                data = self.sock.recv(MAX_BYTES + 1)
            except BlockingIOError:
                return out
            except OSError:
                return out
            try:
                if len(data) > MAX_BYTES:
                    raise LinkError("太大")
                out.append(validate(json.loads(data.decode("utf-8")), self.allowed_in))
                self.received += 1
            except (LinkError, ValueError, UnicodeDecodeError):
                self.invalid += 1

    def close(self) -> None:
        self.sock.close()
        try:
            self.own.unlink()
        except OSError:
            pass


def duckd_endpoint(run_dir: Path) -> Endpoint:
    return Endpoint(Path(run_dir) / DUCKD_SOCK, Path(run_dir) / HOST_SOCK, TO_DUCKD)


def host_endpoint(run_dir: Path) -> Endpoint:
    return Endpoint(Path(run_dir) / HOST_SOCK, Path(run_dir) / DUCKD_SOCK, TO_HOST)
