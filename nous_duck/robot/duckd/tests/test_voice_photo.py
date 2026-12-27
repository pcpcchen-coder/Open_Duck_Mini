"""對話裡拍一張（duck-link `photo`，ADR-0039）的 duckd 端。

鏡頭服務是假的（mock），「照片」是隨機位元組，**不是影像**；身體是 MockBody、履帶接模擬匯流排。沒開過鏡頭、沒上 Pi。
"""
import base64
import json
import logging
import os
import socket
import sys
import threading
from pathlib import Path

import pytest
from test_voice_move import Rig as MoveRig

from duckd import voice_photo
from duckd.localctl import LocalControl, handle, request
from duckd.protocol import Protocol

SECRET = base64.b64encode(os.urandom(44_000)).decode()  # 44,000 bytes → 58,668 字元，協定的上限


class Rig(MoveRig):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.voice.stats = dict  # status 要用
        self.ph = self.core.photos
        self.ph.enabled = True
        self.ph.clock = lambda: self.h.t
        self.serving = True  # 假鏡頭服務有沒有在報「可以拍照」
        self.n = 0
        self.run(1.2)  # hello 重送

    def run(self, s):
        for _ in range(round(s / 0.02)):
            if getattr(self, "serving", False):
                self.ph.ready({"cmd": "photo-ready", "ready": True, "mock": True})
            super().run(0.02)

    def ask(self, want="photo", wait=1.0):
        self.n += 1
        self.rid = f"req_photo_{self.n:04d}"
        ack = self.h.cmd("photo", {"want": want}, rid=self.rid)
        if wait:
            self.run(wait)
        return ack

    def status(self):
        return handle(self.core, None, {"cmd": "status"}, self.h.t).get("photo")

    def give(self, **over):
        s = self.status()
        body = {"ok": True, "mock": True, "quality": 85, **({k: s[k] for k in ("session", "req", "want")} if s else {})}
        if body.get("want") == "photo":
            body.update(jpeg_b64=SECRET, width=640, height=360, age_s=0.05, luma=141.2, chroma=23.4)
        body.update(over)
        return handle(self.core, None, {"cmd": "photo-result", **body}, self.h.t)

    def photos(self, rid=None):
        return [m for m in self.h.sent if m["type"] == "photo" and m["request_id"] == (rid or self.rid)]

    def answer(self):
        got = self.photos()
        assert len(got) == 1, [m.get("reason") for m in got]
        return got[0]


@pytest.fixture
def r(tmp_path):
    return Rig(tmp_path).converse()


# ------------------------------------------------------------ 做得到的
def test_one_accepted_request_gives_exactly_one_photo_message(r):
    ack = r.ask()
    assert ack["status"] == "accepted" and SECRET not in json.dumps(ack)
    s = r.status()
    assert s["req"] == 1 and s["want"] == "photo" and s["expires_in_s"] > 0
    assert r.give() == {"ok": True}
    r.run(0.1)
    m = r.answer()
    assert m["ok"] is True and m["mock"] is True and m["jpeg_b64"] == SECRET and m["width"] == 640
    assert "quality" not in m and "session" not in m
    assert len(json.dumps(m, separators=(",", ":")).encode()) < 65536
    assert r.give()["ok"] is False  # 同一個號碼再交一次：不收
    r.run(13)
    r.answer()
    assert SECRET[:40] not in repr(vars(r.ph))  # 用完不留


def test_open_then_follow_up_questions_keep_the_camera_and_use_new_numbers(r):
    r.ask("open")
    assert r.status()["want"] == "open" and r.give() == {"ok": True}
    r.run(0.1)
    assert r.answer()["ok"] is True and "jpeg_b64" not in r.answer()
    first = r.status()  # 還在 status 裡，鏡頭服務才不會關
    r.ask(wait=0)
    assert r.status()["req"] == 1  # 新的還在等頭停穩：舊的留著
    r.run(1)
    s = r.status()
    assert (s["session"], s["req"]) == (first["session"], 2)


def test_close_and_stop_take_the_request_away_and_say_cancelled(r):
    for how in ("close", "stop"):
        r.ask()
        rid = r.rid
        assert r.status() is not None
        a = r.h.cmd("photo", {"want": "close"}) if how == "close" else r.h.cmd("stop")
        assert a["status"] == "accepted" and r.status() is None
        assert [m["reason"] for m in r.photos(rid)] == ["cancelled"]
        assert r.give(session="ph_x", req=1, want="photo")["ok"] is False
    assert r.h.cmd("photo", {"want": "close"})["status"] == "accepted"  # 沒開也可以關


# ------------------------------------------------------------ 什麼時候不拍
def test_off_by_default_and_not_announced(tmp_path):
    r = Rig(tmp_path)
    assert [m for m in r.h.sent if m["type"] == "hello"][-1]["photo"] is True
    r.ph.enabled = False
    r.run(1.2)
    assert "photo" not in [m for m in r.h.sent if m["type"] == "hello"][-1]
    r.converse()
    a = r.ask()
    assert (a["status"], a["reason"], a["cause"]) == ("rejected", "unsupported", "photo_off")
    assert r.status() is None and r.photos() == []
    assert voice_photo.VoicePhotos(r.core).enabled is False


def test_needs_a_conversation_started_by_the_wake_word(tmp_path):
    r = Rig(tmp_path)
    r.h.cmd("presence", {"state": "listening"})  # Nous 自己開口
    assert r.ask()["reason"] == "not_present" and r.status() is None


def test_the_tail_after_a_conversation_does_not_count(r):
    r.h.cmd("presence", {"state": "idle"})
    r.run(0.1)
    assert r.core.local_conversation(r.h.t)  # 尾巴還在
    assert r.ask()["reason"] == "not_present"


def test_conversation_end_closes_the_camera(r):
    r.ask()
    r.h.cmd("presence", {"state": "idle"})
    r.run(0.04)
    assert r.answer()["reason"] == "cancelled" and r.status() is None
    r.converse().ask()
    assert r.status()["req"] == 1  # 新的對話、新的 session


def _real_taker(r, monkeypatch):
    """D 線真的 `PhotoTaker`，鏡頭來源是假的（只記有沒有關）。"""
    pytest.importorskip("numpy")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "perception"))
    photo = pytest.importorskip("duck_perception.photo")

    class Source:
        ring_confirmed, closed = True, 0

        def grab(self):
            return True

        def close(self):
            self.closed += 1

    src = Source()
    taker = photo.PhotoTaker(lambda: src, lambda m: handle(r.core, None, {"cmd": "photo-result", **m}, r.h.t).get("ok") is True, lambda: r.h.t)

    def turn():  # 鏡頭服務的一個週期：讀狀態、做一步
        if taker.update(handle(r.core, None, {"cmd": "status"}, r.h.t)):
            taker.step()

    return taker, src, turn


@pytest.mark.parametrize("how, why", [("idle", "對話結束"), ("sleeping", "對話結束"), ("close", "使用者說關掉"), ("stop", "喊停"), ("link", "斷線")])
def test_an_open_camera_with_nothing_pending_closes_right_away(r, monkeypatch, caplog, how, why):
    """上機第一輪沒驗到的那條路：已經回答完、鏡頭開著等下一句，這時對話結束。不等 30 秒沒人問的那個時限。"""
    caplog.set_level(logging.INFO, logger="duckd.voice_photo")
    taker, src, turn = _real_taker(r, monkeypatch)
    r.ask("open")
    turn(), turn()
    r.run(0.04)
    assert r.answer()["ok"] is True and r.ph.pending is None
    r.run(5)
    turn()
    assert taker.source is src and src.closed == 0  # 對話還在：開著等
    if how == "close":
        r.h.cmd("photo", {"want": "close"})
    elif how == "stop":
        r.h.cmd("stop")
    elif how == "link":
        r.core.on_close(r.h.t)
    else:
        r.h.cmd("presence", {"state": how})
    r.run(0.04)
    turn()
    assert r.status() is None and taker.source is None and src.closed == 1
    assert [m.message for m in caplog.records if "請鏡頭服務關鏡頭" in m.message] == [f"photo 收回，請鏡頭服務關鏡頭：{why}"]


def test_limits_say_which_one_and_do_not_block_normal_follow_ups(r):
    for _ in range(voice_photo.PHOTO_LIMIT):
        assert r.ask(wait=0.5)["status"] == "accepted"
        r.give()
        r.run(0.04)
        assert r.answer()["ok"] is True
    a = r.ask()
    assert (a["reason"], a["cause"]) == ("not_allowed", "photo_limit")


def test_failed_photos_do_not_use_up_the_limit(r):
    r.ask()
    r.give(ok=False, reason="eyes_down")
    r.run(0.04)
    assert r.answer()["reason"] == "eyes_down" and "jpeg_b64" not in r.answer()
    assert r.ph.taken == 0


def test_long_conversation_is_fine_and_second_request_waits(r):
    r.ask()
    first = r.rid
    a = r.ask()
    assert (a["reason"], a["cause"]) == ("not_allowed", "photo_pending") and r.photos(first) == []
    r.give()
    r.run(0.04)
    r.core._local_conv["started_at"] -= 3600  # 沒有「對話超過 10 分鐘不拍」了
    assert r.ask()["status"] == "accepted"


# ------------------------------------------------------------ 設定頁的開關與張數
def _set(r, **kv):
    r.core.apply_settings({f"camera.{k}": v for k, v in kv.items()})


def test_switching_off_and_on_takes_effect_without_a_restart(r):
    _set(r, photo=False)
    r.run(1.1)
    assert "photo" not in [m for m in r.h.sent if m["type"] == "hello"][-1]
    assert r.core.capabilities()["camera"] == {"status": "unsupported", "reason": "photo on request is off"}
    assert r.ph.ready({"ready": True, "mock": True}) == {"ok": False, "code": "photo_off"}
    assert r.ask()["cause"] == "photo_off" and r.core.settings_applied()["camera.photo"] is False
    _set(r, photo=True)
    r.run(1.1)
    assert [m for m in r.h.sent if m["type"] == "hello"][-1]["photo"] is True
    assert r.core.capabilities()["camera"]["status"] == "mock" and r.ask()["status"] == "accepted"


def test_on_without_a_camera_service_is_not_called_usable(r):
    r.serving = False
    r.run(5.2)
    assert r.core.settings_applied()["camera.photo"] is True and "拍不了" in r.core.settings_inactive()["camera.photo"]
    assert r.core.capabilities()["camera"]["status"] == "unsupported"
    r.ph.ready({"ready": False, "mock": False, "reason": "privacy"})
    assert "總開關" in r.core.settings_inactive()["camera.photo"]
    r.ph.ready({"ready": True, "mock": False})
    assert "camera.photo" not in r.core.settings_inactive()
    _set(r, photo=False)
    r.run(6)
    assert "camera.photo" not in r.core.settings_inactive()  # 關著就是關著，不用再說拍不了


@pytest.mark.parametrize("order, reason", [("duckd", "cancelled"), ("camera", "privacy"), ("camera_unsent", "cancelled"), ("photo_unsent", "cancelled")])
def test_switched_off_mid_shot_gives_exactly_one_answer_whoever_notices_first(r, order, reason):
    """兩個服務各自約 1 秒讀一次設定，誰先看到都可能。"""
    r.ask()
    s = {k: r.status()[k] for k in ("session", "req", "want")}
    refuse = {**s, "ok": False, "reason": "privacy"}
    late = {"ok": False, "code": "unmatched"}
    if order == "duckd":
        _set(r, photo=False)
        assert r.status() is None and r.give(**refuse) == late
    elif order == "camera":
        assert r.give(**refuse) == {"ok": True}
        r.run(0.04)
        _set(r, photo=False)
    else:  # 結果已經交來、還沒送出去就被關掉
        assert (r.give() if order == "photo_unsent" else r.give(**refuse)) == {"ok": True}
        _set(r, photo=False)
    r.run(13)
    assert r.answer()["reason"] == reason and "jpeg_b64" not in r.answer()
    assert r.status() is None and SECRET[:40] not in repr(vars(r.ph))


def test_real_camera_side_closes_when_switched_off_here(r, monkeypatch):
    taker, src, turn = _real_taker(r, monkeypatch)
    r.ask("open")
    turn(), turn()
    r.run(0.04)
    assert r.answer()["ok"] is True and taker.source is src
    _set(r, photo=False)
    turn()
    assert taker.source is None and src.closed == 1


def test_limit_from_settings_counts_photos_already_taken(r):
    def shoot():
        assert r.ask()["status"] == "accepted"
        r.give()
        r.run(0.04)
        assert r.answer()["ok"] is True

    for _ in range(3):
        shoot()
    _set(r, photo_per_talk=2)
    assert r.ask()["cause"] == "photo_limit" and r.core.settings_applied()["camera.photo_per_talk"] == 2
    _set(r, photo_per_talk=4)
    shoot()
    assert r.ask()["cause"] == "photo_limit"
    r.h.cmd("presence", {"state": "idle"})
    r.run(0.1)
    r.converse()
    shoot()  # 下一段對話重新算


def test_odd_values_do_not_change_anything(r):
    for v in ("yes", 1, None):
        _set(r, photo=v)
        assert r.ph.enabled is True
    for v in (True, 2.5, "9", None):
        _set(r, photo_per_talk=v)
        assert r.ph.limit == voice_photo.PHOTO_LIMIT
    _set(r, photo_per_talk=0)
    assert r.ph.limit == 1


def test_moving_refuses_and_starting_to_move_gives_up(r):
    r.go({"distance_m": 0.1})
    assert r.ask(wait=0)["cause"] == "moving"
    r.run(4)
    assert r.done()["data"]["result"] == "done"
    assert r.ask()["status"] == "accepted"  # 走完馬上可以看
    r.send({"distance_m": 0.1}, "req_move_00002")
    r.run(0.5)
    assert r.answer()["reason"] == "moving" and r.status() is None


def test_tracks_that_stand_still_with_torque_on_do_not_block(r):
    assert r.tracks.start(r.h.t, source="operator")["ok"]
    r.run(0.1)
    assert r.tracks.state == "ready" and r.ask(wait=0)["status"] == "accepted"
    r.tracks.command(0.05, 0.0, 0.0, 0.3, r.h.t, source="operator")
    r.run(0.1)
    assert r.answer()["reason"] == "moving"


def test_navigation_refuses(r):
    r.core.missions.hb = {"id": "nav_1", "origin": "console", "phase": "moving", "until": r.h.t + 5, "by": "nav"}
    assert r.ask()["cause"] == "mission"


# ------------------------------------------------------------ 鏡頭服務不在、逾時、斷線
def test_missing_service_is_said_at_once_not_after_twelve_seconds(r):
    r.serving = False
    r.run(5.2)
    assert r.ask(wait=0.1)["status"] == "accepted"
    assert r.answer()["reason"] == "no_camera" and r.status() is None


def test_service_reason_is_passed_on(r):
    r.serving = False
    assert r.ph.ready({"ready": False, "mock": False, "reason": "privacy"}) == {"ok": True}
    r.ask(wait=0.1)
    assert r.answer()["reason"] == "privacy" and r.answer()["mock"] is False


def test_no_result_times_out_once_and_late_photos_are_dropped(r):
    r.ask(wait=11.5)
    old = r.status()
    assert r.photos() == []
    r.run(0.7)
    assert r.answer()["reason"] == "timeout" and r.status() is None
    assert r.give(**{k: old[k] for k in ("session", "req", "want")})["ok"] is False
    r.run(1)
    r.answer()


def test_disconnect_drops_everything_and_sends_nothing_later(r):
    r.ask()
    r.give()
    r.core.on_close(r.h.t)
    assert r.ph.pending is None and r.status() is None and SECRET[:40] not in repr(vars(r.ph))
    r.h.open()
    r.run(1)
    assert r.photos() == []


@pytest.mark.parametrize("over", [{"session": "ph_other"}, {"req": 7}, {"req": True}, {"want": "open"}])
def test_results_for_another_request_are_not_taken(r, over):
    r.ask()
    assert r.give(**over) == {"ok": False, "code": "unmatched"}
    r.run(0.1)
    assert r.photos() == []


# ------------------------------------------------------------ 頭
def test_waits_for_the_head_then_holds_it_still(r):
    assert r.h.cmd("look", {"head_yaw": 0.5}, ttl_ms=5000)["status"] == "accepted"
    r.ask(wait=0.2)
    assert r.status() is None  # 還在轉
    r.run(2.5)
    assert r.status() is not None
    before = dict(r.core.reading.head)
    for action, params in (("look", {"head_yaw": -0.5}), ("gesture", {"name": "nod"}), ("track", {"target": "sound"})):
        a = r.h.cmd(action, params)
        assert a["status"] == "rejected" and a["cause"] == "photo_pending", a
    assert r.h.cmd("track", {"target": "none"})["status"] == "accepted"  # 關掉追蹤照收
    r.h.cmd("presence", {"state": "speaking", "speech_level": 1.0})
    r.run(2)
    assert all(abs(r.core.reading.head[n] - v) < 0.01 for n, v in before.items())
    r.give()
    r.run(0.04)
    assert r.answer()["ok"] is True and not r.ph.head_frozen()
    assert r.h.cmd("look", {"head_yaw": -0.5}, ttl_ms=5000)["status"] == "accepted"


def test_gives_up_waiting_for_the_head_after_three_seconds(r, monkeypatch):
    monkeypatch.setattr(r.ph, "_head_still", lambda now: False)
    r.ask(wait=2.9)
    assert r.status() is None
    r.run(0.2)
    assert r.status() is not None


@pytest.mark.parametrize("still, moved_rad, says", [(True, 0.0, "頭停穩才拍，拍照期間最多動 0.0°"), (True, 0.1, "頭停穩才拍，拍照期間最多動 5.7°"),
                                                    (False, 0.0, "頭沒停穩就拍，拍照期間最多動 0.0°"), (True, None, "頭停穩才拍，拍照期間沒有讀數")])
def test_log_says_whether_the_head_was_still(r, monkeypatch, caplog, still, moved_rad, says):
    caplog.set_level(logging.INFO, logger="duckd.voice_photo")
    if not still:
        monkeypatch.setattr(r.ph, "_head_still", lambda now: False)
    r.ask(wait=3.1)
    head = r.core.reading.head
    r.core.reading.head = None if moved_rad is None else {**head, "head_yaw": head["head_yaw"] + moved_rad}
    r.ph._watch_head(r.ph.pending)
    r.give()
    r.run(0.04)
    assert r.answer()["ok"] is True
    [line] = [m.message for m in caplog.records if "成功" in m.message]
    assert line.endswith(says) and SECRET[:40] not in line


# ------------------------------------------------------------ 照片不留下、不外漏
def test_validation_errors_never_quote_the_picture():
    p = Protocol()
    base = {"protocol_version": "0.1", "type": "photo", "sent_at_ms": 1, "request_id": "req_00000001", "want": "photo", "ok": True,
            "mock": False, "jpeg_b64": SECRET, "width": 640, "height": 360, "age_s": 0.0, "luma": 1.0, "chroma": 1.0}
    assert p.errors(base) == []
    bad = [{**base, "jpeg_b64": SECRET + "AAAA"}, {**base, "jpeg_b64": SECRET[:-1] + "!"}, {**base, "ok": False}, {**base, "type": "event"},
           {**base, "want": SECRET[:99]}, {**base, "width": SECRET[:99]}, {k: v for k, v in base.items() if k != "type"}]
    for m in bad:
        errs = p.errors(m)
        assert errs and SECRET[:20] not in " ".join(errs), errs
    assert any("jpeg_b64: maxLength" in e for e in p.errors(bad[0]))


@pytest.mark.parametrize("over", [{"jpeg_b64": SECRET + "AAAA"}, {"jpeg_b64": None}, {"jpeg_b64": 5}, {"width": 0}, {"mock": None},
                                  {"ok": "yes"}, {"ok": False}, {"ok": False, "reason": SECRET[:60]}])
def test_bad_results_become_internal_without_leaking(r, over, caplog):
    r.ask()
    with caplog.at_level(logging.DEBUG):
        assert r.give(**over) == {"ok": False, "code": "invalid"}
        r.run(0.1)
    assert r.answer()["reason"] == "internal" and "jpeg_b64" not in r.answer()
    assert SECRET[:20] not in caplog.text


def test_a_good_photo_is_not_logged_or_shown_in_status(r, caplog):
    with caplog.at_level(logging.DEBUG):
        r.ask()
        r.give()
        assert SECRET[:20] not in json.dumps(handle(r.core, None, {"cmd": "status"}, r.h.t), default=str)
        r.run(2)
    assert r.answer()["ok"] and SECRET[:20] not in caplog.text
    assert "photo photo：成功，1.0 秒，640×360、44000 bytes、亮度 141.2、色差 23.4、拍到交出 0.05 秒" in caplog.text
    assert not any(SECRET[:20] in json.dumps(a) for a in r.core._acks.values())


def test_websocket_frames_are_never_logged():
    from duckd.link import _ws_log
    assert not _ws_log.isEnabledFor(logging.DEBUG)


@pytest.fixture
def sock(r):
    path = Path(f"/tmp/duckd-photo-{os.getpid()}.sock")  # macOS 的 socket 路徑不能太長
    ctl = LocalControl(r.core, None, path)
    ctl.start()
    yield path
    ctl.stop()


def test_socket_takes_a_full_size_photo_while_the_main_lock_is_held(r, sock):
    r.ask()
    s = r.status()
    body = {k: s[k] for k in ("session", "req", "want")} | {"ok": True, "mock": True, "jpeg_b64": SECRET, "width": 640, "height": 360,
                                                         "age_s": 0.1, "luma": 100.0, "chroma": 10.0}
    held, go = threading.Event(), threading.Event()

    def hold():
        with r.core.lock:
            held.set()
            go.wait(5)

    t = threading.Thread(target=hold)
    t.start()
    held.wait(5)
    try:
        assert request("photo-ready", sock, timeout=1.0, ready=True, mock=True) == {"ok": True}
        assert request("photo-result", sock, timeout=1.0, **body) == {"ok": True}
    finally:
        go.set()
        t.join()
    r.run(0.04)
    assert r.answer()["jpeg_b64"] == SECRET


def test_broken_json_on_the_socket_is_not_echoed(sock):
    for raw in (f'{{"cmd":"photo-result","jpeg_b64":"{SECRET[:200]}'.encode() + b"\n", b'{"jpeg_b64":"' + SECRET[:200].encode() + b"\xff\"}\n"):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
            c.settimeout(2)
            c.connect(str(sock))
            c.sendall(raw)
            reply = c.makefile("r").readline()
        assert json.loads(reply)["ok"] is False and SECRET[:20] not in reply


# ------------------------------------------------------------ 能力回報
def test_camera_capability_follows_the_service(r):
    def cap():
        got = handle(r.core, None, {"cmd": "status"}, r.h.t)
        assert got["capabilities"] == {"camera": r.core.capabilities()["camera"]} and "capabilities" not in got["state"]
        assert r.core.state_fields()["capabilities"]["camera"] == got["capabilities"]["camera"]  # 和送給 Nous 的一樣
        return got["capabilities"]["camera"]

    assert cap()["status"] == "mock"
    r.ph.ready({"ready": True, "mock": False})
    assert cap()["status"] == "degraded" and "only a few times" in cap()["reason"]
    r.ph.ready({"ready": False, "mock": False, "reason": "privacy"})
    assert cap()["status"] == "unsupported" and "privacy" in cap()["reason"]
    r.serving = False
    r.run(5.2)
    assert "not running" in cap()["reason"]
    r.ph.enabled = False
    assert cap() == {"status": "unsupported", "reason": "photo on request is off"}
    assert r.ph.ready({"ready": True, "mock": False})["ok"] is False


@pytest.mark.parametrize("bad", [{}, {"ready": 1, "mock": False}, {"ready": True}, {"ready": False, "mock": False},
                                 {"ready": False, "mock": False, "reason": "maybe"}])
def test_bad_ready_reports_are_ignored(tmp_path, bad):
    r = Rig(tmp_path)
    r.serving = False
    r.run(5.2)
    assert r.ph.ready(bad)["ok"] is False and "not running" in r.core.capabilities()["camera"]["reason"]


def test_open_camera_for_a_photo_is_not_reported_as_face_tracking(r):
    def camera_on():
        r.p.feed(json.dumps({"v": 1, "kind": "status", "source": "face", "ok": True, "mock": False, "detail": "streaming"}).encode())

    r.t[0] = r.h.t
    camera_on()
    if r.p.source("face", 5.0) is None:
        pytest.fail("假的鏡頭狀態訊息格式不對")
    assert r.core.capabilities()["tracking_face"]["status"] == "degraded"
    r.ask()
    r.t[0] = r.h.t
    camera_on()
    assert r.core.capabilities()["tracking_face"] == {"status": "unsupported", "reason": "camera is open for a photo; not looking for faces"}


# ------------------------------------------------------------ 和 D 線的鏡頭服務對接（合成畫面，不開鏡頭）
def test_the_real_photo_taker_understands_our_status_and_we_take_its_answer(r, monkeypatch):
    pytest.importorskip("numpy")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "perception"))
    photo = pytest.importorskip("duck_perception.photo")
    st = lambda: handle(r.core, None, {"cmd": "status"}, r.h.t)  # noqa: E731
    taker = photo.PhotoTaker(lambda: None, lambda m: handle(r.core, None, {"cmd": "photo-result", **m}, r.h.t).get("ok") is True, lambda: r.h.t)
    assert taker.update(st()) is False
    r.ask()
    assert taker.update(st()) is True
    taker.refuse("eyes_down")  # 真的 PhotoTaker 組的回覆（拍不到時沒有帶 mock）
    r.run(0.04)
    assert taker.counters.undelivered == 0
    assert r.answer()["reason"] == "eyes_down" and r.answer()["mock"] is True  # 沿用「可以拍照」裡說的


def test_flag_is_wired_and_off_by_default(monkeypatch):
    from duckd import __main__ as m

    seen = []
    monkeypatch.setattr(m, "build", lambda args: seen.append(args.photo) or (_ for _ in ()).throw(SystemExit(0)))
    for argv in (["duckd"], ["duckd", "--photo"]):
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit):
            m.main()
    assert seen == [False, True]
