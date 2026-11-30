"""重量估計寫進摘要，外殼本體不比原版頭殼重。"""

from head_cad import params as P


def test_mass_summary(result):
    hm = result.summary["head_mass"]
    assert hm["new_parts_g"]["low"] <= hm["new_parts_g"]["nominal"] <= hm["new_parts_g"]["high"]
    assert "沒有秤過" in hm["note"]


def test_body_weight_budget(result):
    """外殼本體重量上限：原版頭殼的 1.2 倍。2026-11-30 使用者要兩側加厚（2.0 → 3.2 mm），本體從 211 g 變約 240 g。"""
    body = next(e for e in result.summary["parts"] if e["file"] == "head_body.stl")
    assert body["estimated_g_each"] <= result.summary["upstream_head_stl_g"]["estimated"] * 1.2


def test_head_height():
    assert P.Z_TOP - P.SHEET_Z0 < 90.0
