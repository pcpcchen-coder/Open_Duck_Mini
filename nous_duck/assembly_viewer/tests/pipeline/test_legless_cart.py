"""舵機控制台拆腿履帶版的 3D 資料（viewer_pipeline/legless_cart.py）。"""
import numpy as np
import pytest

from viewer_pipeline.legless_cart import belt_triangles, build


@pytest.fixture(scope="module")
def cart(repo_root, scene):
    return build(repo_root, scene)


def test_hip_roll_aligned(cart):
    data, _ = cart
    for side in ("left", "right"):
        assert data["check"][side]["anchor_err_mm"] < 0.1
        assert data["check"][side]["axis_abs_cos"] == pytest.approx(1.0)


def test_cut_bodies_are_lower_legs_only(cart, scene):
    data, _ = cart
    cut = set(data["cut_bodies"])
    assert {"left_roll_to_pitch_assembly", "right_roll_to_pitch_assembly"} <= cut
    # 舵機外殼掛在哪個 body（scene.json 的 servos）：拆掉的只有髖 pitch、膝、踝
    removed_ids = sorted(s["id"] for s in scene["servos"] if s["body"] in cut)
    assert removed_ids == [12, 13, 14, 22, 23, 24]  # 髖 yaw／roll 和頭頸都留著


def test_parts_and_marking(cart):
    data, blob = cart
    assert "設計 v0" in data["status"] and "示意" in data["status"]
    ids = {p["id"] for p in data["parts"]}
    for key in ("chassis", "saddle_legless", "hip_bracket#1", "hip_bracket#2", "servo_pod_left", "servo_pod_right",
                "drive_sprocket#1", "idler_sprocket#2", "track_belt#1", "track_belt#2", "servo_box#1"):
        assert key in ids
    assert data["summary"]["bin_bytes"] == len(blob)


def test_cart_sits_under_duck(cart, scene):
    """車在鴨子底下：履帶底面低於髖 roll，骨盆架靠近髖 roll 轉軸。"""
    data, _ = cart
    hip_y = next(j for j in scene["joints"] if j["name"] == "left_hip_roll")["position_mm"][1]
    assert data["floor_y_mm"] < hip_y - 150
    bb = data["meshes"]["hip_bracket#1"]
    top = bb["bbox_min_mm"][1] + 65535 * bb["step_mm"][1]
    assert top == pytest.approx(hip_y, abs=60)


def test_belt_is_closed_stadium():
    belt = {"x_drive_mm": -140.0, "x_idler_mm": 76.0, "z_mm": 24.17, "r_outer_mm": 24.2, "r_inner_mm": 21.7,
            "y0_mm": 120.0, "y1_mm": 150.0}
    tris = belt_triangles(belt, n=8)
    pts = tris.reshape(-1, 3)
    assert pts[:, 0].min() == pytest.approx(-140.0 - 24.2) and pts[:, 0].max() == pytest.approx(76.0 + 24.2)
    assert pts[:, 2].min() == pytest.approx(24.17 - 24.2)
    assert np.all((pts[:, 1] >= 120.0) & (pts[:, 1] <= 150.0))
