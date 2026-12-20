"""前方鏡頭的接收與導航反應（ADR-0029 §2.5、§4.2、§8）。

全部是 fixture／mock：合成地圖、假 duckd（裡面跑真的 track_core）、假鏡頭（照「真實位置」和一個假箱子幾何算出
`front_obstacles` 封包，**不是**真的雙目偵測）。真的鏡頭服務（D 線 PR 3）還沒有。
"""

import json
import math
import socket
import sys
from pathlib import Path

import pytest

from duck_nav import front as F
from duck_nav.geometry import Pose2D, to_body
from duck_nav.runner import stage1_navigator

from test_runner_fake_duckd import Rig

SAMPLE = {  # ADR-0029 §8.2 的範例（mock）
    "v": 1, "type": "front_obstacles", "seq": 1234, "t_capture": 81234.512, "valid": True, "reason": "ok", "frame": "base",
    "points": [[0.42, 0.03], [0.43, -0.01]], "coverage": {"x_min": 0.37, "x_max": 0.42, "half_w": 0.16},
    "seen": [[0.35, -0.26, 0.24], [0.4, -0.28, 0.26]], "point_src": ["bump", "hole"],
    "head": {"pitch_deg": -38.2, "yaw_deg": 0.1, "at_pose": True, "owner": "nav_look", "blocked": None}, "mock": True,
}


# ------------------------------------------------------------------ 格式


def test_parse_sample_and_defaults():
    o = F.parse_message(SAMPLE)
    assert o.valid and o.points == ((0.42, 0.03), (0.43, -0.01)) and o.src == ("bump", "hole")
    assert o.coverage == {"x_min": 0.37, "x_max": 0.42, "half_w": 0.16} and o.seen[1] == (0.4, -0.28, 0.26) and o.mock
    bare = {k: v for k, v in SAMPLE.items() if k not in ("seen", "point_src")}
    o = F.parse_message(bare)
    assert o.src == ("bump", "bump") and o.seen is None  # 沒給 point_src：全當 bump（偏保守）


@pytest.mark.parametrize("bad", [
    {"v": 2}, {"type": "x"}, {"frame": "map"}, {"seq": 1.5}, {"seq": True}, {"t_capture": float("nan")}, {"valid": 1},
    {"points": [[0.4]]}, {"points": [[0.4, "a"]]}, {"point_src": ["bump"]}, {"point_src": ["bump", "rock"]},
    {"coverage": {"x_min": 0.3}}, {"seen": [[0.4, 0.1, 0.2]]}, {"seen": [[0.5, -0.1, 0.1], [0.4, -0.1, 0.1]]},
    {"head": "up"},
])
def test_parse_rejects_bad(bad):
    assert F.parse_message({**SAMPLE, **bad}) is None


def test_invalid_frame_carries_no_points():
    o = F.parse_message({**SAMPLE, "valid": False, "reason": "too_dark", "points": [], "point_src": [], "coverage": None, "seen": None})
    assert not o.valid and o.reason == "too_dark" and o.points == () and o.coverage is None and o.seen is None


def test_same_samples_as_perception_check_message():
    """和 D 線的 `check_message` 對同一份樣本：導航收的，感知那邊也認可（感知的套件要 numpy；沒有就跳過）。"""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "perception"))
    try:
        fo = pytest.importorskip("duck_perception.front_obstacles")
    finally:
        sys.path.pop(0)
    assert fo.check_message(SAMPLE) is None
    bare = {k: v for k, v in SAMPLE.items() if k not in ("seen", "point_src")}
    assert fo.check_message(bare) is None
    inv = {**SAMPLE, "valid": False, "reason": "too_dark", "points": [], "point_src": [], "coverage": None, "seen": None}
    assert fo.check_message(inv) is None and F.parse_message(inv) is not None
    assert fo.check_message({**SAMPLE, "point_src": ["bump"]}) is not None and F.parse_message({**SAMPLE, "point_src": ["bump"]}) is None


# ------------------------------------------------------------------ 最新一包與過期


def _obs(seq, t, **kw):
    return F.parse_message({**SAMPLE, "seq": seq, "t_capture": t, **kw})


def test_latest_keeps_newest_and_expires():
    L = F.FrontLatest()
    L.offer(_obs(5, 10.0), 10.05)
    assert L.current(10.1).seq == 5
    L.offer(_obs(4, 9.9), 10.1)  # seq 倒退、拍攝也較舊：丟掉
    assert L.current(10.1).seq == 5 and L.rejected == 1
    L.offer(_obs(1, 10.2), 10.25)  # seq 倒退但拍攝較新（感知重啟）：照收
    assert L.current(10.3).seq == 1
    assert L.current(10.2 + 0.31) is None  # 拍攝超過 0.3 s
    L.offer(None, 10.3)
    assert L.rejected == 2


def test_latest_expires_when_nothing_new_arrives():
    L = F.FrontLatest()
    L.offer(_obs(1, 10.0), 10.0)
    assert L.current(10.29) is not None and L.current(10.31) is None


def test_udp_receiver_reads_all_packets_and_skips_garbage():
    rx = F.FrontReceiver(port=0)
    try:
        port = rx.sock.getsockname()[1]
        tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for seq in (3, 7, 5):
            tx.sendto(json.dumps({**SAMPLE, "seq": seq, "t_capture": 100.0 + seq / 100}, separators=(",", ":")).encode(), ("127.0.0.1", port))
        tx.sendto(b"not json", ("127.0.0.1", port))
        tx.sendto(b"\xff\xfe", ("127.0.0.1", port))
        tx.close()
        import time

        time.sleep(0.05)
        o = rx.poll(100.1)
        assert o is not None and o.seq == 7 and rx.received == 2 and rx.rejected == 3
        assert rx.poll(100.5) is None  # 過期
    finally:
        rx.close()


# ------------------------------------------------------------------ 近車圖層


def test_near_layer_remembers_clears_and_drops():
    pose = Pose2D(1.0, 1.0, 0.0)
    L = F.NearLayer()
    L.observe(_obs(1, 0.0, points=[[0.5, 0.0], [1.5, 0.0], [0.6, 0.3]], point_src=["bump", "bump", "hole"],
                   coverage={"x_min": 0.37, "x_max": 0.5, "half_w": 0.16}), pose, 0.0)
    assert len(L) == 2  # 1.5 m 外的不收
    # 往前走 0.3 m：記住的點跟著換算成機身座標
    pose2 = Pose2D(1.3, 1.0, 0.0)
    assert sorted(round(x, 2) for x, _ in L.body_points(pose2)) == [0.2, 0.3]
    # 只有 coverage 裡、valid 的新觀測可以清；盲區（x 0.2）不清
    L.observe(_obs(2, 1.0, points=[], point_src=[], coverage={"x_min": 0.25, "x_max": 1.4, "half_w": 0.16}), pose2, 1.0)
    assert [round(x, 2) for x, _ in L.body_points(pose2)] == [0.2, 0.3] or len(L) == 2
    L.observe(_obs(3, 2.0, points=[], point_src=[], coverage={"x_min": 0.15, "x_max": 1.4, "half_w": 0.16}), pose2, 2.0)
    assert len(L) == 1 and L.pts[next(iter(L.pts))].src == "hole"  # 中線的清掉，側邊 0.3 m 的留著（不在走廊）
    L.prune(95.0, pose2)  # 超過 90 s
    assert len(L) == 0
    L.observe(_obs(4, 0.0, points=[[0.5, 0.0]], point_src=["bump"]), pose, 0.0)
    L.prune(1.0, Pose2D(3.6, 1.0, 0.0))  # 離車超過 2 m
    assert len(L) == 0


# ------------------------------------------------------------------ 假鏡頭（mock）


class FakeCamera:
    """照 rig 的「真實位置」與地圖座標的箱子算 `front_obstacles`（mock，不是雙目偵測）。

    看得到：機身 x 0.37～1.43（低頭 35°：車頭前 0.26～1.32 m），半寬從 0.24 m（近）線性到 0.40 m；
    截斷照 §8.1：走廊點優先、照 x 排、64 點；coverage 截在最近的走廊點。"""

    def __init__(self, rig, boxes=(), period=0.1, latency=0.06):
        self.rig, self.boxes, self.period, self.latency = rig, list(boxes), period, latency
        self.latest = F.FrontLatest()
        self.last_cap = -1e9
        self.seq = 0
        self.mode = "ok"  # ok｜off（不送）｜或任一 reason（valid false）
        self.head = {"pitch_deg": -35.0, "yaw_deg": 0.0, "at_pose": True, "owner": "nav_look", "blocked": None}

    def pose(self):
        r = self.rig
        return Pose2D(r.true[0], r.true[1], r.yaw0 + r.fake.gyro.true_yaw)

    def message(self, t_cap):
        self.seq += 1
        base = {"v": 1, "type": "front_obstacles", "seq": self.seq, "t_capture": t_cap, "frame": "base", "head": self.head, "mock": True}
        if self.mode != "ok":
            return {**base, "valid": False, "reason": self.mode, "points": [], "point_src": [], "coverage": None, "seen": None}
        pose = self.pose()
        pts = []
        for x0, y0, x1, y1 in self.boxes:
            nx, ny = max(2, math.ceil((x1 - x0) / 0.03)), max(2, math.ceil((y1 - y0) / 0.03))  # 每 3 cm 一點
            for px, py in ([(x0 + (x1 - x0) * i / nx, y) for i in range(nx + 1) for y in (y0, y1)]
                           + [(x, y0 + (y1 - y0) * i / ny) for i in range(ny + 1) for x in (x0, x1)]):
                if True:
                    bx, by = to_body(pose, px, py)
                    hw = min(0.40, 0.24 + (bx - 0.37) * 0.16 / 0.4)
                    if 0.37 <= bx <= 1.43 and abs(by) <= hw:
                        pts.append((round(bx, 3), round(by, 3)))
        corr = sorted(p for p in pts if abs(p[1]) <= 0.16)
        rest = sorted(p for p in pts if abs(p[1]) > 0.16)
        keep = sorted((corr + rest)[:64])
        x_max = corr[0][0] if corr else 1.43
        return {**base, "valid": True, "reason": "ok", "points": [list(p) for p in keep], "point_src": ["bump"] * len(keep),
                "coverage": {"x_min": 0.37, "x_max": max(0.37, x_max), "half_w": 0.16}, "seen": None}

    def poll(self, now):
        if self.mode != "off" and now - self.last_cap >= self.period:
            self.last_cap = now
            self.latest.offer(F.parse_message(json.loads(json.dumps(self.message(now - self.latency)))), now)
        return self.latest.current(now)


def _front_rig(home, boxes=(), start=None):
    r = Rig(home, start=start or Pose2D(1.6, 1.5, math.radians(75)), front_vision=True)
    cam = FakeCamera(r, boxes)
    r.runner.front = cam
    return r, cam


def rect_dist(p, box):
    x0, y0, x1, y1 = box
    dx = max(x0 - p[0], 0.0, p[0] - x1)
    dy = max(y0 - p[1], 0.0, p[1] - y1)
    return math.hypot(dx, dy)


def _events(r, name):
    return [e for e in r.runner.result.events if e.get("event") == name]


# 起點 (1.6, 1.5) → 走廊的第一段往 (2.0, 3.0)；箱子放在這段中間
BOX = (1.76, 2.26, 1.96, 2.46)  # 0.2 × 0.2 m


def test_no_camera_mode_is_unchanged(home):
    """沒開鏡頭模式：和第一階段一樣（不看 frame.front），照樣走到。"""
    r = Rig(home, start=Pose2D(1.6, 1.5, math.radians(75)))
    assert not r.nav.cfg.front_vision and r.runner.front is None
    r.runner.begin("hallway", Pose2D(1.6, 1.5, math.radians(75)))
    r.run(150)
    assert r.runner.result.ok


def test_clear_path_with_camera_reaches(home):
    r, cam = _front_rig(home)
    r.runner.begin("hallway", cam.pose())
    r.run(150)
    assert r.runner.result.ok


def test_box_stops_waits_then_goes_around(home):
    """路中間一個箱子（mock）：停下（離箱子還有距離）→ 停滿 4 s → 近車圖層併進規劃 → 繞過去走到。"""
    r, cam = _front_rig(home, [BOX])
    r.runner.begin("hallway", cam.pose())
    stopped_at = {}

    clear = []

    def watch(i):
        clear.append(rect_dist(r.true, BOX))
        if "d" not in stopped_at and r.nav.mission is not None and r.nav._sz_acc > 0:
            p = cam.pose()
            # 停下時車頭（機身 x 0.104）到箱子最近一點的距離
            stopped_at["d"] = min(to_body(p, x, y)[0] for x in (BOX[0], BOX[2]) for y in (BOX[1], BOX[3])) - 0.104

    r.run(200, after_tick=watch)
    res = r.runner.result
    assert res.ok, (res.reason, res.cause, [e for e in res.events if e.get("event") == "mission_failed"])
    assert 0.03 < stopped_at["d"] < 0.30  # 停下時離箱子 3～30 cm（mock 幾何，不是實測）
    assert r.nav.last_mission.replans >= 1
    # 假箱子沒有實體（mock），檢查「真實」軌跡：車身中心離箱子一直保持在車身半寬（0.135 m）以外
    assert min(clear) > 0.135, min(clear)


def test_wall_of_boxes_fails_blocked_after_two_detours(home):
    """完全擋死：同一個障礙繞兩次都被擋，第 3 次就失敗（blocked＋front_obstacle）。"""
    wall = (0.6, 2.2, 3.4, 2.4)  # 整條橫的（mock）
    r, cam = _front_rig(home, [wall])
    r.runner.begin("hallway", cam.pose())
    r.run(240)
    fail = _events(r, "mission_failed")
    assert fail and fail[-1]["reason"] == "blocked" and fail[-1]["data"].get("cause") == "front_obstacle"


def test_camera_silent_stops_then_fails_after_10s(home):
    """鏡頭沒在送（過期）：不前進，想前進累積 10 s 就失敗（lost＋vision_unavailable＋stale）。"""
    r, cam = _front_rig(home)
    cam.mode = "off"
    r.runner.begin("hallway", cam.pose())
    start = list(r.true)
    r.run(30)
    fail = _events(r, "mission_failed")
    assert fail and fail[-1]["reason"] == "lost"
    d = fail[-1]["data"]
    assert d["cause"] == "vision_unavailable" and d["sensor_reason"] == "stale" and 10.0 <= d["duration_s"] < 11.0
    assert math.hypot(r.true[0] - start[0], r.true[1] - start[1]) < 0.02  # 沒往前走（mock）


def test_camera_dropout_mid_run_stops_and_resumes(home):
    """走到一半鏡頭看不清楚 3 s（too_dark）：停、不失敗；恢復之後繼續走到。"""
    r, cam = _front_rig(home)
    r.runner.begin("hallway", cam.pose())
    marks = {}

    def tick(i):
        t = i * 0.05
        if 15.0 <= t < 18.0:
            cam.mode = "too_dark"
            if t > 15.6:
                marks.setdefault("pos", list(r.true))
                marks["end"] = list(r.true)
        else:
            cam.mode = "ok"

    r.run(200, after_tick=tick)
    assert r.runner.result.ok
    moved = math.hypot(marks["end"][0] - marks["pos"][0], marks["end"][1] - marks["pos"][1])
    assert moved < 0.02  # 看不清楚的那 3 s 沒有前進（mock）


def test_head_parked_fails_immediately(home):
    r, cam = _front_rig(home)
    cam.mode = "head_pose"
    cam.head = {**cam.head, "at_pose": False, "owner": None, "blocked": "parked"}
    r.runner.begin("hallway", cam.pose())
    r.run(5)
    d = _events(r, "mission_failed")[-1]["data"]
    assert d["cause"] == "vision_unavailable" and d["sensor_reason"] == "head_pose" and d["blocked"] == "parked"


def test_head_borrowed_does_not_count_toward_10s(home):
    """頭被對話借走 15 s：不算進 10 s（另計 60 s）；還回來就繼續走到。"""
    r, cam = _front_rig(home)
    r.runner.begin("hallway", cam.pose())

    def tick(i):
        t = i * 0.05
        if 5.0 <= t < 20.0:
            cam.mode = "head_pose"
            cam.head = {**cam.head, "at_pose": False, "owner": "conversation"}
        else:
            cam.mode = "ok"
            cam.head = {**cam.head, "at_pose": True, "owner": "nav_look"}

    r.run(220, after_tick=tick)
    assert r.runner.result.ok


def test_strikes_reset_per_obstacle(home):
    """每個障礙分開算：離上次被擋的地方超過 1 m，次數歸零（直接測 navigator 的計數，不跑整趟）。"""
    nav = stage1_navigator(home, front_vision=True)
    nav.loc.set_pose(Pose2D(1.6, 1.5, 0.0), 0.02, 0.02)
    nav.go_to("hallway")
    m = nav.mission
    m.block_at, m.strikes = (0.0, 0.0), 2
    nav._replan("stop_zone")  # 離 (0,0) 超過 1 m：新的障礙
    assert m.strikes == 1 and m.block_at == (1.6, 1.5) and nav.mission is not None
    nav._replan("stop_zone")
    assert m.strikes == 2 and nav.mission is not None
    nav._replan("stop_zone")  # 同一個障礙第 3 次
    assert nav.mission is None and nav.last_mission.reason == "blocked"


def test_tapgo_run_with_camera_goes_around_box(home, tmp_path):
    """控制台的 `tapgo run` 也能開鏡頭模式（`front=`）：箱子（mock）→ 停、繞、到；result 照舊。"""
    from duck_nav import tapgo as T

    r, cam = _front_rig(home, [BOX])
    marks = T.duckd_marks(r.fake.handle({"cmd": "drive-status"}))
    T.write_pose(tmp_path, home.map_version, T.PoseState(cam.pose(), 0.02, 0.05, "home"), marks, None)
    out = []
    p = home.places["hallway"]
    code = T.run_mission(home, p.x, p.y, None, tmp_path, r.request, None, emit=out.append, clock=r.clock, sleep=r._advance, front=cam)
    assert code == 0 and out[-1]["ok"], out[-1]


def test_runner_cli_front_camera_flag_binds_and_reports(home, tmp_path, monkeypatch, capsys):
    """`runner go --front-camera`：埠被占用時不出發、照實說；沒給時印第一階段模式。"""
    from duck_nav import runner as R
    from conftest import MAP_PATH

    busy = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    busy.bind(("127.0.0.1", 0))
    monkeypatch.setattr(F, "PORT", busy.getsockname()[1])
    try:
        rc = R.main(["--map", str(MAP_PATH), "--pose", "1.6,1.5,0", "--state-dir", str(tmp_path), "--socket", str(tmp_path / "no.sock"),
                     "--front-camera", "go", "hallway"])
        err = capsys.readouterr().err
        assert rc == 1 and "收不了前方鏡頭的資料" in err
    finally:
        busy.close()


# ------------------------------------------------------------------ navigating 以外的階段（整合線 2026-12-21）


def _frame(t, obs, dt=0.05):
    from duck_nav.types import SensorFrame

    return SensorFrame(t=t, dt=dt, gyro_z=0.0, front=obs)


def _cam(t, points=(), valid=True, reason="ok"):
    pts = [list(p) for p in points]
    if not valid:
        return F.parse_message({**SAMPLE, "seq": int(t * 100), "t_capture": t, "valid": False, "reason": reason, "points": [],
                                "point_src": [], "coverage": None, "seen": None})
    return F.parse_message({**SAMPLE, "seq": int(t * 100), "t_capture": t, "points": pts, "point_src": ["bump"] * len(pts),
                            "coverage": {"x_min": 0.37, "x_max": 1.43, "half_w": 0.16}, "seen": None})


def _undocking_nav(home):
    nav = stage1_navigator(home, front_vision=True)
    nav.loc.set_pose(home.dock.pose, 0.02, 0.02)
    nav.on_dock = True
    nav.go_to("hallway")
    assert nav.mission.phase == "undocking"
    return nav


def test_undock_does_not_drive_forward_into_obstacle(home):
    """鏡頭模式下離座：前方停止區有東西 → 不前進（也不邊停邊轉）；拿走 → 往前離座。"""
    nav = _undocking_nav(home)
    t = 10.0
    out = nav.step(_frame(t, _cam(t, [(0.20, 0.0)])))
    assert nav.mission.phase == "undocking" and (out.vx, out.yaw_rate) == (0.0, 0.0)
    nav._near.clear()  # 盲區裡的記憶清掉（模擬「東西被拿走、近處重新看過」）
    t += 0.05
    out = nav.step(_frame(t, _cam(t)))
    assert out.vx > 0.0


def test_undock_blind_does_not_move_and_fails_after_10s(home):
    nav = _undocking_nav(home)
    t, out = 10.0, None
    for i in range(int(10.5 / 0.05)):
        t += 0.05
        out = nav.step(_frame(t, None))  # 鏡頭沒在送
        if nav.mission is None:
            break
        assert out.vx == 0.0
    # 離座有自己的 15 s 逾時；看不清楚連續 10 s 先到
    assert nav.mission is None and nav.last_mission.reason == "lost"


def test_undock_blocked_keeps_waiting_then_original_timeout(home):
    """離座被擋：停著等，不繞；離座原本的 15 s 逾時照舊先到（進入規劃，之後由 navigating 的規則接手）。"""
    nav = _undocking_nav(home)
    t = 10.0
    for _ in range(int(16 / 0.05)):
        t += 0.05
        out = nav.step(_frame(t, _cam(t, [(0.20, 0.0)])))
        if nav.mission is None or nav.mission.phase != "undocking":
            break
        assert out.vx == 0.0
    assert nav.mission is not None and nav.mission.phase in ("planning", "navigating")


def test_phase_block_fails_after_limit(home):
    """其他階段（這裡用退出充電座、面向外）連續被擋 20 s：blocked＋front_obstacle＋階段名。"""
    nav = stage1_navigator(home, front_vision=True)
    nav.loc.set_pose(home.dock.pose, 0.02, 0.02)
    nav.go_to("hallway")
    nav._set_phase("dock_retreat")
    t, evs = 10.0, []
    for _ in range(int(25 / 0.05)):
        t += 0.05
        evs += nav.step(_frame(t, _cam(t, [(0.20, 0.0)]))).events
        if nav.mission is None:
            break
    ev = [e for e in evs if e["event"] == "mission_failed"][-1]
    assert ev["reason"] == "blocked" and ev["data"]["cause"] == "front_obstacle" and ev["data"]["detail"] == "dock_retreat"


def test_dock_approach_ignores_the_dock_itself(home):
    """靠座時面向充電座：落在地圖上充電座結構裡的點不算障礙；別的地方的點照算。"""
    from duck_nav.geometry import Pose2D

    nav = stage1_navigator(home, front_vision=True)
    pose = Pose2D(0.30, 1.5, math.pi)  # 面向充電座（mock 位置，近到充電座在停止區裡）
    nav.loc.set_pose(pose, 0.02, 0.02)
    nav.go_to("hallway")
    dock_pt = to_body(pose, 0.05, 1.55)  # 靠背上
    assert 0.05 <= dock_pt[0] <= 0.30
    t = 10.0
    assert nav._front_ingest(_frame(t, _cam(t, [dock_pt])), ignore_dock=True) == (True, False)
    nav._near.clear()
    assert nav._front_ingest(_frame(t, _cam(t, [dock_pt])), ignore_dock=False) == (True, True)
    nav._near.clear()
    nav.loc.set_pose(Pose2D(2.0, 1.5, math.pi), 0.02, 0.02)  # 離充電座遠：前方的點照算
    assert nav._front_ingest(_frame(t, _cam(t, [(0.2, 0.0)])), ignore_dock=True) == (True, True)


def test_reversing_phase_records_not_covered_event(home):
    """倒退（倒退進座）時鏡頭看不到後面：記一筆 mission_progress `front_camera_not_covering`，只記一次。"""
    nav = stage1_navigator(home, front_vision=True)
    nav.loc.set_pose(Pose2D(0.9, 1.5, 0.0), 0.02, 0.02)
    nav.go_to("hallway")
    nav._set_phase("dock_back")
    t, evs = 10.0, []
    for _ in range(5):
        t += 0.05
        out = nav.step(_frame(t, _cam(t)))
        evs += out.events
    assert out.vx < 0.0  # 倒退不看鏡頭
    ev = [e for e in evs if e["event"] == "mission_progress" and (e.get("data") or {}).get("detail") == "front_camera_not_covering"]
    assert len(ev) == 1 and ev[0]["data"]["phase"] == "dock_back"
