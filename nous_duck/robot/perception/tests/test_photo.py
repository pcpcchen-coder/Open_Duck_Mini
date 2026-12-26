"""對話裡拍一張（ADR-0039 提案）：合成畫面（mock）、假 duckd。沒有真的鏡頭，也不代表模型看得懂。"""

from __future__ import annotations

import base64
import builtins
import io
import json
import re
import socket
import threading
from pathlib import Path

import cv2
import numpy as np
import pytest

from duck_perception import eyes_gate, photo
from duck_perception.camera import Frame
from duck_perception.camera_service import Privacy
from duck_perception.photo import MAX_JPEG_BYTES, PhotoRequest, PhotoTaker, encode_jpeg, parse_request
from duck_perception.uvc import CameraBlocked, CameraBusy, CameraError, CameraLost

from test_camera_service import LEFT, Rig

SOURCE = Path(__file__).resolve().parents[1] / "duck_perception" / "photo.py"


def picture(seed=0, gray=False):
    """合成彩色圖（mock），不是照片。"""
    rng = np.random.default_rng(seed)
    img = cv2.resize(rng.integers(0, 255, (18, 32, 3), np.uint8), (640, 360), interpolation=cv2.INTER_CUBIC)
    return np.repeat(img[..., :1], 3, axis=2) if gray else img


class PhotoSource:
    """假的鏡頭：開了 `ring_s` 秒之後環才是青色；左眼每一張的亮度由 `level` 決定。"""

    def __init__(self, h):
        self.h, self.closed, self.reads, self.grabs = h, False, 0, 0
        self.t0 = h.clock()

    @property
    def ring_confirmed(self):
        return self.h.clock() - self.t0 >= self.h.ring_s

    def _tick(self):
        assert not self.closed
        if self.h.stream_error is not None:
            raise self.h.stream_error

    def grab(self):
        self._tick()
        self.grabs += 1
        return True

    def read(self):
        self._tick()
        assert self.ring_confirmed, "環還沒確認就看畫面"
        self.reads += 1
        img = np.clip(self.h.image * self.h.level(self.h.clock() - self.t0), 0, 255).astype(np.uint8)
        return Frame(seq=self.reads, t_capture=self.h.clock(), left=img, right=255 - img, mock=True)

    def close(self):
        self.closed = True


class PhotoRig(Rig):
    def __init__(self, face=False, **kw):
        super().__init__(face=face, **kw)
        self.ask = None  # duckd status 的 photo
        self.answers: list[dict] = []
        self.taken = True
        self.photo_sources: list[PhotoSource] = []
        self.open_error: Exception | None = None
        self.stream_error: Exception | None = None
        self.ring_s, self.image, self.level = 1.6, picture(), lambda age: 1.0

        def open_photo():
            assert not self.front_open and not self.face_open, "別的鏡頭還沒關"
            if self.open_error is not None:
                raise self.open_error
            self.photo_sources.append(PhotoSource(self))
            return self.photo_sources[-1]

        def deliver(m):
            self.answers.append(json.loads(json.dumps(m)))
            return self.taken

        self.svc.photo = PhotoTaker(open_photo, deliver, self.clock)
        self.ready: list[dict] = []
        self.svc.send_photo_ready = self.ready.append

    def duckd(self):
        st = super().duckd()
        if st is not None and self.ask is not None:
            st["photo"] = {"expires_in_s": 5.0, **self.ask}
        return st

    def want(self, want="photo", req=1, session="ph_1"):
        self.ask = {"session": session, "req": req, "want": want}

    def run_quiet(self, seconds, dt=0.05):
        """和 `run` 一樣，但不要求有臉的狀態。"""
        for _ in range(round(seconds / dt)):
            self.svc.step()
            self.clock.t += dt

    @property
    def photo_open(self):
        return bool(self.photo_sources) and not self.photo_sources[-1].closed


def decode(m):
    return cv2.imdecode(np.frombuffer(base64.b64decode(m["jpeg_b64"]), np.uint8), cv2.IMREAD_COLOR)


# ---- 拍照 ----


def test_one_request_gives_one_left_eye_photo_after_the_ring_is_shown():
    r = PhotoRig()
    r.run_quiet(1.0)
    assert not r.photo_sources
    r.want()
    r.run_quiet(1.5)
    assert r.photo_open and r.answers == [] and r.photo_sources[-1].reads == 0
    r.run_quiet(5.0)
    [m] = r.answers
    assert m["ok"] and (m["session"], m["req"], m["want"], m["mock"], m["width"], m["height"]) == ("ph_1", 1, "photo", True, 640, 360)
    assert np.abs(decode(m).astype(int) - r.image).mean() < 6  # 左眼，不是右眼（右眼是反相）
    assert m["age_s"] < 0.2 and r.svc.photo.counters.photos == 1


def test_open_then_ask_twice_uses_a_new_picture_each_time_without_reopening():
    r = PhotoRig()
    r.want("open")
    r.run_quiet(4.0)
    assert r.answers == [{"session": "ph_1", "req": 1, "want": "open", "ok": True}] and r.photo_sources[-1].reads == 0
    r.want(req=2)
    r.run_quiet(2.0)
    r.image = picture(5)
    r.want(req=3)
    r.run_quiet(2.0)
    assert [m["req"] for m in r.answers] == [1, 2, 3] and len(r.photo_sources) == 1
    assert np.abs(decode(r.answers[2]).astype(int) - picture(5)).mean() < 6


def test_frames_from_before_the_request_are_thrown_away():
    r = PhotoRig()
    r.want("open")
    r.run_quiet(4.0)
    src = r.photo_sources[-1]
    before = src.grabs
    r.want(req=2)
    r.svc._next_status = 0.0
    while src.reads == 0:
        r.svc.step()
        r.clock.t += 0.05
    assert src.grabs - before >= photo.STALE_FRAMES


def test_waits_for_brightness_to_settle_but_not_forever():
    r = PhotoRig()
    r.level = lambda age: min(1.0, 0.2 + max(0.0, age - 1.6))  # 開頭很暗，慢慢變亮
    r.want()
    r.run_quiet(6.0)
    assert r.answers[0]["ok"] and r.answers[0]["luma"] > 0.95 * photo.luma(r.image)
    r = PhotoRig()
    r.level = lambda age: 0.5 + 0.4 * (round(age * 20) % 2)  # 一直閃
    r.want()
    r.run_quiet(6.0)
    assert r.answers[0]["ok"]


def test_chroma_tells_gray_from_colour():
    for gray, ok in ((True, lambda c: c < 2), (False, lambda c: c > 20)):
        r = PhotoRig()
        r.image = picture(gray=gray)
        r.want()
        r.run_quiet(4.0)
        assert ok(r.answers[0]["chroma"])


# ---- 關鏡頭 ----


def test_closes_when_the_conversation_ends():
    r = PhotoRig()
    r.want("open")
    r.run_quiet(4.0)
    assert r.photo_open
    r.ask = None
    r.run_quiet(0.3)
    assert not r.photo_open


def test_idle_closes_and_the_next_question_reopens():
    r = PhotoRig()
    r.want()
    r.run_quiet(3.0)
    assert r.answers and r.photo_open
    r.run_quiet(photo.IDLE_S + 0.5)
    assert not r.photo_open and len(r.photo_sources) == 1
    r.want(req=2)
    r.run_quiet(4.0)
    assert len(r.answers) == 2 and len(r.photo_sources) == 2


def test_open_time_is_capped_even_when_asked_all_the_time():
    r = PhotoRig()
    for i in range(1, 20):
        r.want(req=i)
        r.run_quiet(10.0)
        assert all(r.clock() - s.t0 < photo.OPEN_MAX_S + 0.5 for s in r.photo_sources if not s.closed)
    assert len(r.photo_sources) == 2 and all(m["ok"] for m in r.answers) and len(r.answers) == 19


def test_short_duckd_gap_keeps_the_camera_but_a_long_one_closes_it():
    r = PhotoRig()
    r.want("open")
    r.run_quiet(4.0)
    r.duckd_up = False
    r.run_quiet(0.6)
    assert r.photo_open
    r.run_quiet(1.0)
    assert not r.photo_open
    r.duckd_up = True
    r.run_quiet(1.0)
    assert not r.photo_open and len(r.answers) == 1  # 同一個號碼不再做一次


# ---- 拍不到就說原因 ----


@pytest.mark.parametrize("change, why", [
    (dict(privacy=Privacy(False, "normal")), "privacy"),
    (dict(privacy=Privacy(True, "full")), "privacy"),
    (dict(borrowed=True), "busy"),
    (dict(requested=True), "mission"),
])
def test_blocked_before_opening_says_why_at_once(change, why):
    r = PhotoRig()
    r.__dict__.update(change)
    r.want()
    r.run_quiet(1.5)
    assert r.answers == [{"session": "ph_1", "req": 1, "want": "photo", "ok": False, "reason": why}] and not r.photo_sources


@pytest.mark.parametrize("exc, why", [
    (CameraBlocked("x", "eyes_down"), "eyes_down"),
    (CameraBlocked("x", "ring_not_shown"), "ring_not_shown"),
    (CameraBusy("x"), "busy"),
    (CameraError("x"), "no_camera"),
    (CameraLost("x"), "no_camera"),
    (RuntimeError("x"), "internal"),
])
@pytest.mark.parametrize("when", ["open_error", "stream_error"])
def test_camera_errors_say_why_and_never_send_a_picture(exc, why, when):
    r = PhotoRig()
    setattr(r, when, exc)
    r.want()
    r.run_quiet(1.0)
    [m] = r.answers
    assert (m["ok"], m["reason"]) == (False, why) and "jpeg_b64" not in m and not r.photo_open and why in photo.REASONS


def test_ring_failure_is_not_retried_for_a_while():
    r = PhotoRig()
    r.stream_error = CameraBlocked("x", "ring_not_shown")
    r.want()
    r.run_quiet(1.0)
    r.stream_error = None
    r.want(req=2)
    r.run_quiet(1.0)
    assert [m["reason"] for m in r.answers] == ["ring_not_shown"] * 2 and len(r.photo_sources) == 1
    r.run_quiet(photo.RETRY_RING_S)
    r.want(req=3)
    r.run_quiet(4.0)
    assert r.answers[-1]["ok"]


def test_times_out_instead_of_waiting_forever():
    r = PhotoRig()
    r.ring_s = 1e9
    r.want()
    r.run_quiet(photo.ANSWER_S + 0.5)
    assert [m["reason"] for m in r.answers] == ["timeout"]


@pytest.mark.parametrize("change, why", [(dict(privacy=Privacy(False, "normal")), "privacy"), (dict(requested=True), "mission"), (dict(borrowed=True), "busy")])
def test_losing_the_camera_midway(change, why):
    """已經開著、正在等環的時候被隱私設定、任務或借用打斷。"""
    r = PhotoRig()
    r.want()
    r.run_quiet(0.8)
    assert r.photo_open and r.answers == []
    r.__dict__.update(change)
    r.run_quiet(1.5)
    assert not r.photo_open and [m["reason"] for m in r.answers] == [why]


def test_undelivered_photo_is_dropped_not_resent():
    r = PhotoRig()
    r.taken = False
    r.want()
    r.run_quiet(6.0)
    c = r.svc.photo.counters
    assert len(r.answers) == 1 and (c.photos, c.undelivered) == (0, 1)
    assert not any(isinstance(v, (bytes, np.ndarray, Frame)) or (isinstance(v, str) and len(v) > 200) for v in r.svc.photo.__dict__.values())


# ---- 和其他用途 ----


def test_faces_step_aside_and_come_back():
    r = PhotoRig(face=True, people=[LEFT])
    r.run(2.0)
    assert r.face_open
    r.want()
    r.run_quiet(4.0)
    assert r.photo_open and not r.face_open and r.last()[2] == "busy" and r.face_sent[-1]["camera"] == "on"
    r.ask = None
    r.run_quiet(2.0)
    assert r.face_open and not r.photo_open


def test_works_in_the_rest_period_but_not_without_the_option():
    r = PhotoRig()
    r.period = "rest"
    r.want()
    r.run_quiet(4.0)
    assert r.answers[0]["ok"]
    r = PhotoRig()
    r.svc.photo = None
    r.want()
    r.run_quiet(4.0)
    assert r.answers == [] and not r.photo_sources


def test_stopping_the_service_closes_the_camera():
    r = PhotoRig()
    r.want("open")
    r.run_quiet(3.0)
    r.svc.close()
    assert not r.photo_open


# ---- 可以拍照 ----


@pytest.mark.parametrize("change, why", [({}, None), (dict(privacy=Privacy(False, "normal")), "privacy"), (dict(borrowed=True), "busy"),
                                         (dict(present=False), "no_camera"), (dict(period="rest"), None), (dict(requested=True), None)])
def test_ready_signal_every_two_seconds_without_opening_the_camera(change, why):
    r = PhotoRig(calib=None)
    r.__dict__.update(change)
    r.run_quiet(9.0)
    want = {"cmd": "photo-ready", "ready": why is None, "mock": False, **({"reason": why} if why else {})}
    assert len(r.ready) == 5 and all(m == want for m in r.ready) and not r.photo_sources


def test_ready_stays_true_while_taking_photos_and_is_not_sent_without_the_option():
    r = PhotoRig()
    r.want()
    r.run_quiet(6.0)
    assert r.photo_open and all(m["ready"] for m in r.ready)
    r = PhotoRig()
    r.svc.photo = None
    r.run_quiet(6.0)
    assert r.ready == []


def test_slow_duckd_does_not_block_or_pile_up_ready_signals():
    gate, got = threading.Event(), []
    s = photo.ReadySender(lambda m: (got.append(m), gate.wait(10)))
    for i in range(5):
        s({"n": i})
    first = s._thread
    gate.set()
    first.join(5)
    s({"n": 9})
    s._thread.join(5)
    assert [m["n"] for m in got] == [0, 9]


# ---- 請求格式 ----

GOOD = {"session": "ph_1", "req": 1, "want": "photo", "expires_in_s": 1.0}


@pytest.mark.parametrize("bad", [
    {"session": ""}, {"session": "a b"}, {"session": 3}, {"session": "x" * 65}, {"req": 0}, {"req": True}, {"req": 1.0}, {"req": None},
    {"want": "video"}, {"want": None}, {"expires_in_s": 0}, {"expires_in_s": -1}, {"expires_in_s": None}, {"expires_in_s": True},
    {"expires_in_s": float("nan")}, {"expires_in_s": float("inf")}])
def test_bad_requests_are_not_requests(bad):
    assert parse_request({"ok": True, "photo": GOOD}) == PhotoRequest("ph_1", 1, "photo")
    assert parse_request({"ok": True, "photo": {**GOOD, **bad}}) is None


@pytest.mark.parametrize("st", [None, {}, {"ok": False, "photo": GOOD}, {"ok": True}, {"ok": True, "photo": []}, "x"])
def test_no_request_in_status(st):
    assert parse_request(st) is None


# ---- 大小與隱私 ----


@pytest.mark.parametrize("noise", [0, 10, 25, 80])
def test_jpeg_always_fits_one_frame(noise):
    img = np.clip(picture() + np.random.default_rng(1).normal(0, noise, (360, 640, 3)), 0, 255).astype(np.uint8)
    data, w, h, q = encode_jpeg(img)
    assert len(data) <= MAX_JPEG_BYTES and w * 360 == h * 640
    assert len(base64.b64encode(data)) + 2048 < 65536


def test_too_large_is_said_not_cut():
    assert encode_jpeg(picture(), max_bytes=100) is None


def test_nothing_is_written_or_printed(monkeypatch, capsys):
    real = builtins.open

    def guarded(file, mode="r", *a, **k):
        assert not set(mode) & set("wax+"), f"寫檔：{file}"
        return real(file, mode, *a, **k)

    monkeypatch.setattr(builtins, "open", guarded)
    monkeypatch.setattr(io, "open", guarded)
    r = PhotoRig()
    r.want()
    r.run_quiet(4.0)
    out = capsys.readouterr()
    assert r.answers[0]["ok"] and out.out == out.err == "" and r.logs == []
    assert not re.search(r"imwrite|imshow|VideoWriter|np\.save|tofile|\bopen\(|print\(|logging", SOURCE.read_text(encoding="utf-8"))


def test_delivery_goes_through_the_unix_socket(monkeypatch):
    """整張照片一行 JSON 過得了真的 UNIX socket；舊的 duckd 回不認得，算沒送到。"""
    import tempfile

    with tempfile.TemporaryDirectory(dir="/tmp") as d:  # macOS 的 socket 路徑不能太長
        path, got = Path(d) / "s", []
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(str(path))
        srv.listen()

        def serve():
            for reply in ({"ok": True}, {"ok": False, "error": "unknown cmd"}):
                conn, _ = srv.accept()
                with conn:
                    got.append(json.loads(conn.makefile("r").readline()))
                    conn.sendall(json.dumps(reply).encode() + b"\n")

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        real = eyes_gate.request_duckd
        monkeypatch.setattr(eyes_gate, "request_duckd", lambda payload, timeout_s: real(payload, path, 5.0))
        msg = {"session": "ph_1", "req": 1, "ok": True, "jpeg_b64": "A" * 58668}
        assert photo.deliver_to_duckd(msg) is True and photo.deliver_to_duckd(msg) is False
        t.join(5)
        srv.close()
        assert got[0] == {"cmd": "photo-result", **msg}
    monkeypatch.setattr(eyes_gate, "request_duckd", lambda payload, timeout_s: None)
    assert photo.deliver_to_duckd(msg) is False
