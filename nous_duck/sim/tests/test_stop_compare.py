"""四種停法比較（walk_sim.stop_compare）的測試。

驗證層級：單元測試（情境產生、統計、輸出格式）與模擬（`--runslow` 的一組慢推情境）。
"""

import json

import pytest

from walk_sim import stop_compare as sc


def test_crouch_target_is_duckd_crouch():
    from posture_sim.poses import CROUCH
    from walk_sim.sim import POLICY_JOINTS

    t = sc.crouch_target()
    assert len(t) == len(POLICY_JOINTS)
    for i, n in enumerate(POLICY_JOINTS):
        assert t[i] == CROUCH[n]


def test_cases_cover_every_strategy_per_scene():
    cs = sc.cases(quick=True)
    scenes = {}
    for c in cs:
        scenes.setdefault(sc._scene(c), set()).add(c["strat"])
    assert all(v == set(sc.STRATS) for v in scenes.values())
    full = sc.cases()
    n_short = len(sc.CMDS) * len(sc.SHORT_FORCES_N) * 2 * len(sc.SHORT_OFFSETS)
    n_ramp = len(sc.CMDS) * len(sc.RAMP_FMAX_N) * 2 * len(sc.RAMP_OFFSETS) * len(sc.RAMP_S) * len(sc.TRIG_DEGS["ramp"])
    assert len(full) == (n_short + n_ramp) * len(sc.STRATS)


def _row(strat, offset, fell, triggered=True, rate=10.0):
    return dict(strat=strat, cmd="turnR", push="ramp", force=6, dir=-1, offset=offset, ramp_s=1.0, trig_deg=6.0,
                triggered=triggered, fell_before_trigger=not triggered and fell, trig_tilt=6.5,
                trig_rate_dps=rate, fell=fell if triggered else None, t_fall_s=None, peak_deg=10.0)


def test_summarize_only_compares_triggered_scenes():
    rs = []
    # 情境 0：有觸發，只有 pause 倒；情境 1：觸發前就倒（不算進比較）；情境 2：負的變化率也要分到最低一組
    for s in sc.STRATS:
        rs.append(_row(s, 0, fell=(s == "pause")))
        rs.append(_row(s, 1, fell=True, triggered=False))
        rs.append(_row(s, 2, fell=False, rate=-3.0))
    out = sc.summarize(rs)["ramp_6"]
    assert out["n_triggered"] == 2
    assert out["n_scenes"] == 3
    assert out["n_fell_before_trigger"] == 1
    assert out["fell"] == {"zero_step": 0, "pause": 1, "home": 0, "crouch": 0}
    assert sum(b["n"] for b in out["by_rate"]) == 2
    assert out["by_rate"][0]["rate_dps"] == [None, 15]


def test_json_text_round_trip():
    rs = [_row(s, 0, fell=False) for s in sc.STRATS]
    res = {"simulated": True, "summary": sc.summarize(rs), "results": rs}
    back = json.loads(sc.to_json_text(res))
    assert back["simulated"] is True
    assert back["result_columns"] == list(sc.RESULT_COLUMNS)
    assert [dict(zip(back["result_columns"], r)) for r in back["results"]] == rs


@pytest.mark.slow
def test_slow_push_zero_step_recovers_but_pause_falls():
    """右轉 −0.6、側力 0 → 6 N（1 s 升完）往右推、真傾角 6° 觸發：現行零速收步救得回來，立刻暫停會倒。"""
    base = dict(cmd="turnR", push="ramp", force=6, dir=-1, offset=9, ramp_s=1.0, trig_deg=6.0)
    zs = sc.run_case({**base, "strat": "zero_step"})
    ps = sc.run_case({**base, "strat": "pause"})
    assert zs["triggered"] and ps["triggered"]
    assert zs["trig_tilt"] == ps["trig_tilt"]  # 觸發前的過程相同
    assert not zs["fell"]
    assert ps["fell"]
