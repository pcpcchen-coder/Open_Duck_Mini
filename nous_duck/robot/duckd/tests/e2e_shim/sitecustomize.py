"""只給 `errand_world.py` 用：讓**真的** `python -m duck_nav.tapgo` 子行程用測試的時鐘與臨時 UDP 埠，程式與參數一個字都不改。

`time.monotonic()` 回測試的時間；`time.sleep(dt)` 請測試把世界往前推 dt 秒。沒有設環境變數就什麼都不做。
"""
import json
import os
import socket
import time

_path = os.environ.get("DUCK_E2E_CLOCK")
if _path:
    _s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    _s.connect(_path)
    _r = _s.makefile("r")

    def _ask(dt: float) -> float:
        _s.sendall(f"{dt!r}\n".encode())
        line = _r.readline()
        if not line:
            raise SystemExit("測試的時鐘不見了")
        return float(line)

    _now = [_ask(0.0)]

    def _sleep(dt: float) -> None:
        _now[0] = _ask(max(float(dt), 0.0))

    time.monotonic = lambda: _now[0]
    time.sleep = _sleep

    _ports = {int(k): v for k, v in json.loads(os.environ["DUCK_E2E_PORTS"]).items()}
    _bind, _sendto = socket.socket.bind, socket.socket.sendto

    def _map(addr):
        return (addr[0], _ports.get(addr[1], addr[1])) if isinstance(addr, tuple) else addr

    socket.socket.bind = lambda self, addr: _bind(self, _map(addr))
    socket.socket.sendto = lambda self, data, *a: _sendto(self, data, *a[:-1], _map(a[-1]))
