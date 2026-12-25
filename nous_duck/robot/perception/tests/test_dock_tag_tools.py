"""鴨子上跑的兩支標籤檢查腳本（假的頭、假鏡頭、假 duckd-ctl；mock，沒有上 Pi）。"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from duck_perception import dock_tag_why as why
from duck_perception.camera import Frame

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import dock_tag_scan_run as run  # noqa: E402


class Body:
    """假的頭（45°/s）加假鏡頭：畫面是把一大張圖照頭的角度裁出來。"""

    ring_confirmed, mirror, swap_eyes = True, False, False

    def __init__(self):
        self.goal, self.now, self.t = [20.0, 0.0], [20.0, 0.0], time.monotonic()  # 總俯仰、左右
        self.calls, self.events, self.throttled_after, self.asked, self.boom = [], [], None, 0, False
        self.extra = {}
        self.big = np.full((1100, 1040), 150, np.uint8)
        s = why.strip(33, 1.2)
        self.big[500:500 + s.shape[0], 480:480 + s.shape[1]] = s

    def look(self, neck, head, yaw, hold):
        self.goal = [neck + head, yaw]
        self.calls.append((neck, head, yaw))
        self.events.append("look")

    def _step(self):
        t = time.monotonic()
        d, self.t = (t - self.t) * 45, t
        self.now = [n + max(-d, min(d, g - n)) for n, g in zip(self.now, self.goal)]

    def ask(self):
        self._step()
        self.asked += 1
        thr = 0x50000 if self.throttled_after is not None and self.asked > self.throttled_after else 0
        return {"ok": True, "engaged": True, "state": {"faults": [], "presence": "idle", "battery": {"voltage_v": 7.8}}, "tracks": {"state": "off"},
                "eyes": {"ring": "camera_on"}, "pi_power": {"throttled": thr},
                "head": {"actual_deg": {"neck_pitch": 0.0, "head_pitch": self.now[0], "head_yaw": self.now[1], "head_roll": 0.0}, "actual_t": self.t}, **self.extra}

    def open(self):
        self.events.append("open")
        return self

    def grab(self):
        if self.boom:
            raise SystemExit(143)  # 收到停止信號時，信號處理就是這樣丟的

    def close(self):
        self.events.append("close")

    def read(self):
        time.sleep(0.02)
        self._step()
        y, x = int(np.clip(380 - self.now[0] * 9, 0, 740)), int(np.clip(210 - self.now[1] * 9, 0, 390))
        f = np.dstack([self.big[y:y + 360, x:x + 640]] * 3)
        g = np.dstack([self.big[y:y + 360, x + 10:x + 650]] * 3)  # 右眼：東西往左 10 像素
        return Frame(seq=1, t_capture=time.monotonic(), left=f, right=g, mock=True)


@pytest.fixture
def body(monkeypatch):
    b = Body()
    monkeypatch.setattr(run, "look", b.look)
    real = run.run
    monkeypatch.setattr(run, "run", lambda *a: real(*a, settle_s=0.1))
    return b


def reports(text):
    return [d for d in map(json.loads, text.splitlines()) if "k" not in d]


def test_pitch_scan_reads_the_tags_then_puts_everything_back(body, capsys):
    run.pitch(body.open, body.ask, (-25, -10, 5))
    got = reports(capsys.readouterr().out)
    assert [r["target_deg"] for r in got] == [-25, -10, 5] and set(got[1]["full"]["left"]["as_is"]["side_px"]) == {"100", "101"}
    assert body.events.count("close") == 1 and body.events[-2:] == ["close", "look"] and body.calls[-1] == (5, 20, 0)


def test_facing_reports_the_setting(body, capsys):
    run.facing(body.open, body.ask, still_frames=4)
    (r,) = reports(capsys.readouterr().out)
    assert r["use"] == {"mirror": False, "swap_eyes": False} and r["print_mirrored"] is False and r["static"]["tags"]["100"]["seen"] == 4
    assert body.events[-2:] == ["close", "look"] and body.calls[-1] == (5, 20, 0)


@pytest.mark.parametrize("how", ["power", "signal"])
def test_trouble_midway_closes_the_camera_and_returns_the_head(body, how):
    if how == "power":
        body.throttled_after = 8
    else:
        body.boom = True
    with pytest.raises(SystemExit):
        run.pitch(body.open, body.ask, (-25, -10, 5))
    assert body.events[-2:] == ["close", "look"] and body.calls[-1] == (5, 20, 0)


def test_a_signal_right_after_opening_still_closes(body, monkeypatch):
    """鏡頭剛開好、還沒開始看就收到信號（A 線指出的缺口）。"""
    def say(k, **v):
        if k == "camera_open":
            raise SystemExit(143)

    monkeypatch.setattr(run, "say", say)
    with pytest.raises(SystemExit):
        run.pitch(body.open, body.ask, (-25,))
    assert body.events[-2:] == ["close", "look"]


def said(text):
    return {d["k"]: d for d in map(json.loads, text.splitlines()) if "k" in d}


def test_failing_to_return_the_head_is_not_reported_as_done(body, monkeypatch, capsys):
    """收尾的 look 失敗：印失敗、不印 head_back；已經收到的數字照樣印。"""
    def look(neck, head, yaw, hold):
        if hold == 1:
            raise SystemExit("look 失敗：mock")
        body.look(neck, head, yaw, hold)

    monkeypatch.setattr(run, "look", look)
    assert run.pitch(body.open, body.ask, (-10,)) is False
    out = capsys.readouterr().out
    assert "head_back_failed" in said(out) and "head_back" not in said(out) and len(reports(out)) == 1


@pytest.mark.parametrize("state, why_not", [({"engaged": False}, "not_engaged"), ({"parked": {"since": 1}}, "parked"), ({"ok": False}, "no_status")])
def test_a_head_that_was_let_go_is_not_lifted_again(body, capsys, state, why_not):
    """途中有人讓頭放鬆或停放：look 會讓 duckd 自動接手，所以收尾不能送。"""
    real = body.read

    def read():
        body.extra = state
        return real()

    body.read = read
    with pytest.raises(SystemExit):
        run.pitch(body.open, body.ask, (-10,))
    assert body.events[-1] == "close" and body.calls[-1][:2] != (5, 20)
    assert said(capsys.readouterr().out)["head_left"]["why"] == why_not


def test_the_talk_pose_comes_from_duckd_when_it_says_so(body):
    body.extra = {"talk_pose_deg": {"neck_pitch": 3.0, "head_pitch": 12.0}}
    assert run.pitch(body.open, body.ask, (-10,)) is True and body.calls[-1] == (3.0, 12.0, 0)


@pytest.mark.parametrize("state", [{"bus_lent": {"holder": "x"}}, {"parked": {"since": 1}},
                                   {"state": {"faults": [], "presence": "idle", "battery": {"voltage_v": 7.3}}}])
def test_not_ready_means_nothing_moves(body, state):
    body.extra = state
    with pytest.raises(SystemExit):
        run.pitch(body.open, body.ask, (-25,))
    assert body.events == []


def test_trouble_before_starting_moves_nothing(body):
    body.throttled_after = 0
    with pytest.raises(SystemExit):
        run.pitch(body.open, body.ask, (-25,))
    assert body.events == []


# ---- 單站腳本：整支當子行程跑，家目錄換成暫存資料夾 ----

FAKE_CTL = """#!{py}
import json, pathlib, sys, time
d = pathlib.Path(__file__).parent; mark = d / "dock"; calls = d / "calls"
a = sys.argv[1:]
if a != ["status"]:
    calls.open("a").write(" ".join(a) + "\\n")
    mark.touch() if "--dock-look" in a else mark.unlink(missing_ok=True)
    sys.exit(0)
dock = mark.exists()
print(json.dumps({{"state": {{"battery": {{"voltage_v": 7.8}}, "faults": [], "presence": "{presence}"}}, "tracks": {{"state": "off"}}, "engaged": True, "bus_lent": False,
  "head": {{"actual_deg": {{"neck_pitch": 0.0, "head_pitch": -10.2 if dock else 20.0, "head_yaw": 0.0}}, "look": {{"last": {{"at": 1.0, "pose": "dock_look", "reached": True}} if dock else None}}}},
  "eyes": {{"ring": "standby", "camera_streaming": False}}}}))
"""
FAKE_PY = """#!{py}
import signal, sys, time
def stop(*_):
    time.sleep({slow}); open("camera_closed", "w").close(); sys.exit(130)
signal.signal(signal.SIGINT, stop); open("camera_ready", "w").close()
{body}
"""


def station(tmp_path, presence="idle", camera='print(\'{"frames": 30}\')', slow=0):
    duck = tmp_path / "duck"
    for path, text in (("duckd/duckd-ctl", FAKE_CTL.format(py=sys.executable, presence=presence)), ("perception-venv/bin/python", FAKE_PY.format(py=sys.executable, body=camera, slow=slow)),
                       ("bin/vcgencmd", "#!/bin/sh\necho throttled=0x0\n")):
        f = duck / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        f.chmod(0o755)
    (duck / "d-line/perception").mkdir(parents=True)
    return subprocess.Popen([sys.executable, str(TOOLS / "dock_tag_station.py"), "far"], env={"HOME": str(tmp_path), "PATH": f"{duck}/bin:/usr/bin:/bin"},
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_station_script(tmp_path):
    """四種情況同時跑：正常、開始前就有人在對話、開鏡頭途中收到停止信號、收尾途中又收到第二個。"""
    good, busy, stopped, twice = (tmp_path / n for n in ("good", "busy", "stopped", "twice"))
    ps = {good: station(good), busy: station(busy, presence="talking"), stopped: station(stopped, camera="time.sleep(60)"),
          twice: station(twice, camera="time.sleep(60)", slow=2)}
    pids, out = {}, {}
    try:
        for d in (stopped, twice):
            for line in ps[d].stdout:
                pids[d] = json.loads(line).get("camera_pid", pids.get(d))
                if "during" in line and (d / "duck/d-line/perception/camera_ready").exists():
                    break
            ps[d].send_signal(signal.SIGTERM)
        time.sleep(0.7)  # 這時正在等鏡頭子行程結束
        ps[twice].send_signal(signal.SIGTERM)
        out = {d: p.communicate(timeout=60) for d, p in ps.items()}
        left = {d: alive(pid) for d, pid in pids.items()}
    finally:
        for p in ps.values():
            p.kill()
            p.wait()
        for pid in pids.values():
            if pid and alive(pid):
                os.kill(pid, signal.SIGKILL)
    calls = lambda d: (d / "duck/duckd/calls").read_text().splitlines()  # noqa: E731
    assert ps[good].returncode == 0, out[good][1]
    assert '\\"frames\\": 30' in out[good][0] and (good / "duck/tag-check/far.log").read_text() == out[good][0]
    assert calls(good)[0] == "head-look --release --dock-look" and calls(good)[-1] == "head-look --release"
    assert ps[busy].returncode == 2 and not (busy / "duck/duckd/calls").exists() and "camera_pid" not in out[busy][0]
    for d in (stopped, twice):
        assert ps[d].returncode == 130 and calls(d)[-1] == "head-look --release", out[d]
        assert (d / "duck/d-line/perception/camera_closed").exists() and left[d] is False  # 鏡頭子行程自己關好、真的結束了
        log = (d / "duck/tag-check/far.log").read_text()
        assert '"release"' in log and '"end"' in log
