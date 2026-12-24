"""隱私模式（ADR-0006 §2.3）：讀不到設定要用最嚴的、訪客的限制、還不能選的模式、網頁不能放寬。"""
import json
from dataclasses import replace

import pytest

from duck_settings import schema
from duck_settings.privacy import GUEST, MODE_KEY, MODES, effective_mode, restrictions
from duck_settings.reader import load
from duck_settings.store import SaveError


@pytest.fixture
def opened(monkeypatch):
    """duckd 那一半做好之後的樣子：`privacy.mode` 開放設定（現在的 schema 還是規劃中）。"""
    s = replace(schema.BY_KEY[MODE_KEY], status="implemented", consumer="duckd", blocked_by="")
    monkeypatch.setitem(schema.BY_KEY, MODE_KEY, s)
    return s


def write(store, text):
    store.directory.mkdir(parents=True, exist_ok=True)
    (store.directory / "settings.json").write_text(text, encoding="utf-8")


def test_modes_match_schema():
    s = schema.BY_KEY[MODE_KEY]
    assert s.tighten == MODES == tuple(v for v, _ in s.choices) and s.default == "normal"


def test_guest_restrictions_and_stricter_modes_include_them():
    assert restrictions("normal") == frozenset()
    assert GUEST == {"no_identity", "no_seek_people", "no_bedroom", "no_family_memory"}
    for mode in ("guest", "night", "full", "a_later_mode"):
        assert restrictions(mode) >= GUEST


def test_effective_mode_from_file(store):
    assert effective_mode(store.load()) == "full"  # 檔案不存在：分不出從沒存過還是被刪掉
    store.apply({"features.speaking_bob": False}, "web")  # 從沒存過：網頁照常可以存第一次
    assert effective_mode(store.load()) == "normal"  # 檔案好的、只是沒有這個 key
    write(store, json.dumps({"schema_version": 1, "revision": 1, "values": {MODE_KEY: "guest"}}))
    assert effective_mode(store.load()) == "guest"


@pytest.mark.parametrize("text", ["{壞掉", "[]", '{"values": 3}', '{"values": {"privacy.mode": "Guest"}}',
                                  '{"values": {"privacy.wake_listening": "no"}}'])
def test_unreadable_means_strictest_not_default(store, text):
    write(store, text)
    view = load(store.directory)
    assert view.values[MODE_KEY] == "normal" and not view.privacy_known  # 直接讀值會變成最寬的
    assert effective_mode(view) == "full"


def test_a_bad_unrelated_value_does_not_change_the_mode(store):
    write(store, '{"values": {"privacy.mode": "guest", "hearing.recenter_s": "soon"}}')
    assert effective_mode(store.load()) == "guest"


def test_web_cannot_save_over_an_unreadable_file(store):
    """壞檔時照存，原本收緊的隱私設定會被預設值蓋掉：網頁與 Nous 都不行，鴨子本機可以。"""
    write(store, "{壞掉")
    for source in ("web", "duck_link"):
        with pytest.raises(SaveError, match="可能會放寬隱私"):
            store.apply({"features.speaking_bob": False}, source)
    assert (store.directory / "settings.json").read_text(encoding="utf-8") == "{壞掉"
    store.apply({"features.speaking_bob": False}, "local_cli")
    assert effective_mode(store.load()) == "normal"


def test_deleted_file_is_strictest_and_web_cannot_recreate_it(store, opened):
    """在訪客模式時檔案被刪掉：不能變回一般，網頁也不能存一份新的蓋過去。"""
    store.apply({MODE_KEY: "guest"}, "web")
    (store.directory / "settings.json").unlink()
    view = store.load()
    assert effective_mode(view) == "full" and "不見了" in view.problems[0]
    with pytest.raises(SaveError, match="可能會放寬隱私"):
        store.apply({"features.speaking_bob": False}, "web")
    assert effective_mode(store.load()) == "full"
    store.apply({MODE_KEY: "normal"}, "local_cli")
    assert effective_mode(store.load()) == "normal"


def test_guest_can_be_entered_anywhere_but_left_only_locally(store, opened):
    store.apply({MODE_KEY: "guest"}, "web")
    assert effective_mode(store.load()) == "guest"
    for source in ("web", "duck_link"):
        with pytest.raises(SaveError, match="不能放寬"):
            store.apply({MODE_KEY: "normal"}, source)
    assert MODE_KEY in store.reset([MODE_KEY], "web").skipped
    assert MODE_KEY in store.restore_previous("web").skipped
    assert effective_mode(store.load()) == "guest"
    store.apply({MODE_KEY: "normal"}, "local_cli")
    assert effective_mode(store.load()) == "normal"


def test_night_and_full_cannot_be_chosen_by_anyone(store, opened):
    for source in ("web", "duck_link", "local_cli"):
        for mode in ("night", "full"):
            with pytest.raises(SaveError, match="還不能選"):
                store.apply({MODE_KEY: mode}, source)
    shown = {c["value"]: c.get("blocked_by") for c in opened.public()["choices"]}
    assert not shown["normal"] and not shown["guest"] and shown["night"] and shown["full"]


def test_still_planned_until_duckd_enforces_it(store):
    """duckd 還沒擋任務、也還沒回報模式：誰都不能選，不能讓人以為訪客模式有效。"""
    with pytest.raises(SaveError, match="還不能設定"):
        store.apply({MODE_KEY: "guest"}, "web")
