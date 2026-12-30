"""要顯示的內容：檢查 `show` 的參數。錯誤只帶代號與欄位名稱，**不帶內容**（ADR-0040 §10）。"""
from __future__ import annotations

import base64
import binascii
import io
from dataclasses import dataclass, field

from .icons import ICONS

KINDS = ("card", "image", "test")
TITLE_CHARS, LINES, LINE_CHARS = 16, 4, 24
JPEG_BYTES = 44_000  # 和 duck-link 的 photo 相同：base64 後放得進一框 64 KiB
IMAGE_PIXELS = 4_000_000


class ContentError(Exception):
    def __init__(self, cause: str, where: str = ""):
        super().__init__(f"{cause} {where}".strip())
        self.cause, self.where = cause, where


@dataclass(frozen=True)
class Content:
    """repr 不印內容，寫進 log 也不會外流。"""

    kind: str
    title: str = field(default="", repr=False)
    lines: tuple[str, ...] = field(default=(), repr=False)
    icon: str | None = field(default=None, repr=False)
    jpeg: bytes = field(default=b"", repr=False)

    @property
    def size(self) -> int:
        """給 log 用：卡片是字數，圖片是位元組。"""
        return len(self.jpeg) or len(self.title) + sum(map(len, self.lines))


def _text(value, limit: int, where: str) -> str:
    if not isinstance(value, str):
        raise ContentError("bad_content", where)
    text = " ".join("".join(c if c.isprintable() else " " for c in value).split())
    if len(text) > limit:
        raise ContentError("too_long", where)
    return text


def _card(p: dict) -> Content:
    raw = p.get("lines", [])
    if not isinstance(raw, (list, tuple)):
        raise ContentError("bad_content", "lines")
    if len(raw) > LINES:
        raise ContentError("too_long", "lines")
    title = _text(p.get("title", ""), TITLE_CHARS, "title")
    lines = tuple(t for t in (_text(v, LINE_CHARS, "lines") for v in raw) if t)
    if not title and not lines:
        raise ContentError("bad_content", "title")
    icon = p.get("icon")
    if icon is not None and (not isinstance(icon, str) or icon not in ICONS):
        raise ContentError("unknown_icon", "icon")
    return Content("card", title, lines, icon)


def _image(p: dict) -> Content:
    from PIL import Image

    raw = p.get("jpeg_b64")
    if not isinstance(raw, str):
        raise ContentError("bad_image", "jpeg_b64")
    if len(raw) > (JPEG_BYTES + 2) // 3 * 4:
        raise ContentError("too_long", "jpeg_b64")
    try:
        data = base64.b64decode(raw, validate=True)
        with Image.open(io.BytesIO(data), formats=("JPEG",)) as im:  # 只讀檔頭；整張到子行程才解
            w, h = im.size
    except (binascii.Error, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ContentError("bad_image", "jpeg_b64") from None
    if w * h > IMAGE_PIXELS:
        raise ContentError("bad_image", "jpeg_b64")
    return Content("image", jpeg=data)


FIELDS = {"card": {"kind", "title", "lines", "icon"}, "image": {"kind", "jpeg_b64"}, "test": {"kind"}}


def parse(params: dict) -> Content:
    kind = params.get("kind") if isinstance(params, dict) else None
    if not isinstance(kind, str) or kind not in KINDS:
        raise ContentError("bad_content", "kind")
    if set(params) - FIELDS[kind]:
        raise ContentError("bad_content", "params")
    return _card(params) if kind == "card" else _image(params) if kind == "image" else Content("test")
