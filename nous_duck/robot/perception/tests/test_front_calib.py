"""前方障礙偵測的校正參數：格式、讀寫、幾何慣例、重映射。"""

import dataclasses
import json
import math

import numpy as np
import pytest

from duck_perception.front_calib import (
    RawStereo,
    cam_to_base_rotation,
    load_calib,
    pose_at_head,
    rectified_from_raw,
    rectify_maps,
    save_calib,
    validate_calib_dict,
)
from duck_perception.front_obstacles import FrontObstacleDetector, HeadReading
from duck_perception.synthetic_floor import FloorScene, nominal_mock_calib, render_pair

CALIB = nominal_mock_calib()


def test_roundtrip(tmp_path):
    p = tmp_path / "front_stereo_calib.json"
    save_calib(CALIB, p)
    c, err = load_calib(p)
    assert err is None and c == CALIB
    assert [x.name for x in tmp_path.iterdir()] == ["front_stereo_calib.json"]  # 沒有留下暫存檔
    d = json.loads(p.read_text(encoding="utf-8"))
    assert d["type"] == "front_stereo_calib" and d["v"] == 1 and d["mock"] is True


def test_missing_file(tmp_path):
    c, err = load_calib(tmp_path / "none.json")
    assert c is None and "not found" in err


def test_broken_json(tmp_path):
    p = tmp_path / "x.json"
    p.write_text("{", encoding="utf-8")
    c, err = load_calib(p)
    assert c is None and err


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(type="other"),
        lambda d: d.update(v=2),
        lambda d: d.update(eye_size=[640]),
        lambda d: d["rectified"].update(fx=-1.0),
        lambda d: d["rectified"].pop("baseline_m"),
        lambda d: d["camera_pose"].update(z_m=0.0),
        lambda d: d["camera_pose"].update(pitch_down_deg=float("nan")),
        lambda d: d.update(raw={"K1": [1.0] * 9}),
        lambda d: d.update(self_mask=[[0, 0, 1]]),
    ],
)
def test_validation_rejects(mutate):
    d = CALIB.to_dict()
    mutate(d)
    assert validate_calib_dict(d) is not None


def test_rotation_conventions():
    # 光軸往下 35°：光軸的機身方向是 (cos, 0, −sin)
    R = cam_to_base_rotation(35.0)
    assert R @ np.array([0, 0, 1.0]) == pytest.approx([math.cos(math.radians(35)), 0, -math.sin(math.radians(35))])
    # 鏡頭的右（+X）是機身的 −y
    assert R @ np.array([1.0, 0, 0]) == pytest.approx([0, -1, 0])
    # 往左轉（yaw +）光軸偏向 +y
    assert (cam_to_base_rotation(0.0, yaw_deg=10.0) @ np.array([0, 0, 1.0]))[1] > 0
    # roll 不改光軸
    z = np.array([0, 0, 1.0])
    assert cam_to_base_rotation(20.0, roll_deg=5.0) @ z == pytest.approx(cam_to_base_rotation(20.0) @ z)


def test_center_ray_hits_ground_where_geometry_says():
    det = FrontObstacleDetector(CALIB)
    g = det.geometry(CALIB.camera_pose)
    p = CALIB.camera_pose
    w, h = CALIB.eye_size
    expected = p.x_m + p.z_m / math.tan(math.radians(p.pitch_down_deg))
    assert g.ground_x[h // 2, w // 2] == pytest.approx(expected, abs=0.003)


def test_pose_at_head_sign():
    ref = CALIB.camera_pose.head_pitch_ref_deg
    assert pose_at_head(CALIB, ref - 3).pitch_down_deg == pytest.approx(CALIB.camera_pose.pitch_down_deg + 3)
    assert pose_at_head(CALIB, None) == CALIB.camera_pose


def _ideal_raw(f=502.3, cx=320.0, cy=180.0, B=0.052, dist=(0.0, 0.0, 0.0, 0.0, 0.0)):
    K = [f, 0, cx, 0, f, cy, 0, 0, 1]
    return RawStereo(K1=K, D1=list(dist), K2=K, D2=list(dist), R=[1, 0, 0, 0, 1, 0, 0, 0, 1], T=[-B, 0, 0])


def test_rectified_from_ideal_raw_matches():
    ri = rectified_from_raw((640, 360), _ideal_raw())
    assert ri.fx == pytest.approx(502.3, abs=0.5) and ri.baseline_m == pytest.approx(0.052, abs=1e-6)


def test_rectify_maps_identity_for_ideal_raw():
    raw = _ideal_raw()
    c = dataclasses.replace(CALIB, raw=raw, rectified=rectified_from_raw((640, 360), raw))
    (m1, _), _ = rectify_maps(c)
    u, v = np.meshgrid(np.arange(640), np.arange(360))
    assert np.abs(m1[..., 0] - u).max() <= 1 and np.abs(m1[..., 1] - v).max() <= 1


def test_rectify_maps_none_without_raw():
    assert rectify_maps(CALIB) is None


def test_mismatched_raw_is_no_calibration():
    c = dataclasses.replace(CALIB, raw=_ideal_raw(f=480.0))  # rectified 還是 502.3
    det = FrontObstacleDetector(c)
    left, right = render_pair(CALIB, FloorScene())
    r = det.detect(left, right, HeadReading(CALIB.camera_pose.head_pitch_ref_deg, at_pose=True))
    assert r.reason == "no_calibration"


def test_detector_with_identity_remap_still_works():
    raw = _ideal_raw(f=CALIB.rectified.fx)
    c = dataclasses.replace(CALIB, raw=raw, rectified=rectified_from_raw((640, 360), raw))
    det = FrontObstacleDetector(c)
    left, right = render_pair(CALIB, FloorScene())
    r = det.detect(left, right, HeadReading(CALIB.camera_pose.head_pitch_ref_deg, at_pose=True))
    assert r.valid and r.points == []
