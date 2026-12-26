"""現場比較工具：假的引擎（mock），另有模型時用真的引擎確認設定檔載得起來。沒有開麥克風，也不是喚醒率。"""

import ast
import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest

from duck_audio.kws import AUDIO_ROOT, MODEL_DIRS, WakeConfig, WakeEvent, build_spotter

TOOL = AUDIO_ROOT / "tools" / "wake_compare.py"
spec = importlib.util.spec_from_file_location("wake_compare", TOOL)
wc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wc)
BASE, TRIAL = AUDIO_ROOT / "config" / "wake_keywords.json", AUDIO_ROOT / "config" / "wake_trial.json"
MODEL = AUDIO_ROOT / "models" / MODEL_DIRS["kws-zh-en"][0]


class FakeEngine:
    def __init__(self, at):
        self.at, self.t, self.heard = at, 0.0, []

    def accept(self, x, quiet=None):
        self.t = round(self.t + 0.1, 1)
        self.heard.append((len(x), quiet))
        return [WakeEvent("K", self.t)] if self.t in self.at else []

    def group_of(self, k):
        return "HEY_YAZI"


def test_every_variant_hears_the_same_audio_and_repeats_count_once():
    a, b = FakeEngine({1.0, 1.5, 4.0}), FakeEngine({4.0})
    c = wc.Compare({"now": a, "more": b})
    for _ in range(50):
        c.feed(np.zeros((1600, 2), np.float32), quiet=False)
    assert a.heard == b.heard and len(a.heard) == 50
    s = c.summary("1 m", 2, 5.0)
    assert s["hits"] == {"now": 2, "more": 1} and s["groups"]["now"] == {"HEY_YAZI": 2} and s["reliable"] is True


def run_with_clock(arrivals, busy=0.0):
    """`arrivals`：每一塊（100 ms 聲音）交給引擎的時刻。"""
    ticks = iter([x for t in arrivals for x in (t, t + busy)])
    c = wc.Compare({"now": FakeEngine(set())}, clock=lambda: next(ticks))
    for _ in arrivals:
        c.feed(np.zeros((1600, 2), np.float32), quiet=True)
    return c.summary("x", 0, len(arrivals) / 10)


def test_only_real_lag_makes_the_result_unreliable():
    bursty = run_with_clock([0.1 * i + (0.06 if i % 3 == 0 else 0) for i in range(1, 60)], busy=0.15)
    assert bursty["reliable"] is True and bursty["late_ms"] == 60 and bursty["mean_chunk_ms"] == 150.0  # 單塊慢、沒有越落越後
    slower = run_with_clock([0.12 * i for i in range(1, 60)])
    assert slower["reliable"] is False and slower["late_ms"] == 1160
    dropped = run_with_clock([0.1 * i + (0.8 if i > 30 else 0) for i in range(1, 60)])  # 中間漏掉 0.8 秒聲音
    assert dropped["reliable"] is False
    assert wc.Compare({}).summary("x", 0, 0)["reliable"] is False  # 一塊都沒收到也不算


def test_missed_calls_are_split_into_no_sound_and_not_recognised():
    """說 3 次：第 1 次有中，第 2 次有聲音但沒中，第 3 次聲音沒進來。"""
    c = wc.Compare({"now": FakeEngine({1.8}), "loose": FakeEngine({1.8})})
    for i in range(500):  # 10 秒，每框 20 ms
        t = i * 0.02
        talking = 1.0 <= t < 1.7 or 4.0 <= t < 4.7
        c.voices.frame(0.1 if talking else 0.001, 0.001, talking or 6.0 <= t < 6.1)  # 6.0 是短促的敲擊聲，不算
        if i % 5 == 4:
            c.feed(np.zeros((1600, 2), np.float32), quiet=not talking)
    s = c.summary("x", 3, 10)
    assert (s["voices"], s["voices_missed_by_all"], s["hits"]["now"]) == (2, 1, 1)
    assert s["level_db"] == -20.0 and s["above_noise_db"] == 40.0


def test_a_variant_can_listen_to_the_unprocessed_channel():
    class Loudness(FakeEngine):
        def accept(self, x, quiet=None):
            self.heard.append(float(x.mean()))
            return []

    a, b = Loudness(()), Loudness(())
    wc.Compare({"now": a, "raw": b}, channels={"raw": 1}).feed(np.tile(np.float32([0.25, 0.5]), (1600, 1)), quiet=False)
    assert (a.heard, b.heard) == ([0.25], [0.5])


def test_now_is_the_service_setting_and_before_is_the_old_one():
    v = dict((x["id"], c) for x, c in wc.load_variants(TRIAL, BASE, "YAZI_EN"))
    assert v["now"] == WakeConfig.load(BASE, only_group="YAZI_EN") and v["now"].max_active_paths == 16
    assert [e["id"] for e in v["before"].entries] == ["HELLO_YAZI", "HEY_YAZI_EN", "HEY_YAZI_ZH"]
    assert v["before"].max_active_paths == 4 and v["before"].entries[0]["threshold"] == 0.105
    assert dict((x["id"], c) for x, c in wc.load_variants(TRIAL, BASE, "YAZI_EN", 0.5))["now"].entries[0]["threshold"] == 0.075
    only = dict((x["id"], c) for x, c in wc.load_variants(TRIAL, BASE, "HEY_YAZI"))
    assert {e["group"] for e in only["more"].entries} == {"HEY_YAZI"}


def test_run_by_hand_uses_the_shared_microphone(monkeypatch, capsys):
    """手動跑沒有服務單元的環境變數：要開 duck_mic，不能去搶 plughw。"""
    from duck_audio import capture

    opened = {}

    class Mic:
        def __init__(self, device):
            opened.update(device=device, conf=wc.os.environ["ALSA_CONFIG_PATH"])

        def read(self):
            return np.zeros((320, 2), np.float32)

        def close(self):
            opened["closed"] = True

    monkeypatch.delenv("DUCK_MIC_DEVICE", raising=False)
    monkeypatch.setenv("ALSA_CONFIG_PATH", "x")  # 測完還原
    monkeypatch.delenv("ALSA_CONFIG_PATH")
    monkeypatch.setattr(capture, "ArecordSource", Mic)
    monkeypatch.setattr(wc, "build_spotter", lambda cfg, models: None)
    monkeypatch.setattr(wc, "WakeEngine", lambda cfg, spotter: FakeEngine(set()))
    monkeypatch.setattr(wc.sys, "argv", ["wake_compare.py", "--label", "x", "--seconds", "0.05"])
    assert wc.main() == 0
    assert opened["device"] == "duck_mic" and opened["closed"]
    conf = Path(opened["conf"].split(":")[1])
    assert conf.is_file() and "pcm.duck_mic " in conf.read_text(encoding="utf-8")
    assert "麥克風：duck_mic" in capsys.readouterr().out


def test_tool_never_writes_files_or_sends_anything():
    names = {n.attr if isinstance(n, ast.Attribute) else n.id for n in ast.walk(ast.parse(TOOL.read_text(encoding="utf-8")))
             if isinstance(n, (ast.Attribute, ast.Name))}
    assert not names & {"open", "write_text", "write_bytes", "save", "tofile", "socket", "sendto", "write_wav", "AplaySink"}


@pytest.mark.skipif(not (MODEL / "tokens.txt").exists(), reason="沒有喚醒模型")
def test_real_engine_accepts_every_variant():
    pytest.importorskip("sherpa_onnx")
    for _, cfg in wc.load_variants(TRIAL, BASE, "YAZI_EN"):
        build_spotter(cfg)
