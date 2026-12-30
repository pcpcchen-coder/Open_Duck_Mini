"""投影分區：schema 和 `duck_projector` 一致、系統狀態、投測試圖與關掉。驗證層級：單元測試（假的 duckd）。"""
import sys
from pathlib import Path

import pytest

from duck_settings import status
from duck_settings.schema import BY_KEY, SETTINGS
from test_moves_server import duck  # noqa: F401

sys.path.append(str(Path(__file__).resolve().parents[2] / "projector"))
from duck_projector.settings import CHOICES, RANGES, Settings  # noqa: E402

KEYS = [s.key for s in SETTINGS if s.section == "projector"]
VIEW = {"ready": True, "on": True, "kind": "test", "request_id": None, "power_off_failed": False, "hdmi": "connected", "power": "unknown",
        "mock": False, "enabled": True, "phase": "showing", "last_error": None, "why": None, "last_error_text": None}


def test_schema_matches_the_projector_module():
    defaults = Settings().to_values()
    assert set(KEYS) == set(defaults)
    for key in KEYS:
        s, name = BY_KEY[key], key.split(".")[1]
        assert s.default == defaults[key], key
        if name in RANGES:
            assert (s.min, s.max) == RANGES[name], key
        if name in CHOICES:
            assert [v for v, _ in s.choices] == [str(v) for v in CHOICES[name]], key
    assert BY_KEY["projector.enabled"].default is False
    edges = {k: (BY_KEY[k].max if BY_KEY[k].type in ("number", "int") else BY_KEY[k].choices[-1][0] if BY_KEY[k].choices else True) for k in KEYS}
    assert Settings.from_values(edges).to_values() == edges  # 設定頁存得進去的，鴨子都收


def test_status_only_passes_known_fields():
    assert status._projector(None) == {"supported": True, "enabled_in_duckd": False}
    v = status._projector({**VIEW, "title": "SECRET"})
    assert v["on"] and v["phase_label"] == "顯示中" and v["kind_label"] == "測試圖" and v["hdmi_label"] == "有裝置" and "SECRET" not in str(v)
    assert status._projector({"phase": 3, "hdmi": None})["phase_label"] == "不知道"


@pytest.mark.parametrize("fake, want", [
    ({}, {"supported": False}),
    ({"projector": None}, {"supported": True, "enabled_in_duckd": False}),
])
def test_old_duckd_and_no_flag_are_told_apart(served, duck, fake, want):  # noqa: F811
    c, _ = served(duckd_sockets=(duck.path,))
    duck.projector = fake
    assert c.call("/api/state")[1]["duckd"]["projector"] == want


def test_buttons(served, duck):  # noqa: F811
    c, _ = served(duckd_sockets=(duck.path,))
    duck.projector = {"projector": VIEW, "reply": {"ok": True, "expect_s": 40.0}}
    code, r = c.call("/api/projector", {"action": "test"})
    assert code == 200 and "40 秒" in r["message"] and "請看地面" in r["message"]
    duck.projector["reply"] = {"ok": True, "was_on": True}
    assert "關掉了" in c.call("/api/projector", {"action": "off"})[1]["message"]
    duck.projector["reply"] = {"ok": True, "was_on": False}
    assert "本來就關著" in c.call("/api/projector", {"action": "off"})[1]["message"]
    assert [q["action"] for q in duck.requests if q.get("cmd") == "projector"] == ["test", "off", "off"]
    duck.projector["reply"] = {"ok": True, "was_on": True, "projector": {**VIEW, "ir": True}}
    assert "不知道投影機有沒有收到" in c.call("/api/projector", {"action": "off"})[1]["message"]
    duck.projector["reply"] = {"ok": True}
    assert "請看投影機" in c.call("/api/projector", {"action": "ir-power"})[1]["message"]
    duck.projector["reply"] = {"ok": False, "cause": "hdmi_disconnected", "error": "HDMI 沒有偵測到投影機"}
    code, r = c.call("/api/projector", {"action": "test"})
    assert code == 409 and r["error"] == "HDMI 沒有偵測到投影機"
    duck.projector["reply"] = {"ok": False, "error": "unknown cmd 'projector'"}
    code, r = c.call("/api/projector", {"action": "test"})
    assert code == 503 and "舊版" in r["error"]
    assert c.call("/api/projector", {"action": "on"})[0] == 400


def test_without_duckd(served):  # noqa: F811
    c, _ = served()
    code, r = c.call("/api/projector", {"action": "off"})
    assert code == 503 and "沒在跑" in r["error"]
