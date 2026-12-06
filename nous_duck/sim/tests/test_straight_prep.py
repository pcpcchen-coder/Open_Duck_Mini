"""直走調整準備（walk_sim.straight_prep）的測試。驗證層級：模擬（快速）。"""

import math

import pytest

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


def _fake_log(path, rk, lk, fmt="hwi14"):
    import json

    from walk_sim.straight_prep import LOG_LEG_ORDER

    rows = [{"t": 0.0, "paused": True, "tgt": None, "pos": None}]
    for i in range(150):
        tgt = [0.1] * 10
        pos = [0.1] * 10
        pos[LOG_LEG_ORDER.index("right_knee")] = 0.1 - math.radians(rk)  # 目標 − 實際 = rk 度
        pos[LOG_LEG_ORDER.index("left_knee")] = 0.1 - math.radians(lk)
        if fmt == "hwi14":  # PR #167：14 顆，左 5、頭 4、右 5
            rows.append({"t": 1.0 + i * 0.02, "paused": False, "q_tgt": tgt[:5] + [0.0] * 4 + tgt[5:],
                         "q": pos[:5] + [0.0] * 4 + pos[5:]})
        else:  # PR #163：腿 10 顆
            rows.append({"t": 1.0 + i * 0.02, "paused": False, "tgt": tgt, "pos": pos})
    path.write_text("\n".join(json.dumps(r) for r in rows))
    return path


def test_knee_verdict_routes(tmp_path):
    from walk_sim.straight_prep import joint_errors_from_log, knee_verdict

    def route(rk, lk):
        r = joint_errors_from_log(_fake_log(tmp_path / f"{rk}_{lk}.jsonl", rk, lk))
        assert r["mean_deg"]["right_knee"] == pytest.approx(rk, abs=0.01)
        return knee_verdict([r])["route"]

    assert route(-2.5, -2.2) == "C"
    assert route(-3.4, -3.3) == "A"
    assert route(-3.8, -3.0) == "A"
    assert route(-8.4, -4.4) == "B"
    old = joint_errors_from_log(_fake_log(tmp_path / "old.jsonl", -8.4, -4.4, fmt="legs10"))
    assert knee_verdict([old])["route"] == "B"


def test_joint_errors_only_count_active_cmd(tmp_path):
    """有 cmd 時只算指令進行中的筆：前面站著（右膝 −5°）不能混進轉向段（右膝 −2°）。進行中太短要有警告。"""
    import json

    from walk_sim.straight_prep import LOG_LEG_ORDER, joint_errors_from_log, knee_verdict

    def row(t, rk, yaw):
        pos = [0.1] * 10
        pos[LOG_LEG_ORDER.index("right_knee")] = 0.1 - math.radians(rk)
        pos[LOG_LEG_ORDER.index("left_knee")] = 0.1 - math.radians(-2.0)
        return {"t": t, "paused": False, "tgt": [0.1] * 10, "pos": pos, "cmd": [0.0, 0.0, yaw]}

    rows = [row(i * 0.02, -5.0, 0.0) for i in range(60)] + [row(1.2 + i * 0.02, -2.0, -0.6) for i in range(150)]
    p = tmp_path / "turn.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows))
    r = joint_errors_from_log(p)
    assert r["by_cmd"] and not r["short"]
    assert r["n"] == 150 - 25  # 略過進行中的前 0.5 s
    assert r["mean_deg"]["right_knee"] == pytest.approx(-2.0, abs=0.01)
    assert "warning" not in knee_verdict([r])

    p.write_text("\n".join(json.dumps(x) for x in rows[:60 + 50]))
    short = joint_errors_from_log(p)
    assert short["short"] and "warning" in knee_verdict([short])
