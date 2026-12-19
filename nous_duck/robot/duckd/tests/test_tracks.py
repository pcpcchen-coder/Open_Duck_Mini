"""拆腿版的履帶驅動後端（duckd/tracks.py）。

用 servo_console 的模擬匯流排（mock，輪模式是假的動態）跑，不需要硬體；**不證明速度單位、方向或安裝正負號正確**。
"""
import json

import pytest
from conftest import make_harness
from test_head_real import Clock, SpyBus

from duckd.head_real import HEAD_IDS, HeadBody, HeadOnlyBus, LegAccessBlocked
from duckd.limits import Limits
from duckd.localctl import handle
from duckd.tracks import DRIVE_IDS, TrackDrive

from duck_tracks.calibration import CalibrationStatus, TrackCalibration, calibrated

from duck_tracks.wheel import decode_signed
from servo_console.body_profile import LEGLESS_REMOVED_IDS, LEGLESS_TORQUE_LOCKED_IDS, load_body_profile

DT = 0.05
#: fixture：數值是 2026-12-19 實機 T3 的校正結果（左 40 −1、右 41 +1），這裡只是測試資料
T3_CAL = calibrated(TrackCalibration(40, 41, -1, 1, "fixture（數值同 2026-12-19 實機 T3）"))


def rig(tmp_path, *, wheel=True, extra_ids=(), calibration=T3_CAL):
    ids = sorted(HEAD_IDS | LEGLESS_TORQUE_LOCKED_IDS | DRIVE_IDS | set(extra_ids))
    bus = SpyBus(ids)
    bus._wheel_init()
    for i in DRIVE_IDS:
        bus.mode[i] = 1 if wheel else 0
    cfg = tmp_path / "duck_config.json"
    cfg.write_text(json.dumps({"joints_offsets": {}}))
    body = HeadBody(Limits(), lambda: bus, cfg, clock=Clock(), mock=True,
                    torque_locked_ids=LEGLESS_TORQUE_LOCKED_IDS, drive_ids=DRIVE_IDS, absent_ids=LEGLESS_REMOVED_IDS)
    if not extra_ids:
        body.engage()
    t = TrackDrive(body.drive_io, calibration=calibration)
    return t, bus, body


def run(t, now, seconds):
    for k in range(int(round(seconds / DT))):
        now += DT
        t.step(now)
    return now


def steps_written(bus, sid):
    return [decode_signed(w[sid]) for w in bus.speed_writes if sid in w]


def test_drive_ids_only_get_wheel_operations():
    bus = SpyBus(sorted(HEAD_IDS | DRIVE_IDS))
    bus.open()
    b = HeadOnlyBus(bus, HEAD_IDS, drive=DRIVE_IDS)
    b.read_mode([40, 41])
    b.read_drive_fast([40, 41])
    b.write_speeds({40: 100})
    b.set_torque([40, 41], True)
    with pytest.raises(LegAccessBlocked):
        b.write_goals({40: 0.0})  # 輪模式不寫目標位置
    with pytest.raises(LegAccessBlocked):
        b.write_speeds({30: 100})  # 頭不能收速度
    with pytest.raises(LegAccessBlocked):
        b.read_drive_fast([13])


def test_start_requires_wheel_mode_and_never_changes_mode(tmp_path):
    t, bus, _ = rig(tmp_path, wheel=False)
    res = t.start(0.0)
    assert not res["ok"] and "輪模式" in res["error"]
    assert t.state == "off" and all(bus.mode[i] == 0 for i in DRIVE_IDS)
    assert not any(bus.torque[i] for i in DRIVE_IDS)


def test_start_writes_zero_then_torque_and_confirms(tmp_path):
    t, bus, _ = rig(tmp_path)
    assert t.start(0.0)["ok"] and t.state == "ready"
    assert bus.speed_writes[0] == {40: 0, 41: 0}
    assert all(bus.torque[i] for i in DRIVE_IDS)


def test_vy_is_reported_unsupported(tmp_path):
    t, bus, _ = rig(tmp_path)
    t.start(0.0)
    res = t.command(0.05, 0.02, 0.0, 1.0, 0.0)
    assert not res["ok"] and res["reason"] == "unsupported" and "vy" in res["error"]
    assert not t.command(0.05, 0.0, 0.0, 5.0, 0.0)["ok"]  # 最多 3 s


def test_forward_ramps_up_then_command_expiry_ramps_down_and_relaxes(tmp_path):
    t, bus, _ = rig(tmp_path)
    t.start(0.0)
    assert t.command(0.1, 0.0, 0.0, 1.0, 0.0)["ok"]
    now = run(t, 0.0, 0.1)
    first = abs(steps_written(bus, 40)[-1])
    now = run(t, now, 0.5)
    assert abs(steps_written(bus, 40)[-1]) > first  # 加速斜坡（0.5 m/s²），不是一下跳到目標
    assert t.last["tracks_mps"][0] == pytest.approx(0.1, abs=1e-6)
    # 校正值（T3）：左 −1、右 +1 → 前進時左邊寫負速度、右邊寫正速度
    assert steps_written(bus, 40)[-1] < 0 < steps_written(bus, 41)[-1]
    now = run(t, now, 1.0)  # 指令 1 s 到期 → 照減速斜坡停，扭力保持
    assert t.state == "ready" and t.last["tracks_mps"] == [0.0, 0.0] and steps_written(bus, 40)[-1] == 0
    now = run(t, now, 10.5)  # 停著 10 s 沒指令 → 關扭力
    assert t.state == "off" and t.torque_off["confirmed"]
    assert not any(bus.torque[i] for i in DRIVE_IDS)
    assert t.odom.pose.distance > 0.05 and t.odom.pose.yaw_source == "tracks"


def test_stop_never_exceeds_decel(tmp_path):
    t, bus, _ = rig(tmp_path)
    t.start(0.0)
    t.command(0.12, 0.0, 0.0, 3.0, 0.0)
    now = run(t, 0.0, 1.0)
    t.stop(now, "test")
    speeds = []
    while t.state != "off":
        now += DT
        t.step(now)
        if t.last:
            speeds.append(t.last["tracks_mps"][0])
    drops = [a - b for a, b in zip(speeds, speeds[1:])]
    assert max(drops) <= 1.0 * DT + 1e-9  # 減速度 ≤ 1 m/s²（J 線評估：約 4 m/s² 會往前翻）


def test_turn_in_place_spins_tracks_opposite(tmp_path):
    t, bus, _ = rig(tmp_path)
    t.start(0.0)
    t.command(0.0, 0.0, 0.5, 1.0, 0.0)  # 逆時針
    run(t, 0.0, 0.6)
    vl, vr = t.last["tracks_mps"]
    assert vl < 0 < vr


def test_stall_trips_safety_stop_and_locks(tmp_path):
    t, bus, _ = rig(tmp_path)
    t.start(0.0)
    t.command(0.1, 0.0, 0.0, 3.0, 0.0)
    now = run(t, 0.0, 0.3)
    bus.stalled.add(41)
    now = run(t, now, 2.0)
    assert t.state == "off" and any("堵轉" in f for f in t.fault)
    res = t.command(0.1, 0.0, 0.0, 1.0, now)
    assert not res["ok"] and "堵轉" in res["error"]


def test_low_voltage_trips(tmp_path):
    t, bus, _ = rig(tmp_path)
    t.start(0.0)
    t.command(0.05, 0.0, 0.0, 3.0, 0.0)
    now = run(t, 0.0, 0.3)
    bus.voltage = 6.2
    run(t, now, 1.0)
    assert t.state == "off" and any("電壓" in f for f in t.fault)


def test_read_failures_stop(tmp_path):
    t, bus, _ = rig(tmp_path)
    t.start(0.0)
    t.command(0.05, 0.0, 0.0, 3.0, 0.0)
    now = run(t, 0.0, 0.3)
    bus.fail_reads = 1000
    run(t, now, 1.0)
    assert t.state == "off" and any("讀取失敗" in f for f in t.fault)


def test_second_estop_cuts_torque_immediately(tmp_path):
    t, bus, _ = rig(tmp_path)
    t.start(0.0)
    t.command(0.12, 0.0, 0.0, 3.0, 0.0)
    now = run(t, 0.0, 1.0)
    t.estop("button", now)
    assert t.state == "stopping" and any(bus.torque[i] for i in DRIVE_IDS)  # 第一次：照斜坡
    t.estop("button again", now)
    assert t.state == "off" and not any(bus.torque[i] for i in DRIVE_IDS)


def test_body_release_cuts_drive_torque(tmp_path):
    t, bus, body = rig(tmp_path)
    t.start(0.0)
    t.command(0.1, 0.0, 0.0, 3.0, 0.0)
    run(t, 0.0, 0.5)
    body.release(relax=True)
    assert not any(bus.torque[i] for i in DRIVE_IDS) and bus.speed_reg[40] == 0
    assert body.last_drive_off["ok"]


def test_core_and_local_control_integration(tmp_path):
    t, bus, body = rig(tmp_path)
    h = make_harness(body=body, engage=False)
    h.core.body_profile = load_body_profile(override="legless")
    h.core.tracks = t
    assert handle(h.core, None, {"cmd": "drive-start"}, now=h.t)["ok"]
    assert handle(h.core, None, {"cmd": "drive-cmd", "vx": 0.05, "duration": 1.0}, now=h.t)["ok"]
    res = handle(h.core, None, {"cmd": "drive-cmd", "vy": 0.05, "duration": 1.0}, now=h.t)
    assert not res["ok"] and "vy" in res["error"]
    h.run(0.5)
    assert any(steps_written(bus, 40))
    assert "local control only" in h.core.capabilities()["walk"]["reason"]
    st = handle(h.core, None, {"cmd": "status"}, now=h.t)
    assert st["tracks"]["state"] == "ready"
    h.core.local_estop("test", h.t)
    h.run(0.5)
    assert t.state == "off" and not any(bus.torque[i] for i in DRIVE_IDS)
    assert not handle(h.core, None, {"cmd": "drive-start"}, now=h.t)["ok"]  # 緊急停止鎖住時不能開


def test_drive_commands_refused_without_tracks():
    h = make_harness()
    res = handle(h.core, None, {"cmd": "drive-start"}, now=h.t)
    assert not res["ok"] and "拆腿版" in res["error"]


def test_hips_rechecked_periodically_while_engaged(tmp_path):
    t, bus, body = rig(tmp_path)
    assert body.locked_report["torque_off_confirmed"]
    bus.torque[10] = True  # 有人（或干擾）把髖部打開了
    body.read(100.0)
    assert not bus.torque[10] and body.locked_report["turned_off"] == [10]


def test_rest_while_driving_leaves_no_misleading_fault(tmp_path):
    t, bus, body = rig(tmp_path)
    h = make_harness(body=body, engage=False)
    h.core.body_profile = load_body_profile(override="legless")
    h.core.tracks = t
    assert handle(h.core, None, {"cmd": "drive-start"}, now=h.t)["ok"]
    handle(h.core, None, {"cmd": "drive-cmd", "vx": 0.1, "duration": 3.0}, now=h.t)
    h.run(0.5)
    h.core.halt_tracks("release bus")  # _finish_release／停止服務在 body.release 之前呼叫
    assert t.state == "off"
    body.release(relax=True)
    t.step(h.t + 1.0)  # 之後的控制迴圈不再要匯流排
    assert t.state == "off" and not any(bus.torque[i] for i in DRIVE_IDS)
    assert not any("匯流排不在" in f for f in t.fault)


def test_legless_engage_refused_when_legs_still_on_bus(tmp_path):
    """設定是 legless 但腳踝還接著（ADR-0026 §2.5）：不接手頭部，訊息寫明設定與實機不符；腿完全沒被寫入。"""
    from duckd.body import EngageError

    t, bus, body = rig(tmp_path, extra_ids=(14, 24))
    with pytest.raises(EngageError, match="設定與實機不符"):
        body.engage()
    assert not body.engaged and not bus.touched_write & set(LEGLESS_REMOVED_IDS)


def test_legless_drive_start_refused_when_legs_appear(tmp_path):
    t, bus, body = rig(tmp_path)
    bus.pos[13] = 0.0  # 接手之後才出現（例如接觸不良後恢復）
    res = t.start(0.0)
    assert not res["ok"] and "[13]" in res["error"] and "設定與實機不符" in res["error"]
    assert not any(bus.torque[i] for i in DRIVE_IDS)


def test_removed_legs_only_pingable():
    bus = SpyBus(sorted(HEAD_IDS | {13}))
    bus.open()
    b = HeadOnlyBus(bus, HEAD_IDS, probe=frozenset(LEGLESS_REMOVED_IDS))
    assert b.ping([13, 30]) == [13, 30]
    with pytest.raises(LegAccessBlocked):
        b.read_status([13])
    with pytest.raises(LegAccessBlocked):
        b.set_torque([13], False)


# 校正檔 ---------------------------------------------------------------------


def test_uncalibrated_refuses_start_and_says_why(tmp_path):
    t, bus, _ = rig(tmp_path, calibration=CalibrationStatus(str(tmp_path / "none.json")))
    r = t.start(0.0)
    assert not r["ok"] and "方向未校正" in r["error"]
    assert not any(bus.torque[i] for i in DRIVE_IDS) and not bus.speed_writes  # 沒有開扭力、沒有寫速度
    snap = t.snapshot()["calibration"]
    assert snap["calibrated"] is False and "方向未校正" in snap["reason"]


def test_bad_calibration_file_refuses_start(tmp_path):
    from duck_tracks.calibration import load_calibration

    f = tmp_path / "cal.json"
    f.write_text('{"left_id": 40, "right_id": 41, "left_sign": 2, "right_sign": 1, "source": "x"}')
    t, _, _ = rig(tmp_path, calibration=load_calibration(f))
    r = t.start(0.0)
    assert not r["ok"] and "left_sign" in r["error"]


def test_calibration_snapshot_reports_values_and_source(tmp_path):
    t, _, _ = rig(tmp_path)
    snap = t.snapshot()["calibration"]
    assert (snap["left_id"], snap["right_id"], snap["left_sign"], snap["right_sign"]) == (40, 41, -1, 1)
    assert "T3" in snap["source"]


def test_unplugged_bus_is_a_fault_that_says_cut_power(tmp_path, caplog):
    """2026-12-19 實機 T4b：拔 USB 後輪子照最後的速度繼續轉。duckd 不能崩潰，也不能記成「扭力關已確認」。"""
    t, bus, _ = rig(tmp_path)
    assert t.start(0.0)["ok"]
    now = 0.0
    for _ in range(5):
        t.command(0.05, 0.0, 0.0, 1.0, now)
        now = run(t, now, 0.1)

    def gone(*_a, **_k):
        raise OSError(19, "write failed: No such device（模擬拔 USB）")
    for name in ("read_drive_fast", "read_status", "write_speeds", "set_torque"):
        setattr(bus, name, gone)
    caplog.set_level("INFO")
    run(t, now, 0.3)  # 不應該丟例外
    snap = t.snapshot()
    assert any("寫速度失敗" in f for f in snap["fault"])
    assert any("切斷舵機電源" in f for f in snap["fault"])
    assert snap["torque_off"]["confirmed"] is False
    assert any(r.levelname == "ERROR" and "切斷舵機電源" in r.getMessage() for r in caplog.records)


# ---- 邊開車邊對話（2026-12-19）：履帶在出力時，對話結束、停放閒置都不放開頭（放開會讓履帶停下）


def _legless_core(tmp_path):
    t, bus, body = rig(tmp_path)
    body.release(relax=True)  # 從頭沒接手開始（和實機一樣：duckd 起來時匯流排沒開）
    h = make_harness(body=body, engage=False)
    h.core.body_profile = load_body_profile(override="legless")
    h.core.tracks = t
    h.core.apply_settings({"head.talk_neck_pitch_deg": 0})
    return h, t, bus, body


def test_conversation_end_does_not_release_head_while_tracks_run(tmp_path):
    from duckd import core as core_mod

    h, t, bus, body = _legless_core(tmp_path)
    h.core.apply_settings({"features.head_auto_engage": True})
    h.cmd("presence", {"state": "listening"})
    h.run(0.5)
    assert h.core.engaged and h.core.auto_engage["state"] == "engaged"
    assert handle(h.core, None, {"cmd": "drive-start"}, now=h.t)["ok"]
    h.cmd("presence", {"state": "idle"})
    end = h.t + core_mod.AUTO_RELEASE_IDLE_S + 5.0
    while h.t < end:  # 一直有人在開（控制台每 0.15 s 送；這裡每 1 s 送一筆 3 s 的指令就夠）
        assert handle(h.core, None, {"cmd": "drive-cmd", "vx": 0.03, "duration": 3.0}, now=h.t)["ok"]
        h.run(1.0)
    assert h.core.engaged and t.state == "ready"  # 對話早就結束，但履帶還在開：頭不放
    assert h.core.auto_engage["releases"] == 0
    h.run(15.0)  # 最後一筆 3 s 指令到期、照斜坡停下、停著 10 s 關扭力（off）之後才照常放開頭
    assert t.state == "off"
    h.run(1.0)
    assert h.core.auto_engage["releases"] == 1


def test_parked_idle_rest_waits_for_tracks_to_stop(tmp_path):
    h, t, bus, body = _legless_core(tmp_path)
    assert handle(h.core, None, {"cmd": "engage"}, now=h.t)["ok"]
    h.core.begin_release(h.t)  # 本機 release 指令在實機上等控制迴圈跑完；這裡直接推時間
    h.run(3.0)
    assert h.core.parked and body.engaged  # 停放：扭力保持、匯流排開著（控制台經 duckd 開車前就是這樣接手）
    h.core.park_idle_s = 2.0
    assert handle(h.core, None, {"cmd": "drive-start"}, now=h.t)["ok"]
    end = h.t + 5.0
    while h.t < end:
        handle(h.core, None, {"cmd": "drive-cmd", "vx": 0.03, "duration": 3.0}, now=h.t)
        h.run(1.0)
    assert h.core.parked and body.engaged and t.state == "ready"  # 閒置早就超過 2 s，但履帶在開：不放下頭
    h.run(16.0)  # 最後一筆到期、停下、10 s 後關扭力；之後才因閒置放到休息姿勢
    assert t.state == "off" and not body.engaged


def test_low_voltage_while_driving_still_releases(tmp_path):
    """安全優先：tracks_active 只擋「閒置」放開；低電壓時履帶自己的安全判斷照舊停車。"""
    h, t, bus, body = _legless_core(tmp_path)
    h.core.apply_settings({"features.head_auto_engage": True})
    h.cmd("presence", {"state": "listening"})
    h.run(0.5)
    assert handle(h.core, None, {"cmd": "drive-start"}, now=h.t)["ok"]
    handle(h.core, None, {"cmd": "drive-cmd", "vx": 0.03, "duration": 3.0}, now=h.t)
    h.run(0.5)
    bus.voltage = 6.5  # 低電壓（頭部規則：不接新動作、放開）
    h.run(3.0)
    assert t.state != "ready" and any("電壓" in f for f in t.fault)


def test_drive_status_has_wheel_readings(tmp_path):
    t, bus, body = rig(tmp_path)
    t.start(0.0)
    t.command(0.05, 0.0, 0.0, 1.0, 0.0)
    run(t, 0.0, 0.5)
    snap = t.snapshot()
    assert [w["id"] for w in snap["wheels"]] == [40, 41]
    assert all(w["voltage"] is not None and w["current_ma"] is not None for w in snap["wheels"])
    assert snap["drive"]["cmd_vx"] == pytest.approx(0.05) and snap["drive"]["stopped"] is False
