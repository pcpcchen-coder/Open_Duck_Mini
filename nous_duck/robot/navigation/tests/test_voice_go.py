"""用說的出發的導航端（ADR-0032）：`--place`、`--return-home`、對外階段事件與節流、任務心跳、出發前讀 `mission_listen`、
語音停車以 `cancelled` 結束。

合成地圖（fixture）＋假 duckd（mock，`servo_console/fake_duckd.py`，裡面是真的 `track_core`）。假 duckd 還沒有 `mission`、
`mission_listen`（A 線還沒做），這裡在測試裡包一層模擬 ADR-0032 §4.1.2 的格式。**不是真的 duckd、不是實機**。
"""

import io
import json
import math
import shutil

import pytest

from duck_nav import homebase as H
from duck_nav import tapgo as T
from duck_nav.geometry import Pose2D
from duck_nav.mapfile import load_map
from duck_nav.runner import NavRunner, RunnerConfig, public_phase, stage1_navigator, voice_stop

from conftest import MAP_PATH
from test_runner_fake_duckd import START, Rig
from test_tapgo_run import LIVING, _place

MID = "vm_0007"


class VoiceRig(Rig):
    """假 duckd＋ADR-0032 §4.1.2 的任務心跳（mock）：收 `mission`，`drive-status` 回報 `mission_listen`。"""

    def __init__(self, home, listen=True, listen_reason=None, degraded=None, with_voice_stop=False, **kw):
        self.beats: list[dict] = []
        self.listen, self.listen_reason, self.degraded = listen, listen_reason, degraded
        self.listen_id = None  # 最近一次心跳的 id（duck-voice 回 ack 的對象）
        self.last_stop_override = None
        self.with_voice_stop = with_voice_stop
        self.voice_stop_field = None
        super().__init__(home, **kw)

    def _fake_handle(self, req):
        if req.get("cmd") == "mission":
            self.beats.append(dict(req))
            if not req.get("release"):
                self.listen_id = req["id"]
            return {"ok": True}
        rep = self.fake.handle(req)
        if req.get("cmd") == "drive-status" and isinstance(rep, dict):
            rep = dict(rep)
            if self.listen_id is not None and self.listen is not None:
                rep["mission_listen"] = {"id": self.listen_id, "listening": self.listen, "reason": self.listen_reason,
                                         "degraded": self.degraded, "age_s": 0.2}
            if self.last_stop_override is not None:
                rep["last_stop"] = self.last_stop_override
            if self.voice_stop_field is not None:
                rep["voice_stop"] = self.voice_stop_field
        return rep

    def voice_stop_now(self, cause="local_voice", mission_id=MID):
        """duckd 收到停止句（或停止句沒在聽）：用操作者身分停車，last_stop 記原因與任務 id（A 線，§4.1.2）。"""
        assert self.fake.handle({"cmd": "drive-stop", "source": "operator"})["ok"]
        self.last_stop_override = {"source": "operator", "why": cause, "t": round(self.clock.t, 3), "cause": cause,
                                   "mission_id": mission_id}
        if self.with_voice_stop:
            self.voice_stop_field = {"mission_id": mission_id, "keyword_id": "duck_stop", "t_ms": 1, "at": self.clock.t,
                                     "stale": False, "cause": cause}


def _run(home_map, rig, state, target, max_s=600.0, after=None, stop_at=None, **kw):
    out, n = [], {"n": 0}

    def sleep(dt):
        rig._advance(dt)
        n["n"] += 1
        if after:
            after(n["n"], rig)
        if n["n"] * dt > max_s:
            raise AssertionError("跑太久")

    code = T.run_mission(home_map, target.get("x"), target.get("y"), target.get("yaw"), state, rig.request, None,
                         emit=out.append, clock=rig.clock, sleep=sleep, target=target,
                         stop_requested=lambda: stop_at is not None and n["n"] >= stop_at, **kw)
    json.dumps(out)
    return code, out


def _moving_cmds_before(rig, idx):
    return [s for s in rig.sent[:idx] if s["cmd"] == "drive-cmd" and (abs(s["vx"]) > 1e-4 or abs(s["yaw"]) > 1e-4)]


# ---------------------------------------------------------------- 目的地


def test_resolve_place_and_unknown_place(home):
    m, t = T.resolve_target(home, place="hallway")
    p = home.places["hallway"]
    assert m is home and t == {"kind": "place", "place": "hallway", "x": p.x, "y": p.y, "yaw": p.yaw}
    _, t = T.resolve_target(home, place="brother_bedside")
    assert t["yaw"] == pytest.approx(math.pi)  # 地點有朝向就用（到了照 ADR-0030 的終點轉向）
    _, t = T.resolve_target(home, place="nowhere")
    assert t == {"kind": "place", "place": "nowhere", "code": "unknown_place"}
    _, t = T.resolve_target(home, at=(1.0, 2.0, None))
    assert t["kind"] == "point" and (t["x"], t["y"], t["yaw"]) == (1.0, 2.0, None)


def test_return_home_needs_dock_installed_then_a_dock(home):
    """第 10 題：沒有過渡版。dock_installed 關著就照實拒絕，不改成走到座前；沒設充電座也拒絕。"""
    _, t = T.resolve_target(home, return_home=True, dock_installed=False, home={"dock_wall": [0.0, 1.5, 0.0]})
    assert t["code"] == "dock_not_installed" and "x" not in t
    _, t = T.resolve_target(home, return_home=True, dock_installed=True, home=None)
    assert t["code"] == "no_dock"


def test_dock_from_home_matches_synthetic_dock(home):
    """覆蓋檔的牆點 → 觸點平面：合成的家的 dock 段就是牆點 (0, 1.5) 面向 0、觸點離牆 0.07 m。"""
    d = T.dock_from_home({"dock_wall": [0.0, 1.5, 0.0]})
    assert d.place == "dock" and d.tag_id == -1
    assert d.pose.x == pytest.approx(home.dock.pose.x) and d.pose.y == pytest.approx(home.dock.pose.y)
    assert d.pose.yaw == pytest.approx(home.dock.pose.yaw)
    # 斜的牆也照面向推
    d2 = T.dock_from_home({"dock_wall": [1.0, 1.0, math.pi / 2]})
    assert (d2.pose.x, d2.pose.y) == pytest.approx((1.0, 1.07))


def test_return_home_goal_is_navigator_staging_point(home):
    m, t = T.resolve_target(home, return_home=True, dock_installed=True, home={"dock_wall": [0.0, 1.5, 0.0]})
    assert m is not home and m.dock.place == "dock" and home.dock.place == "dock" and home.dock.tag_id == 0  # 原本的地圖沒被改
    nav = stage1_navigator(m)
    nav.loc.set_pose(LIVING, 0.02, 0.05)
    assert nav.return_home()["status"] == "accepted"
    g = nav.mission.goal
    assert (t["x"], t["y"], t["yaw"]) == pytest.approx((g.x, g.y, g.yaw))


# ---------------------------------------------------------------- 對外階段與語音停車（純函式）


def test_public_phase_mapping(home):
    nav = stage1_navigator(home)
    assert public_phase(nav) is None
    nav.loc.set_pose(START, 0.02, 0.05)
    nav.go_to("hallway")
    for internal, want in [("planning", "replanning"), ("navigating", "moving"), ("final_turn", "arriving"),
                           ("dock_back", "docking"), ("undocking", "undocking")]:
        nav.mission.phase = internal
        assert public_phase(nav) == want
    nav.mission.phase, nav._turning = "navigating", True
    assert public_phase(nav) == "turning"
    nav._stopzone_since = 1.0
    assert public_phase(nav) == "stopped_obstacle"


def test_voice_stop_only_new_last_stop_with_voice_cause():
    base = {"source": "operator", "why": "stop", "t": 1.0}
    new = {"source": "operator", "why": "x", "t": 5.0, "cause": "local_voice", "mission_id": MID}
    assert voice_stop({"last_stop": base}, base, MID) is None  # 任務開始前就有的，不算
    assert voice_stop({"last_stop": {**base, "t": 3.0}}, base, MID) is None  # 新的、但不是語音
    assert voice_stop({"last_stop": new}, base, MID) == {"cause": "local_voice", "mission_id": MID, "stale": False}
    assert voice_stop({"last_stop": new}, base, "other")["stale"] is True  # duckd 寧可多停：照樣算，標 stale
    nl = {**new, "cause": "voice_not_listening"}
    assert voice_stop({"last_stop": nl}, None, MID)["cause"] == "voice_not_listening"


def test_voice_stop_prefers_duckd_voice_stop_field():
    """A 線的 `voice_stop` 欄位優先；它自己標的 `stale` 照用；任務開始前就有的那筆不算。"""
    vs = {"mission_id": MID, "keyword_id": "duck_stop", "t_ms": 123, "at": 9.0, "stale": False, "cause": "local_voice"}
    assert voice_stop({"voice_stop": vs, "last_stop": None}, (None, None), MID) == {"cause": "local_voice", "mission_id": MID,
                                                                                   "stale": False}
    assert voice_stop({"voice_stop": vs}, (vs, None), MID) is None
    assert voice_stop({"voice_stop": {**vs, "stale": True}}, (None, None), MID)["stale"] is True


@pytest.mark.parametrize("ml, why", [
    (None, "no_listen_report"),
    ({"id": "other", "listening": True, "age_s": 0.1}, "other_mission"),
    ({"id": MID, "listening": False, "reason": "no_mic", "age_s": 0.1}, "no_mic"),
    ({"id": MID, "listening": False, "age_s": 0.1}, "not_listening"),
    ({"id": MID, "listening": True, "age_s": 1.5}, "stale"),
    ({"id": MID, "listening": True}, "stale"),
    ({"id": MID, "listening": True, "age_s": 0.3, "degraded": "self_playback"}, None),  # 第 11 題選 c：只記錄、不擋
    ({"id": MID, "listening": True, "age_s": 0.0, "degraded": None}, None),
])
def test_listen_problem(ml, why):
    st = {"ok": True} if ml is None else {"ok": True, "mission_listen": ml}
    assert T.listen_problem(st, MID) == why
    assert T.listen_problem(None, MID) == "duckd_unreachable"


# ---------------------------------------------------------------- 執行器：心跳、階段、departing


def test_runner_heartbeat_phases_and_departing_before_first_motion(home):
    r = VoiceRig(home)
    r.runner = NavRunner(r.nav, r.request, clock=r.clock, cfg=RunnerConfig(origin="voice", mission_id=MID))
    at_departing = {}
    orig = r.runner._phase_event

    def spy(phase, detail, now):
        if phase == "departing":
            at_departing["i"] = len(r.sent)
        orig(phase, detail, now)

    r.runner._phase_event = spy
    assert r.runner.begin("hallway", START)["status"] == "accepted"
    r.run(120)
    res = r.runner.result
    assert res.ok, (res.reason, res.cause)
    # departing 在第一筆前進或轉動之前（ADR-0032 §3.3 第 5 步）
    assert "i" in at_departing and not _moving_cmds_before(r, at_departing["i"])
    assert any(s["cmd"] == "drive-cmd" and abs(s["vx"]) > 1e-4 for s in r.sent[at_departing["i"]:])
    ph = res.phases
    assert ph[0]["phase"] == "departing" and {"moving", "arriving"} <= {p["phase"] for p in ph}
    assert all(a["phase"] != b["phase"] for a, b in zip(ph, ph[1:]))  # 同一階段不重發
    assert all(b["t"] - a["t"] >= 2.0 - 1e-6 for a, b in zip(ph[1:], ph[2:]))  # departing 之後最快每 2 s 一則
    evs = [e for e in res.events if e.get("event") == "mission_progress" and (e.get("data") or {}).get("phase_change")]
    assert [e["data"]["phase"] for e in evs] == [p["phase"] for p in ph]
    assert all(e["request_id"] == MID and e["data"]["origin"] == "voice" for e in evs)
    # 心跳：同一個 id、origin、ttl 1 s，約每 0.5 s；出發前是 preparing；最後 release
    live = [b for b in r.beats if not b.get("release")]
    assert all(b["id"] == MID and b["origin"] == "voice" and b["ttl_s"] == 1.0 for b in live)
    assert live[0]["phase"] == "preparing" and {"departing", "moving"} & {b["phase"] for b in live}
    t_run = len([s for s in r.sent if s["cmd"] == "drive-status"]) * 0.05
    assert abs(len(live) - t_run / 0.5) <= 2
    assert r.beats[-1] == {"cmd": "mission", "id": MID, "release": True}
    assert res.mission_beat["sent"] == len(live) and res.mission_beat["failed"] == 0 and res.mission_beat["released"]["ok"]


def test_old_duckd_without_mission_cmd_still_runs_console_mission(home):
    """舊版 duckd 回 unknown cmd：控制台任務照樣走，只記一筆（語音任務另外由出發前檢查擋）。"""
    r = Rig(home)
    assert r.runner.begin("hallway", START)["status"] == "accepted"
    r.run(120)
    mb = r.runner.result.mission_beat
    assert r.runner.result.ok and mb["id"] == "m_0001" and mb["origin"] == "console"
    assert mb["sent"] > 0 and mb["failed"] == mb["sent"] and "unknown cmd" in mb["error"]


# ---------------------------------------------------------------- run_mission：地點、語音出發前檢查、語音停車


def test_run_place_console(home, tmp_path):
    rig = VoiceRig(home, start=LIVING)
    _place(rig, tmp_path)
    m, t = T.resolve_target(home, place="hallway")
    code, out = _run(m, rig, tmp_path, t)
    acc, res = out[0], out[-1]
    assert code == 0 and acc["type"] == "accepted" and acc["target"] == {"kind": "place", "place": "hallway"}
    assert acc["origin"] == "console" and acc["mission_id"] == "m_0001"
    assert res["ok"] and res["target"] == {"kind": "place", "place": "hallway"} and res["phases"][0]["phase"] == "departing"
    assert res["final_yaw"] is None  # 合成地圖的 hallway 沒有朝向
    assert rig.beats[-1]["release"] and not T.mission_locked(tmp_path)


def test_unknown_place_result_without_lock_or_motion(home, tmp_path):
    rig = VoiceRig(home, start=LIVING)
    _place(rig, tmp_path)
    _, t = T.resolve_target(home, place="nowhere")
    code, out = _run(home, rig, tmp_path, t)
    assert code == 1 and len(out) == 1 and out[0]["code"] == "unknown_place" and out[0]["target"]["place"] == "nowhere"
    assert not [s for s in rig.sent if s["cmd"].startswith("drive-") and s["cmd"] != "drive-status"]


@pytest.mark.parametrize("listen, reason, why", [(None, None, "no_listen_report"), (False, "model_not_loaded", "model_not_loaded")])
def test_voice_run_refused_when_stop_phrase_not_listening(home, tmp_path, listen, reason, why):
    rig = VoiceRig(home, start=LIVING, listen=listen, listen_reason=reason)
    _place(rig, tmp_path)
    m, t = T.resolve_target(home, place="hallway")
    code, out = _run(m, rig, tmp_path, t, origin="voice", mission_id=MID)
    res = out[-1]
    assert code == 1 and len(out) == 1 and res["code"] == "voice_not_listening" and res["listen_why"] == why
    assert res["mission_id"] == MID and res["origin"] == "voice"
    assert not [s for s in rig.sent if s["cmd"].startswith("drive-") and s["cmd"] != "drive-status"]  # 車沒動、也沒 start
    assert rig.beats[0]["phase"] == "preparing" and rig.beats[-1] == {"cmd": "mission", "id": MID, "release": True}
    assert not T.mission_locked(tmp_path)


def test_voice_run_departs_when_listening_even_degraded(home, tmp_path):
    rig = VoiceRig(home, start=LIVING, degraded="self_playback")
    _place(rig, tmp_path)
    m, t = T.resolve_target(home, place="hallway")
    code, out = _run(m, rig, tmp_path, t, origin="voice", mission_id=MID, fail_express=False)
    res = out[-1]
    assert code == 0 and res["ok"] and res["mission_id"] == MID and out[0]["mission_id"] == MID
    assert all(b["id"] == MID for b in rig.beats)
    assert res["fail_express"] is None


@pytest.mark.parametrize("with_vs", [False, True])
@pytest.mark.parametrize("cause, zh", [("local_voice", "聽到停止"), ("voice_not_listening", "停止句沒在聽")])
def test_voice_stop_mid_run_ends_cancelled_with_cause(home, tmp_path, cause, zh, with_vs):
    rig = VoiceRig(home, start=LIVING, with_voice_stop=with_vs)
    _place(rig, tmp_path)
    m, t = T.resolve_target(home, place="hallway")

    def after(n, rig):
        if n == 120:  # 出發約 6 s 後
            rig.voice_stop_now(cause)

    code, out = _run(m, rig, tmp_path, t, origin="voice", mission_id=MID, after=after, fail_express=False)
    res = out[-1]
    assert code == 1 and res["reason"] == "cancelled" and res["cause"] == cause and zh in res["message"]
    assert res["voice_stop"] == {"cause": cause, "mission_id": MID, "stale": False}
    assert res["head_look"]["released"]["rise"] is True  # 人在旁邊、不是安全原因：抬頭
    assert any(o["type"] == "event" and o["event"] == "mission_failed" and o["reason"] == "cancelled"
               and o["data"]["cause"] == cause for o in out)
    assert res["pose_written"] and rig.beats[-1]["release"]
    rig.run_fake(1.0)
    assert rig.speeds() == 0.0


def test_operator_stop_without_voice_cause_is_unchanged(home, tmp_path):
    """控制台停止鈕（沒有語音原因）照舊是 operator_preempted，不被誤判成語音停車。"""
    rig = VoiceRig(home, start=LIVING)
    _place(rig, tmp_path)
    m, t = T.resolve_target(home, place="hallway")

    def after(n, rig):
        if n == 120:
            assert rig.fake.handle({"cmd": "drive-stop", "source": "operator"})["ok"]

    code, out = _run(m, rig, tmp_path, t, after=after)
    assert out[-1]["cause"] == "operator_preempted" and out[-1]["voice_stop"] is None


# ---------------------------------------------------------------- 回充


@pytest.fixture
def homed(tmp_path):
    """合成地圖的複本＋控制台設的鴨子的家（覆蓋檔，mock）。"""
    p = tmp_path / "home.duckmap.json"
    shutil.copy(MAP_PATH, p)
    assert H.main(["set", "--map", str(p), "--at", "0.3,2.2", "--no-duckd-check"]) == 0
    m, hp = H.load_map_with_home(p)
    return p, m, H.read_home(hp)


def test_return_home_runs_dock_flow_and_never_claims_charging(homed, tmp_path):
    """沒有充電量測（假 duckd 也沒有）：走到座前、轉身、倒退，等不到訊號就退出重試，3 次後 dock_failed。
    不說已接上、不說在充電（ADR-0032 §2.4.1 第 3 項）。這只是流程的 mock 測試，不代表實機對得準。"""
    _, m0, doc = homed
    state = tmp_path / "state"
    m, t = T.resolve_target(m0, return_home=True, dock_installed=True, home=doc)
    rig = VoiceRig(m, start=LIVING)
    _place(rig, state)
    code, out = _run(m, rig, state, t, fail_express=False)
    acc, res = out[0], out[-1]
    assert acc["type"] == "accepted" and acc["target"] == {"kind": "return_home", "place": "dock"}
    assert acc["time_limit_s"] >= T.DOCK_EXTRA_S
    assert code == 1 and res["reason"] == "dock_failed" and "沒有接上充電座" in res["message"]
    assert res["dock"]["detail"] == "no_charging_signal" and res["dock"]["attempts"] == 3 and not res["dock"]["charging"]
    assert not any(o.get("event") in ("docked", "charging_started") for o in out if o["type"] == "event")
    phases = [p["phase"] for p in res["phases"]]
    assert phases[0] == "departing" and "docking" in phases
    assert any(s["cmd"] == "drive-cmd" and s["vx"] < 0 for s in rig.sent)  # 真的有倒退（mock）
    assert res["final_yaw"] is None


def test_return_home_refused_by_default(homed, tmp_path):
    _, m0, doc = homed
    _, t = T.resolve_target(m0, return_home=True, dock_installed=False, home=doc)
    rig = VoiceRig(m0, start=LIVING)
    code, out = _run(m0, rig, tmp_path, t)
    assert code == 1 and out[-1]["code"] == "dock_not_installed" and "dock_installed" in out[-1]["message"]
    assert not [s for s in rig.sent if s["cmd"].startswith("drive-") and s["cmd"] != "drive-status"]


# ---------------------------------------------------------------- 命令列


def _cli(argv, request=None):
    buf = io.StringIO()
    code = T.main(argv, request=request or (lambda req: None), boot=None, stdout=buf)
    return code, [json.loads(line) for line in buf.getvalue().splitlines()]


def test_cli_check_place_and_return_home(homed, tmp_path):
    p, _, _ = homed
    st = str(tmp_path / "state")
    code, out = _cli(["check", "--map", str(p), "--place", "nowhere", "--state-dir", st])
    assert code == 1 and out[0]["code"] == "unknown_place" and out[0]["target"] == {"kind": "place", "place": "nowhere"}
    code, out = _cli(["check", "--map", str(p), "--return-home", "--state-dir", st])
    assert code == 1 and out[0]["code"] == "dock_not_installed"
    code, out = _cli(["check", "--map", str(p), "--return-home", "--dock-installed", "--state-dir", st])
    assert code == 1 and out[0]["code"] == "duckd_unreachable" and out[0]["target"]["kind"] == "return_home"
    code, out = _cli(["check", "--map", str(MAP_PATH), "--return-home", "--dock-installed", "--state-dir", st])
    assert code == 1 and out[0]["code"] == "no_dock"  # 沒有覆蓋檔：不用地圖本體的 dock 段


@pytest.mark.parametrize("argv", [
    ["check", "--place", "hallway", "--at", "1,1"],
    ["check"],
    ["check", "--place", "hallway", "--origin", "voice"],
    ["run", "--place", "hallway", "--origin", "voice"],
    ["run", "--place", "hallway", "--mission-id", "bad id!"],
])
def test_cli_usage_errors(argv, tmp_path):
    code, out = _cli(argv[:1] + ["--map", str(MAP_PATH), "--state-dir", str(tmp_path)] + argv[1:])
    assert code == 2 and out[0]["error"]["code"] == "usage"


def test_cli_run_voice_refused_without_listen(tmp_path):
    """命令列外殼：語音任務、連不上 duckd → 出發前的檢查就擋（不會走到 mission_listen）。"""
    code, out = _cli(["run", "--map", str(MAP_PATH), "--place", "hallway", "--origin", "voice", "--mission-id", MID,
                      "--state-dir", str(tmp_path)])
    assert code == 1 and out[-1]["type"] == "result" and out[-1]["code"] == "duckd_unreachable"
    assert out[-1]["origin"] == "voice" and out[-1]["mission_id"] == MID


def test_map_loaded_once_is_unchanged(home):
    assert load_map(MAP_PATH).dock == home.dock


# ---------------------------------------------------------------- 2026-12-21 後續：出發前的語音停車、stdin 關掉、充電座數值可調


def test_voice_stop_same_id_counts_only_when_id_is_unique():
    """duckd 開 tapgo 之後、第一次讀到之前就停了：基準裡已經是這一趟的 voice_stop。語音任務的 id 每趟不同才這樣認；
    控制台任務的 id（m_0001）每趟重複，上一趟留下的不能算。"""
    vs = {"mission_id": MID, "stale": False, "cause": "local_voice"}
    assert voice_stop({"voice_stop": vs}, (vs, None), MID, id_unique=True)["cause"] == "local_voice"
    assert voice_stop({"voice_stop": vs}, (vs, None), MID, id_unique=False) is None
    old = {**vs, "mission_id": "vm_0001"}
    assert voice_stop({"voice_stop": old}, (old, None), MID, id_unique=True) is None


def test_voice_stop_before_runner_starts_is_cancelled_with_cause(home, tmp_path):
    """tapgo 剛開、還在檢查時就聽到停止句（duckd 已經停車、記了 voice_stop）：不出發、以 cancelled＋local_voice 結束。"""
    rig = VoiceRig(home, start=LIVING, with_voice_stop=True)
    _place(rig, tmp_path)
    rig.voice_stop_field = {"mission_id": MID, "keyword_id": "duck_stop", "t_ms": 1, "at": rig.clock.t, "stale": False,
                            "cause": "local_voice"}
    m, t = T.resolve_target(home, place="hallway")
    code, out = _run(m, rig, tmp_path, t, origin="voice", mission_id=MID)
    res = out[-1]
    assert code == 1 and len(out) == 1 and res["reason"] == "cancelled" and res["cause"] == "local_voice"
    assert res["code"] == "cancelled" and "聽到停止" in res["message"] and res["voice_stop"]["mission_id"] == MID
    assert not [s for s in rig.sent if s["cmd"].startswith("drive-") and s["cmd"] != "drive-status"]
    assert rig.beats[-1] == {"cmd": "mission", "id": MID, "release": True} and not T.mission_locked(tmp_path)


def test_stdin_closed_after_voice_stop_reports_voice_cause(home, tmp_path):
    """stdin 被關時（duckd 語音停車 3.5 s 後也會關）先看 voice_stop：有就用那個原因，不記成 console_gone。"""
    rig = VoiceRig(home, start=LIVING, with_voice_stop=True)
    _place(rig, tmp_path)
    m, t = T.resolve_target(home, place="hallway")

    def after(n, rig):
        if n == 100:  # 只記 voice_stop、不讓 duckd 停車：只有 stdin 這條路會發現
            rig.voice_stop_field = {"mission_id": MID, "keyword_id": "duck_stop", "t_ms": 2, "at": rig.clock.t,
                                    "stale": False, "cause": "voice_not_listening"}

    code, out = _run(m, rig, tmp_path, t, origin="voice", mission_id=MID, after=after, stop_at=101, fail_express=False)
    assert out[-1]["cause"] == "voice_not_listening" and out[-1]["reason"] == "cancelled"


def test_console_stdin_closed_is_still_console_gone(home, tmp_path):
    rig = VoiceRig(home, start=LIVING)
    _place(rig, tmp_path)
    m, t = T.resolve_target(home, place="hallway")
    code, out = _run(m, rig, tmp_path, t, stop_at=60)
    assert out[-1]["cause"] == "console_gone"


def test_dock_values_are_tunable_without_code_change(home):
    d = T.dock_from_home({"dock_wall": [0.0, 1.5, 0.0]}, contact_m=0.09, staging_m=0.6)
    assert d.pose.x == pytest.approx(0.09) and d.staging_distance_m == 0.6
    m, t = T.resolve_target(home, return_home=True, dock_installed=True, home={"dock_wall": [0.0, 1.5, 0.0]},
                            dock_contact_m=0.09, dock_staging_m=0.6)
    assert m.dock.pose.x == pytest.approx(0.09) and m.dock.staging_distance_m == 0.6


@pytest.mark.parametrize("flag, val", [("--dock-contact-m", "0.5"), ("--dock-staging-m", "0.1")])
def test_cli_dock_values_out_of_range(flag, val, tmp_path):
    code, out = _cli(["check", "--map", str(MAP_PATH), "--state-dir", str(tmp_path), "--return-home", flag, val])
    assert code == 2 and out[0]["error"]["code"] == "usage"
