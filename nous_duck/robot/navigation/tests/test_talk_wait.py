"""走到一半有人跟鴨子講話：停著等，不算進任務時限（使用者 2026-12-25 採用：最多 5 分鐘、等超過 10 秒才說「我繼續走了」）。

真的 `run_mission`、執行器與導航；duckd、頭、鏡頭、車身都是假的（mock），合成地圖。沒有上 Pi、沒有實機。
"""

import math

import pytest

from duck_nav import tapgo as T
from duck_nav.geometry import Pose2D
from test_errand import ErrandRig, _rig, tapgo
from test_head_look import LookRig
from test_runner_fake_duckd import _operator
from test_tapgo_run import LIVING, _place
from test_voice_go import homed  # noqa: F401  （fixture）


class TalkRig(ErrandRig):
    """`talks`：[(開始, 結束)]，從建立起算的秒數；這段時間頭給對話用。

    假鏡頭的 `head` 和真的感知端一樣帶 `blocked`（`front_service.head_state` 照抄 duckd 的 `look.blocked`）。
    `own_clock`：感知端自己定時讀 duckd，不跟看路請求的回覆同步；`lag`：它晚多久才看到對話結束。"""

    talks: list = []
    t0 = lag = 0.0
    own_clock = False
    who = "conversation"

    def talking(self, lag=0.0):
        return any(a <= self.clock.t - self.t0 < b + lag for a, b in self.talks)

    def _camera(self, busy):
        self.cam.mode = "head_pose" if busy else "ok"
        self.cam.head = {**self.cam.head, "at_pose": not busy, "owner": self.who if busy else "nav_look", "blocked": self.who if busy else None}

    def _fake_handle(self, req):
        if self.own_clock:
            self._camera(self.talking(self.lag))
        if req.get("cmd") != "head-look" or req.get("release"):
            return super()._fake_handle(req)
        busy = self.talking()
        if not self.own_clock:
            self._camera(busy)
        return {"ok": True, "look": {"requested": True, "active": not busy, "blocked": self.who if busy else None, "at_pose": not busy}}


def _talk_rig(homed, tmp, talks):
    _, m, doc = homed
    rig, m0, doc = _rig(homed, start=Pose2D(1.6, 1.5, 0.0), tmp=tmp)
    rig.__class__ = TalkRig
    rig.talks, rig.t0 = talks, rig.clock.t
    return rig, m0, doc


def _drives(rig):
    return [s for s in rig.sent if s["cmd"] == "drive-cmd"]


SETTLE = 3.0  # `talk_settle_s`：講完後再等這麼久才接著走，也算在等待裡
SOURCES = {
    "errand": {},
    "voice": {"errand": False},
    "console": {"errand": False, "origin": "console", "mission_id": None},
}


@pytest.mark.parametrize("source", SOURCES)
def test_talking_on_a_short_way_does_not_time_out(homed, tmp_path, source):
    """短路線，對話 55 秒以前會 `timeout`。三種來源都一樣：停著等，講完走到。"""
    rig, m0, doc = _talk_rig(homed, tmp_path, [(8.0, 63.0), (70.0, 75.0)])
    res, out = tapgo(rig, m0, doc, tmp_path, place="hall_near", **SOURCES[source])
    assert res["ok"], res
    acc, prog = next(o for o in out if o["type"] == "accepted"), [o for o in out if o["type"] == "progress"]
    waits = [o for o in prog if o["waiting"]]
    assert waits and {o["waiting"] for o in waits} == {"conversation"}
    xy = [o["pose"][:2] for o in waits if o["t"] < 60]
    assert math.dist(xy[2], xy[-1]) < 0.01  # 停著
    # 等待算進 paused_s：不倒退、不比時間快；超過 10 秒的那一次才算「我繼續走了」，而且講完馬上加
    for a, b in zip(prog, prog[1:]):
        assert 0.0 <= b["paused_s"] - a["paused_s"] <= b["t"] - a["t"] + 0.11 and a["resumes"] <= b["resumes"]
    assert prog[-1]["paused_s"] == pytest.approx(60.0 + 2 * SETTLE, abs=1.5) and prog[-1]["resumes"] == 1
    first = next(o for o in prog if o["resumes"] == 1)
    assert 0.0 <= first["t"] - next(o["t"] for o in prog if o["t"] > waits[0]["t"] and not o["waiting"]) <= 0.5
    assert prog[-1]["t"] > acc["time_limit_s"], (prog[-1]["t"], acc["time_limit_s"])  # 等待算進去的話就逾時了


@pytest.mark.parametrize("own_clock,lag,talks", [(False, 0.0, (8.0, 63.0)), (True, 0.0, (8.0, 63.0)), (True, 0.0, (8.2, 63.2)), (True, 0.0, (8.3, 63.3)),
                                                 (True, 0.2, (8.0, 63.0))])
def test_camera_and_duckd_notice_the_talk_at_different_times(homed, tmp_path, own_clock, lag, talks):
    """鏡頭資料先說或晚說「頭給對話用」的那幾拍，不能當成看不清楚而失敗；一段對話也只算一次。"""
    rig, m0, doc = _talk_rig(homed, tmp_path, [talks])
    rig.own_clock, rig.lag = own_clock, lag
    res, out = tapgo(rig, m0, doc, tmp_path, place="hall_near")
    last = [o for o in out if o["type"] == "progress"][-1]
    assert res["ok"], (res["reason"], res["cause"])
    assert last["resumes"] == 1 and last["paused_s"] == pytest.approx(55.0 + SETTLE, abs=1.0)


@pytest.mark.parametrize("who,wait_s,ok", [("gesture", 20.0, True), ("tracking", 20.0, True), ("local", 20.0, True), ("gesture", 90.0, False),
                                           ("parked", 20.0, False), ("relaxed", 20.0, False), ("rest", 20.0, False)])
def test_other_reasons_the_head_is_away(homed, tmp_path, who, wait_s, ok):
    """手勢、追蹤、本機操控會還：等，最多 60 秒，不算對話。停放、放鬆、休息等不到：馬上失敗。"""
    rig, m0, doc = _talk_rig(homed, tmp_path, [(8.0, 8.0 + wait_s)])
    rig.who = who
    res, out = tapgo(rig, m0, doc, tmp_path, place="hall_near", errand=False)
    last = [o for o in out if o["type"] == "progress"][-1]
    assert res["ok"] is ok and last["paused_s"] == 0 and last["resumes"] == 0
    if not ok:
        assert res["cause"] == ("mission_time_limit" if res["reason"] == "timeout" else "vision_unavailable")
        assert who in ("gesture",) or last["t"] < 12


@pytest.mark.parametrize("own_clock", [False, True])
def test_a_short_gap_inside_a_talk_does_not_start_the_car(homed, tmp_path, own_clock):
    """Nous 查東西時（presence `working`）duckd 不算對話，`blocked` 會短暫變回 null：車不起步，也只算一次等待。"""
    rig, m0, doc = _talk_rig(homed, tmp_path, [(8.0, 20.0), (22.0, 40.0)])
    rig.own_clock = own_clock
    res, out = tapgo(rig, m0, doc, tmp_path, place="hall_near")
    prog = [o for o in out if o["type"] == "progress"]
    assert res["ok"] and prog[-1]["resumes"] == 1
    gap = [o for o in prog if 18.0 < o["t"] < 38.0]
    assert all(o["waiting"] == "conversation" for o in gap)
    assert math.dist(gap[0]["pose"][:2], gap[-1]["pose"][:2]) < 0.01


def test_head_held_a_moment_after_the_talk(homed, tmp_path):
    """對話結束後頭還抬著一會兒（`local`）才還：之後照常接著走，仍只算一次。"""
    rig, m0, doc = _talk_rig(homed, tmp_path, [(8.0, 40.0)])
    camera = rig._camera

    def after(busy):
        held = 30.0 <= rig.clock.t - rig.t0 < 40.0
        rig.who = "local" if held else "conversation"
        camera(busy)

    rig._camera = after
    res, out = tapgo(rig, m0, doc, tmp_path, place="hall_near")
    assert res["ok"] and [o for o in out if o["type"] == "progress"][-1]["resumes"] == 1


def test_talk_state_does_not_stick_when_head_look_fails(homed, tmp_path):
    """對話中看路請求開始失敗：對話結束後照樣走，不會一直等到 300 秒。"""
    rig, m0, doc = _talk_rig(homed, tmp_path, [(8.0, 20.0)])
    rig.own_clock, handle = True, rig._fake_handle

    def flaky(req):
        r = handle(req)
        return {"ok": False, "reason": "busy"} if req.get("cmd") == "head-look" and not req.get("release") and rig.clock.t - rig.t0 >= 10.0 else r

    rig._fake_handle = flaky
    res, out = tapgo(rig, m0, doc, tmp_path, place="hall_near")
    assert res["ok"] and [o for o in out if o["type"] == "progress"][-1]["paused_s"] == pytest.approx(12.0 + SETTLE, abs=1.0)


def test_commands_and_beats_never_stop_while_waiting(homed, tmp_path):
    """duckd 的低電壓檢查靠指令在跑、停止句靠心跳；約 10 秒沒有指令還會關扭力。"""
    rig, m0, doc = _talk_rig(homed, tmp_path, [(8.0, 48.0)])
    seen = []
    handle = rig._fake_handle

    def spy(req):
        if req.get("cmd") in ("drive-cmd", "mission") and 10.0 < rig.clock.t - rig.t0 < 47.0:
            seen.append((req["cmd"], rig.clock.t, req))
        return handle(req)

    rig._fake_handle = spy
    assert tapgo(rig, m0, doc, tmp_path, place="hall_near")[0]["ok"]
    for cmd, gap in (("drive-cmd", 0.11), ("mission", 0.61)):
        t = [q[1] for q in seen if q[0] == cmd]
        assert len(t) > 50 and max(b - a for a, b in zip(t, t[1:])) < gap
    assert all(q["vx"] == 0.0 and q["yaw"] == 0.0 for c, _, q in seen if c == "drive-cmd")


def test_five_minutes_in_total_then_it_gives_up_with_a_clear_code(homed, tmp_path):
    """一趟累計 300 秒，不是每次各 300 秒；到了不算「繼續走」。"""
    rig, m0, doc = _talk_rig(homed, tmp_path, [(8.0, 158.0), (165.0, 900.0)])
    res, out = tapgo(rig, m0, doc, tmp_path, place="hall_near")
    assert not res["ok"] and (res["reason"], res["cause"]) == ("timeout", "conversation_timeout")
    assert "5 分鐘" in res["message"] and res["errand"]["code"] == "not_reached"
    prog = [o for o in out if o["type"] == "progress"]
    assert prog[-1]["paused_s"] == pytest.approx(300.0, abs=1.0) and prog[-1]["resumes"] == 1
    assert res["pose"]["sigma_xy"] < 0.30  # 等了 5 分鐘，位置還可信


def test_works_without_a_camera(home, tmp_path):
    """點地圖出發、沒開鏡頭：只靠 duckd 的回覆也知道有人在講話。"""
    rig = LookRig(home, start=LIVING)
    _place(rig, tmp_path)
    p, n = home.places["hallway"], {"i": 0}

    def sleep(dt):
        rig._advance(dt)
        n["i"] += 1
        rig.blocked = "conversation" if 200 <= n["i"] < 1800 else None

    out = []
    code = T.run_mission(home, p.x, p.y, None, tmp_path, rig.request, None, emit=out.append, clock=rig.clock, sleep=sleep)
    prog = [o for o in out if o["type"] == "progress"]
    assert code == 0 and prog[-1]["paused_s"] == pytest.approx(80.0 + SETTLE, abs=1.5) and prog[-1]["resumes"] == 1


def test_talking_before_leaving_is_not_a_resume(homed, tmp_path):
    rig, m0, doc = _talk_rig(homed, tmp_path, [(0.0, 20.0)])
    res, out = tapgo(rig, m0, doc, tmp_path, place="hall_near")
    last = [o for o in out if o["type"] == "progress"][-1]
    assert res["ok"] and last["paused_s"] > 15 and last["resumes"] == 0


def test_stop_word_while_waiting(homed, tmp_path):
    rig, m0, doc = _talk_rig(homed, tmp_path, [(8.0, 200.0)])
    res, out = tapgo(rig, m0, doc, tmp_path, place="hall_near", hook=lambda n, r: r.voice_stop_now() if n == 800 else None)
    assert res["cause"] == "local_voice" and [o for o in out if o["type"] == "progress"][-1]["resumes"] == 0


@pytest.mark.parametrize("talk_s,said", [(6.0, 0), (9.0, 1)])
def test_ten_seconds_counts_the_whole_stop(homed, tmp_path, talk_s, said):
    """「等超過 10 秒才說一句」算的是車停了多久：講 9 秒，加上講完後安靜的 3 秒，共停 12 秒，要說。"""
    rig, m0, doc = _talk_rig(homed, tmp_path, [(8.0, 8.0 + talk_s)])
    res, out = tapgo(rig, m0, doc, tmp_path, place="hall_near")
    assert res["ok"] and [o for o in out if o["type"] == "progress"][-1]["resumes"] == said


@pytest.mark.parametrize("at,before_cmd", [(8.6, False), (20.0, False), (31.0, False), (20.0, True)])
def test_operator_takes_over_while_waiting(homed, tmp_path, at, before_cmd):
    """等待中控制台接手（剛停下、等到一半、講完後安靜的 3 秒、兩拍之間）：馬上讓開，不等對話、不搶回來。"""
    rig, m0, doc = _talk_rig(homed, tmp_path, [(8.0, 30.0)])
    handle, taken = rig._fake_handle, []

    def due():
        return not taken and rig.clock.t - rig.t0 >= at

    def fake(req):
        if before_cmd and req.get("cmd") == "drive-cmd" and due():
            taken.append(len(_drives(rig)))
            assert _operator(rig)["ok"]
        return handle(req)

    def hook(n, r):
        if not before_cmd and due():
            taken.append(len(_drives(r)))
            assert _operator(r)["ok"]

    rig._fake_handle = fake
    res, out = tapgo(rig, m0, doc, tmp_path, place="hall_near", hook=hook)
    last = [o for o in out if o["type"] == "progress"][-1]
    assert taken and (res["ok"], res["reason"], res["cause"]) == (False, "cancelled", "operator_preempted")
    assert last["waiting"] == "conversation" and last["resumes"] == 0
    assert last["t"] < at + 1.5
    mine = [s for s in _drives(rig)[taken[0]:] if s.get("source") != "operator"]
    assert len(mine) <= 1 and "drive-stop" not in [s["cmd"] for s in rig.sent[-3:]]


def test_gyro_noise_while_standing_does_not_use_up_the_position(home):
    """停著等時只有陀螺儀雜訊：不確定度幾乎不變；被人轉動（轉得夠快）就照樣記進去。"""
    from duck_nav.runner import stage1_navigator
    from duck_nav.types import SensorFrame

    nav = stage1_navigator(home)
    nav.loc.set_pose(LIVING, 0.05, 0.05)
    nav.go_to("hallway")
    t = 0.0

    def step(gz, talking=True):
        nonlocal t
        t += 0.05
        nav.step(SensorFrame(t=t, dt=0.05, gyro_z=gz, applied_cmd=(0, 0, 0), stepping=False, track_speed=0.0, talking=talking))

    for i in range(5000):
        step(0.02 if i % 2 else -0.02)
    assert nav.mission is not None and nav.loc.pos_sigma < 0.06
    yaw = nav.loc.pose.yaw
    for _ in range(20):
        step(0.5)
    assert nav.loc.pose.yaw - yaw == pytest.approx(0.5, abs=0.01)
