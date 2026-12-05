"""2026-12-04 的質量預算（第 3 版）與週末試走預演（walk_sim.weekend）的測試。

驗證層級：單元測試（座標換算、預算檔）與模擬（`--runslow` 的快速預演）。
"""

import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from walk_sim.mass import budget_items, load_budget, model_summary
from walk_sim.model import ModelOptions, build_model

SIM = Path(__file__).resolve().parents[1]


def test_budgets_match_generator():
    r = subprocess.run([sys.executable, str(SIM / "mass_budget" / "make_p3_budgets.py"), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_head_frame_conversion_matches_upstream_head_shell():
    """上游 print/head.stl 的外框換到 base 座標，要落在第 2 版預算寫的頭殼範圍（x −0.099～0.101、z 0.175～0.234）。"""
    from mass_budget.make_p3_budgets import back_mm_to_base, head_mm_to_base

    lo = head_mm_to_base([-79.8, 0.0, 109.7])
    hi = head_mm_to_base([120.0, 0.0, 169.1])
    assert lo[0] == pytest.approx(-0.099, abs=2e-3) and hi[0] == pytest.approx(0.101, abs=2e-3)
    assert lo[2] == pytest.approx(0.1745, abs=2e-3) and hi[2] == pytest.approx(0.2339, abs=2e-3)
    assert back_mm_to_base([0, 0, 0]) == pytest.approx([-0.019, 0.0, 0.0649], abs=1e-4)


@pytest.mark.parametrize("name", ["p3_current_head.json", "p3_new_head_shell.json"])
def test_p3_budgets_are_estimates_and_ordered(name):
    b = load_budget(name)
    assert b["version"] == 3
    for c in b["components"]:
        assert c["source"]["kind"] != "measured", "目前沒有任何元件秤過；秤過之後再改這個測試"
    tot = {lv: sum(i.mass_kg for i in budget_items(b, lv)) for lv in ("low", "nominal", "high")}
    assert tot["low"] < tot["nominal"] < tot["high"]
    ids = {c["id"] for c in b["components"]}
    assert {"pi_zero_2w", "sg90_x2", "pi4_board", "mic_xvf3800_cased", "gc9a01_eyes_x2", "usb_speaker_head"} <= ids
    assert not any("ar0144" in i or "camera" in i for i in ids)  # 鏡頭還沒裝


def test_new_head_assembly_close_to_head_cad_estimate():
    """新頭殼的頭組（head_assembly）約 660 g（hardware/head_shell §4 的估計）。"""
    s = model_summary(build_model(ModelOptions(mass_items=tuple(budget_items(load_budget("p3_new_head_shell.json"), "nominal")))))
    assert s["head_assembly_mass_kg"] == pytest.approx(0.665, abs=0.015)
    cur = model_summary(build_model(ModelOptions(mass_items=tuple(budget_items(load_budget("p3_current_head.json"), "nominal")))))
    assert cur["head_assembly_mass_kg"] < s["head_assembly_mass_kg"]
    assert cur["com_base_m"][2] < s["com_base_m"][2]  # 新頭殼的整體質心比較高


def test_contact_debounce_and_stats():
    from walk_sim.weekend import contact_stats, debounce

    c = np.array([1, 1, 0, 1, 1, 0, 0, 0, 1, 1], dtype=bool)
    assert debounce(c).tolist() == [1, 1, 1, 1, 1, 1, 0, 0, 0, 1]
    # 0.5 s 一個週期、左右差半個週期的理想步態：每隻腳每秒落地 2 次。
    t = np.arange(200)
    left = (t % 25) < 15
    right = ((t + 12) % 25) < 15
    s = contact_stats(left.tolist(), right.tolist())
    assert s["left"]["touchdowns_per_s"] == pytest.approx(2.0, abs=0.3)  # 第一個週期的落地從 0 秒開始，不算一次
    assert s["flight_fraction"] == 0.0


@pytest.mark.slow
def test_weekend_quick_runs():
    pytest.importorskip("onnxruntime")
    from walk_sim import weekend

    out = weekend.run_all(quick=True, workers=2)
    assert out["simulated"] is True
    names = [p["name"] for p in out["profiles"]]
    assert names == ["upstream", "new_nominal"]
    for p in out["profiles"]:
        assert not p["stage1_suspended"]["cmd_zero"]["any_foot_contact"]
        assert p["stage2_ground"]["stand_zero"]["fallen"] == 0
        assert p["stage3_walk"]["vx_0.15"]["fallen"] == 0
        assert p["stage3_walk"]["vx_0.15"]["speed_m_s"]["mean"] > 0.08


def test_weigh_check_extra_items_and_verdict():
    from walk_sim.mass import model_summary
    from walk_sim.model import build_model
    from walk_sim.weigh_check import nominal_masses, opts_for, verdict

    nom = nominal_masses()
    assert nom["total_g"] == pytest.approx(2455, abs=5)
    s = model_summary(build_model(opts_for(100.0, 50.0, 1.0)))
    assert s["total_mass_kg"] * 1000 == pytest.approx(nom["total_g"] + 150, abs=0.5)
    assert s["head_assembly_mass_kg"] * 1000 == pytest.approx(nom["head_assembly_g"] + 100, abs=0.5)
    ok = {"started": 9, "fallen": 0, "tilt_max_deg": 6.0}
    row = {
        "stand": {"fallen": False},
        "walk": {"vx_0.15": dict(ok), "turn_+0.6": dict(ok), "turn_-0.6": dict(ok), "vx_-0.15": dict(ok)},
        "fall_rate_weekend": {"falls": 0, "seeds": 20},
        "soft_start": {"fallen_after": False},
    }
    assert verdict(row)["ok_to_ground_test"] is True
    row["fall_rate_weekend"]["falls"] = 1
    assert verdict(row)["ok_to_ground_test"] is False


@pytest.mark.slow
def test_weigh_check_measured_runs():
    pytest.importorskip("onnxruntime")
    from walk_sim.weigh_check import run_measured

    out = run_measured(2455.0, None, 2)
    assert out["simulated"] is True
    assert out["rows"][0]["verdict"]["ok_to_ground_test"] is True


def test_battery_21700_delta():
    from walk_sim.mass import model_summary
    from walk_sim.model import build_model
    from walk_sim.weigh_check import battery_delta_g, nominal_masses, opts_for

    assert battery_delta_g() == pytest.approx(69.0)
    s = model_summary(build_model(opts_for(0.0, 0.0, 1.0, battery=True)))
    nom = nominal_masses()
    assert s["total_mass_kg"] * 1000 == pytest.approx(nom["total_g"] + 69.0, abs=0.5)
    assert s["head_assembly_mass_kg"] * 1000 == pytest.approx(nom["head_assembly_g"], abs=0.5)  # 電池只動機身
