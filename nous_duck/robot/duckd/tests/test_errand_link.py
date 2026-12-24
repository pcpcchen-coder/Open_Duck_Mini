"""委託單接上 duck-link（errand_link.py，ADR-0035）：指令、事件、存檔 ↔ 協定的轉換、拒絕的原因。

核心是真的（MockBody），Nous、出發流程、地點、驗證紀錄都是假的（mock）。沒有上 Pi、沒有實機。
`ack` 的 schema 不看 `data`，所以每一則 ack 的 data 在 `Rig.ask` 裡另外照該指令的 `$defs` 驗；其他訊息由 Harness 驗。
"""
import json
import threading
import time

import jsonschema
import pytest
from conftest import PROTOCOL, make_harness
from test_errands import MIN, PLACES, _running
from test_errands import Rig as ErrandRig
from test_voice_mission import FakeVoice
from test_wake import wake

from duckd import errand_service
from duckd.errand_link import MAX_QUEUED, ErrandLink, errand_wire, list_wire, refusal
from duckd.errands import KEEP_ENDED, MAX_PENDING, ErrandError
from duckd.percept import PerceptInput

NOUS = {"type": "hello", "role": "nous", "software": "fake-nous/0", "errands": {}}
OK_DATA = {"errand_list": "errand_list_data", "errand_create": "errand", "errand_cancel": "errand", "errand_unattended_off": "errand_unattended"}


def check(name, value):
    jsonschema.Draft202012Validator({"$ref": f"#/$defs/{name}", "$defs": PROTOCOL.schema["$defs"]}).validate(value)


class Rig(ErrandRig):
    """委託單的測試台（假時鐘、假 launcher）接上真的核心。不開執行緒，`ask` 自己把佇列做完。"""

    def __init__(self, path):
        self.pt = [100.0]
        percept, voice = PerceptInput(lambda: self.pt[0]), FakeVoice()
        voice.percept = percept
        self.h = make_harness(connect=False, percept=percept, voice=voice)
        self.percept = percept
        super().__init__(path)
        self.link_up()
        self.h.open()
        self.h.raw(NOUS)

    def link_up(self):
        self.h.core.errands = self.svc
        self.link = self.h.core.errand_link = ErrandLink(self.h.core, self.svc)

    def converse(self):
        self.pt[0] = self.h.t
        self.percept.feed(wake())
        self.h.run(0.1)
        assert self.h.cmd("presence", {"state": "listening"})["status"] == "accepted"
        self.h.run(0.1)

    def send(self, action, params=None, rid="req_errand_0001", ttl_ms=3000):
        self.h.raw({"type": "command", "request_id": rid, "action": action, "ttl_ms": ttl_ms, **({"params": params} if params is not None else {})})

    def acks(self, rid="req_errand_0001"):
        return [m for m in self.h.sent if m["type"] == "ack" and m["request_id"] == rid]

    def ask(self, action, **params):
        self.h._rid += 1
        rid = f"req_e_{self.h._rid:08d}"
        self.send(action, params or None, rid)
        self.link.drain()
        self.h.run(0.02)
        [ack] = self.acks(rid)
        if ack["status"] == "accepted" and action in OK_DATA:
            data = ack["data"]
            if OK_DATA[action] == "errand_list_data":
                check("errand_list_data", data)
            else:
                [(key, value)] = data.items()
                assert key == {"errand": "errand", "errand_unattended": "unattended"}[OK_DATA[action]]
                check(OK_DATA[action], value)
        elif ack["status"] == "accepted":
            assert "data" not in ack
        else:
            assert "data" not in ack or set(ack["data"]) == {"errand_id"}
        return ack

    def no(self, action, **params):
        ack = self.ask(action, **params)
        assert ack["status"] == "rejected"
        return ack["reason"], ack.get("cause")

    def changes(self):
        """還沒看過的事件：(名稱, data)。"""
        self.h.run(0.02)
        out = [(m["event"], m["data"]) for m in self.h.sent if m["type"] == "event" and m["event"].startswith("errand_")]
        self.h.sent = [m for m in self.h.sent if m["type"] != "event"]
        return out

    def due(self, minutes=5):
        return self.ms + int(minutes * MIN)


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path / "errands")


# ------------------------------------------------------------------ hello
def test_hello_lists_errands_only_when_switched_on(rig):
    assert next(m for m in rig.h.sent if m["type"] == "hello")["errands"] == {"max": MAX_PENDING}
    off = make_harness()
    assert "errands" not in next(m for m in off.sent if m["type"] == "hello")
    for action, params in [("errand_list", None), ("errand_unattended_off", None), ("errand_cancel", {"errand_id": "e_1"}), ("errand_notice", {"errand_id": "e_1"}),
                           ("errand_create", {"kind": "wake", "place": "room_a", "due_at_ms": 1})]:
        ack = off.cmd(action, params)
        assert (ack["status"], ack["reason"], ack["cause"]) == ("rejected", "unsupported", "errands_off")


# ------------------------------------------------------------------ 指令
def test_create_by_voice(rig):
    assert rig.no("errand_create", kind="wake", place="room_a", due_at_ms=rig.due()) == ("not_present", None)  # 沒有人在旁邊
    assert rig.book.all() == []
    rig.converse()
    e = rig.ask("errand_create", kind="wake", place="room_a", due_at_ms=rig.due())["data"]["errand"]
    assert e == {"errand_id": rig.book.all()[0]["id"], "kind": "wake", "place": "room_a", "due_at_ms": rig.due(), "state": "active", "source": "voice"}
    assert rig.changes() == [("errand_changed", e)]
    again = rig.ask("errand_create", kind="wake", place="room_a", due_at_ms=rig.due())
    assert (again["reason"], again["cause"], again["data"]) == ("not_allowed", "errand_duplicate", {"errand_id": e["errand_id"]})
    assert rig.changes() == []


def test_create_refusals(rig):
    rig.converse()

    def no(place="room_a", minutes=5.0):
        return rig.no("errand_create", kind="wake", place=place, due_at_ms=rig.due(minutes))

    assert no(minutes=0) == ("out_of_range", "errand_past")
    assert no(minutes=60 * 24 * 31) == ("out_of_range", "errand_too_far")
    assert no("attic") == ("unknown_name", None)
    for code, reason in (("places_off", "unsupported"), ("places_loading", "internal"), ("map_unreadable", "internal")):
        rig.probes.places_error = code
        assert no() == (reason, code)
    rig.probes.places_error = None
    rig.fail_writes = True
    assert no() == ("internal", "store_write_failed") and rig.book.all() == []
    rig.fail_writes = False
    for i in range(MAX_PENDING):
        rig.add(10 + i)
    assert no() == ("not_allowed", "errand_full")
    rig.svc._synced = None
    assert no() == ("not_allowed", "errand_clock_unsynced")


def test_cancel_waiting_and_ended(rig):
    e = rig.add()
    assert rig.ask("errand_cancel", errand_id=e["id"])["data"]["errand"]["state"] == "cancelled"
    assert rig.ask("errand_cancel", errand_id=e["id"])["status"] == "accepted"  # 重複取消算成功
    b = rig.add(6)
    rig.book.end(b["id"], "missed", "window_passed", rig.ms)
    ack = rig.ask("errand_cancel", errand_id=b["id"])
    assert (ack["reason"], ack["cause"]) == ("unknown_name", "errand_closed") and "data" not in ack  # 整張單子不附
    assert rig.no("errand_cancel", errand_id="e_nope") == ("unknown_name", "errand_unknown")


def test_cancel_running_says_running_until_it_has_stopped(rig):
    e = _running(rig)
    rig.changes()
    assert rig.ask("errand_cancel", errand_id=e["id"])["data"]["errand"]["state"] == "running"
    assert rig.launcher.calls[-1] == ("stop", e["id"], "cancelled") and rig.changes() == []
    rig.launcher.phase = {"phase": "ended", "ok": False, "reason": "tilt"}  # 停的時候傾斜：不是 cancelled
    rig.go()
    ev = dict(rig.changes())
    assert (ev["errand_changed"]["state"], ev["errand_changed"]["reason"]) == ("voided", "tilt")
    assert ev["errand_unattended_changed"]["enabled"] is False and ev["errand_unattended_changed"]["reason"] == "stopped_tilt"


def test_unsaved_cancel_is_not_reported_as_cancelled(rig):
    e = rig.add()
    rig.svc.step()
    rig.changes()
    rig.fail_writes = True
    assert rig.no("errand_cancel", errand_id=e["id"]) == ("internal", "store_write_failed")
    rig.go()
    assert rig.changes() == []
    rig.fail_writes = False
    rig.go()
    assert [d["state"] for _, d in rig.changes()] == ["cancelled"]


def test_notice(rig):
    e = rig.add()
    rig.svc.step()
    rig.changes()
    for _ in range(2):  # 重複收到也算成功，但只變一次
        assert rig.ask("errand_notice", errand_id=e["id"])["status"] == "accepted"
    assert [d["notice_accepted"] for _, d in rig.changes()] == [True]
    assert json.loads(rig.store.path.read_text())["errands"][0]["notice_accepted"] is True
    rig.book.end(e["id"], "cancelled", "cancelled", rig.ms)
    assert rig.no("errand_notice", errand_id=e["id"]) == ("unknown_name", "errand_closed")


def test_unattended_off(rig):
    assert rig.ask("errand_unattended_off")["data"] == {"unattended": {"enabled": False, "changed_at_ms": 0}}  # 從沒動過也算成功
    e = _running(rig)
    rig.changes()
    data = rig.ask("errand_unattended_off")["data"]["unattended"]
    assert data["enabled"] is False and "reason" not in data
    assert rig.launcher.calls[-1] == ("stop", e["id"], "unattended_off")
    assert rig.changes() == [("errand_unattended_changed", {**data, "reason": "nous"})]


def test_unattended_off_not_saved(rig):
    rig.open_all()
    rig.fail_writes = True
    for _ in range(2):
        assert rig.no("errand_unattended_off") == ("internal", "store_write_failed")
    assert rig.gate.enabled is False


def test_there_is_no_way_to_start_or_to_switch_on(rig):
    rig.verify_all()
    e = rig.add()
    for action in ("errand_start", "errand_run", "errand_go", "errand_unattended_on", "errand_switch", "errand_update", "errand_run_verdict"):
        assert rig.no(action, errand_id=e["id"])[0] == "invalid"
    assert rig.no("errand_unattended_off", enabled=True)[0] == "invalid"
    with pytest.raises(ErrandError):
        rig.svc.nous("errand_unattended_on", {})
    assert not rig.gate.enabled and rig.launcher.calls == [] and rig.state(e)[0] == "active"


def test_unreadable_store_is_refused_for_every_command(tmp_path):
    (tmp_path / "state.json").mkdir()
    rig = Rig(tmp_path)
    rig.converse()
    for action, params in (("errand_list", {}), ("errand_cancel", {"errand_id": "e_1"}), ("errand_notice", {"errand_id": "e_1"}),
                           ("errand_unattended_off", {}), ("errand_create", {"kind": "wake", "place": "room_a", "due_at_ms": rig.due()})):
        assert rig.no(action, **params) == ("internal", "store_unreadable"), action


def test_accepted_while_stopped_and_estopped(rig):
    e = rig.add()
    rig.h.core.local_estop("test", rig.h.t)
    assert rig.ask("errand_list")["status"] == "accepted"
    assert rig.ask("errand_cancel", errand_id=e["id"])["status"] == "accepted"


# ------------------------------------------------------------------ 清單與轉換
def test_every_ending_and_every_state_converts(rig):
    ends = [("completed", None), ("completed", "arrived"), ("failed", "duckd_restarted"), ("missed", "window_passed"), ("voided", "replaced"),
            ("cancelled", "unattended_off"), ("reminded", "room_not_ready"), ("failed", None), ("failed", "Bad Code!")]
    ids = []
    for i, (result, reason) in enumerate(ends):
        ids.append(rig.add(10 + i, source=("settings_page", "voice")[i % 2])["id"])
        rig.book.end(ids[-1], result, reason, rig.ms + i)
    waiting = rig.add(50)
    data = rig.ask("errand_list")["data"]
    assert [e["errand_id"] for e in data["errands"]] == [waiting["id"], *reversed(ids)]  # 還沒結束的在前，已結束的從最近的開始
    by = {e["errand_id"]: e for e in data["errands"]}
    assert [(by[i]["state"], by[i].get("reason")) for i in ids] == [
        ("completed", None), ("completed", None), *ends[2:7], ("failed", None), ("failed", None)]
    for w in by.values():
        assert set(w) <= {"errand_id", "kind", "place", "due_at_ms", "state", "source", "notice_accepted", "reason"}
    assert [("notice_accepted" in by[i]) for i in ids[:2]] == [True, False]
    assert data["unattended"] == {"enabled": False, "changed_at_ms": 0}


def test_full_list_fits_in_one_frame_and_never_drops_unfinished(rig):
    rig.probes.place_ids = ["r" * 48]
    base = {"kind": "wake", "place": "r" * 48, "due_at_ms": 10**13, "source": "settings_page", "notice_accepted": False}
    waiting = [{**base, "id": f"e_{i:012d}", "state": "active"} for i in range(MAX_PENDING)]
    ended = [{**base, "id": f"e_{i + 100:012d}", "state": "ended", "result": "cancelled", "reason": "x" * 48, "ended_at_ms": i} for i in range(KEEP_ENDED)]
    sw = {"enabled": True, "changed_at_ms": 10**13, "reason": None}
    data = list_wire(waiting + ended, sw)
    check("errand_list_data", data)
    ack = PROTOCOL.make("ack", request_id="r" * 64, status="accepted", data=data)
    assert len(data["errands"]) == MAX_PENDING + KEEP_ENDED and len(json.dumps(ack, ensure_ascii=False, separators=(",", ":")).encode()) < 65536
    many = list_wire(waiting + ended * 10, sw)
    assert len(json.dumps(many, separators=(",", ":")).encode()) < 61_000
    assert [e["state"] for e in many["errands"][:MAX_PENDING]] == ["active"] * MAX_PENDING
    assert len(list_wire(waiting + ended, sw, budget=10)["errands"]) == MAX_PENDING


def test_unknown_codes_do_not_guess():
    d, data = refusal(ErrandError("something_new", "x" * 300))
    assert (d.reason, d.cause, data, len(d.detail)) == ("internal", None, None, 200)


# ------------------------------------------------------------------ 事件
def test_events_follow_every_change_wherever_it_comes_from(rig):
    e = rig.add()
    rig.svc.step()
    assert [d["state"] for _, d in rig.changes()] == ["active"]
    rig.go()
    assert rig.changes() == []  # 沒變就不送
    rig.svc.handle("errand-cancel", {"id": e["id"]})  # 設定頁取消的，Nous 也要知道
    assert rig.changes() == [("errand_changed", errand_wire(rig.book.get(e["id"])))]
    rig.open_all()
    assert [(n, d["enabled"], "reason" in d) for n, d in rig.changes()] == [("errand_unattended_changed", True, False)]
    rig.svc.handle("errand-switch", {"enabled": False})
    assert [d["reason"] for _, d in rig.changes()] == ["settings_page"]


def test_whole_trip_in_events(rig):
    rig.open_all()
    rig.changes()
    rig.add()
    rig.go(5)
    rig.launcher.phase = {"phase": "ready"}
    rig.go()
    rig.launcher.phase = {"phase": "ended", "ok": True}
    rig.go()
    assert [d["state"] for _, d in rig.changes()] == ["preparing", "running", "completed"]


def test_restart_reports_switch_off_until_rechecked(rig):
    rig.open_all()
    at = rig.ask("errand_list")["data"]["unattended"]["changed_at_ms"]
    rig.boot()
    rig.link_up()
    rig.changes()
    assert rig.ask("errand_list")["data"]["unattended"] == {"enabled": False, "changed_at_ms": at}
    rig.go()
    assert rig.changes() == [("errand_unattended_changed", {"enabled": True, "changed_at_ms": at})]


@pytest.mark.parametrize("hello", [None, {k: v for k, v in NOUS.items() if k != "errands"}])
def test_old_nous_gets_no_events(rig, hello):
    rig.h.core.on_close(rig.h.t)
    rig.h.open()
    if hello:
        rig.h.raw(hello)
    rig.add()
    rig.svc.step()
    assert rig.changes() == []


def test_changes_while_disconnected_are_not_replayed(rig):
    rig.h.core.on_close(rig.h.t)
    rig.add()
    rig.svc.step()
    rig.h.open()
    rig.h.raw(NOUS)
    assert rig.changes() == [] and len(rig.ask("errand_list")["data"]["errands"]) == 1


def test_a_failing_notification_does_not_stop_the_schedule(rig):
    rig.h.core.errand_events = lambda _e: 1 / 0
    e = rig.add(5)
    rig.go(5)
    assert rig.state(e)[1] == "reminded"


# ------------------------------------------------------------------ 佇列：重送、過期、斷線、塞滿、出錯
def test_same_request_id_runs_once(rig):
    e = rig.add()
    for _ in range(2):  # 還沒處理完就重送
        rig.send("errand_notice", {"errand_id": e["id"]})
    assert rig.acks() == []
    rig.link.drain()
    rig.h.run(0.02)
    assert len(rig.acks()) == 1
    rig.send("errand_notice", {"errand_id": e["id"]})  # 處理完之後重送：回原本那一則
    assert len(rig.acks()) == 2 and rig.acks()[0] == rig.acks()[1]


def test_late_commands(rig):
    e = rig.add()
    rig.converse()
    rig.send("errand_create", {"kind": "wake", "place": "room_b", "due_at_ms": rig.due()}, "req_late_create")
    rig.send("errand_cancel", {"errand_id": e["id"]}, "req_late_cancel")
    rig.ms += 4000
    rig.link.drain()
    rig.h.run(0.02)
    assert rig.acks("req_late_create")[0]["reason"] == "expired" and len(rig.book.all()) == 1
    assert rig.acks("req_late_cancel")[0]["status"] == "accepted" and rig.state(e)[1] == "cancelled"


def test_ack_finished_after_disconnect_is_kept_for_the_retry(rig):
    e = rig.add()
    rig.send("errand_cancel", {"errand_id": e["id"]})
    rig.h.core.on_close(rig.h.t)
    rig.link.drain()
    assert rig.h.open()[0]["type"] == "hello" and rig.acks() == []
    rig.send("errand_cancel", {"errand_id": e["id"]})
    assert rig.acks()[0]["data"]["errand"]["state"] == "cancelled"


def test_ack_is_never_older_than_an_event_sent_before_it(rig, monkeypatch):
    """清單組好、ack 還沒送的空檔，設定頁剛好取消：ack 要先到，不然 Nous 會拿舊內容蓋掉新的。"""
    e = rig.add()
    rig.svc.step()
    rig.h.run(0.02)
    start, orig, page = len(rig.h.sent), rig.svc.nous, []

    def nous(action, params):
        data = orig(action, params)
        page.append(threading.Thread(target=rig.svc.handle, args=("errand-cancel", {"id": e["id"]})))
        page[0].start()
        page[0].join(0.2)
        return data

    monkeypatch.setattr(rig.svc, "nous", nous)
    rig.send("errand_list")
    rig.link.drain()
    page[0].join(5)
    rig.h.run(0.02)
    got = [m for m in rig.h.sent[start:] if m["type"] == "ack" or m.get("event") == "errand_changed"]
    assert [m["type"] for m in got] == ["ack", "event"]
    assert got[0]["data"]["errands"][0]["state"] == "active" and got[1]["data"]["state"] == "cancelled"


def test_full_queue_and_internal_errors_still_answer(rig, monkeypatch):
    for i in range(MAX_QUEUED + 1):
        rig.send("errand_list", None, f"req_many_{i:04d}")
    assert rig.acks(f"req_many_{MAX_QUEUED:04d}")[0]["reason"] == "internal"
    monkeypatch.setattr(rig.svc, "nous", lambda *_a: 1 / 0)
    rig.link.drain()
    rig.h.run(0.02)
    assert all(rig.acks(f"req_many_{i:04d}")[0]["reason"] == "internal" for i in range(MAX_QUEUED))


def test_real_thread_answers_quickly_and_not_in_the_control_loop(tmp_path):
    """真的執行緒、真的 build：控制迴圈只排隊，不寫檔；不用等 0.5 s 的下一圈。"""
    h = make_harness()
    (tmp_path / "map.json").write_text("{}")  # 合成
    svc = h.core.errands = errand_service.build(h.core, tmp_path / "e", tmp_path / "map.json")
    svc.start()
    try:
        t0 = time.monotonic()
        h.raw({"type": "command", "request_id": "req_thread_1", "action": "errand_list", "ttl_ms": 3000})
        while not any(m.get("request_id") == "req_thread_1" for m in h.sent) and time.monotonic() - t0 < 5:
            h.tick()
            time.sleep(0.002)
        assert time.monotonic() - t0 < 0.4
        [ack] = [m for m in h.sent if m.get("request_id") == "req_thread_1"]
        check("errand_list_data", ack["data"])
    finally:
        svc.stop()
    assert not svc._thread.is_alive() and PLACES


# ------------------------------------------------------------------ 每個房間最近一趟（設定頁）
def test_rooms_show_the_latest_run_and_its_answer(rig):
    def last(place="room_a"):
        return next(r for r in rig.svc.handle("errand-list", {})["rooms"] if r["place"] == place)["last_run"]

    assert last() is None
    rig.gate.record_run("r1", "room_a", True, True, 7, rig.route)
    assert last() == {"id": "r1", "ended_at_ms": 7, "completed": True, "attended": True, "verdict": None, "can_smooth": True}
    rig.svc.handle("errand-run-verdict", {"run_id": "r1", "smooth": True})
    assert last()["verdict"] == "smooth" and last("room_b") is None
    rig.gate.record_run("r2", "room_a", False, True, 8, rig.route)
    assert (last()["id"], last()["can_smooth"]) == ("r2", False)
    rig.gate.record_run("r3", "room_a", True, False, 9, rig.route)
    assert (last()["id"], last()["can_smooth"]) == ("r3", False)
    assert rig.svc.handle("errand-run-verdict", {"run_id": "r3", "smooth": True})["code"] == "run_unattended"
