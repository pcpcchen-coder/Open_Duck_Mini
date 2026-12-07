"""台架迴圈與 CLI（全部用 --sim 模擬匯流排，虛擬時鐘）。"""
import csv
import json

import pytest

from duck_tracks import sim
from duck_tracks.__main__ import apply_keys, main
from duck_tracks.drive import DriveConfig
from duck_tracks.rig import RigConfig, TrackRig, run_guarded
from duck_tracks.sim import SimClock, SimLink, SimServo
from duck_tracks.sts import Bus
from duck_tracks.wheel import ADDR_GOAL_SPEED, ADDR_MODE, ADDR_TORQUE, MODE_WHEEL


def _wheel_rig(**kw):
    clock = SimClock()
    link = SimLink([SimServo(40, mode=MODE_WHEEL), SimServo(41, mode=MODE_WHEEL)], clock=clock)
    rig = TrackRig(Bus(link, timeout=0.001), RigConfig(40, 41), DriveConfig(**kw), clock, out=lambda *_: None)
    return rig, link, clock


# rig ------------------------------------------------------------------------


def test_rig_run_then_ramp_stop_and_torque_off():
    rig, link, _ = _wheel_rig()
    rig.check_ready()
    recs = []

    def body():
        rig.loop(2.0, command=lambda now: rig.drive.command(0.1, 0.0, now), on_step=recs.append)

    out = run_guarded(rig, body, out=lambda *_: None)
    assert out.ok and out.result == "完成"
    assert link.servo(40).mem[ADDR_TORQUE] == 0 and link.servo(41).mem[ADDR_TORQUE] == 0
    # 實際回讀速度：左正、右負（右邊安裝反向）
    assert recs[-1]["left_speed_steps"] > 0 > recs[-1]["right_speed_steps"]
    # 里程大約 0.1 m/s × 2 s（含加速）
    assert 0.17 < rig.odom.pose.distance < 0.22
    assert rig.odom.pose.x > 0.17


def test_rig_refuses_when_not_in_wheel_mode():
    clock = SimClock()
    link = SimLink([SimServo(40), SimServo(41)], clock=clock)
    rig = TrackRig(Bus(link, timeout=0.001), RigConfig(40, 41), DriveConfig(), clock, out=lambda *_: None)
    with pytest.raises(Exception, match="不是輪模式"):
        rig.check_ready()


def test_rig_safety_stall_stops_with_ramp():
    rig, link, clock = _wheel_rig()
    link.inject("stall", 41, after_s=0.5)
    recs = []

    def body():
        rig.loop(5.0, command=lambda now: rig.drive.command(0.1, 0.0, now), on_step=recs.append)

    out = run_guarded(rig, body, out=lambda *_: None)
    assert out.result == "安全停車"
    assert any("堵轉" in r for r in out.reasons)
    assert out.torque_off_confirmed
    assert recs[-1]["t"] < 4.0  # 提早停（斜坡停車另外在 test_rig_stop_writes_follow_decel_limit 測）


def test_rig_ctrl_c_ramps_down_and_turns_torque_off():
    rig, link, _ = _wheel_rig()
    log = []

    def body():
        def cmd(now):
            rig.drive.command(0.1, 0.0, now)
            if now > 1.0:
                raise KeyboardInterrupt

        rig.loop(5.0, command=cmd)

    out = run_guarded(rig, body, out=log.append)
    assert out.result == "Ctrl-C 中斷"
    assert out.stopped_confirmed and out.torque_off_confirmed
    assert any("減速斜坡" in line for line in log)
    assert link.servo(40).mem[ADDR_TORQUE] == 0


def test_rig_stop_writes_follow_decel_limit():
    rig, link, _ = _wheel_rig()

    def body():
        rig.loop(1.0, command=lambda now: rig.drive.command(0.1, 0.0, now))

    run_guarded(rig, body, out=lambda *_: None)
    spm = rig.drive_cfg.steps_per_meter
    vals = [v for sid, v in link.writes_to(ADDR_GOAL_SPEED) if sid == 40]
    signed = [-(v & 0x7FFF) if v & 0x8000 else v for v in vals]
    mps = [s / spm for s in signed]
    peak = mps.index(max(mps))
    for a, b in zip(mps[peak:], mps[peak + 1:]):
        assert a - b <= 1.0 * 0.05 + 2 / spm  # 1 m/s² × 0.05 s，加上取整誤差


def test_rig_noreply_reports_unconfirmed():
    rig, link, _ = _wheel_rig()
    link.inject("noreply", 40, after_s=0.5)

    def body():
        rig.loop(3.0, command=lambda now: rig.drive.command(0.1, 0.0, now))

    out = run_guarded(rig, body, out=lambda *_: None)
    assert out.result == "安全停車"
    assert not out.torque_off_confirmed  # 不回應的那顆沒辦法確認，不假裝成功
    assert link.servo(41).mem[ADDR_TORQUE] == 0  # 另一顆照樣關掉


# CLI ------------------------------------------------------------------------


def test_cli_setup_run_restore(tmp_path, capsys):
    log = tmp_path / "run.jsonl"
    assert main(["setup", "--sim", "--yes"]) == 0
    link = sim.shared_link([40, 41])
    assert link.servo(40).mem[ADDR_MODE] == 1 and link.servo(41).mem[ADDR_MODE] == 1
    assert main(["run", "--sim", "--vx", "0.08", "--yaw", "0.2", "--seconds", "1.5", "--log", str(log)]) == 0
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert len(rows) >= 30
    assert rows[-1]["phase"] == "stop"
    assert rows[-1]["left_mps"] == 0 and rows[-1]["right_mps"] == 0
    assert main(["restore", "--sim", "--yes"]) == 0
    assert link.servo(40).mem[ADDR_MODE] == 0 and link.servo(41).mem[ADDR_MODE] == 0
    out = capsys.readouterr().out
    assert "模擬匯流排" in out
    assert "Ctrl-C" in out
    assert "要做的事" in out


def test_cli_run_refuses_before_setup(capsys):
    assert main(["run", "--sim", "--vx", "0.1"]) == 1
    assert "先跑 `setup`" in capsys.readouterr().out


def test_cli_setup_needs_yes(monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda *_: "y")  # 只打 y 不算
    assert main(["setup", "--sim"]) == 1
    assert sim.shared_link([40, 41]).servo(40).mem[ADDR_MODE] == 0
    monkeypatch.setattr("builtins.input", lambda *_: "yes")
    assert main(["setup", "--sim"]) == 0
    assert sim.shared_link([40, 41]).servo(40).mem[ADDR_MODE] == 1


def test_cli_sim_state_across_processes(tmp_path):
    state = str(tmp_path / "sim.json")
    assert main(["setup", "--sim", "--sim-state", state, "--yes"]) == 0
    sim.reset_shared()  # 模擬「另一個行程」
    assert main(["run", "--sim", "--sim-state", state, "--vx", "0.05", "--seconds", "0.5"]) == 0


def test_cli_stall_fault_exit_code(capsys, tmp_path):
    log = tmp_path / "stall.csv"
    main(["setup", "--sim", "--yes"])
    rc = main(["run", "--sim", "--vx", "0.1", "--seconds", "5", "--sim-fault", "stall:41@0.5", "--log", str(log)])
    assert rc == 1
    out = capsys.readouterr().out
    assert "堵轉" in out
    rows = list(csv.DictReader(log.open(encoding="utf-8")))
    assert rows and "right_current_ma" in rows[0]


def test_cli_overheat_fault(capsys):
    main(["setup", "--sim", "--yes"])
    assert main(["run", "--sim", "--vx", "0.1", "--seconds", "3", "--sim-fault", "overheat:40@1"]) == 1
    assert "溫度" in capsys.readouterr().out


def test_cli_calibrate_reports_ratio(capsys):
    main(["setup", "--sim", "--yes"])
    assert main(["calibrate", "--sim", "--steps", "1000", "--seconds", "2"]) == 0
    out = capsys.readouterr().out
    assert "1.00" in out
    assert "架空" in out


def test_cli_sweep_and_heat(capsys):
    main(["setup", "--sim", "--yes"])
    assert main(["sweep", "--sim", "--steps", "500,1500", "--hold", "1", "--spin"]) == 0
    assert main(["heat", "--sim", "--minutes", "0.5", "--every", "10"]) == 0
    out = capsys.readouterr().out
    assert "階梯" in out and "溫度：" in out


def test_cli_setid_single_servo():
    assert main(["setid", "--sim", "--sim-ids", "1", "--from", "1", "--to", "40", "--yes"]) == 0
    link = sim.shared_link([1])
    assert [s.sid for s in link.servos] == [40]
    assert link.servos[0].mem[55] == 1  # 上鎖


def test_cli_setid_refuses_two_servos_and_duck_ids(capsys):
    assert main(["setid", "--sim", "--to", "42", "--yes"]) == 1  # 預設模擬兩顆
    assert "一次只能接一顆" in capsys.readouterr().out
    assert main(["setid", "--sim", "--sim-ids", "1", "--to", "12", "--yes"]) == 2
    assert "10–33" in capsys.readouterr().out


def test_cli_same_left_right_rejected():
    assert main(["setup", "--sim", "--yes", "--left", "40", "--right", "40"]) == 2


@pytest.mark.parametrize("cmd", [["setup", "--yes"], ["restore", "--yes"], ["run", "--vx", "0.05", "--seconds", "0.2"]])
def test_cli_refuses_duck_joint_ids(cmd, capsys):
    """坐車時腿和履帶在同一條匯流排：--left／--right 不能是腿的 ID（10–33），除非明確允許。"""
    assert main([*cmd, "--sim", "--left", "40", "--right", "21"]) == 2
    assert "10–33" in capsys.readouterr().out


def test_apply_keys():
    vmax, yawmax = 0.12, 0.9
    assert apply_keys("w\n", 0, 0, 0.03, 0.3, vmax, yawmax) == (0.03, 0, "set")
    assert apply_keys("www", 0, 0, 0.03, 0.3, vmax, yawmax)[0] == pytest.approx(0.09)
    assert apply_keys("wwwwww", 0, 0, 0.03, 0.3, vmax, yawmax)[0] == vmax
    assert apply_keys("a", 0.03, 0, 0.03, 0.3, vmax, yawmax) == (0.03, 0.3, "set")
    assert apply_keys("d", 0.03, 0, 0.03, 0.3, vmax, yawmax) == (0.03, -0.3, "set")
    assert apply_keys(" \n", 0.09, 0.3, 0.03, 0.3, vmax, yawmax) == (0, 0, "stop")
    assert apply_keys("\n", 0.09, 0.3, 0.03, 0.3, vmax, yawmax) == (0, 0, "stop")
    assert apply_keys("q", 0.09, 0, 0.03, 0.3, vmax, yawmax)[2] == "quit"
    assert apply_keys("z", 0.09, 0, 0.03, 0.3, vmax, yawmax) == (0.09, 0, "none")
