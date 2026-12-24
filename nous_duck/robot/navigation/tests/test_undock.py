"""出座（ADR-0032 §2.4.1 第 9 項）：位姿檔的「可能在座上」（`maybe_on_dock`）、`pose set-dock`、`run` 先直線出座。

合成地圖的複本＋控制台設的鴨子的家（覆蓋檔，mock）＋假 duckd（mock，裡面是真的 `track_core`）。
**不是實機**：充電座的尺寸、觸點距離、出座距離都沒量過；鴨子側沒有充電量測。
"""

import json

import pytest

from duck_nav import tapgo as T
from duck_nav.navigator import BASE_TO_CONTACT_M

from test_tapgo import Duckd, _cli
from test_tapgo_run import LIVING, _place
from test_voice_go import VoiceRig, _run, homed  # noqa: F401  （homed 是 fixture）


def _dcfg(doc, **kw):
    return T.DockCfg(doc, **kw)


def _put_on_dock(rig, state, doc):
    """控制台說「鴨子在充電座上」：照 `pose set-dock` 寫位姿檔（用假 duckd 當下的里程與航向）。"""
    marks = T.duckd_marks(rig.fake.handle({"cmd": "drive-status"}))
    dock = _dcfg(doc).dock()
    T.write_pose(state, rig.nav.map.map_version,
                 T.PoseState(T.dock_base(dock), T.HOME_SIGMA_XY, T.HOME_SIGMA_YAW, "dock_set", maybe_on_dock=True), marks, None)
    return dock


def _read(rig, state):
    marks = T.duckd_marks(rig.fake.handle({"cmd": "drive-status"}))
    return T.read_pose(state, rig.nav.map.map_version, marks, None)


def _forward_cmds(rig):
    return [s for s in rig.sent if s["cmd"] == "drive-cmd" and s.get("vx", 0.0) > 0.0]


# ---------------------------------------------------------------- pose set-dock


def test_pose_set_dock_marks_maybe_on_dock(homed, tmp_path):
    p, _, doc = homed
    d = Duckd()
    base = ["--map", str(p), "--state-dir", str(tmp_path / "s")]
    code, (r,) = _cli(["pose", "set-dock", *base], d)
    assert code == 0 and r["maybe_on_dock"] is True and r["source"] == "dock_set"
    want = T.dock_base(_dcfg(doc).dock())
    assert r["pose"][:2] == pytest.approx([want.x, want.y], abs=1e-3)
    assert "充電" not in json.dumps(r, ensure_ascii=False)  # 不說接上、不說在充電


def test_pose_set_dock_without_console_dock_is_no_dock(tmp_path):
    from conftest import MAP_PATH

    code, (r,) = _cli(["pose", "set-dock", "--map", str(MAP_PATH), "--state-dir", str(tmp_path)], Duckd())
    assert code == 1 and r["code"] == "no_dock"
    assert not T.pose_path(tmp_path).exists()


# ---------------------------------------------------------------- 失效條件（「以為在座上其實不在」比較危險）


@pytest.mark.parametrize("case", ["rebooted", "map_changed", "moved", "pose_set", "pose_set_home"])
def test_maybe_on_dock_is_dropped(homed, tmp_path, case):
    p, m, doc = homed
    d = Duckd()
    st = tmp_path / "s"
    base = ["--map", str(p), "--state-dir", str(st)]
    assert _cli(["pose", "set-dock", *base], d)[0] == 0
    marks = T.duckd_marks(d({"cmd": "drive-status"}))
    assert T.read_pose(st, m.map_version, marks, "boot-a")[0].maybe_on_dock is True
    if case == "rebooted":
        got = T.read_pose(st, m.map_version, marks, "boot-b")
    elif case == "map_changed":
        got = T.read_pose(st, m.map_version + "-new", marks, "boot-a")
    elif case == "moved":
        d.dist += 0.2  # 存檔後鏈輪又走了 0.2 m：有人開過或搬過
        got = T.read_pose(st, m.map_version, T.duckd_marks(d({"cmd": "drive-status"})), "boot-a")
    elif case == "pose_set":
        assert _cli(["pose", "set", *base, "--at", f"{LIVING.x},{LIVING.y},0"], d)[0] == 0
        got = T.read_pose(st, m.map_version, marks, "boot-a")
    else:  # 合成地圖的家有 start：「鴨子在家」也清掉
        assert _cli(["pose", "set-home", *base], d)[0] == 0
        got = T.read_pose(st, m.map_version, marks, "boot-a")
    assert got[0] is None or got[0].maybe_on_dock is False


# ---------------------------------------------------------------- run：先直線出座


def test_run_from_dock_undocks_straight_then_goes(homed, tmp_path):
    _, m0, doc = homed
    state = tmp_path / "state"
    dock = _dcfg(doc).dock()
    m, t = T.resolve_target(m0, place="hallway")
    rig = VoiceRig(m0, start=T.dock_base(dock))
    _put_on_dock(rig, state, doc)
    code, out = _run(m, rig, state, t, dock_cfg=_dcfg(doc), fail_express=False)
    acc = next(o for o in out if o["type"] == "accepted")
    res = out[-1]
    assert acc["undock_first"] is True
    evs = [o.get("event") for o in out if o["type"] == "event"]
    assert "undocked" in evs and evs.index("undocked") < len(evs) - 1
    assert res["undock_first"] and res["undocked"] and res["maybe_on_dock"] is False
    assert res["ok"], res["message"]
    # 出座用的前進指令是第一階段的慢速（`FWD_CMD` 是雙足留下的名字，值是 --speed），不是雙足步態的值
    assert max(s["vx"] for s in _forward_cmds(rig)) <= T.DEFAULT_SPEED + 1e-9
    st, _ = _read(rig, state)
    assert st is not None and st.maybe_on_dock is False


def test_run_from_dock_without_console_dock_refuses_and_does_not_move(homed, tmp_path):
    _, m0, doc = homed
    state = tmp_path / "state"
    m, t = T.resolve_target(m0, place="hallway")
    rig = VoiceRig(m0, start=T.dock_base(_dcfg(doc).dock()))
    _put_on_dock(rig, state, doc)
    code, out = _run(m, rig, state, t, dock_cfg=T.DockCfg(None))
    assert code == 1 and out[-1]["code"] == "no_dock" and "可能在充電座上" in out[-1]["message"]
    assert not [s for s in rig.sent if s["cmd"].startswith("drive-") and s["cmd"] != "drive-status"]


def test_run_cancelled_during_undock_keeps_maybe_on_dock(homed, tmp_path):
    """出座沒開完就被停（控制台斷了）：人可能還在扶手之間，下一趟照樣先出座。"""
    _, m0, doc = homed
    state = tmp_path / "state"
    m, t = T.resolve_target(m0, place="hallway")
    rig = VoiceRig(m0, start=T.dock_base(_dcfg(doc).dock()))
    _put_on_dock(rig, state, doc)
    code, out = _run(m, rig, state, t, dock_cfg=_dcfg(doc), stop_at=40, fail_express=False)
    res = out[-1]
    assert res["reason"] == "cancelled" and res["undocked"] is False and res["maybe_on_dock"] is True
    st, _ = _read(rig, state)
    assert st is not None and st.maybe_on_dock is True


def test_check_from_dock_plans_from_undock_end(homed, tmp_path):
    p, _, doc = homed
    d = Duckd()
    base = ["--map", str(p), "--state-dir", str(tmp_path / "s")]
    assert _cli(["pose", "set-dock", *base], d)[0] == 0
    code, (r,) = _cli(["check", *base, "--place", "hallway"], d)
    end = T.undock_end(_dcfg(doc).dock(), T.DockCfg.undock_m)
    assert r["undock_first"] is True and r["start"]["pose"][:2] == pytest.approx([end.x, end.y], abs=1e-3)


# ---------------------------------------------------------------- 回充等不到訊號：倒退段走完就記「可能在座上」


def test_return_home_dock_failed_after_reaching_contact_marks_maybe_on_dock(homed, tmp_path):
    _, m0, doc = homed
    state = tmp_path / "state"
    m, t = T.resolve_target(m0, return_home=True, dock_installed=True, home=doc)
    rig = VoiceRig(m, start=LIVING)
    _place(rig, state)
    code, out = _run(m, rig, state, t, dock_cfg=_dcfg(doc), fail_express=False)
    res = out[-1]
    assert res["reason"] == "dock_failed" and res["dock"]["detail"] == "no_charging_signal"
    assert res["dock"]["reached_contact"] is True and res["maybe_on_dock"] is True
    assert res["ok"] is False and res["message"].startswith("沒有接上")  # 不說已接上、不說在充電
    st, _ = _read(rig, state)
    assert st is not None and st.maybe_on_dock is True


def test_cli_undock_values_out_of_range(tmp_path):
    from conftest import MAP_PATH

    for flag, val in (("--undock-m", "0.1"), ("--undock-m", "2"), ("--undock-timeout-s", "1"), ("--undock-timeout-s", "100")):
        code, out = _cli(["check", "--map", str(MAP_PATH), "--state-dir", str(tmp_path), "--place", "hallway", flag, val],
                         Duckd())
        assert code == 2 and out[0]["error"]["code"] == "usage", (flag, val)


def test_undock_distance_is_tunable(homed):
    _, _, doc = homed
    dock = _dcfg(doc).dock()
    a, b = T.undock_end(dock, 0.55), T.undock_end(dock, 0.80)
    assert ((b.x - a.x) ** 2 + (b.y - a.y) ** 2) ** 0.5 == pytest.approx(0.25)
    base = T.dock_base(dock)
    assert ((a.x - base.x) ** 2 + (a.y - base.y) ** 2) ** 0.5 == pytest.approx(0.55)
    assert BASE_TO_CONTACT_M == pytest.approx(0.162)
