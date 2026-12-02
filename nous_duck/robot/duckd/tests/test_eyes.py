"""眼睛輸出：duck_eyes 接進 duckd、虛擬面板出 PNG、capabilities.eyes 的誠實回報。"""
import struct
import zlib

import numpy as np
import pytest
from conftest import make_harness

from duckd.eyes_out import EyesOutput, encode_png


def test_png_encoder_roundtrip():
    img = (np.arange(4 * 6 * 3) % 251).astype(np.uint8).reshape(4, 6, 3)
    data = encode_png(img)
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    w, h, depth, ctype = struct.unpack(">IIBB", data[16:26])
    assert (w, h, depth, ctype) == (6, 4, 8, 2)
    idat_len = struct.unpack(">I", data[33:37])[0]
    raw = zlib.decompress(data[41 : 41 + idat_len])
    rows = [raw[i * 19 + 1 : (i + 1) * 19] for i in range(4)]
    assert b"".join(rows) == img.tobytes()


def test_virtual_panel_writes_both_eyes(tmp_path):
    eyes = EyesOutput(tmp_path / "eyes.png")
    left, right = eyes.render_once()
    assert left.shape == right.shape == (240, 240, 3) and left.dtype == np.uint8
    eyes.write_panel(left, right)
    data = (tmp_path / "eyes.png").read_bytes()
    assert struct.unpack(">II", data[16:24]) == (240 * 2 + 16, 240)
    assert eyes.stats()["frames"] == 1 and eyes.stats()["render_ms_median"] > 0
    assert eyes.panel_kind == "virtual_png"


def test_eyes_capability_is_never_available_without_real_panels(tmp_path):
    h = make_harness(eyes=EyesOutput(tmp_path / "eyes.png"))
    cap = h.sent[0]["capabilities"]["eyes"]
    assert cap["status"] == "mock" and "virtual" in cap["reason"]
    assert "happy" in h.sent[0]["expressions"] and "low_battery" not in h.sent[0]["expressions"]
    assert make_harness().sent[0]["capabilities"]["eyes"]["status"] == "unsupported"


def test_express_policy_and_duration(tmp_path):
    eyes = EyesOutput(None)
    h = make_harness(eyes=eyes)
    assert h.cmd("express", {"expression": "happy", "duration_s": 0.2})["status"] == "accepted"
    assert h.cmd("status")["data"]["expression"] == "happy"
    # 代表鴨子實際狀態的表情，Nous 叫不出來
    assert h.cmd("express", {"expression": "low_battery"})["reason"] == "unsupported"
    assert h.cmd("express", {"expression": "charging"})["reason"] == "unsupported"
    assert h.cmd("express", {"expression": "no_such_face"})["reason"] == "unknown_name"
    import time

    time.sleep(0.25)
    assert eyes.expression == "neutral"  # 到期回到 presence 的表情


def test_presence_drives_expression_and_status_ring_uses_real_state(tmp_path):
    eyes = EyesOutput(None)
    h = make_harness(eyes=eyes)
    h.cmd("presence", {"state": "listening"})
    h.tick()
    assert eyes.expression == "listening" and eyes._device.conversation_active is True
    assert eyes._device.camera_streaming is False  # 沒有鏡頭：狀態環不會是青色
    h.cmd("presence", {"state": "speaking", "speech_level": 0.7})
    h.tick()
    assert eyes.expression == "speaking" and eyes._audio_level == pytest.approx(0.7)
    h.cmd("presence", {"state": "sleeping"})
    h.tick()
    assert eyes.expression == "sleeping" and eyes._device.conversation_active is False
    h.core.local_estop("test", h.t)
    h.tick()
    assert eyes._device.needs_help is True
    # 斷線：對話狀態環熄掉
    h.core.local_clear_estop()
    h.cmd("presence", {"state": "listening"})
    h.heartbeats = False
    h.run(2.0)
    assert eyes._device.conversation_active is False and eyes.expression == "neutral"
    left, right = eyes.render_once()
    assert left.any()


class FakePanels:
    """假的實體螢幕（同 duck_eyes.gc9a01.EyePanels 的 show／close／last_sent）。"""

    def __init__(self, fail_on_show=False):
        self.shown, self.closed, self.last_sent, self.fail = [], False, None, fail_on_show

    def show(self, left, right):
        if self.fail:
            raise OSError("spi gone")
        import time

        self.shown.append((left.copy(), right.copy()))
        self.last_sent = time.monotonic()
        return 0

    def close(self):
        self.closed = True


def test_hardware_panels_get_frames_and_capability_is_degraded_not_available(tmp_path):
    hw = FakePanels()
    eyes = EyesOutput(tmp_path / "eyes.png", hardware=hw)
    assert eyes.panel_kind == "gc9a01"
    eyes.show(*eyes.render_once())
    assert len(hw.shown) == 1 and hw.shown[0][0].shape == (240, 240, 3)
    assert (tmp_path / "eyes.png").exists()  # 預覽照寫
    st = eyes.stats()
    assert st["panel"] == "gc9a01" and "send_ms_median" in st and st["last_sent_age_s"] >= 0
    cap = make_harness(eyes=eyes).sent[0]["capabilities"]["eyes"]
    assert cap["status"] == "degraded" and "no pixel readback" in cap["reason"]  # 沒有回讀，不說 available
    eyes.stop()
    assert hw.closed


def test_png_preview_is_throttled_when_hardware_present(tmp_path):
    eyes = EyesOutput(tmp_path / "eyes.png", hardware=FakePanels())
    l, r = eyes.render_once()
    eyes.show(l, r)
    (tmp_path / "eyes.png").unlink()
    eyes.show(l, r)  # 同一秒內：不再寫 PNG
    assert not (tmp_path / "eyes.png").exists()


def test_send_failure_drops_to_virtual_panel_and_reports_why(tmp_path):
    hw = FakePanels(fail_on_show=True)
    eyes = EyesOutput(tmp_path / "eyes.png", fps=50, hardware=hw)
    eyes.start()
    import time

    end = time.monotonic() + 3
    while eyes.hardware is not None and time.monotonic() < end:
        time.sleep(0.02)
    eyes.stop()
    assert eyes.panel_kind == "virtual_png" and hw.closed
    assert "spi gone" in eyes.hardware_error and "spi gone" in eyes.stats()["hardware_error"]
    cap = make_harness(eyes=eyes).sent[0]["capabilities"]["eyes"]
    assert cap["status"] == "mock" and "failed" in cap["reason"]


def test_expression_change_reaches_hardware_panels(tmp_path):
    """presence（語音工作階段）改變時，下一幀送到實體螢幕的畫面跟著變。"""
    hw = FakePanels()
    eyes = EyesOutput(None, hardware=hw)
    h = make_harness(eyes=eyes)
    eyes.show(*eyes.render_once())
    h.cmd("presence", {"state": "thinking"})
    assert eyes.expression == "thinking"
    eyes.show(*eyes.render_once())
    assert not np.array_equal(hw.shown[0][0], hw.shown[1][0])


def test_render_and_send_overlap_without_piling_up(tmp_path):
    """傳送慢（每幀 80 ms）時：渲染和傳送重疊，幀率接近 1/80ms；渲染最多領先一兩幀，不堆積。"""
    import time

    class SlowPanels(FakePanels):
        def show(self, left, right):
            time.sleep(0.08)
            return super().show(left, right)

    hw = SlowPanels()
    eyes = EyesOutput(None, fps=50, hardware=hw)
    eyes.start()
    time.sleep(1.0)
    eyes.stop()
    sent = len(hw.shown)
    assert sent >= 9  # 不重疊的話是 1 / (80 ms＋渲染時間)
    assert eyes.frames - sent <= 3 and hw.closed


def test_brightness_dims_frames_and_is_clamped(tmp_path):
    eyes = EyesOutput(None)
    full, _ = eyes.render_once()
    eyes.set_brightness(0.5)
    half, _ = eyes.render_once()
    bright = full > 40
    assert bright.any()
    ratio = half[bright].astype(float) / full[bright]
    assert 0.45 < ratio.mean() < 0.55
    eyes.set_brightness(0.0)
    assert eyes.brightness == 0.1  # 夾限：不會全黑看起來像壞掉
    eyes.set_fps(100)
    assert eyes.fps == 20.0


def test_settings_page_values_reach_eyes_and_are_reported(tmp_path):
    eyes = EyesOutput(None)
    h = make_harness(eyes=eyes)
    applied = h.core.apply_settings({"eyes.brightness": 0.4, "eyes.fps": 8})
    assert eyes.brightness == 0.4 and eyes.fps == 8.0
    assert applied["eyes.brightness"] == 0.4 and applied["eyes.fps"] == 8
    assert "eyes.fps" not in make_harness().core.settings_applied()  # 沒有眼睛就不回報「已生效」


def test_fps_change_takes_effect_while_running():
    import time

    hw = FakePanels()
    eyes = EyesOutput(None, fps=20, hardware=hw)
    eyes.start()
    time.sleep(1.0)
    fast = len(hw.shown)
    eyes.set_fps(4)
    time.sleep(0.3)
    n0 = len(hw.shown)
    time.sleep(1.5)
    slow = len(hw.shown) - n0
    st = eyes.stats()
    eyes.stop()
    assert fast >= 10 and slow <= 8, (fast, slow)
    assert st["fps_target"] == 4.0


def test_ring_style_settings_reach_eyes_and_camera_ring_is_unaffected(tmp_path):
    import numpy as np
    from duck_eyes.render import ring_mask
    from duck_eyes.status import CAMERA_MIN_LEVEL, CYAN

    eyes = EyesOutput(None)
    h = make_harness(eyes=eyes)
    vals = {"eyes.ring.width": 15, "eyes.ring.level": 0.3, "eyes.ring.palette": "warm",
            "eyes.ring.conversation": "solid", "eyes.ring.standby": "off", "eyes.brightness": 0.1}
    applied = h.core.apply_settings(vals)
    assert {k: applied[k] for k in vals} == vals
    assert eyes.stats()["ring_style"]["eyes.ring.palette"] == "warm"
    left, _ = eyes.render_once()
    assert eyes.ring == "standby_off" and left[ring_mask(15)].max() == 0  # 鏡頭沒開、待機外環關掉
    eyes.set_device(camera_streaming=True, conversation_active=False, needs_help=False)
    left, _ = eyes.render_once()
    px = left[ring_mask(15)].astype(float).mean(axis=0) / 255
    assert eyes.ring == "camera_on" and np.allclose(px, np.array(CYAN) * CAMERA_MIN_LEVEL, atol=0.01)
    assert "eyes.ring.width" not in make_harness().core.settings_applied()


def test_bad_ring_values_from_settings_file_fall_back():
    eyes = EyesOutput(None)
    h = make_harness(eyes=eyes)
    applied = h.core.apply_settings({"eyes.ring.width": 1, "eyes.ring.palette": "cyan", "eyes.ring.level": "x"})
    assert applied["eyes.ring.width"] == 7 and applied["eyes.ring.palette"] == "standard" and applied["eyes.ring.level"] == 1.0


class ReinitPanels(FakePanels):
    def __init__(self, fail_reinit=False):
        super().__init__()
        self.reinit_calls, self.fail_reinit = [], fail_reinit

    def reinit(self, hard=False):
        if self.fail_reinit:
            raise OSError("spi gone during reinit")
        self.reinit_calls.append(hard)


def test_panels_are_soft_reinitialized_every_refresh_s(tmp_path, monkeypatch):
    """面板沒有回讀：控制器被重置（11-29 實機黑屏、背光亮）看不出來，所以定期重送初始化（軟：不拉 RES）。"""
    import duckd.eyes_out as eo

    now = [1000.0]
    monkeypatch.setattr(eo.time, "monotonic", lambda: now[0])
    hw = ReinitPanels()
    eyes = EyesOutput(None, hardware=hw)
    frame = eyes.render_once()
    eyes.show(*frame)
    assert hw.reinit_calls == []  # 剛開螢幕時已經初始化過
    now[0] += eo.REFRESH_S - 0.1
    eyes.show(*frame)
    assert hw.reinit_calls == []
    now[0] += 0.2
    eyes.show(*frame)
    assert hw.reinit_calls == [False]
    eyes.show(*frame)
    assert hw.reinit_calls == [False]  # 重新起算
    st = eyes.stats()
    assert st["panel_reinits"] == {"auto": 1, "auto_hard": 0, "manual": 0} and st["refresh_s"] == eo.REFRESH_S


def test_manual_reinit_is_hard_by_default_and_refresh_can_be_turned_off(tmp_path, monkeypatch):
    import duckd.eyes_out as eo

    now = [0.0]
    monkeypatch.setattr(eo.time, "monotonic", lambda: now[0])
    hw = ReinitPanels()
    eyes = EyesOutput(None, hardware=hw)
    eyes.set_refresh_s(0)
    eyes.set_hard_refresh_s(0)
    frame = eyes.render_once()
    now[0] += 10_000
    eyes.show(*frame)
    assert hw.reinit_calls == []  # 0＝不定期做
    eyes.request_panel_reinit()
    eyes.request_panel_reinit(hard=False)  # 硬的要求不會被後來的軟要求蓋掉
    now[0] += 0.1
    eyes.show(*frame)
    assert hw.reinit_calls == [True]
    assert eyes.stats()["panel_reinits"] == {"auto": 0, "auto_hard": 0, "manual": 1}
    eyes.set_refresh_s(1)
    assert eyes.refresh_s == 5.0  # 夾在範圍內


def test_reinit_failure_drops_to_virtual_panel(tmp_path):
    hw = ReinitPanels(fail_reinit=True)
    eyes = EyesOutput(None, hardware=hw)
    eyes.request_panel_reinit()
    eyes._send_one(*eyes.render_once())
    assert eyes.panel_kind == "virtual_png" and "reinit" in eyes.hardware_error and hw.closed


def test_panels_without_reinit_still_work(tmp_path):
    eyes = EyesOutput(None, hardware=FakePanels())
    eyes.request_panel_reinit()
    eyes.show(*eyes.render_once())
    assert "panel_reinits" not in eyes.stats()


def test_hard_reinit_every_hard_refresh_s_replaces_the_soft_one(tmp_path, monkeypatch):
    """11-29 實機：一眼黑了超過 1 分鐘，軟的做了好幾次都沒救回來，只有拉 RES 才回來。"""
    import duckd.eyes_out as eo

    now = [0.0]
    monkeypatch.setattr(eo.time, "monotonic", lambda: now[0])
    hw = ReinitPanels()
    eyes = EyesOutput(None, hardware=hw)
    frame = eyes.render_once()
    for _ in range(4):  # 30、60、90、120 秒
        now[0] += eo.REFRESH_S
        eyes.show(*frame)
    assert hw.reinit_calls == [False, True, False, True]  # 到了硬的時間就做硬的，不再另外做軟的
    assert eyes.stats()["panel_reinits"] == {"auto": 2, "auto_hard": 2, "manual": 0}
    eyes.request_panel_reinit()  # 手動硬的也重新起算
    now[0] += 1
    eyes.show(*frame)
    now[0] += eo.HARD_REFRESH_S - 1
    eyes.show(*frame)
    assert hw.reinit_calls[-2:] == [True, False]


def test_settings_page_sets_panel_refresh_intervals(tmp_path):
    hw = ReinitPanels()
    eyes = EyesOutput(None, hardware=hw)
    h = make_harness(eyes=eyes)
    applied = h.core.apply_settings({"eyes.panel.refresh_s": 120, "eyes.panel.hard_refresh_s": 0})
    assert eyes.refresh_s == 120.0 and eyes.hard_refresh_s == 0.0
    assert applied["eyes.panel.refresh_s"] == 120 and applied["eyes.panel.hard_refresh_s"] == 0
    assert "eyes.panel.refresh_s" not in h.core.settings_inactive()
    applied = h.core.apply_settings({"eyes.panel.hard_refresh_s": 3})  # 1～4 秒夾到 5，回報實際值
    assert applied["eyes.panel.hard_refresh_s"] == 5
    virt = make_harness(eyes=EyesOutput(None))
    assert "實體眼睛螢幕沒有在用" in virt.core.settings_inactive()["eyes.panel.hard_refresh_s"]
    assert "eyes.panel.refresh_s" not in make_harness().core.settings_applied()
