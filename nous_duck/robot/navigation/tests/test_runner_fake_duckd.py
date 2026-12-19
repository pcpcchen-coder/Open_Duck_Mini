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


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class Rig:
    """假 duckd＋執行器，時間由測試推進；同時積出車的「真實位置」（mock）。"""

    def __init__(self, home, start=START, warm=1.5, **nav_kw):
        self.clock = Clock()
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


def test_goes_to_hallway_through_door_and_stops(home):
    r = Rig(home)
    assert r.runner.begin("hallway", START)["status"] == "accepted"
    r.run(120)
    res = r.runner.result
    assert res.done and res.ok, (res.reason, res.cause)
    goal = home.places["hallway"]
    # 導航自己估的位置到了；「真實位置」（mock 積分）也在 0.3 m 內
    assert math.hypot(r.true[0] - goal.x, r.true[1] - goal.y) < 0.3
    assert r.sent[-1]["cmd"] == "drive-stop"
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
    r = Rig(home)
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

class RealishRig(Rig):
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
        rep = self.fake.handle(req)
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


class OldDuckdRig(Rig):
    """把 #255 之後才有的欄位拿掉，模擬舊版 duckd（mock）。"""

    def request(self, req):
        rep = super().request(req)
        if rep and req.get("cmd") == "drive-status" and rep.get("ok"):
            rep.pop("measured", None)
            rep.pop("yaw_requested", None)
            (rep.get("heading") or {}).pop("t", None)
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
        assert ("heading.t", "measured") in seen
    else:
        assert seen <= {("age_s", "drive.stopped"), (None, None), ("age_s", None), (None, "drive.stopped")}
        assert ("age_s", "drive.stopped") in seen
