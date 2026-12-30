"""節慶圖示開關（eyes.festive）：設定頁這一端的 schema 與存檔。驗證層級：單元測試。

什麼時候顯示在 `robot/duckd/tests/test_festive_eyes.py`，節日表與圖示在 `robot/eyes/tests/test_festive.py`。
"""
from duck_settings.schema import BY_KEY
from duck_settings.store import Store


def test_schema_text_matches_the_code():
    from duck_eyes import festive

    s = BY_KEY["eyes.festive"]
    assert (s.type, s.default, s.consumer, s.apply, s.writable, s.advanced) == ("bool", True, "duckd", "live", True, False)
    for name in festive.FESTIVALS.values():
        assert name in s.description, name
    assert f"存到 {max(festive.LUNAR_DATES)} 年" in s.description


def test_can_be_saved_from_the_web(tmp_path):
    st = Store(tmp_path)
    assert st.load().values["eyes.festive"] is True
    st.apply({"eyes.festive": False}, "web")
    assert Store(tmp_path).load().values["eyes.festive"] is False
