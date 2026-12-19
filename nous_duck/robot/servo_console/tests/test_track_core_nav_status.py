"""給導航的 drive-status 欄位（ADR-0028 §5 第 2、4 項，A 線 2026-12-19）：模擬匯流排＋假陀螺儀，不需要硬體。

- `heading.t`：yaw_deg 對應的讀值時間；背景讀取的來源（BackgroundGyro）給實際取樣時間，不是控制迴圈讀它的時間。
- `measured`：驅動舵機速度回讀算的「有在動」，和指令端 `drive.stopped` 分開；讀值太舊或讀不到是 null。

驗證層級：單元測試（MockBus、假陀螺儀，mock）。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_track_core_heading import make, ready, run  # noqa: E402

from duck_tracks.heading import BackgroundGyro  # noqa: E402
from servo_console.track_core import MEASURED_STALE_S, STILL_STEPS  # noqa: E402


def test_heading_t_is_poll_time_for_plain_source():
    core, bus, gyro, clock = make()
    ready(core, bus, clock)
    run(core, bus, clock, 0.5)
    h = core.status_extras(clock.t + 0.02)["heading"]
    assert h["t"] == round(clock.t, 4) and h["age_s"] == 0.02


def test_heading_t_is_sample_time_for_background_gyro():
    t = [50.0]
    g = BackgroundGyro(lambda: 0.1, clock=lambda: t[0])
    g.sample_once()
    t[0] = 50.02
    g.sample_once()
    r = g.read(50.07)  # 控制迴圈晚 0.05 s 才來讀
    assert r.t == 50.07 and r.sample_t == 50.02
    assert abs(r.yaw - 0.002) < 1e-9


def test_measured_moving_separate_from_command():
    core, bus, gyro, clock = make()
    ready(core, bus, clock)
    run(core, bus, clock, 0.3)
    m = core.status_extras(clock.t)["measured"]
    assert m["moving"] is False and m["age_s"] == 0.0 and m["still_steps"] == STILL_STEPS
    run(core, bus, clock, 1.5, each=lambda now: core.command_body(0.08, 0.0, now))
    ex = core.status_extras(clock.t)
    assert ex["measured"]["moving"] is True
    assert ex["measured"]["left_mps"] > 0.03 and ex["measured"]["right_mps"] > 0.03  # 往前為正（套用安裝正負號）
    # 指令停了、斜坡還在減速：指令端已經是 0，但輪子還在轉 → measured 仍然是 true
    core.stop_command(clock.t)
    run(core, bus, clock, 0.05)
    ex = core.status_extras(clock.t)
    assert ex["measured"]["moving"] is True
    run(core, bus, clock, 2.0)
    ex = core.status_extras(clock.t)
    assert ex["measured"]["moving"] is False and core.drive.stopped


def test_measured_stale_or_unread_is_unknown():
    core, bus, gyro, clock = make()
    assert core.status_extras(clock.t)["measured"]["moving"] is None  # 還沒讀過輪子
    ready(core, bus, clock)
    run(core, bus, clock, 0.2)
    later = clock.t + MEASURED_STALE_S + 0.05  # 不再讀輪子（例如扭力關了）
    m = core.status_extras(later)["measured"]
    assert m["moving"] is None and m["left_mps"] is None and m["age_s"] > MEASURED_STALE_S


def test_yaw_requested_is_what_caller_asked_not_kinematic_output():
    """導航比對「自己送的」要用 vx_requested／yaw_requested；last.cmd（duckd）是這一圈給運動學的輸出，會因讓路、補打滑而不同。"""
    core, bus, gyro, clock = make()
    assert core.status_extras(clock.t)["yaw_requested"] is None  # 還沒有指令
    ready(core, bus, clock)
    run(core, bus, clock, 3.0, each=lambda now: core.command_body(0.11, 0.4, now))
    ex = core.status_extras(clock.t)
    assert ex["vx_requested"] == 0.11 and ex["yaw_requested"] == 0.4
    out = core.last_out
    assert abs(out.cmd_yaw - 0.4) > 0.05  # 給運動學的轉速補了打滑（有效比例 0.61），不等於要的
    assert ex["vx_yielded"] is True and out.cmd_vx < 0.11  # vx 讓路
