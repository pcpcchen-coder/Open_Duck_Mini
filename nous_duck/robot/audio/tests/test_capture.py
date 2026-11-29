"""收音的卡住偵測：用假的「arecord」（python 子行程）模擬開得起來、但沒有資料的麥克風。"""

import sys
import time

import pytest

from duck_audio.capture import ArecordSource, CaptureError, CaptureStalled


def fake(code):
    return [sys.executable, "-c", code]


def test_full_frames_are_read():
    src = ArecordSource(argv=fake("import sys,time\nsys.stdout.buffer.write(b'\\x00'*6400); sys.stdout.flush(); time.sleep(5)"), stall_s=2)
    try:
        f = src.read()
        assert f.shape == (320, 2)
    finally:
        src.close()


def test_open_but_silent_device_raises_stalled_instead_of_blocking():
    """11-29 的情況：arecord 在跑、一直沒有資料。不能卡住不動。"""
    src = ArecordSource(argv=fake("import time; time.sleep(30)"), stall_s=0.3)
    t0 = time.monotonic()
    try:
        with pytest.raises(CaptureStalled, match="0 bytes"):
            src.read()
    finally:
        src.close()
    assert time.monotonic() - t0 < 2


def test_trickle_then_nothing_is_stalled():
    """11-28 的情況：一開始讀到 60 bytes，之後就沒有了。"""
    src = ArecordSource(argv=fake("import sys,time\nsys.stdout.buffer.write(b'\\x00'*60); sys.stdout.flush(); time.sleep(30)"), stall_s=0.3)
    try:
        with pytest.raises(CaptureStalled, match="60 bytes"):
            src.read()
    finally:
        src.close()


def test_process_exit_is_still_a_capture_error():
    src = ArecordSource(argv=fake("import sys; sys.stderr.write('No such device'); sys.exit(1)"), stall_s=2)
    try:
        with pytest.raises(CaptureError) as e:
            src.read()
        assert not isinstance(e.value, CaptureStalled) and "No such device" in str(e.value)
    finally:
        src.close()
