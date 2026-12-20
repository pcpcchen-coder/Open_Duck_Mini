"""點地圖出發的 `run`（ADR-0030 §4.2、§6.2）：合成地圖（fixture）＋假 duckd（mock，裡面跑真的 track_core）。"""

import io
import json
import math
import os

import pytest

from duck_nav import tapgo as T
from duck_nav.geometry import Pose2D

from conftest import MAP_PATH
from test_runner_fake_duckd import Rig

LIVING = Pose2D(1.6, 1.5, 0.0)


def _rig(home):
    return Rig(home, start=LIVING)  # 只借它的假 duckd、時鐘與「真實位置」，任務由 run_mission 自己開


def _place(rig, state, sigma_xy=0.02, sigma_yaw=0.05):
    marks = T.duckd_marks(rig.fake.handle({"cmd": "drive-status"}))
    T.write_pose(state, rig.nav.map.map_version, T.PoseState(LIVING, sigma_xy, sigma_yaw, "home"), marks, None)


def _run(home, rig, state, goal, yaw=None, stop_after=None, max_s=400.0):
    out = []
    ticks = {"n": 0}

    def sleep(dt):
        rig._advance(dt)
        ticks["n"] += 1
        if ticks["n"] * dt > max_s:
            raise AssertionError("跑太久")

    def stop():
        return stop_after is not None and ticks["n"] >= stop_after

    code = T.run_mission(home, goal[0], goal[1], yaw, state, rig.request, None, emit=out.append, stop_requested=stop,
                         clock=rig.clock, sleep=sleep)
    json.dumps(out)  # 每一行都要能變成 JSON
    return code, out


def test_run_reaches_hallway_and_records_pose(home, tmp_path):
    rig = _rig(home)
    _place(rig, tmp_path)
    p = home.places["hallway"]
    code, out = _run(home, rig, tmp_path, (p.x, p.y))
    kinds = [o["type"] for o in out]
    assert code == 0 and kinds[0] == "accepted" and kinds[-1] == "result"
    acc, res = out[0], out[-1]
    assert acc["path"] and acc["time_limit_s"] == T.time_limit(acc["predicted_time_s"])
    prog = [o for o in out if o["type"] == "progress"]
    assert len(prog) > 10 and all({"phase", "pose", "sigma_xy", "sigma_yaw", "travel_m", "remaining_m", "t"} <= set(o) for o in prog)
    assert prog[-1]["travel_m"] > prog[0]["travel_m"]
    assert any(o["type"] == "event" and o["event"] == "mission_done" and o["data"]["place"] == "map_point" for o in out)
    assert res["ok"] and res["message"] == "到了" and res["pose"]["source"] == "mission_end" and res["pose_written"]
    assert res["final_yaw"] is None and res["travel_m"] > 2.5
    assert all(o["mock"] is True for o in out)
    # 真實位置（mock）在目的地附近；位姿檔是終點的估計，不確定度比起點大
    assert math.hypot(rig.true[0] - p.x, rig.true[1] - p.y) < 0.2
    st, why = T.read_pose(tmp_path, home.map_version, T.duckd_marks(rig.fake.handle({"cmd": "drive-status"})), None)
    assert why is None and st.source == "mission_end" and st.sigma_xy > 0.1
    assert {"cmd": "drive-stop", "source": "mission"} in rig.sent
    assert not T.mission_locked(tmp_path)


def test_run_with_goal_yaw_reports_final_yaw(home, tmp_path):
    rig = _rig(home)
    _place(rig, tmp_path)
    h = home.places["hallway"]
    code, out = _run(home, rig, tmp_path, (h.x, h.y), yaw=math.pi / 2)
    res = out[-1]
    assert code == 0 and res["final_yaw"] is not None and res["final_yaw"]["stop"] in ("within_tol", "max_fixes", "min_turn")


def test_cancel_when_console_gone(home, tmp_path):
    """stdin EOF／SIGTERM：取消任務、送 drive-stop、照樣寫位姿、印 result（console_gone）。"""
    rig = _rig(home)
    _place(rig, tmp_path)
    p = home.places["hallway"]
    code, out = _run(home, rig, tmp_path, (p.x, p.y), stop_after=200)
    res = out[-1]
    assert code == 1 and res["cause"] == "console_gone" and res["message"] == "控制台斷了，任務取消" and res["pose_written"]
    assert any(r == {"cmd": "drive-stop", "source": "mission"} for r in rig.sent)
    assert not T.mission_locked(tmp_path)


def test_mission_time_limit(home, tmp_path, monkeypatch):
    monkeypatch.setattr(T, "TIME_FACTOR", 0.2)
    monkeypatch.setattr(T, "TIME_EXTRA_S", 0.0)
    rig = _rig(home)
    _place(rig, tmp_path)
    p = home.places["hallway"]
    code, out = _run(home, rig, tmp_path, (p.x, p.y))
    res = out[-1]
    assert code == 1 and res["reason"] == "timeout" and res["message"].startswith("超過預估時間")


def test_prestart_failures_print_result_only(home, tmp_path):
    rig = _rig(home)
    p = home.places["hallway"]
    code, out = _run(home, rig, tmp_path, (p.x, p.y))  # 沒有位姿檔
    assert code == 1 and [o["type"] for o in out] == ["result"] and out[0]["code"] == "pose_unknown"
    _place(rig, tmp_path)
    code, out = _run(home, rig, tmp_path, (home.places["study_room"].x, home.places["study_room"].y))
    assert code == 1 and out[0]["code"] == "too_far_uncertain"
    with T.mission_lock(tmp_path):
        code, out = _run(home, rig, tmp_path, (p.x, p.y))
    assert code == 1 and out[0]["code"] == "busy"
    assert not any(r.get("cmd") in ("drive-start", "drive-cmd") for r in rig.sent)


def test_operator_holding_refuses_without_waiting(home, tmp_path):
    """人剛按停（3 s 保留期）或正在開：直接拒絕（operator_driving），不等、不送 drive-start。"""
    rig = _rig(home)
    _place(rig, tmp_path)
    rig.fake.handle({"cmd": "drive-start"})
    rig.fake.handle({"cmd": "drive-stop"})  # 沒帶 source＝操作者：保留 3 s
    p = home.places["hallway"]
    n = len(rig.sent)
    code, out = _run(home, rig, tmp_path, (p.x, p.y))
    assert code == 1 and out[0]["code"] == "operator_driving"
    assert not any(r.get("cmd") in ("drive-start", "drive-cmd") for r in rig.sent[n:])


def test_operator_takeover_mid_run(home, tmp_path):
    rig = _rig(home)
    _place(rig, tmp_path)
    p = home.places["hallway"]
    out = []
    n = {"k": 0}

    def sleep(dt):
        rig._advance(dt)
        n["k"] += 1
        if n["k"] == 300:
            rig.fake.handle({"cmd": "drive-cmd", "vx": 0.0, "vy": 0.0, "yaw": 0.3, "duration": 1.0})  # 人用搖桿
        assert n["k"] < 8000

    code = T.run_mission(home, p.x, p.y, None, tmp_path, rig.request, None, emit=out.append, clock=rig.clock, sleep=sleep)
    assert code == 1 and out[-1]["cause"] == "operator_preempted" and out[-1]["message"] == "你接手了，任務結束"


def test_run_cli_usage_and_stdout_json_only(tmp_path, home, capsys):
    """命令列：pre-start 失敗也只有一行 JSON 到 stdout；stdin 是 EOF 時也不會丟例外。"""
    r, w = os.pipe()
    os.close(w)
    out = io.StringIO()
    code = T.main(["run", "--map", str(MAP_PATH), "--state-dir", str(tmp_path), "--at", "3.2,3.5"],
                  request=lambda req: None, boot=None, stdin=os.fdopen(r), stdout=out)
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    assert code == 1 and len(lines) == 1 and lines[0]["type"] == "result" and lines[0]["code"] == "duckd_unreachable"
    assert capsys.readouterr().err == ""


def test_serve_idle_exit(tmp_path):
    """serve 閒置就結束：真的檔案（pipe）沒有輸入時，idle_s 到了就回來。"""
    r, w = os.pipe()
    chk = T.Checker(__import__("duck_nav.mapfile", fromlist=["load_map"]).load_map(MAP_PATH))
    f = os.fdopen(r)
    try:
        assert T._serve(chk, tmp_path, lambda req: None, None, stdin=f, stdout=io.StringIO(), idle_s=0.05) == 0
    finally:
        os.close(w)
        f.close()


def test_stdout_broken_mid_run_still_stops_and_records(home, tmp_path):
    """行進中 stdout 寫不出去（BrokenPipeError）：當成控制台斷了——送 drive-stop、寫位姿、放鎖，結束碼非 0（整合線 2026-12-20）。"""
    rig = _rig(home)
    _place(rig, tmp_path)
    p = home.places["hallway"]
    n = {"lines": 0}

    def emit(o):
        n["lines"] += 1
        if n["lines"] > 5:
            raise BrokenPipeError(32, "Broken pipe")

    code = T.run_mission(home, p.x, p.y, None, tmp_path, rig.request, None, emit=emit, clock=rig.clock, sleep=rig._advance)
    assert code == 1
    assert {"cmd": "drive-stop", "source": "mission"} in rig.sent
    st, why = T.read_pose(tmp_path, home.map_version, T.duckd_marks(rig.fake.handle({"cmd": "drive-status"})), None)
    assert why is None and st.source == "mission_end"
    assert T.mission_locked(tmp_path) is False


def test_tick_exception_still_stops_and_records(home, tmp_path, monkeypatch):
    """導航迴圈自己丟例外：cause internal_error，照樣送 drive-stop、寫位姿、印 result、放鎖。"""
    from duck_nav import runner as R

    rig = _rig(home)
    _place(rig, tmp_path)
    p = home.places["hallway"]
    orig, n = R.NavRunner.tick, {"k": 0}

    def bad_tick(self):
        n["k"] += 1
        if n["k"] == 100:
            raise RuntimeError("boom")
        return orig(self)

    monkeypatch.setattr(R.NavRunner, "tick", bad_tick)
    out = []
    code = T.run_mission(home, p.x, p.y, None, tmp_path, rig.request, None, emit=out.append, clock=rig.clock, sleep=rig._advance)
    res = out[-1]
    assert code == 1 and res["cause"] == "internal_error" and res["message"] == "導航程式出錯，已停車" and res["pose_written"]
    assert {"cmd": "drive-stop", "source": "mission"} in rig.sent
    assert T.mission_locked(tmp_path) is False


def test_runner_go_mid_mission_oserror_is_not_lock_error(home, tmp_path, monkeypatch, capsys):
    """SSH 的 go：任務中途丟 OSError 不能被說成「拿不到任務鎖」，而且要先停車、放鎖。"""
    from duck_nav import runner as R

    rig = _rig(home)
    monkeypatch.setattr(R, "unix_request", lambda *a, **k: rig.request)

    def bad_tick(self):
        raise OSError("socket gone")

    monkeypatch.setattr(R.NavRunner, "tick", bad_tick)
    rc = R.main(["--map", str(MAP_PATH), "--pose", "1.6,1.5,0", "--state-dir", str(tmp_path), "go", "hallway"])
    err = capsys.readouterr().err
    assert rc == 1 and "拿不到任務鎖" not in err and "任務迴圈出錯" in err
    assert {"cmd": "drive-stop", "source": "mission"} in rig.sent
    assert T.mission_locked(tmp_path) is False


def _low_voltage_after(rig, n_ticks, hold_s=10.0):
    """注入（mock）：第 n 拍之後 duckd 回報行駛中低電壓停車（A 線 #288 的欄位形狀）——
    drive-status 變 stopping、last_stop.cause low_voltage、fault 一條、保留期；drive-start／drive-cmd 回 reason low_voltage。"""
    base, n = rig.request, {"k": 0, "tripped": n_ticks < 0}

    def request(req):
        cmd = req.get("cmd")
        if cmd == "drive-cmd":
            n["k"] += 1
            if n["k"] > n_ticks:
                n["tripped"] = True
        if not n["tripped"]:
            return base(req)
        if cmd in ("drive-start", "drive-cmd", "drive-turn"):
            rig.sent.append(req)
            return {"ok": False, "reason": "low_voltage", "retry_after_s": hold_s, "low_voltage": {"stop_v": 7.3}}
        r = base(req)
        if cmd == "drive-status" and r and r.get("ok"):
            r = {**r, "state": "stopping", "owner": None, "fault": ["low_voltage：驅動舵機 7.2 V（mock）"],
                 "last_stop": {"source": None, "cause": "low_voltage", "why": "mock", "t": 0.0},
                 "low_voltage": {"stop_v": 7.3, "confirm": 2, "hold_s": hold_s, "consecutive": 2, "hold_remaining_s": hold_s}}
        return r

    return request


def test_low_voltage_mid_run_is_its_own_cause(home, tmp_path):
    """行駛中低電壓停車（A 線 #288）：任務失敗 cause low_voltage（不是 stopped_externally），不送 drive-stop，照樣寫位姿。"""
    rig = _rig(home)
    _place(rig, tmp_path)
    p = home.places["hallway"]
    req = _low_voltage_after(rig, 250)  # 先原地轉，之後才前進：250 拍時已經在走
    out = []
    code = T.run_mission(home, p.x, p.y, None, tmp_path, req, None, emit=out.append, clock=rig.clock, sleep=rig._advance)
    res = out[-1]
    assert code == 1 and res["cause"] == "low_voltage" and res["message"] == "電壓太低，停下來了，請充電或換電池"
    assert res["pose_written"] and res["travel_m"] > 0
    assert {"cmd": "drive-stop", "source": "mission"} not in rig.sent


def test_low_voltage_hold_refuses_before_start(home, tmp_path):
    """保留期內出發：check 與 run 都回 low_voltage（不是 operator_driving、也不是 duckd_unreachable），不送 drive-start。"""
    rig = _rig(home)
    _place(rig, tmp_path)
    req = _low_voltage_after(rig, -1, hold_s=7.0)
    p = home.places["hallway"]
    st, why, _, op = T.current_pose(home, tmp_path, req, None)
    c = T.Checker(home).check(st, p.x, p.y, None, pose_why=why, operator=op)
    assert c["code"] == "low_voltage" and "7 秒" in c["message"]
    out = []
    code = T.run_mission(home, p.x, p.y, None, tmp_path, req, None, emit=out.append, clock=rig.clock, sleep=rig._advance)
    assert code == 1 and [o["type"] for o in out] == ["result"] and out[0]["code"] == "low_voltage"
    assert not any(r.get("cmd") in ("drive-start", "drive-cmd") for r in rig.sent)


def test_stale_low_voltage_last_stop_is_not_this_trip(home, tmp_path):
    """上一趟留下的 last_stop.cause low_voltage（沒有 fault、保留期已過），這一趟被別的原因停車：
    cause 是 stopped_externally，不能說成電壓太低（整合線 2026-12-20）。"""
    rig = _rig(home)
    _place(rig, tmp_path)
    p = home.places["hallway"]
    base, n = rig.request, {"k": 0}

    def req(r):
        if r.get("cmd") == "drive-cmd":
            n["k"] += 1
        out = base(r)
        if r.get("cmd") == "drive-status" and out and out.get("ok"):
            out = {**out, "last_stop": {"source": None, "cause": "low_voltage", "why": "上一趟（mock）", "t": 0.0},
                   "low_voltage": {"stop_v": 7.3, "confirm": 2, "hold_s": 10.0, "consecutive": 0, "hold_remaining_s": 0.0}}
            if n["k"] > 250:
                out = {**out, "state": "stopping", "fault": ["safety：過熱（mock）"]}
        return out

    out = []
    code = T.run_mission(home, p.x, p.y, None, tmp_path, req, None, emit=out.append, clock=rig.clock, sleep=rig._advance)
    assert code == 1 and out[-1]["cause"] == "stopped_externally"
