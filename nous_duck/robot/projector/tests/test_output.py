"""畫面記憶體與 HDMI 偵測：用一般檔案和假的 ioctl。不是真的 HDMI。"""
import struct

import pytest
from duck_projector.output import FBIOBLANK, FBIOGET_VSCREENINFO, FbScreen, ScreenError, SysfsHdmi
from PIL import Image


def fb(tmp_path, w=8, h=4, bpp=32, red=16, stride=None, yoffset=0):
    stride = stride or w * bpp // 8
    dev, sysfs = tmp_path / "fb0", tmp_path / "sys"
    sysfs.mkdir()
    (sysfs / "stride").write_text(f"{stride}\n")
    dev.write_bytes(b"\xee" * stride * h * (2 if yoffset else 1))
    calls = []

    def ioctl(fd, req, arg):
        calls.append((req, arg if req == FBIOBLANK else None))
        v = [0] * 40
        v[0], v[1], v[5], v[6], v[8] = w, h, yoffset, bpp, red
        return struct.pack("40I", *v)

    return FbScreen(str(dev), str(sysfs), ioctl), dev, calls


def test_shows_verifies_and_goes_black(tmp_path):
    s, dev, calls = fb(tmp_path)
    s.start()
    assert s.size == (8, 4) and set(dev.read_bytes()) == {0}
    s.show(Image.new("RGB", (8, 4), (1, 2, 3)))
    assert dev.read_bytes()[:3] == bytes((3, 2, 1))  # BGRX
    s.stop()
    s.stop()  # 可以重複叫
    assert set(dev.read_bytes()) == {0}
    assert calls == [(FBIOGET_VSCREENINFO, None), (FBIOBLANK, 0), (FBIOBLANK, 4)]


def test_padding_and_offset_are_respected(tmp_path):
    s, dev, _ = fb(tmp_path, stride=40, yoffset=4)
    s.start()
    s.show(Image.new("RGB", (8, 4), (255, 255, 255)))
    raw = dev.read_bytes()
    assert set(raw[:160]) == {0xEE}  # 前一頁沒動
    for y in range(4):
        r = raw[160 + y * 40 : 200 + y * 40]
        assert r[:3] == b"\xff\xff\xff" and r[32:] == b"\xee" * 8


def test_rgb565(tmp_path):
    s, dev, _ = fb(tmp_path, bpp=16, red=11)
    s.start()
    for rgb in ((255, 0, 0), (0, 255, 0), (0, 0, 255), (77, 150, 201)):
        s.show(Image.new("RGB", (8, 4), rgb))
        want = (rgb[0] >> 3) << 11 | (rgb[1] >> 2) << 5 | rgb[2] >> 3
        assert dev.read_bytes() == struct.pack("<H", want) * 32


@pytest.mark.parametrize("kw", [{"bpp": 24}, {"red": 8}, {"w": 0, "stride": 32}, {"stride": 8}])
def test_unknown_format_is_refused_untouched(tmp_path, kw):
    s, dev, _ = fb(tmp_path, **kw)
    with pytest.raises(ScreenError) as e:
        s.start()
    assert e.value.cause == "screen_unavailable" and set(dev.read_bytes()) == {0xEE}


def test_missing_device(tmp_path):
    s = FbScreen(str(tmp_path / "nope"), str(tmp_path))
    assert not s.available()
    with pytest.raises(ScreenError):
        s.start()
    with pytest.raises(ScreenError, match="還沒打開"):
        s.show(None)


def test_readback_mismatch(tmp_path, monkeypatch):
    s, _, _ = fb(tmp_path)
    s.start()
    monkeypatch.setattr(s, "_read", lambda: b"\x07" * 128)
    with pytest.raises(ScreenError) as e:
        s.show(Image.new("RGB", (8, 4)))
    assert e.value.cause == "screen_write_failed"


def test_hdmi_status(tmp_path):
    h = SysfsHdmi(tmp_path)
    assert h.status() == "unknown"
    for n, v in ((1, "disconnected"), (2, "disconnected")):
        d = tmp_path / f"card1-HDMI-A-{n}"
        d.mkdir()
        (d / "status").write_text(v + "\n")
    assert h.status() == "disconnected"
    (tmp_path / "card1-HDMI-A-2" / "status").write_text("connected\n")
    assert h.status() == "connected"
    (tmp_path / "card1-HDMI-A-2" / "status").write_text("unknown\n")
    (tmp_path / "card1-HDMI-A-1" / "status").write_text("unknown\n")
    assert h.status() == "unknown"
