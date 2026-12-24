"""委託單（ADR-0035 §3、§10.4）：存檔、狀態機、到點判斷、總開關與 5 趟。

全部是單元測試：假時鐘、暫存資料夾、假 launcher、合成的地點與驗證紀錄（mock），沒有上 Pi、沒有實機。
"""
import json
import stat
import time

import pytest
from conftest import make_harness

from duckd import errand_service
from duckd.errand_gate import BLOCKING, BOOT_GRACE_S, SMOOTH_RUNS_NEEDED, FileDigest, Gate, digest
from duckd.errand_service import ErrandService
from duckd.errands import (KEEP_ENDED, KEEP_ENDED_MS, MAX_AHEAD_MS, MAX_PENDING, WINDOW_MS, Book, ErrandError, Store,
                           local_due_ms, write_atomic)
from duckd.localctl import handle

T0 = 1_800_000_000_000  # 任意的 epoch 毫秒
MIN = 60_000
PLACES = ["room_a", "room_b"]
ACK = ["mac_notice", "route_and_undock"]
PARAMS = {n: {"p": n} for n in BLOCKING}


class FakeProbes:
    def __init__(self):
        self.synced, self.connected, self.place_ids, self.places_error = True, True, list(PLACES), None

    def clock_synced(self):
        return self.synced

    def nous_connected(self):
        return self.connected

    def places(self):
        if self.places_error:
            raise ErrandError(self.places_error)
        return self.place_ids


class FakeLauncher:
    """假的出發流程：記下呼叫順序，出發的當下把檔案內容存下來（查「先寫用過了」）。"""

    def __init__(self, path):
        self.path, self.calls, self.phase, self.code, self.on_disk = path, [], None, None, None

    def can_begin(self, e):
        return self.code

    def begin(self, e):
        self.calls.append(("begin", e["id"]))
        self.phase = {"phase": "preparing"}

    def depart(self, e):
        self.calls.append(("depart", e["id"]))
        self.on_disk = json.loads(self.path.read_text())
        self.phase = {"phase": "running"}

    def stop(self, eid, cause):
        self.calls.append(("stop", eid, cause))

    def poll(self, eid):
        return self.phase

    def names(self):
        return [c[0] for c in self.calls]


class Rig:
    def __init__(self, tmp_path, launcher=True):
        self.dir, self.probes = tmp_path, FakeProbes()
        self.ms, self.route = T0, "route1"
        self.live = {}
        self.use_launcher = launcher
        self.fail_writes = False
        self.boot()

    def writer(self, path, doc):
        if self.fail_writes:
            raise OSError(28, "No space left")
        write_atomic(path, doc)

    def boot(self):
        self.store = Store(self.dir, writer=self.writer)
        self.gate = Gate(self.store, self.dir, {n: (lambda n=n: PARAMS[n]) for n in BLOCKING},
                         {n: (lambda n=n: self.live.get(n)) for n in BLOCKING}, lambda: self.route)
        self.launcher = FakeLauncher(self.store.path) if self.use_launcher else None
        self.svc = ErrandService(Book(self.store), self.gate, self.probes, self.launcher, wall_ms=lambda: self.ms,
                                 clock=lambda: self.ms / 1000)
        self.book = self.svc.book

    def add(self, minutes=5, place="room_a", source="settings_page"):
        return self.book.create(place, self.ms + int(minutes * MIN), source, self.ms, PLACES)

    def verify_all(self, **over):
        recs = {n: {"passed": True, "confirmed_at_ms": T0 - 1, "test_version": v,
                    "fingerprint": {k: digest(x) for k, x in PARAMS[n].items()}} for n, v in BLOCKING.items()}
        recs.update(over)
        self.dir.mkdir(exist_ok=True)
        (self.dir / "verifications.json").write_text(json.dumps({"format": 1, "records": recs}))

    def smooth(self, place="room_a", n=SMOOTH_RUNS_NEEDED):
        for i in range(n):
            rid = f"r_{place}_{len(self.store.doc['runs'])}"
            self.gate.record_run(rid, place, True, True, self.ms, self.route)
            self.gate.set_verdict(rid, True)

    def open_all(self):
        self.verify_all()
        self.smooth()
        assert self.svc.handle("errand-unattended", {"enabled": True, "acknowledged": ACK})["ok"]

    def go(self, minutes=0.0):
        self.ms += int(minutes * MIN)
        self.svc.step()

    def state(self, e):
        e = self.book.get(e["id"])
        return e["state"], e.get("result"), e.get("reason")


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path / "errands")


# ------------------------------------------------------------------ 建立與檢查
def test_create_keeps_only_ids_and_times(rig):
    e = rig.add()
    on_disk = json.loads(rig.store.path.read_text())["errands"][0]
    assert on_disk == e and set(e) == {"id", "kind", "place", "due_at_ms", "source", "state", "used", "created_at_ms", "notice_accepted"}
    assert stat.S_IMODE(rig.store.path.stat().st_mode) == 0o600
    assert "notice_accepted" not in rig.add(6, source="voice")  # 用說的不帶


@pytest.mark.parametrize("minutes,place,code", [
    (0, "room_a", "errand_past"), (-1, "room_a", "errand_past"), (MAX_AHEAD_MS / MIN + 1, "room_a", "errand_too_far"),
    (5, "attic", "unknown_place"), (5, None, "unknown_place"), (5, ["room_a"], "unknown_place")])
def test_create_rejects(rig, minutes, place, code):
    with pytest.raises(ErrandError) as x:
        rig.add(minutes, place)
    assert x.value.code == code and not rig.book.all()


def test_exactly_30_days_is_allowed(rig):
    rig.add(MAX_AHEAD_MS / MIN)


def test_duplicate_is_same_place_same_minute_and_returns_existing_id(rig):
    base = (T0 // MIN + 10) * MIN
    e = rig.book.create("room_a", base, "settings_page", rig.ms, PLACES)
    with pytest.raises(ErrandError) as x:
        rig.book.create("room_a", base + 59_999, "settings_page", rig.ms, PLACES)
    assert x.value.code == "errand_duplicate" and x.value.extra == {"errand": e["id"]}
    rig.book.create("room_a", base + MIN, "settings_page", rig.ms, PLACES)
    rig.book.create("room_b", base, "settings_page", rig.ms, PLACES)
    rig.book.end(e["id"], "cancelled", None, rig.ms)
    rig.book.create("room_a", base, "settings_page", rig.ms, PLACES)  # 取消過的不算重複


def test_limit_counts_only_pending(rig):
    es = [rig.add(10 + i) for i in range(MAX_PENDING)]
    with pytest.raises(ErrandError) as x:
        rig.add(500)
    assert x.value.code == "errand_full"
    rig.book.end(es[0]["id"], "cancelled", None, rig.ms)
    rig.add(500)


def test_replace_is_one_write_and_new_id(rig):
    e = rig.add(10)
    new = rig.book.replace(e["id"], "room_a", e["due_at_ms"], rig.ms, PLACES)  # 和自己同時間不算重複
    assert new["id"] != e["id"] and rig.state(e) == ("ended", "voided", "replaced")
    with pytest.raises(ErrandError):
        rig.book.replace(new["id"], "attic", new["due_at_ms"], rig.ms, PLACES)
    assert rig.state(new)[0] == "active"  # 改失敗：原本那張還在
    with pytest.raises(ErrandError) as x:
        rig.book.replace(e["id"], "room_a", new["due_at_ms"] + MIN, rig.ms, PLACES)
    assert x.value.code == "errand_closed"


def test_local_time_parsing():
    due = local_due_ms("2027-03-04", "07:05")
    assert time.strftime("%Y-%m-%d %H:%M", time.localtime(due / 1000)) == "2027-03-04 07:05"
    for bad in (("2027-02-30", "07:00"), ("2027-3-4", "07:00"), ("2027-03-04", "7:00"), ("2027-03-04", "24:00"), (None, "07:00"), ("2027-03-04", 7)):
        with pytest.raises(ErrandError):
            local_due_ms(*bad)


def test_purge_keeps_recent_and_never_drops_pending(rig):
    keep = rig.add(60 * 24 * 20)
    for i in range(KEEP_ENDED + 5):
        rig.book.end(rig.add(10 + i)["id"], "cancelled", None, rig.ms + i)
    assert rig.book.purge(rig.ms + 100) == 5 and len(rig.book.all()) == KEEP_ENDED + 1
    rig.book.purge(rig.ms + KEEP_ENDED_MS + 1000)
    assert [e["id"] for e in rig.book.all()] == [keep["id"]]


# ------------------------------------------------------------------ 存檔
def test_write_failure_changes_nothing(rig):
    e = rig.add()
    rig.fail_writes = True
    with pytest.raises(ErrandError) as x:
        rig.add(6)
    assert x.value.code == "store_write_failed" and [i["id"] for i in rig.book.all()] == [e["id"]]


@pytest.mark.parametrize("text", ["", "{", "[]", '{"format": 9}', '{"format":1,"errands":[{"id":"x"}],"switch":{"enabled":true,"changed_at_ms":1},"runs":[]}'])
def test_corrupt_file_is_set_aside_and_switch_is_off(tmp_path, text):
    (tmp_path / "state.json").write_text(text)
    s = Store(tmp_path)
    assert s.problem == "store_reset" and s.doc == Store.empty()
    assert (tmp_path / "state.json.bad").read_text() == text


def test_unreadable_file_is_not_overwritten(tmp_path):
    (tmp_path / "state.json").mkdir()  # 讀的時候 OSError（權限問題的替身）
    s = Store(tmp_path)
    assert s.problem == "store_unreadable"
    with pytest.raises(ErrandError) as x:
        s.commit(lambda d: None)
    assert x.value.code == "store_unreadable"


# ------------------------------------------------------------------ 時間到了
def test_switch_off_only_reminds(rig):
    e = rig.add(5)
    rig.go(4.9)
    assert rig.state(e)[0] == "active"
    rig.go(0.1)
    assert rig.state(e) == ("ended", "reminded", "unattended_off") and rig.launcher.calls == []


def test_room_without_five_smooth_runs_only_reminds(rig):
    rig.open_all()
    b, a = rig.add(5, "room_b"), rig.add(6, "room_a")
    rig.go(5)
    assert rig.state(b) == ("ended", "reminded", "room_not_ready")
    rig.go(1)
    assert rig.state(a)[0] == "preparing"  # 別的房間不受影響


def test_used_is_on_disk_before_departure(rig):
    rig.open_all()
    e = rig.add(5)
    rig.go(5)
    rig.go()
    assert rig.launcher.names() == ["begin"] and rig.book.get(e["id"])["used"] is False
    rig.launcher.phase = {"phase": "ready"}
    rig.go()
    assert rig.launcher.names() == ["begin", "depart"]
    saved = next(x for x in rig.launcher.on_disk["errands"] if x["id"] == e["id"])
    assert saved["used"] is True and saved["state"] == "running"
    rig.launcher.phase = {"phase": "ended", "ok": True}
    rig.go()
    assert rig.state(e) == ("ended", "completed", None)


def test_no_departure_when_used_cannot_be_written(rig):
    rig.open_all()
    e = rig.add(5)
    rig.go(5)
    rig.launcher.phase, rig.fail_writes = {"phase": "ready"}, True
    with pytest.raises(ErrandError):
        rig.go()
    for _ in range(3):
        rig.go()
    assert "depart" not in rig.launcher.names() and "stop" in rig.launcher.names()
    rig.fail_writes = False
    rig.go()
    assert rig.state(e) == ("ended", "failed", "store_write_failed") and "depart" not in rig.launcher.names()


@pytest.mark.parametrize("phase,result", [("preparing", None), ("running", False)])
def test_restart_never_reruns(rig, phase, result):
    rig.open_all()
    e = rig.add(5)
    rig.go(5)
    if phase == "running":
        rig.launcher.phase = {"phase": "ready"}
        rig.go()
    assert rig.state(e)[0] == phase
    rig.boot()
    rig.go()
    rig.go(1)
    assert rig.state(e) == ("ended", "failed", "duckd_restarted") and rig.launcher.calls == []
    assert rig.gate.streak("room_a") == (SMOOTH_RUNS_NEEDED if phase == "preparing" else 0)  # 走到一半當掉：重算


def test_nous_disconnected_waits_in_window_then_missed(rig):
    rig.open_all()
    a = rig.add(5)
    rig.probes.connected = False
    rig.go(5)
    assert rig.state(a)[0] == "active"
    assert rig.svc.handle("errand-status", {})["errands"][0]["reason"] == "nous_disconnected"
    rig.probes.connected = True
    rig.go(9)
    assert rig.state(a)[0] == "preparing"  # 時間窗內連回來：照常
    rig.launcher.phase = {"phase": "ended", "ok": False, "reason": "low_voltage"}
    rig.go()
    assert rig.state(a) == ("ended", "failed", "low_voltage")
    b = rig.add(5)
    rig.probes.connected = False
    rig.go(5)
    rig.go(WINDOW_MS / MIN + 0.01)
    rig.probes.connected = True
    rig.go()
    assert rig.state(b) == ("ended", "missed", "nous_disconnected")


def test_disconnect_while_ready_does_not_depart(rig):
    rig.open_all()
    e = rig.add(5)
    rig.go(5)
    rig.launcher.phase, rig.probes.connected = {"phase": "ready"}, False
    rig.go(1)
    assert "depart" not in rig.launcher.names()
    rig.go(10)
    assert rig.state(e) == ("ended", "missed", "nous_disconnected") and rig.launcher.names()[-1] == "stop"


def test_missed_when_duckd_was_down(rig):
    rig.open_all()
    e = rig.add(5)
    rig.boot()
    rig.go(16)
    assert rig.state(e) == ("ended", "missed", "window_passed")


def test_unsynced_clock_decides_nothing(rig):
    rig.open_all()
    e = rig.add(5)
    rig.probes.synced = None
    rig.go(60)
    assert rig.state(e)[0] == "active"
    r = rig.svc.handle("errand-create", {"kind": "wake", "place": "room_a", "date": "2030-01-01", "time": "07:00"})
    assert r["cause"] == "errand_clock_unsynced"


def test_one_at_a_time_second_waits_then_goes(rig):
    rig.open_all()
    rig.verify_all()
    a, b = rig.add(5), rig.add(6)
    assert rig.book.near(b) == [a["id"]]
    rig.go(5)
    rig.launcher.phase = {"phase": "ready"}
    rig.go()
    rig.go(1)
    assert rig.state(b)[0] == "active"
    rig.launcher.phase = {"phase": "ended", "ok": True}
    rig.go()
    assert rig.state(a)[1] == "completed" and rig.state(b)[0] == "preparing"


def test_launcher_refusal_and_busy(rig):
    rig.open_all()
    e = rig.add(5)
    rig.launcher.code = "busy"
    rig.go(5)
    assert rig.state(e)[0] == "active"
    rig.launcher.code = "estop"
    rig.go()
    assert rig.state(e) == ("ended", "failed", "estop") and rig.launcher.calls == []


def test_without_launcher_nothing_departs(tmp_path):
    rig = Rig(tmp_path, launcher=False)
    rig.open_all()
    e = rig.add(5)
    rig.go(5)
    assert rig.state(e) == ("ended", "reminded", "departure_not_available")
    v = rig.svc.handle("errand-status", {})
    assert v["departure_available"] is False and {p["on_due"] for p in v["places"]} == {"remind"}


# ------------------------------------------------------------------ 取消、關掉、停車原因
def _running(rig):
    rig.open_all()
    e = rig.add(5)
    rig.go(5)
    rig.launcher.phase = {"phase": "ready"}
    rig.go()
    assert rig.state(e)[0] == "running"
    return e


def test_cancel_in_every_state(rig):
    a = rig.add(5)
    assert rig.svc.handle("errand-cancel", {"id": a["id"]})["errand"]["outcome"] == "cancelled"
    assert rig.svc.handle("errand-cancel", {"id": a["id"]})["ok"]  # 重複取消算成功
    assert rig.svc.handle("errand-cancel", {"id": "e_nope"})["cause"] == "errand_unknown"
    e = _running(rig)
    assert rig.svc.handle("errand-cancel", {"id": e["id"]})["stopping"] and rig.launcher.calls[-1] == ("stop", e["id"], "cancelled")
    rig.launcher.phase = {"phase": "ended", "ok": False, "reason": "cancelled"}
    rig.go()
    assert rig.state(e) == ("ended", "cancelled", "cancelled") and rig.gate.streak("room_a") == 0
    assert rig.svc.handle("errand-cancel", {"id": e["id"]})["ok"]


def test_cancel_while_preparing_never_departs(rig):
    rig.open_all()
    e = rig.add(5)
    rig.go(5)
    rig.svc.handle("errand-cancel", {"id": e["id"]})
    rig.launcher.phase = {"phase": "ready"}
    rig.go()
    assert rig.launcher.names() == ["begin", "stop"] and rig.state(e)[1] == "cancelled"


@pytest.mark.parametrize("fail", [False, True])
def test_switch_off_stops_running_errand_even_if_disk_is_full(rig, fail):
    e = _running(rig)
    rig.fail_writes = fail
    r = rig.svc.handle("errand-unattended", {"enabled": False})
    assert r["ok"] is not fail and rig.launcher.calls[-1] == ("stop", e["id"], "unattended_off")
    assert not rig.gate.enabled
    rig.fail_writes = False
    rig.go()
    assert json.loads(rig.store.path.read_text())["switch"]["enabled"] is False


@pytest.mark.parametrize("end,result,switch_on", [
    ({"reason": "tilt"}, ("voided", "tilt"), False), ({"reason": "tilt_unknown"}, ("voided", "tilt_unknown"), False),
    ({"reason": "blocked", "cause": "drive_mismatch"}, ("failed", "drive_mismatch"), False),
    ({"reason": "blocked"}, ("failed", "blocked"), True)])
def test_stop_causes(rig, end, result, switch_on):
    e = _running(rig)
    rig.launcher.phase = {"phase": "ended", "ok": False, **end}
    rig.go()
    assert rig.state(e)[1:] == result and rig.gate.enabled is switch_on and rig.gate.streak("room_a") == 0


# ------------------------------------------------------------------ 前提與總開關
def test_switch_refused_without_records(rig):
    r = rig.svc.handle("errand-unattended", {"enabled": True, "acknowledged": [*ACK, *BLOCKING]})  # 按「我知道」也不能繞過
    bad = [c for c in r["unattended"]["checks"] if c["blocks"]]
    assert (r["reason"], r["cause"]) == ("not_allowed", "blocked") and [c["id"] for c in bad] == list(BLOCKING)
    assert {(c["state"], c["reason"]) for c in bad} == {("failed", "not_verified")} and not rig.gate.enabled


@pytest.mark.parametrize("name", list(BLOCKING))
@pytest.mark.parametrize("change,status,reason", [
    ({"test_version": 99}, "not_ok", "test_version_changed"), ({"fingerprint": {"p": "old"}}, "not_ok", "parameters_changed"),
    ({"fingerprint": {}}, "not_ok", "parameters_changed"), ({"passed": False}, "unreadable", "record_invalid"),
    ({"confirmed_at_ms": "x"}, "unreadable", "record_invalid")])
def test_each_blocking_record_must_match(rig, name, change, status, reason):
    good = {"passed": True, "confirmed_at_ms": 1, "test_version": BLOCKING[name], "fingerprint": {k: digest(v) for k, v in PARAMS[name].items()}}
    rig.verify_all(**{name: {**good, **change}})
    with pytest.raises(ErrandError) as x:
        rig.gate.turn_on(rig.ms, ACK)
    bad = [i for i in rig.gate.prerequisites() if i["blocks"] == "switch" and i["status"] != "ok"]
    assert x.value.code == "blocked" and [(i["id"], i["status"], i["reason"]) for i in bad] == [(name, status, reason)]


def test_unknown_parameters_and_broken_records_block(rig):
    rig.verify_all()
    rig.gate.fingerprints["stop_phrase"] = lambda: None
    assert next(i for i in rig.gate.prerequisites() if i["id"] == "stop_phrase")["reason"] == "parameters_unknown"
    rig.gate.fingerprints["stop_phrase"] = lambda: 1 / 0
    assert next(i for i in rig.gate.prerequisites() if i["id"] == "stop_phrase")["status"] == "unreadable"
    (rig.dir / "verifications.json").write_text("{")
    assert {i["reason"] for i in rig.gate.prerequisites() if i["blocks"] == "switch"} == {"records_unreadable"}


def test_advisory_items_need_to_be_seen_first(rig):
    rig.verify_all()
    for seen in ([], ["mac_notice"]):
        r = rig.svc.handle("errand-unattended", {"enabled": True, "acknowledged": seen})
        assert r["cause"] == "needs_ack" and not rig.gate.enabled
        assert [c["id"] for c in r["unattended"]["checks"] if c["state"] != "ok"] == ACK
    r = rig.svc.handle("errand-unattended", {"enabled": True, "acknowledged": ACK})
    assert r["ok"] and r["unattended"]["enabled"] is True


def test_prerequisite_lost_after_enabling_blocks_departure_and_closes(rig):
    rig.open_all()
    e = rig.add(5)
    rig.live["tilt_stop"] = "tilt_unknown"
    rig.go(5)
    assert rig.state(e) == ("ended", "reminded", "prerequisites_not_met") and rig.launcher.calls == []
    assert rig.gate.switch_view()["reason"] == "prerequisite_tilt_stop"
    rig.live.clear()
    rig.go(1)
    assert not rig.gate.enabled  # 恢復之後也不會自己打開


def test_prerequisite_lost_while_preparing(rig):
    rig.open_all()
    e = rig.add(5)
    rig.go(5)
    rig.launcher.phase, rig.live["under_voltage_stop"] = {"phase": "ready"}, "pi_power_unknown"
    rig.go()
    assert rig.state(e)[1] == "reminded" and rig.launcher.names() == ["begin", "stop"]


def test_restart_rechecks_before_trusting_the_saved_switch(rig):
    rig.open_all()
    rig.boot()
    assert not rig.gate.enabled and rig.gate.switch_view()["checking"]
    rig.go()
    assert rig.gate.enabled
    rig.live["tilt_stop"] = "tilt_unknown"  # 開機時 IMU 還沒好：等一下
    rig.boot()
    e = rig.add(0.1)
    rig.go(0.2)
    assert rig.gate.switch_view()["checking"] and rig.state(e)[0] == "active"
    rig.live.clear()
    rig.go(0.1)
    assert rig.gate.enabled and rig.state(e)[0] == "preparing"
    rig.live["tilt_stop"] = "tilt_unknown"
    rig.boot()
    rig.go()
    rig.go(BOOT_GRACE_S / 60 + 0.01)
    assert not rig.gate.enabled and json.loads(rig.store.path.read_text())["switch"]["enabled"] is False


def test_restart_with_changed_parameters_closes_at_once(rig):
    rig.open_all()
    rig.boot()
    rig.gate.fingerprints["box_stop"] = lambda: {"p": "new camera"}
    rig.go()
    v = rig.gate.switch_view()
    assert (v["enabled"], v["checking"], v["reason"]) == (False, False, "prerequisite_box_stop")


def test_changed_at_always_differs(rig):
    rig.open_all()
    seen = [rig.gate.switch_view()["changed_at_ms"]]
    for on in (False, True, False):
        rig.svc.handle("errand-unattended", {"enabled": on, "acknowledged": ACK})
        seen.append(rig.gate.switch_view()["changed_at_ms"])
    assert all(a != b for a, b in zip(seen, seen[1:]))


# ------------------------------------------------------------------ 5 趟
def test_five_runs_rules(rig):
    g = rig.gate
    rig.smooth(n=4)
    g.record_run("x", "room_a", True, True, rig.ms, rig.route)
    assert g.streak("room_a") == 4 and [r["id"] for r in g.trips()] == ["x"]  # 沒按：不算也不歸零
    g.set_verdict("x", True)
    g.set_verdict("x", True)
    assert g.streak("room_a") == 5  # 重複按只算一次
    assert g.room_ready("room_a") and not g.room_ready("room_b")
    g.set_verdict("x", False)
    assert g.streak("room_a") == 0  # 按錯可以改最近一趟
    g.set_verdict("x", True)
    assert g.streak("room_a") == 5
    with pytest.raises(ErrandError) as err:
        g.set_verdict("r_room_a_0", False)
    assert err.value.code == "run_not_latest"
    with pytest.raises(ErrandError) as err:
        g.set_verdict("never", True)
    assert err.value.code == "run_unknown"


def test_failed_run_resets_and_cannot_be_called_smooth(rig):
    rig.smooth()
    rig.gate.record_run("bad", "room_a", False, True, rig.ms, rig.route)
    assert rig.gate.streak("room_a") == 0
    with pytest.raises(ErrandError) as x:
        rig.gate.set_verdict("bad", True)
    assert x.value.code == "run_not_completed"


def test_unattended_run_can_only_be_marked_not_smooth(rig):
    rig.smooth()
    rig.gate.record_run("u", "room_a", True, False, rig.ms, rig.route)
    assert rig.gate.room_ready("room_a") and [r["id"] for r in rig.gate.trips()] == ["u"]
    with pytest.raises(ErrandError):
        rig.gate.set_verdict("u", True)
    rig.gate.set_verdict("u", False)
    assert rig.gate.streak("room_a") == 0


def test_new_map_starts_over_and_many_unattended_runs_do_not_push_out_the_count(rig):
    rig.smooth()
    for i in range(40):
        rig.gate.record_run(f"u{i}", "room_a", True, False, rig.ms, rig.route)
    assert rig.gate.room_ready("room_a") and len(rig.store.doc["runs"]) <= 20
    rig.route = "route2"
    assert rig.gate.streak("room_a") == 0
    rig.route = None  # 地圖讀不到
    assert rig.gate.streak("room_a") == 0


def test_file_digest_follows_content(tmp_path):
    f = tmp_path / "m.json"
    d = FileDigest(f)
    assert d() is None
    f.write_text("a")
    one = d()
    f.write_text("bb")
    assert one and d() and d() != one


# ------------------------------------------------------------------ 本機介面與接上 duckd
def test_local_commands(rig):
    day = time.strftime("%Y-%m-%d", time.localtime(rig.ms / 1000 + 86400))

    def send(cmd, **f):
        r = rig.svc.handle(cmd, f)
        json.dumps(r)
        return r

    a = send("errand-create", kind="wake", place="room_a", date=day, time="07:00", source="voice")
    e = a["errand"]
    assert a["ok"] and e["source"] == "settings_page" and a["warnings"] == []  # 不能自稱是語音
    assert (e["state"], e["due_local"], e["on_due"], e["notice_accepted"]) == ("active", f"{day} 07:00", "remind", False)
    b = send("errand-create", kind="wake", place="room_a", date=day, time="07:05")
    assert [(w["code"], w["errand"]) for w in b["warnings"]] == [("close_to", e["id"])]
    d = send("errand-create", kind="wake", place="room_a", date=day, time="07:00")
    assert (d["reason"], d["cause"], d["errand"]) == ("not_allowed", "errand_duplicate", e["id"])
    assert send("errand-create", place="room_a", date=day, time="09:00")["reason"] == "invalid"
    u = send("errand-replace", id=e["id"], kind="wake", place="room_b", date=day, time="08:00")
    assert u["ok"] and u["replaced"] == e["id"]
    v = send("errand-status")
    old = next(x for x in v["errands"] if x["id"] == e["id"])
    assert (old["state"], old["outcome"], old["reason"], old["detail"]) == ("ended", "voided", "replaced", "改成另一張了")
    assert v["places"][0] == {"id": "room_a", "streak": 0, "needed": 5, "on_due": "remind"}
    assert v["clock"]["synced"] and v["max"] == 50 and v["max_days"] == 30 and v["return_home"]["ok"] is False
    assert send("errand-unattended", enabled="yes")["reason"] == "invalid"
    assert "unknown cmd" in send("errand-go")["error"]
    x = send("errand-create", kind="wake", place="attic", date=day, time="09:00")
    assert x["reason"] == "unknown_name" and "cause" not in x
    rig.probes.places_error = "places_loading"
    assert send("errand-status")["places_error"] == "places_loading"


def test_trip_answers(rig):
    rig.open_all()
    rig.gate.record_run("t1", "room_a", True, True, rig.ms, rig.route)
    rig.gate.record_run("t2", "room_b", False, True, rig.ms, rig.route, "tilt")
    t = {x["id"]: x for x in rig.svc.handle("errand-status", {})["trips"]}
    assert (t["t1"]["answer"], t["t1"]["can_smooth"], t["t1"]["can_change"]) == (None, True, True)
    assert (t["t2"]["outcome"], t["t2"]["can_smooth"], t["t2"]["reason"]) == ("failed", False, "tilt")
    r = rig.svc.handle("errand-trip-answer", {"trip": "t1", "answer": "not_smooth"})
    assert r["trip"]["answer"] == "not_smooth" and r["place"] == {"id": "room_a", "streak": 0, "needed": 5, "on_due": "remind"}
    assert rig.svc.handle("errand-trip-answer", {"trip": "t2", "answer": "smooth"})["cause"] == "run_not_completed"
    assert rig.svc.handle("errand-trip-answer", {"trip": "nope", "answer": "smooth"})["cause"] == "run_unknown"
    assert rig.svc.handle("errand-trip-answer", {"trip": "t1", "answer": True})["reason"] == "invalid"


def test_on_due_says_depart_only_when_everything_is_open(rig):
    rig.open_all()
    assert {p["id"]: p["on_due"] for p in rig.svc.handle("errand-status", {})["places"]} == {"room_a": "depart", "room_b": "remind"}


def test_every_code_has_text_and_a_protocol_reason():
    """程式裡會丟的代碼都有中文；reason 都是 duck-link 的列舉值。"""
    import re
    from pathlib import Path

    from conftest import PROTOCOL, REPO

    from duckd import errand_view
    src = "".join((Path(errand_service.__file__).parent / f).read_text() for f in ("errands.py", "errand_gate.py", "errand_service.py"))
    codes = set(re.findall(r'(?:ErrandError|StoreError)\(\s*"(\w+)"', src))
    assert len(codes) > 15 and codes <= set(errand_view.ERRORS)
    assert PROTOCOL is not None
    schema = json.loads((REPO / "nous_duck/protocol/schemas/duck-link.v0.schema.json").read_text())
    allowed = set(schema["$defs"]["reason"]["enum"])
    assert {r for r, _, _ in errand_view.ERRORS.values()} <= allowed
    assert set(errand_view.CHECKS) == {*BLOCKING, *ACK}


def test_off_by_default(h):
    assert h.core.errands is None
    assert handle(h.core, None, {"cmd": "errand-status"}, h.t)["cause"] == "errands_off"


def test_wired_to_duckd_switch_cannot_open(tmp_path):
    """接上真的核心（MockBody）：沒有紀錄、duckd 也不知道停止句與紙箱停車的參數，總開關打不開；到點不動。"""
    h = make_harness()
    (tmp_path / "map.json").write_text("{}")  # 合成
    svc = h.core.errands = errand_service.build(h.core, tmp_path / "e", tmp_path / "map.json")
    r = handle(h.core, None, {"cmd": "errand-unattended", "enabled": True, "acknowledged": ACK}, h.t)
    assert r["cause"] == "blocked" and len([c for c in r["unattended"]["checks"] if c["blocks"] and c["state"] != "ok"]) == len(BLOCKING)
    assert handle(h.core, None, {"cmd": "errand-status"}, h.t)["places_error"] == "places_off"
    assert svc.launcher is None and svc.probes.nous_connected() is True
    svc.start()
    svc.stop()
    assert not svc._thread.is_alive()


def test_presence_check_is_not_relaxed(h, tmp_path):
    """§3.4：委託單打開、單子有效時，非本機喚醒的 go_to／return_home／move 照舊被擋。"""
    (tmp_path / "map.json").write_text("{}")
    h.core.errands = errand_service.build(h.core, tmp_path / "e", tmp_path / "map.json")
    now_ms = h.core.errands.wall_ms()
    h.core.errands.book.create("room_a", now_ms + MIN, "settings_page", now_ms, PLACES)
    assert h.core.missions._presence_code(h.t) == "not_present"
