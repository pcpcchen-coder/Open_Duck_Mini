"""舵機控制台讀鴨子設定頁「舵機」區的腿部上下限：只能收緊、要包含站姿（mock 的關節資料，不碰硬體）。"""
import math

from servo_console.joints import STANCE, JointInfo, narrow_from_settings


def joints():
    return [JointInfo("left_knee", 23, "左膝", "left_leg", math.radians(-88), math.radians(88)),
            JointInfo("left_hip_yaw", 20, "左髖・左右轉", "left_leg", math.radians(-28), math.radians(28))]


def test_narrows_only_inside_original_range():
    out, used, skipped = narrow_from_settings(joints(), {"legs.limit.left_knee.min_deg": -10.0, "legs.limit.left_knee.max_deg": 120.0})
    knee = out[0]
    assert knee.lo == math.radians(-10) and knee.hi == math.radians(88)  # 120 放寬不了
    assert used["legs.limit.left_knee.max_deg"] == 88.0 and not skipped


def test_range_must_include_stance():
    stance = math.degrees(STANCE["left_knee"])
    out, used, skipped = narrow_from_settings(joints(), {"legs.limit.left_knee.max_deg": stance - 5})
    assert out[0].hi == math.radians(88) and "站姿" in skipped["legs.limit.left_knee.max_deg"]


def test_min_not_below_max_is_ignored():
    out, _, skipped = narrow_from_settings(joints(), {"legs.limit.left_hip_yaw.min_deg": 5.0, "legs.limit.left_hip_yaw.max_deg": -5.0})
    assert out[1].lo == math.radians(-28) and "最小" in skipped["legs.limit.left_hip_yaw.min_deg"]


def test_untouched_joints_stay_the_same():
    out, used, _ = narrow_from_settings(joints(), {})
    assert out == joints() and used == {}
