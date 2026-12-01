"""設定頁的「語音動作」API 與試播：對假的 duckd（mock，tests/fake_duckd_moves.py）。不碰硬體。"""
import copy
import json
import os
import tempfile
from pathlib import Path

import pytest

from duck_settings import moves as mv
from fake_duckd_moves import FakeDuckd



@pytest.fixture
def duck(store):
    with tempfile.TemporaryDirectory(dir="/tmp") as d:  # UNIX socket 路徑有長度上限
        fake = FakeDuckd(os.path.join(d, "duckd.sock"), str(store.directory), play_s=0.3)
        yield fake
        fake.close()


def custom(**over):
    m = {"id": "wave_hi", "label": "打招呼", "phrases": ["打招呼"], "enabled": True,
         "steps": [{"kind": "pose", "head_roll_deg": 10, "duration_s": 0.5, "hold_s": 1.0}, {"kind": "home", "duration_s": 0.5}]}
    m.update(over)
    return m


def test_state_lists_builtins_and_duckd_limits(served, duck):
    c, _ = served(duckd_sockets=(duck.path,))
    m = c.call("/api/state")[1]["moves"]
    assert [x["id"] for x in m["list"]] == list(mv.BUILTIN_IDS)
    assert m["head_limits_deg"]["head_yaw"] == [-45.0, 45.0] and "nod" in m["gestures"]
    assert m["duckd_reports_moves"] and m["revision"] == 0
    assert m["rules"]["phrases_max"] == 8 and m["rules"]["steps_max"] == 6


def test_without_duckd_angles_cannot_be_saved(served):
    c, _ = served()
    m = c.call("/api/state")[1]["moves"]
    assert m["head_limits_deg"] is None and m["gestures"] is None and not m["duckd_reports_moves"]
    status, r = c.call("/api/moves_save", {"move": custom(), "base_revision": 0})
    assert status == 400 and "duckd 沒有回報" in json.dumps(r["errors"], ensure_ascii=False)


def test_add_edit_disable_delete(served, duck, store):
    c, _ = served(duckd_sockets=(duck.path,))
    status, r = c.call("/api/moves_save", {"move": custom(), "base_revision": 0})
    assert status == 200 and r["added"] == ["wave_hi"] and r["revision"] == 1
    up = copy.deepcopy(c.call("/api/state")[1]["moves"]["list"][0])
    up["phrases"].append("看天花板")
    status, r = c.call("/api/moves_save", {"move": up, "base_revision": 1})
    assert status == 200 and r["changed"] == ["look_up"]
    assert c.call("/api/moves_enable", {"id": "tilt", "enabled": False, "base_revision": 2})[0] == 200
    status, r = c.call("/api/moves_delete", {"id": "nod", "base_revision": 3})
    assert status == 400 and "只能停用" in r["error"] + json.dumps(r["errors"], ensure_ascii=False)
    assert c.call("/api/moves_delete", {"id": "wave_hi", "base_revision": 3})[0] == 200
    view = mv.load_moves(store.directory)
    assert "wave_hi" not in view.by_id() and view.by_id()["tilt"]["enabled"] is False
    assert "看天花板" in view.by_id()["look_up"]["phrases"]
    # 變更紀錄有來源 IP
    log = [json.loads(x) for x in (store.directory / "changes.jsonl").read_text(encoding="utf-8").splitlines()]
    assert all(e["from"] == "127.0.0.1" and e["file"] == "moves.json" for e in log)
    assert c.call("/api/moves_restore_previous", {})[0] == 200


def test_duplicate_phrase_names_the_owner(served, duck):
    c, _ = served(duckd_sockets=(duck.path,))
    status, r = c.call("/api/moves_save", {"move": custom(phrases=["抬頭"])})
    assert status == 400
    assert "「抬頭」已經是「抬頭」（look_up）的說法" in r["errors"]["wave_hi.phrases[0]"]


def test_out_of_range_rejected_with_limits_from_duckd(served, duck):
    c, _ = served(duckd_sockets=(duck.path,))
    status, r = c.call("/api/moves_save", {"move": custom(steps=[{"kind": "pose", "head_yaw_deg": 60}])})
    assert status == 400 and "超出範圍（-45～45°）" in r["errors"]["wave_hi.steps[0].head_yaw_deg"]


def test_conflict(served, duck):
    c, _ = served(duckd_sockets=(duck.path,))
    c.call("/api/moves_save", {"move": custom(), "base_revision": 0})
    status, r = c.call("/api/moves_save", {"move": custom(label="嗨"), "base_revision": 0})
    assert status == 409 and r["code"] == "conflict"


def test_try_saved_and_draft(served, duck):
    c, _ = served(duckd_sockets=(duck.path,))
    status, r = c.call("/api/try_move", {"id": "look_up"})
    assert status == 200 and r["source"] == "saved" and r["engaged_temporarily"] is True and r["clamped"] is False
    assert duck.requests[-1] == {"cmd": "try_move", "id": "look_up"}
    st = c.call("/api/try_move_status")[1]
    assert st["try_move"]["play_id"] == r["play_id"]
    status, r = c.call("/api/try_move", {"move": custom()})
    assert status == 200 and r["source"] == "draft" and duck.requests[-1]["cmd"] == "try_move"
    assert c.call("/api/try_move_stop", {})[0] == 200
    assert c.call("/api/try_move_status")[1]["try_move"]["state"] == "aborted"


def test_try_draft_out_of_range_never_reaches_duckd(served, duck):
    c, _ = served(duckd_sockets=(duck.path,))
    n = len(duck.requests)
    status, r = c.call("/api/try_move", {"move": custom(steps=[{"kind": "pose", "head_pitch_deg": 30}])})
    assert status == 400 and "head_pitch_deg" in json.dumps(r["errors"])
    assert not any(q.get("cmd") == "try_move" for q in duck.requests[n:])


@pytest.mark.parametrize("mode, words", [
    ("engage_failed", "舵機控制台占著匯流排"), ("busy", "已經有一個動作在播"), ("blocked", "過熱保護"),
    ("disabled", "具名動作在設定裡關著"), ("no_moves", "還沒有試播的功能"),
    ("unavailable", "讀不到語音動作對應表"),
])
def test_try_failure_is_reported_not_success(served, duck, mode, words):
    duck.mode_override = mode
    c, _ = served(duckd_sockets=(duck.path,))
    status, r = c.call("/api/try_move", {"id": "look_up"})
    assert status == 409 and r["ok"] is False and r["code"] == "try_failed"
    assert words in r["error"] and "頭不會動" in r["error"]
    if mode != "no_moves":
        assert r["duckd_code"] == mode


def test_try_clamped_is_passed_through(served, duck):
    duck.mode_override = "clamp"
    c, _ = served(duckd_sockets=(duck.path,))
    r = c.call("/api/try_move", {"id": "look_up"})[1]
    assert r["clamped"] is True and r["clamp_detail"]["head_pitch_deg"] == {"asked": 30, "applied": 17.2}


def test_try_without_duckd(served):
    c, _ = served()
    status, r = c.call("/api/try_move", {"id": "look_up"})
    assert status == 503 and "duckd 沒在跑" in r["error"]


def test_moves_writes_need_page_headers(served, duck):
    c, _ = served(duckd_sockets=(duck.path,))
    status, _ = c.call("/api/moves_save", {"move": custom()}, headers={"X-Duck-Settings": "0"})
    assert status == 403
    status, _ = c.call("/api/try_move", {"id": "look_up"}, headers={"Origin": "http://evil.example"})
    assert status == 403


def _events(store):
    path = store.directory / "changes.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [e for e in map(json.loads, lines) if e.get("event")]


def test_every_try_is_logged_with_ip_target_and_result(served, duck, store):
    """試播會讓頭出力、這一頁又沒有密碼：每一次都要看得出是誰、什麼時候、播了什麼、結果如何。"""
    c, _ = served(duckd_sockets=(duck.path,))
    c.call("/api/try_move", {"id": "look_up"})
    c.call("/api/try_move", {"move": custom()})
    c.call("/api/try_move_stop", {})
    duck.mode_override = "engage_failed"
    c.call("/api/try_move", {"id": "nod"})
    duck.mode_override = None
    c.call("/api/try_move", {"move": custom(steps=[{"kind": "pose", "head_pitch_deg": 30}])})
    ev = _events(store)
    assert [(e["event"], e["result"]) for e in ev] == [
        ("try_move", "started"), ("try_move", "started"), ("try_move_stop", "stopped"), ("try_move", "failed"), ("try_move", "rejected")]
    assert all(e["from"] == "127.0.0.1" and e["source"] == "web" and isinstance(e["at"], float) for e in ev)
    assert ev[0]["target"] == {"id": "look_up"} and ev[0]["play_id"] and ev[0]["engaged_temporarily"] is True
    assert ev[1]["target"] == {"draft": True, "id": "wave_hi", "steps": 2}
    assert "phrases" not in json.dumps(ev[1])  # 草稿不記完整內容
    assert ev[3]["target"] == {"id": "nod"} and ev[3]["duckd_code"] == "engage_failed" and "舵機控制台" in ev[3]["detail"]
    # 試播紀錄出現在頁面的「最近的變更」裡
    assert any(e.get("event") == "try_move" for e in c.call("/api/state")[1]["changes"])


def test_try_without_duckd_is_logged(served, store):
    c, _ = served()
    c.call("/api/try_move", {"id": "look_up"})
    assert [(e["event"], e["result"]) for e in _events(store)] == [("try_move", "unavailable")]


def test_slowed_steps_and_real_duration_passed_through(served, duck):
    """限速下做不到設定的到位時間：duckd 拉長並回報哪幾步（A 線例子：look_left 轉 40° 實際約 2.5 秒）。"""
    c, _ = served(duckd_sockets=(duck.path,))
    r = c.call("/api/try_move", {"id": "look_left"})[1]
    assert r["slowed_steps"] == [0, 1] and r["duration_s"] == 7.0  # 2.5 秒到位＋停 2 秒＋2.5 秒回正
    r = c.call("/api/try_move", {"id": "nod"})[1]
    assert r["slowed_steps"] == []


def test_bounds_now_only_when_head_engaged(served, duck):
    c, app = served(duckd_sockets=(duck.path,))
    assert c.call("/api/state")[1]["moves"]["bounds_now_deg"] is None
    duck.mode_override = "engaged"
    app._status = None
    m = c.call("/api/state")[1]["moves"]
    assert m["bounds_now_deg"]["head_pitch"] == [-14.2, 17.2]
    # 存檔照舊用程式上限：超出「現在」範圍、但在上限內的角度存得進去
    status, _ = c.call("/api/moves_save", {"move": custom(steps=[{"kind": "pose", "head_yaw_deg": 40, "duration_s": 3, "hold_s": 1}])})
    assert status == 200


def test_tested_range_is_a_hint_not_a_limit(served, duck):
    c, _ = served(duckd_sockets=(duck.path,))
    rules = c.call("/api/state")[1]["moves"]["rules"]
    assert rules["tested_range_deg"]["head_pitch"] == [-14.6, 16.7]
    # 內建「低頭」−20° 超出實機試過的範圍，但在程式上限內，照樣合格
    assert mv.validate_moves(mv.builtin_moves(), head_limits={k: tuple(v) for k, v in c.call("/api/state")[1]["moves"]["head_limits_deg"].items()},
                             gestures=c.call("/api/state")[1]["moves"]["gestures"])


# ------------------------------------------------------------ 放到休息姿勢（ADR-0014 §G；頭會動）
def test_rest_head_button(served, duck, store):
    c, _ = served(duckd_sockets=(duck.path,))
    st = c.call("/api/state")[1]["duckd"]
    assert st["hold_watch"]["state"] == "parked" and st["rest_pose_deg"]["neck_pitch"] == -66.2
    status, r = c.call("/api/rest_head", {})
    assert status == 200 and r["rested"] and r["relaxed"]
    duck.mode_override = "rest_noop"
    status, r = c.call("/api/rest_head", {})
    assert status == 200 and not r["rested"] and "沒有動作" in r["message"]
    duck.mode_override = "rest_timeout"
    status, r = c.call("/api/rest_head", {})
    assert status == 409 and "逾時" in r["error"]
    duck.mode_override = "no_moves"  # 舊版 duckd：不認得 rest
    status, r = c.call("/api/rest_head", {})
    assert status == 409 and "舊版" in r["error"]
    log = [json.loads(x) for x in (store.directory / "changes.jsonl").read_text().splitlines()]
    assert [(e["event"], e["result"]) for e in log if e.get("event") == "rest_head"] == [
        ("rest_head", "relaxed"), ("rest_head", "noop"), ("rest_head", "failed"), ("rest_head", "failed")]


def test_rest_head_without_duckd(served):
    c, _ = served()
    status, r = c.call("/api/rest_head", {})
    assert status == 503 and "沒在跑" in r["error"]


# ------------------------------------------------------------ 重新初始化眼睛螢幕（不碰舵機）
def test_eyes_reinit_button(served, duck):
    c, app = served(duckd_sockets=(duck.path,))
    duck.mode_override = "eyes_hw"
    ep = c.call("/api/state")[1]["duckd"]["eyes_panel"]
    assert ep["can_reinit"] and ep["reinits"]["auto_hard"] == 1
    status, r = c.call("/api/eyes_reinit", {"hard": True})
    assert status == 200 and r["hard"] is True and r["status"] == "confirmed" and "請看鴨子" in r["message"]
    status, r = c.call("/api/eyes_reinit", {"hard": False})
    assert status == 200 and r["hard"] is False
    assert [q.get("hard") for q in duck.requests if q.get("cmd") == "eyes-reinit"] == [True, False]
    assert c.call("/api/state")[1]["duckd"]["eyes_panel"]["reinits"]["manual"] == 2
    status, r = c.call("/api/eyes_reinit", {"hard": "yes"})
    assert status == 400
    duck.mode_override = "eyes_virtual"
    app._status = None  # 系統狀態有快取：換了假 duckd 的模式就清掉
    assert c.call("/api/state")[1]["duckd"]["eyes_panel"]["can_reinit"] is False
    status, r = c.call("/api/eyes_reinit", {"hard": True})
    assert status == 503 and "虛擬面板" in r["error"]
    duck.mode_override = "no_moves"  # 舊版 duckd
    status, r = c.call("/api/eyes_reinit", {"hard": True})
    assert status == 503 and "舊版" in r["error"]


def test_eyes_reinit_without_duckd(served):
    c, _ = served()
    status, r = c.call("/api/eyes_reinit", {"hard": True})
    assert status == 503 and "沒在跑" in r["error"]
