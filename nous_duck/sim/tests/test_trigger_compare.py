"""傾角保護觸發規則比較（walk_sim.trigger_compare）的測試。

驗證層級：單元測試（規則判斷、變化率、實機紀錄重算、統計）與模擬（`--runslow` 的一組慢推情境）。
"""

import json

import pytest

from walk_sim import trigger_compare as tc
from walk_sim.trigger_compare import Rule, RuleState, first_trigger, rates_from


def test_hold_uses_time_not_sample_count():
    """和 fall.py 一樣用時間判斷：中間漏掉一筆取樣，持續滿 0.2 s 一樣觸發（2026-12-09 實機就是這樣）。"""
    ts = [0.0, 0.02, 0.04, 0.06, 0.08, 0.12, 0.14, 0.16, 0.18, 0.20, 0.22]  # 0.10 那筆漏掉
    th = [10.5] * len(ts)
    i = first_trigger(Rule("r", 10.0), th, [0.0] * len(ts), ts)
    assert ts[i] == pytest.approx(0.20)
    # 用筆數算的話要到第 11 筆（0.22 s）才觸發；這裡不可以
    assert i == 9


def test_hold_resets_when_condition_breaks():
    st = RuleState(Rule("r", 10.0))
    seq = [(11, 0.0), (11, 0.1), (9, 0.12), (11, 0.14), (11, 0.30)]
    fired = [st.step(th, 0.0, t) for th, t in seq]
    assert fired == [False, False, False, False, False]
    assert st.step(11, 0.0, 0.34)


def test_rate_rule_fires_early_on_fast_rise():
    """θ 從 4° 以 50°/s 往上：只看門檻 10° 要等到 θ>10 再撐 0.2 s；加了變化率的規則在 θ>6、θ̇>30 撐 0.06 s 就觸發。"""
    ts = [i * 0.02 for i in range(40)]
    th = [4.0 + 50.0 * t for t in ts]
    rt = rates_from(th, ts)
    i_thr = first_trigger(tc.RULE_BY_NAME["now_10"], th, rt, ts)
    i_rate = first_trigger(tc.RULE_BY_NAME["rate_6_30"], th, rt, ts)
    assert i_rate < i_thr
    assert th[i_rate] <= 10.0 + 1e-9  # θ 過 6° 之後 0.06 s
    assert ts[i_thr] - ts[i_rate] == pytest.approx(0.22)


def test_pred_rule_uses_rate():
    st = RuleState(Rule("p", 10.0, hold_s=0.0, pred_s=0.2))
    assert not st.step(7.0, 10.0, 0.0)  # 7 + 2 = 9
    assert st.step(7.0, 20.0, 0.02)  # 7 + 4 = 11


def test_rates_from_uses_real_time_gaps():
    ts = [0.0, 0.02, 0.06]
    rt = rates_from([0.0, 1.0, 3.0], ts)
    assert rt[2] == pytest.approx(3.0 / 0.06)


def test_replay_log_uses_logged_rel(tmp_path):
    rows = []
    for i in range(60):
        t = 100.0 + i * 0.02
        cmd = [0.0, 0.0, -0.6] if i >= 20 else [0.0, 0.0, 0.0]
        rel = 2.0 if i < 30 else 11.0
        rows.append({"t": t, "a": [0.0, 0.0, 9.81], "w": [0.0, 0.0, 0.0], "rel": rel, "paused": False, "cmd": cmd, "feet": [True, True]})
    p = tmp_path / "imu-x.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows))
    out = tc.replay_log(p)
    assert out["has_cmd"]
    assert out["zero_speed_rel_max_deg"] == 2.0
    # rel 在指令後 0.2 s 跳到 11°，再撐 0.2 s
    assert out["trigger_s"]["now_10"] == pytest.approx(0.40)
    assert out["trigger_s"]["thr_6"] == pytest.approx(0.40)


def _push(rule, key_off, fell, trig=None, fall=None, kind="ramp_gait"):
    return dict(rule=rule, cmd="fwd", push=kind, force=6, dir=1, offset=key_off, ramp_s=1.0, fell=fell,
                trigger_s=trig, fall_s=fall, peak_true_deg=50.0 if fell else 8.0)


def test_summarize_saved_and_false_triggers():
    names = [r.name for r in tc.RULES]
    pushes = []
    # 情境 0：不停會倒（1.0 s），now_10 也倒，其他都救回；情境 1：不停也不倒，只有 thr_6 反而倒
    pushes.append(_push("none", 0, True, fall=1.0))
    pushes.append(_push("none", 1, False))
    for n in names:
        pushes.append(_push(n, 0, n == "now_10", trig=0.8, fall=1.1 if n == "now_10" else None))
        pushes.append(_push(n, 1, n == "thr_6", trig=0.5 if n != "now_10" else None))
    normal = [{"cmd": "fwd_0.12", "peak_est_deg": 7.0, "peak_rate_dps": 40.0,
               "trigger_s": {n: (1.0 if n == "thr_6" else None) for n in names}}]
    s = tc.summarize(normal, pushes)
    assert s["normal_false_triggers"]["thr_6"] == 1
    assert s["normal_false_triggers"]["now_10"] == 0
    g = s["push"]["ramp_gait"]
    assert g["now_10"]["saved"] == 0 and g["thr_8"]["saved"] == 1 and g["thr_8"]["of_fatal"] == 1
    assert g["thr_6"]["caused_fall"] == 1
    assert g["now_10"]["stopped_when_safe"] == 0 and g["thr_8"]["stopped_when_safe"] == 1
    assert g["thr_8"]["lead_s_median"] == pytest.approx(0.2)


def test_json_text_round_trip():
    res = {"simulated": True, "summary": {}, "normal": [{"cmd": "x"}],
           "push_columns": ["rule", "fell"], "push": [{"rule": "none", "fell": True}]}
    back = json.loads(tc.to_json_text(res))
    assert back["simulated"] is True
    assert back["push"] == [["none", True]]
    assert back["normal"] == [{"cmd": "x"}]


@pytest.mark.slow
def test_gait_like_push_earlier_threshold_saves():
    """直走 0.12、側力 0 → 8 N（2 s 升完、停下就撤掉）往左：不停會倒，現行 10° 也倒，8° 和加變化率的規則救得回來。"""
    args = ("fwd", "ramp_gait", 8, 1, 0, 2.0)
    none = tc.push_run(("none",) + args)
    now = tc.push_run(("now_10",) + args)
    thr8 = tc.push_run(("thr_8",) + args)
    rate = tc.push_run(("rate_6_30",) + args)
    assert none["fell"] and now["fell"]
    assert not thr8["fell"] and not rate["fell"]
    assert rate["trigger_s"] < now["trigger_s"]


def test_hold_resets_across_gap_longer_than_hold():
    """取樣中斷超過 hold（例如暫停段被濾掉）：空檔前後不接成「持續」。"""
    st = RuleState(Rule("r", 8.0))
    assert not st.step(9.0, 0.0, 0.00)
    assert not st.step(9.0, 0.0, 0.10)
    # 中斷 2 s 後恢復，第一筆就超過 8°：不可以立刻觸發
    assert not st.step(9.0, 0.0, 2.10)
    assert not st.step(9.0, 0.0, 2.20)
    assert st.step(9.0, 0.0, 2.30)


def test_rates_from_does_not_difference_across_gap():
    ts = [0.0, 0.02, 0.04, 1.04, 1.06, 1.08]
    th = [0.0, 0.0, 0.0, 9.0, 9.0, 9.0]
    rt = rates_from(th, ts)
    assert rt[3] == 0.0 and rt[4] == 0.0 and rt[5] == 0.0


def test_replay_log_walk_pause_walk(tmp_path):
    """fixture（合成紀錄）：走 → 暫停（paused 列約 10 Hz，被濾掉）→ 再走。
    暫停前最後一筆和恢復後的筆都 > 8°；修正前會把空檔接起來，在恢復後第一筆就觸發。"""
    rows = []
    t = 100.0
    for i in range(30):  # 第一段走：0.6 s，最後 0.1 s 超過 8°
        rows.append({"t": t, "rel": 9.0 if i >= 25 else 3.0, "paused": False, "cmd": [0.0, 0.0, -0.3]})
        t += 0.02
    for _ in range(20):  # 暫停 2 s，10 Hz
        rows.append({"t": t, "rel": 2.0, "paused": True, "cmd": [0.0, 0.0, 0.0]})
        t += 0.1
    t_resume = t
    for i in range(30):  # 第二段走：一開始就 > 8°
        rows.append({"t": t, "rel": 9.0, "paused": False, "cmd": [0.0, 0.0, -0.3]})
        t += 0.02
    p = tmp_path / "imu-fixture-walk-pause-walk.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows))
    out = tc.replay_log(p)
    t_cmd = rows[0]["t"]
    # 恢復後要再撐滿 0.2 s 才觸發
    assert out["trigger_s"]["thr_8"] == pytest.approx(t_resume + 0.2 - t_cmd)
