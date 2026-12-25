"""PD 15 V 版充電座電路的設計計算（ADR-0038；不是實測）。"""

import pytest

from dock_cad import electrical_pd as P

MARGIN = 0.10


def test_new_duck_inside_window():
    r = P.sense_range("duck")
    lo, hi = P.SENSE_WINDOW
    assert r.lo - lo >= MARGIN and hi - r.hi >= MARGIN


@pytest.mark.parametrize("case", ["open", "old_duck", "reversed", "short"])
def test_everything_else_outside_window(case):
    """沒有鴨子、裝舊識別電阻的鴨子、反接、短路都不送 15 V。"""
    r = P.sense_range(case)
    lo, hi = P.SENSE_WINDOW
    assert r.hi <= lo - MARGIN or r.lo >= hi + MARGIN


def test_only_15v_supply_is_accepted():
    lo, hi = P.BUS_WINDOW
    for v in P.PD_FIXED:
        a, b = P.bus_reading(v)
        if v == 15.0:
            assert lo <= a and b <= hi
        else:
            assert b < lo or a > hi


def test_adc_pin_safe_even_at_20v():
    assert P.bus_divider(21.0, 1 - P.R_TOL, 1 + P.R_TOL) < P.ADC_VREF - 0.3


def test_pins_only_milliamps_when_off():
    assert P.i_short_when_off() < 2.5e-3


def test_id_resistor_half_watt_is_enough():
    assert P.id_resistor_power() < 0.5 / 2


def test_gate_drive():
    assert P.gate_vgs_on(14.25) < -8.0
    assert abs(P.gate_vgs_on(21.0)) < P.VGS_ABS_MAX - 5


def test_soft_start_inrush_below_supply_limit():
    _, _, inrush = P.soft_start()
    assert inrush < P.I_BUS_MAX / 2


def test_pins_discharge_quickly_after_duck_leaves():
    assert 5 * P.R_BLEED * P.C_MILLER < 0.1


def test_two_packs_fit_in_45w():
    i = P.bus_current(2)
    assert i < P.I_BUS_MAX and i < P.I_TRIP
    assert i == pytest.approx(2.56, abs=0.02)


def test_tvs_between_supply_and_charger_limit():
    assert P.V_BUS_NOM * (1 + P.PD_TOL) < P.TVS_STANDOFF
    assert P.TVS_CLAMP < P.CHARGER_VIN_MAX


def test_numbers_used_in_docs():
    assert P.wall_watts(1) == pytest.approx(21.8, abs=0.2)
    assert P.wall_watts(2) == pytest.approx(44.2, abs=0.3)
    assert P.cc_hours(P.CHARGE_A) == pytest.approx(2.5)
    assert P.cc_hours(P.CHARGE_A, P.PI_DRAW_A) == pytest.approx(3.25, abs=0.01)
