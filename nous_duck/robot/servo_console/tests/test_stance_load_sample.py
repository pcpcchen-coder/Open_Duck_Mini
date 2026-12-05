"""tools/stance_load_sample.py 的統計（假資料，**不是實機**）。"""
import importlib.util
from pathlib import Path

_p = Path(__file__).resolve().parents[1] / "tools" / "stance_load_sample.py"
_spec = importlib.util.spec_from_file_location("stance_load_sample", _p)
sls = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sls)


def _j(name, load, target, actual, status=(), torque=True):
    return {"name": name, "id": 0, "load": load, "target_deg": target, "actual_deg": actual,
            "temperature": 30, "current_ma": 100.0, "status": list(status), "torque": torque}


def test_right_knee_weaker_shows_in_pairs():
    samples = [
        [_j("left_knee", 20.0, 78.0, 77.5), _j("right_knee", -40.0, 78.0, 75.0, status=["過載"]),
         _j("left_hip_pitch", 10.0, -36.0, -36.0), _j("right_hip_pitch", 12.0, -36.0, -35.0)],
        [_j("left_knee", 22.0, 78.0, 77.7), _j("right_knee", -44.0, 78.0, 74.0),
         _j("left_hip_pitch", 10.0, -36.0, -36.0), _j("right_hip_pitch", 12.0, -36.0, -35.0, torque=False)],
    ]
    out = sls.summarize(samples)
    knee = next(p for p in out["pairs"] if p["joint"] == "knee")
    assert knee["left_load"] == 21.0 and knee["right_load"] == 42.0 and knee["right_over_left_load"] == 2.0
    assert knee["right_err_abs_deg"] == 3.5 and knee["left_err_abs_deg"] == 0.4
    assert out["joints"]["right_knee"]["status"] == ["過載"]
    assert out["joints"]["right_hip_pitch"]["torque_off_seen"]
    assert [p["joint"] for p in out["pairs"]] == ["knee", "hip_pitch"]  # 缺的成對不列


def test_missing_values_are_none_not_zero():
    out = sls.summarize([[_j("left_knee", None, None, 1.0), _j("right_knee", None, None, 1.0)]])
    knee = out["pairs"][0]
    assert knee["left_load"] is None and knee["right_over_left_load"] is None
