"""序列埠消失（run 中拔 USB）：要當成「匯流排已斷」處理，不能崩潰印 traceback。

2026-12-19 傍晚實機 T4b：`run` 途中拔 USB，pyserial 丟 `SerialException`（write failed: [Errno 19]
No such device），CLI 沒接住，直接印 traceback。輪子照最後的速度繼續轉，切舵機電源才停。
這裡用模擬匯流排的 `unplug` 故障（丟 `OSError(19, …)`）和假的 SerialException 重現。
"""
import os

from duck_tracks.__main__ import main
from duck_tracks.drive import DriveConfig
from duck_tracks.rig import RigConfig, TrackRig, run_guarded
from duck_tracks.sim import SimClock, SimLink, SimServo
from duck_tracks.sts import PORT_GONE_ADVICE, Bus, PortGone
from duck_tracks.wheel import MODE_WHEEL


class FakeSerialException(OSError):
    """pyserial 的 SerialException 是 IOError（＝OSError）的子類別；這裡不 import pyserial。"""


class VanishingLink:
    """寫第 n 次之後就像 USB 被拔掉。"""

    def __init__(self, ok_writes: int = 0):
        self.ok_writes = ok_writes
        self.writes = 0
        self.reads = 0

    in_waiting = 0

    def reset_input_buffer(self):
        pass

    def write(self, pkt):
        self.writes += 1
        if self.writes > self.ok_writes:
            raise FakeSerialException("write failed: [Errno 19] No such device")
        return len(pkt)

    def read(self, n):
        self.reads += 1
        return b""


def test_bus_turns_serial_exception_into_port_gone_and_stays_gone():
    link = VanishingLink()
    bus = Bus(link, timeout=0.001)
    try:
        bus.read_u8(41, 56)
        raise AssertionError("應該丟 PortGone")
    except PortGone as e:
        assert "序列埠不見了" in str(e) and "Errno 19" in str(e)
    assert link.writes == 1  # 序列埠不見不重送
    assert bus.gone is not None
    try:
        bus.write_u16(41, 46, 0)
        raise AssertionError("之後的讀寫也要直接丟 PortGone")
    except PortGone:
        pass
    assert link.writes == 1  # 沒有再碰 link


def _rig_with_unplug(at_s: float):
    clock = SimClock()
    link = SimLink([SimServo(40, mode=MODE_WHEEL), SimServo(41, mode=MODE_WHEEL)], clock=clock)
    link.inject("unplug", 41, at_s)
    lines: list[str] = []
    rig = TrackRig(Bus(link, timeout=0.001), RigConfig(40, 41), DriveConfig(), clock, out=lines.append)
    return rig, link, lines


def test_unplug_during_run_reports_bus_gone_and_does_not_claim_stopped():
    rig, link, lines = _rig_with_unplug(1.0)
    rig.check_ready()
    out = run_guarded(rig, lambda: rig.loop(3.0, command=lambda now: rig.drive.command(0.1, 0.0, now)),
                      out=lines.append)
    text = "\n".join(lines)
    assert out.result == "匯流排已斷" and not out.ok
    assert not out.stopped_confirmed and not out.torque_off_confirmed
    assert PORT_GONE_ADVICE in text and "切斷舵機電源" in text
    # 和實機一樣：程式送不出停車指令，模擬的舵機照最後的速度繼續轉
    assert abs(link.servo(40).speed) > 1000 and abs(link.servo(41).speed) > 1000


def test_unplug_during_ramp_to_stop_is_also_bus_gone():
    rig, link, lines = _rig_with_unplug(1.03)  # 跑 1.0 s 後開始照斜坡停，停到一半拔掉
    rig.check_ready()
    out = run_guarded(rig, lambda: rig.loop(1.0, command=lambda now: rig.drive.command(0.1, 0.0, now)),
                      out=lines.append)
    assert out.result == "匯流排已斷" and not out.ok and not out.stopped_confirmed
    assert PORT_GONE_ADVICE in "\n".join(lines)


def test_cli_run_unplug_exits_nonzero_with_clear_message_and_closes_log(tmp_path, capsys):
    log = tmp_path / "T4b.csv"
    assert main(["setup", "--sim", "--yes"]) == 0
    capsys.readouterr()
    rc = main(["run", "--sim", "--vx", "0.05", "--seconds", "3", "--sim-fault", "unplug@1.0", "--log", str(log)])
    out = capsys.readouterr().out
    assert rc == 1, out
    assert "Traceback" not in out
    assert "匯流排已斷" in out and "切斷舵機電源" in out
    assert "結果" in out and "扭力關未確認" in out
    assert f"紀錄：{os.path.abspath(log)}" in out
    rows = log.read_text(encoding="utf-8").splitlines()
    assert len(rows) > 10  # 拔掉之前的紀錄都在


def test_cli_scan_unplugged_exits_nonzero_without_traceback(capsys):
    rc = main(["scan", "--sim", "--sim-fault", "unplug@0"])
    out = capsys.readouterr().out
    assert rc == 1, out
    assert "序列埠不見了" in out and PORT_GONE_ADVICE in out
