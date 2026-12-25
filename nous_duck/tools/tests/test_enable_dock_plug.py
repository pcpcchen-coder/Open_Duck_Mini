"""enable_dock_plug.py：假中控（本機 HTTP，mock）、暫存資料夾。不碰真的中控、插座、Nous 設定。"""
import json
import stat
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import enable_dock_plug as tool  # noqa: E402

TOKEN = "mock-token"


def device(name="mock-plug", id_="mock-id-1", watts=11.9):
    return {"name": name, "id": id_, "telemetry": {"metrics": [{"key": "power_usage", "unit": "W", "value": watts}]}}


@pytest.fixture
def hub():
    seen, items = [], [device(), device("mock-other", "mock-id-2")]

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.command, self.path))
            ok = self.headers["Authorization"] == f"Bearer {TOKEN}"
            self.send_response(200 if ok else 401)
            self.end_headers()
            self.wfile.write(json.dumps({"items": items} if ok else {}).encode())

        do_POST = do_GET

        def log_message(self, *_):
            pass

    s = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_port}", seen, items
    s.shutdown()
    s.server_close()


@pytest.fixture
def go(tmp_path, hub):
    (tmp_path / "nous").mkdir()
    (tmp_path / "conf").mkdir()
    (tmp_path / "nous" / "package.json").write_text("{}")
    (tmp_path / "token").write_text(TOKEN + "\n")

    def run(*extra, name="mock-plug"):
        return tool.main(["--name", name, "--token-file", str(tmp_path / "token"), "--nous-dir", str(tmp_path / "nous"),
                          "--config-dir", str(tmp_path / "conf"), "--hub", hub[0], *extra])

    run.env, run.conf = tmp_path / "nous" / ".env", tmp_path / "conf" / "duck" / "dock-plug.json"
    return run


def test_writes_both_files_privately_and_prints_no_secrets(go, hub, capsys):
    assert go() == 0
    assert go.env.read_text() == f"SMARTHOME_URL={hub[0]}\nSMARTHOME_TOKEN={TOKEN}\nNOUS_DUCK_DOCK_PLUG=on\n"
    assert json.loads(go.conf.read_text()) == {"device_id": "mock-id-1"}
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in (go.env, go.conf))
    assert hub[1] == [("GET", "/api/v1/devices")]  # 只讀清單，沒有別的請求
    out = "".join(capsys.readouterr())
    assert "11.9 W" in out and TOKEN not in out and "mock-id-1" not in out


def test_keeps_other_settings_and_can_run_twice(go):
    go.env.write_text("# 註解\nOTHER=1\nNOUS_DUCK_DOCK_PLUG=on\n")
    go.conf.parent.mkdir()
    go.conf.write_text('{"consecutive": 3}')
    assert go() == 0 and go() == 0
    text = go.env.read_text()
    assert text.startswith("# 註解\nOTHER=1\n") and text.count("NOUS_DUCK_DOCK_PLUG") == 1 and text.count("SMARTHOME_TOKEN") == 1
    assert json.loads(go.conf.read_text()) == {"consecutive": 3, "device_id": "mock-id-1"}


def test_different_values_are_not_overwritten_without_replace(go):
    go.env.write_text("SMARTHOME_URL=http://127.0.0.1:1\n")
    assert go() == 1
    assert go.env.read_text() == "SMARTHOME_URL=http://127.0.0.1:1\n" and not go.conf.exists()
    assert go("--replace") == 0
    assert go.env.read_text().count("SMARTHOME_URL") == 1
    go.conf.write_text('{"device_id": "mock-old"}')
    assert go() == 1 and "mock-old" in go.conf.read_text()


@pytest.mark.parametrize("bad", ["none", "twice", "no_power", "bad_id", "token"])
def test_refuses_and_changes_nothing(go, hub, tmp_path, bad):
    items = hub[2]
    if bad == "twice":
        items.append(device(id_="mock-id-3"))
    elif bad == "no_power":
        items[0]["telemetry"] = None
    elif bad == "bad_id":
        items[0]["id"] = ".."
    elif bad == "token":
        (tmp_path / "token").write_text("wrong")
    assert go(name="沒有這台" if bad == "none" else "mock-plug") == 1
    assert not go.env.exists() and not go.conf.exists()


def test_token_never_leaves_this_machine():
    with pytest.raises(tool.Stop):
        tool.fetch_devices("http://192.0.2.1:8788", TOKEN)
