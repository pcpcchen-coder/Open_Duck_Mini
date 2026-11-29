"""重量估計寫進摘要，外殼本體不比原版頭殼重。"""

from head_cad import params as P


def test_mass_summary(result):
    hm = result.summary["head_mass"]
    assert hm["new_parts_g"]["low"] <= hm["new_parts_g"]["nominal"] <= hm["new_parts_g"]["high"]
    assert "沒有秤過" in hm["note"]


def test_body_not_heavier_than_upstream_shell(result):
    body = next(e for e in result.summary["parts"] if e["file"] == "head_body.stl")
    assert body["estimated_g_each"] <= result.summary["upstream_head_stl_g"]["estimated"] * 1.05


def test_head_height():
    assert P.Z_TOP - P.SHEET_Z0 < 90.0
