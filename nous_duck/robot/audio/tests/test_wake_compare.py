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
        c.feed(np.zeros(1600, np.float32), quiet=False)
    assert a.heard == b.heard and len(a.heard) == 50
    s = c.summary("1 m", 2, 5.0)
    assert s["hits"] == {"now": 2, "more": 1} and s["groups"]["now"] == {"HEY_YAZI": 2} and s["reliable"] is True


def test_falling_behind_real_time_is_reported_as_unreliable(monkeypatch):
    monkeypatch.setattr(wc, "SLOW_MS", -1.0)
    c = wc.Compare({"now": FakeEngine(set())})
    c.feed(np.zeros(1600, np.float32), quiet=True)
    assert c.summary("x", 0, 0.1)["reliable"] is False
    assert wc.Compare({}).summary("x", 0, 0)["reliable"] is False  # 一塊都沒收到也不算


def test_trial_starts_from_todays_setting_and_changes_nothing_in_the_service():
    v = dict((x["id"], c) for x, c in wc.load_variants(TRIAL, BASE, "YAZI_EN"))
    assert v["now"] == WakeConfig.load(BASE, only_group="YAZI_EN", threshold_scale=0.7) and v["now"].max_active_paths == 4
    assert v["most"].max_active_paths == 16 and len(v["most"].entries) > len(v["now"].entries)
    only = dict((x["id"], c) for x, c in wc.load_variants(TRIAL, BASE, "HEY_YAZI"))
    assert {e["group"] for e in only["more"].entries} == {"HEY_YAZI"}
    assert "max_active_paths" not in json.loads(BASE.read_text(encoding="utf-8"))


def test_tool_never_writes_files_or_sends_anything():
    names = {n.attr if isinstance(n, ast.Attribute) else n.id for n in ast.walk(ast.parse(TOOL.read_text(encoding="utf-8")))
             if isinstance(n, (ast.Attribute, ast.Name))}
    assert not names & {"open", "write_text", "write_bytes", "save", "tofile", "socket", "sendto", "write_wav", "AplaySink"}


@pytest.mark.skipif(not (MODEL / "tokens.txt").exists(), reason="沒有喚醒模型")
def test_real_engine_accepts_every_variant():
    pytest.importorskip("sherpa_onnx")
    for _, cfg in wc.load_variants(TRIAL, BASE, "YAZI_EN"):
        build_spotter(cfg)
