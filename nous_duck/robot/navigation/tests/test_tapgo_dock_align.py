"""`tapgo run --return-home --dock-align`：命令列整趟（去 → 假叫人 → 回程對位 → 進座）與出發前檢查擋下遠處回程。

走真的命令列（`tapgo.main`）、真的執行器與導航；duckd、鏡頭、標籤辨識、插座、車身都是假的（mock）。
假車原地轉時繞著車中心後方轉（和模擬同一個假設值，沒量過）。沒有上 Pi、沒有實機。
"""

import json
import math
import os

import pytest

from duck_nav import front as F
from duck_nav import look_link as L
from duck_nav import tapgo as T
from duck_nav.geometry import Pose2D, compose, to_body, wrap
from duck_nav.mapfile import load_map
from duck_nav.mock_sensors import HeadTagCamera, MockDockContact
from duck_nav.navigator import BASE_TO_CONTACT_M
from duck_nav.runner import stage1_navigator
from test_errand import ErrandRig
from test_look_link import FakePerception, Wire, tl  # noqa: F401  （tl 是 fixture）
from test_undock import _put_on_dock
from test_voice_go import homed  # noqa: F401  （fixture）

S = -math.pi / 2
ROUTE_TAGS = [(2.7, 2.949, S, 0.9), (2.2, 3.949, S, 0.9)]
ROOM_TAGS = ROUTE_TAGS + [(0.051, 4.8, 0.0, 0.9)]  # 目的地房間裡再一張（ADR-0037 §3：每個會去的房間至少一張）


class ShiftRig(ErrandRig):
    """假車（mock）：原地轉繞著車中心後方的點轉；充電訊號看真實位置有沒有在充電座的捕捉範圍內。"""

    def __init__(self, m, dock, **kw):
        self.cx, self.plug, self.on, self.log = 0.0, MockDockContact(m, BASE_TO_CONTACT_M), False, []
        super().__init__(m, dock, contact=lambda n: self.on, **kw)
        self.cx = stage1_navigator(m)._turn_shift()[0] / 2

    def pose(self):
        return Pose2D(self.true[0], self.true[1], wrap(self.yaw0 + self.fake.gyro.true_yaw))

    def _advance(self, dt):
        a = self.pose().yaw
        super()._advance(dt)
        b = self.pose().yaw
        self.true[0] += self.cx * (math.cos(a) - math.cos(b))
        self.true[1] += self.cx * (math.sin(a) - math.sin(b))
        self.on = self.plug.update(self.pose())


class World:
    """一隻假的鴨子＋真的命令列。`run(...)` 等於 duckd 開一次 `tapgo run`。"""

    def __init__(self, homed, tmp_path, monkeypatch, tl, dock_tags=(-0.15, 0.15), answers=True, route=ROUTE_TAGS, dock_z=0.7, dock_size=0.15, dock_x=0.06):
        p, _, doc = homed
        self.path, self.state = p, tmp_path / "state"
        dock = T.DockCfg(doc).dock()
        d = json.loads(p.read_text())
        hall = next(q for q in d["places"] if q["id"] == "hallway")
        d["places"].append({**hall, "id": "living_near", "room": "living_room", "pose": [1.4, 2.2]})
        room = next(q for q in d["places"] if q["id"] == "brother_room")
        # 門內側：這張地圖的充電座離門近，回程剛好放行；房間裡側：去得了，回程被出發前檢查擋下
        d["places"] += [{**room, "id": "brother_inside", "pose": [1.6, 4.4]}, {**room, "id": "brother_far", "pose": [2.6, 4.8]}]
        tags = [(i, *t) for i, t in enumerate(route)]
        zs = dock_z if isinstance(dock_z, tuple) else (dock_z,) * len(dock_tags)
        for i, (y, z) in enumerate(zip(dock_tags, zs)):
            q = compose(dock.pose, Pose2D(dock_x, y, 0.0))
            tags.append((100 + i, q.x, q.y, q.yaw, z))
        d["tags"] = [{"id": i, "family": "tag36h11", "size_m": dock_size if i >= 100 else 0.15, "pose": {"x": x, "y": y, "z": z, "yaw": yaw}} for i, x, y, yaw, z in tags]
        p.write_text(json.dumps(d))
        m, _ = T.resolve_target(load_map(p), return_home=True, dock_installed=True, home=doc)
        self.rig = ShiftRig(m, m.dock.pose, start=T.dock_base(m.dock))
        _put_on_dock(self.rig, self.state, doc)
        self.eyes = FakePerception(tl, self.rig, tagcam=HeadTagCamera(m, seed=3))
        self.opened, self.limits, self.navs, self.n = [], [], [], 0
        run = T.run_mission

        def open_link(**kw):
            self.opened.append(kw)
            self.eyes.wire = Wire(**kw)
            if not answers:
                self.eyes.wire.link.recv = lambda: []
            return self.eyes.wire.link

        def sleep(dt):
            self.rig._advance(dt)
            self.rig.log.append((self.rig.clock.t, tuple(self.rig.true)))

        monkeypatch.setattr(F, "FrontReceiver", lambda port: self.rig.cam)
        monkeypatch.setattr(type(self.rig.cam), "close", lambda s: None, raising=False)
        monkeypatch.setattr(L, "open_link", open_link)
        monkeypatch.setattr(T, "run_mission", lambda *a, **kw: run(*a, **{**kw, "clock": self.rig.clock, "sleep": sleep}))

    def run(self, capsys, *argv):
        """回傳 (結束碼, 結果行, 全部的行, 這一趟送給 duckd 的指令)。"""
        self.n += 1
        i0, (r, w) = len(self.rig.sent), os.pipe()
        capsys.readouterr()
        with os.fdopen(r) as stdin:
            try:
                code = T.main(["run", "--map", str(self.path), "--state-dir", str(self.state), "--settings-dir", str(self.state),
                               "--errand", "--front-camera", "--origin", "voice", "--mission-id", f"m-{self.n}", "--speed", "0.06",
                               "--turn-rate", "0.29", *argv], request=self.rig.request, boot=None, stdin=stdin)
            finally:
                os.close(w)
        out = [json.loads(q) for q in capsys.readouterr().out.strip().splitlines()]
        return code, out[-1], out, self.rig.sent[i0:]


BACK = ("--return-home", "--dock-installed", "--find-tags", "--dock-align")


def _backing(sent):
    return [s for s in sent if s["cmd"] == "drive-cmd" and s["vx"] < 0]


@pytest.mark.parametrize("place", ["living_near", "brother_inside"])
def test_whole_errand_from_dock_and_back_with_alignment(homed, tmp_path, monkeypatch, capsys, tl, place):
    """出發前檢查放行的地方整段跑通：出座 → 去 → 叫 3 次 → 回程看兩次標籤 → 轉身倒退 → 插座確認。"""
    w = World(homed, tmp_path, monkeypatch, tl)
    code, go, _, sent = w.run(capsys, "--place", place, "--find-tags")
    assert (code, go["errand"]["code"], go["errand"]["call"]) == (0, "arrived", "inside") and go["undocked"]
    assert "dock_align" not in go and not _backing(sent)
    w.rig.run_fake(90.0)  # 假的叫人：3 次 × 30 秒，車不動
    code, back, out, sent = w.run(capsys, *BACK)
    assert (code, back["errand"]["code"]) == (0, "docked"), back
    assert back["dock"]["charging_signal"] == "dock_plug" and back["maybe_on_dock"] is True
    looks = back["dock_align"]["looks"]
    assert [(q["at"], q["result"], q["tags"]) for q in looks[-2:]] == [("far", "ok", [100, 101]), ("near", "ok", [100, 101])]
    gap, lat, yaw = w.rig.plug.gap_and_offsets(w.rig.pose())  # 真實位置，不是估計
    assert w.rig.on and gap < 0.003 and abs(lat) < 0.034 and abs(yaw) < math.radians(5)
    assert _backing(sent) and back["mock"] is True


def test_far_return_goes_home_when_the_tags_can_be_seen(homed, tmp_path, monkeypatch, capsys, tl):
    """只算里程回不來的地方（房間裡側）：路上有標籤、去程真的看到過，就放行，而且真的回得到座上（ADR-0037 §6）。"""
    w = World(homed, tmp_path, monkeypatch, tl, route=ROOM_TAGS)
    code, go, _, _ = w.run(capsys, "--place", "brother_far", "--find-tags")
    assert (code, go["errand"]["near"], go["pose"]["tag_seen"]) == (0, "brother_far", True), go
    check = ["check", "--map", str(w.path), "--state-dir", str(w.state), "--return-home", "--dock-installed"]
    got = []
    for extra in ([], ["--find-tags"], ["--dock-align"]):
        T.main(check + extra, request=w.rig.request, boot=None)
        got.append(json.loads(capsys.readouterr().out.strip().splitlines()[-1]))
    assert [q["code"] for q in got] == ["too_far_uncertain", None, None]  # 沒開找標籤的一般回充照舊
    assert got[0]["reach_m"] < got[0]["length_m"] and got[1]["reach_m"] is None
    assert got[1]["tag_check"]["one_missing_worst_m"] < 0.30 and got[1]["tag_check"]["tags"]
    code, back, _, _ = w.run(capsys, *BACK)
    assert (code, back["errand"]["code"]) == (0, "docked"), back
    assert w.rig.on


def test_looking_and_not_seeing_any_tag_clears_tag_seen(homed, tmp_path, monkeypatch, capsys, tl):
    """之前看到過，這趟有找卻都沒看到：位姿檔變回否，回程不能再靠它放行。"""
    w = World(homed, tmp_path, monkeypatch, tl, route=ROOM_TAGS)
    real = T.current_pose

    def seen_before(*a, **kw):
        st, *rest = real(*a, **kw)
        return (T.replace(st, tag_seen=True), *rest)

    monkeypatch.setattr(T, "current_pose", seen_before)
    w.eyes.tagcam = HeadTagCamera(T.replace(load_map(w.path), tags={}), seed=3)  # 影像正常，但沒有標籤
    _, go, out, _ = w.run(capsys, "--place", "brother_far", "--find-tags")
    details = {(o.get("data") or {}).get("detail") for o in out if o["type"] == "event"}
    assert "tag_not_seen" in details and "tag_fix" not in details and go["pose"]["tag_seen"] is False


@pytest.mark.parametrize("route,go_args,why", [
    ([(6.9, 1.0, math.pi, 0.9)], ["--find-tags"], "none_in_time"),  # 路上沒有標籤（唯一一張在別的房間）：充電座上的要走到客廳才看得到，太晚了
    (ROOM_TAGS, [], "one_missing"),  # 去程沒有找標籤，到的時候已經不準：房間裡那張沒看到就回不來
])
def test_far_return_without_usable_tags_stays_and_says_why(homed, tmp_path, monkeypatch, capsys, tl, route, go_args, why):
    """沒有標籤可定位：留在房間，一公分都不動（ADR-0035 §8.3）。這是之後通知使用者的依據。"""
    w = World(homed, tmp_path, monkeypatch, tl, route=route)
    code, go, _, _ = w.run(capsys, "--place", "brother_far", *go_args)
    assert (code, go["errand"]["code"], go["errand"]["near"]) == (0, "arrived", "brother_far"), go
    at, pose_file = tuple(w.rig.true), sorted((q.name, q.read_bytes()) for q in w.state.iterdir() if q.suffix == ".json")
    w.rig.run_fake(90.0)
    code, back, out, sent = w.run(capsys, *BACK)
    assert code == 1 and [o["type"] for o in out] == ["result"]  # 沒有 accepted
    assert (back["code"], back["cause"], back["reason"]) == ("no_tag_to_localize", "no_tag_to_localize", None)
    assert back["tag_check"]["why"] == why and "沒有標籤可定位" in back["message"]
    assert back["errand"] == {"leg": "return", "code": "not_started", "call": "none", "door": None, "near": None}
    assert not [s for s in sent if s["cmd"].startswith("drive-") and s["cmd"] != "drive-status"]  # 沒要開車權、沒送移動
    assert not [s for s in sent if s["cmd"] == "head-look"]
    assert sent[-1] == {"cmd": "mission", "id": "m-2", "release": True}
    assert tuple(w.rig.true) == at
    assert sorted((q.name, q.read_bytes()) for q in w.state.iterdir() if q.suffix == ".json") == pose_file  # 位置照舊，之後還能用


def test_no_reply_from_perception_stops_in_front_of_the_dock(homed, tmp_path, monkeypatch, capsys, tl):
    w = World(homed, tmp_path, monkeypatch, tl, answers=False)
    w.run(capsys, "--place", "living_near")
    code, back, _, sent = w.run(capsys, *BACK)
    assert code == 1 and (back["reason"], back["cause"], back["dock"]["detail"]) == ("dock_failed", "dock_align", "not_seen")
    assert back["errand"]["code"] == "return_failed" and "對不準" in back["message"]
    assert back["dock_align"]["realigns"] == 3 and {q["result"] for q in back["dock_align"]["looks"]} == {"not_seen"}
    assert not _backing(sent) and back["maybe_on_dock"] is False
    assert to_body(T.DockCfg(homed[2]).dock().pose, *w.rig.true)[0] > 1.0


#: 兩張 75 mm 貼在上椅背：離地 0.34 m，椅背正面在觸點平面後 12 mm（`dock_cad.params.BACK_FRONT_X`）
PAPER = {"dock_tags": (-0.05, 0.05), "dock_z": 0.34, "dock_size": 0.075, "dock_x": -0.012}


def test_tags_seen_only_from_the_near_stop_never_back_in(homed, tmp_path, monkeypatch, capsys, tl):
    """遠的停車點看不到（例如太糊）、走近才看得到：不往前走到近的停車點，也不倒退。"""
    w = World(homed, tmp_path, monkeypatch, tl, **PAPER)
    dock, cam = T.DockCfg(homed[2]).dock().pose, w.eyes.tagcam
    real = cam.observe
    monkeypatch.setattr(cam, "observe", lambda p, *a, **kw: real(p, *a, **kw) if to_body(dock, p.x, p.y)[0] < 1.0 else [])
    w.run(capsys, "--place", "living_near")
    code, back, _, sent = w.run(capsys, *BACK)
    assert code == 1 and (back["cause"], back["dock"]["detail"]) == ("dock_align", "not_seen"), back
    assert {(q["at"], q["result"]) for q in back["dock_align"]["looks"]} == {("far", "not_seen")} and not _backing(sent)


def test_tag_size_reaches_the_solver(homed, tmp_path, monkeypatch, capsys, tl):
    """座前解位置時要知道標籤多大，不然小標籤會被當成和大的一樣準。"""
    from duck_nav import navigator as NV

    seen, real = [], NV.solve
    monkeypatch.setattr(NV, "solve", lambda *a: seen.append(a[6]) or real(*a))
    w = World(homed, tmp_path, monkeypatch, tl, **PAPER)
    w.run(capsys, "--place", "living_near")
    assert w.run(capsys, *BACK)[0] == 0
    assert len(seen) >= 2 and all(q[100] == q[101] == 0.075 for q in seen)


def test_high_and_low_dock_tags_together_are_refused_before_leaving(homed, tmp_path, monkeypatch, capsys, tl):
    """高低混用：座前只會抬頭看高的，低的永遠看不到。`check` 與 `run` 都要在出發前說清楚。"""
    w = World(homed, tmp_path, monkeypatch, tl, dock_tags=(-0.05, 0.05, 0.0), dock_z=(0.34, 0.34, 0.9))
    w.run(capsys, "--place", "living_near")
    code, back, _, sent = w.run(capsys, *BACK)
    assert (code, back["code"], back["errand"]["code"]) == (1, "dock_tags_mixed", "not_started") and sent == []
    check = ["check", "--map", str(w.path), "--state-dir", str(w.state), "--return-home", "--dock-installed"]
    for extra, bad in (([], None), (["--dock-align"], "dock_tags_mixed")):  # 沒開座前對位就不關它的事
        T.main(check + extra, request=w.rig.request, boot=None)
        assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["code"] == bad


@pytest.mark.parametrize("paper", [False, True])
def test_paper_tags_on_the_backrest_use_the_level_pose(homed, tmp_path, monkeypatch, capsys, tl, paper):
    """兩張 75 mm 貼在上椅背（離地 0.34 m）：座前請 `dock_look`，路上仍是 `look_up`，整趟接上；標籤高的照舊只用 `look_up`。"""
    kw = PAPER if paper else {}
    w = World(homed, tmp_path, monkeypatch, tl, **kw)
    w.run(capsys, "--place", "living_near", "--find-tags")
    code, back, _, sent = w.run(capsys, *BACK)
    assert (code, back["errand"]["code"]) == (0, "docked"), back
    poses = [s["pose"] for s in sent if s["cmd"] == "head-look" and "pose" in s]
    assert set(poses) <= {"look_up", "dock_look"} and (poses[-1] == "dock_look") is paper and ("dock_look" in poses) is paper
    asks = [m for m in w.eyes.asked if m["type"] == "tag_look" and m["active"]]
    low = [m for m in asks if m.get("pose") == "dock_look"]
    assert bool(low) is paper and all("pose" not in m for m in asks if m not in low)
    assert {t["id"] for t in asks[-1]["tags"]} == {100, 101}  # 座前只列充電座上的
    check = ["check", "--map", str(w.path), "--state-dir", str(w.state), "--return-home", "--dock-installed", "--errand", "--front-camera"]
    for extra, want in (([], None), (["--find-tags", "--dock-align"], "dock_look" if paper else "look_up")):
        T.main(check + extra, request=w.rig.request, boot=None)
        out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert (out["look_pose"], out.get("dock_look_pose")) == ("look_up", want), out


def test_alignment_alone_also_looks_for_tags_on_the_way(homed, tmp_path, monkeypatch, capsys, tl):
    w = World(homed, tmp_path, monkeypatch, tl)
    navs, make = [], T.stage1_navigator
    monkeypatch.setattr(T, "stage1_navigator", lambda *a, **kw: navs.append((kw, make(*a, **kw))) or navs[-1][1])
    w.run(capsys, "--place", "living_near")
    assert w.opened == []  # 沒給就不開收觀測的埠
    _, back, out, _ = w.run(capsys, "--return-home", "--dock-installed", "--dock-align")
    assert back["errand"]["code"] == "docked", back
    assert w.opened == [{"tags": True, "door": False, "accept_mock": True}]
    assert [(n.cfg.tag_localization, n.cfg.dock_align, n.cfg.odom_turn_shift) for kw, n in navs if "mission_timeout_s" in kw] == [(False, False, False), (True, True, True)]


def test_without_dock_tags_on_the_map_nothing_moves(homed, tmp_path, monkeypatch, capsys, tl):
    w = World(homed, tmp_path, monkeypatch, tl, dock_tags=())
    w.run(capsys, "--place", "living_near")
    code, back, _, sent = w.run(capsys, *BACK)
    assert (code, back["code"], back["errand"]["code"]) == (1, "no_dock_tags", "not_started") and sent == []
    check = ["check", "--map", str(w.path), "--state-dir", str(w.state), "--return-home", "--dock-installed"]
    for extra, want in (([], True), (["--dock-align"], False)):
        code = T.main(check + extra, request=w.rig.request, boot=None)
        out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert out["ok"] is want and code == (0 if want else 1) and (want or out["code"] == "no_dock_tags")


@pytest.mark.parametrize("argv", [
    ["run", "--return-home", "--dock-installed", "--dock-align"], ["run", "--place", "hallway", "--front-camera", "--dock-align"],
    ["check", "--place", "hallway", "--dock-align"], ["places", "--dock-align"],
])
def test_dock_align_usage(homed, tmp_path, capsys, argv):
    sent = []
    assert T.main([argv[0], "--map", str(homed[0]), "--state-dir", str(tmp_path), *argv[1:]], request=sent.append, boot=None) == 2
    assert "--dock-align" in json.loads(capsys.readouterr().out)["error"]["message"] and sent == []


def test_off_builds_the_same_navigator_as_before(homed, tmp_path, monkeypatch, capsys, tl):
    """沒給 `--dock-align`：交給導航器的設定、時限、結果行的欄位都和加這個參數之前（v2 72524d0a）一樣。"""
    w = World(homed, tmp_path, monkeypatch, tl)
    got, make = [], T.stage1_navigator
    monkeypatch.setattr(T, "stage1_navigator", lambda m, **kw: (got.append(kw) if "mission_timeout_s" in kw else None) or make(m, **kw))  # 只看任務用的，不看檢查用的
    w.run(capsys, "--place", "living_near")
    _, back, out, _ = w.run(capsys, "--return-home", "--dock-installed")
    assert len(got) == 2
    for kw in got:
        assert set(kw) == {"speed", "turn_rate", "dr_max_distance_m", "mission_timeout_s", "odom_scale", "odom_scale_calibrated",
                           "front_vision", "door_check", "door_look", "tag_localization", "undock_m", "undock_timeout_s",
                           "dock_confirm_origin"}
        assert kw["tag_localization"] is False and kw["mission_timeout_s"] <= 600.0
    acc = next(o for o in out if o["type"] == "accepted")
    assert got[1]["mission_timeout_s"] == round(min(600.0, acc["predicted_time_s"] * 1.5 + 30 + 180), 1)
    assert "dock_align" not in back and "look" not in back and w.opened == []


def test_time_limit_covers_the_slowest_simulated_alignment():
    assert T.time_limit(1e4) == 600.0 and T.time_limit(1e4, T.ALIGN_TIME_MAX_S) == 900.0
