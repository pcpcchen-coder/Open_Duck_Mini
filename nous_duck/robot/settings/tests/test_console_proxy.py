"""舵機控制台整合進設定頁（ADR-0019 補充 2026-12-03）：轉發、匯流排交接、全部緊急停止。

控制台是真的 `servo_console`（模擬匯流排，mock）、duckd 是假的本機控制介面（mock）。不碰硬體。
"""
import http.client
import json
import os
import socket
import sys
import tempfile
import threading
from pathlib import Path

import pytest

ROBOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROBOT / "servo_console"))
sys.path.insert(0, str(ROBOT / "servo_console" / "tests"))

from duck_settings.console_proxy import ConsoleProxy  # noqa: E402
from duck_settings.server import SettingsApp, serve  # noqa: E402
from servo_console.bus import MockBus  # noqa: E402
from servo_console.controller import Controller  # noqa: E402
from servo_console.handoff import DuckdHandoff  # noqa: E402
from servo_console.joints import load_joints  # noqa: E402
from servo_console.server import ConsoleApp  # noqa: E402
from servo_console.server import serve as console_serve  # noqa: E402
from servo_console.system import Sensors, SoundPlayer  # noqa: E402
from test_controller import config_file, joints_file  # noqa: E402,F401

PAGE = b"<!doctype html><title>console</title>"


class FakeDuckd:
    """假的 duckd 本機控制介面（mock）：status、estop、lend_bus、reclaim_bus。"""

    def __init__(self, path):
        self.path, self.requests, self.lent = str(path), [], None
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(self.path)
        self.sock.listen(8)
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
                cmd = req["cmd"]
                if cmd == "status":
                    reply = {"ok": True, "engaged": self.lent is None, "connected": False, "state": {"mode": "limp", "mock": True},
                             "bus_lent": self.lent}
                elif cmd == "estop":
                    reply = {"ok": True}
                elif cmd == "lend_bus":
                    self.lent = {"holder": req["holder"], "pid": req["pid"]}
                    reply = {"ok": True, "released": True, "was_engaged": True}
                elif cmd == "reclaim_bus":
                    self.lent = None
                    reply = {"ok": True, "lent": True, "reengaged": True}
                else:
                    reply = {"ok": False, "error": f"unknown cmd {cmd!r}"}
                conn.sendall((json.dumps(reply, ensure_ascii=False) + "\n").encode())


@pytest.fixture
def rig(store, joints_file, config_file, tmp_path):  # noqa: F811
    d = tempfile.mkdtemp(dir="/tmp")
    duck = FakeDuckd(os.path.join(d, "duckd.sock"))
    joints = load_joints(joints_file)
    bus = MockBus([j.servo_id for j in joints])
    c = Controller(joints, lambda: bus, config_file, tmp_path / "poses.json", mock=True)
    capp = ConsoleApp(c, Sensors(mock=True), SoundPlayer(None, mock=True), None, PAGE, handoff=DuckdHandoff(duck.path))
    chttpd = console_serve(capp, "127.0.0.1", 0)
    threading.Thread(target=chttpd.serve_forever, daemon=True).start()
    app = SettingsApp(store, service_runner=lambda u: "active", duckd_sockets=(Path(duck.path),),
                      console=ConsoleProxy(f"http://127.0.0.1:{chttpd.server_address[1]}"))
    httpd = serve(app, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]

    def req(method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        h = {"Host": f"127.0.0.1:{port}"}
        if body is not None:
            h.update({"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}", "X-Duck-Token": ""})
        h.update(headers or {})
        conn.request(method, path, body=None if body is None else json.dumps(body), headers=h)
        r = conn.getresponse()
        raw = r.read()
        try:
            data = json.loads(raw)
        except ValueError:
            data = raw
        return r.status, data, r

    yield req, capp, c, duck, store, chttpd
    httpd.shutdown()
    chttpd.shutdown()
    duck.close()
    capp.sensors.close()


def test_console_page_is_served_same_origin(rig):
    req, *_ = rig
    st, body, r = req("GET", "/console/")
    assert st == 200 and body == PAGE and r.getheader("X-Frame-Options") == "SAMEORIGIN"
    st, _, r = req("GET", "/console")
    assert st == 301 and r.getheader("Location") == "/console/"
    st, page, r = req("GET", "/")
    assert "frame-src 'self'" in r.getheader("Content-Security-Policy")


def test_state_is_forwarded(rig):
    req, *_ = rig
    st, data, _ = req("GET", "/console/api/state")
    assert st == 200 and data["ok"] and data["handoff"]["enabled"] is True and data["connected"] is False


def test_tuning_mode_hands_bus_over_and_back(rig):
    req, capp, c, duck, store, _ = rig
    st, data, _ = req("POST", "/console/api/connect", {})
    assert st == 200 and c.connected and "duckd 已讓出匯流排" in data["handoff"]
    assert [q["cmd"] for q in duck.requests if q["cmd"] != "status"] == ["lend_bus"]
    st, data, _ = req("POST", "/console/api/release", {})
    assert st == 200 and not c.connected and "頭重新出力" in data["handoff"]
    assert duck.lent is None
    log = [json.loads(x) for x in (store.directory / "changes.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(e["event"], e["from"]) for e in log] == [("console_connect", "127.0.0.1"), ("console_release", "127.0.0.1")]


def test_console_posts_need_page_headers(rig):
    req, _, c, *_ = rig
    st, data, _ = req("POST", "/console/api/estop", {}, headers={"Origin": "http://evil.example"})
    assert st == 403 and not c.estop_reason
    # 沒帶 X-Duck-Token 標頭（跨站的表單送不出這個標頭）：擋下
    conn_port = req.__closure__  # noqa: F841
    import http.client as hc
    st2 = None
    for cell in req.__closure__:
        if isinstance(cell.cell_contents, int):
            conn = hc.HTTPConnection("127.0.0.1", cell.cell_contents)
            conn.request("POST", "/console/api/estop", body="{}", headers={"Host": f"127.0.0.1:{cell.cell_contents}", "Content-Type": "application/json"})
            st2 = conn.getresponse().status
    assert st2 == 403 and not c.estop_reason
    st, data, _ = req("POST", "/console/api/estop", {})
    assert st == 200 and c.estop_reason


def test_console_down_is_reported(store):
    app = SettingsApp(store, console=ConsoleProxy("http://127.0.0.1:9"))
    httpd = serve(app, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1])
        conn.request("GET", "/console/api/state", headers={"Host": "127.0.0.1"})
        r = conn.getresponse()
        assert r.status == 502 and "duck-console" in json.loads(r.read())["error"]
    finally:
        httpd.shutdown()


def test_estop_all_when_console_holds_bus(rig):
    req, capp, c, duck, store, _ = rig
    req("POST", "/console/api/connect", {})
    st, r, _ = req("POST", "/api/estop_all", {}, headers={"X-Duck-Settings": "1"})
    assert st == 200 and r["console"]["ok"] is True and r["duckd"]["ok"] is True and c.estop_reason
    assert r["stopped_any"] and not r["failed_any"] and "duckd-ctl clear-estop" in r["clear_hint"]
    assert any(q["cmd"] == "estop" for q in duck.requests)


def test_estop_all_does_not_make_console_grab_bus(rig):
    """控制台沒連著匯流排：不叫它停（它會自己開序列埠，跟 duckd 互搶）；只叫 duckd。"""
    req, capp, c, duck, *_ = rig
    st, r, _ = req("POST", "/api/estop_all", {}, headers={"X-Duck-Settings": "1"})
    assert r["console"]["ok"] is None and "沒連著匯流排" in r["console"]["message"] and r["reached_any"]
    assert r["duckd"]["ok"] is True and not c.estop_reason and not c.connected


def test_estop_all_reports_when_nobody_stopped(store):
    app = SettingsApp(store, duckd_sockets=(Path("/tmp/nope-duckd.sock"),), console=ConsoleProxy("http://127.0.0.1:9"))
    r = app.estop_all("127.0.0.1")
    assert r["stopped_any"] is False and r["reached_any"] is False
    assert r["duckd"]["message"] == "duckd 沒在跑：沒有送到" and r["console"]["message"] == "控制台沒在跑：沒有送到"


def test_console_dying_mid_response_is_502_not_empty(store):
    """控制台在回應途中斷線（只送了一半）：回 502 與說明，不是斷成空回應。"""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def half():
        conn, _ = srv.accept()
        conn.recv(4096)
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 1000\r\n\r\n{\"ok\": tr")
        conn.close()

    threading.Thread(target=half, daemon=True).start()
    st, raw, _ = ConsoleProxy(f"http://127.0.0.1:{srv.getsockname()[1]}").forward("GET", "/api/state", None, {})
    srv.close()
    assert st == 502 and "duck-console" in json.loads(raw)["error"]
