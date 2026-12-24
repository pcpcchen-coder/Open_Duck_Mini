"""眼睛平時／休息時的幀率（2026-12-24 使用者要求）：設定頁這一端的 schema 與狀態整理。

duckd 那端（套用、休息判斷、插播時用哪個值）在 `robot/duckd/tests/test_eyes_fps_rest.py`。驗證層級：單元測試。
"""
from duck_settings import status
from duck_settings.schema import BY_KEY


def test_normal_fps_keeps_key_and_is_relabelled():
    s = BY_KEY["eyes.fps"]  # 同一個 key：使用者已存的值照樣有效
    assert s.label == "平時每秒畫幾幀"
    assert (s.type, s.default, s.min, s.max, s.consumer) == ("int", 15, 2, 20, "duckd")
    assert not s.advanced  # 使用者要自己調，放在外面


def test_rest_fps_setting():
    s = BY_KEY["eyes.fps_rest"]
    assert s.label == "休息時每秒畫幾幀"
    assert (s.type, s.default, s.min, s.max, s.consumer) == ("int", 5, 2, 20, "duckd")
    assert s.writable and not s.advanced
    assert "暫定" in s.basis
    assert "沒有量測數字" in s.description  # 耗電的關係是使用者觀察到的，照實寫


def test_fps_range_matches_duckd_eyes_output():
    """設定頁的範圍和 duckd EyesOutput.FPS_RANGE 一致（duckd 那層再夾一次）。"""
    import re
    from pathlib import Path
    src = (Path(__file__).resolve().parents[2] / "duckd" / "duckd" / "eyes_out.py").read_text(encoding="utf-8")
    lo, hi = map(float, re.search(r"FPS_RANGE = \(([\d.]+), ([\d.]+)\)", src).groups())
    for key in ("eyes.fps", "eyes.fps_rest"):
        assert (BY_KEY[key].min, BY_KEY[key].max) == (lo, hi)
    assert float(re.search(r"FPS_REST_DEFAULT = ([\d.]+)", src).group(1)) == BY_KEY["eyes.fps_rest"].default


def test_eyes_panel_passes_fps_through():
    ep = status._eyes_panel({"panel": "gc9a01", "fps_target": 5.0, "fps_actual": 4.9, "fps_mode": "rest"})
    assert (ep["fps_target"], ep["fps_actual"], ep["fps_mode"]) == (5.0, 4.9, "rest")


def test_eyes_panel_without_fps_reports_none():
    """舊版 duckd 或還沒送出畫面：不編數字。"""
    ep = status._eyes_panel({"panel": "virtual_png", "fps_mode": "sleep", "fps_actual": True})
    assert ep["fps_mode"] is None and ep["fps_actual"] is None and ep["fps_target"] is None
    assert status._eyes_panel(None) is None
