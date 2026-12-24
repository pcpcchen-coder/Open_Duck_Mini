"""地點 ID 清單（duck-link `places`）。地圖與地點都是合成的（mock）；最後一組開真的 tapgo 子行程。沒有上 Pi。"""
import json
import sys
from pathlib import Path

import pytest
from conftest import make_harness

from duckd.voice_mission import NavConfig, default_check

NAV = Path(__file__).resolve().parents[2] / "navigation"
OK = {"ok": True, "places": ["room_a", "room_b"], "home": True, "mock": False}


@pytest.fixture
def rig(tmp_path):
    m = tmp_path / "secret_name.duckmap.json"
    m.write_text("{}")
    h = make_harness()
    h.jobs, h.cmds, h.out = [], [], dict(OK)
    ms = h.core.missions
    ms.cfg = NavConfig(python="/nav/python", map_path=m)
    ms.starter = h.jobs.append  # 背景工作先放著，測試決定什麼時候做完

    def check(cmd, env=None):
        h.cmds.append(cmd)
        return h.out

    ms.check = check
    h.map = m
    return h


def ask(h, rid):
    h.raw({"type": "command", "request_id": rid, "action": "places", "ttl_ms": 2000, "params": {}})


def acks(h, rid):
    return [m for m in h.sent if m["type"] == "ack" and m["request_id"] == rid]


def finish(h):
    jobs, h.jobs[:] = list(h.jobs), []
    for j in jobs:
        j()
    h.run(0.05)


def test_only_ids_are_returned_and_the_control_loop_never_waits(rig):
    ask(rig, "req_places_1")
    rig.run(0.5)
    assert not acks(rig, "req_places_1") and not rig.cmds  # 背景還沒做完：控制迴圈照跑
    finish(rig)
    (a,) = acks(rig, "req_places_1")
    assert a["status"] == "accepted" and a["data"] == {"places": [{"id": "room_a"}, {"id": "room_b"}]}
    assert rig.cmds[0][:4] == ["/nav/python", "-m", "duck_nav.tapgo", "places"]


def test_cached_until_the_map_file_changes(rig):
    ask(rig, "req_places_1")
    ask(rig, "req_places_2")
    ask(rig, "req_places_2")  # 重送同一個 request_id
    finish(rig)
    assert len(rig.cmds) == 1 and len(acks(rig, "req_places_1")) == len(acks(rig, "req_places_2")) == 1
    ask(rig, "req_places_3")
    assert acks(rig, "req_places_3")[0]["status"] == "accepted" and len(rig.cmds) == 1 and not rig.jobs
    rig.map.write_text('{"changed": true}')
    rig.out = {**OK, "places": ["room_c"]}
    ask(rig, "req_places_4")
    assert not acks(rig, "req_places_4")
    finish(rig)
    assert acks(rig, "req_places_4")[0]["data"]["places"] == [{"id": "room_c"}]


def test_preloading_answers_the_first_question_at_once(rig):
    rig.core.places.load()
    finish(rig)
    ask(rig, "req_places_1")
    assert acks(rig, "req_places_1")[0]["status"] == "accepted"


@pytest.mark.parametrize("out,cause", [
    ({"ok": False, "error": {"code": "usage", "message": "/home/x/secret_name.duckmap.json"}}, "map_unreadable"),
    ({"ok": False, "code": "check_timeout"}, "places_timeout"),
    ({"ok": False, "code": "check_failed"}, "places_failed"),
    ({"ok": True}, "places_failed"),
    ({"ok": True, "places": ["ok_id", "真的名字"]}, "places_failed"),
    ({"ok": True, "places": [{"id": "a", "x": 1.0}]}, "places_failed"),
])
def test_failures_are_reported_never_as_an_empty_list(rig, out, cause):
    rig.out = out
    ask(rig, "req_places_1")
    finish(rig)
    (a,) = acks(rig, "req_places_1")
    assert (a["status"], a["reason"], a["cause"]) == ("rejected", "internal", cause) and "data" not in a
    assert "secret_name" not in json.dumps(a) and "真的名字" not in json.dumps(a, ensure_ascii=False)
    rig.out = dict(OK)  # 失敗不快取：下一次重讀
    ask(rig, "req_places_2")
    finish(rig)
    assert acks(rig, "req_places_2")[0]["status"] == "accepted"


def test_missing_map_file_and_no_navigation(rig):
    rig.map.unlink()
    ask(rig, "req_places_1")
    assert acks(rig, "req_places_1")[0]["cause"] == "map_unreadable"
    a = make_harness().cmd("places")
    assert (a["reason"], a["cause"]) == ("unsupported", "navigation_off")


def test_a_map_that_really_has_no_places_is_an_empty_list(rig):
    rig.out = {**OK, "places": []}
    ask(rig, "req_places_1")
    finish(rig)
    assert acks(rig, "req_places_1")[0]["data"] == {"places": []}


def test_with_the_real_tapgo_on_the_synthetic_home(rig):
    """真的開子行程讀 repo 的合成地圖；壞掉的地圖檔要回 map_unreadable，不是空清單。"""
    pytest.importorskip("numpy")
    src = NAV / "maps" / "synthetic_home.duckmap.json"
    if not src.exists():
        pytest.skip("導航目錄不在（Pi 部署目錄）")
    ms = rig.core.missions
    ms.cfg = NavConfig(python=sys.executable, map_path=rig.map, nav_dir=NAV, state_dir=rig.map.parent / "state")
    ms.check = default_check
    ask(rig, "req_places_1")  # 內容是 {}：不是合法地圖
    finish(rig)
    assert acks(rig, "req_places_1")[0]["cause"] == "map_unreadable"
    doc = json.loads(src.read_text(encoding="utf-8"))
    rig.map.write_text(json.dumps(doc), encoding="utf-8")
    ask(rig, "req_places_2")
    finish(rig)
    (a,) = acks(rig, "req_places_2")
    assert a["data"]["mock"] is True and all(set(p) == {"id"} for p in a["data"]["places"])
    assert sorted(p["id"] for p in a["data"]["places"]) == sorted(p["id"] for p in doc["places"])
