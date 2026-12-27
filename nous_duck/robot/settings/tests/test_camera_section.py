"""鏡頭分區：沒寫和寫壞了分得出來、兩個服務都回報才算生效、頁面顯示實際值、即時狀態。

`ready` 用 mock 的 schema（`camera_ready.py`）：真的程式還沒接，這裡只驗設定這一端的規則。
"""
import json
import time

import pytest
from camera_ready import ready_settings, report

from duck_settings import schema, status
from duck_settings.reader import load
from duck_settings.store import SaveError

UP = {"duck-camera": {"state": "active"}, "duckd": {"state": "active"}}


@pytest.fixture
def ready(monkeypatch):
    settings = ready_settings()
    monkeypatch.setattr(schema, "SETTINGS", settings)
    monkeypatch.setattr(schema, "BY_KEY", {s.key: s for s in settings})


def write(directory, values, raw=None):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "settings.json").write_text(raw if raw is not None else json.dumps({"schema_version": 1, "revision": 3, "values": values}), encoding="utf-8")


def on_disk(store):
    return json.loads((store.directory / "settings.json").read_text(encoding="utf-8"))["values"]


# ---------------------------------------------------------------- 讀取器
def test_unset_follows_the_arguments_but_broken_means_off(tmp_path):
    for values, source, with_arg in (({}, "unset", True), ({"camera.photo": True}, "file", True), ({"camera.photo": False}, "file", False),
                                     ({"camera.photo": "yes"}, "invalid", False), ({"camera.photo": None}, "invalid", False), ({"camera.photo": 1}, "invalid", False)):
        write(tmp_path, values)
        v = load(tmp_path)
        assert (v.source("camera.photo"), v.pick("camera.photo", True)) == (source, with_arg), values
        assert v.invalid == ({"camera.photo"} if source == "invalid" else set()) and not v.unreadable


@pytest.mark.parametrize("raw", ["{壞掉", "[]", "", '{"values": []}', '{"values": null}', '{"schema_version": "x", "values": {}}'])
def test_a_broken_file_is_not_the_same_as_unset(tmp_path, raw):
    write(tmp_path, None, raw)
    v = load(tmp_path)
    assert v.unreadable == {"preference"} and v.source("camera.photo") == "unreadable" and v.pick("camera.photo", True) is False and v.problems


def test_a_newer_file_format_is_still_used(tmp_path):
    """各服務版本不同步時，認得的項目照用；不能因此把拍照無聲關掉。"""
    write(tmp_path, None, '{"schema_version": 99, "revision": 3, "values": {"camera.photo": true, "camera.from_the_future": 1}}')
    v = load(tmp_path)
    assert not v.unreadable and v.source("camera.photo") == "file" and v.pick("camera.photo", False) is True and v.problems
    write(tmp_path, None, '{"schema_version": 99, "values": {}}')
    assert load(tmp_path).source("camera.photo") == "unset" and load(tmp_path).pick("camera.photo", True) is True


def test_missing_file_is_unset_and_bad_bytes_do_not_crash(tmp_path):
    assert load(tmp_path).source("camera.photo") == "unset" and not load(tmp_path).unreadable
    (tmp_path / "settings.json").write_bytes(b"\xff\xfe\x00")
    assert load(tmp_path).unreadable == {"preference"}


def test_a_broken_calibration_file_does_not_turn_off_preferences(tmp_path):
    write(tmp_path, {"camera.photo": True})
    (tmp_path / "calibration.json").write_text("{", encoding="utf-8")
    v = load(tmp_path)
    assert v.unreadable == {"measurement"} and v.pick("camera.photo", False) is True and v.source("calibration.mic.mount") == "unreadable"


# ---------------------------------------------------------------- 儲存
@pytest.mark.parametrize("raw", ['{"revision": 3, "values": {"camera.photo": "yes"}}', "{壞掉"])
def test_saving_something_else_never_turns_a_broken_switch_into_unset(store, raw):
    """寫壞的開關當成關；存別的項目時如果讓它消失，就會變成「沒寫」而照啟動參數打開。"""
    write(store.directory, None, raw)
    store.apply({"hearing.recenter_s": 20}, "web")
    assert store.load().pick("camera.photo", True) is False


def test_saving_keeps_items_this_version_does_not_know(store):
    write(store.directory, {"camera.from_the_future": True})
    store.apply({"hearing.recenter_s": 20}, "web")
    assert on_disk(store) == {"camera.from_the_future": True, "hearing.recenter_s": 20}


def test_turning_photo_off_is_written_and_logged_even_though_off_is_the_default(store, ready):
    r = store.apply({"camera.photo": False}, "web")
    assert r.changed == {"camera.photo": {"from": None, "to": False}} and on_disk(store)["camera.photo"] is False
    assert store.changes()[0]["changes"] == r.changed and store.load().pick("camera.photo", True) is False
    assert not store.apply({"camera.photo": False}, "web").changed  # 已經寫了就沒有變


def test_reset_writes_the_default_and_restore_does_not_guess(store, ready):
    assert store.reset(["camera.photo", "camera.photo_idle_s"], "web").changed == {"camera.photo": {"from": None, "to": False}}
    r = store.apply({"camera.photo": True}, "web")
    assert r.changed["camera.photo"] == {"from": False, "to": True}
    store.apply({"camera.photo_idle_s": 60}, "web")
    assert store.restore_previous("web").changed.keys() == {"camera.photo_idle_s"}


def test_restore_leaves_a_switch_the_previous_version_never_wrote(store, ready):
    store.apply({"hearing.recenter_s": 20}, "web")
    store.apply({"camera.photo": True}, "web")
    r = store.restore_previous("web")
    assert "照啟動參數" in r.skipped["camera.photo"] and store.load().values["camera.photo"] is True


def test_the_model_cannot_open_photos(store, ready):
    with pytest.raises(SaveError):
        store.apply({"camera.photo": True}, "duck_link")
    assert store.apply({"camera.photo": False}, "duck_link").changed


# ---------------------------------------------------------------- 生效與實際值
def photo(directory):
    view, reports = load(directory), status.reports_of(directory)
    return status.shown_value(view, schema.BY_KEY["camera.photo"], reports), status.effects(view, directory, UP, reports)["camera.photo"]


def test_photo_counts_only_when_both_services_report_it(tmp_path, ready):
    write(tmp_path, {"camera.photo": True})
    assert photo(tmp_path)[1]["state"] == "no_report"
    report(tmp_path, "duck-camera", {"camera.photo": True})
    assert photo(tmp_path)[1]["state"] == "not_reading"  # duckd 還沒回報
    report(tmp_path, "duckd", {})
    assert photo(tmp_path)[1]["state"] == "not_reading"
    report(tmp_path, "duckd", {"camera.photo": False})
    assert photo(tmp_path)[1]["state"] == "pending" and "duckd" in photo(tmp_path)[1]["label"]
    report(tmp_path, "duckd", {"camera.photo": True})
    assert photo(tmp_path) == (True, {"state": "applied", "label": "已生效", "running": True})
    report(tmp_path, "duckd", {"camera.photo": True}, inactive={"camera.photo": "Nous 沒有開"})
    assert photo(tmp_path)[1]["state"] == "inactive"


def test_unset_shows_what_the_services_really_use(tmp_path, ready):
    assert photo(tmp_path)[0] is None  # 沒有回報：不知道，不是「關」
    report(tmp_path, "duck-camera", {"camera.photo": True})
    assert photo(tmp_path)[0] is None
    report(tmp_path, "duckd", {"camera.photo": True})
    value, effect = photo(tmp_path)
    assert value is True and effect["state"] == "applied" and "啟動參數" in effect["label"]
    report(tmp_path, "duckd", {"camera.photo": False})
    value, effect = photo(tmp_path)
    assert value is None and "不一樣" in effect["label"] and "鏡頭服務 是 開" in effect["label"]


def test_a_dead_service_report_is_not_used(tmp_path, ready):
    for unit in ("duck-camera", "duckd"):
        report(tmp_path, unit, {"camera.photo": True})
        p = tmp_path / "applied" / f"{unit}.json"
        p.write_text(json.dumps({**json.loads(p.read_text()), "pid": 2**22 + 12345}))
    assert photo(tmp_path)[0] is None


def test_page_gets_the_reported_value(served, store, ready):
    client, _ = served()
    for unit in ("duck-camera", "duckd"):
        report(store.directory, unit, {"camera.photo": True})
    s = next(x for x in client.call("/api/state")[1]["settings"] if x["key"] == "camera.photo")
    assert (s["value"], s["source"], s["stored"], s["default"]) == (True, "unset", False, False)
    assert client.call("/api/save", {"changes": {"camera.photo": False}})[0] == 200
    s = next(x for x in client.call("/api/state")[1]["settings"] if x["key"] == "camera.photo")
    assert (s["value"], s["source"], s["effect"]["state"]) == (False, "file", "pending")


def test_until_wired_nothing_can_be_written(store):
    for key in [s.key for s in schema.SETTINGS if s.section == "camera" and not s.consumer]:
        with pytest.raises(SaveError):
            store.apply({key: schema.BY_KEY[key].default}, "local_cli")


# ---------------------------------------------------------------- 即時狀態
GOOD = {"v": 1, "at": 1000.0, "camera": "off", "doing": "none", "why": "沒有人在用", "calibration": "missing"}


def test_live_status_reads_only_the_fixed_fields(tmp_path):
    f = tmp_path / "status.json"
    f.write_text(json.dumps({**GOOD, "last_seen_person": 999, "args_in_use": ["photo"]}))
    live = status.camera_live(f, now=1009.9)
    assert live == {"ok": True, "camera": "off", "camera_label": "關著", "doing_label": "沒有在用", "calibration_label": "沒有", "why": "沒有人在用"}


@pytest.mark.parametrize("doc, now", [(GOOD, 1010.1), (GOOD, 900.0), ({**GOOD, "camera": "maybe"}, 1000), ({**GOOD, "camera": ["on"]}, 1000),
                                      ({**GOOD, "at": None}, 1000), ({**GOOD, "at": float("nan")}, 1000), ([], 1000), ("x", 1000)])
def test_live_status_never_shows_old_or_strange_data(tmp_path, doc, now):
    f = tmp_path / "status.json"
    f.write_text(json.dumps(doc))
    live = status.camera_live(f, now=now)
    assert live["ok"] is False and live["why"] and "camera" not in live


def test_live_status_missing_file_and_page(tmp_path, served):
    assert status.camera_live(tmp_path / "none")["ok"] is False
    client, app = served()
    app.camera_live_path = tmp_path / "live.json"
    assert client.call("/api/state")[1]["camera_live"]["ok"] is False
    app.camera_live_path.write_text(json.dumps({**GOOD, "at": time.time(), "camera": "on", "doing": "photo"}))
    live = client.call("/api/state")[1]["camera_live"]
    assert live["ok"] and live["doing_label"] == "對話拍照" and live["why"] == ""
