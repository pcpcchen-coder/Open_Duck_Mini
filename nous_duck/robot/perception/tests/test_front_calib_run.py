"""互動式雙目校正（ADR-0029 §7.1）：合成棋盤格（mock）＋假 duckd＋假鏡頭。沒有真的鏡頭。"""

from __future__ import annotations

import builtins
import io
from pathlib import Path

import numpy as np
import pytest

from duck_perception.camera import Frame
from duck_perception.front_calib import load_calib
from duck_perception.front_calib_run import CalibAbort, CalibRun, RunConfig, check_head, where_hint
from duck_perception.front_obstacles import FrontObstacleDetector
from duck_perception.synthetic_board import TrueStereo, calibration_poses, ground_board_pose, render_board, render_stereo_board
from duck_perception.synthetic_floor import FloorScene, SceneBox, nominal_mock_calib, render_pair

TRUTH = TrueStereo.nominal()
GROUND = [(0.55, 0.15), (0.70, 0.05), (0.60, 0.25)]
HEAD_SUM = -38.0
FLOOR_CALIB = nominal_mock_calib()


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class FakeDuckd:
    """假的 duckd：收到 head-look 後頭在 `lower_calls` 次 status 之後到位。"""

    def __init__(self, blocked=None, lower_calls=3, accept=True, pitch=(0.0, HEAD_SUM)):
        self.blocked, self.lower_calls, self.accept, self.pitch = blocked, lower_calls, accept, pitch
        self.requested = False
        self.status_calls = 0
        self.log: list[dict] = []

    def __call__(self, payload):
        self.log.append(payload)
        if payload["cmd"] == "head-look":
            if not self.accept:
                return {"ok": False, "error": "source 只能是 mission"}
            assert "targets_deg" not in payload and payload.get("source") == "mission"  # 不送角度
            self.requested = not payload.get("release", False)
            return {"ok": True}
        assert payload["cmd"] == "status"
        self.status_calls += 1
        at = self.requested and self.status_calls > self.lower_calls and self.blocked is None
        neck, head = self.pitch
        return {"ok": True, "head": {"owner": "nav_look",
                                     "actual_deg": {"neck_pitch": neck, "head_pitch": head, "head_yaw": 0.0, "head_roll": 0.0},
                                     "look": {"requested": self.requested, "at_pose": at, "blocked": self.blocked}}}


class ScriptedSource:
    """合成畫面的鏡頭（mock）：依目前的段落出畫面，每個姿勢連出 `hold` 幀。"""

    mock = True

    class mode:
        eye_size = (640, 360)

    def __init__(self, clock, hold=16, dark_eye="left"):
        self.clock, self.hold, self.dark_eye = clock, hold, dark_eye
        self.phase = "stereo"
        self.frames: list[tuple[np.ndarray, np.ndarray]] = []
        self.closed = False
        self.seq = 0
        stereo = [render_stereo_board(TRUTH, Rb, tb, seed=i) for i, (Rb, tb) in enumerate(calibration_poses(TRUTH, 26, seed=0))]
        self.scripts = {"stereo": stereo}
        g = []
        for k, (fx, fy) in enumerate(GROUND):
            Rb, tb = ground_board_pose(35.0, 0.36, 0.11, fx, fy)
            img = render_board(TRUTH.K1, Rb, tb, TRUTH.eye_size, seed=50 + k)
            g.append((img, img))
        self.scripts["ground"] = g
        self.floor_scene = FloorScene()
        self._i = 0

    def set_phase(self, phase):
        self.phase, self._i = phase, 0

    def read(self):
        assert not self.closed
        self.clock.t += 0.05
        self.seq += 1
        if self.phase in ("mask", "open", "covered"):
            left, right = render_pair(FLOOR_CALIB, self.floor_scene)
            if self.phase == "covered":  # 手遮住一顆鏡頭（mock）
                if self.dark_eye == "left":
                    left = (left * 0.1).astype(left.dtype)
                else:
                    right = (right * 0.1).astype(right.dtype)
        else:
            seq = self.scripts[self.phase]
            k = min(self._i // self.hold, len(seq) - 1)
            self._i += 1
            left, right = seq[k]
        return Frame(seq=self.seq, t_capture=self.clock.t, left=left, right=right, mock=True)

    def close(self):
        self.closed = True


def make_run(duckd=None, cfg=None, floor_scene=None, dark_eye="left"):
    clock = Clock()
    src = ScriptedSource(clock, dark_eye=dark_eye)
    if floor_scene is not None:
        src.floor_scene = floor_scene
    said: list[str] = []
    phases = iter(["open", "covered", "stereo", "ground", "mask"])

    def wait_enter(text):
        said.append("[enter] " + text)
        src.set_phase(next(phases))

    def sleep(dt):
        clock.t += dt

    run = CalibRun(
        open_source=lambda: src, duckd=duckd or FakeDuckd(), say=said.append, wait_enter=wait_enter,
        cfg=cfg or RunConfig(stereo_min_views=20, mask_seconds=1.0), clock=clock, sleep=sleep,
        make_detector=lambda calib: FrontObstacleDetector(FLOOR_CALIB),  # 合成地板是名目幾何畫的（mock）
    )
    return run, src, said


@pytest.fixture(scope="module")
def full_run(tmp_path_factory):
    out = tmp_path_factory.mktemp("calib") / "front_stereo_calib.json"
    duckd = FakeDuckd()
    run, src, said = make_run(duckd)
    run.run(out)
    return out, run, src, said, duckd


def test_full_run_writes_valid_params(full_run):
    out, run, src, said, duckd = full_run
    calib, err = load_calib(out)
    assert err is None and calib is not None
    assert calib.mock is True and "front_calib_run" in calib.source
    assert np.linalg.norm(calib.raw.T) == pytest.approx(0.052, abs=0.001)
    assert calib.camera_pose.z_m == pytest.approx(0.36, abs=0.005)
    assert calib.camera_pose.pitch_down_deg == pytest.approx(35.0, abs=0.3)
    assert calib.camera_pose.head_pitch_ref_deg == pytest.approx(HEAD_SUM)
    assert run.report["stereo_views"] >= 20 and run.report["rms_px"] < 0.5
    assert run.report["ground"]["x_source"] == "nominal"
    assert run.report["self_mask"] == [] and calib.self_mask == []  # 淨空地板：沒有自己入鏡
    assert src.closed
    assert duckd.log[-1] == {"cmd": "head-look", "source": "mission", "release": True}  # 結束一定放開
    assert [p.name for p in out.parent.iterdir()] == [out.name]  # 沒有暫存檔或其他檔


def test_head_ref_is_neck_plus_head(tmp_path):
    run, _, _ = make_run(FakeDuckd(pitch=(1.0, -39.0)))
    run.run(tmp_path / "c.json")
    assert run.report["head_pitch_ref_deg"] == pytest.approx(-38.0)


def test_hints_speak_from_the_holders_side(full_run):
    _, _, _, said, _ = full_run
    lines = [s for s in said if s.startswith("#")]
    assert lines and all(len(s) <= 24 for s in lines)  # 每收到一個只印一行短的
    assert where_hint([[0, 1, 1, 1], [1, 1, 1, 1], [1, 1, 1, 1]]) == "你的右手邊、高一點或遠一點"  # 畫面左上＝鴨子的左邊＝人的右手邊
    assert where_hint([[1, 1, 1, 1], [1, 1, 1, 1], [1, 1, 1, 0]]) == "你的左手邊、低一點或近一點"


def test_countdown_beeps_last_three_seconds():
    from duck_perception.front_calib_run import countdown

    slept, beeps = [], []
    countdown(8.0, lambda: beeps.append(sum(slept)), slept.append)
    assert sum(slept) == pytest.approx(8.0) and beeps == [5.0, 6.0, 7.0]


def test_camera_busy_at_open_aborts_with_hint(tmp_path):
    """送出服務先搶到鏡頭：照實報錯、不寫檔、頭放開。"""
    from duck_perception.uvc import CameraError

    duckd = FakeDuckd()
    run, _, _ = make_run(duckd)

    def busy():
        raise CameraError("開不了 /dev/video0（被別的程式占用、沒有 video 群組權限，或鏡頭沒接好）")

    run.open_source = busy
    with pytest.raises(CalibAbort, match="別的程式"):
        run.run(tmp_path / "c.json")
    assert list(tmp_path.iterdir()) == []
    assert duckd.log[-1] == {"cmd": "head-look", "source": "mission", "release": True}


@pytest.mark.parametrize("blocked", ["parked", "relaxed", "rest", "estop"])
def test_head_not_powered_stops_without_taking_over(tmp_path, blocked):
    duckd = FakeDuckd(blocked=blocked)
    run, src, _ = make_run(duckd)
    with pytest.raises(CalibAbort, match="A 線"):
        run.run(tmp_path / "c.json")
    assert not (tmp_path / "c.json").exists()
    sent = {p["cmd"] for p in duckd.log}
    assert sent <= {"head-look", "status"}  # 只送看路請求，不叫醒、不送角度
    assert src.seq == 0  # 頭沒到位就不開鏡頭


def test_head_never_arrives_times_out(tmp_path):
    run, _, _ = make_run(FakeDuckd(lower_calls=10**9), cfg=RunConfig(head_wait_s=2.0))
    with pytest.raises(CalibAbort, match="頭還沒到看路姿勢"):
        run.run(tmp_path / "c.json")
    assert not (tmp_path / "c.json").exists()


def test_duckd_refuses_head_look(tmp_path):
    run, _, _ = make_run(FakeDuckd(accept=False))
    with pytest.raises(CalibAbort, match="不接受看路請求"):
        run.run(tmp_path / "c.json")


def test_check_head_states():
    assert check_head(None).hard
    assert not check_head({"ok": True, "head": {"look": {"requested": True, "blocked": "conversation"}}}).hard
    ok = check_head({"ok": True, "head": {"actual_deg": {"neck_pitch": 0.5, "head_pitch": -38.0}, "look": {"requested": True, "at_pose": True, "blocked": None}}})
    assert ok.ok and ok.pitch_sum_deg == pytest.approx(-37.5)


def test_self_mask_found_when_body_in_view(tmp_path):
    """車身前緣低低地入鏡（mock：0.30～0.38 m、高 8 cm 的一塊）→ 只框畫面下緣一條，上面照常偵測。"""
    body = SceneBox(0.30, 0.38, -0.20, 0.20, 0.0, 0.08, name="own tracks (mock)")
    run, _, _ = make_run(floor_scene=FloorScene(boxes=[body]))
    run.run(tmp_path / "c.json")
    mask = run.report["self_mask"]
    assert len(mask) == 1 and mask[0][0] == 0 and mask[0][2] == 640 and mask[0][3] == 360
    assert 240 < mask[0][1] < 330  # 2026-12-21 跑出來是 276


def test_no_image_written_anywhere(tmp_path, monkeypatch):
    """整個流程只寫參數 JSON（和 PR 2 同樣的檢查）。"""
    import cv2

    real_open = builtins.open
    writes: list[str] = []

    def guard_open(file, mode="r", *a, **k):
        if any(c in mode for c in "wax+"):
            writes.append(str(file))
        return real_open(file, mode, *a, **k)

    def forbid(*a, **k):
        raise AssertionError("image write attempted")

    monkeypatch.setattr(builtins, "open", guard_open)
    monkeypatch.setattr(io, "open", guard_open)
    for name in ("imwrite", "imencode", "VideoWriter"):
        monkeypatch.setattr(cv2, name, forbid)
    monkeypatch.setattr(np, "save", forbid)
    monkeypatch.setattr(np, "savez", forbid)
    out = tmp_path / "front_stereo_calib.json"
    run, _, _ = make_run()
    run.run(out)
    assert all(Path(w).name in (out.name, out.name + ".tmp") for w in writes)


def test_abort_mid_way_writes_nothing(tmp_path):
    run, src, _ = make_run(cfg=RunConfig(stereo_min_views=20, max_rms_px=1e-6, mask_seconds=1.0))  # 誤差門檻故意設不可能
    with pytest.raises(CalibAbort, match="重投影誤差"):
        run.run(tmp_path / "c.json")
    assert list(tmp_path.iterdir()) == [] and src.closed


def test_camera_lost_mid_way_aborts(tmp_path):
    from duck_perception.uvc import CameraLost

    run, src, _ = make_run()
    real_read = src.read

    def flaky():
        if src.seq > 40:
            raise CameraLost("連續 10 次讀不到畫面（mock）")
        return real_read()

    src.read = flaky
    with pytest.raises(CalibAbort, match="鏡頭：連續"):
        run.run(tmp_path / "c.json")
    assert list(tmp_path.iterdir()) == [] and src.closed


# ---- 鏡像：鏡頭原始畫面是整張鏡像的，UvcStereoSource 預設 mirror=True 還原 ----


def _raw_mirrored(left: np.ndarray, right: np.ndarray) -> np.ndarray:
    """模擬這支鏡頭送出的原始併排畫面：鴨子的左眼在左半邊、再整張左右鏡像（2026-11-29 實機量到的樣子）。"""
    import cv2

    side = np.hstack([cv2.cvtColor(left, cv2.COLOR_GRAY2BGR), cv2.cvtColor(right, cv2.COLOR_GRAY2BGR)])
    return np.ascontiguousarray(side[:, ::-1])


def _uvc(tmp_path, frames, mirror):
    from test_uvc_camera import Announcements, FakeCapture, FakeGate

    from duck_perception.uvc import StereoMode, UvcDevice, UvcStereoSource

    node = tmp_path / "video0"
    node.write_text("")
    cap = FakeCapture(width=1280, height=360, frames=frames)
    return UvcStereoSource(UvcDevice(node, "fake"), mode=StereoMode(1280, 360, "YUYV", 20), open_capture=lambda n, m: cap,
                           mirror=mirror, eyes_gate=FakeGate(), announce=Announcements())


def test_default_mirror_restores_left_eye(tmp_path):
    import cv2

    Rb, tb = calibration_poses(TRUTH, 1)[0]
    left, right = render_stereo_board(TRUTH, Rb, tb)
    src = _uvc(tmp_path, [_raw_mirrored(left, right)], mirror=True)
    f = src.read()
    assert np.array_equal(cv2.cvtColor(f.left, cv2.COLOR_BGR2GRAY), left)
    assert np.array_equal(cv2.cvtColor(f.right, cv2.COLOR_BGR2GRAY), right)


def test_calibration_through_uvc_needs_mirror_restored(tmp_path):
    from duck_perception.front_calibrate import CalibSession

    poses = calibration_poses(TRUTH, 14, seed=2)
    pairs = [render_stereo_board(TRUTH, Rb, tb, seed=i) for i, (Rb, tb) in enumerate(poses)]
    for mirror in (True, False):
        src = _uvc(tmp_path, [_raw_mirrored(l, r) for l, r in pairs], mirror=mirror)
        s = CalibSession((640, 360))
        for _ in pairs:
            f = src.read()
            s.add_stereo_view(f.left[:, :, 0], f.right[:, :, 0])
        src.close()
        r = s.calibrate_stereo()
        # 沒還原（兩眼對調、各自左右相反）＝鏡中的世界，校正**照樣成功**、基線也對：光看校正數字分不出來，
        # 所以校正程式要先做遮左鏡頭檢查（下一個測試）
        assert np.linalg.norm(r.raw.T) == pytest.approx(0.052, abs=0.001)


def test_cover_left_eye_check_passes_when_left_is_left(full_run):
    _, run, _, _, _ = full_run
    rep = run.report["cover_left_check"]
    assert rep["left_ratio"] < 0.6 and rep["right_ratio"] > 0.8


def test_cover_left_eye_check_catches_swapped_or_mirrored(tmp_path):
    run, src, _ = make_run(dark_eye="right")  # 遮的是鴨子的左鏡頭，暗的卻是程式的右眼
    with pytest.raises(CalibAbort, match="左右放反或鏡像沒還原"):
        run.run(tmp_path / "c.json")
    assert not (tmp_path / "c.json").exists() and src.closed


def test_cover_check_through_uvc_without_mirror_restore(tmp_path):
    """真的取幀路徑：原始畫面整張鏡像、遮鴨子左鏡頭。mirror=True 時程式的左眼變暗；mirror=False 時暗的是右眼。"""
    import cv2

    from duck_perception.synthetic_floor import render_pair as rp

    left, right = rp(FLOOR_CALIB, FloorScene())
    dark_left = (left * 0.1).astype(left.dtype)
    for mirror, expect_left_dark in ((True, True), (False, False)):
        src = _uvc(tmp_path, [_raw_mirrored(dark_left, right)], mirror=mirror)
        f = src.read()
        src.close()
        lm, rm = cv2.cvtColor(f.left, cv2.COLOR_BGR2GRAY).mean(), cv2.cvtColor(f.right, cv2.COLOR_BGR2GRAY).mean()
        assert bool(lm < rm) is expect_left_dark


def test_hangup_mid_way_releases_head_and_writes_nothing(tmp_path):
    """ssh 斷線：main 把 SIGHUP 變成一個 BaseException 丟進流程；收尾照樣關鏡頭、送 release、不寫檔。"""

    class Hangup(BaseException):
        pass

    duckd = FakeDuckd()
    run, src, _ = make_run(duckd)
    calls = []
    real_wait = run.wait_enter

    def wait(text):
        calls.append(text)
        if len(calls) == 3:  # 擺姿勢之前斷線
            raise Hangup("SIGHUP")
        real_wait(text)

    run.wait_enter = wait
    with pytest.raises(Hangup):
        run.run(tmp_path / "c.json")
    assert src.closed and list(tmp_path.iterdir()) == []
    assert duckd.log[-1] == {"cmd": "head-look", "source": "mission", "release": True}
