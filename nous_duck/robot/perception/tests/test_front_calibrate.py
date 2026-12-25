"""ADR-0029 PR 2：雙目校正流程在合成棋盤格（**mock**）上校出已知參數，而且整個流程不寫任何影像檔。"""

import builtins
import io
import math
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from duck_perception.front_calib import load_calib, rectify_maps, save_calib, validate_calib_dict
from duck_perception.front_calibrate import (
    CalibSession,
    board_points,
    build_calib,
    find_corners,
    self_mask_from_bumps,
)
from duck_perception.synthetic_board import (
    TrueStereo,
    calibration_poses,
    ground_board_pose,
    render_board,
    render_stereo_board,
)

ROOT = Path(__file__).resolve().parents[1]
GROUND = [(0.55, 0.15), (0.70, 0.05), (0.60, 0.25)]  # 第一個內角點的機身 (x, y)


def collect(truth, n=24, seed=0):
    s = CalibSession(truth.eye_size)
    for i, (Rb, tb) in enumerate(calibration_poses(truth, n, seed=seed)):
        left, right = render_stereo_board(truth, Rb, tb, seed=i)
        s.add_stereo_view(left, right)
    return s


@pytest.fixture(scope="module")
def toe_in():
    truth = TrueStereo.nominal()
    s = collect(truth)
    return truth, s, s.calibrate_stereo()


@pytest.fixture(scope="module")
def parallel():
    truth = TrueStereo.nominal(toe_in_deg=0.0, cy_offset=0.0)
    truth = TrueStereo(truth.K1, truth.K1.copy(), np.eye(3), np.array([-0.052, 0.0, 0.0]))
    s = collect(truth, seed=1)
    return truth, s, s.calibrate_stereo()


def test_corners_found_and_ordered():
    truth = TrueStereo.nominal()
    Rb, tb = calibration_poses(truth, 1)[0]
    left, _ = render_stereo_board(truth, Rb, tb)
    c = find_corners(left)
    assert c is not None and c.shape == (54, 2)
    # 和真值投影比對（順序與位置）
    P = board_points() @ Rb.T + tb
    uv = (P / P[:, 2:3]) @ truth.K1.T
    assert np.max(np.linalg.norm(c - uv[:, :2], axis=1)) < 0.3


def test_blank_image_has_no_corners():
    assert find_corners(np.full((360, 640), 128, np.uint8)) is None


def test_stereo_recovers_baseline_and_intrinsics(toe_in):
    truth, s, r = toe_in
    assert r.used >= 20
    B_true = float(np.linalg.norm(truth.T))
    assert abs(float(np.linalg.norm(r.raw.T)) - B_true) < 0.001  # PR 2 驗收：基線誤差 < 1 mm
    assert r.rms_px < 0.3  # PR 2 驗收：重投影 < 0.3 px
    assert r.raw.K1[0] == pytest.approx(truth.K1[0, 0], rel=0.005)
    assert r.raw.K2[0] == pytest.approx(truth.K2[0, 0], rel=0.005)
    Rm = np.array(r.raw.R).reshape(3, 3)
    ang = math.degrees(math.acos(max(-1.0, min(1.0, (np.trace(Rm.T @ truth.R) - 1) / 2))))
    assert ang < 0.1


def test_coverage_and_hints(toe_in):
    _, s, _ = toe_in
    cov = s.coverage()
    assert cov["views"] == len(s.left) and cov["missed"] == 0
    assert all(all(n > 0 for n in row) for row in cov["grid"])
    assert s.next_hint() == "夠了"
    empty = CalibSession((640, 360))
    assert empty.next_hint().startswith("往畫面")


def test_too_few_views():
    with pytest.raises(ValueError):
        CalibSession((640, 360)).calibrate_stereo()


def test_swapped_eyes_rejected():
    truth = TrueStereo.nominal()
    s = CalibSession(truth.eye_size)
    for i, (Rb, tb) in enumerate(calibration_poses(truth, 14, seed=2)):
        left, right = render_stereo_board(truth, Rb, tb, seed=i)
        s.add_stereo_view(right, left)  # 兩眼放反（例如多設了 swap_eyes）
    with pytest.raises(ValueError, match="swapped"):
        s.calibrate_stereo()


def test_ground_pose_recovers_height_pitch_and_x(parallel):
    truth, s, r = parallel
    for k, (fx, fy) in enumerate(GROUND):
        Rb, tb = ground_board_pose(35.0, 0.36, 0.11, fx, fy)
        assert s.add_ground_view(render_board(truth.K1, Rb, tb, truth.eye_size, seed=50 + k))
    pose, rep = s.ground_pose(r.raw, -38.0, nominal_x_m=0.0, nominal_y_m=0.026, known_first_corner_x_m=[g[0] for g in GROUND])
    assert pose.z_m == pytest.approx(0.36, abs=0.003)
    assert pose.pitch_down_deg == pytest.approx(35.0, abs=0.2)
    assert pose.roll_deg == pytest.approx(0.0, abs=0.2)
    assert pose.x_m == pytest.approx(0.11, abs=0.005)
    assert rep["x_source"] == "measured" and rep["plane_rms_m"] < 0.002
    pose2, rep2 = s.ground_pose(r.raw, -38.0, nominal_x_m=0.11, nominal_y_m=0.026)
    assert pose2.x_m == 0.11 and rep2["x_source"] == "nominal"


def test_build_calib_is_valid_and_usable(parallel, tmp_path):
    truth, s, r = parallel
    if not s.ground:
        for k, (fx, fy) in enumerate(GROUND):
            Rb, tb = ground_board_pose(35.0, 0.36, 0.11, fx, fy)
            s.add_ground_view(render_board(truth.K1, Rb, tb, truth.eye_size, seed=50 + k))
    pose, _ = s.ground_pose(r.raw, -38.0, 0.11, 0.026)
    c = build_calib(s, r, pose, mock=True, source="synthetic checkerboard (mock)")
    assert validate_calib_dict(c.to_dict()) is None
    assert rectify_maps(c) is not None
    p = tmp_path / "calib.json"
    save_calib(c, p)
    assert load_calib(p)[0] == c


def test_self_mask_from_bumps():
    h, w = 360, 640
    frames = []
    for i in range(10):
        m = np.zeros((h, w), bool)
        m[330:, :] = True  # 每幀都凸起的底部（車身）
        m[100 + i * 5 : 110 + i * 5, 300:320] = True  # 偶爾出現的雜訊
        frames.append(m)
    assert self_mask_from_bumps(frames) == [[0, 330, w, h]]
    assert self_mask_from_bumps([np.zeros((h, w), bool)] * 5) == []
    assert self_mask_from_bumps([]) == []


def test_whole_flow_writes_no_images(monkeypatch, tmp_path):
    """攔截所有檔案寫入：整個校正流程只寫最後那份參數 JSON（與它的暫存檔）。"""
    import cv2

    target = tmp_path / "front_stereo_calib.json"
    allowed = {str(target), str(target) + ".tmp"}
    writes = []
    real_open = io.open

    def guarded_open(file, mode="r", *a, **kw):
        if any(ch in mode for ch in "wax+"):
            writes.append(str(file))
            assert str(file) in allowed, f"unexpected write: {file}"
        return real_open(file, mode, *a, **kw)

    def banned(*a, **kw):
        raise AssertionError("image write attempted")

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(io, "open", guarded_open)
    for name in ("imwrite", "imencode", "VideoWriter"):
        monkeypatch.setattr(cv2, name, banned)
    monkeypatch.setattr(np, "save", banned)
    monkeypatch.setattr(np, "savez", banned)

    truth = TrueStereo(TrueStereo.nominal().K1, TrueStereo.nominal().K1.copy(), np.eye(3), np.array([-0.052, 0.0, 0.0]))
    s = collect(truth, n=14, seed=3)
    r = s.calibrate_stereo()
    for k, (fx, fy) in enumerate(GROUND):
        Rb, tb = ground_board_pose(35.0, 0.36, 0.11, fx, fy)
        s.add_ground_view(render_board(truth.K1, Rb, tb, truth.eye_size, seed=60 + k))
    pose, _ = s.ground_pose(r.raw, -38.0, 0.11, 0.026)
    save_calib(build_calib(s, r, pose, mock=True), target)
    assert writes and set(writes) <= allowed
    assert [p.name for p in tmp_path.iterdir()] == ["front_stereo_calib.json"]


def test_session_holds_no_images(toe_in):
    _, s, _ = toe_in
    for arr in s.left + s.right + s.ground:
        assert arr.shape == (54, 2)  # 只有角點座標


def test_board_svg_tool(tmp_path):
    out = tmp_path / "board.svg"
    subprocess.run([sys.executable, str(ROOT / "tools" / "front_calib_board.py"), "-o", str(out)], check=True)
    svg = out.read_text(encoding="utf-8")
    assert 'width="297mm"' in svg and 'height="210mm"' in svg
    assert svg.count("<rect") == 1 + 35  # 白底 1＋10×7 格裡的黑格 35
    assert "25 mm" in svg
