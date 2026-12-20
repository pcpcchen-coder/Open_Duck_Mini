"""鴨子的家（duck_nav/homebase.py）：貼牆、起點、家附近的目的地、檢查、覆蓋檔、命令列。只用合成地圖（fixture）。"""

import io
import json
import math
import os
import shutil
import socket
import stat
import threading

import pytest

from duck_nav import homebase as H
from duck_nav.mapfile import MapError, load_map, parse_map

from conftest import MAP_PATH


@pytest.fixture
def tmp_map(tmp_path):
    p = tmp_path / "home.duckmap.json"
    shutil.copy(MAP_PATH, p)
    return p


def _run(argv, capsys):
    code = H.main(argv)
    return code, json.loads(capsys.readouterr().out)


def test_home_path_next_to_map():
    assert H.home_path("/x/home.duckmap.json").name == "home.home.json"
    assert H.home_path("/x/foo.json").name == "foo.home.json"


def test_snaps_to_nearest_wall_and_faces_away(home):
    r = H.evaluate(home, 0.3, 2.2)  # 客廳西牆旁
    assert r.ok, r.errors
    wx, wy, f = r.dock_wall
    assert abs(wx) < 0.02 and wy == pytest.approx(2.2) and f == pytest.approx(0.0)
    k = H.DOCK_DEPTH_M + H.START_GAP_M
    assert r.start == pytest.approx((wx + k, wy, 0.0))
    assert r.home_spot == pytest.approx(r.start)  # 起點本身可以當目的地
    assert all(r.reachable.values()) and set(r.reachable) == set(home.places) - {home.dock.place}  # 舊充電座地點不列


def test_given_yaw_searches_wall_behind(home):
    r = H.evaluate(home, 2.0, 0.3, math.pi / 2)  # 南牆旁、面朝北
    assert r.ok, r.errors
    assert r.dock_wall[1] == pytest.approx(0.0, abs=0.02) and r.dock_wall[2] == pytest.approx(math.pi / 2)


@pytest.mark.parametrize("at,code", [((2.0, 1.5), "no_wall"), ((3.2, 0.5), "on_obstacle"), ((9.0, 9.0), "outside_map")])
def test_rejects_bad_spots(home, at, code):
    r = H.evaluate(home, *at)
    assert not r.ok and r.errors[0]["code"] == code and r.errors[0]["message"]


def test_dock_footprint_on_obstacle_rejected(home):
    # 合成的家原本的充電座（結構）就在西牆 y = 1.5：再放一座會壓到它
    r = H.evaluate(home, 0.3, 1.5)
    assert not r.ok and "dock_overlaps_obstacle" in [e["code"] for e in r.errors]


def _zone_map(home_doc_zone):
    doc = json.loads(MAP_PATH.read_text(encoding="utf-8"))
    doc["zones"].append(home_doc_zone)
    return doc


def test_start_in_zone_margin_uses_nearby_home_spot():
    # 起點旁放一塊禁區（模擬「沒掃到的區域」）：起點不能當目的地，改用附近的點
    doc = _zone_map({"id": "unknown_test", "kind": "no_go", "rect": [0.9, 2.2, 1.4, 2.6]})
    m = parse_map(doc)
    r = H.evaluate(m, 0.3, 2.2)
    assert [w["code"] for w in r.warnings] == ["start_in_zone_margin"]
    assert r.ok, r.errors
    assert r.home_spot is not None and r.home_spot[:2] != pytest.approx(r.start[:2])
    cm = H.cost_map(m)
    assert not cm.forbidden_xy(*r.home_spot[:2])
    assert math.hypot(r.home_spot[0] - r.start[0], r.home_spot[1] - r.start[1]) <= H.SPOT_SEARCH_M


def test_dock_in_zone_rejected():
    doc = _zone_map({"id": "unknown_test", "kind": "no_go", "rect": [0.0, 2.0, 0.3, 2.4]})
    r = H.evaluate(parse_map(doc), 0.5, 2.2, 0.0)
    assert not r.ok and "dock_in_zone" in [e["code"] for e in r.errors]


def test_unreachable_place_reported():
    doc = json.loads(MAP_PATH.read_text(encoding="utf-8"))
    doc["places"].append({"id": "near_stairs", "room": "hallway", "pose": [5.9, 3.5]})  # 樓梯禁區的保留邊界內
    r = H.evaluate(parse_map(doc), 0.3, 2.2)
    assert not r.ok and r.reachable["near_stairs"] is False
    e = [e for e in r.errors if e["code"] == "unreachable"][0]
    assert "near_stairs" in e["message"] and "禁區" in e["message"] and e["detail"]["place"] == "near_stairs"


# ---------------------------------------------------------------- 覆蓋檔與執行器


def test_set_writes_overlay_0600_and_backup(tmp_map, capsys):
    code, out = _run(["set", "--map", str(tmp_map), "--at", "0.3,2.2", "--no-duckd-check"], capsys)
    assert code == 0 and out["written"] and out["ok"]
    hp = H.home_path(tmp_map)
    assert stat.S_IMODE(os.stat(hp).st_mode) == 0o600
    d = json.loads(hp.read_text())
    assert d["format"] == "duck-home" and d["map_version"] == load_map(tmp_map).map_version
    code, out = _run(["set", "--map", str(tmp_map), "--at", "2.0,0.3", "--no-duckd-check"], capsys)
    assert code == 0
    baks = list(tmp_map.parent.glob(hp.name + ".bak-*"))
    assert len(baks) == 1 and stat.S_IMODE(os.stat(baks[0]).st_mode) == 0o600
    assert json.loads(baks[0].read_text())["start"] == d["start"]
    # 地圖本體沒被改
    assert tmp_map.read_bytes() == MAP_PATH.read_bytes()


def test_set_refuses_failed_check_and_writes_nothing(tmp_map, capsys):
    code, out = _run(["set", "--map", str(tmp_map), "--at", "2.0,1.5", "--no-duckd-check"], capsys)
    assert code == 1 and out["written"] is False and not H.home_path(tmp_map).exists()


def test_runner_loader_applies_overlay(tmp_map, capsys):
    _run(["set", "--map", str(tmp_map), "--at", "0.3,2.2", "--no-duckd-check"], capsys)
    m, used = H.load_map_with_home(tmp_map)
    assert used == H.home_path(tmp_map)
    d = json.loads(used.read_text())
    s, sp = m.places["start"], m.places["home_spot"]
    assert (s.x, s.y, s.yaw) == pytest.approx(tuple(d["start"])) and s.room == "living_room"
    assert (sp.x, sp.y) == pytest.approx(tuple(d["home_spot"][:2]))
    m2, used2 = H.load_map_with_home(MAP_PATH)  # 沒有覆蓋檔：照原樣
    assert used2 is None and "start" not in m2.places


def test_overlay_for_other_map_version_refused(tmp_map, capsys):
    _run(["set", "--map", str(tmp_map), "--at", "0.3,2.2", "--no-duckd-check"], capsys)
    doc = json.loads(tmp_map.read_text())
    doc["map_version"] = "something-else"
    tmp_map.write_text(json.dumps(doc))
    with pytest.raises(MapError):
        H.load_map_with_home(tmp_map)
    code, out = _run(["show", "--map", str(tmp_map)], capsys)
    assert code == 0 and out["home"] is None and out["warnings"][0]["code"] == "map_version_mismatch"


def test_runner_cli_uses_overlay_start(tmp_map, capsys):
    from duck_nav.runner import main as runner_main

    _run(["set", "--map", str(tmp_map), "--at", "0.3,2.2", "--no-duckd-check"], capsys)
    # duckd 不存在：執行器會在 begin 之後的第一拍失敗，但要先成功載入覆蓋檔、印出套用訊息
    rc = runner_main(["--map", str(tmp_map), "--socket", str(tmp_map.parent / "no.sock"), "--start", "start",
                      "--state-dir", str(tmp_map.parent / "state"), "go", "home_spot"])
    err = capsys.readouterr().err
    assert "套用鴨子的家" in err and rc != 2


# ---------------------------------------------------------------- show、serve、duckd


def test_show_geometry(tmp_map, capsys):
    code, out = _run(["show", "--map", str(tmp_map)], capsys)
    g = out["geometry"]
    assert code == 0 and out["home"] is None and g["synthetic"] is True
    assert len(g["grid"]["rows"]) == g["grid"]["height"] and len(g["grid"]["rows"][0]) == g["grid"]["width"]
    assert {z["id"] for z in g["zones"]} >= {"stairs_hall_east"} and g["dock_size_m"]["depth"] == H.DOCK_DEPTH_M
    _run(["set", "--map", str(tmp_map), "--at", "0.3,2.2", "--no-duckd-check"], capsys)
    code, out = _run(["show", "--map", str(tmp_map)], capsys)
    assert out["home"]["start"] and len(out["home"]["dock_outline"]) == 4


def test_serve_answers_one_line_per_request(home):
    inp = io.StringIO('{"at": [0.3, 2.2], "id": 1}\n\n{"at": [2.0, 1.5]}\n{"at": "x"}\nnot json\n')
    out = io.StringIO()
    assert H._serve(home, inp, out) == 0
    lines = [json.loads(s) for s in out.getvalue().splitlines()]
    assert [ln["ok"] for ln in lines] == [True, False, False, False]
    assert lines[0]["id"] == 1 and lines[1]["errors"][0]["code"] == "no_wall"
    assert lines[2]["error"]["code"] == "bad_input" and lines[3]["error"]["code"] == "bad_input"


def test_bad_cli_input(tmp_map, capsys):
    assert _run(["check", "--map", str(tmp_map)], capsys)[0] == 2
    assert _run(["check", "--map", str(tmp_map), "--at", "1,2,3,4"], capsys)[0] == 2
    assert _run(["check", "--map", str(tmp_map.parent / "nope.json"), "--at", "1,2"], capsys)[0] == 2


class _FakeDuckdSocket:
    def __init__(self, path, reply):
        self.path, self.reply = str(path), reply
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(self.path)
        self.srv.listen(4)
        self.t = threading.Thread(target=self._loop, daemon=True)
        self.t.start()

    def _loop(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            with c:
                c.recv(65536)
                c.sendall((json.dumps(self.reply) + "\n").encode())

    def close(self):
        self.srv.close()


@pytest.fixture
def short_dir():
    import tempfile

    d = tempfile.mkdtemp(prefix="hb", dir="/tmp")  # unix socket 路徑有長度上限
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.mark.parametrize("owner,ok", [({"source": "mission"}, False), ({"source": "operator"}, True), (None, True)])
def test_set_asks_duckd_whether_mission_running(tmp_map, capsys, short_dir, owner, ok):
    sock = os.path.join(short_dir, "d.sock")
    fake = _FakeDuckdSocket(sock, {"ok": True, "state": "ready", "owner": owner})
    try:
        code, out = _run(["set", "--map", str(tmp_map), "--at", "0.3,2.2", "--socket", sock], capsys)
    finally:
        fake.close()
    assert out["written"] is ok and H.home_path(tmp_map).exists() is ok
    if not ok:
        assert code == 1 and out["errors"][-1]["code"] == "mission_running"


def test_set_refuses_when_duckd_unreachable(tmp_map, capsys, short_dir):
    code, out = _run(["set", "--map", str(tmp_map), "--at", "0.3,2.2", "--socket", os.path.join(short_dir, "none.sock")], capsys)
    assert code == 1 and out["errors"][-1]["code"] == "duckd_unreachable" and not H.home_path(tmp_map).exists()


# ---------------------------------------------------------------- 覆蓋檔壞掉（2026-12-20 Pi 斷電出現 0 byte 設定檔）

BROKEN = {
    "empty": "",
    "bad_json": '{"format": "duck-home", "format_versi',
    "missing_field": '{"format": "duck-home", "format_version": 1, "map_version": "synthetic-home-1", "start": [1, 1, 0]}',
    "wrong_type": '{"format": "duck-home", "format_version": 1, "map_version": "synthetic-home-1", '
                  '"dock_wall": "x", "start": [1, 1, 0], "home_spot": [1, 1, 0]}',
}


@pytest.fixture(params=sorted(BROKEN))
def broken_map(request, tmp_map):
    H.home_path(tmp_map).write_text(BROKEN[request.param], encoding="utf-8")
    return tmp_map


def test_show_still_gives_map_when_overlay_broken(broken_map, capsys):
    code, out = _run(["show", "--map", str(broken_map)], capsys)
    assert code == 0 and out["ok"] and out["home"] is None and out["geometry"]["grid"]["rows"]
    w = out["warnings"][0]
    assert w["code"] == "home_file_unreadable" and "重新放一次" in w["message"]
    assert "format_versi" not in w["message"]  # 不帶檔案內容


def test_check_and_serve_ignore_broken_overlay(broken_map, capsys):
    code, out = _run(["check", "--map", str(broken_map), "--at", "0.3,2.2"], capsys)
    assert code == 0 and out["ok"]
    m = load_map(broken_map)
    o = io.StringIO()
    H._serve(m, io.StringIO('{"at": [0.3, 2.2]}\n'), o)
    assert json.loads(o.getvalue())["ok"]


def test_set_overwrites_broken_overlay_after_backup(broken_map, capsys):
    hp = H.home_path(broken_map)
    before = hp.read_text(encoding="utf-8")
    code, out = _run(["set", "--map", str(broken_map), "--at", "0.3,2.2", "--no-duckd-check"], capsys)
    assert code == 0 and out["written"] and out["changed"] is True
    assert H.read_home(hp)["start"] == out["start"]
    baks = list(broken_map.parent.glob(hp.name + ".bak-*"))
    assert len(baks) == 1 and baks[0].read_text(encoding="utf-8") == before


def test_runner_refuses_broken_overlay(broken_map, capsys):
    from duck_nav.runner import main as runner_main

    rc = runner_main(["--map", str(broken_map), "--socket", str(broken_map.parent / "no.sock"), "--pose", "1.6,1.5,1.57",
                      "go", "hallway"])
    assert rc == 2 and "讀不了" in capsys.readouterr().err
    with pytest.raises(ValueError):
        H.load_map_with_home(broken_map)


def test_set_reports_changed_and_readback(tmp_map, capsys):
    _, first = _run(["set", "--map", str(tmp_map), "--at", "0.3,2.2", "--no-duckd-check"], capsys)
    _, same = _run(["set", "--map", str(tmp_map), "--at", "0.3,2.2", "--no-duckd-check"], capsys)
    _, moved = _run(["set", "--map", str(tmp_map), "--at", "2.0,0.3", "--no-duckd-check"], capsys)
    assert first["changed"] is True and same["changed"] is False and moved["changed"] is True
    assert all(o["written"] for o in (first, same, moved))


def test_set_readback_mismatch_is_not_written(tmp_map, capsys, monkeypatch):
    real = H.read_home
    calls = {"n": 0}

    def flaky(path):
        calls["n"] += 1
        d = real(path)
        if calls["n"] == 2 and d is not None:  # 第 2 次是寫入後的回讀：假裝讀回來不一樣
            d = dict(d, start=[0.0, 0.0, 0.0])
        return d

    monkeypatch.setattr(H, "read_home", flaky)
    code, out = _run(["set", "--map", str(tmp_map), "--at", "0.3,2.2", "--no-duckd-check"], capsys)
    assert code == 1 and out["written"] is False and out["errors"][-1]["code"] == "write_verify_failed"


def test_atomic_write_fsyncs_directory(tmp_path, monkeypatch):
    seen = []
    real = os.fsync
    monkeypatch.setattr(H.os, "fsync", lambda fd: (seen.append(fd), real(fd)))
    H._atomic_write(tmp_path / "x.json", "{}\n")
    assert len(seen) == 2  # 檔案一次、目錄一次


def test_set_refuses_while_mission_lock_held(tmp_map, capsys, tmp_path):
    """任務拿著鎖（ADR-0030 §4.4）：就算還沒送出第一筆 drive-cmd（duckd 的 owner 還是空的），set 也不寫。"""
    from duck_nav.tapgo import mission_lock

    state = tmp_path / "state"
    with mission_lock(state):
        code, out = _run(["set", "--map", str(tmp_map), "--at", "0.3,2.2", "--no-duckd-check", "--state-dir", str(state)], capsys)
    assert code == 1 and out["errors"][-1]["code"] == "mission_running" and not H.home_path(tmp_map).exists()
    code, out = _run(["set", "--map", str(tmp_map), "--at", "0.3,2.2", "--no-duckd-check", "--state-dir", str(state)], capsys)
    assert code == 0 and out["written"]
