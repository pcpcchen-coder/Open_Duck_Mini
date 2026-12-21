"""失敗時的頭暈表情與音效（ADR-0029 §8.8，使用者 2026-12-20 決定）。

執行器在 ADR-0029 的兩種失敗（看不清楚 10 s、繞兩次都失敗）時送 duckd 本機 `express`（`dizzy`、`sound: true`），
在放開看路之後送。其他失敗、成功、`--no-fail-express` 不送。
假 duckd 不會 `express`，這裡用一個極簡的假表情（mock）接住請求；開車仍是假 duckd。不是實機，也沒有真的出聲。
"""

from __future__ import annotations

import math

import pytest

from duck_nav import runner as R
from duck_nav import tapgo as T
from duck_nav.geometry import Pose2D

from test_front import _front_rig
from test_runner_fake_duckd import Rig

WALL = (0.6, 2.2, 3.4, 2.4)  # 整條橫的（mock），同 test_front 的擋死測試


def _catch(r, reply=None):
    """攔下執行器送的 express，照 duckd 的格式回（預設：表情換了、音效沒播，duck-voice 冷卻中）。"""
    sent = []
    orig = r.runner.request

    def req(q):
        if q.get("cmd") == "express":
            sent.append(dict(q))
            return reply if reply is not None else {
                "ok": True, "expression": q["name"], "seconds": q["duration_s"], "panel": "mock",
                "sound": {"requested": True, "sound": "dizzy_wobble", "cue_sent": True, "played": False, "reason": "cooldown"}}
        if q.get("cmd") == "head-look":
            sent.append(dict(q))
        return orig(q)

    r.runner.request = req
    return sent


def test_blocked_by_wall_shows_dizzy_after_releasing_look(home):
    r, cam = _front_rig(home, [WALL])
    sent = _catch(r)
    r.runner.begin("hallway", cam.pose())
    r.run(240)
    res = r.runner.result
    assert (res.reason, res.cause) == ("blocked", "front_obstacle")
    ex = [q for q in sent if q["cmd"] == "express"]
    assert ex == [{"cmd": "express", "name": "dizzy", "duration_s": 4.0, "sound": True}]
    # 先放開看路（失敗被擋：抬頭），再換表情
    i_rel = max(i for i, q in enumerate(sent) if q.get("release"))
    i_ex = next(i for i, q in enumerate(sent) if q["cmd"] == "express")
    assert i_rel < i_ex and sent[i_rel]["rise"] is True
    # 音效照實記：duck-voice 冷卻中沒播，不推定有聲音
    assert res.fail_express == {"expression": "dizzy", "ok": True, "error": None,
                                "sound": {"requested": True, "sound": "dizzy_wobble", "cue_sent": True,
                                          "played": False, "reason": "cooldown"}}


def test_camera_silent_lost_shows_dizzy(home):
    r, cam = _front_rig(home)
    cam.mode = "off"
    sent = _catch(r)
    r.runner.begin("hallway", cam.pose())
    r.run(30)
    res = r.runner.result
    assert (res.reason, res.cause) == ("lost", "vision_unavailable")
    assert [q["name"] for q in sent if q["cmd"] == "express"] == ["dizzy"]


def test_success_does_not_express(home):
    r, cam = _front_rig(home)
    sent = _catch(r)
    r.runner.begin("hallway", cam.pose())
    r.run(200)
    assert r.runner.result.ok
    assert not [q for q in sent if q["cmd"] == "express"] and r.runner.result.fail_express is None


def test_other_failures_do_not_express(home):
    """ADR-0029 以外的失敗（這裡：被取消）不送：範圍暫定只有兩種，要擴大另外問使用者。"""
    r = Rig(home)
    sent = _catch(r)
    r.runner.begin("hallway", Pose2D(1.6, 1.5, math.radians(75)))
    r.run(2)
    r.runner._abort("test_cancel")
    assert r.runner.result.reason == "cancelled"
    assert not [q for q in sent if q["cmd"] == "express"]


def test_disabled_does_not_express(home):
    r, cam = _front_rig(home, [WALL])
    r.runner.cfg.fail_express = False
    sent = _catch(r)
    r.runner.begin("hallway", cam.pose())
    r.run(240)
    assert r.runner.result.cause == "front_obstacle"
    assert not [q for q in sent if q["cmd"] == "express"] and r.runner.result.fail_express is None


def test_old_duckd_or_no_eyes_records_error(home):
    """duckd 回錯（眼睛沒在跑、舊版）：任務結果不變，只記錯誤，sound 是 None。"""
    r, cam = _front_rig(home, [WALL])
    _catch(r, reply={"ok": False, "error": "eyes renderer is not running"})
    r.runner.begin("hallway", cam.pose())
    r.run(240)
    res = r.runner.result
    assert (res.reason, res.cause) == ("blocked", "front_obstacle")
    assert res.fail_express == {"expression": "dizzy", "ok": False, "error": "eyes renderer is not running", "sound": None}


def test_fail_express_set_matches_adr():
    assert R.FAIL_EXPRESS == {("lost", "vision_unavailable"), ("blocked", "front_obstacle")}
    assert R.FAIL_EXPRESSION == "dizzy"


@pytest.mark.parametrize("enabled", [True, False])
def test_tapgo_run_result_carries_fail_express_and_switch(home, tmp_path, enabled):
    """控制台的 `tapgo run`：result 帶 `fail_express`；`fail_express=False`（命令列 `--no-fail-express`）不送。"""
    r, cam = _front_rig(home, [WALL])
    sent = []

    def request(q):
        if q.get("cmd") == "express":
            sent.append(q)
            return {"ok": True, "expression": q["name"], "seconds": q["duration_s"], "panel": "mock",
                    "sound": {"requested": True, "played": None}}
        return r.request(q)

    marks = T.duckd_marks(r.fake.handle({"cmd": "drive-status"}))
    T.write_pose(tmp_path, home.map_version, T.PoseState(cam.pose(), 0.02, 0.05, "home"), marks, None)
    out = []
    p = home.places["hallway"]
    T.run_mission(home, p.x, p.y, None, tmp_path, request, None, emit=out.append, clock=r.clock, sleep=r._advance,
                  front=cam, fail_express=enabled)
    assert out[-1]["type"] == "result" and out[-1]["cause"] == "front_obstacle"
    if enabled:
        assert len(sent) == 1 and out[-1]["fail_express"]["sound"] == {"requested": True, "played": None}
    else:
        assert not sent and out[-1]["fail_express"] is None


def test_cli_switch_exists():
    """兩個命令列（執行器、`tapgo run`）都有 `--no-fail-express`（parser 建在 main 裡，這裡只查原始碼）。"""
    for mod in (R, T):
        assert '"--no-fail-express"' in open(mod.__file__, encoding="utf-8").read()
