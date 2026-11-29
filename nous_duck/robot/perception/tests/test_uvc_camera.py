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


def make_source(tmp_path, cap, **kw) -> UvcStereoSource:
    kw.setdefault("mirror", False)  # 大部分測試看原始切法；鏡像另外測
    node = tmp_path / "video0"
    node.write_text("")
    return UvcStereoSource(UvcDevice(node, "fake"), open_capture=lambda n, m: cap, **kw)


# ---- 找裝置 ----

def _fake_sysfs(tmp_path: Path, vid="1bcf", pid="2d4f") -> Path:
    usb = tmp_path / "usb" / "1-1.1"
    for idx, name in ((0, "video0"), (1, "video1")):
        intf = usb / f"1-1.1:1.{idx}"
        intf.mkdir(parents=True)
        v = tmp_path / "v4l" / name
        v.mkdir(parents=True)
        (v / "index").write_text(f"{idx}\n")
        (v / "name").write_text("DECXIN Camera: DECXIN Camera\n")
        (v / "device").symlink_to(intf)
    (usb / "idVendor").write_text(vid + "\n")
    (usb / "idProduct").write_text(pid + "\n")
    return tmp_path / "v4l"


def test_find_camera_picks_capture_node_not_metadata(tmp_path):
    d = find_camera(_fake_sysfs(tmp_path))
    assert d is not None and d.node == Path("/dev/video0") and "DECXIN" in d.name


def test_find_camera_none_when_other_device(tmp_path):
    assert find_camera(_fake_sysfs(tmp_path, pid="0000")) is None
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


def test_mirror_is_default_and_fixes_eye_order_and_direction(tmp_path):
    """2026-11-29 實機：鏡頭送出的整張影像是鏡像的。翻回來之後兩半對調、每一眼也左右轉正。"""
    img = side_by_side(10, 200)
    img[:, 300] = 255  # 原始左半靠右邊的一條線
    node = tmp_path / "video0"
    node.write_text("")
    src = UvcStereoSource(UvcDevice(node, "fake"), open_capture=lambda n, m: FakeCapture(frames=[img]))
    assert src.mirror is True and src.model.fx == pytest.approx(src.model.fy)  # 預設：翻回來、裁中間（crop）
    f = src.read()
    assert f.right.mean() < 50 and f.left.mean() > 150  # 原始左半變成右眼
    assert (f.right[:, 19] == 255).all()  # 那條線翻到右眼靠左邊（320−1−(300−0)＝19）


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
    assert parse_mode("640x240:yuyv:20") == DEFAULT_MODE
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
    src = make_source(tmp_path, FakeCapture(frames=frames), clock=FakeClock())
    det, sender, lines = FakeDetector(), FakeSender(), []
    clock = FakeClock()
    summary = run(src, det, seconds=5.0, detect_hz=5.0, sender=sender, clock=clock, cpu_clock=lambda: 0.0, out=lines.append)
    assert summary["ok"] and summary["upright"] == summary["detections"] > 0
    assert 4.0 <= summary["detect_hz"] <= 5.5  # 每秒 20 張只偵測約 5 張
    assert det.calls == summary["detections"] < summary["frames"]
    assert sender.targets and all(k == "face" and m is False for k, _, _, m in sender.targets)
    # 臉在左眼畫面 u=100（中心是 160 的左邊）→ 方位往左為正
    assert sender.targets[-1][1] > 0
    assert sender.status[0][1] is True and sender.status[-1][:2] == ("face", False) and sender.status[-1][3] == "camera off"
    rows = [json.loads(x) for x in lines if x.startswith("{")]
    assert rows and {"fps", "detect_ms", "yaw_deg", "cpu_pct"} <= set(rows[0])
    assert src._closed


def test_live_run_reports_camera_lost(tmp_path):
    src = make_source(tmp_path, FakeCapture(frames=[side_by_side(1, 1)] * 3 + [None] * 20), max_failures=3)
    sender = FakeSender()
    summary = run(src, FakeDetector(), seconds=30, detect_hz=5, sender=sender, clock=FakeClock(), cpu_clock=lambda: 0.0, out=lambda s: None)
    assert summary["ok"] is False and "讀不到" in summary["error"]
    assert sender.status[-1][1] is False and sender.status[-1][3].startswith("camera lost")


def test_live_run_has_a_time_cap(tmp_path):
    frames = [side_by_side(1, 1)] * 100000
    src = make_source(tmp_path, FakeCapture(frames=frames))
    clock = FakeClock(step=1.0)
    summary = run(src, FakeDetector(), seconds=10_000, detect_hz=1, clock=clock, cpu_clock=lambda: 0.0, out=lambda s: None)
    assert summary["seconds"] <= 605


def test_face_message_from_live_is_valid_protocol():
    from duck_perception.link import encode_target

    assert decode_target(encode_target("face", 0.1, -0.05, None, 0.8, 123, False))["kind"] == "face"
