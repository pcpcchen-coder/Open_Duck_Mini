"""拆腿版機體設定（body_profile=legless）在 duckd 這邊的行為。

模擬匯流排（mock）與模擬身體，不需要硬體；沒有在拆腿的實機上跑過。
重點：拆腿版時 duckd 不對 ID 12～14、22～24 下任何指令；ID 10、11、20、21 只讀、只關扭力；
雙足步態、接手腿、蹲低起立都拒絕並說明原因；頭部照舊。預設（沒有設定檔）維持雙足。
"""
import argparse
import json

import pytest
from conftest import make_harness
from test_head_real import Clock, SpyBus
from test_walk_session import Rig

from duckd.__main__ import load_profile
from duckd.body import EngageError
from duckd.gait_host_main import legless_refusal
from duckd.head_real import HEAD_IDS, HeadBody, HeadOnlyBus, LegAccessBlocked
from duckd.limits import LEG_SERVO_IDS, Limits
from duckd.localctl import handle

from servo_console.body_profile import (
    LEGLESS_REMOVED_IDS,
    LEGLESS_TORQUE_LOCKED_IDS,
    BodyProfileError,
    load_body_profile,
)

LEGLESS = load_body_profile(override="legless")


def legless_body(tmp_path, *, hips_on=True, hips_missing=False):
    ids = sorted(HEAD_IDS | LEGLESS_TORQUE_LOCKED_IDS)  # 匯流排上沒有 12～14、22～24
    bus = SpyBus(ids)
    for i in LEGLESS_TORQUE_LOCKED_IDS:
        bus.torque[i] = hips_on
    if hips_missing:
        bus.missing |= set(LEGLESS_TORQUE_LOCKED_IDS)
    cfg = tmp_path / "duck_config.json"
    cfg.write_text(json.dumps({"joints_offsets": {}}))
    body = HeadBody(Limits(), lambda: bus, cfg, clock=Clock(), mock=True, torque_locked_ids=LEGLESS_TORQUE_LOCKED_IDS)
    return body, bus


def test_passive_ids_are_read_and_torque_off_only():
    bus = SpyBus(sorted(HEAD_IDS | LEG_SERVO_IDS))
    bus.open()
    b = HeadOnlyBus(bus, HEAD_IDS, passive=LEGLESS_TORQUE_LOCKED_IDS)
    b.read_status([10, 11, 20, 21])
    b.set_torque([10, 21], False)
    with pytest.raises(LegAccessBlocked, match="鎖定關扭力"):
        b.set_torque([10], True)
    with pytest.raises(LegAccessBlocked, match="鎖定關扭力"):
        b.write_goals({11: 0.0})
    for i in LEGLESS_REMOVED_IDS:
        with pytest.raises(LegAccessBlocked):
            b.read_status([i])
    assert bus.touched_write == {10, 21}
    assert all(on is False for _, on in bus.torque_calls)


def test_legless_engage_turns_hip_torque_off_and_head_works(tmp_path):
    body, bus = legless_body(tmp_path, hips_on=True)
    body.engage()
    assert body.locked_report["torque_off_confirmed"] and body.locked_report["turned_off"] == [10, 11, 20, 21]
    assert all(not bus.torque[i] for i in LEGLESS_TORQUE_LOCKED_IDS)
    assert all(bus.torque[i] for i in HEAD_IDS)
    for k in range(20):
        body.step({"head_yaw": 0.2, "neck_pitch": 0.0, "head_pitch": 0.0, "head_roll": 0.0}, None, 100.0 + 0.02 * k)
        body.read(100.0 + 0.02 * k)
    assert any(32 in w for w in bus.writes)  # 頭真的有在動（下面的「沒碰到」才有意義）
    assert not bus.touched_write & LEGLESS_REMOVED_IDS
    assert (bus.touched_write & LEGLESS_TORQUE_LOCKED_IDS) == LEGLESS_TORQUE_LOCKED_IDS  # 只有關扭力那一次
    assert all(on is False for ids, on in bus.torque_calls if set(ids) & LEGLESS_TORQUE_LOCKED_IDS)
    assert not set().union(*bus.writes) & (LEGLESS_TORQUE_LOCKED_IDS | LEGLESS_REMOVED_IDS)


def test_legless_engage_reports_unreadable_hips_without_blocking_head(tmp_path):
    body, bus = legless_body(tmp_path, hips_missing=True)
    body.engage()
    assert body.engaged
    assert not body.locked_report["torque_off_confirmed"] and "讀不到" in body.locked_report["error"]


def test_legless_and_legs_cannot_be_combined(tmp_path):
    with pytest.raises(ValueError):
        HeadBody(Limits(), lambda: SpyBus([30]), tmp_path / "x.json", mock=True, legs=True,
                 torque_locked_ids=LEGLESS_TORQUE_LOCKED_IDS)


def test_load_profile_ignores_legs_flag_when_legless(tmp_path):
    f = tmp_path / "body_profile.json"
    f.write_text('{"body": "legless"}')
    args = argparse.Namespace(body_profile=None, body_profile_file=f, legs=True)
    profile, notes = load_profile(args)
    assert profile.legless and args.legs is False and notes == {"legs_flag_ignored": True}
    args = argparse.Namespace(body_profile=None, body_profile_file=tmp_path / "none.json", legs=True)
    profile, notes = load_profile(args)
    assert profile.name == "biped" and args.legs is True and notes == {}
    f.write_text('{"body": "wheels"}')
    with pytest.raises(BodyProfileError):
        load_profile(argparse.Namespace(body_profile=None, body_profile_file=f, legs=False))


def test_legless_core_refuses_legs_and_walk_with_reason():
    h = make_harness()
    h.core.body_profile = LEGLESS
    with pytest.raises(EngageError, match="拆腿版"):
        h.core.engage_legs(h.t)
    res = h.core.posture_command("crouch", None, h.t)
    assert not res["ok"] and "拆腿版" in res["error"]
    assert "legless" in h.core.capabilities()["walk"]["reason"]
    res = handle(h.core, None, {"cmd": "walk-start"}, now=h.t)
    assert not res["ok"] and "拆腿版" in res["error"]
    st = handle(h.core, None, {"cmd": "status"}, now=h.t)
    assert st["body_profile"]["name"] == "legless" and st["body_profile"]["biped_gait_allowed"] is False
    h.core.engage(h.t)  # 頭部照舊
    assert h.core.engaged


def test_walk_session_refuses_when_legless():
    r = Rig()
    r.core.body_profile = LEGLESS
    res = r.w.start(r.h.t)
    assert not res["ok"] and "拆腿版" in res["error"] and r.w.state == "idle"


def test_biped_default_status_and_walk_unchanged():
    r = Rig()
    st = handle(r.core, None, {"cmd": "status"}, now=r.h.t)
    assert st["body_profile"]["name"] == "biped"
    assert r.w.start(r.h.t, suspended=True)["ok"]


def test_gait_host_refuses_to_start_when_legless(tmp_path):
    f = tmp_path / "body_profile.json"
    assert legless_refusal(f) is None  # 沒有設定檔＝雙足
    f.write_text('{"body": "legless"}')
    assert "拆腿版" in legless_refusal(f)
    f.write_text("{")
    assert "讀不懂" in legless_refusal(f)
