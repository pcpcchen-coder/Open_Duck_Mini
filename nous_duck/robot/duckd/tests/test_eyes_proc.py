"""眼睛子行程：狀態送得到、子行程死掉看得出來並重啟、capabilities 誠實。用真的 spawn 子行程（沒有硬體）。"""
import time

import pytest
from conftest import make_harness

from duckd import eyes_proc
from duckd.eyes_proc import EyesProcess


def wait_for(cond, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def proc(tmp_path):
    made = []

    def make(**kw):
        e = EyesProcess(tmp_path / "eyes.png", fps=10, **kw)
        made.append(e)
        e.start()
        return e

    yield make
    for e in made:
        e.stop()


def test_child_renders_and_follows_parent_state(proc, tmp_path):
    eyes = proc()
    assert wait_for(lambda: eyes.stats().get("frames", 0) > 0), eyes.stats()
    assert (tmp_path / "eyes.png").exists()
    st = eyes.stats()
    assert st["panel"] == "virtual_png" and st["process"]["alive"] and st["process"]["pid"]
    eyes.set_base("thinking")
    assert wait_for(lambda: eyes.stats().get("expression") == "thinking")
    assert eyes.expression == "thinking"  # 父行程讀回的表情
    eyes.express("happy", 2.5)  # express 到期由父行程決定（子行程每秒回報一次）
    assert wait_for(lambda: eyes.stats().get("expression") == "happy")
    assert wait_for(lambda: eyes.stats().get("expression") == "thinking")


def test_parent_never_renders(proc):
    eyes = proc()
    with pytest.raises(RuntimeError):
        eyes.render_once()


def test_hardware_open_failure_in_child_is_reported(proc):
    eyes = proc(hw_kwargs={"hz": 1_000_000})  # Mac／CI 沒有 spidev／gpiod：子行程打不開
    assert wait_for(lambda: eyes.stats().get("frames", 0) > 0)
    assert eyes.panel_kind == "virtual_png" and "open failed" in eyes.hardware_error
    cap = make_harness(eyes=eyes).sent[0]["capabilities"]["eyes"]
    assert cap["status"] == "mock" and "failed" in cap["reason"]


def test_child_death_is_detected_and_restarted(proc, monkeypatch):
    monkeypatch.setattr(eyes_proc, "RESTART_S", 0.3)
    eyes = proc()
    assert wait_for(lambda: eyes.stats().get("frames", 0) > 0)
    first = eyes._proc.pid
    eyes._proc.kill()
    assert wait_for(lambda: eyes.restarts == 1 and eyes._proc is not None and eyes._proc.pid != first)
    assert wait_for(lambda: eyes.stats().get("frames", 0) > 0)
    assert eyes.stats()["process"]["restarts"] == 1


def test_capability_degraded_only_while_child_reports_real_panels(proc):
    eyes = proc()
    eyes._child_stats, eyes._child_stats_at = {"panel": "gc9a01", "frames": 1}, time.monotonic()
    cap = make_harness(eyes=eyes).sent[0]["capabilities"]["eyes"]
    assert cap["status"] == "degraded"
    eyes._child_stats_at = time.monotonic() - 10  # 回報過期：不再說有實體螢幕
    assert eyes.panel_kind == "virtual_png"


def test_brightness_and_fps_reach_child(proc):
    eyes = proc()
    assert wait_for(lambda: eyes.stats().get("frames", 0) > 0)
    eyes.set_brightness(0.3)
    eyes.set_fps(5)
    assert wait_for(lambda: eyes.stats().get("brightness") == 0.3 and eyes.stats().get("fps_target") == 5.0)


# ---- 渲染心跳（ADR-0013 §2.3）：感知用 duckd-ctl status 的 eyes.panel 與 eyes.last_sent_age_s ----
from fake_panels import open_fake  # noqa: E402


def heartbeat_ok(st, max_age=1.0):
    """D 線要用的判斷：實體螢幕在用，且最後一次送進 SPI 在 max_age 秒內。"""
    age = st.get("last_sent_age_s")
    return st.get("panel") == "gc9a01" and age is not None and age <= max_age


def test_heartbeat_ok_while_frames_reach_panels(proc):
    eyes = proc(hw_kwargs={}, hw_factory=open_fake)
    assert wait_for(lambda: heartbeat_ok(eyes.stats()))
    for _ in range(8):  # 回報每 0.25 秒一次，加上幀間隔，年齡維持在 1 秒內
        time.sleep(0.25)
        assert heartbeat_ok(eyes.stats(), 0.6), eyes.stats()


def test_heartbeat_fails_when_child_dies(proc, monkeypatch):
    monkeypatch.setattr(eyes_proc, "RESTART_S", 60.0)  # 不要馬上重啟，看心跳怎麼變
    eyes = proc(hw_kwargs={}, hw_factory=open_fake)
    assert wait_for(lambda: heartbeat_ok(eyes.stats()))
    eyes._proc.kill()
    assert wait_for(lambda: not heartbeat_ok(eyes.stats()), timeout=1.5)
    time.sleep(1.2)
    st = eyes.stats()
    assert st["last_sent_age_s"] > 1.0 and st["panel"] == "virtual_png"  # 年齡由父行程重算，一直變大


def test_heartbeat_fails_when_spi_send_fails(proc):
    eyes = proc(hw_kwargs={"mode": "fail", "after": 5}, hw_factory=open_fake)
    assert wait_for(lambda: eyes.stats().get("hardware_error"))
    st = eyes.stats()
    assert st["panel"] == "virtual_png" and "send failed" in st["hardware_error"] and not heartbeat_ok(st)


def test_heartbeat_fails_when_spi_hangs_even_though_child_still_reports(proc):
    eyes = proc(hw_kwargs={"mode": "hang", "after": 5}, hw_factory=open_fake)
    assert wait_for(lambda: heartbeat_ok(eyes.stats()))
    assert wait_for(lambda: not heartbeat_ok(eyes.stats()), timeout=3.0)
    st = eyes.stats()
    assert st["panel"] == "gc9a01" and st["process"]["alive"]  # 子行程還活著、還在回報，只有心跳年齡看得出來


def test_ring_style_reaches_child(proc):
    eyes = proc()
    assert wait_for(lambda: eyes.stats().get("frames", 0) > 0)
    eyes.set_ring_style(palette="soft", width_px=12)
    assert wait_for(lambda: eyes.stats().get("ring_style", {}).get("eyes.ring.palette") == "soft")
    assert eyes.stats()["ring_style"]["eyes.ring.width"] == 12


def test_manual_reinit_reaches_child_and_is_counted(proc):
    eyes = proc(hw_kwargs={}, hw_factory=open_fake)
    assert wait_for(lambda: heartbeat_ok(eyes.stats()))
    assert eyes.stats()["panel_reinits"] == {"auto": 0, "auto_hard": 0, "manual": 0}  # 剛開的子行程不重做
    eyes.request_panel_reinit(hard=True)
    assert wait_for(lambda: eyes.stats().get("panel_reinits", {}).get("manual") == 1, timeout=3.0), eyes.stats()
    time.sleep(0.5)
    assert eyes.stats()["panel_reinits"]["manual"] == 1  # 同一個要求只做一次


def test_periodic_reinit_runs_in_child(proc):
    eyes = proc(hw_kwargs={}, hw_factory=open_fake)
    eyes.set_refresh_s(5.0)
    eyes.set_hard_refresh_s(0)
    assert wait_for(lambda: eyes.stats().get("panel_reinits", {}).get("auto", 0) >= 1, timeout=12.0), eyes.stats()
    st = eyes.stats()
    assert st["refresh_s"] == 5.0 and heartbeat_ok(st)


def test_localctl_eyes_reinit_confirms_only_with_a_real_panel(proc):
    from duckd.localctl import eyes_reinit

    virt = proc()
    assert wait_for(lambda: virt.stats().get("frames", 0) > 0)
    r = eyes_reinit(virt, hard=True)
    assert not r["ok"] and "no hardware panel" in r["error"]
    hw = proc(hw_kwargs={}, hw_factory=open_fake)
    assert wait_for(lambda: heartbeat_ok(hw.stats()))
    r = eyes_reinit(hw, hard=False)
    assert r["ok"] and r["status"] == "confirmed" and r["hard"] is False
    assert eyes_reinit(None, True)["ok"] is False


def test_two_processes_writing_the_same_preview_do_not_steal_each_others_temp_file(tmp_path, monkeypatch):
    """新舊兩個眼睛行程可能同時在寫同一張預覽：暫存檔要各用各的（以前同名，os.replace 會找不到檔案）。"""
    import numpy as np

    from duckd import eyes_out

    a, b = eyes_out.EyesOutput(tmp_path / "eyes.png"), eyes_out.EyesOutput(tmp_path / "eyes.png")
    img = np.zeros((240, 240, 3), dtype=np.uint8)
    real, busy = eyes_out.os.replace, []

    def replace(src, dst):  # a 寫好暫存檔、還沒換上去時，b 整個寫完一次
        if not busy:
            busy.append(1)
            monkeypatch.setattr(eyes_out.os, "getpid", lambda: 2)
            b.write_panel(img, img)
        real(src, dst)

    monkeypatch.setattr(eyes_out.os, "getpid", lambda: 1)
    monkeypatch.setattr(eyes_out.os, "replace", replace)
    a.write_panel(img, img)
    assert [p.name for p in tmp_path.iterdir()] == ["eyes.png"]
