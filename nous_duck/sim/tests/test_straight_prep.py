"""直走調整準備（walk_sim.straight_prep）的測試。驗證層級：模擬（快速）。"""

import math

from walk_sim.model import ModelOptions, build_model
from walk_sim.mass import model_summary
from walk_sim.straight_prep import COM_RIGHT_ITEMS, standing
from walk_sim.weigh_check import base_items, battery_items, extra_items


def test_com_right_shift_is_2_6_mm_and_mass_unchanged():
    """質心往右（−y）約 2.6 mm，總重不變。用站姿下整隻（base 的 subtree）的質心比較。"""
    import mujoco

    from walk_sim.sim import SimOptions, WalkSim

    items = base_items() + battery_items() + extra_items(36.0, 0.0)
    out = []
    for extra in ((), COM_RIGHT_ITEMS):
        m = build_model(ModelOptions(mass_items=tuple(items) + tuple(extra)))
        sim = WalkSim(SimOptions(), model=m)
        mujoco.mj_forward(sim.m, sim.d)
        out.append((model_summary(m)["total_mass_kg"], float(sim.d.subtree_com[sim._base][1])))
    assert abs(out[1][0] - out[0][0]) < 1e-9
    assert math.isclose(out[1][1] - out[0][1], -0.0026, abs_tol=0.0003)


def test_standing_knee_error_signs():
    """站著時膝被壓彎：目標 − 實際為負；右膝很弱時右膝誤差明顯比左膝大。"""
    nom = standing("nominal")["err_deg"]
    weak = standing("rknee_0.3")["err_deg"]
    assert -4.0 < nom["right_knee"] < -1.0 and -4.0 < nom["left_knee"] < -1.0
    assert weak["right_knee"] < 1.5 * weak["left_knee"]
