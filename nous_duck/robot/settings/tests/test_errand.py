"""「叫人起床」預約頁的伺服器端（duck_settings/errand.py，ADR-0035）：對假的 duckd（mock，tests/fake_errands.py）。

這裡驗的是「頁面這一端照實轉達、照實記錄」，不是 duckd 的規則。假 duckd 的格式和真的一不一樣，看最下面的契約測試。
"""
import datetime as dt
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

from duck_settings import errand as er
from fake_duckd_moves import FakeDuckd

DAY = dt.timedelta(days=1)


@pytest.fixture
def duck(store):
    with tempfile.TemporaryDirectory(dir="/tmp") as d:  # UNIX socket 路徑有長度上限
        fake = FakeDuckd(os.path.join(d, "duckd.sock"), str(store.directory))
        yield fake
        fake.close()


@pytest.fixture
def c(served, duck):
    return served(duckd_sockets=(duck.path,))[0]


def when(delta=DAY, place="room_a", **kw):
    t = dt.datetime.now() + delta
    return {"place": place, "date": t.strftime("%Y-%m-%d"), "time": t.strftime("%H:%M"), **kw}


def status(c):
    return c.call("/api/errand_status")[1]


def log_of(store):
    return [e for e in reversed(store.changes(200)) if str(e.get("event", "")).startswith("errand_")]


def sent(duck, cmd):
    return [r for r in duck.requests if r.get("cmd") == cmd]


def test_create_list_cancel_and_log(c, duck, store):
    code, r = c.call("/api/errand_create", when())
    assert code == 200 and r["errand"]["state"] == "active"
    e = status(c)["errands"][0]
    assert e["on_due"] == "remind"  # 開關關著：只提醒
    assert e["place"] == "room_a" and e["notice_accepted"] is False and e["due_local"] == f"{when()['date']} {when()['time']}"
    assert c.call("/api/errand_cancel", {"id": e["id"]})[0] == 200
    assert c.call("/api/errand_cancel", {"id": e["id"]})[0] == 200  # 重複取消算成功
    assert status(c)["errands"][0]["result"] == "cancelled"
    log = log_of(store)
    assert [(x["event"], x["result"]) for x in log] == [("errand_create", "ok"), ("errand_cancel", "ok"), ("errand_cancel", "ok")]
    assert log[0]["from"] == "127.0.0.1" and log[0]["at"] > 0 and log[0]["errand"] == e["id"]
    assert set(log[0]["target"]) == {"place", "date", "time"}  # 只有代號與時間


def test_replace_ends_the_old_one_and_failure_keeps_it(c):
    old = c.call("/api/errand_create", when())[1]["errand"]["id"]
    code, r = c.call("/api/errand_replace", when(2 * DAY, "room_b", id=old))
    assert code == 200 and r["errand"]["id"] != old
    by = {e["id"]: e for e in status(c)["errands"]}
    assert by[old]["result"] == "voided" and by[r["errand"]["id"]]["place"] == "room_b"
    new = r["errand"]["id"]
    assert c.call("/api/errand_replace", when(-DAY, id=new))[0] == 409
    assert {e["id"]: e for e in status(c)["errands"]}[new]["state"] == "active"


@pytest.mark.parametrize("delta,cause", [(-DAY, "errand_past"), (40 * DAY, "errand_too_far")])
def test_duckd_decides_the_time_limits(c, duck, store, delta, cause):
    code, r = c.call("/api/errand_create", when(delta))
    assert code == 409 and r["cause"] == cause and r["error"]
    assert len(sent(duck, "errand-create")) == 1  # 頁面這一端不自己擋，問過 duckd
    assert log_of(store)[0]["result"] == "rejected" and log_of(store)[0]["cause"] == cause


def test_duplicate_tells_which_one_and_close_ones_only_warn(c):
    t = dt.datetime.now().replace(hour=7, minute=0) + 2 * DAY
    body = {"place": "room_a", "date": t.strftime("%Y-%m-%d"), "time": "07:00"}
    first = c.call("/api/errand_create", body)[1]["errand"]["id"]
    code, r = c.call("/api/errand_create", body)
    assert code == 409 and r["cause"] == "errand_duplicate" and first
    code, r = c.call("/api/errand_create", {**body, "place": "room_b", "time": "07:05"})
    assert code == 200 and "可能會錯過" in r["warnings"][0]


@pytest.mark.parametrize("bad", [{"place": "媽媽的房間"}, {"place": "Room A"}, {"place": ""}, {"place": None}, {"date": "明天"},
                                 {"time": "7:00"}, {"time": 7}, {"date": "２０２７-０１-０１"}, {"time": "０７:００"}])
def test_free_text_and_bad_times_never_reach_duckd_or_the_log(c, duck, store, bad):
    assert c.call("/api/errand_create", {**when(), **bad})[0] == 400
    assert not sent(duck, "errand-create") and not log_of(store)


def test_extra_fields_are_dropped(c, duck, store):
    c.call("/api/errand_create", when(note="備註", name="某人"))
    assert set(sent(duck, "errand-create")[0]) == {"cmd", "place", "date", "time"}
    assert "某人" not in json.dumps(store.changes(10), ensure_ascii=False)


def test_impossible_date_is_refused_by_duckd(c):
    code, r = c.call("/api/errand_create", when(date="2027-02-30"))
    assert code == 409 and r["error"] == er.CODES["invalid_time"]


def test_unattended_blocked_then_consequences_then_open(c, duck, store):
    code, r = c.call("/api/errand_unattended", {"enabled": True})
    assert code == 409 and r["cause"] == "prerequisites_not_met"
    assert "傾角停車" in r["error"] and "看到紙箱會停" not in r["error"]  # 只列沒成立的
    duck.errands.pass_blockers()
    before = len(sent(duck, "errand-switch"))
    code, r = c.call("/api/errand_unattended", {"enabled": True, "acknowledged": ["mac_notice"]})
    assert code == 409 and r["cause"] == "needs_ack" and len(sent(duck, "errand-switch")) == before  # 還沒看過後果就不送
    assert all(x["effect"] for x in r["unattended"]["checks"] if x["state"] != "ok")
    assert c.call("/api/errand_unattended", {"enabled": True, "acknowledged": ["mac_notice", "route_and_undock"]})[0] == 200
    s = status(c)
    assert s["unattended"]["enabled"] is True
    assert {p["id"]: p["on_due"] for p in s["places"]} == {"room_a": "depart", "room_b": "remind"}  # 沒走順的房間只提醒
    duck.errands.can_depart = False
    assert {p["on_due"] for p in status(c)["places"]} == {"remind"}  # 這一版還不會出發，就不能說會
    assert c.call("/api/errand_unattended", {"enabled": False})[0] == 200
    assert status(c)["unattended"]["reason"] == "在設定頁關掉"
    assert [x["result"] for x in log_of(store)] == ["rejected", "ok", "ok"]


def test_duckd_turning_it_off_shows_why(c, duck):
    duck.errands.duckd_turns_off()
    u = status(c)["unattended"]
    assert u["enabled"] is False and u["reason"] == "傾斜停車，鴨子自己關掉" and u["changed_local"]


@pytest.mark.parametrize("body", [{}, {"enabled": "yes"}, {"enabled": True, "acknowledged": "all"}, {"enabled": True, "acknowledged": [1]}])
def test_unattended_bad_body(c, duck, body):
    assert c.call("/api/errand_unattended", body)[0] == 400 and not sent(duck, "errand-switch")


def test_trip_answers_count_once_and_failed_trip_cannot_be_smooth(c, duck):
    good = duck.errands.add_run("room_b")
    assert [r["id"] for r in status(c)["unanswered"]] == [good]
    for _ in range(2):  # 兩個人同時按、重複按：只算一次
        assert c.call("/api/errand_trip_answer", {"run_id": good, "smooth": True})[1]["streak"] == 3
    assert c.call("/api/errand_trip_answer", {"run_id": good, "smooth": False})[1]["streak"] == 0  # 按錯可以改
    bad = duck.errands.add_run("room_b", False)
    code, r = c.call("/api/errand_trip_answer", {"run_id": bad, "smooth": True})
    assert code == 409 and "不能算順利" in r["error"] and not status(c)["unanswered"]
    assert c.call("/api/errand_trip_answer", {"run_id": good, "smooth": "yes"})[0] == 400


def last(c, place="room_b"):
    return next(p["last_run"] for p in status(c)["places"] if p["id"] == place)


def test_answer_of_the_latest_run_survives_a_reload(c, duck):
    assert last(c) is None  # 沒跑過
    first, second = duck.errands.add_run("room_b"), duck.errands.add_run("room_b")
    assert last(c) == {"id": second, "ended_local": last(c)["ended_local"], "completed": True, "attended": True, "verdict": None, "can_smooth": True}
    assert last(c)["ended_local"]
    for run in (first, second):
        assert c.call("/api/errand_trip_answer", {"run_id": run, "smooth": False})[0] == 200
    assert last(c)["verdict"] == "not_smooth" and not status(c)["unanswered"]
    assert c.call("/api/errand_trip_answer", {"run_id": second, "smooth": True})[0] == 200 and last(c)["verdict"] == "smooth"
    code, r = c.call("/api/errand_trip_answer", {"run_id": first, "smooth": True})
    assert code == 409 and r["cause"] == "run_not_latest"
    duck.errands.add_run("room_b", attended=False)
    assert last(c)["can_smooth"] is False and last(c)["attended"] is False and not status(c)["unanswered"]


@pytest.mark.parametrize("run", [3, [], {}, {"id": 7}, "x"])
def test_odd_last_run_is_dropped(run):
    v = er.status_view({"ok": True, "errands": [], "places": ["room_a"], "rooms": [{"place": "room_a", "last_run": run}]})
    assert v["supported"] and v["places"][0]["last_run"] is None


def test_off_and_cancel_that_could_not_be_saved_are_not_called_refused(c, duck, store):
    e = c.call("/api/errand_create", when())[1]["errand"]["id"]
    duck.errands.pass_blockers()
    ack = {"enabled": True, "acknowledged": ["mac_notice", "route_and_undock"]}
    assert c.call("/api/errand_unattended", ack)[1]["warning"] == ""
    duck.errands.set_save_fails(True)
    code, r = c.call("/api/errand_unattended", {"enabled": False})
    assert code == 200 and "已經關了" in r["warning"] and "沒存" in r["warning"] and status(c)["unattended"]["enabled"] is False
    code, r = c.call("/api/errand_cancel", {"id": e})
    assert code == 200 and "不會出發" in r["warning"] and "沒存" in r["warning"]
    assert [x["result"] for x in log_of(store)[-2:]] == ["not_saved", "not_saved"]
    assert c.call("/api/errand_unattended", ack)[0] == 409  # 打開沒存好就是沒打開


def test_unreadable_store_is_not_an_empty_list(c, duck):
    duck.errands.set_store_problem("store_unreadable")
    s = status(c)
    assert s["supported"] is False and "讀不到" in s["why"] and "errands" not in s
    duck.errands.set_store_problem("store_reset")
    assert status(c)["store_reset"] is True


def test_no_duckd_is_unreadable_and_result_unknown(served, store):
    c, _ = served()
    s = status(c)
    assert s["reachable"] is False and s["supported"] is False and "errands" not in s and "不會出發" in s["why"]
    code, r = c.call("/api/errand_create", when())
    assert code == 503 and "不知道有沒有成功" in r["error"]
    assert log_of(store)[0]["result"] == "unknown"


def test_old_duckd_says_so(c, duck):
    duck.mode_override = "no_moves"
    s = status(c)
    assert s["reachable"] is True and s["supported"] is False and s["why"] == er.OLD_DUCKD
    assert er.OLD_DUCKD in c.call("/api/errand_create", when())[1]["error"]


def test_errands_flag_off_says_so():
    assert "--errands" in er.status_view({"ok": False, "code": "errands_off", "error": "duckd started without --errands"})["why"]


def test_view_leans_to_the_safe_side_when_fields_are_missing_or_odd():
    v = er.status_view({"ok": True, "errands": [{"id": "x", "state": "new_state", "reason": "new_reason"}], "places": None,
                        "switch": {"enabled": False}, "prerequisites": [{"id": "a", "status": "maybe"}]})
    assert v["errands"][0]["state"] == "new_state" and v["errands"][0]["notice_accepted"] is None and len(v["errands"]) == 1
    assert v["errands"][0]["reason"] == "new_reason"  # 不認得的代碼照原文
    assert v["unattended"]["checks"][0]["state"] == "unknown" and v["unattended"]["checks"][0]["blocks"] is True
    assert v["clock_synced"] is False and v["places"] == [] and v["returns_to_dock"] is False
    assert er.status_view({"ok": True, "errands": []})["unattended"] is None  # 讀不到開關，不能當成關
    assert er.status_view({"ok": True, "errands": [], "switch": {"enabled": "no"}})["unattended"] is None


@pytest.mark.parametrize("reply", [
    {"ok": True}, {"ok": True, "errands": None}, {"ok": True, "errands": {}}, {"ok": True, "errands": [{"id": "x"}, "junk"]},
    {"ok": True, "errands": [{"place": "room_a"}]}, {"ok": True, "errands": [], "places": [], "rooms": 3, "limits": 3, "switch": 3, "prerequisites": 3},
    {"ok": True, "errands": [], "switch": {"enabled": False}, "prerequisites": [{"id": [], "status": {}, "reason": []}]},
    {"ok": True, "errands": [], "places_error": {}, "places": 5}, {"ok": True, "errands": [{"id": "x", "due_at_ms": float("inf")}]},
    {"ok": False, "code": {"a": 1}, "error": None}, {"ok": False, "code": ["x"], "failed": [{"id": {}}]}, {"ok": False}])
def test_malformed_replies_never_break_the_page(c, monkeypatch, reply):
    monkeypatch.setattr(er.status, "duckd_request", lambda *_a, **_k: reply)
    code, s = c.call("/api/errand_status")
    assert code == 200 and s["reachable"] is True
    if reply["ok"] and not (isinstance(reply.get("errands"), list) and all(isinstance(e, dict) and "id" in e for e in reply["errands"])):
        assert s["supported"] is False and s["why"].startswith("讀不到")  # 不能看起來像「沒有預約」
    assert c.call("/api/errand_cancel", {"id": "e_1"})[0] in (200, 409)


@pytest.mark.parametrize("path,body", [("cancel", {"id": v}) for v in (None, "", 7, ["e_1"], "e 1", "媽媽", "x" * 65)]
                         + [("replace", when(id=None)), ("trip_answer", {"run_id": "e 1", "smooth": True}), ("trip_answer", {"smooth": True})])
def test_bad_ids_never_reach_duckd_or_the_log(c, duck, store, path, body):
    assert c.call("/api/errand_" + path, body)[0] == 400
    assert not duck.requests and not log_of(store)


@pytest.mark.parametrize("reply", [None, {"ok": True, "errands": []}, {"ok": False, "code": "errands_off"}])
def test_unreadable_switch_is_never_turned_on_but_can_be_turned_off(c, store, monkeypatch, reply):
    asked = []
    monkeypatch.setattr(er.status, "duckd_request", lambda req, *_a, **_k: asked.append(req["cmd"]) or reply)
    code, r = c.call("/api/errand_unattended", {"enabled": True, "acknowledged": ["mac_notice", "route_and_undock"]})
    assert code == 503 and "沒有打開" in r["error"] and asked == ["errand-list"]
    assert log_of(store)[0]["result"] == "not_sent"
    c.call("/api/errand_unattended", {"enabled": False})  # 關掉不看狀態，照樣送
    assert asked[-1] == "errand-switch"


def test_same_gate_as_other_actions(c, duck):
    assert c.call("/api/errand_create", when(), headers={"Origin": "http://evil.example"})[0] == 403
    assert c.call("/api/errand_create", when(), headers={"X-Duck-Settings": "0"})[0] == 403
    assert not sent(duck, "errand-create")


# ---------------------------------------------------------------- 契約：假 duckd 的格式＝真的 duckd（A 線 errand_service）
class Probes:
    clock_synced = staticmethod(lambda: True)
    nous_connected = staticmethod(lambda: True)
    places = staticmethod(lambda: ["room_a", "room_b"])


@pytest.fixture
def real(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "duckd"))
    try:
        svc = pytest.importorskip("duckd.errand_service", reason="這個 checkout 的 duckd 還沒有委託單（A 線合併後自動開始跑）")
        from duckd import errand_gate, errands
    finally:
        sys.path.pop(0)
    store = errands.Store(tmp_path / "errands")
    return svc.ErrandService(errands.Book(store), errand_gate.Gate(store, tmp_path / "errands", {}, route=lambda: "r"), Probes())


def errands_mod(real):
    return sys.modules[type(real.book).__module__]


def test_real_duckd_speaks_the_same_format(real, monkeypatch):
    from fake_errands import FakeErrands
    fake = FakeErrands()
    logs = []

    def ask_real(req, _sockets, timeout):
        return json.loads(json.dumps(real.handle(req["cmd"], req)))

    monkeypatch.setattr(er.status, "duckd_request", ask_real)
    ctl = er.ErrandControl(("x",), lambda *a, **k: logs.append(a[3]))
    a = ctl.command("errand_create", when(), "ip")["errand"]
    b = ctl.command("errand_replace", when(2 * DAY, "room_b", id=a["id"]), "ip")["errand"]
    ctl.command("errand_cancel", {"id": b["id"]}, "ip")
    s = ctl.status()
    assert {e["id"]: e["result"] for e in s["errands"]} == {a["id"]: "voided", b["id"]: "cancelled"}
    assert s["supported"] and s["unattended"]["enabled"] is False and s["places"][0]["needed"] == 5
    assert all(c["label"] != c["id"] for c in s["unattended"]["checks"])  # 每一項前提都有中文名稱
    with pytest.raises(er.SaveError) as e:
        ctl.command("errand_unattended", {"enabled": True}, "ip")
    assert e.value.extra["cause"] == "prerequisites_not_met"
    real.gate.record_run("e_000000000001", "room_a", True, True, 1, "r")
    assert ctl.status()["unanswered"][0]["place"] == "room_a"
    assert ctl.command("errand_trip_answer", {"run_id": "e_000000000001", "smooth": True}, "ip")["streak"] == 1
    assert logs == ["ok", "ok", "ok", "rejected", "ok"]
    assert ctl.status()["places"][0]["last_run"]["verdict"] == "smooth"
    # 存檔失敗時，真的 duckd 已經關掉、那張也不會出發：頁面的說法要成立
    c1 = ctl.command("errand_create", when(4 * DAY), "ip")["errand"]
    real.gate.store.doc["switch"]["enabled"] = real.gate.checked = True
    with monkeypatch.context() as m:
        m.setattr(real.gate.store, "commit", lambda *_a: (_ for _ in ()).throw(errands_mod(real).StoreError("store_write_failed", "disk")))
        assert "已經關了" in ctl.command("errand_unattended", {"enabled": False}, "ip")["warning"]
        assert ctl.status()["unattended"]["enabled"] is False
        assert "不會出發" in ctl.command("errand_cancel", {"id": c1["id"]}, "ip")["warning"]
        assert c1["id"] in real._abort  # duckd 不讓它出發，之後自己補寫
    assert logs[-2:] == ["not_saved", "not_saved"]
    # 欄位名稱一模一樣（假的多一個 mock 標記）
    fake.add_run("room_a")
    real.gate.record_run("e_000000000002", "room_a", True, True, 2, "r")
    fr, rr = fake.handle("errand-list", {}), real.handle("errand-list", {})
    assert set(fr) - {"mock"} == set(rr)
    for key in ("switch", "limits"):
        assert set(fr[key]) == set(rr[key]), key
    for key in ("rooms", "prerequisites", "unanswered_runs"):
        assert set(fr[key][0]) == set(rr[key][0]), key
    assert set(fr["rooms"][0]["last_run"]) == set(rr["rooms"][0]["last_run"])
    assert [c["id"] for c in fr["prerequisites"]] == [c["id"] for c in rr["prerequisites"]]
    new = {**when(3 * DAY), "cmd": ""}
    assert set(fake.handle("errand-create", new)["errand"]) == set(real.handle("errand-create", new)["errand"])
