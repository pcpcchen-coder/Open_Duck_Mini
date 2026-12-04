"""操作頁的走路控制（duck_settings/walk.py，ADR-0022 §2.4）：對假的 duckd（mock，tests/fake_duckd_moves.py）。

不碰硬體、沒有步態 host；假 duckd 的走路狀態機是簡化的模擬（見該檔說明）。
"""
import json
import os
import tempfile
import time

import pytest

from duck_settings import walk as wk
from fake_duckd_moves import FakeDuckd


@pytest.fixture
def duck(store):
    with tempfile.TemporaryDirectory(dir="/tmp") as d:  # UNIX socket 路徑有長度上限
        fake = FakeDuckd(os.path.join(d, "duckd.sock"), str(store.directory))
        yield fake
        fake.close()


def log_of(store, prefix="walk_"):
    """變更紀錄裡的走路事件，照時間先後（store.changes 是新的在前）。"""
    return [e for e in reversed(store.changes(200)) if str(e.get("event", "")).startswith(prefix)]


def walking(c, duck, suspended=True, resume=True):
    assert c.call("/api/walk_start", {"suspended": suspended, "confirmed": True})[0] == 200
    end = time.monotonic() + 3
    while c.call("/api/walk_status")[1]["state"] != "walking":
        assert time.monotonic() < end
        time.sleep(0.05)
    if resume:
        assert c.call("/api/walk_resume", {})[0] == 200


def test_buttons_are_only_forward_left_right_within_gait_limits():
    assert set(wk.BUTTONS) == {"forward", "left", "right"}
    for b in wk.BUTTONS.values():
        assert b["vy"] == 0.0  # 第一次不側移
        assert 0.0 <= b["vx"] <= 0.15 and abs(b["yaw"]) <= 0.6  # 步態 host 的上限（gait_host_main.gait_limits）
    assert wk.BUTTONS["forward"]["vx"] == 0.15 and wk.BUTTONS["left"]["yaw"] == 0.6 and wk.BUTTONS["right"]["yaw"] == -0.6


def test_status_without_duckd_says_so(served):
    c, _ = served()
    r = c.call("/api/walk_status")[1]
    assert r["reachable"] is False and r["supported"] is False and "duckd 沒在跑" in r["why"]
    assert [b["id"] for b in r["buttons"]] == ["forward", "left", "right"]


@pytest.mark.parametrize("mode,why", [("no_legs", "--legs"), ("no_moves", "舊版")])
def test_status_when_duckd_cannot_walk(served, duck, mode, why):
    duck.mode_override = mode
    c, _ = served(duckd_sockets=(duck.path,))
    r = c.call("/api/walk_status")[1]
    assert r["reachable"] is True and r["supported"] is False and why in r["why"]


def test_start_needs_page_confirmation_and_is_logged(served, duck, store):
    c, _ = served(duckd_sockets=(duck.path,))
    status, r = c.call("/api/walk_start", {"suspended": True})
    assert status == 400 and "確認" in r["error"]
    assert not any(q.get("cmd") == "walk-start" for q in duck.requests)  # 沒確認就不送給 duckd
    status, r = c.call("/api/walk_start", {"suspended": "yes", "confirmed": True})
    assert status == 400
    status, r = c.call("/api/walk_start", {"suspended": True, "confirmed": True})
    assert status == 200 and r["state"] == "preparing"
    assert {"cmd": "walk-start", "suspended": True} in duck.requests
    ev = log_of(store)
    assert [(e["event"], e["result"]) for e in ev] == [("walk_start", "rejected"), ("walk_start", "started")]
    assert ev[-1]["from"] == "127.0.0.1" and ev[-1]["source"] == "web" and ev[-1]["target"] == {"suspended": True}


def test_start_refused_by_duckd_is_reported(served, duck, store):
    duck.mode_override = "walk_refuse"
    c, _ = served(duckd_sockets=(duck.path,))
    status, r = c.call("/api/walk_start", {"suspended": False, "confirmed": True})
    assert status == 409 and "要先站好" in r["error"]
    assert log_of(store)[-1]["result"] == "rejected"


def test_hold_maps_direction_to_velocity_and_logs_once_per_press(served, duck, store):
    c, _ = served(duckd_sockets=(duck.path,))
    walking(c, duck)
    for _ in range(5):
        status, r = c.call("/api/walk_hold", {"dir": "forward", "press": "p1"})
        assert status == 200 and r["ttl_s"] == 0.3
    holds = [q for q in duck.requests if q.get("cmd") == "walk-hold"]
    assert len(holds) == 5 and holds[0] == {"cmd": "walk-hold", "vx": 0.15, "vy": 0.0, "yaw": 0.0}
    st = c.call("/api/walk_status")[1]
    assert st["owner"] == "operator_page" and st["gait"]["velocity"] == [0.15, 0.0, 0.0]
    assert c.call("/api/walk_release", {"press": "p1", "why": "放開"})[1]["released"] is True
    assert {"cmd": "walk-release"} in duck.requests
    ev = [(e["event"], e["result"]) for e in log_of(store, "walk_h") + log_of(store, "walk_rel")]
    assert ev == [("walk_hold", "started"), ("walk_release", "released")]  # 5 筆續送只記一次
    rel = log_of(store, "walk_rel")[-1]
    assert rel["holds"] == 5 and rel["held_s"] >= 0 and rel["target"] == {"dir": "forward", "press": "p1"}
    # 下一次按是新的一筆
    c.call("/api/walk_hold", {"dir": "left", "press": "p2"})
    assert [q for q in duck.requests if q.get("cmd") == "walk-hold"][-1]["yaw"] == 0.6
    assert log_of(store, "walk_hold")[-1]["target"]["dir"] == "left"


@pytest.mark.parametrize("body", [
    {"dir": "back", "press": "p1"}, {"dir": "strafe_left", "press": "p1"}, {"vx": -0.15, "press": "p1"},
    {"dir": "forward"}, {"dir": "forward", "press": "../x"}, {"dir": "forward", "press": ""},
])
def test_hold_rejects_anything_but_the_three_buttons(served, duck, body):
    c, _ = served(duckd_sockets=(duck.path,))
    walking(c, duck)
    status, r = c.call("/api/walk_hold", body)
    assert status == 400
    assert not any(q.get("cmd") == "walk-hold" for q in duck.requests)  # 沒有送到 duckd


def test_hold_cannot_change_direction_mid_press(served, duck):
    c, _ = served(duckd_sockets=(duck.path,))
    walking(c, duck)
    assert c.call("/api/walk_hold", {"dir": "forward", "press": "p1"})[0] == 200
    status, r = c.call("/api/walk_hold", {"dir": "left", "press": "p1"})
    assert status == 409 and "放開再重按" in r["error"]


def test_hold_refused_by_owner_is_reported_with_owner(served, duck, store):
    c, _ = served(duckd_sockets=(duck.path,))
    walking(c, duck)
    duck.mode_override = "walk_owner"
    status, r = c.call("/api/walk_hold", {"dir": "forward", "press": "p9"})
    assert status == 409 and r["owner"] == "local_cli" and "local_cli 正在控制" in r["error"]
    ev = log_of(store, "walk_hold")[-1]
    assert ev["result"] == "rejected" and ev["owner"] == "local_cli"
    # 第二筆失敗不再記（同一次按只記第一個失敗）
    c.call("/api/walk_hold", {"dir": "forward", "press": "p9"})
    assert len(log_of(store, "walk_hold")) == 1


def test_slow_duckd_fails_the_hold_instead_of_waiting(served, duck):
    c, _ = served(duckd_sockets=(duck.path,))
    walking(c, duck)
    duck.mode_override = "walk_slow"
    t0 = time.monotonic()
    status, r = c.call("/api/walk_hold", {"dir": "forward", "press": "p1"})
    assert status == 503 and time.monotonic() - t0 < 0.95  # FAST_TIMEOUT_S：不等 duckd 那 1 秒
    assert "沒有及時回應" in r["error"]


def test_server_never_resends_holds_on_its_own(served, duck):
    c, _ = served(duckd_sockets=(duck.path,))
    walking(c, duck)
    c.call("/api/walk_hold", {"dir": "forward", "press": "p1"})
    n = len(duck.walk_hold_s)
    time.sleep(0.6)
    assert len(duck.walk_hold_s) == n  # 頁面不送，伺服器就不送
    assert c.call("/api/walk_status")[1]["gait"]["velocity"] == [0.0, 0.0, 0.0]  # 0.3 s 後自己停（模擬）


def test_release_is_sent_even_without_a_press(served, duck, store):
    c, _ = served(duckd_sockets=(duck.path,))
    walking(c, duck)
    status, r = c.call("/api/walk_release", {"why": "視窗失去焦點"})
    assert status == 200 and r["released"] is True and {"cmd": "walk-release"} in duck.requests
    assert not log_of(store, "walk_release")  # 沒有在按，不記放開


def test_release_when_not_walking_reports_truthfully(served, duck):
    c, _ = served(duckd_sockets=(duck.path,))
    status, r = c.call("/api/walk_release", {"press": "p1"})
    assert status == 200 and r["released"] is False and "不在走路狀態" in r["detail"]


def test_new_press_closes_a_press_that_never_released(served, duck, store):
    c, _ = served(duckd_sockets=(duck.path,))
    walking(c, duck)
    c.call("/api/walk_hold", {"dir": "forward", "press": "p1"})
    c.call("/api/walk_hold", {"dir": "right", "press": "p2"})
    rel = log_of(store, "walk_release")
    assert len(rel) == 1 and rel[0]["result"] == "abandoned" and rel[0]["target"]["press"] == "p1"


def test_pause_resume_stop_and_status_fields(served, duck, store):
    c, _ = served(duckd_sockets=(duck.path,))
    walking(c, duck, resume=False)
    st = c.call("/api/walk_status")[1]
    assert st["state"] == "walking" and st["gait"]["paused"] is True and st["suspended"] is True
    for k in ("rel_tilt_deg", "feet", "fallen", "estop", "tilt_stop", "leg_target_fault", "rejected", "last_reject"):
        assert k in st["gait"], k
    # 暫停中按住：duckd 收了，但步態拒絕（照實出現在 last_reject）
    c.call("/api/walk_hold", {"dir": "forward", "press": "p1"})
    assert "resume" in c.call("/api/walk_status")[1]["gait"]["last_reject"]
    assert c.call("/api/walk_resume", {})[0] == 200
    assert c.call("/api/walk_status")[1]["gait"]["paused"] is False
    assert c.call("/api/walk_pause", {})[0] == 200
    assert c.call("/api/walk_status")[1]["gait"]["paused"] is True
    assert c.call("/api/walk_stop", {})[1]["state"] == "finishing"
    time.sleep(0.7)
    assert c.call("/api/walk_status")[1]["state"] == "idle"
    events = [e["event"] for e in log_of(store)]
    assert {"walk_start", "walk_resume", "walk_pause", "walk_stop"} <= set(events)


def test_simple_commands_fail_honestly(served, duck, store):
    c, _ = served(duckd_sockets=(duck.path,))
    status, r = c.call("/api/walk_pause", {})
    assert status == 409 and "不在走路狀態" in r["error"]
    assert log_of(store)[-1]["result"] == "failed"
    c2, _ = served()
    status, r = c2.call("/api/walk_pause", {})
    assert status == 503


def test_top_estop_reaches_the_walking_duck(served, duck):
    c, _ = served(duckd_sockets=(duck.path,))
    walking(c, duck)
    r = c.call("/api/estop_all", {})[1]
    assert r["duckd"]["ok"] is True
    g = c.call("/api/walk_status")[1]["gait"]
    assert g["estop"] and g["paused"] is True


def test_walk_writes_need_the_page_header(served, duck):
    c, _ = served(duckd_sockets=(duck.path,))
    status, _ = c.call("/api/walk_hold", {"dir": "forward", "press": "p1"}, headers={"X-Duck-Settings": "0"})
    assert status == 403
    status, _ = c.call("/api/walk_start", {"suspended": True, "confirmed": True}, headers={"Origin": "http://evil.example"})
    assert status == 403
    assert not any(str(q.get("cmd", "")).startswith("walk-") and q["cmd"] != "walk-status" for q in duck.requests)


def test_change_log_entries_are_json_safe(served, duck, store):
    c, _ = served(duckd_sockets=(duck.path,))
    walking(c, duck)
    c.call("/api/walk_hold", {"dir": "forward", "press": "p1"})
    c.call("/api/walk_release", {"press": "p1", "why": "放開" * 50})
    rel = log_of(store, "walk_release")[-1]
    assert len(rel["detail"]) <= 40
    json.dumps(store.changes(50), ensure_ascii=False)
