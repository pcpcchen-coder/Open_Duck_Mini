"""鏡頭服務讀設定、回報與即時狀態：合成畫面（mock）、假 duckd、暫存資料夾裡的設定檔。沒有真的鏡頭、沒有上 Pi。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from duck_perception import camera_service, camera_settings
from duck_perception.camera_service import add_settings_path, calibration_state, read_privacy
from duck_perception.camera_settings import IDLE_KEY, OPEN_MAX_KEY, PHOTO_KEY, PRIVACY_KEY, WHY_TEXT, CameraSettings, StatusFile

from test_camera_service import BANNED, _strings
from test_front_service import CALIB
from test_photo import PhotoRig

add_settings_path()
from duck_settings import reader  # noqa: E402

STATUS_KEYS = {"v", "at", "camera", "doing", "why", "calibration", "args_in_use"}


def save(d, revision=1, **values):
    doc = {"schema_version": 1, "revision": revision, "values": {k.replace("__", "."): v for k, v in values.items()}}
    (d / "settings.json").write_text(json.dumps(doc), encoding="utf-8")


def rig(d, photo_arg=False, **kw):
    r = PhotoRig(**kw)
    r.svc.privacy_fn = lambda: read_privacy(d)
    r.svc.settings = CameraSettings(d, photo_arg)
    r.svc.status_file = StatusFile(d / "status.json", r.clock, lambda: 1000.0 + r.clock.t)
    r.svc.calibration = "missing"
    return r


def applied(d):
    return json.loads((d / "applied/duck-camera.json").read_text(encoding="utf-8"))


def live(d):
    m = json.loads((d / "status.json").read_text(encoding="utf-8"))
    assert set(m) == STATUS_KEYS
    return m


# ---- 設定與啟動參數誰優先 ----


@pytest.mark.parametrize("values, arg, want, from_args", [
    ({}, True, True, True),  # 沒寫：更新之後不會無聲關掉
    ({}, False, False, True),  # 也不會無聲打開
    ({"camera__photo": False}, True, False, False),
    ({"camera__photo": True}, False, True, False),
    ({"camera__photo": "yes"}, True, False, False),  # 不合格：當成關，不退回啟動參數
])
def test_stored_setting_wins_and_bad_value_means_off(tmp_path, values, arg, want, from_args):
    save(tmp_path, **values)
    v = CameraSettings(tmp_path, arg).read()
    assert v.photo is want and (v.from_args == (PHOTO_KEY,)) is from_args and bool(v.problems) is (values.get("camera__photo") == "yes")


def test_broken_file_turns_photo_off_and_missing_file_keeps_the_argument(tmp_path):
    s = CameraSettings(tmp_path, True)
    assert s.read().photo is True  # 隱私設定那邊檔案不在就不准開鏡頭
    (tmp_path / "settings.json").write_text("{broken", encoding="utf-8")
    assert s.read().photo is False and s.read().problems


def test_file_from_a_newer_version_does_not_silently_turn_photo_off(tmp_path):
    (tmp_path / "settings.json").write_text(json.dumps({"schema_version": 99, "values": {}}), encoding="utf-8")
    assert CameraSettings(tmp_path, True).read().photo is True


def test_bad_seconds_fall_back_to_the_default(tmp_path):
    save(tmp_path, camera__photo_idle_s=5000, camera__photo_open_max_s=60)
    v = CameraSettings(tmp_path).read()
    assert (v.photo_idle_s, v.photo_open_max_s) == (30.0, 60.0) and len(v.problems) == 1


# ---- 執行中切換 ----


def test_turning_photo_off_closes_the_camera_within_a_second_and_on_works_again(tmp_path):
    save(tmp_path, camera__photo=True)
    r = rig(tmp_path)
    r.want("open")
    r.run_quiet(3.0)
    assert r.photo_open and r.answers[-1]["ok"]
    save(tmp_path, 2, camera__photo=False)
    r.run_quiet(1.1)
    assert not r.photo_open
    n, ready = len(r.answers), len(r.ready)
    r.want(req=2)
    r.run_quiet(4.0)
    assert not r.photo_open and len(r.photo_sources) == 1 and (len(r.answers), len(r.ready)) == (n, ready)
    save(tmp_path, 3, camera__photo=True)
    r.want(req=3)
    r.run_quiet(5.0)
    assert r.answers[-1]["ok"] and "jpeg_b64" in r.answers[-1]


def test_ready_keeps_coming_after_duckd_refuses_it(tmp_path, monkeypatch):
    """duckd 那邊拍照關著時回 `photo_off`：照樣每 2 秒重報，之後從頁面打開不用重啟任何服務。"""
    from duck_perception import eyes_gate
    from duck_perception.photo import ReadySender

    asked = []
    monkeypatch.setattr(eyes_gate, "request_duckd", lambda msg, *a, **k: asked.append(msg) or {"ok": False, "error": "photo_off"})
    save(tmp_path, camera__photo=False)
    r = rig(tmp_path)
    sender = ReadySender()

    def send(msg):
        sender(msg)
        sender._thread.join(5)

    r.svc.send_photo_ready = send
    r.run_quiet(5.0)
    assert asked == []  # 兩邊都關著
    save(tmp_path, 2, camera__photo=True)
    r.run_quiet(9.0)
    assert 4 <= len(asked) <= 5 and all(m["cmd"] == "photo-ready" and m["ready"] for m in asked)


def test_request_waiting_when_photo_is_turned_off_is_refused(tmp_path):
    save(tmp_path, camera__photo=True)
    r = rig(tmp_path)
    r.ring_s = 99.0
    r.want()
    r.run_quiet(0.5)
    save(tmp_path, 2, camera__photo=False)
    r.run_quiet(1.0)
    assert not r.photo_open and [(a["ok"], a["reason"]) for a in r.answers] == [(False, "privacy")]


def test_camera_master_switch_closes_and_reopens(tmp_path):
    save(tmp_path, camera__photo=True, privacy__camera=True)
    r = rig(tmp_path)
    r.want("open")
    r.run_quiet(3.0)
    save(tmp_path, 2, camera__photo=True, privacy__camera=False)
    r.run_quiet(1.1)
    assert not r.photo_open and live(tmp_path)["why"] == WHY_TEXT["privacy"]
    save(tmp_path, 3, camera__photo=True, privacy__camera=True)
    r.want(req=2)
    r.run_quiet(4.0)
    assert r.answers[-1]["ok"]


def test_idle_and_max_seconds_come_from_the_settings(tmp_path):
    save(tmp_path, camera__photo=True, camera__photo_idle_s=10)
    r = rig(tmp_path)
    r.want("open")
    r.run_quiet(9.0)
    assert r.photo_open
    r.run_quiet(4.0)
    assert not r.photo_open
    save(tmp_path, 2, camera__photo=True, camera__photo_idle_s=120, camera__photo_open_max_s=30)
    r.want("open", req=2)
    r.run_quiet(29.0)
    assert r.photo_open
    r.run_quiet(3.0)
    assert not r.photo_open


def test_settings_failure_does_not_stop_the_front_obstacles(tmp_path):
    save(tmp_path)
    r = rig(tmp_path, photo_arg=True)
    r.svc.settings.read = lambda: 1 / 0
    r.svc.settings.report = lambda *a: 1 / 0
    r.requested = True
    r.run_quiet(1.0, dt=0.1)
    assert r.front_open


# ---- 回報 ----


def test_report_uses_the_shared_format_and_is_written_only_on_change(tmp_path):
    save(tmp_path, 7, camera__photo=True)
    r = rig(tmp_path)
    r.run_quiet(1.5)
    m = applied(tmp_path)
    assert set(m) == {"service", "pid", "schema_version", "revision", "values", "note", "applied_at"}
    assert m["service"] == "duck-camera" and m["revision"]["preference"] == 7
    assert m["values"] == {PRIVACY_KEY: True, PHOTO_KEY: True, IDLE_KEY: 30.0, OPEN_MAX_KEY: 120.0}
    assert reader.read_applied(tmp_path, "duck-camera") == m
    r.want("open")  # 開關鏡頭不會重寫：SD 卡上不留下什麼時候開過
    r.run_quiet(40.0)
    assert len(r.photo_sources) == 1 and applied(tmp_path) == m
    assert [p.name for p in (tmp_path / "applied").iterdir()] == ["duck-camera.json"]


def test_report_shows_the_value_really_in_use(tmp_path):
    save(tmp_path)
    r = rig(tmp_path, photo_arg=True)
    r.run_quiet(0.5)
    m = applied(tmp_path)
    assert m["values"][PHOTO_KEY] is True and PHOTO_KEY in m["note"]
    assert live(tmp_path)["args_in_use"] == ["photo"]
    save(tmp_path, 2, camera__photo=False)
    r.run_quiet(1.1)
    assert applied(tmp_path)["values"][PHOTO_KEY] is False and live(tmp_path)["args_in_use"] == []


def test_report_says_why_photo_has_no_effect(tmp_path):
    save(tmp_path, camera__photo=True)
    r = rig(tmp_path)
    r.present = False
    r.run_quiet(0.5)
    assert applied(tmp_path)["inactive"] == {PHOTO_KEY: "沒有接鏡頭"} and live(tmp_path)["why"] == WHY_TEXT["no_camera"]
    (tmp_path / "settings.json").write_text("{broken", encoding="utf-8")
    r.run_quiet(1.1)
    m = applied(tmp_path)
    assert m["values"][PRIVACY_KEY] is False and m["values"][PHOTO_KEY] is False and m["alerts"]


def test_unwritable_places_do_not_stop_the_service(tmp_path):
    save(tmp_path, camera__photo=True)
    (tmp_path / "applied").write_text("不是資料夾", encoding="utf-8")
    r = rig(tmp_path)
    r.svc.status_file = StatusFile(tmp_path / "沒有這個資料夾" / "status.json", r.clock)
    r.want()
    r.run_quiet(4.0)
    assert r.answers[-1]["ok"]


# ---- 即時狀態 ----


def test_status_follows_what_the_camera_is_doing(tmp_path):
    save(tmp_path, camera__photo=True)
    r = rig(tmp_path, calib=CALIB)
    r.run_quiet(0.2)
    m = live(tmp_path)
    assert (m["camera"], m["doing"], m["why"], m["calibration"]) == ("off", "none", "現在沒有事要用鏡頭", "missing")
    r.want("open")
    r.run_quiet(3.0)
    assert (live(tmp_path)["camera"], live(tmp_path)["doing"], live(tmp_path)["why"]) == ("on", "photo", None)
    r.ask, r.requested = None, True
    r.run_quiet(1.0, dt=0.1)
    assert (live(tmp_path)["camera"], live(tmp_path)["doing"]) == ("on", "front")


@pytest.mark.parametrize("look, want", [(None, "front"), (SimpleNamespace(door=None), "tags"), (SimpleNamespace(door=object()), "door")])
def test_status_tells_navigation_uses_apart(tmp_path, look, want):
    save(tmp_path)
    r = rig(tmp_path)
    r.requested = True
    r.run_quiet(1.0, dt=0.1)
    r.svc.tags = SimpleNamespace(look=look, requests=SimpleNamespace(allow_tags=True, allow_door=False))
    r.svc._write_status()
    assert live(tmp_path)["doing"] == want and live(tmp_path)["args_in_use"] == ["tags"]


def test_settings_page_understands_the_status_and_the_report(tmp_path):
    """真的設定頁程式讀真的鏡頭服務寫的檔（兩端都是這個 repo 的程式，鏡頭與 duckd 是假的）。"""
    from duck_settings import status

    save(tmp_path, camera__photo_idle_s=60)
    r = rig(tmp_path, photo_arg=True)
    r.run_quiet(1.5)
    got = status.camera_live(tmp_path / "status.json", now=1000.0 + r.clock.t)
    assert got["ok"] and got["camera"] == "off" and got["why"] == WHY_TEXT["idle"] and "不知道" not in (got["doing_label"], got["calibration_label"])
    assert not status.camera_live(tmp_path / "status.json", now=1020.0 + r.clock.t)["ok"]
    e = status.effects(reader.load(tmp_path), tmp_path, {"duck-camera": {"state": "active"}})
    assert {e[k]["state"] for k in (PRIVACY_KEY, IDLE_KEY, OPEN_MAX_KEY)} == {"applied"}
    save(tmp_path, 2, camera__photo_idle_s=90)
    assert status.effects(reader.load(tmp_path), tmp_path, {"duck-camera": {"state": "active"}})[IDLE_KEY]["state"] == "pending"


def test_status_time_keeps_moving_when_nothing_changes(tmp_path):
    save(tmp_path)
    r = rig(tmp_path)
    r.run_quiet(0.2)
    first = live(tmp_path)["at"]
    r.run_quiet(5.0)
    assert 3.0 <= live(tmp_path)["at"] - first <= 5.2


def test_status_is_only_written_under_systemd(monkeypatch, tmp_path):
    monkeypatch.delenv("RUNTIME_DIRECTORY", raising=False)
    assert StatusFile.default_path() is None
    monkeypatch.setenv("RUNTIME_DIRECTORY", str(tmp_path))
    assert StatusFile.default_path() == tmp_path / "status.json"


def test_calibration_state(tmp_path):
    f = tmp_path / "c.json"
    assert calibration_state(f, None, "沒有這個檔") == "missing"
    f.write_text("{}", encoding="utf-8")
    assert calibration_state(f, None, "格式不對") == "invalid"
    assert calibration_state(f, CALIB, None) == ("invalid" if CALIB.mock else "ok")
    assert calibration_state(f, SimpleNamespace(mock=False), None) == "ok"


def test_output_never_claims_whether_anyone_is_there():
    assert [s for s in _strings(camera_settings) + _strings(camera_service) if BANNED.search(s)] == []
