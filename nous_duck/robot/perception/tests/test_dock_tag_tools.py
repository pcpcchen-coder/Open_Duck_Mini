"""鴨子上跑的兩支標籤檢查腳本（假的頭、假鏡頭、假 duckd-ctl；mock，沒有上 Pi）。"""

from __future__ import annotations

import json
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
                "head": {"actual_deg": {"neck_pitch": 0.0, "head_pitch": self.now[0], "head_yaw": self.now[1], "head_roll": 0.0}, "actual_t": self.t}}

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
    print("closed", flush=True); sys.exit(130)
signal.signal(signal.SIGINT, stop)
{body}
"""


def station(tmp_path, presence="idle", camera='print(\'{"frames": 30}\')'):
    duck = tmp_path / "duck"
    for path, text in (("duckd/duckd-ctl", FAKE_CTL.format(py=sys.executable, presence=presence)), ("perception-venv/bin/python", FAKE_PY.format(py=sys.executable, body=camera)),
                       ("bin/vcgencmd", "#!/bin/sh\necho throttled=0x0\n")):
        f = duck / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        f.chmod(0o755)
    (duck / "d-line/perception").mkdir(parents=True)
    return subprocess.Popen([sys.executable, str(TOOLS / "dock_tag_station.py"), "far"], env={"HOME": str(tmp_path), "PATH": f"{duck}/bin:/usr/bin:/bin"},
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def test_station_script(tmp_path):
    """三種情況同時跑：正常、開始前就有人在對話、開鏡頭途中收到停止信號。"""
    good, busy, stopped = (tmp_path / n for n in ("good", "busy", "stopped"))
    a, b, c = station(good), station(busy, presence="talking"), station(stopped, camera="time.sleep(30)")
    try:
        for line in c.stdout:
            if "during" in line:
                break
        c.send_signal(signal.SIGTERM)
        out = {n: p.communicate(timeout=40) for n, p in (("a", a), ("b", b), ("c", c))}
    finally:
        for p in (a, b, c):
            p.kill()
            p.wait()
    assert a.returncode == 0, out["a"][1]
    assert '\\"frames\\": 30' in out["a"][0] and (good / "duck/tag-check/far.log").read_text() == out["a"][0]
    calls = (good / "duck/duckd/calls").read_text().splitlines()
    assert calls[0] == "head-look --release --dock-look" and calls[-1] == "head-look --release"
    assert b.returncode == 2 and not (busy / "duck/duckd/calls").exists() and "camera_pid" not in out["b"][0]
    assert c.returncode == 130 and (stopped / "duck/duckd/calls").read_text().splitlines()[-1] == "head-look --release"
