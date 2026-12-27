"""導航的巡航速度讀設定：範圍、讀不到時的預設、哪幾段不跟著變快。合成地圖＋假 duckd（mock），設定檔是 fixture。"""

import io
import json
import math

import pytest

from duck_nav import speed as V
from duck_nav import tapgo as T
from duck_nav.gait import GaitModel
from duck_nav.navigator import Navigator
from duck_nav.runner import load_chassis, stage1_navigator

from conftest import MAP_PATH
from test_tapgo_dock_align import BACK, World, homed, tl  # noqa: F401  fixture
from test_tapgo_run import _place, _rig, _run


def _settings(d, value):
    d.mkdir(parents=True, exist_ok=True)
    (d / "settings.json").write_text(json.dumps({"schema_version": 1, "values": {V.SPEED_KEY: value}}), encoding="utf-8")
    return d


@pytest.mark.parametrize("value,want", [(8, 0.08), (4, 0.04), (10, 0.10), (11, 0.10), (10**400, 0.10), (3, 0.04), (0, 0.04), (-1, 0.04),
                                        (True, 0.06), ("8", 0.06), (8.0, 0.06), (0.08, 0.06), (None, 0.06), (math.nan, 0.06), (math.inf, 0.06)])
def test_setting_is_clamped_and_bad_values_use_default(tmp_path, value, want):
    assert V.read_speed(_settings(tmp_path, value)) == want


@pytest.mark.parametrize("raw", [None, "{壞掉", "[]", '{"values": null}', '{"values": {}}'])
def test_unreadable_settings_use_default(tmp_path, raw):
    if raw is not None:
        (tmp_path / "settings.json").write_text(raw, encoding="utf-8")
    assert V.read_speed(tmp_path) == 0.06


def test_hard_cap_is_the_chassis_forward_command(home):
    assert V.SPEED_MAX == load_chassis("tracks_legless").gait().FWD_CMD
    with pytest.raises(ValueError):
        stage1_navigator(home, speed=0.06, cruise_mps=V.SPEED_MAX + 0.01)
    # 0.06 以下整趟都慢；0.06 沒有另外的巡航，和以前一樣
    assert [V.nav_speeds(v) for v in (0.04, 0.06, 0.1)] == [{"speed": 0.04}, {"speed": 0.06}, {"speed": 0.06, "cruise_mps": 0.1}]
    assert GaitModel.FWD_CMD == 0.15  # 改的是這一趟的，不是類別的預設


def _watch(monkeypatch):
    """記下導航每一拍的（階段, 前進指令, 到路徑終點還有多遠）。"""
    seen, step = [], Navigator.step

    def spy(self, frame):
        left = T._remaining(self)
        phase = self.mission.phase if self.mission else None
        out = step(self, frame)
        seen.append((phase, out.vx, left))
        return out

    monkeypatch.setattr(Navigator, "step", spy)
    return seen


def test_trip_cruises_then_slows_before_the_goal(home, tmp_path, monkeypatch):
    seen, run = _watch(monkeypatch), T.run_mission
    monkeypatch.setattr(T, "run_mission", lambda *a, **kw: run(*a, **{**kw, "speed": 0.10}))
    rig = _rig(home)
    _place(rig, tmp_path)
    p = home.places["hallway"]
    code, out = _run(home, rig, tmp_path, (p.x, p.y))
    assert code == 0 and out[0]["speed_mps"] == 0.10
    assert max(v for _, v, _ in seen) == 0.10
    late = [v for ph, v, left in seen if ph == "navigating" and left is not None and left < 0.25]
    assert late and max(late) == 0.06
    assert max(c["vx"] for c in rig.sent if c.get("cmd") == "drive-cmd") == 0.10
    assert math.hypot(rig.true[0] - p.x, rig.true[1] - p.y) < 0.2


def test_docking_phases_do_not_speed_up(homed, tmp_path, monkeypatch, capsys, tl):  # noqa: F811
    """出座、回充對位、倒退進座：巡航 0.10 時仍然不超過 0.06（只借 World 的假鴨子，參數自己給）。"""
    w = World(homed, tmp_path, monkeypatch, tl)
    seen = _watch(monkeypatch)
    _settings(w.state, 10)

    def go(*argv):
        import os

        r, wr = os.pipe()
        capsys.readouterr()
        with os.fdopen(r) as stdin:
            code = T.main(["run", "--map", str(w.path), "--state-dir", str(w.state), "--settings-dir", str(w.state),
                           "--front-camera", "--turn-rate", "0.29", *argv], request=w.rig.request, boot=None, stdin=stdin)
            os.close(wr)
        return code, [json.loads(q) for q in capsys.readouterr().out.strip().splitlines()]

    code, out = go("--place", "living_near")
    assert code == 0, out[-1]
    code, out = go("--return-home", "--dock-installed", "--dock-align")
    assert code == 0 and out[-1]["dock"]["docked"], out[-1]
    top = {}
    for ph, v, _ in seen:
        top[ph] = max(top.get(ph, 0.0), abs(v))
    assert top["navigating"] == 0.10
    assert {"undocking", "dock_approach", "dock_back"} <= set(top), top
    assert max(v for ph, v in top.items() if ph != "navigating") <= 0.06, top


@pytest.mark.parametrize("argv,want", [([], 0.09), (["--speed", "0.05"], 0.05)])
def test_cli_run_reads_setting_unless_given(tmp_path, monkeypatch, argv, want):
    got = []
    monkeypatch.setattr(T, "run_mission", lambda *a, **kw: got.append(kw["speed"]) or 0)
    T.main(["run", "--map", str(MAP_PATH), "--state-dir", str(tmp_path), "--settings-dir", str(_settings(tmp_path, 9)),
            "--at", "3.2,3.5", *argv], request=lambda r: None, boot=None, stdin=io.StringIO(""), stdout=io.StringIO())
    assert got == [want]


def test_whole_errand_follows_the_setting(homed, tmp_path, monkeypatch, capsys, tl):  # noqa: F811
    """叫人起床也讀同一個設定（使用者 2026-12-27）：出座 → 去 → 回座，走路用 0.10，倒退進座仍不超過 0.06。"""
    w = World(homed, tmp_path, monkeypatch, tl)
    _settings(w.state, 10)
    seen = _watch(monkeypatch)
    code, go, out, _ = w.run(capsys, "--place", "living_near", "--find-tags")
    assert (code, go["errand"]["code"]) == (0, "arrived"), go
    acc = next(o for o in out if o["type"] == "accepted")
    assert acc["speed_mps"] == 0.10
    w.rig.run_fake(90.0)
    code, back, out, _ = w.run(capsys, *BACK)
    assert (code, back["errand"]["code"]) == (0, "docked"), back
    assert next(o for o in out if o["type"] == "accepted")["speed_mps"] == 0.10
    assert max(v for ph, v, _ in seen if ph == "navigating") == 0.10
    assert max(abs(v) for ph, v, _ in seen if ph != "navigating") <= 0.06


@pytest.mark.parametrize("errand", [[], ["--errand", "--front-camera"]])
def test_check_reads_the_same_setting_without_settings_dir(home, tmp_path, monkeypatch, capsys, errand):
    """duckd 的 `check` 沒帶 `--settings-dir`：照預設的位置找，預估才會和 `run` 一致。"""
    rig = _rig(home)
    _place(rig, tmp_path)
    got = []
    for v in (6, 10):
        monkeypatch.setenv("DUCK_SETTINGS_DIR", str(_settings(tmp_path / str(v), v)))
        assert T.main(["check", "--map", str(MAP_PATH), "--state-dir", str(tmp_path), "--place", "hallway", *errand],
                      request=rig.request, boot=None) == 0
        got.append(json.loads(capsys.readouterr().out.strip().splitlines()[-1])["predicted_time_s"])
    assert got[1] < 0.85 * got[0]


def test_serve_rereads_the_setting_for_each_click(home, tmp_path):
    """常駐的點選檢查：改了設定，下一次點選的預估時間就變，和接著出發的那一趟一致。"""
    rig = _rig(home)
    _place(rig, tmp_path)
    p = home.places["hallway"]
    out = io.StringIO()

    def lines():
        for v in (6, 10):
            _settings(tmp_path, v)
            yield json.dumps({"at": [p.x, p.y]}) + "\n"

    T._serve(T.Checker(home), tmp_path, rig.request, None, stdin=lines(), stdout=out, idle_s=None, speed=lambda: V.read_speed(tmp_path))
    a, b = (json.loads(q) for q in out.getvalue().splitlines())
    assert a["ok"] and b["ok"] and b["predicted_time_s"] < 0.85 * a["predicted_time_s"]


def test_manual_runner_reads_the_setting(tmp_path, monkeypatch, capsys):
    from duck_nav import runner as R

    monkeypatch.setattr(R, "_go", lambda a, m, nav, pose, state_dir: 0)
    argv = ["--map", str(MAP_PATH), "--pose", "1.6,1.5,0", "--state-dir", str(tmp_path / "st"), "--settings-dir"]
    assert R.main([*argv, str(tmp_path / "none"), "go", "hallway"]) == 0
    assert "前進 0.060 m/s" in capsys.readouterr().err
    assert R.main([*argv, str(_settings(tmp_path / "s", 8)), "go", "hallway"]) == 0
    assert "前進 0.080 m/s" in capsys.readouterr().err
