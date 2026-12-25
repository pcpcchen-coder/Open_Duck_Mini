"""真鏡頭來源（UVC 雙目）、數字檢查、限時測試迴圈。全部用**合成畫面＋假的擷取物件（fixture）**，沒有真的鏡頭。"""

from __future__ import annotations

import json
import math
from pathlib import Path

import cv2
import numpy as np
import pytest

from duck_perception import camera_checks as cc
from duck_perception.camera import FrameSource
from duck_perception.face_detect import FaceDetection, eyes_above_mouth
from duck_perception.link import decode_target, encode_status
from duck_perception.live import parse_mode, run
from duck_perception.uvc import (
    DEFAULT_MODE,
    CameraError,
    CameraLost,
    StereoMode,
    UvcDevice,
    UvcStereoSource,
    eye_model,
    find_camera,
    fourcc_code,
)


def texture(h: int, w: int, seed: int = 0) -> np.ndarray:
    """合成紋理（fixture）：平滑過的亂數，有足夠的細節給相位相關。"""
    rng = np.random.default_rng(seed)
    img = rng.integers(0, 256, (h, w)).astype(np.float32)
    return cv2.GaussianBlur(img, (0, 0), 1.5)


class FakeCapture:
    """假的 cv2.VideoCapture：照給的模式回報，`frames` 是要回傳的併排 BGR 影像（None＝讀不到）。"""

    def __init__(self, width=640, height=240, fourcc="YUYV", fps=20.0, frames=None):
        self.props = {cv2.CAP_PROP_FRAME_WIDTH: width, cv2.CAP_PROP_FRAME_HEIGHT: height,
                      cv2.CAP_PROP_FOURCC: float(fourcc_code(fourcc)), cv2.CAP_PROP_FPS: fps}
        self.frames = list(frames or [])
        self.released = False
        self._cur = None

    def get(self, prop):
        return self.props.get(prop, 0.0)

    def grab(self):
        if not self.frames:
            self._cur = None
            return False
        self._cur = self.frames.pop(0)
        return self._cur is not None

    def retrieve(self):
        return (self._cur is not None), self._cur

    def release(self):
        self.released = True


def side_by_side(left_val: int, right_val: int, h=240, w=640) -> np.ndarray:
    img = np.zeros((h, w, 3), np.uint8)
    img[:, : w // 2] = left_val
    img[:, w // 2 :] = right_val
    return img


#: 測試用的小模式（fixture）：640×240、每眼 320×240。
SMALL_MODE = StereoMode(640, 240, "YUYV", 20)


class FakeGate:
    """假的眼睛心跳檢查（fixture）：照 `results` 依序回答，用完就一直回最後一個。"""

    def __init__(self, *results):
        from duck_perception.eyes_gate import GateResult

        self.results = list(results) or [GateResult(True, "", 0.1, ring="camera_on")]
        self.calls = 0

    def check(self):
        self.calls += 1
        return self.results.pop(0) if len(self.results) > 1 else self.results[0]


class Announcements(list):
    def __call__(self, ok, detail):
        self.append((ok, detail))


def make_source(tmp_path, cap, **kw) -> UvcStereoSource:
    kw.setdefault("mode", SMALL_MODE)  # 合成畫面用小一點的模式（和預設模式無關的規則）
    kw.setdefault("eyes_gate", FakeGate())
    kw.setdefault("announce", Announcements())
    node = tmp_path / "video0"
    node.write_text("")
    return UvcStereoSource(UvcDevice(node, "fake"), open_capture=lambda n, m: cap, **kw)


# ---- 找裝置 ----

def _fake_sysfs(tmp_path: Path, vid="26e0", pid="ccb1") -> Path:
    usb = tmp_path / "usb" / "1-1.1"
    for idx, name in ((0, "video0"), (1, "video1")):
        intf = usb / f"1-1.1:1.{idx}"
        intf.mkdir(parents=True)
        v = tmp_path / "v4l" / name
        v.mkdir(parents=True)
        (v / "index").write_text(f"{idx}\n")
        (v / "name").write_text("CCB Camera: CCB Camera\n")
        (v / "device").symlink_to(intf)
    (usb / "idVendor").write_text(vid + "\n")
    (usb / "idProduct").write_text(pid + "\n")
    return tmp_path / "v4l"


def test_find_camera_picks_capture_node_not_metadata(tmp_path):
    d = find_camera(_fake_sysfs(tmp_path))
    assert d is not None and d.node == Path("/dev/video0") and "CCB" in d.name


def test_find_camera_none_when_other_device(tmp_path):
    assert find_camera(_fake_sysfs(tmp_path, pid="0000")) is None


def test_find_camera_ignores_the_replaced_camera(tmp_path):
    # 換給 Nous 的「微控」那台（1bcf:2d4f）量到的鏡像、裁切都不適用，不能被當成鴨子的鏡頭
    assert find_camera(_fake_sysfs(tmp_path, vid="1bcf", pid="2d4f")) is None
    assert find_camera(tmp_path / "nope") is None


# ---- 來源 ----

def test_source_splits_halves_and_is_not_mock(tmp_path):
    src = make_source(tmp_path, FakeCapture(frames=[side_by_side(10, 200)]))
    assert isinstance(src, FrameSource) and src.mock is False
    f = src.read()
    assert f.mock is False and f.is_stereo
    assert f.left.shape == (240, 320, 3) and f.right.shape == (240, 320, 3)
    assert f.left.mean() == 10 and f.right.mean() == 200
    assert src.rig.calibrated is False and src.rig.rectified is False and src.model.calibrated is False


def test_swap_eyes_and_rotate(tmp_path):
    img = side_by_side(10, 200)
    img[0, 0] = 255  # 左上角的記號
    f = make_source(tmp_path, FakeCapture(frames=[img.copy()]), swap_eyes=True).read()
    assert f.left.mean() > 150 and f.right.mean() < 50
    f = make_source(tmp_path, FakeCapture(frames=[img.copy()]), rotate_180=True).read()
    # 轉 180° 之後原本的右半到了左邊，左上角的記號到了右下角
    assert f.left.mean() > 150 and tuple(f.right[-1, -1]) == (255, 255, 255)


def test_left_half_is_the_left_eye_and_nothing_is_flipped_by_default(tmp_path):
    """2026-12-25 實機（AR0144）：原始畫面沒有鏡像，左半就是鴨子的左眼。`mirror=True` 會整張翻，兩眼也跟著對調。"""
    img = side_by_side(10, 200, h=360, w=1280)
    img[:, 600] = 255  # 原始左半靠右邊的一條線
    node = tmp_path / "video0"
    node.write_text("")

    def make(**kw):
        cap = FakeCapture(width=1280, height=360, frames=[img.copy()])
        return UvcStereoSource(UvcDevice(node, "fake"), open_capture=lambda n, m: cap, eyes_gate=FakeGate(), announce=Announcements(), **kw)

    src = make()
    assert src.mode == DEFAULT_MODE and src.mirror is False and src.swap_eyes is False  # 預設：1280×360、不翻、不換
    assert src.model.fx == pytest.approx(src.model.fy) and math.degrees(src.model.hfov_rad) == pytest.approx(65.0)  # 整張縮小，視角不變
    f = src.read()
    assert f.left.mean() < 50 and f.right.mean() > 150 and (f.left[:, 600] == 255).all()
    src.close()  # 同時只能有一個在用
    f = make(mirror=True).read()
    assert f.right.mean() < 50 and f.left.mean() > 150  # 原始左半變成右眼
    assert (f.right[:, 39] == 255).all()  # 那條線翻到右眼靠左邊（640−1−600＝39）


def test_wrong_mode_is_refused_and_released(tmp_path):
    cap = FakeCapture(width=1600, height=600, fourcc="MJPG")
    with pytest.raises(CameraError, match="MJPG 1600×600"):
        make_source(tmp_path, cap)
    assert cap.released


def test_lost_after_consecutive_failures_and_no_stale_frames(tmp_path):
    src = make_source(tmp_path, FakeCapture(frames=[side_by_side(1, 2)] + [None] * 5), max_failures=3)
    assert src.read() is not None
    assert src.read() is None and src.read() is None  # 暫時讀不到：回 None，不回舊畫面
    with pytest.raises(CameraLost):
        src.read()


def test_lost_immediately_when_device_node_disappears(tmp_path):
    src = make_source(tmp_path, FakeCapture(frames=[None]), max_failures=10)
    (tmp_path / "video0").unlink()
    with pytest.raises(CameraLost, match="不見了"):
        src.read()


def test_closed_source_raises(tmp_path):
    src = make_source(tmp_path, FakeCapture(frames=[side_by_side(1, 2)]))
    src.close()
    with pytest.raises(CameraError):
        src.read()


def test_wrong_frame_shape_is_lost(tmp_path):
    src = make_source(tmp_path, FakeCapture(frames=[np.zeros((240, 600, 3), np.uint8)]))
    with pytest.raises(CameraLost, match="大小不對"):
        src.read()


def test_eye_model_squash_vs_crop():
    sq = eye_model((320, 240), "squash")
    assert sq.fx != pytest.approx(sq.fy)  # 16:9 縮成 4:3，像素不是正方形
    cr = eye_model((320, 240), "crop")
    assert cr.fx == pytest.approx(cr.fy)
    # 裁切後水平視角變小
    assert cr.hfov_rad < sq.hfov_rad
    assert math.degrees(sq.hfov_rad) == pytest.approx(65.0)
    with pytest.raises(ValueError):
        eye_model((320, 240), "zoom")


def test_parse_mode():
    assert parse_mode("1280x360:yuyv:20") == DEFAULT_MODE
    assert DEFAULT_MODE.eye_size == (640, 360)
    assert parse_mode("1280x480:MJPG:30") == StereoMode(1280, 480, "MJPG", 30)


# ---- 數字檢查 ----

def test_sharpness_drops_when_blurred():
    t = texture(240, 320)
    assert cc.sharpness(t) > 3 * cc.sharpness(cv2.GaussianBlur(t, (0, 0), 3))


def test_stereo_shift_sign_means_eye_order():
    scene = texture(240, 400, seed=1)
    left = scene[:, 40:360]
    right = scene[:, 46:366]  # 右眼看到的東西偏左 6 px（視差 6）
    s = cc.stereo_shift(left, right)
    assert s.dx == pytest.approx(-6, abs=0.6) and abs(s.dy) < 0.6 and s.peak > 0.2
    swapped = cc.stereo_shift(right, left)
    assert swapped.dx == pytest.approx(6, abs=0.6)


def test_covered_half():
    assert cc.covered_half((140, 145), (20, 140)).covered == "left"
    assert cc.covered_half((140, 145), (138, 30)).covered == "right"
    assert cc.covered_half((140, 145), (90, 95)).covered is None  # 兩邊一起暗（燈關了）分不出來
    assert cc.covered_half((140, 145), (135, 140)).covered is None


def test_aspect_fit_tells_squash_from_crop():
    native = texture(720, 1280, seed=2)
    squash = cv2.resize(native, (320, 240), interpolation=cv2.INTER_AREA)
    crop = cv2.resize(native[:, 160:1120], (320, 240), interpolation=cv2.INTER_AREA)
    a = cc.aspect_fit(native, squash)
    b = cc.aspect_fit(native, crop)
    assert a["squash"] > 0.9 > a["crop"]
    assert b["crop"] > 0.9 > b["squash"]


def test_aspect_fit_tells_scaled_from_center_window():
    # 寬高比相同（1280×720 → 640×360）：整張縮小 vs 只取中間 640×360（視角減半）
    native = texture(720, 1280, seed=3)
    scaled = cv2.resize(native, (640, 360), interpolation=cv2.INTER_AREA)
    window = native[180:540, 320:960]
    a = cc.aspect_fit(native, scaled)
    b = cc.aspect_fit(native, window)
    assert a["squash"] > 0.9 > a["center"]
    assert b["center"] > 0.9 > b["squash"]


def test_eyes_above_mouth():
    up = FaceDetection(160, 120, 40, 40, 0.9, ((150, 110), (170, 110), (160, 120), (152, 132), (168, 132)))
    down = FaceDetection(160, 120, 40, 40, 0.9, ((170, 130), (150, 130), (160, 120), (168, 108), (152, 108)))
    assert eyes_above_mouth(up) is True and eyes_above_mouth(down) is False
    assert eyes_above_mouth(FaceDetection(1, 1, 1, 1, 0.9)) is None


# ---- 狀態訊息（給 duckd） ----

def test_status_message_matches_duckd_parser():
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "duckd"))
    from duckd.percept import parse_status

    st = parse_status(encode_status("face", True, False, "camera test run (user present)"), 1.0)
    assert st is not None and st.source == "face" and st.ok and not st.mock
    assert parse_status(encode_status("face", False, False, "x" * 200), 1.0).detail == "x" * 80
    with pytest.raises(ValueError):
        encode_status("camera", True, False)


# ---- 限時測試迴圈 ----

class FakeClock:
    def __init__(self, step=0.05):
        self.t, self.step = 0.0, step

    def __call__(self):
        self.t += self.step
        return self.t


class FakeDetector:
    def __init__(self):
        self.calls = 0

    def detect(self, img):
        self.calls += 1
        return [FaceDetection(100, 120, 40, 40, 0.9, ((90, 110), (110, 110), (100, 120), (92, 132), (108, 132)))]


class FakeSender:
    def __init__(self):
        self.targets, self.status, self.sent = [], [], 0

    def send(self, kind, yaw, pitch, dist, conf, t_ms, mock):
        self.targets.append((kind, yaw, pitch, mock))
        self.sent += 1
        return True

    def send_status(self, source, ok, mock, detail=""):
        self.status.append((source, ok, mock, detail))
        return True


def test_live_run_detects_at_requested_rate_and_reports_status(tmp_path):
    frames = [side_by_side(100, 100) for _ in range(400)]
    said = Announcements()
    src = make_source(tmp_path, FakeCapture(frames=frames), clock=FakeClock(), announce=said)
    det, sender, lines = FakeDetector(), FakeSender(), []
    clock = FakeClock()
    summary = run(src, det, seconds=5.0, detect_hz=5.0, sender=sender, clock=clock, cpu_clock=lambda: 0.0, out=lines.append)
    assert summary["ok"] and summary["upright"] == summary["detections"] > 0
    assert 4.0 <= summary["detect_hz"] <= 5.5  # 每秒 20 張只偵測約 5 張
    assert det.calls == summary["detections"] < summary["frames"]
    assert sender.targets and all(k == "face" and m is False for k, _, _, m in sender.targets)
    # 臉在左眼畫面 u=100（中心是 160 的左邊）→ 方位往左為正
    assert sender.targets[-1][1] > 0
    assert sender.status == []  # 狀態由來源送，不由 live 送
    assert said[0] == (True, "streaming") and said[-1] == (False, "off")
    assert sum(1 for ok, d in said if ok) >= 5  # 串流中每秒重送
    rows = [json.loads(x) for x in lines if x.startswith("{")]
    assert rows and {"fps", "detect_ms", "yaw_deg", "cpu_pct"} <= set(rows[0])
    assert src._closed


def test_live_run_reports_camera_lost(tmp_path):
    said = Announcements()
    src = make_source(tmp_path, FakeCapture(frames=[side_by_side(1, 1)] * 3 + [None] * 20), max_failures=3, announce=said)
    sender = FakeSender()
    summary = run(src, FakeDetector(), seconds=30, detect_hz=5, sender=sender, clock=FakeClock(), cpu_clock=lambda: 0.0, out=lambda s: None)
    assert summary["ok"] is False and "讀不到" in summary["error"]
    assert said[-1][0] is False and said[-1][1].startswith("lost:")
    assert sum(1 for ok, d in said if not ok) == 1  # 掉線後 close() 不再重複送


def test_live_run_has_a_time_cap(tmp_path):
    frames = [side_by_side(1, 1)] * 100000
    src = make_source(tmp_path, FakeCapture(frames=frames))
    clock = FakeClock(step=1.0)
    summary = run(src, FakeDetector(), seconds=10_000, detect_hz=1, clock=clock, cpu_clock=lambda: 0.0, out=lambda s: None)
    assert summary["seconds"] <= 605


def test_face_message_from_live_is_valid_protocol():
    from duck_perception.link import encode_target

    assert decode_target(encode_target("face", 0.1, -0.05, None, 0.8, 123, False))["kind"] == "face"


# ---- 眼睛沒在顯示就不開（ADR-0013 §2.3） ----

from duck_perception.eyes_gate import GateResult, judge, query_duckd  # noqa: E402
from duck_perception.live import run as live_run  # noqa: E402
from duck_perception.uvc import CameraBlocked  # noqa: E402


def _eyes(**kw):
    eyes = {"panel": "gc9a01", "last_sent_age_s": 0.05, "process": {"alive": True, "stats_age_s": 0.4}, "ring": "standby"}
    eyes.update(kw)
    return {"ok": True, "eyes": eyes}


def test_judge_rules():
    assert judge(_eyes()).ok and judge(_eyes()).heartbeat_age_s == pytest.approx(0.45)
    assert judge(_eyes(last_sent_age_s=None)).reason == "no eyes heartbeat"
    no_field = _eyes()
    del no_field["eyes"]["last_sent_age_s"]  # 從沒送過幀時沒有這個欄位
    assert judge(no_field).reason == "no eyes heartbeat"
    assert judge(None).reason == "duckd unreachable"
    assert not judge({"ok": True, "eyes": None}).ok
    assert "virtual_png" in judge(_eyes(panel="virtual_png")).reason
    assert "hardware error" in judge(_eyes(hardware_error="SPI open failed")).reason
    assert "not alive" in judge(_eyes(process={"alive": False, "stats_age_s": 0.1})).reason
    assert judge(_eyes(last_sent_age_s=None)).reason == "no eyes heartbeat"
    # PR #85 之後的 duckd（有 last_sent_mono）：last_sent_age_s 已經是父行程重算的，直接用，門檻 1.0 秒
    new = {"last_sent_mono": 123.0, "process": {"alive": True, "stats_age_s": 0.9}}
    assert judge(_eyes(last_sent_age_s=0.8, **new)).ok
    assert "stale (1.2 s)" in judge(_eyes(last_sent_age_s=1.2, **new)).reason
    # PR #85 之前的 duckd（沒有 last_sent_mono）：要加上回報本身的年齡，子行程卡住才看得出來
    stale = judge(_eyes(last_sent_age_s=0.1, process={"alive": True, "stats_age_s": 1.5}))
    assert not stale.ok and "stale (1.6 s)" in stale.reason


def test_query_duckd_unreachable_is_none(tmp_path):
    assert query_duckd(tmp_path / "no.sock") is None


def test_query_duckd_real_socket():
    import socket
    import tempfile
    import threading

    path = Path(tempfile.mkdtemp(prefix="dk", dir="/tmp")) / "d.sock"  # macOS 的 UNIX socket 路徑有長度上限
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(path))
    srv.listen(1)

    def serve():
        c, _ = srv.accept()
        assert json.loads(c.recv(1000).decode()) == {"cmd": "status"}
        c.sendall((json.dumps(_eyes()) + "\n").encode())
        c.close()

    t = threading.Thread(target=serve)
    t.start()
    r = query_duckd(path)
    t.join()
    srv.close()
    assert r is not None and judge(r).ok


def test_camera_does_not_open_without_eyes(tmp_path):
    cap = FakeCapture(frames=[side_by_side(1, 1)])
    opened = []
    said = Announcements()
    node = tmp_path / "video0"
    node.write_text("")
    with pytest.raises(CameraBlocked, match="duckd unreachable"):
        UvcStereoSource(UvcDevice(node, "fake"), open_capture=lambda n, m: opened.append(1) or cap,
                        eyes_gate=FakeGate(GateResult(False, "duckd unreachable")), announce=said)
    assert opened == []  # 連裝置都沒開
    assert said == [(False, "blocked: duckd unreachable")]


def test_camera_closes_when_eyes_stop(tmp_path):
    cap = FakeCapture(frames=[side_by_side(1, 1)] * 100)
    gate = FakeGate(GateResult(True), GateResult(True), GateResult(False, "eyes heartbeat stale (1.5 s)"))
    said = Announcements()
    src = make_source(tmp_path, cap, eyes_gate=gate, announce=said, clock=FakeClock(step=0.3))
    with pytest.raises(CameraBlocked, match="stale"):
        for _ in range(50):
            src.read()
    assert cap.released and src._closed
    assert said[0] == (True, "streaming") and said[-1] == (False, "blocked: eyes heartbeat stale (1.5 s)")
    with pytest.raises(CameraError):
        src.read()
    src.close()
    assert said[-1][1].startswith("blocked")  # 已經關了，close() 不再送 off


def test_live_reports_blocked(tmp_path):
    gate = FakeGate(GateResult(True), GateResult(False, "duckd unreachable"))
    src = make_source(tmp_path, FakeCapture(frames=[side_by_side(1, 1)] * 100), eyes_gate=gate, clock=FakeClock(step=0.3))
    summary = live_run(src, FakeDetector(), seconds=30, detect_hz=5, clock=FakeClock(), cpu_clock=lambda: 0.0, out=lambda s: None)
    assert summary["ok"] is False and "duckd unreachable" in summary["error"]


def test_no_gate_bypass_in_source():
    """不留除錯用的旁路：原始碼裡沒有關掉檢查的開關。"""
    root = Path(__file__).resolve().parents[1] / "duck_perception"
    for name in ("uvc.py", "live.py", "camera_check.py", "eyes_gate.py", "camera_service.py", "face_measure.py"):
        text = (root / name).read_text(encoding="utf-8").lower()
        for banned in ("no-eyes", "skip_gate", "skip-gate", "no_gate", "bypass=", "--force", "allow_without_eyes"):
            assert banned not in text, f"{name} 有 {banned}"


# ---- 偵測前縮小 ----

class _RecordingDetector:
    """假的偵測器：記下收到的影像大小，回一張固定位置的臉（以縮小後的座標）。"""

    def __init__(self, size):
        self.input_size = size
        self.seen = []

    def detect(self, img):
        self.seen.append(img.shape[1::-1])
        marks = ((70.0, 40.0), (90.0, 40.0), (80.0, 50.0), (72.0, 60.0), (88.0, 60.0))
        return [FaceDetection(80.0, 50.0, 20.0, 24.0, 0.9, marks)]


def test_downscaled_detector_maps_back_to_full_pixels():
    from duck_perception.face_detect import DownscaledDetector, detect_size

    assert detect_size((640, 360), 320) == (320, 180)
    assert detect_size((320, 240), 640) == (320, 240)  # 不放大
    inner = _RecordingDetector((320, 180))
    det = DownscaledDetector(inner, (640, 360))
    (d,) = det.detect(np.zeros((360, 640, 3), np.uint8))
    assert inner.seen == [(320, 180)]
    assert (d.u, d.v, d.width_px, d.height_px) == (160.0, 100.0, 40.0, 48.0)
    assert d.landmarks[0] == (140.0, 80.0) and eyes_above_mouth(d) is True
    with pytest.raises(ValueError):
        det.detect(np.zeros((240, 320, 3), np.uint8))


# ---- 檢查頻率與鏡頭的鎖（2026-12-24） ----


def test_eyes_checked_every_quarter_second_but_announced_once_a_second(tmp_path):
    t = [100.0]
    gate, said = FakeGate(), Announcements()
    cap = FakeCapture()
    cap.grab = lambda: True
    src = make_source(tmp_path, cap, eyes_gate=gate, announce=said, clock=lambda: t[0])
    for _ in range(80):  # 4 秒、每 0.05 秒一張
        t[0] += 0.05
        src.grab()
    assert 14 <= gate.calls <= 17  # 開之前 1 次，之後每 0.25 秒 1 次
    assert 4 <= len(said) <= 5 and all(ok for ok, _ in said)
    src.close()


def test_eyes_stopping_closes_camera_within_quarter_second(tmp_path):
    from duck_perception.eyes_gate import GateResult

    t = [100.0]
    cap = FakeCapture()
    src = make_source(tmp_path, cap, eyes_gate=FakeGate(GateResult(True), GateResult(False, "stale（假）")), clock=lambda: t[0])
    with pytest.raises(CameraBlocked):
        while t[0] < 101.0:
            t[0] += 0.05
            src.grab()
    assert t[0] <= 100.31 and cap.released


def test_only_one_source_at_a_time_and_close_releases(tmp_path):
    from duck_perception.camera_lock import ServiceLock
    from duck_perception.uvc import CameraBusy

    a = make_source(tmp_path, FakeCapture(), lock=ServiceLock())
    opened = []
    node = tmp_path / "video0"
    with pytest.raises(CameraBusy):
        UvcStereoSource(UvcDevice(node, "fake"), mode=SMALL_MODE, open_capture=lambda n, m: opened.append(1), eyes_gate=FakeGate(),
                        announce=Announcements(), lock=ServiceLock())
    assert opened == []  # 連裝置都沒有碰
    a.close()
    make_source(tmp_path, FakeCapture(), lock=ServiceLock()).close()


def test_failed_open_releases_lock(tmp_path):
    from duck_perception.camera_lock import ServiceLock

    def fail(n, m):
        raise CameraError("開不了（假）")

    node = tmp_path / "video0"
    node.write_text("")
    with pytest.raises(CameraError):
        UvcStereoSource(UvcDevice(node, "fake"), mode=SMALL_MODE, open_capture=fail, eyes_gate=FakeGate(), announce=Announcements())
    lock = ServiceLock()
    assert lock.acquire()
    lock.release()


# ---- 青色環沒在畫就關（2026-12-24） ----


def _ring_source(tmp_path, t, rings, **kw):
    """`rings(t)`：那個時間眼睛畫的環。"""
    class Gate:
        def check(self):
            return GateResult(True, "", 0.1, ring=rings(t[0] - 100.0))

    cap = FakeCapture()
    cap.grab = lambda: True
    said = kw.setdefault("announce", Announcements())
    return make_source(tmp_path, cap, eyes_gate=Gate(), clock=lambda: t[0], **kw), cap, said


def _grab_until_closed(src, t, limit):
    try:
        while t[0] - 100.0 < limit:
            t[0] += 0.05
            src.grab()
    except CameraBlocked as exc:
        return exc.kind, round(t[0] - 100.0, 2)
    return None, None


def test_duckd_without_ring_field_never_opens(tmp_path):
    old = _eyes()
    del old["eyes"]["ring"]
    g = judge(old)
    assert not g.ok and g.kind == "ring_not_shown"
    opened = []
    node = tmp_path / "video0"
    with pytest.raises(CameraBlocked) as e:
        UvcStereoSource(UvcDevice(node, "fake"), open_capture=lambda n, m: opened.append(1), eyes_gate=FakeGate(g), announce=Announcements())
    assert opened == [] and e.value.kind == "ring_not_shown"
    assert judge(None).kind == "eyes_down" and judge(_eyes()).ring == "standby"


def test_ring_never_cyan_closes_after_grace(tmp_path):
    t = [100.0]
    src, cap, said = _ring_source(tmp_path, t, lambda s: "standby")
    kind, at = _grab_until_closed(src, t, 10)
    assert kind == "ring_not_shown" and 2.95 <= at <= 3.3 and cap.released and not src.ring_confirmed
    assert said[-1] == (False, "blocked: ring is standby")


@pytest.mark.parametrize("cyan", ["camera_on", "camera_on+help"])
def test_ring_late_but_within_grace_stays_open(tmp_path, cyan):
    t = [100.0]
    src, _, _ = _ring_source(tmp_path, t, lambda s: cyan if s > 2.0 else "standby")
    assert _grab_until_closed(src, t, 1.5) == (None, None) and not src.ring_confirmed
    assert _grab_until_closed(src, t, 12) == (None, None) and src.ring_confirmed
    src.close()


def test_ring_lost_later_closes_within_a_second_or_so(tmp_path):
    t = [100.0]
    src, cap, _ = _ring_source(tmp_path, t, lambda s: "camera_on" if s < 5.0 or 5.6 < s < 8.0 else "conversation")
    kind, at = _grab_until_closed(src, t, 20)
    assert kind == "ring_not_shown" and 8.7 <= at <= 9.3 and cap.released  # 中間那次 0.6 秒的空檔不關


def test_kept_alive_keeps_announcing_and_closes_when_ring_is_gone(tmp_path):
    """等人按 Enter 時不取畫面：照樣查眼睛、回報「開著」。"""
    import time as real

    from duck_perception.uvc import kept_alive

    t = [100.0]
    ring = ["camera_on"]
    src, cap, said = _ring_source(tmp_path, t, lambda s: ring[0])

    def wait(seconds):
        for _ in range(round(seconds / 0.5)):
            t[0] += 0.5
            real.sleep(0.02)

    with kept_alive(src, every_s=0.002):
        wait(5)
    assert not cap.released and sum(1 for ok, _ in said if ok) >= 4
    with pytest.raises(CameraBlocked):
        with kept_alive(src, every_s=0.002):
            ring[0] = "standby"
            wait(3)
            assert cap.released  # 人還沒按 Enter，鏡頭就已經關了
    with kept_alive(object()):  # 合成來源沒有這個方法
        pass


def test_ring_test_tool(tmp_path):
    from duck_perception.camera_check import ring_test

    def run_with(rings):
        t = [100.0]
        told = []

        def open_source(announce):
            told.append(announce)
            src, _, _ = _ring_source(tmp_path, t, rings, announce=announce)
            grab = src.grab

            def step():
                t[0] += 0.05
                return grab()

            src.grab = step
            return src

        return ring_test(open_source, clock=lambda: t[0])

    good = run_with(lambda s: "standby")
    assert good["ok"] and 2.9 <= good["closed_after_s"] <= 3.4
    bad = run_with(lambda s: "camera_on")
    assert not bad["ok"] and bad["closed_after_s"] is None
