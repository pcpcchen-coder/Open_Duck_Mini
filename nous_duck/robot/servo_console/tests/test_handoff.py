"""和 duckd 交接匯流排（調校模式）：對假的 duckd 本機控制介面（mock）與模擬匯流排。不碰硬體。"""
import json
import os
import socket
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from servo_console.bus import MockBus  # noqa: E402
from servo_console.controller import Controller  # noqa: E402
from servo_console.handoff import DuckdHandoff  # noqa: E402
from servo_console.joints import load_joints  # noqa: E402
from servo_console.server import ConsoleApp, serve  # noqa: E402
from servo_console.system import Sensors, SoundPlayer  # noqa: E402
from test_controller import config_file, joints_file  # noqa: E402,F401


class FakeDuckd:
    """假的 duckd（mock）：記下收到的指令；`lend_reply` 可以改成失敗。"""

    def __init__(self, path):
        self.path, self.requests = str(path), []
        self.lend_reply = {"ok": True, "released": True, "was_engaged": True}
        self.reclaim_reply = {"ok": True, "lent": True, "reengaged": True}
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(self.path)
        self.sock.listen(4)
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self):
        """Linux 上另一個執行緒卡在 accept() 時，光 close() 叫不醒它；檔案描述子被下一個測試的伺服器重用後，
        這裡會搶走別人的連線。先 shutdown 再 close。"""
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                req = json.loads(conn.makefile("r").readline())
                self.requests.append(req)
                reply = {"lend_bus": self.lend_reply, "reclaim_bus": self.reclaim_reply}.get(req["cmd"], {"ok": False, "error": "unknown cmd"})
                conn.sendall((json.dumps(reply) + "\n").encode())


@pytest.fixture
def rig(joints_file, config_file, tmp_path):  # noqa: F811
    d = tempfile.mkdtemp(dir="/tmp")
    duck = FakeDuckd(Path(d) / "duckd.sock")
    joints = load_joints(joints_file)
    bus = MockBus([j.servo_id for j in joints])
    users = []
    c = Controller(joints, lambda: bus, config_file, tmp_path / "poses.json", port_users=lambda: list(users), mock=True)
    app = ConsoleApp(c, Sensors(mock=True), SoundPlayer(None, mock=True), None, b"<!doctype html><title>t</title>",
                     handoff=DuckdHandoff(duck.path), redirect_port=8081)
    yield app, c, duck, users
    duck.close()
    app.sensors.close()


def test_connect_asks_duckd_first_and_release_gives_back(rig):
    app, c, duck, _ = rig
    r = app.command("connect", {})
    assert c.connected and duck.requests[0] == {"cmd": "lend_bus", "holder": "舵機控制台", "pid": os.getpid()}
    assert "duckd 已讓出匯流排" in r["handoff"] and app.state()["handoff"]["lent"] is True
    r = app.command("release", {})
    assert not c.connected and duck.requests[-1] == {"cmd": "reclaim_bus", "pid": os.getpid()}
    assert "頭重新出力" in r["handoff"] and app.state()["handoff"]["lent"] is False


def test_duckd_refuses_then_console_does_not_connect(rig):
    app, c, duck, _ = rig
    duck.lend_reply = {"ok": False, "error": "頭沒有在 12 秒內放開匯流排"}
    with pytest.raises(Exception) as e:
        app.command("connect", {})
    assert "duckd 沒有讓出匯流排：頭沒有在 12 秒內放開匯流排" in str(e.value) and not c.connected
    assert [q["cmd"] for q in duck.requests] == ["lend_bus"]


def test_duckd_not_running_blocks_connect(rig):
    app, c, duck, _ = rig
    duck.close()
    os.unlink(duck.path)
    with pytest.raises(Exception) as e:
        app.command("connect", {})
    assert "連不上 duckd" in str(e.value) and "--no-duckd-handoff" in str(e.value) and not c.connected


def test_old_duckd_is_explained(rig):
    app, c, duck, _ = rig
    duck.lend_reply = {"ok": False, "error": "unknown cmd 'lend_bus'"}
    with pytest.raises(Exception) as e:
        app.command("connect", {})
    assert "duckd 是舊版" in str(e.value)


def test_port_still_busy_after_lend_gives_back(rig):
    """duckd 說讓了、但序列埠還被別的程式占著：最後一道防線擋下，並把借來的還回去。"""
    app, c, duck, users = rig
    users.append((4242, "python -m something"))
    with pytest.raises(Exception) as e:
        app.command("connect", {})
    assert "正被其他程式使用" in str(e.value) and not c.connected
    assert [q["cmd"] for q in duck.requests] == ["lend_bus", "reclaim_bus"]


def test_reclaim_failure_is_reported_not_hidden(rig):
    app, c, duck, _ = rig
    app.command("connect", {})
    duck.reclaim_reply = {"ok": False, "error": "收回了，但重新接手頭部失敗：舵機沒回應"}
    r = app.command("release", {})
    assert "重新接手頭部失敗" in r["handoff"] and app.state()["handoff"]["last"]["ok"] is False


def test_estop_needs_no_duckd(rig):
    app, c, duck, _ = rig
    app.command("connect", {})
    app.command("estop", {})
    assert c.estop_reason and [q["cmd"] for q in duck.requests] == ["lend_bus"]


def test_lan_visitor_is_redirected_but_local_proxy_gets_page(rig):
    app, *_ = rig
    httpd = serve(app, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_address[1]}/") as r:
            assert r.status == 200 and b"<title>" in r.read()  # 本機（設定頁轉發）照舊拿到頁面
        from servo_console import server as srv  # 區網來的：導到設定頁
        assert srv._loopback("127.0.0.1") and not srv._loopback("192.168.1.20")
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_redirect_for_lan_visitor(rig, monkeypatch):
    import http.client

    from servo_console import server as srv
    app, *_ = rig
    monkeypatch.setattr(srv, "_loopback", lambda addr: False)  # 假裝是區網來的
    httpd = serve(app, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1])
        conn.request("GET", "/", headers={"Host": "duck-pi4.local:8080"})
        r = conn.getresponse()
        assert r.status == 302 and r.getheader("Location") == "http://duck-pi4.local:8081/#sec-console"
        conn.request("GET", "/api/state", headers={"Host": "duck-pi4.local:8080"})
        assert conn.getresponse().status == 200  # API 照舊（安全規則在伺服器端，沒有變少）
    finally:
        httpd.shutdown()
        httpd.server_close()
