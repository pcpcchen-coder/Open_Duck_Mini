"""近距離看標籤的誤差（`tools/tag_near_study.py`）：合成畫面（mock），不是實機數字。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from tag_near_study import study  # noqa: E402

N = 8


@pytest.mark.parametrize("look", [{}, {"blur_px": 1.2}, {"motion_px": 5}])
def test_image_noise_is_far_below_the_10_mm_goal(look):
    e = study(stops=N, **look)
    assert e.seen == N and e.std_x < 1.0 and e.std_y < 1.0 and abs(e.bias_x) < 2.0 and abs(e.bias_y) < 2.0


def test_head_reading_error_is_a_fixed_offset_that_the_median_keeps():
    ok, pitch, yaw = study(stops=N), study(stops=N, told=(1.0, 0.0)), study(stops=N, told=(0.0, 1.0))
    assert pitch.bias_x - ok.bias_x == pytest.approx(-9.0, abs=1.5) and pitch.std_x < 1.0
    assert yaw.bias_y - ok.bias_y == pytest.approx(15.0, abs=2.0) and yaw.std_y < 1.5


def test_head_that_differs_at_every_stop_spreads_the_result():
    e = study(stops=20, wobble=(1.0, 1.0))
    assert 5.0 < e.std_x < 15.0 and 10.0 < e.std_y < 25.0
