"""頸頭四個關節在整個可動範圍內，新加的肋不會撞到任何其他零件（上游 MJCF 網格；驗證層級＝幾何）。

只算「肋多撞的」：如果上游原件在那個姿勢本來就會撞到同一個零件（那個姿勢實際上到不了），就不算肋的責任。
頭是上游原版頭殼（目前裝在鴨子上的就是它）；新頭殼另外在 README §3 用 head_shell 的 CAD 檢查。
"""

import itertools

import numpy as np
import pytest

from neck_cad import kinematics as K

#: 每個關節取幾個角度（含兩端）
GRID = {"neck_pitch": 8, "head_pitch": 7, "head_yaw": 9, "head_roll": 5}
TOL = 0.3  # mm³


def _new_hits(part):
    dk = K.duck()
    lo, hi = np.array(part.ribs.bounding_box()).reshape(2, 3)
    grids = [np.linspace(*dk.joint_range_deg(j), n) for j, n in GRID.items()]
    hits = []
    try:
        for vals in itertools.product(*grids):
            dk.set_pose(dict(zip(GRID, vals)))
            for body, name, v, f in dk.others(part.key, part.body):
                if (v.max(0) < lo - 0.5).any() or (v.min(0) > hi + 0.5).any():
                    continue
                g = K.solid(v, f)
                if (g ^ part.ribs).volume() > TOL and (g ^ part.upstream).volume() < TOL:
                    hits.append((name, dict(zip(GRID, [round(a) for a in vals]))))
    finally:
        dk.set_pose()
    return hits


@pytest.mark.parametrize("key", ["neck_left_sheet", "neck_right_sheet", "head_pitch_to_yaw", "head_yaw_to_roll"])
def test_ribs_add_no_collision(parts, key):
    hits = _new_hits(parts[key])
    assert hits == [], hits[:5]
