"""ADR-0029 層 1：合成雙目 fixture（**mock**）跑整條前方障礙偵測。

只證明座標換算、地面去除、門檻、`reason`、輸出格式在合成畫面上對；**不證明真的鏡頭的準度**。
"""

import json
import math

import numpy as np
import pytest

from duck_perception.front_calib import pose_at_head
from duck_perception.front_obstacles import (
    REASONS,
    DetectorParams,
    FrontObstacleDetector,
    FrontObstacleResult,
    HeadReading,
    check_message,
    front_obstacles_message,
    invalid,
)
from duck_perception.synthetic_floor import FloorScene, SceneBox, nominal_mock_calib, render_pair

CALIB = nominal_mock_calib()
REF = CALIB.camera_pose.head_pitch_ref_deg
AT_POSE = HeadReading(pitch_deg=REF, yaw_deg=0.0, at_pose=True, owner="nav_look")


@pytest.fixture(scope="module")
def det():
    return FrontObstacleDetector(CALIB)


def run(det, scene, head=AT_POSE, pose=None):
    left, right = render_pair(CALIB, scene, pose=pose)
    return det.detect(left, right, head)


def box(x0, depth=0.3, half_w=0.15, height=0.2, y=0.0, **kw):
    return SceneBox(x0, x0 + depth, y - half_w, y + half_w, 0.0, height, **kw)


# ---- 淨空的地板 ----


@pytest.mark.parametrize("seed", [0, 1, 2, 3])
def test_clear_floor_reports_no_points(det, seed):
    r = run(det, FloorScene(seed=seed))
    assert r.valid and r.reason == "ok"
    assert r.points == []
    # 看過的範圍：35° 時地面從機身 x≈0.37 起（tools/front_stop_geometry.py：車頭前 0.26 m＋車頭 0.104）
    assert r.coverage["x_min"] == pytest.approx(0.37, abs=0.01)
    assert r.coverage["x_max"] > 1.2
    assert r.coverage["half_w"] == pytest.approx(0.16)


# ---- 箱子 ----


@pytest.mark.parametrize("x_front", [0.42, 0.6, 0.9, 1.2])
def test_box_nearest_point_within_2cm(det, x_front):
    r = run(det, FloorScene(boxes=[box(x_front)]))
    assert r.valid
    assert r.points, "box not detected"
    nearest = r.points[0][0]
    assert abs(nearest - x_front) < 0.02  # PR 1 驗收：x 誤差 < 2 cm
    # 凸起點都在箱子上；洞點（箱子旁邊被擋住、只有一眼看到的地面）可以在走廊外
    assert all(abs(y) <= 0.16 for (_, y), src in zip(r.points, r.point_src) if src == "bump")
    # 箱子後面被擋住：coverage 截在箱子
    assert r.coverage["x_max"] == pytest.approx(nearest, abs=1e-6)


def test_box_off_corridor_is_reported_but_does_not_cut_coverage(det):
    """偵測範圍放寬到 0.40 m（C 線繞路用）：走廊外的箱子照報，但停車走廊的 coverage 不被它截掉。"""
    r = run(det, FloorScene(boxes=[box(0.6, half_w=0.08, y=0.40)]))
    assert r.valid and r.points
    assert all(y > 0.16 for _, y in r.points)
    assert r.coverage["x_max"] > 1.2
    for x0, _, y_left in r.seen:
        if 0.6 <= x0 < 0.9:
            assert y_left <= 0.32  # 不越過箱子


def test_box_half_in_corridor_is_reported_on_its_side(det):
    r = run(det, FloorScene(boxes=[box(0.6, half_w=0.10, y=0.20)]))
    assert r.points
    assert all(0.09 <= y <= 0.40 for _, y in r.points)
    assert r.coverage["x_max"] < 0.61


def test_thin_post_detected_at_640(det):
    r = run(det, FloorScene(boxes=[SceneBox(0.5, 0.52, -0.01, 0.01, 0.0, 0.3, name="post")]))
    assert r.points
    assert abs(r.points[0][0] - 0.5) < 0.02
    assert abs(r.points[0][1]) < 0.03


@pytest.mark.parametrize("height", [0.01, 0.02])
def test_low_plate_below_threshold_not_reported(det, height):
    r = run(det, FloorScene(boxes=[box(0.5, height=height)]))
    assert r.valid and r.points == []


def test_point_cap_keeps_nearest(det):
    boxes = [SceneBox(x, x + 0.05, y - 0.02, y + 0.02, 0, 0.35) for x in (0.45, 0.6, 0.75, 0.9, 1.05, 1.2) for y in (-0.12, -0.04, 0.04, 0.12)]
    r = run(det, FloorScene(boxes=boxes))
    assert len(r.points) <= 64
    assert abs(r.points[0][0] - 0.45) < 0.02
    xs = [x for x, _ in r.points]
    assert xs == sorted(xs)


def test_points_are_spaced_by_cells(det):
    r = run(det, FloorScene(boxes=[box(0.6, half_w=0.15)]))
    ys = sorted(y for _, y in r.points)
    assert len(ys) >= 6  # 0.3 m 寬的箱子，4 cm 一格
    assert max(b - a for a, b in zip(ys, ys[1:])) <= 0.08


# ---- 看不清楚 ----


def test_white_wall_is_low_texture(det):
    r = run(det, FloorScene(boxes=[SceneBox(0.45, 0.5, -1, 1, 0, 1.0, textured=False, albedo=230)]))
    assert not r.valid and r.reason == "low_texture"
    assert r.points == [] and r.coverage is None


def test_plain_floor_is_low_texture(det):
    r = run(det, FloorScene(floor_textured=False))
    assert r.reason == "low_texture"


def test_dark_is_too_dark(det):
    r = run(det, FloorScene(brightness=0.03))
    assert r.reason == "too_dark"


def test_no_calibration():
    left, right = render_pair(CALIB, FloorScene())
    r = FrontObstacleDetector(None).detect(left, right, AT_POSE)
    assert r.reason == "no_calibration"


def test_image_size_mismatch_is_no_calibration(det):
    left = np.zeros((180, 320), np.uint8)
    assert det.detect(left, left, AT_POSE).reason == "no_calibration"


@pytest.mark.parametrize(
    "head",
    [None, HeadReading(None), HeadReading(REF, at_pose=False, owner="conversation", blocked="conversation"), HeadReading(REF + 5.0)],
)
def test_head_not_in_pose(det, head):
    left, right = render_pair(CALIB, FloorScene())
    assert det.detect(left, right, head).reason == "head_pose"


def test_head_within_tolerance_without_at_pose(det):
    left, right = render_pair(CALIB, FloorScene())
    assert det.detect(left, right, HeadReading(REF + 1.0)).valid


def test_overloaded_when_too_old(det):
    left, right = render_pair(CALIB, FloorScene())
    r = det.detect(left, right, AT_POSE, t_capture=100.0, now=100.5)
    assert r.reason == "overloaded"
    assert det.detect(left, right, AT_POSE, t_capture=100.0, now=100.1).valid


def test_invalid_helper_rejects_ok():
    with pytest.raises(ValueError):
        invalid("ok")
    assert invalid("camera_off").reason == "camera_off"


# ---- 低頭角度修正 ----


@pytest.mark.parametrize("extra_down", [2.0, 4.0])
def test_head_readback_corrects_pitch(det, extra_down):
    """頭比校正時多低 2～4°（A 線說重力可能讓讀回差這麼多）：照讀回修正就不會誤報。"""
    real = pose_at_head(CALIB, REF - extra_down)
    assert real.pitch_down_deg == pytest.approx(CALIB.camera_pose.pitch_down_deg + extra_down)
    left, right = render_pair(CALIB, FloorScene(seed=3), pose=real)
    r = det.detect(left, right, HeadReading(REF - extra_down, at_pose=True))
    assert r.valid and r.points == []


def test_ignoring_readback_causes_false_stops(det):
    """反過來證明讀回角度要準：實際多低 4° 卻照校正角度算，地板會被當成障礙（記在驗證紀錄）。"""
    real = pose_at_head(CALIB, REF - 4.0)
    left, right = render_pair(CALIB, FloorScene(seed=3), pose=real)
    r = det.detect(left, right, HeadReading(REF, at_pose=True))
    assert len(r.points) > 10


def test_self_mask_excluded():
    import dataclasses

    w, h = CALIB.eye_size
    masked = dataclasses.replace(CALIB, self_mask=[[0, h - 60, w, h]])
    d = FrontObstacleDetector(masked)
    r = run(d, FloorScene())
    assert r.valid and r.coverage["x_min"] > 0.39  # 最下面 60 列不算


# ---- 送出格式 ----


def test_message_format_ok(det):
    r = run(det, FloorScene(boxes=[box(0.6)]))
    m = front_obstacles_message(r, seq=7, t_capture=81234.5121, mock=True)
    assert check_message(m) is None
    assert m["mock"] is True and m["frame"] == "base" and m["reason"] == "ok"
    assert m["head"] == {"pitch_deg": round(REF, 1), "yaw_deg": 0.0, "at_pose": True, "owner": "nav_look", "blocked": None}
    assert len(json.dumps(m)) < 2048  # §8.1：每包 < 2 KB


def test_message_format_full_cap_under_2kb(det):
    boxes = [SceneBox(x, x + 0.05, y - 0.02, y + 0.02, 0, 0.35) for x in (0.45, 0.6, 0.75, 0.9, 1.05, 1.2) for y in (-0.12, -0.04, 0.04, 0.12)]
    m = front_obstacles_message(run(det, FloorScene(boxes=boxes)), 1, 1.0, True)
    assert check_message(m) is None
    assert len(json.dumps(m)) < 2048


def test_message_invalid_carries_reason_only(det):
    m = front_obstacles_message(run(det, FloorScene(brightness=0.03)), 8, 1.0, True)
    assert check_message(m) is None
    assert m["valid"] is False and m["reason"] == "too_dark" and m["points"] == [] and m["coverage"] is None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda m: m.update(reason="ok", valid=False),
        lambda m: m.update(points=[[0.5, 0.0], [0.4, 0.0]]),
        lambda m: m.update(points=[[0.5, 0.0]] * 65),
        lambda m: m.update(frame="cam"),
        lambda m: m.pop("mock"),
        lambda m: m.update(reason="blind"),
        lambda m: m.update(seq=-1),
    ],
)
def test_check_message_rejects(det, mutate):
    m = front_obstacles_message(run(det, FloorScene(boxes=[box(0.6)])), 1, 1.0, True)
    mutate(m)
    assert check_message(m) is not None


def test_reason_list_matches_adr():
    assert REASONS == ("ok", "camera_off", "no_calibration", "head_pose", "too_dark", "low_texture", "overloaded",
                       "privacy", "eyes_down", "ring_not_shown")


def test_params_defaults_match_adr():
    p = DetectorParams()
    assert (p.min_height_m, p.half_w_m, p.cell_m, p.max_points, p.num_disparities, p.max_age_s) == (0.04, 0.16, 0.04, 64, 80, 0.3)
    assert p.num_disparities % 16 == 0
    assert CALIB.rectified.fx * CALIB.rectified.baseline_m / p.num_disparities == pytest.approx(0.326, abs=0.002)
    assert math.isclose(CALIB.rectified.fx, 502.3, abs_tol=0.1)


# ---- 素色障礙：沒有視差的洞也要當成可能有東西（整合線 2026-12-20 指出的漏洞） ----


@pytest.mark.parametrize("frac", [0.25, 0.5, 0.75])
@pytest.mark.parametrize("height", [0.10, 0.30])
@pytest.mark.parametrize("x_front", [0.45, 0.7, 1.0])
def test_plain_box_on_textured_floor_is_reported(det, frac, height, x_front):
    """素色箱子（平均亮度和地板一樣，邊緣幾乎沒有視差）佔走廊 1/4～3/4 寬：一定要報，coverage 不能越過它。"""
    hw = 0.16 * frac
    r = run(det, FloorScene(boxes=[SceneBox(x_front, x_front + 0.3, -hw, hw, 0, height, textured=False, albedo=128)]))
    assert r.valid
    assert r.points, "plain box missed"
    # 洞的下緣會比箱子前緣近一點（偏保守）：報得比較近容許 3 cm，報得比較遠最多 2 cm
    assert -0.03 < r.points[0][0] - x_front < 0.02
    assert r.coverage["x_max"] <= x_front + 0.02


@pytest.mark.parametrize("x_front", [0.5, 0.8, 1.1])
def test_plain_post_4cm_is_reported(det, x_front):
    w = 0.04
    for seed in range(3):
        r = run(det, FloorScene(boxes=[SceneBox(x_front, x_front + w, -w / 2, w / 2, 0, 0.3, textured=False, albedo=128)], seed=seed))
        assert any(abs(px - x_front) < 0.05 and abs(py) < 0.05 for px, py in r.points)


def test_plain_flat_mat_stops_by_design(det):
    """素色地墊（3 mm）也會是洞，照「看不清楚時停」會停：這是故意的誤停，實機要量多常發生。"""
    r = run(det, FloorScene(boxes=[SceneBox(0.6, 0.9, -0.15, 0.15, 0, 0.003, textured=False, albedo=128)]))
    assert r.points and abs(r.points[0][0] - 0.6) < 0.02


def test_row_with_hole_is_not_seen(det):
    """一列裡有夠大的洞就不算看過：素色箱子只佔走廊 1/4 寬（每列大部分都看得到），coverage 仍截在箱子前。"""
    hw = 0.04
    r = run(det, FloorScene(boxes=[SceneBox(0.7, 1.0, -hw, hw, 0, 0.1, textured=False, albedo=128)]))
    assert r.coverage["x_max"] <= 0.72
    assert r.stats["hole_points"] > 0


# ---- seen（給繞路用的看過範圍）與 point_src（C 線 2026-12-20 定的格式） ----


def test_clear_floor_seen_widens_with_distance(det):
    r = run(det, FloorScene())
    xs = [row[0] for row in r.seen]
    assert xs == sorted(xs) and xs[0] < 0.4 and xs[-1] >= 1.3
    assert all(round(b - a, 3) == 0.05 for a, b in zip(xs, xs[1:]))  # 淨空時沒有缺口
    near, far = r.seen[0], r.seen[-1]
    assert -0.30 < near[1] < -0.20 and 0.20 < near[2] < 0.30  # 近處畫面只看得到約 0.24 m
    assert far[1] == -0.40 and far[2] == 0.40
    assert r.point_src == []


def test_seen_stops_before_box_and_its_shadow(det):
    r = run(det, FloorScene(boxes=[box(0.9)]))
    assert r.seen
    assert all(x0 + 0.05 <= 0.9 + 1e-9 for x0, _, _ in r.seen)


def test_seen_narrows_beside_side_box(det):
    r = run(det, FloorScene(boxes=[box(0.6, half_w=0.10, y=0.25)]))  # y 0.15～0.35
    rows = [row for row in r.seen if 0.6 <= row[0] < 0.9]
    assert rows
    assert all(y_left <= 0.15 for _, _, y_left in rows)
    assert all(y_right <= -0.30 for _, y_right, _ in rows)  # 右邊照樣看得到


def test_seen_cut_at_last_kept_point_when_truncated(det):
    boxes = [SceneBox(x, x + 0.05, y - 0.02, y + 0.02, 0, 0.35) for x in (0.45, 0.6, 0.75, 0.9, 1.05, 1.2) for y in (-0.12, -0.04, 0.04, 0.12)]
    r = run(det, FloorScene(boxes=boxes))
    assert r.stats["truncated"] and len(r.points) == 64
    assert all(x0 + 0.05 <= r.points[-1][0] for x0, _, _ in r.seen)  # 全在走廊裡：第一個被丟掉的點在最後保留點之後


def test_point_src_matches_points(det):
    r = run(det, FloorScene(boxes=[box(0.9), SceneBox(0.6, 0.9, -0.3, -0.2, 0, 0.1, textured=False, albedo=128)]))
    assert len(r.point_src) == len(r.points) and set(r.point_src) == {"bump", "hole"}
    assert [pt[0] for pt in r.points] == sorted(pt[0] for pt in r.points)
    plain = [pt for pt, src in zip(r.points, r.point_src) if src == "hole" and pt[1] < -0.15]
    assert plain and abs(min(x for x, _ in plain) - 0.6) < 0.03


def test_textured_box_front_is_bump(det):
    r = run(det, FloorScene(boxes=[box(0.9)]))
    assert r.point_src[0] == "bump"


def test_seen_and_src_in_message(det):
    r = run(det, FloorScene(boxes=[box(0.9)]))
    m = front_obstacles_message(r, 1, 1.0, True)
    assert check_message(m) is None
    assert m["seen"] == r.seen and m["point_src"] == r.point_src
    bad = front_obstacles_message(run(det, FloorScene(brightness=0.03)), 2, 1.0, True)
    assert bad["seen"] is None and bad["point_src"] == [] and check_message(bad) is None


def test_message_worst_case_size():
    """64 點、point_src 64 個、seen 滿 21 段：緊湊 JSON（送出時用 separators）仍 < 2.5 KB（§8.1）。"""
    res = FrontObstacleResult(
        True, "ok", [(1.234 + i * 0.001, -0.123) for i in range(64)], {"x_min": 0.372, "x_max": 1.234, "half_w": 0.16},
        HeadReading(-38.2, 0.1, True, "nav_look", None), {}, ["bump"] * 64, [[round(0.35 + 0.05 * i, 3), -0.395, 0.395] for i in range(21)],
    )
    m = front_obstacles_message(res, 123456, 81234.5121, False)
    assert check_message(m) is None
    assert len(json.dumps(m, separators=(",", ":"))) < 2560


def _ok_msg(det):
    return front_obstacles_message(run(det, FloorScene(boxes=[box(0.9)])), 1, 1.0, True)


def test_check_message_optional_fields_may_be_absent(det):
    m = _ok_msg(det)
    del m["seen"], m["point_src"]
    assert check_message(m) is None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda m: m.update(point_src=m["point_src"][:-1]),
        lambda m: m.update(point_src=["bump"] * (len(m["points"]) - 1) + ["edge"]),
        lambda m: m.update(seen=[[0.4, 0.01, 0.2]]),
        lambda m: m.update(seen=[[0.4, -0.2, -0.01]]),
        lambda m: m.update(seen=[[0.45, -0.2, 0.2], [0.4, -0.2, 0.2]]),
        lambda m: m.update(seen=[[0.4, -0.2]]),
        lambda m: m.update(seen="all"),
        lambda m: m.update(extra=1),
    ],
)
def test_check_message_rejects_bad_seen_and_src(det, mutate):
    m = _ok_msg(det)
    mutate(m)
    assert check_message(m) is not None


def test_check_message_invalid_needs_null_seen(det):
    m = front_obstacles_message(run(det, FloorScene(brightness=0.03)), 2, 1.0, True)
    m["seen"] = []
    assert check_message(m) is not None


# ---- 截斷時走廊裡的點優先（整合線 2026-12-20 指出：走廊外近處雜物會把走廊裡較遠的障礙擠掉） ----

_CLUTTER = [SceneBox(x, x + 0.03, s * y - 0.015, s * y + 0.015, 0, 0.3) for x in (0.42, 0.5, 0.58, 0.66, 0.74, 0.82) for y in (0.2, 0.26, 0.32, 0.38) for s in (1, -1)]


@pytest.mark.parametrize("textured", [True, False])
def test_corridor_obstacle_not_crowded_out_by_side_clutter(det, textured):
    """走廊外近處 48 根小柱子（點數遠超過 64）＋走廊正中 0.95 m 的箱子：箱子一定要報，coverage 截在它前面。"""
    r = run(det, FloorScene(boxes=_CLUTTER + [SceneBox(0.95, 1.25, -0.08, 0.08, 0, 0.2, textured=textured, albedo=128)]))
    assert r.valid and r.stats["truncated"] and len(r.points) == 64
    corridor = [pt for pt in r.points if abs(pt[1]) <= 0.16]
    assert corridor and abs(corridor[0][0] - 0.95) < 0.03
    assert r.coverage["x_max"] <= 0.96
    assert all(x0 + 0.05 <= 0.95 for x0, _, _ in r.seen)  # 箱子的位置不算看過
    assert [pt[0] for pt in r.points] == sorted(pt[0] for pt in r.points)
    assert len(r.point_src) == 64


def test_side_points_fill_remaining_slots_nearest_first(det):
    r = run(det, FloorScene(boxes=_CLUTTER + [SceneBox(0.95, 1.25, -0.08, 0.08, 0, 0.2)]))
    side = [pt[0] for pt in r.points if abs(pt[1]) > 0.16]
    assert side and min(side) < 0.45  # 剩下的名額給走廊外最近的
