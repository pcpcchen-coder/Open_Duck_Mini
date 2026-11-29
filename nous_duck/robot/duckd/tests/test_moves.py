"""具名動作（語音動作對應表 moves.json）：讀表、hello.moves、gesture 播放、試播、gesture_done 的每條中止路徑。

全部用 MockBody 與合成的對應表（mock），**不是實機驗證**。對應表的格式與驗證是 E 線的 `duck_settings.moves`。
"""
import json
import math

import pytest
from conftest import PROTOCOL, make_harness

from duckd.limits import HEAD_JOINTS
from duckd.localctl import handle
from duckd.moves import TOTAL_MAX_S, MovesSource, compile_move

D = math.radians


def write_moves(d, moves, rev=1):
    (d / "moves.json").write_text(json.dumps({"schema_version": 1, "revision": rev, "moves": moves}, ensure_ascii=False))


def builtin(**over):
    from duck_settings.moves import builtin_moves
    out = []
    for m in builtin_moves():
        out.append({**m, **over.get(m["id"], {})})
    return out


WAVE = {"id": "wave_hi", "label": "打招呼", "phrases": ["打招呼"], "enabled": True,
        "steps": [{"kind": "pose", "head_yaw_deg": 20, "duration_s": 0.8, "hold_s": 0.5},
                  {"kind": "gesture", "name": "nod"},
                  {"kind": "home", "duration_s": 0.8}]}


def rig(tmp_path, moves=None, engage=True, connect=True, **kw):
    if moves is not None:
        write_moves(tmp_path, moves)
    h = make_harness(engage=engage, connect=False, **kw)
    h.core.moves = MovesSource(tmp_path, h.arbiter.limits.head_range, h.core.library.gestures)
    if connect:
        h.open()
        h.run(0.1)
    return h


def hellos(h):
    return [m for m in h.sent if m["type"] == "hello"]


def ctl(h, **req):
    return handle(h.core, None, req, now=h.t)


# ------------------------------------------------------------ hello
def test_hello_lists_enabled_moves_at_top_level_and_in_gestures(tmp_path):
    h = rig(tmp_path, builtin() + [WAVE])
    hello = hellos(h)[0]
    assert PROTOCOL.errors(hello) == []
    names = [m["name"] for m in hello["moves"]]
    assert "wave_hi" in names and "look_up" in names
    assert "capabilities" in hello and "moves" not in hello["capabilities"]
    assert set(names) <= set(hello["gestures"])  # 具名動作也列在 gestures
    up = next(m for m in hello["moves"] if m["name"] == "look_up")
    assert up == {"name": "look_up", "label": "抬頭", "phrases": ["抬頭", "頭抬起來"]}  # 不帶角度


def test_disabled_and_invalid_moves_are_not_listed(tmp_path):
    bad = {**WAVE, "id": "bad_one", "phrases": ["壞掉"], "label": "壞<>"}  # 名稱有不能用的字
    off = {**WAVE, "id": "quiet", "phrases": ["安靜"], "enabled": False}
    h = rig(tmp_path, builtin() + [bad, off])
    names = [m["name"] for m in hellos(h)[0]["moves"]]
    assert "bad_one" not in names and "quiet" not in names
    assert any("bad_one" in p for p in h.core.moves.problems)


def test_no_moves_when_head_cannot_be_used(tmp_path):
    h = rig(tmp_path, builtin(), engage=False)
    hello = hellos(h)[0]
    assert hello["gestures"] == [] and hello["moves"] == []


def test_listed_when_auto_engage_is_on_even_before_engaging(tmp_path):
    h = rig(tmp_path, builtin(), engage=False)
    h.core.features["head_auto_engage"] = True
    h.run(1.2)
    last = hellos(h)[-1]
    assert "look_up" in last["gestures"] and last["moves"]


def test_changed_table_resends_hello(tmp_path):
    h = rig(tmp_path, builtin())
    n = len(hellos(h))
    write_moves(tmp_path, builtin() + [WAVE], rev=2)
    h.core.moves.poll(force=True)
    h.run(1.2)
    assert len(hellos(h)) == n + 1
    assert "wave_hi" in [m["name"] for m in hellos(h)[-1]["moves"]]
    h.run(3.0)
    assert len(hellos(h)) == n + 1  # 沒變就不重送


def test_move_with_unverified_library_gesture_is_not_listed(tmp_path):
    h = rig(tmp_path, builtin() + [WAVE], allow_unverified_gestures=False)
    lib = h.core.library.listed(h.core.hardware_profile, False)
    names = [m["name"] for m in hellos(h)[0]["moves"]]
    assert ("wave_hi" in names) == ("nod" in lib)


# ------------------------------------------------------------ 播放
def test_gesture_plays_named_move_and_sends_gesture_done(tmp_path):
    h = rig(tmp_path, builtin())
    ack = h.cmd("gesture", {"name": "look_up"}, ttl_ms=15000)
    assert ack["status"] == "accepted", ack
    dur = ack["applied"]["duration_s"]
    leg = max(0.8, 1.875 * D(15) / h.arbiter.limits.head_max_speed)  # 限速下 0.8 s 做不到就拉長
    assert dur == pytest.approx(leg + 2.0 + leg, abs=0.01)
    h.run(1.4)
    assert h.body.head["head_pitch"] == pytest.approx(D(15), abs=0.01)
    h.cmd("presence", {"state": "speaking"})  # 對話小動作不搶
    h.run(1.0)
    assert h.body.head["head_pitch"] == pytest.approx(D(15), abs=0.01)
    h.run(dur + 1.0)
    done = h.events("gesture_done")
    assert done[-1]["request_id"] == ack["request_id"] and done[-1]["data"] == {"name": "look_up", "completed": True, "clamped": False}
    assert h.body.head["head_pitch"] == pytest.approx(0.0, abs=0.02)


def test_ttl_shorter_than_move_does_not_cut_it(tmp_path):
    h = rig(tmp_path, builtin())
    ack = h.cmd("gesture", {"name": "look_up"}, ttl_ms=1000)
    assert ack["status"] == "accepted"
    h.run(ack["applied"]["duration_s"] + 2.5)
    assert h.events("gesture_done")[-1]["data"]["completed"] is True


def test_pose_axes_not_given_do_not_move(tmp_path):
    h = rig(tmp_path, builtin())
    h.cmd("look", {"head_roll": 0.2, "duration_s": 0.5})
    h.run(1.0)
    h.cmd("gesture", {"name": "look_left"})
    h.run(2.8)  # 40° 在 30°/s、min-jerk 下要約 2.5 s
    assert h.body.head["head_yaw"] == pytest.approx(D(40), abs=0.01)
    assert h.body.head["head_roll"] == pytest.approx(0.2, abs=0.01)


def test_mixed_move_with_library_gesture(tmp_path):
    h = rig(tmp_path, builtin() + [WAVE])
    ack = h.cmd("gesture", {"name": "wave_hi"})
    assert ack["status"] == "accepted", ack
    nod = h.core.library.gestures["nod"].duration_s
    assert ack["applied"]["duration_s"] >= 0.8 + 0.5 + nod + 0.8 - 1e-6
    h.run(ack["applied"]["duration_s"] + 2.5)
    assert h.events("gesture_done")[-1]["data"]["completed"] is True


def test_runtime_clamp_against_window_is_reported(tmp_path):
    h = rig(tmp_path, builtin(look_left={"steps": [{"kind": "pose", "head_yaw_deg": 44, "duration_s": 0.8, "hold_s": 0.5}]}))
    h.arbiter.head_ref = {n: 0.0 for n in HEAD_JOINTS}
    h.arbiter.limits = h.arbiter.limits.__class__(**{**h.arbiter.limits.__dict__, "head_window": D(20)})
    ack = h.cmd("gesture", {"name": "look_left"})
    assert ack["status"] == "accepted" and ack["clamped"] is True
    h.run(1.5)
    assert h.body.head["head_yaw"] == pytest.approx(D(20), abs=0.01)


def test_disabled_builtin_falls_back_to_library_gesture(tmp_path):
    h = rig(tmp_path, builtin(nod={"enabled": False}))
    ack = h.cmd("gesture", {"name": "nod"})
    assert ack["status"] == "accepted"
    assert ack["applied"]["duration_s"] == pytest.approx(h.core.library.gestures["nod"].duration_s, abs=1e-3)


def test_compile_slows_down_too_fast_steps():
    from duckd.gestures import GestureLibrary
    from duckd.limits import Limits
    lim = Limits()
    move = {"id": "fast", "steps": [{"kind": "pose", "head_yaw_deg": 40, "duration_s": 0.2, "hold_s": 0.0}]}
    c = compile_move(move, {n: 0.0 for n in HEAD_JOINTS}, {n: (-1.0, 1.0) for n in HEAD_JOINTS}, lim.head_max_speed,
                     GestureLibrary(lim).gestures)
    assert c.slowed == [0]
    assert c.duration_s == pytest.approx(1.875 * D(40) / lim.head_max_speed, abs=0.01)
    peak = max(abs(c.sample(t + 0.01)["head_yaw"] - c.sample(t)["head_yaw"]) / 0.01 for t in [i * 0.01 for i in range(int(c.duration_s * 100))])
    assert peak <= lim.head_max_speed * 1.01


def test_compile_refuses_total_over_limit():
    from duckd.gestures import GestureLibrary
    from duckd.limits import Limits
    from duckd.moves import MoveCompileError
    lim = Limits()
    steps = [{"kind": "pose", "head_yaw_deg": 10 * (-1) ** i, "duration_s": 0.5, "hold_s": 4.0} for i in range(5)]
    with pytest.raises(MoveCompileError, match="總長"):
        compile_move({"id": "long", "steps": steps}, {n: 0.0 for n in HEAD_JOINTS}, {n: (-1.0, 1.0) for n in HEAD_JOINTS},
                     lim.head_max_speed, GestureLibrary(lim).gestures)
    assert TOTAL_MAX_S == 20.0


# ------------------------------------------------------------ gesture_done 的每條中止路徑
@pytest.mark.parametrize("how,reason", [
    ("stop", "stop"), ("look", "interrupted"), ("track", "interrupted"), ("estop", "estop"), ("link", "link_lost"),
    ("release", "interrupted"),
])
def test_every_abort_path_sends_gesture_done_with_reason(tmp_path, how, reason):
    from duckd.percept import PerceptInput
    p = PerceptInput(lambda: 0.0)
    h = rig(tmp_path, builtin(), percept=p)
    ack = h.cmd("gesture", {"name": "look_up"})
    assert ack["status"] == "accepted"
    h.run(0.5)
    if how == "stop":
        h.cmd("stop")
    elif how == "look":
        h.cmd("look", {"head_yaw": 0.1})
    elif how == "track":
        p.feed(json.dumps({"v": 1, "kind": "status", "source": "sound", "ok": True, "mock": True, "detail": ""}).encode())
        h.p_clock = None
        assert h.cmd("track", {"target": "sound"})["status"] in ("accepted", "rejected")
        if not h.events("gesture_done"):
            pytest.skip("沒有聲音來源時 track 被拒絕，這條路徑在 test_head_priority 測")
    elif how == "estop":
        h.core.local_estop("test", h.t)
    elif how == "link":
        h.heartbeats = False
        h.run(2.5)
    elif how == "release":
        h.core.begin_release(h.t)
    h.run(0.2)
    done = [e for e in h.events("gesture_done") if e["request_id"] == ack["request_id"]]
    assert len(done) == 1, done
    assert done[0]["data"]["completed"] is False and done[0]["reason"] == reason


def test_busy_while_playing(tmp_path):
    h = rig(tmp_path, builtin())
    assert h.cmd("gesture", {"name": "look_up"})["status"] == "accepted"
    nack = h.cmd("gesture", {"name": "look_down"})
    assert nack["status"] == "rejected" and nack["detail"].startswith("busy")


# ------------------------------------------------------------ 試播（本機，設定頁）
def test_try_saved_move_engages_temporarily_and_releases(tmp_path):
    h = rig(tmp_path, builtin(), engage=False)
    r = ctl(h, cmd="try_move", id="look_up")
    assert r["ok"] and r["engaged_temporarily"] and r["source"] == "saved", r
    assert h.core.engaged
    h.run(1.2)
    assert ctl(h, cmd="status")["try_move"]["state"] == "playing"
    assert h.body.head["head_pitch"] == pytest.approx(D(15), abs=0.01)
    h.run(r["duration_s"] + 4.0)
    st = ctl(h, cmd="status")
    assert st["try_move"]["state"] == "done" and not h.core.engaged
    assert not [e for e in h.events("gesture_done") if e.get("request_id") is None]  # 本機試播不送給 Nous


def test_try_draft_move_and_invalid_draft(tmp_path):
    h = rig(tmp_path, builtin())
    r = ctl(h, cmd="try_move", move={"label": "試", "phrases": ["試試"], "steps": [{"kind": "pose", "head_roll_deg": 10, "duration_s": 0.5, "hold_s": 0.2}]})
    assert r["ok"] and r["source"] == "draft" and not r["engaged_temporarily"], r
    h.run(r["duration_s"] + 2.5)
    bad = ctl(h, cmd="try_move", move={"label": "試", "phrases": ["試試"], "steps": [{"kind": "pose", "head_pitch_deg": 60}]})
    assert not bad["ok"] and bad["code"] == "invalid" and any("steps[0]" in k for k in bad["errors"])


def test_try_works_without_nous_lease(tmp_path):
    h = rig(tmp_path, builtin(), connect=False)
    r = ctl(h, cmd="try_move", id="look_left")
    assert r["ok"], r
    h.run(2.8)
    assert h.body.head["head_yaw"] == pytest.approx(D(40), abs=0.01)


def test_try_codes(tmp_path):
    h = rig(tmp_path, builtin())
    assert ctl(h, cmd="try_move", id="nope")["code"] == "not_found"
    assert ctl(h, cmd="try_move", id="look_up")["ok"]
    assert ctl(h, cmd="try_move", id="look_down")["code"] == "busy"
    ctl(h, cmd="try_move_stop")
    h.core.features["gestures"] = False
    assert ctl(h, cmd="try_move", id="look_up")["code"] == "disabled"
    h.core.features["gestures"] = True
    h.core.local_estop("test", h.t)
    assert ctl(h, cmd="try_move", id="look_up")["code"] == "blocked"


def test_try_engage_failure_is_reported_not_success(tmp_path):
    from duckd.body import EngageError

    h = rig(tmp_path, builtin(), engage=False)

    def boom():
        raise EngageError("舵機控制台占著匯流排")
    h.body.engage = boom
    r = ctl(h, cmd="try_move", id="look_up")
    assert not r["ok"] and r["code"] == "engage_failed" and "控制台" in r["error"]


def test_try_stop_holds_in_place_then_releases_temporary(tmp_path):
    h = rig(tmp_path, builtin(), engage=False)
    r = ctl(h, cmd="try_move", id="look_left")
    h.run(1.2)
    yaw = h.body.head["head_yaw"]
    assert ctl(h, cmd="try_move_stop")["stopped"]
    st = ctl(h, cmd="status")["try_move"]
    assert st["state"] == "aborted" and st["reason"] == "try_move_stop"
    h.run(4.0)
    assert not h.core.engaged  # 試播時才接手的：放開
    assert abs(yaw) > 0.05


def test_nous_stop_aborts_try(tmp_path):
    h = rig(tmp_path, builtin())
    assert ctl(h, cmd="try_move", id="look_up")["ok"]
    h.run(0.3)
    h.cmd("stop")
    assert ctl(h, cmd="status")["try_move"]["state"] == "aborted"


def test_status_moves_block(tmp_path):
    h = rig(tmp_path, builtin())
    m = ctl(h, cmd="status")["moves"]
    assert m["gestures"] == ["look_around", "nod", "shake", "tilt"]
    assert m["head_limits_deg"]["head_pitch"] == [-43.0, 17.2] and m["head_limits_deg"]["head_yaw"] == [-45.0, 45.0]
    assert m["revision"] == 1 and m["problems"] == []
    assert set(m["bounds_now_deg"]) == set(HEAD_JOINTS)
    h2 = rig(tmp_path, builtin(), engage=False)
    assert "bounds_now_deg" not in ctl(h2, cmd="status")["moves"]


def test_status_matches_settings_fake(tmp_path):
    """E 線的假 duckd（robot/settings/tests/fake_duckd_moves.py）和這裡的格式一致。"""
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[2] / "settings" / "tests" / "fake_duckd_moves.py"
    spec = importlib.util.spec_from_file_location("fake_duckd_moves", path)
    fake = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fake)
    h = rig(tmp_path, builtin())
    m = ctl(h, cmd="status")["moves"]
    assert m["head_limits_deg"] == fake.LIMITS and m["gestures"] == fake.GESTURES
    r = ctl(h, cmd="try_move", id="look_up")
    assert {"ok", "play_id", "source", "engaged_temporarily", "duration_s", "clamped", "clamp_detail"} <= set(r)
    assert set(ctl(h, cmd="status")["try_move"]) == {"play_id", "state", "reason", "step"}
