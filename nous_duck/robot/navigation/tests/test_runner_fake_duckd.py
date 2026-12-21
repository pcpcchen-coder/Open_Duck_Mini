"""導航執行器（duck_nav/runner.py）對**假 duckd**（servo_console/fake_duckd.py，mock）的閉迴路測試。

假 duckd 裡跑真的 `track_core`（航向回饋、轉速內迴路、指令期限、IMU 看門狗），航向來源是模擬陀螺儀
（輪速 × 有效比例 0.61＋零偏）。**它不是真的 duckd、不是實機**：它的 `odometry` 是鏈輪里程，不是真實位置；這裡的「真實位置」是
用假 duckd 送出的履帶速度與模擬陀螺儀的真實航向自己積出來的。驗證層級：單元測試＋假 duckd（mock）。
"""

import math
import sys
import tempfile
from pathlib import Path

import pytest

ROBOT = Path(__file__).resolve().parents[2]
for p in (ROBOT / "servo_console", ROBOT / "tracks"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from servo_console.fake_duckd import FakeDuckd  # noqa: E402

from duck_nav.geometry import Pose2D  # noqa: E402
from duck_nav.runner import FrameBuilder, NavRunner, stage1_navigator, unix_request  # noqa: E402

START = Pose2D(1.6, 1.5, math.pi / 2)  # 客廳，面朝北（合成的家）


#: 假時鐘的起點。Pi 上執行器用 time.monotonic()（開機秒數），不是從 0 起算；起點故意給大的數字，
#: 「把 0 當時間起點」的錯在這裡就會抓到（2026-12-20 Pi 首跑：開機約 800 s，任務一開始就 timeout）。
CLOCK_T0 = 10_000.0


class Clock:
    def __init__(self, t0=CLOCK_T0):
        self.t = t0

    def __call__(self):
        return self.t


class Rig:
    """假 duckd＋執行器，時間由測試推進；同時積出車的「真實位置」（mock）。"""

    def __init__(self, home, start=START, warm=1.5, t0=CLOCK_T0, **nav_kw):
        self.clock = Clock(t0)
        self.fake = FakeDuckd(expressions=[], clock=self.clock)
        self.down = False  # True：duckd 連不上
        self.sent: list[dict] = []
        self.nav = stage1_navigator(home, **nav_kw)
        self.runner = NavRunner(self.nav, self.request, clock=self.clock)
        self.true = [start.x, start.y]
        self.yaw0 = start.yaw
        self.run_fake(warm)  # 靜止 > 1 s：零偏估好

    def request(self, req):
        if self.down:
            return None
        self.sent.append(dict(req))
        return self._fake_handle(req)

    def _fake_handle(self, req):
        return self.fake.handle(req)

    def _advance(self, dt):
        self.clock.t += dt
        self.fake.step(self.clock.t)
        out = self.fake.core.last_out
        v = 0.0 if out is None else (out.left_mps + out.right_mps) / 2
        yaw = self.yaw0 + self.fake.gyro.true_yaw
        self.true[0] += v * math.cos(yaw) * dt
        self.true[1] += v * math.sin(yaw) * dt

    def run_fake(self, seconds, dt=0.05):
        for _ in range(int(round(seconds / dt))):
            self._advance(dt)

    def run(self, seconds, dt=0.05, after_tick=None):
        for i in range(int(round(seconds / dt))):
            self._advance(dt)
            self.runner.tick()
            if after_tick:
                after_tick(i)  # 在執行器之後、duckd 下一圈之前寫入：這一圈是它的指令生效
            if self.runner.result.done:
                return

    def speeds(self):
        d = self.fake.core.drive
        return abs(d.left) + abs(d.right)


class LegacyRig(Rig):
    """模擬**沒有來源仲裁的舊版 duckd**（mock），不依賴假 duckd 本身的仲裁（J 線 #264 之後假 duckd 有仲裁）：
    - 送給假 duckd 前拿掉 `source`：大家都當 operator，同一個來源不會互擋，就是「最後一筆生效」；
    - 回覆拿掉 `owner`、`preempted_count`、`last_preempted`。
    執行器在這裡一定走後備的偵測（`vx_requested`／`yaw_requested`，`console_override`）。"""

    OWNER_KEYS = ("owner", "preempted_count", "last_preempted")

    def _fake_handle(self, req):
        rep = self.fake.handle({k: v for k, v in req.items() if k != "source"})
        if isinstance(rep, dict):
            for k in self.OWNER_KEYS:
                rep.pop(k, None)
        return rep


def test_goes_to_hallway_through_door_and_stops(home):
    r = Rig(home)
    assert r.runner.begin("hallway", START)["status"] == "accepted"
    r.run(120)
    res = r.runner.result
    assert res.done and res.ok, (res.reason, res.cause)
    goal = home.places["hallway"]
    # 導航自己估的位置到了；「真實位置」（mock 積分）也在 0.3 m 內
    assert math.hypot(r.true[0] - goal.x, r.true[1] - goal.y) < 0.3
    drive = [s for s in r.sent if s["cmd"].startswith("drive-") and s["cmd"] != "drive-status"]
    assert drive[-1]["cmd"] == "drive-stop"  # 最後一筆開車指令是停車（之後才放開看路）
    assert r.sent[-2] == {"cmd": "head-look", "source": "mission", "release": True, "rise": True}  # 到點抬頭
    assert r.sent[-1] == {"cmd": "mission", "id": "m_0001", "release": True}  # 再放開任務心跳（ADR-0032 §4.1.2）
    assert all(s["vy"] == 0.0 and s["duration"] == 0.3 for s in r.sent if s["cmd"] == "drive-cmd")
    r.run_fake(1.0)
    assert r.speeds() == 0.0


def test_imu_dies_mid_mission_car_stops_and_mission_fails(home):
    r = Rig(home)
    r.runner.begin("hallway", START)
    r.run(3.0)
    assert r.speeds() > 0
    r.fake.gyro.dead = True
    r.run(5.0)
    res = r.runner.result
    assert res.done and not res.ok
    assert res.cause and "imu" in res.cause or res.cause in ("estop",) or res.reason == "lost"
    r.run_fake(1.0)
    assert r.speeds() == 0.0


def test_runner_killed_car_stops_within_command_window(home):
    r = Rig(home)
    r.runner.begin("hallway", START)
    r.run(4.0)
    assert r.speeds() > 0
    # 執行器不再 tick（被殺掉）；假 duckd 照跑
    t_stop = None
    for i in range(40):
        r._advance(0.05)
        if r.speeds() == 0.0 and t_stop is None:
            t_stop = (i + 1) * 0.05
    assert t_stop is not None and t_stop <= 0.3 + 0.15 + 0.05  # 期限 0.3 s＋減速斜坡＋一拍


def test_console_takes_over_runner_yields_without_stopping_it(home):
    r = LegacyRig(home)  # 後備偵測：沒有仲裁的舊版 duckd
    r.runner.begin("hallway", START)
    r.run(3.0)

    def console(i):
        r.fake.handle({"cmd": "drive-cmd", "vx": 0.03, "vy": 0.0, "yaw": 0.0, "duration": 0.5})

    r.run(2.0, after_tick=console)
    res = r.runner.result
    assert res.done and not res.ok and res.cause == "console_override"
    assert not any(s["cmd"] == "drive-stop" for s in r.sent)  # 不去停人的操作
    assert r.fake.core.drive.cmd_vx == pytest.approx(0.03, abs=1e-3)
    ev = [e for e in res.events if e["event"] == "mission_failed"]
    assert ev and ev[-1]["reason"] == "cancelled" and ev[-1]["data"]["cause"] == "console_override"


def test_duckd_unreachable_aborts_and_car_stops_by_deadline(home):
    r = Rig(home)
    r.runner.begin("hallway", START)
    r.run(3.0)
    r.down = True
    r.run(1.0)
    assert r.runner.result.done and r.runner.result.cause == "duckd_unreachable"
    r.run_fake(0.6)
    assert r.speeds() == 0.0


def test_waits_for_bias_then_starts(home):
    r = Rig(home, warm=0.2)  # 零偏還沒估好：drive-start 回 imu_bias_not_ready，執行器隔 1 s 再試
    r.runner.begin("hallway", START)
    r.run(120)
    assert r.runner.result.ok, (r.runner.result.reason, r.runner.result.cause)
    assert sum(1 for s in r.sent if s["cmd"] == "drive-start") >= 2


def test_dead_reckoning_distance_limit(home):
    r = Rig(home, dr_max_distance_m=1.0)
    r.runner.begin("hallway", START)
    r.run(60)
    res = r.runner.result
    assert res.done and not res.ok and res.reason == "lost" and res.cause == "dead_reckoning_limit"
    r.run_fake(1.0)
    assert r.speeds() == 0.0


def test_frame_builder_gyro_from_yaw_difference():
    fb = FrameBuilder(0.3)
    st = lambda yaw, age=0.01, ok=True: {"ok": True, "state": "ready", "heading": {"ok": ok, "yaw_deg": yaw, "age_s": age}, "applied": {"vx": 0.1, "yaw": 0.2}, "drive": {"stopped": False}}  # noqa: E731
    f0 = fb.build(st(0.0), 1.0)
    assert f0.gyro_z == 0.0 and f0.applied_cmd == (0.1, 0.0, 0.2) and f0.stepping is True
    f1 = fb.build(st(1.0), 1.05)
    assert f1.gyro_z == pytest.approx(math.radians(1.0) / 0.05) and f1.dt == pytest.approx(0.05)
    assert fb.build(st(2.0, ok=False), 1.10).gyro_z is None
    assert fb.build(st(2.0, age=0.5), 1.15).gyro_z is None
    assert fb.build(None, 1.2).gyro_z is None and fb.build(None, 1.25).applied_cmd is None
    off = fb.build({"ok": True, "state": "off", "heading": {"ok": True, "yaw_deg": 0.0, "age_s": 0.0}, "applied": {"vx": 0.1, "yaw": 0.0}}, 1.3)
    assert off.applied_cmd == (0.0, 0.0, 0.0) and off.stepping is False


def test_unix_socket_transport_against_fake_duckd():
    fake = FakeDuckd(expressions=[])
    d = tempfile.mkdtemp(prefix="dn")
    path = str(Path(d) / "d.sock")
    fake.serve_unix(path)
    try:
        req = unix_request(path)
        r = req({"cmd": "drive-status"})
        assert r and r["ok"] and r["state"] == "off"
        assert unix_request(path + ".nope")({"cmd": "drive-status"}) is None
    finally:
        fake.close()


# ---------------------------------------------------------------- 真 duckd 式的 drive-status（2026-12-19 回歸）

class RealishRig(LegacyRig):
    """在假 duckd 的 drive-status 上自己填真 duckd 式的欄位（mock；寫於 J 線 #257 之前，那之後假 duckd 本身也有 `last`，這裡照舊覆寫）：
    - `last.cmd` ＝ track_core 這一圈的輸出（vx 讓路後、轉速內迴路補過打滑），照 duckd/duckd/tracks.py 的寫法；
    - `yaw_requested`：`with_yaw_requested=True` 時用假 duckd 給的值（A 線 #255 之後的 track_core 有），沒有就自己填最後一筆
      drive-cmd 的 yaw；`False` 時把欄位拿掉，模擬舊版 duckd。#255 合併前後都要過。"""

    def __init__(self, home, with_yaw_requested=False, **kw):
        self.with_yaw_requested = with_yaw_requested
        self.yaw_requested = 0.0
        super().__init__(home, **kw)

    def request(self, req):
        if self.down:
            return None
        self.sent.append(dict(req))
        return self._handle(req)

    def _handle(self, req):
        if req.get("cmd") == "drive-cmd":
            self.yaw_requested = float(req.get("yaw", 0.0))
        rep = self._fake_handle(req)
        if req.get("cmd") == "drive-status" and rep.get("ok"):
            out = self.fake.core.last_out
            rep["last"] = {"t": self.clock.t, "cmd": [0.0, 0.0] if out is None else [round(out.cmd_vx, 4), round(out.cmd_yaw, 4)]}
            if self.with_yaw_requested:
                rep.setdefault("yaw_requested", self.yaw_requested)  # 假 duckd 已有（A 線 #255 之後）就用它的值
            else:
                rep.pop("yaw_requested", None)  # 模擬還沒有這個欄位的舊版 duckd
        return rep


@pytest.mark.parametrize("with_yaw_requested", [False, True])
def test_realistic_last_cmd_does_not_trigger_false_override(home, with_yaw_requested):
    """last.cmd 是 track_core 的輸出（轉的時候 yaw 約是要求的 1.6 倍）：不能拿來判斷別人在開車。"""
    r = RealishRig(home, with_yaw_requested=with_yaw_requested)
    r.runner.begin("hallway", START)
    r.run(120)
    res = r.runner.result
    assert res.done and res.ok, (res.reason, res.cause, res.sent)
    # 真的有轉過，而且轉的時候 last.cmd 的 yaw 和送出去的不一樣（不然這個測試沒有意義）
    assert any(abs(s.get("yaw", 0.0)) > 0.1 for s in r.sent if s["cmd"] == "drive-cmd")


def test_pure_yaw_takeover_detected_only_with_yaw_requested(home):
    """控制台只改轉速、vx 剛好和導航一樣：有 yaw_requested 才偵測得到；沒有時偵測不到（ADR-0028 §2.3 寫明的限制）。"""
    results = {}
    for flag in (False, True):
        r = RealishRig(home, with_yaw_requested=flag)
        r.runner.begin("hallway", START)
        r.run(6.0)
        assert not r.runner.result.done

        def console(i, r=r):
            vx, yaw = r.runner._last_sent
            r._handle({"cmd": "drive-cmd", "vx": vx, "vy": 0.0, "yaw": yaw + 0.3, "duration": 0.5})

        r.run(1.0, after_tick=console)
        results[flag] = r.runner.result.cause
    assert results[True] == "console_override"
    assert results[False] is None


# ---------------------------------------------------------------- heading.t 與 measured（A 線 #255）：有才用，沒有退回

def _st(yaw, *, t=None, age=0.01, moving="absent", stopped=False):
    st = {"ok": True, "state": "ready", "heading": {"ok": True, "yaw_deg": yaw, "age_s": age},
          "applied": {"vx": 0.1, "yaw": 0.0}, "drive": {"stopped": stopped}}
    if t is not None:
        st["heading"]["t"] = t
    if moving != "absent":
        st["measured"] = {"moving": moving}
    return st


def test_frame_builder_prefers_heading_t():
    fb = FrameBuilder(0.3)
    fb.build(_st(0.0, t=50.00, age=0.02), 1.00)
    # 回覆到的時間（1.05）和 age_s 都亂跳，heading.t 的差才是實際取樣間隔 0.04 s
    f = fb.build(_st(1.0, t=50.04, age=0.10), 1.05)
    assert fb.used["time"] == "heading.t"
    assert f.gyro_z == pytest.approx(math.radians(1.0) / 0.04)


def test_frame_builder_falls_back_to_age_and_resets_on_source_change():
    fb = FrameBuilder(0.3)
    fb.build(_st(0.0, age=0.01), 1.00)
    f = fb.build(_st(1.0, age=0.01), 1.05)
    assert fb.used["time"] == "age_s" and f.gyro_z == pytest.approx(math.radians(1.0) / 0.05)
    # 換成有 heading.t（另一個時鐘）：不能和上一個讀值相減，重新起算
    f = fb.build(_st(2.0, t=9999.0), 1.10)
    assert fb.used["time"] == "heading.t" and f.gyro_z == pytest.approx(math.radians(1.0) / 0.05)  # 沿用上一個轉速
    f = fb.build(_st(2.5, t=9999.05), 1.15)
    assert f.gyro_z == pytest.approx(math.radians(0.5) / 0.05)


def test_frame_builder_measured_moving_used_only_when_not_null():
    fb = FrameBuilder(0.3)
    assert fb.build(_st(0.0, moving=False, stopped=False), 1.0).stepping is False  # 量到沒動（例如卡住）優先
    assert fb.used["moving"] == "measured"
    assert fb.build(_st(0.0, moving=True, stopped=True), 1.05).stepping is True
    # null＝讀不到或太舊：不能當成沒在動，退回指令端
    assert fb.build(_st(0.0, moving=None, stopped=False), 1.10).stepping is True
    assert fb.used["moving"] == "drive.stopped"
    assert fb.build(_st(0.0, stopped=False), 1.15).stepping is True  # 舊版 duckd 沒有 measured


class OldDuckdRig(LegacyRig):
    """把 #255 之後才有的欄位拿掉，也沒有仲裁，模擬舊版 duckd（mock）。"""

    def request(self, req):
        rep = super().request(req)
        if rep and req.get("cmd") == "drive-status" and rep.get("ok"):
            rep.pop("measured", None)
            rep.pop("yaw_requested", None)
            (rep.get("heading") or {}).pop("t", None)
            for k in ("t", "age_s"):  # #273 之前的 duckd：里程沒有讀值時間
                (rep.get("odometry") or {}).pop(k, None)
        return rep


@pytest.mark.parametrize("rig", [Rig, OldDuckdRig])
def test_mission_with_and_without_new_status_fields(home, rig):
    r = rig(home)
    r.runner.begin("hallway", START)
    seen = set()
    for _ in range(2400):
        r._advance(0.05)
        r.runner.tick()
        seen.add(tuple(r.runner.frames.used.values()))
        if r.runner.result.done:
            break
    assert r.runner.result.ok, (r.runner.result.reason, r.runner.result.cause)
    goal = home.places["hallway"]
    assert math.hypot(r.true[0] - goal.x, r.true[1] - goal.y) < 0.3
    if rig is Rig:
        assert ("heading.t", "measured", "odometry.t") in seen
    else:
        assert {(a, b) for a, b, _ in seen} <= {("age_s", "drive.stopped"), (None, None), ("age_s", None), (None, "drive.stopped")}
        assert ("age_s", "drive.stopped", "reply") in seen  # 里程沒有讀值時間：用收到回覆的時間
        assert all(c in (None, "reply") for _, _, c in seen)


# ---------------------------------------------------------------- 來源仲裁（ADR-0028 §2.3，A 線 #258、#263；假 duckd 的仲裁是 J 線 #264）
# 這一段直接對假 duckd 的仲裁（servo_console/drive_owner.py，mock；規則照 duckd 的 TrackDrive，兩份由 servo_console 的比對測試對齊）。
# 「人」＝測試直接對假 duckd 送 `source: "operator"` 的指令（控制台、duckd-ctl 的角色）。
# 以前這裡用自己包的 ArbiterRig 模擬仲裁；J 線 #264 合併後拿掉，避免和假 duckd 的仲裁變成兩份。


def _runner_cmds(r, cmd=None):
    """執行器送的開車指令（不含 drive-status、看路請求 head-look 與任務心跳 mission；另外測：test_head_look.py、test_voice_go.py）。"""
    return [s for s in r.sent if s["cmd"] not in ("drive-status", "head-look", "mission") and (cmd is None or s["cmd"] == cmd)]


def _operator(r, cmd="drive-cmd", **kw):
    req = {"cmd": cmd, "source": "operator"}
    if cmd == "drive-cmd":
        req.update({"vx": 0.03, "vy": 0.0, "yaw": 0.0, "duration": 0.5})
    req.update(kw)
    return r.fake.handle(req)


def _hook(r, before=None, after=None):
    """在執行器的請求送到假 duckd 之前／之後插一手（測試用）。"""
    orig = r._fake_handle

    def handle(req):
        if before:
            before(req)
        rep = orig(req)
        return after(req, rep) if after else rep

    r._fake_handle = handle


def _new_mission(r, place="hallway"):
    """同一台假 duckd 上開下一個任務（新的導航器與執行器）。"""
    r.nav = stage1_navigator(r.nav.map)
    r.runner = NavRunner(r.nav, r.request, clock=r.clock)
    r.sent.clear()
    return r.runner.begin(place, START)


@pytest.mark.parametrize("rig", [Rig, LegacyRig])
def test_runner_sends_source_mission_on_every_drive_command(home, rig):
    r = rig(home)
    r.runner.begin("hallway", START)
    r.run(120)
    assert r.runner.result.ok
    cmds = _runner_cmds(r)
    assert {s["cmd"] for s in cmds} == {"drive-start", "drive-cmd", "drive-stop"}
    assert all(s["source"] == "mission" for s in cmds)
    assert r.runner.arbitrated is (rig is Rig)  # 假 duckd 有仲裁；LegacyRig 沒有，用後備的偵測


def test_arbitrated_duckd_mission_completes_and_drive_start_already_is_success(home):
    r = Rig(home)
    assert r.fake.handle({"cmd": "drive-start", "source": "mission"})["ok"]  # 已經 ready：導航的 drive-start 收到 already: true
    r.runner.begin("hallway", START)
    assert r.runner._started
    r.run(120)
    res = r.runner.result
    assert res.ok, (res.reason, res.cause)
    assert r.runner.arbitrated and res.preempted is None
    assert r.fake.own.preempted_count == 0


def test_operator_preempts_via_drive_cmd_reply(home):
    """人在兩拍之間接手：導航下一筆 drive-cmd 被假 duckd 回 preempted → 立刻讓、任務取消、不重試、不送 drive-stop。"""
    r = Rig(home)
    r.runner.begin("hallway", START)
    r.run(3.0)
    assert r.runner.arbitrated
    n_before = len(_runner_cmds(r, "drive-cmd"))
    fired = []

    def before(req):  # 讀完 drive-status 之後、導航送 drive-cmd 之前，人接手
        if req.get("cmd") == "drive-cmd" and not fired:
            fired.append(1)
            assert _operator(r)["ok"]

    _hook(r, before=before)
    r.run(1.0)
    res = r.runner.result
    assert res.done and not res.ok and res.reason == "cancelled" and res.cause == "operator_preempted"
    assert res.preempted["from"] == "drive-cmd" and res.preempted["owner"]["source"] == "operator"
    assert len(_runner_cmds(r, "drive-cmd")) == n_before + 1  # 被擋的那一筆之後一筆都沒有
    assert not _runner_cmds(r, "drive-stop")
    assert r.fake.own.preempted_count == 1
    _operator(r)
    r.run_fake(0.1)
    assert r.fake.core.drive.cmd_vx == pytest.approx(0.03, abs=1e-3)  # 人的指令照跑，導航沒去停它
    ev = [e for e in res.events if e["event"] == "mission_failed"]
    assert ev and ev[-1]["data"]["cause"] == "operator_preempted"


def test_operator_preempts_seen_in_drive_status_owner(home):
    r = Rig(home)
    r.runner.begin("hallway", START)
    r.run(3.0)
    n_before = len(_runner_cmds(r, "drive-cmd"))
    r.run(2.0, after_tick=lambda i: _operator(r))
    res = r.runner.result
    assert res.cause == "operator_preempted" and res.preempted["from"] == "drive-status"
    # 第一拍導航先送（人還沒接手），之後看到 owner 是 operator 就不再送
    assert len(_runner_cmds(r, "drive-cmd")) == n_before + 1
    assert not _runner_cmds(r, "drive-stop")
    assert r.fake.own.preempted_count == 0


def test_operator_owns_before_mission_starts(home):
    r = Rig(home)
    assert r.fake.handle({"cmd": "drive-start"})["ok"]
    assert _operator(r, duration=2.0)["ok"]
    r.runner.begin("hallway", START)
    r.run(1.0)
    res = r.runner.result
    assert res.cause == "operator_preempted" and res.preempted["from"] == "drive-start"  # 假 duckd 的 start 也看擁有權
    assert not _runner_cmds(r, "drive-cmd")


def test_final_drive_stop_preempted_is_not_an_error(home):
    r = Rig(home)
    r.runner.begin("hallway", START)

    def before(req):  # 任務剛好結束的那一拍人接手：導航的 drive-stop 被擋，是預期的
        if req.get("cmd") == "drive-stop":
            assert _operator(r)["ok"]

    _hook(r, before=before)
    r.run(120)
    res = r.runner.result
    assert res.ok and res.cause is None, (res.reason, res.cause)
    assert res.preempted["from"] == "drive-stop"
    assert len(_runner_cmds(r, "drive-stop")) == 1  # 不重試
    r.run_fake(0.1)
    assert r.fake.core.drive.cmd_vx == pytest.approx(0.03, abs=1e-3)  # 沒停掉人的操作


def test_fallback_detection_only_without_arbitration(home):
    """舊版 duckd（沒有仲裁）：靠 vx_requested 偵測（console_override）。有仲裁時不用這個偵測。"""
    r = LegacyRig(home)
    r.runner.begin("hallway", START)
    r.run(3.0)
    r.run(2.0, after_tick=lambda i: r.fake.handle({"cmd": "drive-cmd", "vx": 0.03, "vy": 0.0, "yaw": 0.0, "duration": 0.5}))
    assert r.runner.result.cause == "console_override" and not r.runner.arbitrated

    a = Rig(home)
    a.runner.begin("hallway", START)
    a.run(3.0)
    assert a.runner.arbitrated

    def after(req, rep):  # vx_requested 對不上，但 owner 還是 mission：以 duckd 的仲裁為準，不當成搶車
        if req.get("cmd") == "drive-status" and rep.get("ok"):
            rep["vx_requested"] = 0.077
        return rep

    _hook(a, after=after)
    a.run(1.0)
    assert not a.runner.result.done


@pytest.mark.parametrize("rig", [LegacyRig, Rig])
def test_operator_stop_mid_mission_ends_mission_and_never_restarts(home, rig):
    """人在控制台按停止（operator 的 drive-stop）：ready → stopping → off。
    導航不能自己重新 drive-start 繼續走（2026-12-20 整合線審 #262 發現的洞）。有仲裁的假 duckd 另外有 3 s 保留期（#263），
    沒有仲裁的 LegacyRig 沒有。
    - 有仲裁：保留期內 drive-status 的 owner 是 operator（`hold: "stop"`）→ `operator_preempted`（先看到擁有者）；
    - 沒有仲裁：看到 state 變成 stopping／off → `stopped_externally`。
    兩種之後都不能再有任何指令。"""
    r = rig(home)
    r.runner.begin("hallway", START)
    r.run(3.0)
    assert r.speeds() > 0
    assert r.runner.arbitrated is (rig is Rig)
    assert r.fake.handle({"cmd": "drive-stop", "source": "operator"})["ok"]
    n = len(_runner_cmds(r))
    r.run(5.0)
    res = r.runner.result
    assert res.done and not res.ok and res.reason == "cancelled"
    if rig is Rig:
        assert res.cause == "operator_preempted" and res.preempted["owner"].get("hold") == "stop"
    else:
        assert res.cause == "stopped_externally" and res.stopped["state"] in ("stopping", "off")
    for _ in range(int(15 / 0.05)):  # 再過 15 s（超過保留期）：執行器照 tick，不能有任何 drive-start／drive-cmd／drive-stop
        r._advance(0.05)
        r.runner.tick()
    assert len(_runner_cmds(r)) == n
    assert r.fake.state == "off" and r.speeds() == 0.0


def test_new_mission_blocked_during_operator_stop_hold_then_allowed(home):
    """人按停止後的保留期（#263，假 duckd 3 s）：這段時間開新任務，drive-start 被回 preempted → operator_preempted；
    保留期過了才可以開。"""
    r = Rig(home)
    r.runner.begin("hallway", START)
    r.run(3.0)
    assert r.fake.handle({"cmd": "drive-stop", "source": "operator"})["ok"]
    r.run(1.0)
    assert r.runner.result.cause == "operator_preempted"
    r.run_fake(1.0)
    assert r.fake.state == "off"
    assert (r.fake.own.view(r.clock.t) or {}).get("source") == "operator"  # 停穩後保留期從那一刻重算，還在

    _new_mission(r)
    res = r.runner.result
    assert res.done and res.cause == "operator_preempted" and res.preempted["from"] == "drive-start"
    assert not _runner_cmds(r, "drive-cmd")

    r.run_fake(3.5)  # 保留期過了
    assert r.fake.own.view(r.clock.t) is None
    assert _new_mission(r)["status"] == "accepted"
    r.run(120)
    assert r.runner.result.ok, (r.runner.result.reason, r.runner.result.cause)


def test_imu_fault_stop_also_ends_mission_without_restart(home):
    """安全條件讓 duckd 停車（這裡用 IMU 斷線）：任務結束、不重新 start。"""
    r = Rig(home)
    r.runner.begin("hallway", START)
    r.run(3.0)
    r.fake.gyro.dead = True
    r.run(5.0)
    assert r.runner.result.done and not r.runner.result.ok
    n = len(_runner_cmds(r, "drive-start"))
    for _ in range(200):
        r._advance(0.05)
        r.runner.tick()
    assert len(_runner_cmds(r, "drive-start")) == n




# ---------------------------------------------------------------- 慢速跑（ADR-0028 §6：首跑用慢速、SSH 手動啟動）


def test_slow_mission_completes_and_never_exceeds_given_speed_and_turn_rate(home):
    r = Rig(home, speed=0.06, turn_rate=0.29)
    assert r.runner.begin("hallway", START)["status"] == "accepted"
    r.run(300)
    res = r.runner.result
    assert res.done and res.ok, (res.reason, res.cause)
    goal = home.places["hallway"]
    assert math.hypot(r.true[0] - goal.x, r.true[1] - goal.y) < 0.3
    cmds = _runner_cmds(r, "drive-cmd")
    assert cmds and max(c["vx"] for c in cmds) <= 0.06 + 1e-9
    assert max(abs(c["yaw"]) for c in cmds) <= 0.29 + 1e-9
    assert any(abs(c["yaw"]) > 0.2 for c in cmds)  # 真的有原地轉，不是剛好沒轉


def test_slow_settings_only_slower_than_profile(home):
    nav = stage1_navigator(home)
    assert nav.cfg.steer_yaw_max == 1.0  # 沒給就照原本
    with pytest.raises(ValueError):
        stage1_navigator(home, speed=nav.gait.FWD_CMD + 0.01)
    with pytest.raises(ValueError):
        stage1_navigator(home, turn_rate=nav.gait.TURN_CMD + 0.01)
    with pytest.raises(ValueError):
        stage1_navigator(home, speed=0.0)
    slow = stage1_navigator(home, speed=0.05, turn_rate=0.3)
    g = slow.gait
    assert (g.FWD_CMD, g.TURN_CMD, g.TURN_CMD_FINE, slow.cfg.steer_yaw_max) == (0.05, 0.3, 0.15, 0.3)
    assert abs(g.BACK_CMD) <= 0.05


def test_cli_rejects_faster_than_profile_before_touching_duckd(tmp_path):
    from duck_nav.runner import main

    m = Path(__file__).resolve().parents[1] / "maps" / "synthetic_home.duckmap.json"
    sock = str(tmp_path / "no.sock")  # 不存在：如果真的去連會失敗在別的地方
    assert main(["--map", str(m), "--socket", sock, "--pose", "1.6,1.5,1.57", "--speed", "0.5", "go", "hallway"]) == 2


FIRSTRUN_MAP = Path(__file__).resolve().parents[1] / "maps" / "firstrun_line.duckmap.json"


def test_firstrun_line_map_matches_generator():
    import subprocess

    gen = FIRSTRUN_MAP.with_name("make_firstrun_line.py")
    r = subprocess.run([sys.executable, str(gen), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("place", ["line_3m", "line_3_5m"])
def test_firstrun_line_slow_mission_on_fake_duckd(place):
    """首跑建議的跑法（--pose 0,0,0、--speed 0.06、--turn-rate 0.29、--max-distance 4）在假 duckd 上走得到；
    路線是直線（不原地轉）。這只證明程式照設計走，量不到實機的里程誤差。"""
    from duck_nav.mapfile import load_map

    m = load_map(FIRSTRUN_MAP)
    start = Pose2D(0.0, 0.0, 0.0)
    r = Rig(m, start=start, speed=0.06, turn_rate=0.29, dr_max_distance_m=4.0)
    assert r.runner.begin(place, start)["status"] == "accepted"
    r.run(200)
    res = r.runner.result
    assert res.done and res.ok, (res.reason, res.cause)
    goal = m.places[place]
    assert math.hypot(r.true[0] - goal.x, r.true[1] - goal.y) < 0.2
    cmds = _runner_cmds(r, "drive-cmd")
    assert max(c["vx"] for c in cmds) <= 0.06 + 1e-9
    assert max(abs(c["yaw"]) for c in cmds) < 0.2  # 只有小修正，沒有原地轉
    # 完成事件帶相對起點的估計位移（實機量誤差時直接和捲尺比），沒有地圖座標
    done = [e for e in res.events if e.get("event") == "mission_done"][-1]["data"]
    tr = done["travel"]
    assert set(tr) == {"path_m", "forward_m", "left_m", "turn_deg", "distance_source"} and "x" not in done and "pose" not in done
    ds = tr["distance_source"]  # 履帶：距離來自鏈輪里程（假 duckd 的，mock），未校正 k 1.0
    assert ds["odom_k"] == 1.0 and ds["odom_k_calibrated"] is False and ds["odometry_s"] > 10 * ds["applied_s"]
    assert abs(tr["forward_m"] - goal.x) < 0.13 and abs(tr["left_m"]) < 0.05 and abs(tr["turn_deg"]) < 5
    assert tr["path_m"] >= tr["forward_m"] - 1e-6


# ---------------------------------------------------------------- 時間起點（2026-12-20 Pi 首跑 timeout）


@pytest.mark.parametrize("t0", [0.0, 100.0, 800.0, 1e6])
def test_mission_works_whatever_the_clock_origin(home, t0):
    """執行器在第一拍之前就 go_to；任務的時間起點要用第一個 frame 的時間，不是導航器的初值 0。
    修之前：t0 = 800、1e6 時第一拍就 mission_failed（timeout、phase planning），一筆 drive-cmd 都沒送。"""
    r = Rig(home, t0=t0)
    assert r.runner.begin("hallway", START)["status"] == "accepted"
    r.run(120)
    res = r.runner.result
    assert res.done and res.ok, (res.reason, res.cause)
    assert r.nav.last_mission.started_t >= t0


def test_mission_timeout_still_counts_from_first_frame(home):
    """修正不能讓逾時失效：從第一個 frame 起算，超過 mission_timeout_s 照樣 timeout。"""
    r = Rig(home, t0=800.0, mission_timeout_s=5.0)
    r.runner.begin("hallway", START)
    r.run(30)
    res = r.runner.result
    assert res.done and not res.ok and res.reason == "timeout"
    t_fail = r.clock.t
    assert 800.0 + 1.5 + 5.0 <= t_fail <= 800.0 + 1.5 + 5.0 + 0.2  # warm 1.5 s 之後開始，約 5 s 後失敗
    assert len(_runner_cmds(r, "drive-cmd")) > 0  # 有走一段（不是一開始就失敗）


def test_second_mission_after_long_idle_without_frames(home):
    """常駐的呼叫端：兩個任務之間很久沒送 frame（時鐘跳 1000 s），新任務的時間起點仍要用下一個 frame 的時間，
    不能用很久以前最後一個 frame 的時間（否則閒置超過 mission_timeout_s 就一開始 timeout）。"""
    r = Rig(home)
    r.runner.begin("hallway", START)
    r.run(120)
    assert r.runner.result.ok
    r.clock.t += 1000.0  # 閒置：沒有任何 frame
    r.run_fake(1.5)
    end = home.places["hallway"]
    back = Pose2D(end.x, end.y, end.yaw if end.yaw is not None else 0.0)
    r.runner = NavRunner(r.nav, r.request, clock=r.clock)  # 同一個導航器（常駐），新的一趟
    r.sent.clear()
    assert r.runner.begin("living_room", back)["status"] == "accepted"
    r.run(120)
    res = r.runner.result
    assert res.done and res.ok, (res.reason, res.cause)
    assert r.nav.last_mission.started_t > r.clock.t - 120


# ---------------------------------------------------------------- 鏈輪里程交叉檢查（ADR-0028 §2.8）


class StuckRig(Rig):
    """從 `stuck_at`（假時鐘）起，履帶卡住（mock）：假 duckd 照樣說 applied 在走、鏈輪里程卻不動；
    「真實位置」也不再前進。`slow` 給比例：鏈輪只轉指令的這麼多（沒出力、吃力）。"""

    def __init__(self, home, stuck_at=None, slow=None, realistic=True, **kw):
        self.stuck_at, self.slow, self._frozen, self._d0 = stuck_at, slow, None, None
        self.realistic = realistic
        super().__init__(home, **kw)

    def _stuck(self):
        return self.stuck_at is not None and self.clock.t >= self.stuck_at

    def _advance(self, dt):
        if self._stuck() and self.slow is None:
            self.clock.t += dt
            self.fake.step(self.clock.t)
            return
        super()._advance(dt)

    def _fake_handle(self, req):
        rep = super()._fake_handle(req)
        if req.get("cmd") == "drive-status" and isinstance(rep, dict) and rep.get("ok") and self._stuck():
            od = rep.get("odometry") or {}
            if od.get("distance_m") is not None:
                if self._frozen is None:
                    self._frozen, self._d0 = od["distance_m"], od["distance_m"]
                if self.slow is None:
                    od["distance_m"] = self._frozen
                else:
                    od["distance_m"] = round(self._d0 + (od["distance_m"] - self._d0) * self.slow, 4)
            if self.slow is None and self.realistic:
                # 實機卡住的樣子：鏈輪、轉速回讀、有沒有在動，都來自同一組舵機，一起是 0／False
                rep.setdefault("measured", {})["moving"] = False
                drv = rep.get("drive") or {}
                drv["left_mps"] = drv["right_mps"] = 0.0
        return rep


def _fail_data(r):
    return [e for e in r.runner.result.events if e.get("event") == "mission_failed"][-1]


@pytest.mark.parametrize("realistic", [True, False])
def test_tracks_stuck_mid_mission_stops_with_drive_mismatch(realistic):
    """直線走到一半履帶卡住（鏈輪不轉、指令照送）：約 1 s 後任務失敗 blocked／drive_mismatch，車停下。
    修之前：導航照指令一直往前推算，最後以為到了（或碰到純里程上限）。"""
    from duck_nav.mapfile import load_map

    m = load_map(FIRSTRUN_MAP)
    start = Pose2D(0.0, 0.0, 0.0)
    # realistic：measured.moving=False、left/right_mps 0、里程不動（實機卡住的特徵；整合線審 #275 指出
    # 原本 stepping False 會讓檢查整個跳過，只剩約 12 s 的「沒起步」偵測）。False：只凍結里程。
    r = StuckRig(m, start=start, stuck_at=CLOCK_T0 + 1.5 + 15.0, realistic=realistic, speed=0.06, turn_rate=0.29,
                 dr_max_distance_m=4.0)
    r.runner.begin("line_3m", start)
    r.run(200)
    res = r.runner.result
    assert res.done and not res.ok and res.reason == "blocked", (res.reason, res.cause)
    ev = _fail_data(r)
    tr = ev["data"]["travel"]  # 停在半路：帶相對起點的估計位移
    assert 0.5 < tr["forward_m"] < 1.5
    # 完全卡住時 2 s 視窗的比例約 1 s 就掉到 0.6 以下，通常比「卡住 1 s」先觸發；哪個先都算
    assert ev["data"]["cause"] == "drive_mismatch" and ev["data"]["mode"] in ("stalled", "ratio")
    assert r.clock.t - r.stuck_at < 1.5  # 卡住後 1.5 s 內就停
    assert r.speeds() == 0.0 or r.fake.state != "ready"
    assert _runner_cmds(r, "drive-stop")


def test_tracks_underpowered_stops_on_ratio():
    """鏈輪只轉指令的一半（沒出力、吃力；mock）：不算卡住，但 2 s 視窗的比例超出 0.6～1.4，任務失敗。"""
    from duck_nav.mapfile import load_map

    m = load_map(FIRSTRUN_MAP)
    start = Pose2D(0.0, 0.0, 0.0)
    r = StuckRig(m, start=start, stuck_at=CLOCK_T0 + 1.5 + 15.0, slow=0.5, speed=0.06, turn_rate=0.29, dr_max_distance_m=4.0)
    r.runner.begin("line_3m", start)
    r.run(200)
    res = r.runner.result
    assert res.done and not res.ok and res.reason == "blocked", (res.reason, res.cause)
    d = _fail_data(r)["data"]
    assert d["cause"] == "drive_mismatch" and d["mode"] == "ratio" and 0.4 < d["ratio"] < 0.6
    assert r.clock.t - r.stuck_at < 3.5


@pytest.mark.parametrize("rig", [Rig, OldDuckdRig])
def test_normal_run_does_not_trip_drive_check(rig):
    """正常直線（有 odometry.t 的新版、沒有讀值時間的舊版 duckd）：不會誤判停車，照樣走到。"""
    from duck_nav.mapfile import load_map

    m = load_map(FIRSTRUN_MAP)
    start = Pose2D(0.0, 0.0, 0.0)
    r = rig(m, start=start, speed=0.06, turn_rate=0.29, dr_max_distance_m=4.0)
    r.runner.begin("line_3m", start)
    ratios = []
    nav = r.nav
    real = nav._drive_check

    def spy(frame):
        if frame.track_speed is not None and frame.applied_cmd and abs(frame.applied_cmd[0]) >= 0.05:
            ratios.append(frame.track_speed / abs(frame.applied_cmd[0]))
        return real(frame)

    nav._drive_check = spy
    r.run(200)
    res = r.runner.result
    assert res.done and res.ok, (res.reason, res.cause)
    assert ratios and 0.8 < sorted(ratios)[len(ratios) // 2] < 1.2  # 假 duckd 上鏈輪速率 ≈ 指令
    assert r.runner.frames.used["odom"] in (("odometry.t",) if rig is Rig else ("reply",))


def test_odometry_lost_mid_mission_stops():
    """任務中讀到過鏈輪里程、之後直行中讀不到（舵機讀失敗、age_s 太舊）超過 1 s：停（odometry_lost）。"""
    from duck_nav.mapfile import load_map

    class LostRig(Rig):
        def _fake_handle(self, req):
            rep = super()._fake_handle(req)
            if req.get("cmd") == "drive-status" and isinstance(rep, dict) and rep.get("ok") and self.clock.t >= CLOCK_T0 + 1.5 + 15.0:
                od = rep.get("odometry") or {}
                od["age_s"] = 5.0
            return rep

    m = load_map(FIRSTRUN_MAP)
    start = Pose2D(0.0, 0.0, 0.0)
    r = LostRig(m, start=start, speed=0.06, turn_rate=0.29, dr_max_distance_m=4.0)
    r.runner.begin("line_3m", start)
    r.run(200)
    res = r.runner.result
    assert res.done and not res.ok and res.reason == "blocked"
    assert _fail_data(r)["data"]["cause"] == "odometry_lost"


def test_no_odometry_at_all_skips_check(home):
    """完全沒有 odometry（雙足、很舊的 duckd）：不檢查，照原本的行為走到。"""

    class NoOdomRig(Rig):
        def _fake_handle(self, req):
            rep = super()._fake_handle(req)
            if req.get("cmd") == "drive-status" and isinstance(rep, dict):
                rep.pop("odometry", None)
            return rep

    r = NoOdomRig(home)
    r.runner.begin("hallway", START)
    r.run(120)
    assert r.runner.result.ok, (r.runner.result.reason, r.runner.result.cause)
    assert r.runner.frames.used["odom"] is None


def test_frame_builder_track_speed_sources():
    """FrameBuilder 的鏈輪速率：odometry.t／age_s／收到回覆的時間三種讀值時間；累計值只用增量；太舊給 None；
    off（扭力關著）不算。"""
    def st(d, t=None, age=None, state="ready"):
        od = {"distance_m": d}
        if t is not None:
            od["t"] = t
        if age is not None:
            od["age_s"] = age
        return {"ok": True, "state": state, "heading": {"ok": False}, "applied": {"vx": 0.06, "yaw": 0.0}, "odometry": od}

    fb = FrameBuilder()
    assert fb.build(st(12.0, t=100.0, age=0.0), 1.0).track_speed is None  # 第一筆：還沒有差
    assert fb.build(st(12.003, t=100.05, age=0.0), 1.05).track_speed == pytest.approx(0.06)  # 累計 12 m 不影響
    assert fb.used["odom"] == "odometry.t"
    assert fb.build(st(12.003, t=100.05, age=0.05), 1.10).track_speed == pytest.approx(0.06)  # 沒新讀值：沿用
    assert fb.build(st(12.003, t=100.05, age=0.9), 1.15).track_speed is None  # 太舊
    fb = FrameBuilder()
    fb.build(st(5.0), 2.0)
    assert fb.build(st(5.0045), 2.05).track_speed == pytest.approx(0.09)
    assert fb.used["odom"] == "reply"
    assert fb.build(st(5.0045, state="off"), 2.10).track_speed is None  # off：duckd 不讀鏈輪，不是故障


def test_drive_check_unit_modes():
    """`_drive_check` 直接餵 frame：settle 之前不判；卡住 1 s 判 stalled（視窗還沒滿）；轉彎、低速不比。"""
    from duck_nav.mapfile import load_map
    from duck_nav.types import SensorFrame

    nav = stage1_navigator(load_map(FIRSTRUN_MAP))
    nav._reset_drive_check(seen=True)

    def feed(t, ts, vx=0.06, yaw=0.0):
        nav.t = t
        return nav._drive_check(SensorFrame(t=t, dt=0.05, applied_cmd=(vx, 0.0, yaw), track_speed=ts))

    t = 0.0
    for _ in range(9):  # 0.45 s：還在 settle
        assert feed(t, 0.0) is None
        t += 0.05
    out = None
    while out is None and t < 5:
        out = feed(t, 0.0)
        t += 0.05
    assert out["mode"] == "stalled" and 1.0 <= out["stalled_s"] < 1.1 and t < 1.7
    nav._reset_drive_check(seen=True)
    for i in range(100):  # 原地轉、轉彎中：不比
        assert feed(i * 0.05, 0.0, vx=0.0, yaw=0.29) is None
        assert feed(i * 0.05, 0.0, vx=0.06, yaw=0.5) is None
    nav._reset_drive_check(seen=True)
    for i in range(100):  # 正常：比例 0.95～1.04（實機範圍）
        assert feed(i * 0.05, 0.06 * (0.95 if i % 2 else 1.04)) is None
    nav._reset_drive_check(seen=True)
    for i in range(100):  # 倒退（回充倒車）：兩邊都取絕對值，正常不誤判
        assert feed(i * 0.05, 0.06, vx=-0.06) is None
    nav._reset_drive_check(seen=True)
    out, t = None, 0.0
    while out is None and t < 5:  # 倒退卡住照樣抓
        out = feed(t, 0.0, vx=-0.06)
        t += 0.05
    assert out is not None and out["cause"] == "drive_mismatch"
    nav._reset_drive_check(seen=True)
    for i in range(100):  # 停著（off／停車中：applied 0、stepping False）：不檢查
        nav.t = i * 0.05
        assert nav._drive_check(SensorFrame(t=nav.t, dt=0.05, applied_cmd=(0.0, 0.0, 0.0), track_speed=0.0, stepping=False)) is None


def test_slow_walk_at_check_threshold_does_not_trip():
    """0.03 m/s（drive_check_min_vx 邊界）：duckd 的 distance_m 只到 1 mm，20 Hz 每拍增量約 1.5 mm，單筆速率會跳；
    「連續 1 s」與 2 s 視窗都不能因此誤停。"""
    from duck_nav.mapfile import load_map

    m = load_map(FIRSTRUN_MAP)
    start = Pose2D(0.0, 0.0, 0.0)
    r = Rig(m, start=start, speed=0.03, turn_rate=0.29, dr_max_distance_m=4.0)
    r.runner.begin("line_2m", start)
    r.run(200)
    res = r.runner.result
    assert res.done and res.ok, (res.reason, res.cause)
    assert r.runner.frames.used["odom"] == "odometry.t"


# ---------------------------------------------------------------- 距離主來源：鏈輪里程 × k（ADR-0028 §2.9）


class ScaledOdomRig(Rig):
    """假 duckd 的鏈輪里程多報 `scale` 倍（例如鏈輪半徑設定錯；mock）；車和 applied 照舊。"""

    def __init__(self, home, scale=1.0, **kw):
        self.scale, self._d0 = scale, None
        super().__init__(home, **kw)

    def _fake_handle(self, req):
        rep = super()._fake_handle(req)
        if req.get("cmd") == "drive-status" and isinstance(rep, dict) and rep.get("ok"):
            od = rep.get("odometry") or {}
            if od.get("distance_m") is not None:
                if self._d0 is None:
                    self._d0 = od["distance_m"]
                od["distance_m"] = round(self._d0 + (od["distance_m"] - self._d0) * self.scale, 4)
        return rep


def _line(rig, place="line_3m", **kw):
    from duck_nav.mapfile import load_map

    m = load_map(FIRSTRUN_MAP)
    start = Pose2D(0.0, 0.0, 0.0)
    r = rig(m, start=start, speed=0.06, turn_rate=0.29, dr_max_distance_m=4.0, **kw)
    r.runner.begin(place, start)
    r.run(200)
    return r, m.places[place]


def test_odometry_source_follows_wheels_not_command():
    """鏈輪里程多報 10%（mock）：導航用鏈輪 → 以為走得多、提早停，實際約 3.0 / 1.1 ≈ 2.73 m。
    這證明距離真的來自鏈輪里程（用 applied 的話不受影響，會停在 3.0 m 附近）。"""
    r, goal = _line(ScaledOdomRig, scale=1.10)
    assert r.runner.result.ok
    assert 2.55 < r.true[0] < 2.85


def test_odometry_scale_k_corrects_it():
    """同上，但給 k = 1/1.10（校正）：又回到 3.0 m 附近。"""
    r, goal = _line(ScaledOdomRig, scale=1.10, odom_scale=1 / 1.10, odom_scale_calibrated=True)
    assert r.runner.result.ok
    assert abs(r.true[0] - goal.x) < 0.15
    ds = [e for e in r.runner.result.events if e.get("event") == "mission_done"][-1]["data"]["travel"]["distance_source"]
    assert ds["odom_k_calibrated"] is True and abs(ds["odom_k"] - 1 / 1.10) < 1e-9


def test_odometry_source_can_be_turned_off():
    """odom_source 關掉＝舊行為（applied＋步態反應表）：鏈輪多報 10% 不影響，停在 3.0 m 附近。"""
    r, goal = _line(ScaledOdomRig, scale=1.10, odom_source=False)
    assert r.runner.result.ok
    assert abs(r.true[0] - goal.x) < 0.15


def test_fallback_to_applied_inflates_uncertainty():
    """任務中讀到過鏈輪里程、之後短暫讀不到（< drive_odom_lost_s，不觸發停車；原地轉或低速時）：
    退回 applied，速度雜訊放大 `odom_fallback_noise` 倍。直接比 Localizer 的成長量。"""
    from duck_nav.mapfile import load_map
    from duck_nav.types import SensorFrame

    def run(track, seen):
        nav = stage1_navigator(load_map(FIRSTRUN_MAP), drive_check=False)
        nav.loc.set_pose(Pose2D(0.0, 0.0, 0.0), 0.01, 0.01)
        nav._dc_seen = seen
        s0 = nav.loc.pos_sigma
        for i in range(100):
            nav.step(SensorFrame(t=i * 0.05, dt=0.05, applied_cmd=(0.06, 0.0, 0.0), gyro_z=0.0, track_speed=track))
        return nav.loc.pos_sigma - s0

    with_odom = run(0.06, True)
    fallback = run(None, True)
    never = run(None, False)  # 從沒讀到過（舊版 duckd）：舊行為，不放大
    assert fallback > 1.5 * never and abs(never - with_odom) < 0.25 * with_odom


def test_read_odom_cal(tmp_path):
    from duck_nav.runner import read_odom_cal

    assert read_odom_cal(None) == (1.0, False)
    f = tmp_path / "odom_cal.json"
    f.write_text('{"format": "duck-odom-cal", "format_version": 1, "k": 1.009, "surface": "wood"}', encoding="utf-8")
    assert read_odom_cal(f) == (1.009, True)
    for bad in ('{"format": "duck-odom-cal", "format_version": 1, "k": 1.5}', '{"format": "x", "format_version": 1, "k": 1.0}',
                '{"format": "duck-odom-cal", "format_version": 1, "k": true}', "[]"):
        f.write_text(bad, encoding="utf-8")
        with pytest.raises(ValueError):
            read_odom_cal(f)


# ---------------------------------------------------------------- 終點轉向：停下再檢查（ADR-0028 §2.10）
# 2026-12-20 合成 L 形實機：直走後左轉 90°，舊容差 0.20 rad 讓它停在約 79°（模擬也是 79°）。
# 這裡的「最小可轉速」「停下後滑轉」都是 mock（改假 duckd 的模擬陀螺儀），**實機的最小可轉角、滑轉量沒有資料（未實測）**。


def _lmap():
    """合成 L 形：firstrun 直線地圖加一個 1.5 m 處、朝左 90° 的轉角點（fixture，不是真實地圖）。"""
    import dataclasses

    from duck_nav.mapfile import load_map

    m = load_map(FIRSTRUN_MAP)
    m.places["corner"] = dataclasses.replace(m.places["line_1m"], id="corner", x=1.5, yaw=math.pi / 2)
    return m


def _turn_mock(r, min_rate=0.0, coast_s=0.0):
    """mock：車身轉速低於 `min_rate`（rad/s）就轉不動（靜摩擦）；轉速從非 0 掉到 0 時多滑 `coast_s` × 剛才的轉速。"""
    g = r.fake.gyro
    body, read = g.body_rate, g.read
    last = [0.0]

    def body_rate():
        w = body()
        return 0.0 if abs(w) < min_rate else w

    def rd(now):
        w = body_rate()
        if coast_s and w == 0.0 and last[0] != 0.0:
            g.true_yaw += last[0] * coast_s
            g.yaw += last[0] * coast_s
        last[0] = w
        return read(now)

    g.body_rate, g.read = body_rate, rd


def _corner(min_rate=0.0, coast_s=0.0, **kw):
    m, start = _lmap(), Pose2D(0.0, 0.0, 0.0)
    r = Rig(m, start=start, speed=0.06, turn_rate=0.29, dr_max_distance_m=4.0, **kw)
    _turn_mock(r, min_rate, coast_s)
    settles = []
    nav, orig = r.nav, r.nav._final_settle_step

    def settle():  # 記每次複查時的誤差（度），看有沒有來回擺
        if nav.t - nav._phase_t0 >= nav.cfg.final_yaw_settle_s:
            settles.append(math.degrees(math.remainder(nav.mission.goal_yaw - nav.loc.pose.yaw, math.tau)))
        return orig()

    nav._final_settle_step = settle
    r.runner.begin("corner", start)
    r.run(150)
    res = r.runner.result
    done = [e for e in res.events if e.get("event") == "mission_done"]
    true_deg = math.degrees(r.yaw0 + r.fake.gyro.true_yaw)
    return res, (done[-1]["data"] if done else None), true_deg, settles


def test_tracks_profile_final_yaw_settings_and_biped_unchanged():
    from duck_nav.chassis import load_chassis

    t = load_chassis("tracks_legless").nav_config()
    # 2026-12-20 使用者決定「0 度才算到位，補三次」；0° 做不到，用硬體做得到的最小值 0.5°
    assert (t.final_yaw_fix_tol, t.final_yaw_fixes, t.final_yaw_settle_s) == (0.0087, 3, 1.0)
    assert t.final_yaw_tol == 0.20  # 舊流程（回充到充電座前那一點、等門站位）的容差不動
    b = load_chassis("biped").nav_config()
    assert (b.final_yaw_tol, b.final_yaw_fixes) == (0.20, 0)  # 雙足照舊：轉到容差內就算到、不停下複查


def test_old_tolerance_reproduces_l_turn_stopping_short():
    """舊設定（0.20 rad、不複查）在假 duckd 上也停在約 79°，和實機一致。"""
    res, done, true_deg, settles = _corner(final_yaw_tol=0.20, final_yaw_fixes=0)
    assert res.ok and "final_yaw" not in done
    assert 77.0 < true_deg < 81.0 and not settles


@pytest.mark.parametrize("min_rate", [0.0, 0.12, 0.25])
def test_l_turn_reaches_90_within_half_degree(min_rate):
    """新設定：左轉 90° 停在 0.5° 內，回報 final_yaw.ok。`min_rate`：低速轉不動（mock）也照樣轉到。"""
    res, done, true_deg, settles = _corner(min_rate=min_rate)
    assert res.ok, (res.reason, res.cause)
    fy = done["final_yaw"]
    assert fy["ok"] is True and fy["stop"] == "within_tol" and abs(fy["err_deg"]) < 0.5
    assert abs(true_deg - 90.0) < 0.6  # 「真實」航向（mock 積分）
    assert abs(done["travel"]["turn_deg"] - 90.0) < 0.6


@pytest.mark.parametrize("coast_s", [0.1, 0.3, 1.0, 3.0])
def test_l_turn_with_coast_does_not_swing_back_and_forth(coast_s):
    """停下後還會滑轉（mock，到預設的 30 倍）：第一次滑過頭後學到實際滑轉，補轉照誤差放慢，補一次就進 0.5°，不來回擺。"""
    res, done, true_deg, settles = _corner(coast_s=coast_s)
    assert res.ok
    fy = done["final_yaw"]
    assert fy["ok"] is True and fy["fixes"] <= 1, settles
    assert abs(true_deg - 90.0) < 0.6
    signs = [math.copysign(1, e) for e in settles if abs(e) >= 0.5]
    assert sum(a != b for a, b in zip(signs, signs[1:])) == 0  # 沒有「左過頭 → 右過頭」的擺盪


def test_l_turn_reports_real_error_when_it_cannot_fine_tune():
    """滑轉大到用最低補轉速轉一次也會超過容差（最小可轉角 > 誤差＋容差）：不補、不擺，照樣 mission_done（位置到了），
    但 final_yaw.ok 是 false、帶真實的最後誤差與原因。"""
    res, done, true_deg, settles = _corner(coast_s=6.0)
    assert res.ok and res.reason is None
    fy = done["final_yaw"]
    assert fy["ok"] is False and fy["stop"] == "min_turn" and abs(fy["err_deg"]) >= 0.5
    assert abs(fy["err_deg"] - (90.0 - true_deg)) < 0.6  # 回報的是陀螺儀量到的誤差，接近「真實」誤差（mock）
    assert fy["fixes"] <= 1


def test_l_turn_reports_max_fixes_when_fixes_run_out():
    """低速轉不動＋停下滑很多（mock 的極端組合：補轉要衝過靜摩擦，一衝就滑過頭）：補滿 3 次就停，
    一樣 mission_done，final_yaw.ok false、stop max_fixes、帶真實的最後誤差。"""
    res, done, true_deg, settles = _corner(coast_s=3.0, min_rate=0.12)
    assert res.ok
    fy = done["final_yaw"]
    assert fy["ok"] is False and fy["stop"] == "max_fixes" and fy["fixes"] == 3 and len(settles) == 4
    assert abs(fy["err_deg"] - (90.0 - true_deg)) < 0.6


# ---------------------------------------------------------------- 航向對照（診斷用）


@pytest.mark.parametrize("how", ["done", "preempted"])
def test_yaw_check_records_start_and_end_for_done_and_failed(how):
    """執行器記下第一個 frame 與任務結束那一拍的 duckd heading.yaw_deg 和導航自己的偏航（診斷 L 形實機 0.9° 差，
    原因未知）。完成、被搶車取消都要有 end。假 duckd（mock）上兩者的轉角應該一致。"""
    from duck_nav.runner import yaw_check_delta

    m, start = _lmap(), Pose2D(0.0, 0.0, 0.0)
    r = Rig(m, start=start, speed=0.06, turn_rate=0.29, dr_max_distance_m=4.0)
    r.runner.begin("corner", start)
    if how == "done":
        r.run(150)
        assert r.runner.result.ok
    else:
        r.run(30.0)
        _operator(r)
        r.run(2.0)
        assert r.runner.result.cause == "operator_preempted"
    yc = r.runner.result.yaw_check
    assert set(yc) == {"start", "end"}
    for k in ("start", "end"):
        assert set(yc[k]) == {"duckd_yaw_deg", "duckd_t", "runner_t", "nav_yaw_deg"}
        assert yc[k]["duckd_t"] is not None
    assert yc["end"]["runner_t"] > yc["start"]["runner_t"]
    d = yaw_check_delta(yc)
    assert abs(d["diff_deg"]) < 1.0  # 假 duckd：導航的偏航就是積 duckd 的 heading，起訖轉角一致
    if how == "done":
        assert abs(d["nav_turn_deg"] - 90.0) < 0.6
