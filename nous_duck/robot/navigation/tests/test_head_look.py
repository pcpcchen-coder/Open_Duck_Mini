"""導航送看路請求 head-look（ADR-0029 §2.1，A 線 #295）：任務中每 0.5 s 送、到點放開抬頭、失敗依原因帶 rise。

假 duckd 還不會 head-look（回 unknown cmd），這裡用一個極簡的假頭（mock）接住請求；開車仍是假 duckd（裡面是真的 track_core）。
驗證層級：單元測試＋假 duckd（mock），合成地圖。沒有上過 Pi、沒有上過實機。
"""

from __future__ import annotations

import pytest

from duck_nav import tapgo as T
from duck_nav.runner import RunnerConfig, home_rise, in_rest_hours, is_home_goal, release_rise

from test_runner_fake_duckd import START, Rig
from test_tapgo_run import LIVING, _low_voltage_after, _place


class LookRig(Rig):
    """假 duckd＋假頭（mock）：head-look 回 `{ok, look{blocked, at_pose, last}}`；`unknown` 時照舊版 duckd 回 unknown cmd。"""

    def __init__(self, home, blocked=None, unknown=False, **kw):
        self.blocked, self.unknown = blocked, unknown
        self.looks: list[tuple[float, dict]] = []
        super().__init__(home, **kw)

    def _fake_handle(self, req):
        if req.get("cmd") != "head-look":
            return super()._fake_handle(req)
        self.looks.append((self.clock.t, dict(req)))
        if self.unknown:
            return {"ok": False, "error": "unknown cmd 'head-look'"}
        if req.get("release"):
            return {"ok": True, "released": True, "look": {"requested": False, "last": {"why": "release", "rise": req.get("rise"),
                                                                                      "rise_veto": None}}}
        return {"ok": True, "look": {"requested": True, "active": self.blocked is None, "blocked": self.blocked,
                                     "at_pose": self.blocked is None, "tol_deg": 5, "expires_in_s": req.get("ttl_s")}}

    def requests(self):
        return [r for _, r in self.looks if not r.get("release")]

    def releases(self):
        return [r for _, r in self.looks if r.get("release")]


def test_sends_head_look_every_half_second_and_releases_rising_on_arrival(home):
    r = LookRig(home)
    assert r.runner.begin("hallway", START)["status"] == "accepted"
    r.run(120)
    res = r.runner.result
    assert res.done and res.ok, (res.reason, res.cause)
    reqs = r.requests()
    assert reqs and all(q == {"cmd": "head-look", "source": "mission", "ttl_s": 1.0} for q in reqs)
    ts = [t for t, q in r.looks if not q.get("release")]
    gaps = [b - a for a, b in zip(ts, ts[1:])]
    assert max(gaps) <= 0.55 + 1e-9 and min(gaps) >= 0.5 - 1e-9  # 每 0.5 s 一次（20 Hz 拍子），ttl 1 s 夠用
    # 到點：先停車，再放開看路（rise: true，抬到對話姿勢待命）；只放開一次
    assert r.releases() == [{"cmd": "head-look", "source": "mission", "release": True, "rise": True}]
    i_stop = max(i for i, s in enumerate(r.sent) if s["cmd"] == "drive-stop")
    i_rel = max(i for i, s in enumerate(r.sent) if s.get("release"))
    assert i_stop < i_rel
    hl = res.head_look
    assert hl["sent"] == len(reqs) and hl["failed"] == 0 and hl["released"] == {"rise": True, "ok": True, "rise_veto": None}
    n = len(r.looks)
    r.run(2.0)  # 任務結束後不再送
    assert len(r.looks) == n


def test_head_unavailable_without_camera_is_noted_once_and_mission_continues(home):
    """沒有鏡頭的任務：頭停放（不能用）只記一筆 mission_progress，照樣走到（整合線定）。"""
    r = LookRig(home, blocked="parked")
    r.runner.begin("hallway", START)
    r.run(120)
    res = r.runner.result
    events = res.events
    assert res.ok, (res.reason, res.cause)
    notes = [e for e in events if (e.get("data") or {}).get("detail") == "head_unavailable"]
    assert len(notes) == 1 and notes[0]["event"] == "mission_progress" and notes[0]["data"]["head_blocked"] == "parked"
    assert res.head_look["blocked_first"] == "parked"
    assert r.releases()[-1]["rise"] is True


def test_old_duckd_without_head_look_still_navigates(home):
    """舊版 duckd（unknown cmd）：照樣走到，只記失敗次數與原因。"""
    r = LookRig(home, unknown=True)
    r.runner.begin("hallway", START)
    r.run(120)
    res = r.runner.result
    assert res.ok
    assert res.head_look["failed"] >= res.head_look["sent"] - 1 > 0
    assert "unknown cmd" in res.head_look["error"]


def test_head_look_can_be_turned_off(home):
    r = LookRig(home)
    r.runner.cfg = RunnerConfig(head_look=False)
    r.runner.begin("hallway", START)
    r.run(120)
    assert r.runner.result.ok and r.looks == []


def test_operator_takeover_releases_rising(home):
    """被人停下（旁邊多半有人）：放開時抬頭。"""
    r = LookRig(home)
    r.runner.begin("hallway", START)
    r.run(8)
    assert r.fake.handle({"cmd": "drive-stop", "source": "operator"})["ok"]
    r.run(2)
    res = r.runner.result
    assert res.done and not res.ok and res.cause in ("operator_preempted", "stopped_externally")
    assert r.releases() == [{"cmd": "head-look", "source": "mission", "release": True, "rise": True}]


def test_duckd_unreachable_releases_without_rise(home):
    """連不上 duckd：放開帶 rise:false（送不出去也照實記；duckd 那邊過期時自己擋抬頭）。"""
    r = LookRig(home)
    r.runner.begin("hallway", START)
    r.run(8)
    r.down = True
    r.run(1)
    res = r.runner.result
    assert res.done and res.cause == "duckd_unreachable"
    assert res.head_look["released"] == {"rise": False, "ok": False, "rise_veto": None}


@pytest.mark.parametrize("ok,reason,cause,want", [
    (True, None, None, True),
    (False, "cancelled", "operator_preempted", True),
    (False, "cancelled", "stopped_externally", True),
    (False, "blocked", "front_obstacle", True),
    (False, "lost", "vision_unavailable", True),
    (False, "no_path", None, True),
    (False, "cancelled", "console_gone", True),
    (False, "cancelled", "low_voltage", False),
    (False, "cancelled", "tilt", False),
    (False, "cancelled", "tilt_unknown", False),
    (False, "cancelled", "estop", False),
    (False, "cancelled", "imu_unavailable", False),
    (False, "cancelled", "duckd_unreachable", False),
    (False, "blocked", "drive_mismatch", False),
    (False, "lost", "odometry_lost", False),
])
def test_release_rise_by_cause(ok, reason, cause, want):
    assert release_rise(ok, reason, cause) is want


def test_arrive_rise_false_only_applies_to_success():
    assert release_rise(True, None, None, arrive_rise=False) is False
    assert release_rise(False, "cancelled", "operator_preempted", arrive_rise=False) is True


@pytest.mark.parametrize("hour,rest", [(22, False), (23, True), (0, True), (5, True), (6, False), (12, False)])
def test_rest_hours_cross_midnight(hour, rest):
    assert in_rest_hours(hour) is rest
    assert home_rise("auto", hour) is (not rest)
    assert home_rise("yes", hour) is True and home_rise("no", hour) is False


def test_home_rise_rejects_unknown_mode():
    with pytest.raises(ValueError):
        home_rise("maybe", 12)


def test_is_home_goal(home, monkeypatch):
    p = home.places["hallway"]
    assert not is_home_goal(home, p.x, p.y)  # 合成地圖沒有 start／home_spot
    monkeypatch.setitem(home.places, "start", p)  # 這一題把走廊當成鴨子的家（home 是 session fixture，用完還原）
    assert is_home_goal(home, p.x + 0.1, p.y)
    assert not is_home_goal(home, p.x + 0.3, p.y)


def _tapgo_run(home, tmp_path, goal, **kw):
    rig = LookRig(home, start=LIVING)
    _place(rig, tmp_path)
    out = []
    req = kw.pop("request", None) or rig.request
    code = T.run_mission(home, goal[0], goal[1], None, tmp_path, req, None, emit=out.append, clock=rig.clock,
                         sleep=rig._advance, **kw)
    return rig, code, out


def test_tapgo_run_home_at_night_does_not_rise(home, tmp_path, monkeypatch):
    p = home.places["hallway"]
    monkeypatch.setitem(home.places, "home_spot", p)  # 這一題把走廊當成鴨子的家
    rig, code, out = _tapgo_run(home, tmp_path, (p.x, p.y), hour=2)
    assert code == 0, out[-1]
    assert rig.releases() == [{"cmd": "head-look", "source": "mission", "release": True, "rise": False}]
    assert out[-1]["head_look"]["released"]["rise"] is False


@pytest.mark.parametrize("mode,hour,want", [("auto", 14, True), ("no", 14, False), ("yes", 2, True)])
def test_tapgo_run_home_rise_modes(home, tmp_path, monkeypatch, mode, hour, want):
    p = home.places["hallway"]
    monkeypatch.setitem(home.places, "start", p)
    rig, code, _ = _tapgo_run(home, tmp_path, (p.x, p.y), rise_at_home=mode, hour=hour)
    assert code == 0 and rig.releases()[-1]["rise"] is want


def test_tapgo_run_elsewhere_at_night_still_rises(home, tmp_path):
    """不是家：休息時段到了也抬頭進入對話姿勢（使用者：叫他時跟白天一樣）。"""
    p = home.places["hallway"]
    rig, code, _ = _tapgo_run(home, tmp_path, (p.x, p.y), hour=2)
    assert code == 0 and rig.releases()[-1]["rise"] is True


def test_tapgo_run_low_voltage_releases_without_rise(home, tmp_path):
    p = home.places["hallway"]
    rig = LookRig(home, start=LIVING)
    _place(rig, tmp_path)
    req = _low_voltage_after(rig, 250)
    out = []
    code = T.run_mission(home, p.x, p.y, None, tmp_path, req, None, emit=out.append, clock=rig.clock, sleep=rig._advance)
    assert code == 1 and out[-1]["cause"] == "low_voltage"
    assert rig.releases() == [{"cmd": "head-look", "source": "mission", "release": True, "rise": False}]


def test_tapgo_cli_rejects_unknown_rise_at_home(tmp_path):
    from conftest import MAP_PATH

    with pytest.raises(SystemExit) as e:
        T.main(["run", "--map", str(MAP_PATH), "--at", "1.6,2.0", "--state-dir", str(tmp_path), "--rise-at-home", "maybe"],
               request=lambda req: None, boot=None)
    assert e.value.code == 2
