"""自動眨眼開關（eyes.auto_blink）：設定頁這一端的 schema 與存檔。驗證層級：單元測試。

duckd 那端在 `robot/duckd/tests/test_eyes_auto_blink.py`。
"""
from duck_settings.schema import BY_KEY
from duck_settings.store import Store


def test_schema():
    s = BY_KEY["eyes.auto_blink"]
    assert (s.type, s.default, s.consumer, s.apply, s.writable, s.blocked_by) == ("bool", True, "duckd", "live", True, BY_KEY["eyes.fps"].blocked_by)
    assert "眨單眼" in s.description  # 關掉後還會動的要寫清楚
    assert not s.advanced
    for key in ("eyes.auto_blink", "eyes.fps_rest"):  # 低幀率的代價兩邊都要寫
        assert "0.2 秒" in BY_KEY[key].description and "0.5 秒" in BY_KEY[key].description


def test_can_be_saved_from_the_web(tmp_path):
    st = Store(tmp_path)
    assert st.load().values["eyes.auto_blink"] is True
    st.apply({"eyes.auto_blink": False}, "web")
    assert Store(tmp_path).load().values["eyes.auto_blink"] is False
