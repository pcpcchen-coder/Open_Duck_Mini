"""回充確認窗（ADR-0033 §6）與任務結果的供電欄位。

上半是 `dock_confirm.py` 的規則；下半用合成地圖＋假 duckd（mock，裡面是真的 `track_core`）＋**假插座**跑整趟回充。
假插座照「每 10 s 一筆、連續 2 筆才算」產生報告，接觸與否看 mock 的真實位置。**不是真的插座、不是實機**，秒數都沒量過。
"""

import re
from pathlib import Path

import pytest

from duck_nav import tapgo as T
from duck_nav.dock_confirm import EVIDENCE_MARGIN_S, REPORT_EXPIRE_S, ConfirmConfig, DockConfirm, unavailable, window_s
from duck_nav.geometry import to_body
from duck_nav.navigator import BASE_TO_CONTACT_M
from duck_nav.runner import FrameBuilder

from test_runner_fake_duckd import START, Rig
from test_tapgo_run import LIVING, _place
from test_voice_go import MID, VoiceRig, _run, homed  # noqa: F401  （homed 是 fixture）


def dp(state="drawing", oldest=1.0, source="lan", usable=True, got=1.0, why=None, usable_why=None, **kw):
    return {"state": state, "source": source, "usable": usable, "usable_why": usable_why, "received_age_s": got,
            "age_s": 1.0, "oldest_age_s": oldest, "why": why, "valid_s": 60, **kw}


def opened(origin="voice", source="lan", cfg=None, idle=False, t0=100.0):
    """已經停下、開了窗的確認器；停下的時間是 t0 + 1。"""
    c = DockConfirm(origin, cfg)
    if idle:
        c.watch(t0 - 50, dp("idle", source=source))
    c.begin(t0, 1)
    assert c.step(t0 + 0.5, True, dp("idle", source=source)) == ("wait", None)
    st, w = c.step(t0 + 1, False, dp("idle", source=source))
    assert st == "opened"
    return c, w


# ---------------------------------------------------------------- 規則


def test_constants_match_duckd():
    src = (Path(__file__).resolve().parents[2] / "duckd" / "duckd" / "dock_plug.py").read_text(encoding="utf-8")
    for name, v in (("REPORT_EXPIRE_S", REPORT_EXPIRE_S), ("EVIDENCE_MARGIN_S", EVIDENCE_MARGIN_S)):
        assert float(re.search(rf"^{name} = ([\d.]+)", src, re.M).group(1)) == v


@pytest.mark.parametrize("origin,source,want", [("voice", "lan", 60), ("voice", "cloud", 120), ("voice", None, 120),
                                                ("console", "lan", 90), ("console", "cloud", 120)])
def test_window_length(origin, source, want):
    assert window_s(origin, source) == want
    _, w = opened(origin, source, idle=True)
    assert w == want


@pytest.mark.parametrize("report,why", [
    (None, "no_report"), (dp(got=30.1), "report_expired"), (dp(got=None), "report_expired"),
    (dp("unknown", why="not_configured"), "not_configured"), (dp("unknown", why="no_metering"), "no_metering"),
    (dp("plug_off"), "plug_off"), (dp(usable=False, usable_why="disconnected"), "disconnected"),
    # 讀值過期：補讀一次就會恢復，照樣開窗
    (dp(usable=False, usable_why="reading_expired"), None), (dp("unknown", usable=False, usable_why="plug_unknown"), None),
    (dp(got=30.0), None),
])
def test_unavailable(report, why):
    assert unavailable(report) == why
    c = DockConfirm()
    assert c.skip_reason(report) == why
    if why is not None:  # 窗內變成這樣也提早結束
        c, _ = opened()
        assert c.step(102.0, False, report)[0] == "ended" and c.log[-1]["end"] == why


def test_only_readings_after_stopping_count():
    c, _ = opened()  # 停下 = 101
    assert c.step(130.0, False, dp(oldest=24.1))[0] == "wait"  # 最舊那筆在 105.9：停下後不到 5 s
    assert c.step(130.0, False, dp(oldest=None))[0] == "wait"  # 不知道多舊：不確認，也不退回去看 age_s
    assert c.step(130.0, False, dp(oldest=1.0, usable=False, usable_why="reading_expired"))[0] == "wait"
    assert c.step(130.0, False, dp("idle"))[0] == "wait"
    assert c.step(130.0, False, dp("foreign_load"))[0] == "wait"
    assert c.step(130.0, False, dp(oldest=24.0))[0] == "confirmed"
    assert c.log[-1]["confirm_s"] == 29.0


def test_window_expires():
    c, w = opened()
    assert c.step(101 + w - 0.1, False, dp("idle"))[0] == "wait"
    assert c.step(101 + w, False, dp("idle"))[0] == "ended" and c.log[-1]["end"] == "expired"


def test_unknown_moving_is_not_stopped():
    c = DockConfirm()
    c.begin(100.0, 1)
    for t in (101.0, 103.0, 105.0):
        assert c.step(t, None, dp())[0] == "wait"
    assert c.step(105.1, None, dp())[0] == "ended"
    assert c.log[-1] == {"attempt": 1, "opened": False, "end": "not_still", "restarts": 0, "waited_s": 5.1}


def test_unknown_after_stopped_does_not_restart():
    c, _ = opened()
    assert c.step(110.0, None, dp("idle"))[0] == "wait"
    assert c.step(120.0, None, dp(oldest=13.9))[0] == "confirmed" and c.log[-1]["restarts"] == 0


def test_moving_again_restarts_the_stop_time():
    c, _ = opened()
    assert c.step(110.0, True, dp(oldest=1.0))[0] == "wait"
    assert c.step(111.0, False, dp(oldest=1.0))[0] == "wait"  # 新的停下時間 111，不重開窗（事件只送一次）
    assert c.step(120.0, False, dp(oldest=4.1))[0] == "wait"
    assert c.step(120.0, False, dp(oldest=4.0))[0] == "confirmed" and c.log[-1]["restarts"] == 1


def test_restart_rule_is_tunable_and_bounded():
    c, _ = opened(cfg=ConfirmConfig(restart_on_moving=False))
    c.step(110.0, True, dp("idle"))
    assert c.step(120.0, False, dp(oldest=13.0))[0] == "confirmed" and c.log[-1]["restarts"] == 0
    c, w = opened()  # 讀值一直抖：最多比窗多 30 s，不會永遠等下去
    t, st = 101.0, "wait"
    while st == "wait":
        t += 1.0
        st, _ = c.step(t, int(t) % 2 == 0, dp("idle"))
    assert st == "ended" and t - 101.0 == w + 30.0
    c, _ = opened()  # 停下後又一直在動
    c.step(110.0, True, dp("idle"))
    assert c.step(115.1, True, dp("idle"))[0] == "ended" and c.log[-1]["end"] == "not_still"


def test_cloud_needs_a_usable_idle_first():
    c = DockConfirm("voice")
    assert c.skip_reason(dp(source="cloud")) == "no_idle_seen" and c.skip_reason(dp(source="lan")) is None
    c.watch(10.0, dp("idle", source="cloud", usable=False, usable_why="reading_expired"))
    c.watch(10.0, dp("drawing", source="cloud"))
    assert not c.idle_seen
    c.watch(11.0, dp("idle", source="cloud"))
    assert c.skip_reason(dp(source="cloud")) is None
    # 退出之後要重新看過，而且依據也要在退出之後
    c.left_dock(200.0)
    c.watch(210.0, dp("idle", source="cloud", oldest=10.1))
    c.watch(210.0, dp("idle", source="cloud", oldest=None))
    assert c.skip_reason(dp(source="cloud")) == "no_idle_seen"
    c.watch(210.0, dp("idle", source="cloud", oldest=10.0))
    assert c.skip_reason(dp(source="cloud")) is None


def test_source_turning_cloud_inside_the_window_still_needs_idle():
    c, _ = opened(source="lan")
    assert c.step(130.0, False, dp(oldest=1.0, source="cloud"))[0] == "wait"
    assert c.step(130.0, False, dp(oldest=1.0, source="lan"))[0] == "confirmed"


def test_missed_status_neither_closes_the_window_nor_confirms():
    fb = FrameBuilder()
    st = {"ok": True, "state": "ready", "measured": {"moving": False}, "dock_power": dp()}
    f = fb.build(st, 1.0)
    assert f.moving is False and f.dock_power["usable"] is True and f.charging is None  # 不接到即時充電訊號
    f = fb.build(None, 1.05)
    assert f.moving is None and f.dock_power["usable"] is False and unavailable(f.dock_power) is None
    assert fb.build({**st, "dock_power": None}, 1.1).dock_power is None


# ---------------------------------------------------------------- 整趟回充（假 duckd＋假插座）


class PlugRig(VoiceRig):
    """假插座：每 10 s 讀一次，`contact(第幾次進座)` 為真時有 13 W。報告的形狀照 ADR-0033 §10。"""

    def __init__(self, home, dock, source="lan", contact=lambda n: True, **kw):
        self.dock_pose, self.source, self.contact = dock, source, contact
        self.reads, self.entries, self._in = [], 0, False
        self.report_on, self.states = True, []
        super().__init__(home, **kw)

    def _advance(self, dt):
        super()._advance(dt)
        xd, _ = to_body(self.dock_pose, *self.true)
        near = xd < BASE_TO_CONTACT_M
        if near and not self._in:
            self.entries += 1
        self._in = near
        if not self.reads or self.clock.t - self.reads[-1][0] >= 10.0:
            self.reads.append((self.clock.t, near and bool(self.contact(self.entries))))

    def _fake_handle(self, req):
        if self.report_on and len(self.reads) >= 2:
            (t1, a), (t2, b) = self.reads[-2:]
            now = self.clock.t
            state = "drawing" if a and b else "idle" if not a and not b else "unknown"
            self.fake.dock_power = dp(state, source=self.source, got=0.5, oldest=now - t1, usable=state != "unknown",
                                      usable_why=None if state != "unknown" else "plug_unknown") | {"age_s": now - t2}
        else:
            self.fake.dock_power = None
        rep = super()._fake_handle(req)
        if req.get("cmd") == "drive-status":
            self.states.append((self.clock.t, rep["state"], (rep.get("owner") or {}).get("source")))
        return rep


def _go_home(homed, tmp_path, origin="voice", hook=None, **rig_kw):
    _, m0, doc = homed
    m, t = T.resolve_target(m0, return_home=True, dock_installed=True, home=doc)
    rig = PlugRig(m, m.dock.pose, start=LIVING, **rig_kw)
    _place(rig, tmp_path)
    marks = {}

    def after(n, r):
        if hook:
            hook(n, r, marks)

    code, out = _run(m, rig, tmp_path, t, max_s=1500.0, after=after, origin=origin, dock_cfg=T.DockCfg(doc),
                     mission_id=MID if origin == "voice" else None, fail_express=False)
    return code, out, rig


def _events(out, name):
    return [o for o in out if o["type"] == "event" and o["event"] == name]


def _windows(out):
    return [e for e in _events(out, "mission_progress") if e["data"].get("phase") == "dock_confirm"]


@pytest.mark.parametrize("origin,win", [("voice", 60.0), ("console", 90.0)])
def test_plug_confirms_after_stopping(homed, tmp_path, validate_event, origin, win):
    code, out, rig = _go_home(homed, tmp_path, origin)
    res = out[-1]
    assert code == 0 and res["ok"], res
    done = _events(out, "mission_done")[0]["data"]
    assert done["docked"] is True and done["charging_signal"] == "dock_plug" and "charging" not in done
    assert len(_events(out, "docked")) == 1 and not _events(out, "charging_started")
    w = _windows(out)
    assert len(w) == 1 and w[0]["data"]["window_s"] == win and w[0]["data"]["attempt"] == 1
    assert EVIDENCE_MARGIN_S < done["dock_confirm"][0]["confirm_s"] < 30
    assert res["dock"]["charging_signal"] == "dock_plug" and res["maybe_on_dock"] is True
    assert "docking" in [p["phase"] for p in res["phases"]] and "dock_confirm" not in [p["phase"] for p in res["phases"]]
    for e in (o for o in out if o["type"] == "event"):
        validate_event({k: v for k, v in e.items() if k not in ("type", "mock")} | {"type": "event"})


def test_zero_commands_keep_torque_and_ownership_during_the_window(homed, tmp_path):
    """窗內持續送 0：扭力不因閒置 10 s 被關、開車權一直是任務的（不然 duckd 會以為控制台開的任務結束了）。"""
    span = {}

    def hook(n, rig, _):
        beat = rig.beats[-1] if rig.beats else {}
        if rig._in and rig.speeds() == 0 and not beat.get("release"):
            span.setdefault("t0", rig.clock.t)
            span["t1"] = rig.clock.t

    code, out, rig = _go_home(homed, tmp_path, "console", hook)
    assert code == 0
    inside = [(s, o) for t, s, o in rig.states if span["t0"] + 0.5 < t < span["t1"] - 0.5]
    assert span["t1"] - span["t0"] > 11 and inside and set(inside) == {("ready", "mission")}
    last = [s for s in rig.sent if s["cmd"] == "drive-cmd"][-100:]
    assert all(s["vx"] == 0.0 and s["yaw"] == 0.0 for s in last)


def test_retries_three_times_then_fails_honestly(homed, tmp_path):
    code, out, rig = _go_home(homed, tmp_path, contact=lambda n: False)
    res = out[-1]
    assert code == 1 and res["reason"] == "dock_failed" and rig.entries == 3
    assert [w["data"]["attempt"] for w in _windows(out)] == [1, 2, 3]
    assert [r["end"] for r in res["dock"]["dock_confirm"]] == ["expired"] * 3
    assert not _events(out, "docked") and not res["dock"]["docked"]
    assert res["maybe_on_dock"] is True and "等過充電座插座" in res["message"]


def test_second_attempt_can_confirm(homed, tmp_path):
    code, out, _ = _go_home(homed, tmp_path, contact=lambda n: n >= 2)
    assert code == 0 and _events(out, "mission_done")[0]["data"]["attempts"] == 2
    assert [r["end"] for r in out[-1]["dock"]["dock_confirm"]] == ["expired", "confirmed"]


def test_window_time_is_not_taken_from_the_mission_limit(homed, tmp_path):
    """三個窗各 120 s：整趟超過任務時限，但走路用的時間沒超過，所以是 dock_failed，不是 timeout。"""
    code, out, rig = _go_home(homed, tmp_path, contact=lambda n: False, source="cloud")
    res = out[-1]
    waited = sum(r.get("waited_s", 0) for r in res["dock"]["dock_confirm"])
    total = rig.states[-1][0] - rig.states[0][0]
    assert res["reason"] == "dock_failed" and waited > 350
    assert total > out[0]["time_limit_s"] > total - waited


def test_mission_limit_still_applies_to_driving(homed, tmp_path, monkeypatch):
    monkeypatch.setattr(T, "time_limit", lambda s: 20.0)
    _, out, _ = _go_home(homed, tmp_path)
    assert out[-1]["reason"] == "timeout"


def test_no_plug_report_behaves_as_before(homed, tmp_path):
    def off(n, rig, _):
        rig.report_on = False

    _, out, _ = _go_home(homed, tmp_path, hook=off)
    res = out[-1]
    assert res["reason"] == "dock_failed" and not _windows(out)
    assert [r["end"] for r in res["dock"]["dock_confirm"]] == ["no_report"] * 3 and "用不了" in res["message"]


@pytest.mark.parametrize("when", ["window", "retreat", "out"])
def test_stop_phrase_and_maybe_on_dock(homed, tmp_path, when):
    """倒退到底之後被喊停：還在窗內、退出途中都記「可能在座上」；開出來之後就不記。"""
    def hook(n, rig, mk):
        if mk.get("done") or rig.entries == 0:
            return
        xd, _ = to_body(rig.dock_pose, *rig.true)
        moving = rig.speeds() > 0
        mk["still"] = mk.get("still", 0) + (0 if moving else 1)
        go = {"window": mk["still"] > 100, "retreat": mk["still"] > 100 and moving and 0.3 < xd < 0.5,
              "out": mk["still"] > 100 and xd > 0.85}[when]
        if go:
            mk["done"] = True
            rig.voice_stop_now()

    _, out, rig = _go_home(homed, tmp_path, hook=hook, contact=lambda n: False)
    res = out[-1]
    assert res["reason"] == "cancelled" and res["cause"] == "local_voice"
    assert res["maybe_on_dock"] is (when != "out")


# ---------------------------------------------------------------- 供電欄位


def _power_rig(home, gap=0.0, trip=None, old_trip=None, at=250):
    rig = Rig(home, start=START)
    base, n = rig._fake_handle, {"k": 0}

    def handle(req):
        rep = base(req)
        if req["cmd"] == "drive-cmd":
            n["k"] += 1
        if req["cmd"] == "drive-status":
            late = n["k"] > at
            lv = {**rep["low_voltage"], "last_trip": trip if late and trip else old_trip,
                  "pi": {"throttled": None, "monitored": False, "unmonitored_s": 40.0 + (gap if late else 0.0)}}
            rep = {**rep, "low_voltage": lv}
            if late and trip is not None:
                rep.update(state="stopping", fault=["low_voltage：mock"], owner=None)
        return rep

    rig._fake_handle = handle
    assert rig.runner.begin("hallway", START)["status"] == "accepted"
    rig.run(200)
    r = rig.runner.result
    ev = [e for e in r.events if e["event"] in ("mission_done", "mission_failed")]
    assert r.done and len(ev) == 1
    return r, ev[0]


@pytest.mark.parametrize("kind", ["drive_servo", "pi_under_voltage"])
def test_low_voltage_kind_keeps_the_cause(home, validate_event, kind):
    old = {"t": 1.0, "kind": "drive_servo", "why": "上一趟"}
    r, ev = _power_rig(home, trip={"t": 99.0, "kind": kind, "why": "mock"}, old_trip=old)
    assert r.cause == "low_voltage" and ev["reason"] == "cancelled"
    assert ev["data"]["cause"] == "low_voltage" and ev["data"]["low_voltage_kind"] == kind
    validate_event(ev)


def test_previous_trip_is_not_this_trips_kind(home):
    old = {"t": 1.0, "kind": "pi_under_voltage", "why": "上一趟"}
    r, ev = _power_rig(home, trip=dict(old), old_trip=old)  # 停了，但 last_trip 還是上一趟那筆
    assert r.cause == "low_voltage" and "low_voltage_kind" not in ev["data"]
    r, ev = _power_rig(home, old_trip=old)
    assert r.ok and "low_voltage_kind" not in ev["data"]


def test_pi_unmonitored_seconds_are_this_trips_only(home):
    r, ev = _power_rig(home, gap=2.34)
    assert r.ok and ev["data"]["pi_unmonitored_s"] == 2.3
    _, ev = _power_rig(home)
    assert "pi_unmonitored_s" not in ev["data"]
