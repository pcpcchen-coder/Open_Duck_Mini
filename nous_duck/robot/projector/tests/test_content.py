"""內容檢查：錯誤只帶代號與欄位，不帶內容。"""
import base64
import io
import json
from pathlib import Path

import pytest
from duck_projector.content import JPEG_BYTES, ContentError, parse
from PIL import Image

SECRET = "這是不能外流的字"


def jpeg(size=(64, 48), fmt="JPEG"):
    buf = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buf, fmt, optimize=True)
    return base64.b64encode(buf.getvalue()).decode()


def test_card_is_cleaned():
    c = parse({"kind": "card", "title": " 晚\n餐 ", "lines": ["六點半", "  "], "icon": "clock"})
    assert (c.title, c.lines, c.icon) == ("晚 餐", ("六點半",), "clock")


@pytest.mark.parametrize("params,cause", [
    (None, "bad_content"), ({}, "bad_content"), ({"kind": "video"}, "bad_content"), ({"kind": ["card"]}, "bad_content"),
    ({"kind": "card"}, "bad_content"), ({"kind": "card", "title": " "}, "bad_content"),
    ({"kind": "card", "title": "字" * 17}, "too_long"), ({"kind": "card", "lines": ["字" * 25]}, "too_long"),
    ({"kind": "card", "lines": ["a"] * 5}, "too_long"), ({"kind": "card", "lines": "abc"}, "bad_content"),
    ({"kind": "card", "title": "a", "icon": "nope"}, "unknown_icon"), ({"kind": "card", "title": "a", "icon": []}, "unknown_icon"),
    ({"kind": "card", "title": "a", "hold_s": 5}, "bad_content"),  # 停留時間是設定，不在指令裡
    ({"kind": "test", "title": "a"}, "bad_content"),
    ({"kind": "image"}, "bad_image"), ({"kind": "image", "jpeg_b64": "@@@"}, "bad_image"),
    ({"kind": "image", "jpeg_b64": base64.b64encode(b"hello").decode()}, "bad_image"),
    ({"kind": "image", "jpeg_b64": jpeg(fmt="PNG")}, "bad_image"),
    ({"kind": "image", "jpeg_b64": "A" * (JPEG_BYTES * 2)}, "too_long"),
])
def test_rejected(params, cause):
    with pytest.raises(ContentError) as e:
        parse(params)
    assert e.value.cause == cause


SHARED = Path(__file__).resolve().parents[3] / "protocol" / "examples" / "show-text.json"


@pytest.mark.parametrize("sample", json.loads(SHARED.read_text(encoding="utf-8"))["samples"], ids=lambda s: s["why"])
def test_length_is_counted_like_the_protocol_says(sample, monkeypatch):
    """兩端共用的範例：剛好放得下的不說太長，少一格就太長。"""
    n = sample["code_points"]
    for limit, too_long in ((n, False), (n - 1, True)):
        monkeypatch.setattr("duck_projector.content.LINE_CHARS", limit)
        try:
            parse({"kind": "card", "title": "a", "lines": [sample["text"]]})
            cause = None
        except ContentError as exc:
            cause = exc.cause
        assert (cause == "too_long") is too_long


@pytest.mark.parametrize("text", ["\u200d", "好\ufe0f", "\ud800", "a\u202eb", "\ue000", "x\u0338"])
def test_invisible_or_undefined_characters_are_refused(text):
    with pytest.raises(ContentError) as e:
        parse({"kind": "card", "title": text})
    assert (e.value.cause, e.value.where) == ("unsupported_char", "title")


def test_composed_forms_are_the_same():
    assert parse({"kind": "card", "title": "cafe\u0301"}).title == "café"


def test_huge_picture_is_refused_from_its_header():
    raw = jpeg((3000, 2000))
    assert len(raw) < JPEG_BYTES * 4 // 3  # 檔案不大，解開很大
    with pytest.raises(ContentError, match="bad_image"):
        parse({"kind": "image", "jpeg_b64": raw})


def test_nothing_leaks_the_content():
    c = parse({"kind": "card", "title": SECRET[:8], "lines": [SECRET]})
    assert SECRET[:4] not in repr(c) and c.size == 16
    for bad in ({"kind": "card", "title": SECRET * 5}, {"kind": "card", "title": "a", "icon": SECRET}, {"kind": "image", "jpeg_b64": SECRET}):
        with pytest.raises(ContentError) as e:
            parse(bad)
        assert SECRET[:4] not in repr(e.value) + str(e.value) + repr(e.value.__cause__)
