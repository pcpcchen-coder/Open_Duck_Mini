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
from duck_nav.geometry import Pose2D, to_body, to_map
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

    def __init__(self, rig, boxes=(), period=0.1, latency=0.06, with_seen=True, hole_boxes=()):
        self.rig, self.boxes, self.period, self.latency = rig, list(boxes), period, latency
        #: 平的、沒視差的區域（素色地墊、陰影；mock）：邊上給 hole 點，不擋視線、不算看過的地面
        self.hole_boxes = list(hole_boxes)
        self.with_seen = with_seen  # False：舊版感知，不給 seen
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
        src = {}
        for x0, y0, x1, y1 in self.boxes + self.hole_boxes:
            kind = "hole" if (x0, y0, x1, y1) in self.hole_boxes and (x0, y0, x1, y1) not in self.boxes else "bump"
            nx, ny = max(2, math.ceil((x1 - x0) / 0.03)), max(2, math.ceil((y1 - y0) / 0.03))  # 每 3 cm 一點
            for px, py in ([(x0 + (x1 - x0) * i / nx, y) for i in range(nx + 1) for y in (y0, y1)]
                           + [(x, y0 + (y1 - y0) * i / ny) for i in range(ny + 1) for x in (x0, x1)]):
                if True:
                    bx, by = to_body(pose, px, py)
                    hw = min(0.40, 0.24 + (bx - 0.37) * 0.16 / 0.4)
                    if 0.37 <= bx <= 1.43 and abs(by) <= hw and not self._occluded(pose, bx, by):
                        q = (round(bx, 3), round(by, 3))
                        pts.append(q)
                        if src.get(q) != "bump":
                            src[q] = kind
        corr = sorted(p for p in pts if abs(p[1]) <= 0.16)
        rest = sorted(p for p in pts if abs(p[1]) > 0.16)
        keep = sorted((corr + rest)[:64])
        x_max = corr[0][0] if corr else 1.43
        dropped = sorted(set(pts) - set(keep))
        seen = self._seen(pose, dropped[0][0] if dropped else None) if self.with_seen else None
        return {**base, "valid": True, "reason": "ok", "points": [list(p) for p in keep], "point_src": [src[p] for p in keep],
                "coverage": {"x_min": 0.37, "x_max": max(0.37, x_max), "half_w": 0.16}, "seen": seen}

    def _occluded(self, pose, bx, by):
        """箱子邊上這一點被箱子自己（或別的箱子）擋住：從鏡頭看過去，到它之前就先穿過箱子（只看得到朝向鏡頭的那一面）。"""
        d = math.hypot(bx, by)
        k = max(0.0, (d - 0.02) / d)  # 往鏡頭拉 2 cm，避開點本身所在的邊
        return self._blocked(pose, bx * k, by * k)

    def _blocked(self, pose, bx, by):
        """地面這一點看不到：在箱子裡，或從鏡頭（機身原點）看過去被箱子擋住。"""
        n = max(1, int(math.hypot(bx, by) / 0.02))
        for i in range(1, n + 1):
            mx, my = to_map(pose, bx * i / n, by * i / n)
            if any(x0 <= mx <= x1 and y0 <= my <= y1 for x0, y0, x1, y1 in self.boxes):
                return True
        return False

    def _in_hole(self, pose, bx, by):
        mx, my = to_map(pose, bx, by)
        return any(x0 <= mx <= x1 and y0 <= my <= y1 for x0, y0, x1, y1 in self.hole_boxes)

    def _seen(self, pose, cut_x):
        """§8.2 的 seen：每 5 cm 一列，從中線往兩側連續看到地面的範圍；中線看不到就不給那一列；截斷時只留到第一個被丟掉的點之前。"""
        out = []
        x = 0.35
        while x < 1.40 - 1e-9:
            xc = x + 0.025
            hw = min(0.40, 0.24 + (xc - 0.37) * 0.16 / 0.4)
            if xc >= 0.37 and (cut_x is None or x + 0.05 <= cut_x) and not self._blocked(pose, xc, 0.0) and not self._in_hole(pose, xc, 0.0):
                side = []
                for sgn in (-1, 1):
                    y = 0.0
                    while (abs(y) + 0.02 <= hw + 1e-9 and not self._blocked(pose, xc, y + sgn * 0.02)
                           and not self._in_hole(pose, xc, y + sgn * 0.02)):
                        y += sgn * 0.02
                    side.append(round(y, 3))
                out.append([round(x, 3), side[0], side[1]])
            x += 0.05
        return out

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


def test_undock_blocked_keeps_waiting_and_never_counts_as_undocked(home):
    """離座被擋：停著等，不繞；**被擋的時間不算進離座的 15 s**（2026-12-24 改：以前 15 s 一到就照「已出座」進規劃，
    人可能還在扶手之間，ADR-0032 §2.4.1）。連續被擋 20 s（ADR-0029 §8.6 暫定）以 blocked 失敗，一直沒進規劃。"""
    nav = _undocking_nav(home)
    t, evs = 10.0, []
    for _ in range(int(25 / 0.05)):
        t += 0.05
        out = nav.step(_frame(t, _cam(t, [(0.20, 0.0)])))
        evs += out.events
        if nav.mission is None:
            break
        assert nav.mission.phase == "undocking" and out.vx == 0.0
    assert nav.mission is None and not [e for e in evs if e["event"] == "undocked"]
    ev = [e for e in evs if e["event"] == "mission_failed"][-1]
    assert ev["reason"] == "blocked" and ev["data"]["cause"] == "front_obstacle" and ev["data"]["detail"] == "undocking"


def test_undock_timeout_without_reaching_distance_fails_and_never_plans(home):
    """往前開了 15 s（沒被擋）還沒開滿 0.55 m（鏈輪不轉：卡住）：任務失敗 `undock_failed`＋`undock_timeout`，
    不發 undocked、從沒進規劃（人可能還在扶手之間，不能原地轉；2026-12-24 整合線定）。
    原因不用 dock_failed：Nous 會說成「沒有接上充電座」。限制：打滑而鏈輪照轉時里程照樣走滿，這裡抓不到。"""
    nav = _undocking_nav(home)
    pose0 = nav.loc.pose
    t, evs, phases = 10.0, [], set()
    for _ in range(int(20 / 0.05)):
        t += 0.05
        out = nav.step(_frame(t, _cam(t)))
        evs += out.events
        if nav.mission is None:
            break
        phases.add(nav.mission.phase)
        nav.loc.set_pose(pose0, 0.02, 0.02)  # 鏈輪不轉：推算位置一直沒動
    assert phases == {"undocking"} and not [e for e in evs if e["event"] == "undocked"]
    ev = [e for e in evs if e["event"] == "mission_failed"][-1]
    assert ev["reason"] == "undock_failed" and ev["data"]["detail"] == "undock_timeout"
    assert 15.0 <= t - 10.0 <= 15.5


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


# ---------------------------------------------------------------- 繞路時障礙往後看不到的部分（ADR-0029 §8.7，2026-12-21）
DEEP_BOX = (BOX[0], BOX[1], BOX[2], BOX[1] + 0.40)  # 0.2 × 0.4 m：鏡頭只看得到朝向它的那一面，看不出有多深


def _deep_run(home, shadow=True, with_seen=True, box=DEEP_BOX):
    r, cam = _front_rig(home, [box])
    r.nav.cfg.front_shadow_replan = shadow
    cam.with_seen = with_seen
    r.runner.begin("hallway", cam.pose())
    clear = []
    r.run(250, after_tick=lambda i: clear.append(rect_dist(r.true, box)))
    return r, clear


def test_deep_box_goes_around_when_hidden_back_is_treated_as_obstacle(home):
    """深箱子（mock，假鏡頭照實只看得到正面）：障礙後方 0.30 m 沒看到地面的部分當成延伸，一次就繞過去，車身不擦到。"""
    r, clear = _deep_run(home)
    res = r.runner.result
    assert res.ok, (res.reason, res.cause)
    assert r.nav.last_mission.replans == 1
    assert min(clear) > 0.135, min(clear)


def test_deep_box_without_hidden_back_keeps_hitting_its_back(home):
    """對照：不延伸時以為箱子很薄，繞過去又被它的後半段擋住，三次都失敗（合成地圖、mock）。"""
    r, _ = _deep_run(home, shadow=False)
    res = r.runner.result
    assert not res.ok and res.cause == "front_obstacle" and r.nav.last_mission.replans >= 3


def test_old_perception_without_seen_does_not_extend(home):
    """感知沒給 seen（舊版）：不延伸（§8.2：沒給時只信 coverage）。"""
    r, cam = _front_rig(home, [BOX])
    cam.with_seen = False
    r.runner.begin("hallway", cam.pose())
    marked = []
    orig = r.nav._near_to_costmap

    def wrapped():
        orig()
        marked.append(len(r.nav.cm.unknown))

    r.nav._near_to_costmap = wrapped
    r.run(200)
    assert marked and all(n == 0 for n in marked)
    assert r.runner.result.ok


def test_hidden_behind_marks_shadow_but_not_seen_floor(home):
    """一個點正前方 1 m：後方 0.30 m 內沒看過的格子標出來；記過是地面的不標；車身附近不標。"""
    nav = stage1_navigator(home, front_vision=True)
    pose = Pose2D(1.6, 1.5, math.pi / 2)
    nav.loc.set_pose(pose, 0.02, 0.05)
    obs = F.parse_message({"v": 1, "type": "front_obstacles", "seq": 1, "t_capture": 0.0, "frame": "base", "valid": True,
                           "reason": "ok", "points": [[1.0, 0.0]], "point_src": ["bump"],
                           "coverage": {"x_min": 0.37, "x_max": 1.0, "half_w": 0.16},
                           "seen": [[1.10, -0.1, 0.1]], "head": None, "mock": True})
    nav._near.observe(obs, pose, 0.0)
    nav._seen.observe(obs, pose, 0.0, nav.cm.grid)
    cells = nav._hidden_behind()
    g = nav.cm.grid
    assert g.cell(1.6, 2.5 + 0.20) in cells  # 點後方 0.20 m：沒看過
    assert g.cell(1.6, 2.5 + 0.125) not in cells  # 後方 0.10～0.15 m 那一列記過是地面（seen 1.10～1.15）
    assert g.cell(1.6, 2.5 + 0.45) not in cells  # 超過 0.30 m 不標
    assert all(math.hypot(*(lambda r, c: (g.origin[0] + (c + 0.5) * g.resolution - pose.x,
                                           g.origin[1] + (r + 0.5) * g.resolution - pose.y))(*rc)) > 0.25 for rc in cells)


def test_seen_layer_marks_floor_and_points_are_not_floor(home):
    g = stage1_navigator(home).cm.grid
    layer = F.SeenLayer()
    pose = Pose2D(1.6, 1.5, 0.0)
    obs = F.parse_message({"v": 1, "type": "front_obstacles", "seq": 1, "t_capture": 0.0, "frame": "base", "valid": True,
                           "reason": "ok", "points": [[0.62, 0.0]], "point_src": ["bump"],
                           "coverage": {"x_min": 0.37, "x_max": 0.62, "half_w": 0.16},
                           "seen": [[0.40, -0.2, 0.2], [0.60, -0.1, 0.1]], "head": None, "mock": True})
    new = layer.observe(obs, pose, 0.0, g)
    assert g.cell(2.025, 1.5) in layer and g.cell(2.025, 1.68) in layer
    assert g.cell(2.22, 1.5) not in layer  # 障礙點所在的格子不算地面
    assert new and all(k in layer for k in new)
    layer.prune(100.0, pose)  # 90 s 過期
    assert not layer.free


def test_costmap_unknown_only_inflates_half_width_and_expires(home):
    cm = stage1_navigator(home).cm
    g = cm.grid
    rc = g.cell(1.6, 1.5)
    cm.unknown[rc] = 10.0
    cm._rebuild()
    assert cm.blocked_xy(1.6 + 0.10, 1.5)  # 機身半寬 0.14 m 內
    assert not cm.blocked_xy(1.6 + 0.22, 1.5)  # 動態障礙才膨脹 0.28 m；這裡只有半寬
    cm.clear_unknown([rc])
    assert not cm.blocked_xy(1.6, 1.5)
    cm.unknown[rc] = 10.0
    cm._rebuild()
    cm.expire(11.0)
    assert not cm.unknown and not cm.blocked_xy(1.6, 1.5)


# ---------------------------------------------------------------- 洞點（point_src: hole）繞路時的膨脹（ADR-0029 §8.2，2026-12-21）
MAT = BOX  # 0.2 × 0.2 m 的素色地墊（mock）：平的、沒視差，只給 hole 點，不擋視線


def test_hole_points_from_fake_camera(home):
    """假鏡頭的地墊（mock）只給 hole 點，而且地墊上不算看過的地面。"""
    r, cam = _front_rig(home, [])
    cx, cy = to_map(cam.pose(), 0.65, 0.0)
    cam.hole_boxes = [(cx - 0.08, cy - 0.08, cx + 0.08, cy + 0.08)]
    m = cam.message(0.0)
    assert m["points"] and set(m["point_src"]) == {"hole"}
    assert len(m["point_src"]) == len(m["points"])
    rows = [x for x, _, _ in m["seen"]]
    assert not [x for x in rows if 0.57 <= x + 0.025 <= 0.73]  # 中線落在地墊上的列不給（沒看到地面）
    assert any(x + 0.025 > 0.73 for x in rows)  # 地墊是平的、不擋視線：後面的地面看得到


def test_mat_of_holes_goes_around_with_same_inflation_as_bump(home):
    """洞點和 bump 用同一個膨脹（0.28 m）繞過去（mock）。

    試過把洞點膨脹放小（0.16～0.24 m）：停止區（半寬 0.16 m）對洞點照樣停車（§8.2「停車兩種都算」），
    放小後新路線擦著停止區過去，又被同一塊地墊擋下，繞三次失敗。所以不放小（合成地圖模擬，2026-12-21）。"""
    r, cam = _front_rig(home, [])
    cam.hole_boxes = [MAT]
    r.runner.begin("hallway", cam.pose())
    clear = []
    srcs = set()

    def watch(i):
        clear.append(rect_dist(r.true, MAT))
        srcs.update(p.src for p in r.nav._near.pts.values())

    r.run(250, after_tick=watch)
    res = r.runner.result
    assert res.ok, (res.reason, res.cause)
    assert srcs == {"hole"}  # 近車圖層記的都是洞點
    assert r.nav.last_mission.replans == 1
    assert min(clear) > 0.135
