"""標籤偵測（ADR-0037）：合成畫面（mock）。**這裡的距離與誤差不是實機的數字。**"""

from __future__ import annotations

import math

import numpy as np
import pytest

from duck_perception.front_calib import cam_to_base_rotation
from duck_perception.synthetic_floor import nominal_mock_calib
from duck_perception.synthetic_tag import TagScene, WallTag, render
from duck_perception.tag_detect import HeadAngles, TagDetector, camera_at_head

CALIB = nominal_mock_calib()
DET = TagDetector(CALIB)
UP = HeadAngles(5.0, 17.2, 0.0)  # 對話姿勢（名目）


def wall(d, view_deg=0.0, y=0.0, **kw):
    """離機身原點 d 公尺、斜 view_deg 的標籤；近的貼低一點，才在畫面裡。"""
    return WallTag(kw.pop("id", 3), d, y, z=min(0.9, 0.45 + 0.7 * d), yaw=math.pi - math.radians(view_deg), **kw)


def look(scene, head=UP, sizes=None, det=DET, true_head=None):
    img = render(CALIB, true_head or head, scene)
    return det.detect(det.prepare(img), head, sizes or {t.id: t.size_m for t in scene.tags})


def errors(t, tag):
    return math.hypot(t.x - tag.x, t.y - tag.y), abs((t.yaw - tag.yaw + math.pi) % (2 * math.pi) - math.pi)


def test_camera_pose_at_reference_is_the_calibration():
    R, pos = camera_at_head(CALIB, HeadAngles(0.0, CALIB.camera_pose.head_pitch_ref_deg, 0.0))
    assert np.allclose(R, cam_to_base_rotation(CALIB.camera_pose.pitch_down_deg))
    assert np.allclose(pos, [CALIB.camera_pose.x_m, CALIB.camera_pose.y_m, CALIB.camera_pose.z_m])


def test_raising_head_points_camera_up_and_moves_it_up_and_back():
    R, pos = camera_at_head(CALIB, UP)
    axis = R @ np.array([0.0, 0.0, 1.0])
    assert math.degrees(math.asin(axis[2])) == pytest.approx(25.2, abs=0.1)  # 和 ADR-0037 的 +25° 一致
    assert pos[2] - CALIB.camera_pose.z_m == pytest.approx(0.106, abs=0.002)
    assert pos[0] - CALIB.camera_pose.x_m == pytest.approx(-0.042, abs=0.002)


def test_turning_head_left_points_camera_left():
    R, _ = camera_at_head(CALIB, HeadAngles(0.0, 0.0, 30.0))
    assert (R @ np.array([0.0, 0.0, 1.0]))[1] == pytest.approx(math.cos(math.radians(3)) * 0.5, abs=0.01)


@pytest.mark.parametrize("d", [0.9, 1.5, 2.0, 2.5])
@pytest.mark.parametrize("view", [-45, 0, 30, 45])
def test_position_and_direction(d, view):
    tag = wall(d, view, y=0.1)
    for seed in range(3):
        got = look(TagScene([tag], seed=seed))
        assert [t.id for t in got] == [3]
        e_xy, e_yaw = errors(got[0], tag)
        assert e_xy < 0.04 and e_xy < 2 * got[0].sigma_xy
        assert e_yaw < max(math.radians(6), 2 * got[0].sigma_yaw)
        assert got[0].z == pytest.approx(tag.z, abs=0.04)


def test_blurred_tag_still_measured():
    tag = wall(1.5, 30)
    for kw in ({"blur_px": 1.2}, {"motion_px": 5}, {"brightness": 0.4}):
        got = look(TagScene([tag], **kw))
        assert len(got) == 1 and errors(got[0], tag)[0] < 0.05, kw


def test_upside_down_or_sideways_tag_faces_the_same_way():
    for spin in (90, 180, 270):
        tag = wall(1.5, 20, spin_deg=spin)
        e_xy, e_yaw = errors(look(TagScene([tag]))[0], tag)
        assert e_xy < 0.04 and e_yaw < math.radians(5)


def test_head_turned_sideways_is_taken_out():
    tag = wall(1.4, 0, y=0.5)
    e_xy, e_yaw = errors(look(TagScene([tag]), HeadAngles(5.0, 17.2, 15.0))[0], tag)
    assert e_xy < 0.04 and e_yaw < math.radians(6)


def test_covered_or_missing_tag_is_not_reported():
    assert look(TagScene([wall(1.5, covered=0.3)])) == []
    assert look(TagScene([]), sizes={3: 0.15}) == []


def test_only_requested_ids_are_reported():
    scene = TagScene([wall(1.6, y=0.25, id=3), wall(1.6, y=-0.25, id=8)])
    assert [t.id for t in look(scene, sizes={8: 0.15})] == [8]
    assert [t.id for t in look(scene)] == [3, 8]


def test_same_id_twice_is_not_trusted():
    assert look(TagScene([wall(1.6, y=0.25), wall(1.6, y=-0.25)])) == []


def test_small_tag_seen_straight_on_is_not_missed():
    """準的那種方法在標籤小、又正對時會漏（合成畫面 1/20），要由另一種補上，而且承認比較不準。"""
    tag = wall(1.6, size_m=0.10)
    got = [t for seed in range(10) for t in look(TagScene([tag], seed=seed))]
    assert len(got) >= 9
    assert all(errors(t, tag)[0] < 2 * t.sigma_xy for t in got)


def test_random_noise_never_looks_like_a_tag():
    rng = np.random.default_rng(0)
    for _ in range(30):
        assert DET.detect(rng.integers(0, 255, (360, 640), dtype=np.uint8), UP, {i: 0.15 for i in range(587)}) == []


def test_wrong_size_scales_distance():
    """邊長寫錯，距離就照比例錯：地圖的邊長要量黑框。"""
    tag = wall(1.5)
    assert look(TagScene([tag]), sizes={3: 0.30})[0].range_m == pytest.approx(2 * look(TagScene([tag]))[0].range_m, rel=0.02)


def test_two_direction_solutions_widen_sigma():
    """遠處正對時兩個解分不出來：可以錯，但 sigma_yaw 要蓋得住。"""
    seen = []
    for seed in range(15):
        tag = wall(3.0, 0)
        for t in look(TagScene([tag], seed=seed, blur_px=1.2)):
            seen.append((errors(t, tag)[1], t.sigma_yaw, t.ambiguous))
    assert len(seen) >= 5
    assert sum(e > 2 * s for e, s, _ in seen) <= 0.1 * len(seen)


def test_head_angle_error_is_inside_sigma():
    """讀回比實際低 2°（下垂）：前後會差約 2 cm，sigma_xy 要包得住。"""
    tag = wall(1.5)
    got = look(TagScene([tag]), UP, true_head=HeadAngles(5.0, 15.2, 0.0))[0]
    assert 0.005 < errors(got, tag)[0] < 2 * got.sigma_xy


def test_dark_picture_is_reported_dark():
    assert DET.too_dark(render(CALIB, UP, TagScene([wall(1.5)], brightness=0.05)))
    assert not DET.too_dark(render(CALIB, UP, TagScene([wall(1.5)])))
