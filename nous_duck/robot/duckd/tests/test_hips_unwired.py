"""拆腿版、髖舵機（ID 10、11、20、21）沒接線或拆掉（body_profile.json 的 hips）時 duckd 的行為。

模擬匯流排（mock），不需要硬體；**沒有在拔掉髖舵機線的實機上跑過**。
"""
import json
import logging
import sys

import pytest
from conftest import make_harness
from test_head_real import Clock, SpyBus

import duckd.__main__ as M
from duckd.body import EngageError
from duckd.head_real import HEAD_IDS, HeadBody, LegAccessBlocked
from duckd.limits import Limits
from duckd.localctl import handle
from duckd.tracks import DRIVE_IDS, TrackDrive

from duck_tracks.calibration import TrackCalibration, calibrated
from servo_console.body_profile import LEGLESS_TORQUE_LOCKED_IDS as HIPS
from servo_console.body_profile import make_profile

CAL = calibrated(TrackCalibration(40, 41, -1, 1, "fixture"))


class ReadSpy(SpyBus):
    """多記下每一次讀狀態碰到的 ID。"""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.status_reads: list[tuple[int, ...]] = []

    def read_status(self, ids):
        self.status_reads.append(tuple(ids))
        return super().read_status(ids)


def rig(tmp_path, hips, *, on_bus=()):
    """照 __main__ 的接法：髖的清單全部從機體設定來。`on_bus`＝實際還接著的髖。"""
    prof = make_profile("legless", "測試", hips)
    bus = ReadSpy(sorted(HEAD_IDS | DRIVE_IDS | set(on_bus)))
    bus._wheel_init()
    bus.mode.update({i: 1 for i in DRIVE_IDS})
    cfg = tmp_path / "duck_config.json"
    cfg.write_text(json.dumps({"joints_offsets": {}}))
    body = HeadBody(Limits(), lambda: bus, cfg, clock=Clock(), mock=True, torque_locked_ids=prof.torque_locked_ids,
                    drive_ids=DRIVE_IDS, absent_ids=prof.absent_ids)
    return prof, bus, body, TrackDrive(body.drive_io, calibration=CAL, removed_ids=prof.absent_ids)


def run_reads(body, n=300, dt=0.02):
    """跑 6 秒（髖部檢查是每 2 秒一次），回傳最後一次讀值。"""
    now = 100.0
    for _ in range(n):
        now += dt
        body.step({"head_yaw": 0.2, "neck_pitch": 0.0, "head_pitch": 0.0, "head_roll": 0.0}, None, now)
        body.controller.clock.t = now
        r = body.read(now)
    return r


@pytest.mark.parametrize("hips", ["unwired", "removed"])
def test_absent_hips_are_never_read_or_written(tmp_path, hips, caplog):
    prof, bus, body, t = rig(tmp_path, hips)
    with caplog.at_level(logging.WARNING):
        body.engage()
        run_reads(body)
        assert t.start(0.0)["ok"]
    assert body.engaged and body.locked_report is None
    assert not set().union(*bus.status_reads) & HIPS  # 不再每 2 秒去讀
    assert not bus.touched_write & HIPS
    assert "髖部鎖定檢查" not in caplog.text
    h = make_harness(body=body, engage=False)
    h.core.body_profile = prof
    st = handle(h.core, None, {"cmd": "status"}, now=h.t)["body_profile"]
    assert st["hips"] == hips and st["hips_locked"] is None and st["torque_locked"] == []


@pytest.mark.parametrize("hips", ["unwired", "removed"])
def test_engage_refused_when_hips_still_answer(tmp_path, hips):
    """設定已改、線還沒拔：不接手，說明怎麼辦，而且一個寫入都沒有。"""
    _, bus, body, _ = rig(tmp_path, hips, on_bus=(11, 21))
    with pytest.raises(EngageError, match=r"\[11, 21\].*設定與實機不符"):
        body.engage()
    assert not body.engaged and not bus.touched_write


def test_drive_start_refused_when_hip_appears_later(tmp_path):
    _, bus, body, t = rig(tmp_path, "unwired")
    body.engage()
    bus.pos[20] = 0.0  # 接手之後才出現
    r = t.start(0.0)
    assert not r["ok"] and "[20]" in r["error"] and "設定與實機不符" in r["error"]
    assert not any(bus.torque[i] for i in DRIVE_IDS)


def test_absent_hips_can_only_be_pinged(tmp_path):
    _, bus, body, _ = rig(tmp_path, "unwired")
    body.engage()
    b = body.controller.bus
    assert b.ping(sorted(HIPS)) == []
    for call in (lambda: b.read_status([10]), lambda: b.set_torque([11], True), lambda: b.set_torque([11], False),
                 lambda: b.write_goals({21: 0.0}), lambda: b.write_speeds({20: 10})):
        with pytest.raises(LegAccessBlocked):
            call()


def test_new_program_with_old_setting_and_wired_hips_still_works(tmp_path):
    """空窗：程式先更新、設定沒改、線還接著——頭照常接手，四顆照舊鎖定關扭力。"""
    _, bus, body, t = rig(tmp_path, "wired", on_bus=HIPS)
    bus.torque.update({i: True for i in HIPS})
    body.engage()
    assert body.locked_report["torque_off_confirmed"] and body.locked_report["turned_off"] == sorted(HIPS)
    assert t.start(0.0)["ok"]


@pytest.mark.parametrize("volt,temp,block,faults", [
    (7.8, 30, None, []),
    (6.0, 30, "low_battery", ["low_voltage"]),
    (7.8, 70, "overheat", ["servo_overheat"]),
])
def test_voltage_and_temperature_decisions_same_without_hips(tmp_path, volt, temp, block, faults):
    """duckd 的電壓、溫度只取頭部 4 顆：髖在不在線上，判斷都一樣。"""
    got = {}
    for hips, on in (("wired", HIPS), ("unwired", ())):
        d = tmp_path / hips
        d.mkdir()
        _, bus, body, _ = rig(d, hips, on_bus=on)
        body.engage()
        assert set(body.controller.ids) == HEAD_IDS
        bus.voltage = volt
        bus.temp[31] = temp
        r = run_reads(body)
        got[hips] = (r.voltage_v, r.servo_temp_max_c, r.block and r.block[0], r.faults)
    assert got["wired"] == got["unwired"]
    assert got["unwired"][2] == block and got["unwired"][3] == faults


def test_main_wires_the_setting_file_through(tmp_path, monkeypatch):
    """從設定檔一路到 HeadBody 與 TrackDrive：四個 ID 換到「不該在線上」那組。"""
    f = tmp_path / "body_profile.json"
    f.write_text('{"body": "legless", "hips": "unwired"}')
    cal = tmp_path / "tracks.json"
    seen = {}

    class Stop(Exception):
        pass

    def fake_real(limits, serial, config, **kw):
        seen.update(kw)
        raise Stop

    monkeypatch.setattr(HeadBody, "real", fake_real)
    monkeypatch.setattr(sys, "argv", ["duckd", "--body", "head", "--body-profile-file", str(f), "--tracks", "--no-eyes",
                                      "--tracks-calibration", str(cal)])
    with pytest.raises(Stop):
        M.main()
    assert seen["torque_locked_ids"] == frozenset() and HIPS <= seen["absent_ids"] and len(seen["absent_ids"]) == 10
