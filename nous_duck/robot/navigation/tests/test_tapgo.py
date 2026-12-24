"""點地圖出發（ADR-0030）：出發前檢查、預估、位姿檔、任務鎖、命令列。合成地圖（fixture）＋假 duckd（mock）。"""

import io
import sys
import json
import math
import os
import stat
from pathlib import Path

import pytest

from duck_nav import tapgo as T
from duck_nav.geometry import Pose2D
from duck_nav.mapfile import parse_map

from conftest import MAP_PATH

LIVING = Pose2D(1.6, 1.5, 0.0)
HOME_ST = T.PoseState(LIVING, 0.02, 0.05, "home")


@pytest.fixture(scope="module")
def chk(home):
    return T.Checker(home)


def _status(dist=1.0, yaw=10.0, ok=True):
    return {"ok": ok, "odometry": {"distance_m": dist, "left_m": dist, "right_m": dist},
            "heading": {"ok": True, "yaw_deg": yaw}}


class Duckd:
    """只回 drive-status 的假 duckd（mock）；`down` 時連不上；`owner` 是 duckd 的開車擁有者。"""

    def __init__(self, dist=1.0, yaw=10.0):
        self.dist, self.yaw, self.down, self.owner = dist, yaw, False, None

    def __call__(self, req):
        assert req == {"cmd": "drive-status"}
        return None if self.down else {**_status(self.dist, self.yaw), "owner": self.owner}


# ------------------------------------------------------------------ 預估和假 duckd 整趟模擬一致（ADR-0030 §2.2）


@pytest.mark.parametrize("place,reach", [("hallway", True), ("brother_room", False), ("study_room", False)])
def test_prediction_agrees_with_fake_duckd_run(home, chk, place, reach):
    from test_runner_fake_duckd import Rig

    p = home.places[place]
    res = chk.check(HOME_ST, p.x, p.y)
    assert res["ok"] is reach
    if not reach:
        assert res["code"] == "too_far_uncertain" and res["reach_m"] < res["length_m"]
    r = Rig(home, start=LIVING, speed=T.DEFAULT_SPEED, turn_rate=T.DEFAULT_TURN_RATE, dr_max_distance_m=T.DEFAULT_MAX_DISTANCE)
    r.runner.begin(place, LIVING)
    r.run(400)
    assert r.runner.result.ok is reach
    if not reach:
        assert r.runner.result.cause == "dead_reckoning_limit"


def test_prediction_is_conservative_but_close(home, chk):
    """預估是停下來轉、再直走，比邊走邊修方向略保守：到得了的那趟，預估的終點不確定度不比模擬小。"""
    from test_runner_fake_duckd import Rig

    p = home.places["hallway"]
    res = chk.check(HOME_ST, p.x, p.y)
    r = Rig(home, start=LIVING, speed=T.DEFAULT_SPEED, turn_rate=T.DEFAULT_TURN_RATE, dr_max_distance_m=10.0)
    r.runner.begin("hallway", LIVING)
    r.run(400)
    assert r.runner.result.ok
    sim = r.nav.loc.pos_sigma
    assert sim <= res["predicted_sigma_m"] + 0.005
    assert res["predicted_sigma_m"] - sim < 0.05


def test_ok_result_has_path_and_numbers(home, chk):
    p = home.places["hallway"]
    res = chk.check(HOME_ST, p.x, p.y)
    assert res["ok"] and res["code"] is None and res["mock"] is True
    assert res["path"][0] == pytest.approx([LIVING.x, LIVING.y], abs=0.06)
    assert res["path"][-1] == pytest.approx([p.x, p.y], abs=0.06)
    assert 2.5 < res["length_m"] < 3.5
    assert res["predicted_sigma_m"] < 0.30 and res["reach_m"] is None
    assert res["predicted_time_s"] > res["length_m"] / T.DEFAULT_SPEED
    assert res["start"]["source"] == "home"


def test_goal_yaw_adds_turn_time(home, chk):
    p = home.places["hallway"]
    a = chk.check(HOME_ST, p.x, p.y)
    b = chk.check(HOME_ST, p.x, p.y, yaw=math.pi)
    assert b["predicted_time_s"] > a["predicted_time_s"]


# ------------------------------------------------------------------ 檢查的順序與原因（ADR-0030 §2.1）


def test_busy_and_pose_first(chk):
    assert chk.check(HOME_ST, 3.2, 3.5, busy=True)["code"] == "busy"
    r = chk.check(None, 3.2, 3.5, pose_why="moved")
    assert r["code"] == "pose_unknown" and r["pose_why"] == "moved" and "開過或搬過" in r["message"]
    assert chk.check(None, 3.2, 3.5, pose_why="duckd_unreachable")["code"] == "duckd_unreachable"


def test_spot_reasons(home, chk):
    assert chk.check(HOME_ST, -3.0, -3.0)["code"] == "outside_map"
    z = home.zones["stairs_hall_east"].rect
    assert chk.check(HOME_ST, (z[0] + z[2]) / 2, (z[1] + z[3]) / 2)["code"] == "forbidden"
    assert chk.check(HOME_ST, LIVING.x + 0.05, LIVING.y)["code"] == "already_here"


def test_not_standable_gives_suggestion_that_passes(home, chk):
    """貼著牆點下去：站不下，建議點在 0.30 m 內、所有檢查都通過。"""
    g = home.grid
    # 從客廳往 -y 找第一個占據格，點在它前面一點（還在膨脹範圍內）
    y = LIVING.y
    while not home.grid.occupied(LIVING.x, y):
        y -= g.resolution
    x0, y0 = LIVING.x, y + 0.10
    r = chk.check(HOME_ST, x0, y0)
    assert r["code"] == "not_standable"
    s = r["suggest"]
    assert s is not None and math.hypot(s[0] - x0, s[1] - y0) <= T.SUGGEST_RADIUS_M + 1e-6
    assert chk.check(HOME_ST, *s)["ok"]


def test_unknown_area_reason():
    doc = json.loads(MAP_PATH.read_text())
    doc["zones"].append({"id": "unknown_01", "kind": "no_go", "rect": [2.0, 2.0, 2.4, 2.4]})
    c = T.Checker(parse_map(doc))
    assert c.check(HOME_ST, 2.2, 2.2)["code"] == "unknown_area"


def test_no_path_when_route_closed_off(home):
    doc = json.loads(MAP_PATH.read_text())
    m = parse_map(doc)
    door = next(d for d in m.doors.values() if "brother_room" in d.between)
    cx, cy = door.center
    doc["zones"].append({"id": "blocked_door", "kind": "no_go", "rect": [cx - 0.05, cy - 0.05, cx + 0.05, cy + 0.05]})
    c = T.Checker(parse_map(doc))
    p = m.places["brother_bedside"]
    start = T.PoseState(Pose2D(3.2, 3.5, 0.0), 0.02, 0.05, "home")
    assert c.check(start, p.x, p.y)["code"] == "no_path"


def test_too_far_distance(home):
    c = T.Checker(home, max_distance=2.0)
    p = home.places["hallway"]
    r = c.check(HOME_ST, p.x, p.y)
    assert r["code"] == "too_far_distance" and "超過上限 2 m" in r["message"]


def test_bigger_start_uncertainty_reaches_less(home, chk):
    """在地圖上指定（0.10 m、5°）比在家（0.02 m、0.05 rad）走得短：走廊就到不了了。"""
    p = home.places["hallway"]
    user = T.PoseState(LIVING, T.SET_SIGMA_XY, T.SET_SIGMA_YAW, "user_set")
    r = chk.check(user, p.x, p.y)
    assert r["code"] == "too_far_uncertain" and 2.0 < r["reach_m"] < 3.0


# ------------------------------------------------------------------ 位姿檔（ADR-0030 §5）


def test_pose_roundtrip_and_permissions(tmp_path):
    d = tmp_path / "state"
    T.write_pose(d, "v1", T.PoseState(LIVING, 0.02, 0.05, "home"), T.duckd_marks(_status(5.0, 30.0)), "boot-a")
    assert stat.S_IMODE(os.stat(d).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(T.pose_path(d)).st_mode) == 0o600
    st, why = T.read_pose(d, "v1", T.duckd_marks(_status(5.0, 30.0)), "boot-a")
    assert why is None and st.source == "home" and st.pose.x == pytest.approx(LIVING.x)
    assert st.sigma_xy == pytest.approx(0.02) and st.sigma_yaw == pytest.approx(0.05)


@pytest.mark.parametrize("dist,yaw,boot,mv,why", [
    (5.0, 30.0, "boot-b", "v1", "rebooted"),
    (5.0, 30.0, "boot-a", "v2", "map_changed"),
    (0.3, 30.0, "boot-a", "v1", "duckd_restarted"),
    (5.2, 30.0, "boot-a", "v1", "moved"),
    (5.0, 34.0, "boot-a", "v1", "moved"),
    (5.0, 26.0, "boot-a", "v1", "moved"),
])
def test_pose_invalidated(tmp_path, dist, yaw, boot, mv, why):
    T.write_pose(tmp_path, "v1", T.PoseState(LIVING, 0.02, 0.05, "mission_end"), T.duckd_marks(_status(5.0, 30.0)), "boot-a")
    st, w = T.read_pose(tmp_path, mv, T.duckd_marks(_status(dist, yaw)), boot)
    assert st is None and w == why


@pytest.mark.parametrize("saved,now,why", [(0, 1, "heading_reset"), (None, 1, "heading_reset"), (1, 0, "heading_reset"),
                                           (1, 1, None), (None, 0, None), (0, None, None), (None, None, None)])
def test_pose_does_not_survive_a_gyro_reset(tmp_path, saved, now, why):
    """陀螺儀重新初始化（A 線 #363 的 `heading.epoch`）：`yaw_deg` 數字沒變也不能當成沒被轉過。舊版 duckd、舊位姿檔沒有這個欄位。"""
    def marks(epoch):
        s = _status(5.0, 30.0)
        if epoch is not None:
            s["heading"]["epoch"] = epoch
        return T.duckd_marks(s)

    T.write_pose(tmp_path, "v1", T.PoseState(LIVING, 0.02, 0.05, "mission_end", maybe_on_dock=True), marks(saved), "boot-a")
    st, w = T.read_pose(tmp_path, "v1", marks(now), "boot-a")
    assert w == why and (st is None) == (why is not None)


def test_small_drift_keeps_pose_and_inflates_sigma(tmp_path):
    """停車滑行、放鬆頭的晃動：位姿不動，不確定度加上變化量。"""
    T.write_pose(tmp_path, "v1", T.PoseState(LIVING, 0.10, 0.05, "mission_end"), T.duckd_marks(_status(5.0, 30.0)), None)
    st, w = T.read_pose(tmp_path, "v1", T.duckd_marks(_status(5.03, 31.0)), None)
    assert w is None and st.pose == pytest.approx(LIVING)
    assert st.sigma_xy == pytest.approx(0.13) and st.sigma_yaw == pytest.approx(0.05 + math.radians(1.0))


def test_pose_missing_or_broken(tmp_path):
    m = T.duckd_marks(_status())
    assert T.read_pose(tmp_path, "v1", m, None) == (None, "no_file")
    tmp_path.joinpath("pose.json").write_text("")
    assert T.read_pose(tmp_path, "v1", m, None) == (None, "unreadable")
    T.write_pose(tmp_path, "v1", HOME_ST, m, None)
    assert T.read_pose(tmp_path, "v1", {"distance_m": 1.0, "yaw_deg": None}, None) == (None, "no_heading")
    with pytest.raises(ValueError):
        T.write_pose(tmp_path, "v1", HOME_ST, {"distance_m": None, "yaw_deg": 1.0}, None)


# ------------------------------------------------------------------ 任務鎖（ADR-0030 §4.4）


def test_mission_lock(tmp_path):
    assert not T.mission_locked(tmp_path)
    with T.mission_lock(tmp_path):
        assert T.mission_locked(tmp_path)
        with pytest.raises(BlockingIOError):
            with T.mission_lock(tmp_path):
                pass
    assert not T.mission_locked(tmp_path)


# ------------------------------------------------------------------ 命令列


def _cli(argv, duckd, boot="boot-a", stdin=None):
    out = io.StringIO()
    code = T.main(argv, request=duckd, boot=boot, stdin=stdin, stdout=out)
    return code, [json.loads(line) for line in out.getvalue().splitlines()]


def test_cli_flow(tmp_path, home):
    duckd = Duckd()
    base = ["--map", str(MAP_PATH), "--state-dir", str(tmp_path)]
    p = home.places["hallway"]
    code, (r,) = _cli(["check", *base, "--at", f"{p.x},{p.y}"], duckd)
    assert code == 1 and r["code"] == "pose_unknown" and r["pose_why"] == "no_file"
    code, (r,) = _cli(["pose", "show", *base], duckd)
    assert code == 1 and r["code"] == "pose_unknown"
    # 合成地圖沒有 start 地點：「鴨子在家」照實失敗（真實地圖有，由鴨子的家覆蓋檔給）
    code, (r,) = _cli(["pose", "set-home", *base], duckd)
    assert code == 2 and r["error"]["code"] == "no_start"
    code, (r,) = _cli(["pose", "set", *base, "--at", f"{LIVING.x},{LIVING.y},0"], duckd)
    assert code == 0 and r["written"] and r["known"] and r["source"] == "user_set"
    assert r["sigma_xy"] == pytest.approx(T.SET_SIGMA_XY) and len(r["pose"]) == 3
    code, (r,) = _cli(["pose", "show", *base], duckd)
    assert code == 0 and r["known"] and r["source"] == "user_set" and r["message"] == "你在地圖上指定的" and r["mock"] is True
    # 在地圖上指定，到走廊就太遠；改成在家的不確定度就到得了
    code, (r,) = _cli(["check", *base, "--at", f"{p.x},{p.y}"], duckd)
    assert code == 1 and r["code"] == "too_far_uncertain"
    code, _ = _cli(["pose", "set", *base, "--at", f"{LIVING.x},{LIVING.y},0", "--sigma-xy", "0.02", "--sigma-yaw-deg", "2.8"], duckd)
    assert code == 0
    code, (r,) = _cli(["check", *base, "--at", f"{p.x},{p.y}"], duckd)
    assert code == 0 and r["ok"]
    # serve：一行一筆，帶 id；壞輸入不讓它結束
    stdin = io.StringIO(json.dumps({"at": [p.x, p.y], "id": 7}) + "\n" + "{bad\n" + json.dumps({"at": [-3, -3]}) + "\n")
    code, rs = _cli(["serve", *base], duckd, stdin=stdin)
    assert code == 0 and [x.get("id") for x in rs] == [7, None, None]
    assert rs[0]["ok"] and rs[1]["error"]["code"] == "bad_input" and rs[2]["code"] == "outside_map"
    # 鴨子被開過：位姿失效
    duckd.dist += 0.5
    code, (r,) = _cli(["pose", "show", *base], duckd)
    assert code == 1 and r["pose_why"] == "moved"
    # 連不上 duckd
    duckd.down = True
    code, (r,) = _cli(["check", *base, "--at", f"{p.x},{p.y}"], duckd)
    assert r["code"] == "duckd_unreachable"
    code, (r,) = _cli(["pose", "set", *base, "--at", f"{LIVING.x},{LIVING.y},0"], duckd)
    assert code == 1 and r["code"] == "duckd_unreachable"


def test_cli_busy_blocks_check_and_pose_set(tmp_path, home):
    duckd = Duckd()
    base = ["--map", str(MAP_PATH), "--state-dir", str(tmp_path)]
    with T.mission_lock(tmp_path):
        code, (r,) = _cli(["check", *base, "--at", "3.2,3.5"], duckd)
        assert r["code"] == "busy"
        code, (r,) = _cli(["pose", "set", *base, "--at", "1.6,1.5,0"], duckd)
        assert code == 1 and r["code"] == "busy"
    assert not T.pose_path(tmp_path).exists()


def test_cli_pose_set_rejects_wall(tmp_path, home):
    y = LIVING.y
    while not home.grid.occupied(LIVING.x, y):
        y -= home.grid.resolution
    code, (r,) = _cli(["pose", "set", "--map", str(MAP_PATH), "--state-dir", str(tmp_path), "--at", f"{LIVING.x},{y},0"], Duckd())
    assert code == 1 and r["code"] == "not_standable"


@pytest.mark.parametrize("argv", [
    ["check"],
    ["pose", "set", "--at", "1,2"],
    ["check", "--at", "1,2", "--sigma-xy", "5"],
    ["serve", "show"],
])
def test_cli_usage_errors(tmp_path, argv):
    action, rest = argv[0], argv[1:]
    sub = [rest.pop(0)] if rest and rest[0] in ("show", "set-home", "set") else []
    code, (r,) = _cli([action, *sub, "--map", str(MAP_PATH), "--state-dir", str(tmp_path), *rest], Duckd())
    assert code == 2 and r["error"]["code"] == "usage"


def test_cli_does_not_write_to_stderr(tmp_path, home, capsys):
    """地圖座標只到 stdout（給控制台），不進 stderr／log。"""
    p = home.places["hallway"]
    _cli(["pose", "set", "--map", str(MAP_PATH), "--state-dir", str(tmp_path), "--at", f"{LIVING.x},{LIVING.y},0"], Duckd())
    _cli(["check", "--map", str(MAP_PATH), "--state-dir", str(tmp_path), "--at", f"{p.x},{p.y}"], Duckd())
    assert capsys.readouterr().err == ""


def test_reach_at_is_on_path(home, chk):
    p = home.places["study_room"]
    r = chk.check(HOME_ST, p.x, p.y)
    assert r["code"] == "too_far_uncertain"
    ra = r["reach_at"]
    walked = 0.0
    pts = r["path"]
    for a, b in zip(pts, pts[1:]):
        seg = math.hypot(b[0] - a[0], b[1] - a[1])
        if walked + seg >= r["reach_m"]:
            f = (r["reach_m"] - walked) / seg
            assert ra == pytest.approx([a[0] + f * (b[0] - a[0]), a[1] + f * (b[1] - a[1])], abs=0.01)
            break
        walked += seg
    h = home.places["hallway"]
    assert chk.check(HOME_ST, h.x, h.y)["reach_at"] is None


@pytest.mark.parametrize("owner,code", [({"source": "operator"}, "operator_driving"),
                                        ({"source": "operator", "hold": "stop"}, "operator_driving"),
                                        ({"source": "mission"}, None), (None, None)])
def test_check_operator_driving(tmp_path, home, owner, code):
    """人正在開車或剛按停的保留期：check 事先說不能啟動（不然一送 drive-cmd 就會被擋）。"""
    duckd = Duckd()
    base = ["--map", str(MAP_PATH), "--state-dir", str(tmp_path)]
    _cli(["pose", "set", *base, "--at", f"{LIVING.x},{LIVING.y},0", "--sigma-xy", "0.02", "--sigma-yaw-deg", "2.8"], duckd)
    duckd.owner = owner
    p = home.places["hallway"]
    _, (r,) = _cli(["check", *base, "--at", f"{p.x},{p.y}"], duckd)
    assert r["code"] == code and r["ok"] is (code is None)


def test_every_output_line_has_mock(tmp_path):
    base = ["--map", str(MAP_PATH), "--state-dir", str(tmp_path)]
    stdin = io.StringIO('{"at": [3.2, 3.5]}\n{bad\n')
    lines = []
    for argv, si in ((["check", *base, "--at", "3.2,3.5"], None), (["serve", *base], stdin), (["pose", "show", *base], None),
                     (["pose", "set", *base, "--at", "1.6,1.5,0"], None), (["check", *base], None)):
        lines += _cli(argv, Duckd(), stdin=si)[1]
    assert len(lines) == 6 and all("mock" in x for x in lines)
    assert all(x["mock"] is True for x in lines[:-1])


def test_boot_id_on_this_machine():
    """Linux 有 /proc 的 boot_id；macOS 用 kern.boottime。兩次呼叫一樣。"""
    a, b = T.boot_id(), T.boot_id()
    assert a == b
    if sys.platform in ("linux", "darwin"):
        assert a


@pytest.mark.skipif(os.geteuid() == 0, reason="root 開得了任何檔案")
def test_unreadable_lock_is_treated_as_cannot_tell(tmp_path, home):
    """鎖檔在、但開不了（權限不對）：不丟例外，照約定回 JSON，而且不動作（J 線 2026-12-20 提醒）。"""
    from duck_nav import homebase as H

    T._ensure_dir(tmp_path)
    lp = T.lock_path(tmp_path)
    lp.write_text("")
    os.chmod(lp, 0)
    try:
        assert T.mission_locked(tmp_path) is None
        base = ["--map", str(MAP_PATH), "--state-dir", str(tmp_path)]
        _, (r,) = _cli(["check", *base, "--at", "3.2,3.5"], Duckd())
        assert r["code"] == "lock_unreadable" and r["message"]
        code, (r,) = _cli(["pose", "set", *base, "--at", "1.6,1.5,0"], Duckd())
        assert code == 1 and r["code"] == "lock_unreadable"
        out = io.StringIO()
        import contextlib as _c
        with _c.redirect_stdout(out):
            code = H.main(["set", "--map", str(home_copy(tmp_path)), "--at", "0.3,2.2", "--no-duckd-check", "--state-dir", str(tmp_path)])
        r = json.loads(out.getvalue())
        assert code == 1 and r["errors"][-1]["code"] == "mission_lock_unreadable" and not r["written"]
    finally:
        os.chmod(lp, 0o600)


def home_copy(tmp_path):
    import shutil

    d = tmp_path / "maps"
    d.mkdir(exist_ok=True)
    return Path(shutil.copy(MAP_PATH, d / "h.duckmap.json"))
