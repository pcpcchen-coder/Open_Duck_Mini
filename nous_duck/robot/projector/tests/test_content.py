"""內容檢查：錯誤只帶代號與欄位，不帶內容。"""
import base64
import io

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
