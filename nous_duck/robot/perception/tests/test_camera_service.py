"""鏡頭服務（ADR-0036 1b）：合成畫面（mock）、假 duckd、假 UDP。沒有真的鏡頭，也不代表真人偵測率。"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from duck_perception import camera_service, face_measure, face_state, photo
from duck_perception.camera_lock import BorrowLock, ServiceLock, borrow_requested
from duck_perception.camera_service import CameraService, CameraServiceConfig, Privacy, decide, read_privacy
from duck_perception.face_detect import ModelMissing
from duck_perception.face_state import check_message
from duck_perception.front_obstacles import check_message as check_front
from duck_perception.front_service import FrontObstacleService
from duck_perception.synthetic import SyntheticPerson, SyntheticStereoSource, TruthDetector
from duck_perception.uvc import CameraBlocked, CameraBusy, CameraError, CameraLost

from test_front_service import CALIB, Clock, FakeSource, status

OPEN = Privacy(True, "normal")


class FaceSource(SyntheticStereoSource):
    """合成的臉（mock）；時間和頭的角度跟著測試走。"""

    def __init__(self, rig):
        super().__init__(people=rig.people, stereo=False)
        self.h = rig
        self.closed = False
        self.error: Exception | None = None
        self.grabs = 0
        self.ring_confirmed = rig.ring

    def _tick(self):
        assert not self.closed
        if self.error is not None:
            raise self.error
        self.set_pose(self.h.clock(), self.h.yaw * 3.141592653589793 / 180, 0.0)

    def grab(self):
        self._tick()
        self.grabs += 1
        return True

    def read(self):
        self._tick()
        return super().read()

    def close(self):
        self.closed = True
        super().close()


class Rig:
    def __init__(self, face=True, cfg=None, people=(), calib=CALIB, tags=None):
        self.clock = Clock()
        self.start = self.clock.t
        self.people = list(people)
        self.requested, self.period, self.yaw = False, "awake", 0.0
        self.duckd_up = True
        self.privacy, self.borrowed = OPEN, False
        self.front_sent: list[dict] = []
        self.face_sent: list[dict] = []
        self.front_sources: list[FakeSource] = []
        self.face_sources: list[FaceSource] = []
        self.face_error: Exception | None = None
        self.model_missing = False
        self.front_error: Exception | None = None
        self.present = True
        self.ring = True
        self.logs: list[str] = []
        self.make_front_source = lambda: FakeSource(self.clock)

        def open_front():
            assert all(s.closed for s in self.face_sources), "看臉的鏡頭還沒關"
            if self.front_error is not None:
                raise self.front_error
            s = self.make_front_source()
            self.front_sources.append(s)
            return s

        def open_face():
            assert all(s.closed for s in self.front_sources), "前方障礙的鏡頭還沒關"
            if self.face_error is not None:
                raise self.face_error
            s = FaceSource(self)
            self.face_sources.append(s)
            return s

        def make_detector():
            if self.model_missing:
                raise ModelMissing("找不到模型（假）")
            rig = self

            class Now:
                """看目前開著的那個合成來源的真值。"""

                def detect(self, image):
                    return TruthDetector(rig.face_sources[-1]).detect(image)

            return Now()

        front = FrontObstacleService(calib, lambda: None, open_front, self.front_sent.append, clock=self.clock)
        self.svc = CameraService(front, self.duckd, lambda: self.privacy, lambda: self.borrowed, self.face_sent.append,
                                 open_face if face else None, make_detector, lambda: self.present, tags, self.logs.append, clock=self.clock, cfg=cfg or CameraServiceConfig())

    def duckd(self):
        if not self.duckd_up:
            return None
        st = status(requested=self.requested, yaw=self.yaw, clock=self.clock)
        if self.period is not None:
            st["awake"] = {"period": self.period}
        return st

    def run(self, seconds, dt=0.05):
        for _ in range(round(seconds / dt)):
            self.svc.step()
            self.clock.t += dt
        return self.last()

    def last(self):
        m = self.face_sent[-1]
        assert check_message(m) is None
        return m["seen"], m["bearing"], m["why"]

    @property
    def face_open(self):
        return bool(self.face_sources) and not self.face_sources[-1].closed

    @property
    def front_open(self):
        return bool(self.front_sources) and not self.front_sources[-1].closed


LEFT = SyntheticPerson(yaw=0.4, pitch=0.0, distance_m=1.0)  # 身體左邊約 23°


# ---- 誰可以用鏡頭 ----


def _st(period="awake"):
    return {"ok": True, "awake": {"period": period}}


@pytest.mark.parametrize("kw,want", [
    ({}, ("face", None, None)),
    ({"privacy": Privacy(False, "normal"), "mission": True}, ("off", "privacy", "privacy")),
    ({"privacy": Privacy(True, "full"), "mission": True}, ("off", "privacy", "privacy")),
    ({"privacy": Privacy(True, "party")}, ("off", "privacy", "privacy")),
    ({"borrowed": True, "mission": True}, ("off", "camera borrowed", "busy")),
    ({"mission": True}, ("front", None, "mission")),
    ({"mission": True, "privacy": Privacy(True, "guest")}, ("front", None, "mission")),
    ({"mission": True, "status": _st("rest")}, ("front", None, "mission")),
    ({"privacy": Privacy(True, "guest")}, ("face", None, None)),  # 2026-12-24 使用者決定不做訪客模式
    ({"privacy": Privacy(True, "night")}, ("face", None, None)),
    ({"status": _st("rest")}, ("off", None, "resting")),
    ({"status": _st("rest"), "face_while_resting": True}, ("face", None, None)),
    ({"status": None}, ("off", None, "no_status")),
    ({"status": {"ok": True}}, ("off", None, "no_status")),
    ({"face_enabled": False}, ("off", None, None)),
    ({"face_enabled": False, "mission": True}, ("front", None, "mission")),
    ({"photo": True}, ("photo", None, "busy")),
    ({"photo": True, "face_enabled": False, "status": _st("rest")}, ("photo", None, "busy")),  # 使用者開口：休息時段也拍
    ({"photo": True, "mission": True}, ("front", None, "mission")),
    ({"photo": True, "borrowed": True}, ("off", "camera borrowed", "busy")),
    ({"photo": True, "privacy": Privacy(False, "normal")}, ("off", "privacy", "privacy")),
])
def test_decide(kw, want):
    base = dict(privacy=OPEN, borrowed=False, mission=False, face_enabled=True, status=_st(), face_while_resting=False)
    d = decide(**{**base, **kw})
    assert (d.mode, d.front_blocked, d.face_why) == want


# ---- 看臉 ----


def test_sees_synthetic_face_on_the_left_and_marks_mock():
    r = Rig(people=[LEFT])
    assert r.run(1.0) == (True, "left", None)
    m = r.face_sent[-1]
    assert m["mock"] is True and m["distance"] is None and 0 <= m["age_ms"] <= 300
    assert r.svc.counters.detections <= 6 and r.face_sources[0].grabs > 10  # 每秒偵測 5 次，其他張只抓


def test_bearing_is_relative_to_body_not_camera():
    r = Rig(people=[LEFT])
    r.yaw = 23.0  # 頭已經轉過去，臉在畫面正中
    assert r.run(1.0) == (True, "left", None)


def test_no_face_becomes_false_only_after_ten_seconds():
    r = Rig()
    assert r.run(9.0)[0] is None
    assert r.run(3.0) == (False, None, None)


def test_sends_once_a_second_and_immediately_on_change():
    r = Rig()
    r.run(12.0)
    n = len(r.face_sent)
    r.run(5.0)
    assert 4 <= len(r.face_sent) - n <= 6
    r.requested = True
    r.run(0.25)
    assert r.last() == (None, None, "mission")


def test_front_reports_camera_off_while_watching_faces():
    r = Rig(people=[LEFT])
    r.run(3.0)
    assert r.front_sources == [] and {m["reason"] for m in r.front_sent} == {"camera_off"}


# ---- 導航任務優先 ----


def test_mission_takes_camera_and_gives_it_back():
    r = Rig(people=[LEFT])
    r.run(1.0)
    r.requested = True
    r.run(1.0, dt=0.1)
    assert not r.face_open and r.front_open and r.last() == (None, None, "mission")
    assert r.front_sent[-1]["reason"] == "ok" and check_front(r.front_sent[-1]) is None
    r.requested = False
    r.run(4.0, dt=0.1)
    assert r.front_open and r.last()[2] == "mission"  # 緩衝期
    r.run(3.0)
    assert not r.front_open and r.face_open
    assert r.last()[:2] == (True, "left")  # 重新看過、重新確認


def test_result_before_mission_is_not_reused():
    r = Rig(people=[LEFT])
    r.run(1.0)
    r.requested = True
    r.run(0.5, dt=0.1)
    r.requested = False
    r.people.clear()
    r.run(8.0)
    assert r.last()[0] is None and r.last()[2] == "starting"


def test_mission_without_calibration_keeps_camera_closed():
    r = Rig(calib=None)
    r.requested = True
    r.run(1.0)
    assert not r.front_sources and not r.face_open and r.last()[2] == "mission"


def test_without_face_flag_nothing_about_faces_happens():
    r = Rig(face=False, people=[LEFT])

    def steps(n):
        for _ in range(n):
            r.svc.step()
            r.clock.t += 0.1

    steps(20)
    assert r.face_sent == [] and r.face_sources == [] and r.front_sources == []
    r.requested = True
    steps(3)
    assert r.front_open and r.face_sent == []


# ---- 不准開 ----


@pytest.mark.parametrize("p", [Privacy(False, "normal"), Privacy(True, "full")])
def test_privacy_closes_camera_even_during_mission(p):
    r = Rig(people=[LEFT])
    r.requested = True
    r.run(0.5, dt=0.1)
    assert r.front_open
    r.privacy = p
    r.run(1.2, dt=0.1)
    assert not r.front_open and not r.face_open and r.last() == (None, None, "privacy")
    assert r.front_sent[-1]["reason"] == "privacy" and check_front(r.front_sent[-1]) is None
    n = len(r.front_sources) + len(r.face_sources)
    r.requested = False
    r.run(8.0)
    assert len(r.front_sources) + len(r.face_sources) == n


def test_never_opens_before_reading_privacy():
    r = Rig()
    r.privacy = Privacy(False, "full")
    r.run(2.0)
    assert r.face_sources == [] and r.last()[2] == "privacy"


@pytest.mark.parametrize("change,why", [
    (lambda r: setattr(r, "privacy", Privacy(False, "normal")), "privacy"),
    (lambda r: setattr(r, "period", "rest"), "resting"),
    (lambda r: setattr(r, "period", None), "no_status"),
    (lambda r: setattr(r, "duckd_up", False), "no_status"),
    (lambda r: setattr(r, "borrowed", True), "busy"),
])
def test_other_reasons_close_camera_and_reopen_after(change, why):
    r = Rig(people=[LEFT])
    r.run(1.0)
    change(r)
    r.run(1.2)
    assert not r.face_open and r.last() == (None, None, why)
    r.privacy, r.period, r.duckd_up, r.borrowed = OPEN, "awake", True, False
    r.run(2.5)
    assert r.face_open and r.last()[0] is True


@pytest.mark.parametrize("exc,why", [(CameraBlocked("眼睛（假）"), "eyes_down"), (CameraError("沒接（假）"), "no_camera"), (CameraBusy("別人（假）"), "busy")])
def test_open_failures_say_why_and_retry(exc, why):
    r = Rig(people=[LEFT])
    r.face_error = exc
    assert r.run(1.0) == (None, None, why)
    assert r.svc.counters.face_open_failures == 1  # 2 秒內只試一次
    r.face_error = None
    assert r.run(3.0)[0] is True


@pytest.mark.parametrize("exc,why", [(CameraBlocked("眼睛停了（假）"), "eyes_down"), (CameraLost("USB 掉了（假）"), "no_camera")])
def test_losing_camera_mid_stream(exc, why):
    r = Rig(people=[LEFT])
    r.run(1.0)
    r.face_sources[0].error = exc
    r.run(0.2)
    assert r.last() == (None, None, why) and r.face_sources[0].closed
    assert r.run(3.5)[0] is True and len(r.face_sources) == 2


def test_missing_model_never_opens_camera():
    r = Rig()
    r.model_missing = True
    assert r.run(5.0) == (None, None, "no_model") and r.face_sources == []


def test_detector_errors_become_stale_not_false():
    r = Rig(people=[LEFT])
    r.run(1.0)

    def boom(image):
        raise RuntimeError("壞了（假）")

    r.svc.detector.detect = boom
    r.run(15.0)
    assert r.last() == (None, None, "stale") and r.svc.counters.detect_errors > 0


def test_run_closes_everything_on_stop():
    r = Rig(people=[LEFT])
    n = []

    def sleep(s):
        r.clock.t += max(s, 0.05)
        n.append(1)

    r.svc.run(lambda: len(n) >= 20, sleep)
    assert r.face_sources and r.face_sources[-1].closed


def test_no_detection_until_ring_is_confirmed():
    r = Rig(people=[LEFT])
    r.ring = False
    assert r.run(2.0) == (None, None, "starting")
    assert r.svc.counters.detections == 0 and r.face_sources[0].grabs > 10
    r.face_sources[0].ring_confirmed = True
    assert r.run(1.0) == (True, "left", None)


def test_ring_not_shown_backs_off_even_across_a_mission():
    r = Rig(people=[LEFT])
    r.face_error = CameraBlocked("環沒畫出來（假）", "ring_not_shown")
    assert r.run(1.0) == (None, None, "ring_not_shown")
    r.requested = True
    r.run(1.0, dt=0.1)
    r.requested = False
    r.run(10.0, dt=0.1)
    assert r.last()[2] == "ring_not_shown" and r.svc.counters.face_open_failures == 1
    r.face_error = None
    r.run(20.0, dt=0.1)
    assert r.face_open and r.last()[0] is True


def test_unreadable_privacy_is_logged_once_per_change():
    r = Rig()
    r.privacy = Privacy(False, "full", "settings.json 不存在")
    r.run(5.0)
    assert len(r.logs) == 1 and "settings.json 不存在" in r.logs[0]
    r.privacy = Privacy(False, "full", "壞了")
    r.run(3.0)
    r.privacy = OPEN
    r.run(3.0)
    assert len(r.logs) == 3 and "壞了" in r.logs[1] and "讀得到了" in r.logs[2]


# ---- 鏡頭狀態（給 duckd 照實回報） ----


def cam(r):
    return r.face_sent[-1]["camera"]


def test_camera_field_on_while_starting_and_while_front_uses_it():
    r = Rig(people=[LEFT])
    r.run(0.1)
    assert r.last()[2] == "starting" and cam(r) == "on"
    r.requested = True
    r.run(0.5, dt=0.1)
    assert r.front_open and r.last()[2] == "mission" and cam(r) == "on"


@pytest.mark.parametrize("change,want", [
    (lambda r: setattr(r, "privacy", Privacy(False, "normal")), "off"),
    (lambda r: setattr(r, "period", "rest"), "off"),
    (lambda r: setattr(r, "face_error", CameraBlocked("眼睛（假）")), "off"),
    (lambda r: setattr(r, "model_missing", True), "off"),
    (lambda r: setattr(r, "borrowed", True), "busy"),
    (lambda r: setattr(r, "face_error", CameraBusy("別人（假）")), "busy"),
    (lambda r: setattr(r, "face_error", CameraError("開不了（假）")), "missing"),
])
def test_camera_field_when_not_open(change, want):
    r = Rig()
    change(r)
    r.run(0.5)
    assert cam(r) == want


def test_camera_unplugged_while_off_is_missing_and_never_opened():
    r = Rig()
    r.privacy, r.present = Privacy(False, "normal"), False
    r.run(1.0)
    assert cam(r) == "missing" and r.last()[2] == "privacy" and r.face_sources == []
    r.present = True
    r.run(1.2)
    assert cam(r) == "off"


@pytest.mark.parametrize("exc,want", [(CameraError("開不了（假）"), "missing"), (CameraBlocked("眼睛（假）"), "off"), (CameraBusy("別人（假）"), "busy")])
def test_camera_field_when_mission_cannot_open(exc, want):
    r = Rig()
    r.requested, r.front_error = True, exc
    r.run(0.5, dt=0.1)
    assert cam(r) == want and r.last()[2] == "mission"
    r.front_error = None
    r.run(3.0, dt=0.1)
    assert cam(r) == "on"


def test_mission_without_calibration_says_off():
    r = Rig(calib=None)
    r.requested = True
    r.run(0.5, dt=0.1)
    assert cam(r) == "off"


# ---- 隱私設定檔 ----


@pytest.mark.parametrize("content,want", [
    ({}, (True, "normal")),
    ({"privacy.camera": False}, (False, "normal")),
    ({"privacy.mode": "guest"}, (True, "guest")),
    ({"privacy.mode": "full"}, (True, "full")),
    ({"privacy.mode": "party"}, (False, "full")),
    ({"privacy.camera": "maybe"}, (False, "full")),
    ("{broken", (False, "full")),
    ("{}", (False, "full")),
    ('{"values": 3}', (False, "full")),
    (None, (False, "full")),
])
def test_read_privacy_never_loosens(tmp_path, content, want):
    if content is not None:
        text = content if isinstance(content, str) else json.dumps({"schema_version": 1, "revision": 1, "values": content})
        (tmp_path / "settings.json").write_text(text, encoding="utf-8")
    p = read_privacy(tmp_path)
    assert (p.camera, p.mode) == want
    assert bool(p.problem) is (want == (False, "full"))


def test_settings_page_can_close_the_camera_but_not_reopen_it(tmp_path):
    """設定頁關鏡頭 → 這裡讀同一個檔案就看到關；頁面（與回復預設）不能再打開，鴨子本機可以。"""
    from duck_perception.camera_service import add_settings_path

    add_settings_path()
    from duck_settings.store import SaveError, Store

    store = Store(tmp_path)
    store.apply({"eyes.brightness": 0.9}, "web")  # 讓設定檔存在（沒有檔案時一律不開）
    assert read_privacy(tmp_path).camera is True
    store.apply({"privacy.camera": False}, "web")
    assert read_privacy(tmp_path).camera is False
    with pytest.raises(SaveError):
        store.apply({"privacy.camera": True}, "web")
    assert "privacy.camera" in store.reset(["privacy.camera"], "web").skipped
    assert read_privacy(tmp_path).camera is False
    store.apply({"privacy.camera": True}, "local_cli")
    assert read_privacy(tmp_path).camera is True


# ---- 借鏡頭 ----


def test_borrowing_makes_service_yield_and_reclaim(tmp_path):
    service = ServiceLock(tmp_path)
    assert service.acquire() and not borrow_requested(tmp_path)
    seen = []

    def service_step(_):  # 工具在等的時候，服務跑了一個週期
        seen.append(borrow_requested(tmp_path))
        if seen[-1]:
            service.release()

    tool = BorrowLock(tmp_path, sleep=service_step)
    assert tool.acquire() and seen == [True]
    assert borrow_requested(tmp_path) and not ServiceLock(tmp_path).acquire()
    tool.release()
    assert not borrow_requested(tmp_path) and service.acquire()


def test_borrow_gives_up_and_withdraws(tmp_path):
    service = ServiceLock(tmp_path)
    assert service.acquire()
    clock = Clock()
    tool = BorrowLock(tmp_path, wait_s=1.0, clock=clock, sleep=lambda s: setattr(clock, "t", clock.t + s))
    assert not tool.acquire() and not borrow_requested(tmp_path)


def test_dead_borrower_releases_camera(tmp_path):
    """借用的程式被硬砍：作業系統放開鎖，服務收得回來。"""
    import subprocess
    import sys

    code = ("import sys; from pathlib import Path; from duck_perception.camera_lock import BorrowLock\n"
            f"l = BorrowLock(Path({str(tmp_path)!r})); print(l.acquire(), flush=True); sys.stdin.read()")
    p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                         cwd=Path(__file__).resolve().parents[1])
    try:
        assert p.stdout.readline().strip() == "True" and borrow_requested(tmp_path)
        p.kill()
        p.wait(10)
        assert not borrow_requested(tmp_path) and ServiceLock(tmp_path).acquire()
    finally:
        p.kill()
        p.communicate()


# ---- 誠實與隱私（原始碼檢查） ----

BANNED = re.compile(r"有人|沒人|沒有人|在家|不在家|離開了|\bperson|\bpeople|\bpresen(t|ce)\b|\babsent|\bhome\b|nobody|someone", re.I)


def _strings(module) -> list[str]:
    """docstring 以外的字串（會送出去、印出來的都在這裡）。"""
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef)) and n.body and isinstance(n.body[0], ast.Expr)}
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]


@pytest.mark.parametrize("module", [face_state, camera_service, face_measure, photo])
def test_output_never_claims_whether_anyone_is_there(module):
    bad = [s for s in _strings(module) if BANNED.search(s)]
    assert bad == []


def test_banned_wording_check_works():
    assert all(BANNED.search(s) for s in ("客廳有人", "沒有人", "person_present", "nobody_home", "someone here"))
    assert not any(BANNED.search(s) for s in ("看到臉", "沒看到臉", "face_state", "no_camera"))


def test_counters_do_not_record_when_faces_were_seen():
    r = Rig(people=[LEFT])
    r.run(2.0)
    assert not [k for k in r.svc.counters.__dict__ if "seen" in k or "time" in k or k.endswith("_t")]
