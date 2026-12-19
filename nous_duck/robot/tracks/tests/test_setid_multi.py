"""setid 不拔線改 ID（--allow-others）與 setup 的設定快照。全部用 --sim 模擬匯流排（mock），沒有實機。

情境照使用者 2026-12-19 的車（整合線轉述）：匯流排上同時有 10、11、14、20、21、24、30–33，
14（右）、24（左）是沿用的腳踝舵機，要改成 41、40；11、21 鎖在履帶車上，不能讓它們轉。
"""
import json

import pytest

from duck_tracks import sim
from duck_tracks.__main__ import main, parse_ids
from duck_tracks.sts import BROADCAST, INST_SYNC_WRITE, INST_WRITE
from duck_tracks.wheel import (
    ADDR_GOAL_POS,
    ADDR_GOAL_SPEED,
    ADDR_MODE,
    ADDR_TORQUE,
    MODE_WHEEL,
    snapshot_problems,
)

CAR = "10,11,14,20,21,24,30-33"
CAR_IDS = parse_ids(CAR)


def car_link():
    """和 CLI 共用的那組模擬舵機（conftest 每個測試都會清掉）。"""
    return sim.shared_link(CAR_IDS)


def setid(*extra, ids=CAR):
    return main(["setid", "--sim", "--sim-ids", ids, "--yes", *extra])


def writes(link):
    return [(sid, addr, data) for sid, instr, addr, data in link.log if instr in (INST_WRITE, INST_SYNC_WRITE)]


def mem_of(link, sid):
    return bytes(link.servo(sid).mem[:56]), link.servo(sid).eeprom


# 成功 ------------------------------------------------------------------------


def test_multi_online_changes_only_from_and_leaves_others_untouched(capsys):
    link = car_link()
    others = [i for i in CAR_IDS if i != 14]
    before = {sid: mem_of(link, sid) for sid in others}

    assert setid("--from", "14", "--to", "41", "--allow-others") == 0
    out = capsys.readouterr().out
    assert "只會改 ID 14 → 41，其他不碰" in out
    assert "舊 ID 14 已經沒有回應" in out

    assert sorted(s.sid for s in link.servos) == sorted(others + [41])
    assert link.servo(41).mem[55] == 1  # 上鎖
    assert link.servo(41).eeprom[5] == 41  # 斷電後也是 41

    w = writes(link)
    # 只對 14（解鎖、寫 ID）和 41（上鎖）定址；沒有廣播、沒有其他 ID
    assert [(sid, addr) for sid, addr, _ in w] == [(14, 55), (14, 5), (41, 55)]
    assert all(sid != BROADCAST for sid, _, _, _ in link.log)
    # 不開扭力、不寫目標位置／速度
    assert not {ADDR_TORQUE, ADDR_GOAL_POS, ADDR_GOAL_SPEED} & {addr for _, addr, _ in w}
    # 其他 9 顆的記憶表（EEPROM 與控制區）完全沒變
    assert {sid: mem_of(link, sid) for sid in others} == before


def test_both_ankles_in_a_row_then_setup_touches_only_40_41(tmp_path, capsys):
    state = str(tmp_path / "car.json")
    base = ["--sim", "--sim-ids", CAR, "--sim-state", state, "--yes"]
    assert main(["setid", *base, "--from", "14", "--to", "41", "--allow-others"]) == 0
    assert main(["setid", *base, "--from", "24", "--to", "40", "--allow-others"]) == 0
    snap = str(tmp_path / "snap.json")
    assert main(["setup", *base, "--save-eeprom", snap]) == 0
    data = json.loads(open(state, encoding="utf-8").read())
    mems = {bytes.fromhex(s["mem"])[5]: bytes.fromhex(s["mem"]) for s in data["servos"]}
    assert sorted(mems) == sorted([10, 11, 20, 21, 30, 31, 32, 33, 40, 41])
    assert mems[40][ADDR_MODE] == MODE_WHEEL and mems[41][ADDR_MODE] == MODE_WHEEL
    for sid in (10, 11, 20, 21, 30, 31, 32, 33):
        assert mems[sid][ADDR_MODE] == 0 and mems[sid][ADDR_TORQUE] == 0
    saved = json.loads(open(snap, encoding="utf-8").read())
    assert saved["mock"] is True and set(saved["servos"]) == {"40", "41"}
    assert saved["servos"]["41"]["mode"] == 0  # 寫入前的快照


# 拒絕（每一種都不能有任何寫入）-------------------------------------------------


def _refused_without_writes(rc, want_rc=1):
    assert rc == want_rc
    assert writes(car_link()) == []


def test_to_already_online_refused(capsys):
    _refused_without_writes(setid("--from", "14", "--to", "24", "--allow-others", "--force"))
    assert "已經有舵機在用" in capsys.readouterr().out


def test_from_not_online_refused(capsys):
    _refused_without_writes(setid("--from", "13", "--to", "41", "--allow-others"))
    assert "--from 13 沒有回應" in capsys.readouterr().out


def test_without_allow_others_still_single_only(capsys):
    _refused_without_writes(setid("--from", "14", "--to", "41"))
    assert "預設一次只能接一顆" in capsys.readouterr().out
    _refused_without_writes(setid("--to", "41"))


def test_allow_others_needs_from(capsys):
    assert setid("--to", "41", "--allow-others") == 2
    assert "一定要同時給 --from" in capsys.readouterr().out
    assert car_link().log == []  # 連匯流排都沒開始用


@pytest.mark.parametrize("sid", [10, 11, 20, 21, 30, 33])
def test_kept_joints_cannot_be_renamed_in_multi_mode(sid, capsys):
    """11、21 鎖在履帶車上：改了它的 ID，之後 setup 可能把它當履帶改成輪模式。"""
    assert setid("--from", str(sid), "--to", "41", "--allow-others") == 2
    assert "留在身上的關節" in capsys.readouterr().out
    assert car_link().log == []


@pytest.mark.parametrize("hot", [14, 31])
def test_refuses_when_any_torque_is_on(hot, capsys):
    link = car_link()
    link.servo(hot).mem[ADDR_TORQUE] = 1
    _refused_without_writes(setid("--from", "14", "--to", "41", "--allow-others"))
    assert f"ID [{hot}] 的扭力是開著的" in capsys.readouterr().out


def test_single_mode_also_refuses_torque_on(capsys):
    link = sim.shared_link([1])
    link.servo(1).mem[ADDR_TORQUE] = 1
    assert setid("--from", "1", "--to", "40", ids="1") == 1
    assert [e for e in link.log if e[1] == INST_WRITE] == []


def test_low_voltage_refused():
    link = car_link()
    link.servo(14).supply_v = 5.5
    link.servo(14)._refresh()
    _refused_without_writes(setid("--from", "14", "--to", "41", "--allow-others"))


def test_reports_when_another_id_disappears_after_write(capsys):
    """寫完後其他 ID ping 不到要報錯（模擬 30 在改 ID 之後不回應）。"""
    rc = main(["setid", "--sim", "--sim-ids", CAR, "--yes", "--from", "14", "--to", "41", "--allow-others",
               "--sim-fault", "noreply:30@0.01"])
    assert rc == 1
    out = capsys.readouterr().out
    assert "[30] ping 不到" in out and "工具沒有寫它們" in out
    assert {sid for sid, _, _ in writes(car_link())} == {14, 41}


# setup 的設定快照（拆下來的腳踝舵機不是出廠值）--------------------------------


def _snap(**over):
    base = dict(status_return_level=1, min_angle_limit=0, max_angle_limit=4095, max_voltage=90, min_voltage=40,
                max_torque=1000, torque_limit=1000, position_offset=0, mode=0, acceleration=0)
    base.update(over)
    return base


def test_snapshot_defaults_have_no_problems():
    assert snapshot_problems(_snap(), 7.4) == ([], [])


def test_snapshot_flags_ankle_leftovers():
    refuse, warn = snapshot_problems(
        _snap(min_angle_limit=600, max_angle_limit=3500, position_offset=0x800 | 120, torque_limit=800,
              acceleration=50, status_return_level=0, max_voltage=76), 7.4)
    assert refuse == []
    text = "\n".join(warn)
    assert "600–3500" in text and "沒有查證" in text
    assert "位置偏移（31）是 -120" in text
    assert "扭力限制（48）是 800/1000" in text
    assert "加速度（41）是 50" in text
    assert "回應等級（8）是 0" in text
    assert "接近電壓上限 7.6 V" in text


@pytest.mark.parametrize("mode", [2, 3])
def test_snapshot_refuses_unknown_mode(mode):
    refuse, _ = snapshot_problems(_snap(mode=mode), 7.4)
    assert refuse and f"是 {mode}" in refuse[0]


def test_setup_refuses_unknown_mode_without_writes(capsys):
    link = sim.shared_link([40, 41])
    link.servo(41).mem[ADDR_MODE] = 3
    assert main(["setup", "--sim", "--yes"]) == 1
    assert "這次沒有寫入" in capsys.readouterr().out
    assert [e for e in link.log if e[1] == INST_WRITE] == []


def test_setup_prints_ankle_angle_limits(capsys):
    link = sim.shared_link([40, 41])
    link.servo(40)._put16(9, 1000)
    link.servo(40)._put16(11, 3000)
    assert main(["setup", "--sim", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "設定快照" in out and "左履帶 ID 40：角度上下限是 1000–3000" in out


# scan／describe 印扭力（只讀）-------------------------------------------------


def test_scan_prints_torque_state_read_only(capsys):
    link = car_link()
    link.servo(31).mem[ADDR_TORQUE] = 1
    assert main(["scan", "--sim", "--sim-ids", CAR]) == 0
    out = capsys.readouterr().out
    for sid in (11, 21, 14, 24):
        assert f"ID {sid}：STS3215，位置模式，扭力關，" in out
    assert "ID 31：STS3215，位置模式，扭力開，" in out
    assert writes(link) == []  # scan 只讀


def test_describe_torque_read_failure_is_not_reported_as_off():
    from duck_tracks.__main__ import describe
    from duck_tracks.sim import SimClock, SimLink, SimServo
    from duck_tracks.sts import Bus, BusError

    class TorqueUnreadable(Bus):
        def read(self, sid, addr, n):
            if addr == ADDR_TORQUE:
                raise BusError(f"ID {sid} 沒有回應")
            return super().read(sid, addr, n)

    bus = TorqueUnreadable(SimLink([SimServo(11)], clock=SimClock()), timeout=0.001)
    text = describe(bus, 11)
    assert "扭力讀取失敗" in text and "扭力關" not in text


def test_failure_after_unlock_prints_current_state(capsys):
    """寫 ID 後新 ID 沒回應：停下來，照實印出新舊 ID 現在有沒有回應（同 servo_swap_id 的做法）。"""
    link = car_link()
    real_write = link.servo(14).write

    def drop_id_write(addr, data):  # 模擬 ID 那一筆沒有寫進去
        if addr != 5:
            real_write(addr, data)

    link.servo(14).write = drop_id_write
    assert setid("--from", "14", "--to", "41", "--allow-others") == 1
    out = capsys.readouterr().out
    assert "停在這裡" in out and "現況：ID 14 有回應、ID 41 沒回應" in out
    assert [(sid, addr) for sid, addr, _ in writes(link)] == [(14, 55), (14, 5)]
